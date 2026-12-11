"""Two text layers, release B: `js_postings.text` goes (docs/PRD.md 58; the owner, 2026-11-25: "yes build it").

A posting's text lives twice, in the raw row a read wrote (`js_raw_postings.text`) and in the cleansed copy made from it
(`js_cleansed_postings.text_clean`). Release A (migration 0195 and the two background passes) moved every text a posting
held in its own column into those two layers and emptied the column. This drops the column.

**The guard.** The migration never drops over a text no copy a reader uses holds. For each posting that still holds
text and whose text was not let go (the owner's file: those release A's passes and the 2.34.1 heal left; an install that
skipped release A: all of them) it first converts what needs converting, then checks every one again from the rows, and
refuses, dropping nothing, if any posting's text would be lost.

*Convert.* A posting whose current copy is whole (300 characters or more, not partial), made from raw rows at the
posting's own address and not much shorter than the column (the characters the cleaner took out, which the copy names,
and a margin of 100 characters and one in twenty) is replaced and left alone. Any other has its text entered as a
`legacy` raw row at its address with the cleansed copy of it (the same two rows `raw_copies.keep_text` makes; one made
earlier from that very text is found, not made again), and the posting is pointed at that copy unless it already holds a
whole one and the new copy is not. A text whose layers were made before is not skipped: the posting's pointer is looked
at all the same, since a partial or thin copy that stayed current would, once the column is gone, be all a reader finds.

*Whole.* A text of 300 characters or more must be found whole: where the cleaner leaves such a text cut to a few lines or
flagged `partial` (found on a copy of the owner's file: a line it takes whole for boilerplate was a posting's whole
text, 5,365 characters cut to 295), the copy made from it keeps the text as it is with nothing removed, made new or,
for a copy made earlier from that very text, set right in place. Before the drop a reader answered with the whole
column beside such a copy; this is what keeps its answer once the column is gone.

*Check.* After the conversion each such posting must pass one of three tests, read from the database and not from what
the conversion meant to do: (a) it is replaced, as above; (b) its current copy was made from a raw row that
holds exactly the column's text (white space apart) and is whole, or the text is under 300 characters and the copy has
text, so the readers find the text cleaned; (c) its current copy is whole
(the readers keep answering with it, as they did beside the column) and a raw row at the posting's address holds exactly
the column's text. A posting that passes none (the cleaner left nothing of the text, or the pointer could not be moved)
stops the migration with a plain message naming how many and the first few ids, before anything is dropped; the
conversion rolls back with it (Alembic holds one transaction for the revision), and the update's backup is the way back.
A posting whose text was let go (`text_let_go_at`) is neither converted nor checked: the owner let that text go, and
`let_go` emptied the column when it did, so none should hold text. On main before this, a reader asked of such a posting
that still held column text answered with the column, and after the drop answers nothing; the migration logs how many
there are (a warning with the count), and the rehearsal reports it. The conversion runs before the page opens and writes nothing when release A did its work.

The cleaner is the app's pure function (`postings.cleanse.cleanse`, no session), imported when a posting needs it. The
rows are written with plain statements of this file, so no later change to a model reaches this revision.

SQLite's `DROP COLUMN` rewrites the table's rows in the one statement. Made only if the column is there (a database made
from the models has none). Forward only.

Revision ID: 0196
Revises: 0195
"""

import hashlib
import logging
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from process_engine.types import UtcDateTime

revision = "0196"
down_revision = "0195"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

#: `cleansed.MIN_TEXT`: a copy under this many characters is not the whole text. Written here, not imported: this file
#: says what 0196 did, whatever the app does later.
MIN_TEXT = 300
#: How much shorter than the column a whole copy may be (the clear pass's margin): this many characters and one in
#: `MARGIN_SHARE` of the column, beside what the copy says the cleaner took out.
MARGIN, MARGIN_SHARE = 100, 20
#: The ASCII white space `str.strip` takes off a text, which the database does not by default.
BLANKS = " \t\r\n"

_postings = sa.table(
    "js_postings", sa.column("id", sa.Uuid), sa.column("owner", sa.String), sa.column("employer_id", sa.Uuid),
    sa.column("ext_id", sa.Text), sa.column("title", sa.Text), sa.column("company", sa.Text),
    sa.column("location", sa.Text), sa.column("work_mode", sa.String), sa.column("comp", sa.Text),
    sa.column("comp_min", sa.Integer), sa.column("comp_max", sa.Integer), sa.column("posted", sa.Date),
    sa.column("url", sa.Text), sa.column("apply_url", sa.Text), sa.column("department", sa.Text),
    sa.column("text", sa.Text), sa.column("detail_at", UtcDateTime), sa.column("last_seen", UtcDateTime),
    sa.column("current_cleansed_id", sa.Uuid), sa.column("text_let_go_at", UtcDateTime))
_raw = sa.table(
    "js_raw_postings", sa.column("id", sa.Uuid), sa.column("owner", sa.String), sa.column("source_id", sa.Uuid),
    sa.column("posting_id", sa.Uuid), sa.column("reader", sa.String), sa.column("reader_version", sa.Integer),
    sa.column("kind", sa.String), sa.column("ext_id", sa.Text), sa.column("url", sa.Text),
    sa.column("fetched_at", UtcDateTime), sa.column("http_status", sa.Integer), sa.column("content_type", sa.String),
    sa.column("body", sa.LargeBinary), sa.column("body_sha256", sa.String), sa.column("body_bytes", sa.Integer),
    sa.column("parsed", sa.JSON), sa.column("text", sa.Text), sa.column("no_raw", sa.Boolean))
_copies = sa.table(
    "js_cleansed_postings", sa.column("id", sa.Uuid), sa.column("owner", sa.String), sa.column("raw_id", sa.Uuid),
    sa.column("cleaner_version", sa.Integer), sa.column("from_raw", sa.JSON), sa.column("title", sa.Text),
    sa.column("employer", sa.Text), sa.column("locations", sa.JSON), sa.column("work_mode", sa.String),
    sa.column("pay_min", sa.Integer), sa.column("pay_max", sa.Integer), sa.column("posted_date", sa.Date),
    sa.column("text_clean", sa.Text), sa.column("removed", sa.JSON), sa.column("marks", sa.JSON),
    sa.column("partial", sa.Boolean), sa.column("no_raw", sa.Boolean), sa.column("cleaned_at", UtcDateTime))


def _holding(bind) -> list[uuid.UUID]:
    """The ids of the postings whose column holds more than white space and whose text was not let go, in id order."""
    rows = bind.execute(
        sa.select(_postings.c.id, _postings.c.text).where(
            sa.func.length(sa.func.trim(_postings.c.text, BLANKS)) > 0,
            _postings.c.text_let_go_at.is_(None)).order_by(_postings.c.id)).all()
    # the database trims ASCII blanks only; a text of other blanks (a no-break space) strips to nothing here, as in
    # the checks below, and holds none
    return [r.id for r in rows if (r.text or "").strip()]


def _let_go_holding(bind) -> int:
    """How many postings whose text was let go still hold text in the column (none are expected)."""
    return bind.execute(sa.select(sa.func.count()).select_from(_postings).where(
        sa.func.length(sa.func.trim(_postings.c.text, BLANKS)) > 0,
        _postings.c.text_let_go_at.is_not(None))).scalar_one()


def _replaced(bind, row, text: str) -> bool:
    """The clear pass's replacement test, for one posting (docs/spec/backlog/database-plan.md, "Never clear a row whose
    replacement is missing"): its current copy is whole, made from raw rows at the posting's own address, and not much
    shorter than the column."""
    if row.current_cleansed_id is None:
        return False
    copy = bind.execute(sa.select(_copies.c.raw_id, _copies.c.text_clean, _copies.c.partial, _copies.c.from_raw,
                                  _copies.c.removed).where(_copies.c.id == row.current_cleansed_id,
                                                           _copies.c.owner == row.owner)).first()
    if copy is None or copy.partial or len(copy.text_clean or "") < MIN_TEXT:
        return False
    named = [uuid.UUID(str(x)) for x in (copy.from_raw or [])]
    if not named or copy.raw_id not in named:
        return False
    at_home = bind.execute(sa.select(sa.func.count()).select_from(_raw).where(
        _raw.c.id.in_(named), _raw.c.owner == row.owner, _raw.c.source_id == row.employer_id,
        _raw.c.ext_id == row.ext_id)).scalar_one()
    if at_home != len(named):
        return False
    took = sum(int(x.get("chars") or 0) for x in (copy.removed or []) if isinstance(x, dict))
    return len(text) - took <= len(copy.text_clean) + MARGIN + len(text) // MARGIN_SHARE


def _whole(copy) -> bool:
    return copy is not None and not copy.partial and len(copy.text_clean or "") >= MIN_TEXT


def _survives(bind, row, text: str) -> bool:
    """Whether the posting's text has a home the readers find once the column is gone, asked of the rows as they are:
    (a) the clear pass's replacement test (`_replaced`); (b) its current copy has text and was made from a raw row that
    holds exactly the column's text, white space apart; (c) its current copy is whole and a raw row at the posting's own
    address holds exactly the column's text (the readers answer with that whole copy, as they did beside the column)."""
    if row.current_cleansed_id is None:
        return False
    if _replaced(bind, row, text):
        return True
    copy = bind.execute(sa.select(_copies.c.raw_id, _copies.c.text_clean, _copies.c.partial).where(
        _copies.c.id == row.current_cleansed_id, _copies.c.owner == row.owner)).first()
    if copy is None or not (copy.text_clean or "").strip():
        return False
    kept = text.strip()
    made_from = bind.execute(sa.select(_raw.c.text).where(_raw.c.id == copy.raw_id)).scalar()
    if (made_from or "").strip() == kept:
        # a text that is not thin must be found whole: a copy the cleaner cut to a few lines (or flagged `partial`) is
        # all a reader finds once the column is gone, where before it answered with the column beside it
        return _whole(copy) or len(kept) < MIN_TEXT
    if not _whole(copy):
        return False
    return any((held or "").strip() == kept for held in bind.execute(sa.select(_raw.c.text).where(
        _raw.c.owner == row.owner, _raw.c.source_id == row.employer_id, _raw.c.ext_id == row.ext_id)).scalars())


def _parsed(row, text: str) -> dict:
    """The plain posting the cleaner starts from (`raw_copies.of_posting`)."""
    return {"title": row.title, "company": row.company, "location": row.location, "work_mode": row.work_mode,
            "comp": row.comp, "comp_min": row.comp_min, "comp_max": row.comp_max,
            "posted": row.posted.isoformat() if row.posted else None, "url": row.url, "apply_url": row.apply_url,
            "department": row.department, "text": text}


def _as_copy(text: str, cleaned) -> tuple[str, list, bool]:
    """The cleaned text, what was removed and whether it is `partial`, of the copy made from this column text. When the
    cleaner leaves a text of 300 characters or more cut to a few lines or flagged `partial` (a line it takes whole for
    boilerplate can be the whole posting), the copy keeps the text as it is, nothing removed: the readers answered with
    the whole column beside such a copy, and with the column gone the copy must say the same."""
    kept = text.strip()
    if len(kept) >= MIN_TEXT and (cleaned.partial or len(cleaned.text_clean or "") < MIN_TEXT):
        return kept, [], False
    return cleaned.text_clean, cleaned.removed, cleaned.partial


def _convert(bind, row, text: str, cleaned, version: int) -> bool:
    """Enter the column's text as the posting's newest raw row and its cleansed copy (a row and a copy made from that
    very text before are found, not made again), and point the posting at the copy unless it holds a whole one and this
    one is not. `cleaned` is the cleaner's answer, made before anything is written. Returns whether anything changed."""
    changed = False
    body = text.encode("utf-8")
    sha = hashlib.sha256(body).hexdigest()
    same = (_raw.c.owner == row.owner, _raw.c.source_id == row.employer_id, _raw.c.ext_id == row.ext_id,
            _raw.c.kind == "legacy", _raw.c.body_sha256 == sha)
    raw_id = bind.execute(sa.select(_raw.c.id).where(*same)).scalar()
    if raw_id is None:
        changed = True
        raw_id = uuid.uuid4()
        parsed = {k: v for k, v in _parsed(row, text).items() if k != "text"}
        bind.execute(sa.insert(_raw).values(
            id=raw_id, owner=row.owner, source_id=row.employer_id, posting_id=row.id, reader="legacy",
            reader_version=None, kind="legacy", ext_id=row.ext_id, url=row.url,
            fetched_at=row.detail_at or row.last_seen, http_status=None, content_type="text/plain", body=b"",
            body_sha256=sha, body_bytes=len(body), parsed=parsed, text=text, no_raw=True))
    text_clean, removed, partial = _as_copy(text, cleaned)
    found = bind.execute(sa.select(_copies.c.id, _copies.c.text_clean, _copies.c.partial).where(
        _copies.c.raw_id == raw_id, _copies.c.cleaner_version == version)).first()
    if found is None:
        changed = True
        copy_id = uuid.uuid4()
        bind.execute(sa.insert(_copies).values(
            id=copy_id, owner=row.owner, raw_id=raw_id, cleaner_version=version, from_raw=[str(raw_id)],
            title=cleaned.title, employer=cleaned.employer, locations=cleaned.locations, work_mode=cleaned.work_mode,
            pay_min=cleaned.pay_min, pay_max=cleaned.pay_max, posted_date=cleaned.posted_date,
            text_clean=text_clean, removed=removed, marks=cleaned.marks, partial=partial,
            no_raw=True, cleaned_at=datetime.now(UTC)))
    else:
        copy_id = found.id
        if not partial and len(text_clean) >= MIN_TEXT and not _whole(found):
            # a copy made earlier from this very text that the cleaner cut or flagged: it keeps the whole text
            changed = True
            bind.execute(sa.update(_copies).where(_copies.c.id == copy_id).values(
                text_clean=text_clean, removed=removed, partial=False))
    held_whole = False
    if row.current_cleansed_id is not None:
        held = bind.execute(sa.select(_copies.c.text_clean, _copies.c.partial).where(
            _copies.c.id == row.current_cleansed_id, _copies.c.owner == row.owner)).first()
        held_whole = _whole(held)
    new_whole = not partial and len(text_clean or "") >= MIN_TEXT
    if (new_whole or not held_whole) and row.current_cleansed_id != copy_id:
        changed = True
        bind.execute(sa.update(_postings).where(_postings.c.id == row.id).values(current_cleansed_id=copy_id))
    return changed


def keep_the_text(bind) -> tuple[int, int]:
    """Give every posting whose column holds text a home in the two layers; returns (the postings changed, the postings
    that could not be converted). Nothing here drops anything."""
    from app.jobsearch.postings import cleanse

    converted, failed = 0, 0
    for posting_id in _holding(bind):
        row = bind.execute(sa.select(*_postings.c).where(_postings.c.id == posting_id)).one()
        text = row.text
        if _replaced(bind, row, text):
            continue
        try:
            cleaned = cleanse.cleanse(_parsed(row, text))
        except Exception:  # the cleaner is the app's code: whatever it says, this posting is not converted
            log.warning("0196: the cleaner could not read the text of posting %s", posting_id, exc_info=True)
            failed += 1
            continue
        if _convert(bind, row, text, cleaned, cleanse.CLEANER_VERSION):
            converted += 1
    return converted, failed


def lost(bind) -> list[uuid.UUID]:
    """The ids of the postings whose column text has no home the readers find (`_survives`), read from the rows: the
    guard's check, made after `keep_the_text`. Nothing is written."""
    out: list[uuid.UUID] = []
    for posting_id in _holding(bind):
        row = bind.execute(sa.select(*_postings.c).where(_postings.c.id == posting_id)).one()
        if not _survives(bind, row, row.text):
            out.append(posting_id)
    return out


def upgrade() -> None:
    bind = op.get_bind()
    if "text" not in {c["name"] for c in sa.inspect(bind).get_columns("js_postings")}:
        return  # made from the models, or already dropped
    let_go = _let_go_holding(bind)
    if let_go:
        log.warning("0196: %d posting(s) whose text was let go still hold text in the column; it goes with it", let_go)
    converted, failed = keep_the_text(bind)
    if failed:
        raise RuntimeError(
            f"The old posting text was not dropped: {failed} posting(s) hold text that could not be given a raw row "
            "and a cleansed copy, and the text is kept as it is. Nothing was dropped. Restore the backup the update "
            "made, or send this message to be looked at.")
    gone = lost(bind)
    if gone:
        shown = ", ".join(str(i) for i in gone[:5])
        raise RuntimeError(
            f"The old posting text was not dropped: {len(gone)} posting(s) hold text that no cleansed copy the readers "
            f"use holds after the conversion (first ids: {shown}). Nothing was dropped and the conversion is undone. "
            "Restore the backup the update made, or send this message to be looked at.")
    if converted:
        log.info("0196: %d postings had their text entered as a raw row and a cleansed copy", converted)
    bind.execute(sa.text("ALTER TABLE js_postings DROP COLUMN text"))


def downgrade() -> None:
    pass
