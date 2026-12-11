"""Keeping a posting's text, its raw copy and the cleansed copy that follows as one act.

A posting's text lives twice (docs/PRD.md 58): in the raw row a read wrote and in the cleansed copy made from it.
`hold` is the one place that writes both, in the one order: flush, keep the raw copy of what the read brought with the
text the caller put (`Put`), make the cleansed copy that follows, point the posting at it and tell its role
(`raw_copies._keep_sent`). **The posting's own `text` column is not written** (the owner, 2026-11-25): the raw row and
the copy are the text, each posting's copy holds the text of its own rows, and a role's text is the copy of the posting
it names (`Opportunity.text_posting_id`).

What `hold` does not do is decide. Whether a text replaces the posting's (longer, undated, thin, a snippet's place)
is each caller's own rule and stays at its call: it hands over a `Put` only when it has decided to replace. `hold`
never writes `Opportunity.description` (`postings.text.take` is its only writer), and it only flushes: no commit, no
`db.release`, no I/O, so it is safe inside a process step and under `db.strict_io`. A raw row newer than the moment a
posting's text was let go lifts it (`JobPosting.text_let_go_at`).

Left out on purpose, each its own write: `records._fold` (its copy follows the merge delete), `postings.text.let_go`
and a write of `detail_at` alone."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import raw_copies
from app.jobsearch.work import queue

#: `Put.detail_at`: leave the posting's date as it is (a snippet filled in, which is not a read of the posting's page).
KEEP: Final = object()


@dataclass(frozen=True, slots=True)
class Put:
    """The text the raw row and the copy are made from in this act. The caller has already decided to replace; `hold`
    never decides. `detail_at` is a time, None (clear it) or `KEEP`; there is no default: the caller says."""

    text: str
    detail_at: datetime | None | object


@dataclass(frozen=True, slots=True)
class Source:
    """What the copy is made from: the reader's word, the kind of row, the content type and what the reader brought.
    Made by the constructors below, a closed set; none is built by hand."""

    reader: str
    kind: str
    content_type: str | None
    payload: Any
    replies: bool = False


def item(raw: Any) -> Source:
    """A listing item the owner's browser reported (a card of a scan), as it came."""
    return Source("browser", raw_copies.ITEM, None, raw)


def page(body: Any, reader: str) -> Source:
    """A posting's page as it came (`browser:page` from the owner's browser, `code:page` from the app's own read)."""
    return Source(reader, raw_copies.DETAIL, "text/html", body)


def answer(more: Any) -> Source:
    """A detail answer that came with the replies (or the raw JSON) it was made from, kept as the bytes the site sent
    (reader `adapter:<ats>`). An answer with nothing to keep writes nothing."""
    return Source("", raw_copies.DETAIL, None, more, replies=True)


def plain(reader: str) -> Source:
    """A text the app read as plain data (`code:text`, `browser:page` for a capture): the copy's text is the raw one."""
    return Source(reader, raw_copies.DETAIL, "text/plain", None)


def reported(raw: Any, reader: str) -> Source:
    """A role reported as it stands (reader `scout` or `import`), kept as it came."""
    return Source(reader, raw_copies.ITEM, None, raw)


def board_page(read: dict) -> Source:
    """What the board's posting page said, as the read-out JSON (the board's capture, `READ_KEYS`)."""
    return Source(raw_copies.board_page(), raw_copies.DETAIL, None, read)


async def hold(session: AsyncSession, posting: JobPosting, source: Source, *, put: Put | None = None,
               now: datetime, follow: bool = True) -> int:
    """Put `put` on the posting (when given: its `detail_at`, and its text in the raw row and the copy that follow),
    flush, keep `source` as the posting's newest raw copy, make the cleansed copy that follows, point the posting at it
    and tell its role. Returns how many raw rows were written (0: the hash already held it, or an answer with nothing
    to keep). A row written lifts the posting's `text_let_go_at`.

    The raw row's text is the put's, so a caller cannot pair a text with a different copy by accident; with no put the
    row carries the text the posting holds already (its earlier rows', `raw_copies.raw_text`), so a page or an item kept
    beside it leaves the copy whole; an answer's own text is the put or none. `follow=False` leaves the roles that name
    the posting to the caller (`raw_copies._point`). Raises `ValueError` for a `Put` with no text, or a `plain`
    source with none. Database errors go to the owner's rollback."""
    text: str | None = None
    if put is not None:
        if not put.text:
            raise ValueError("a text put on a posting has words")
        text = put.text
        if isinstance(put.detail_at, datetime) or put.detail_at is None:
            posting.detail_at = put.detail_at
    await session.flush()  # the posting's UPDATE is sent before the copy is built from it
    if put is None and not source.replies:
        # a read that brings no text of its own carries the text the posting's earlier rows give: the newest row of a
        # kind is the one the copy is made from, so a row with no text would otherwise take the posting's text out of
        # its copy
        text = await raw_copies.raw_text(session, posting) or None
    if source.replies:
        made = await raw_copies._keep_detail(session, posting, source.payload, now, text=text, follow=follow)
    else:
        payload = source.payload
        if payload is None:  # plain: the copy's text is what was read
            if not text:
                raise ValueError("a plain text has words")
            payload = text.encode("utf-8")
        made = await raw_copies._keep_report(session, posting, payload, reader=source.reader, text=text,
                                             kind=source.kind, content_type=source.content_type, now=now,
                                             follow=follow)
    if put is not None:
        await _clear_no_text(session, posting)
    if made and posting.text_let_go_at is not None:
        posting.text_let_go_at = None  # a read newer than the let-go brings the posting's text back
    if made:  # the pointer was written by a statement: the posting in hand is told where it points now
        await session.refresh(posting, ["current_cleansed_id"])
    if made and put is not None:
        # a posting that has its text now: what the column's write told the queue (`watch`: a posting's text) is told
        # here, where the text is written: the reads of text its role was owed, and the browser's look at the role
        queue.post(session, posting.owner, queue.ROLE_DETAILS, cause="copies.text")
        queue.post(session, posting.owner, queue.BROWSER_RECONCILE, [posting.opportunity_id] if posting.opportunity_id
                   else [], cause="copies.text")
    return made


async def _clear_no_text(session: AsyncSession, posting: JobPosting) -> None:
    """A text put on a posting by any reader ends its 14-day let-go (`postings.index.TEXT_LETGO_DAYS`): the count of
    reads that gave no text and its note are cleared, and the note on its role's card is taken off when it is still
    that note (another note on the card is left as it is)."""
    note = posting.no_text_note
    posting.no_text_reads = posting.no_text_note = None
    if note and posting.opportunity_id:
        role = await session.get(Opportunity, posting.opportunity_id)
        if role is not None and role.browser_note == note:
            role.browser_note = None
