"""What a test asks of the two text layers (docs/PRD.md 58): a posting's text is its raw rows' (a read writes the raw
row and the cleansed copy that follows; the posting has no `text` column since migration 0196), and a role's text is
its own description or the copy of the posting it names (`Opportunity.text_posting_id`). The helpers answer "what text
does it hold" whichever layer says it, so a test that is about something else does not care which."""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import hold, raw_copies
from app.jobsearch.postings import text as posting_text

_HELD = "held_text"


def holding(posting: JobPosting, text: str | None) -> JobPosting:
    """`posting`, marked to hold `text` once `enter_texts` writes it: a posting has no text of its own, so a test that
    wants one made says which and has the raw row and the cleansed copy written, as a read writes them."""
    posting.__dict__[_HELD] = text
    return posting


async def enter_texts(session, *postings: JobPosting, now: datetime | None = None) -> None:
    """Flush the session and enter the text each posting was marked to hold (`holding`) as its raw row and cleansed
    copy (`hold.hold`), dated by the posting's own `detail_at` when it has one. A posting marked with no text gets none.
    With no postings named, the marked postings the session is about to add."""
    postings = postings or tuple(o for o in session.new if isinstance(o, JobPosting) and _HELD in o.__dict__)
    await session.flush()
    for posting in postings:
        text = posting.__dict__.pop(_HELD, None)
        if text and text.strip():
            await hold.hold(session, posting, hold.plain("code:text"), put=hold.Put(text, posting.detail_at),
                            now=now or posting.detail_at or datetime.now(UTC))


async def raw_text_of(session, posting: JobPosting) -> str:
    """The text the posting holds in its raw rows; "" when none."""
    return await raw_copies.raw_text(session, posting)


async def raw_texts(rows: Iterable[JobPosting]) -> dict[str, str]:
    """`raw_text_of` for each posting, by `ext_id`, in a session of its own."""
    async with db.session_factory()() as session:
        return {p.ext_id: await raw_text_of(session, p) for p in rows}


async def posting_texts() -> dict[str, str]:
    """Every posting's text by `ext_id`."""
    async with db.session_factory()() as session:
        return {p.ext_id: await raw_text_of(session, p) for p in (await session.scalars(select(JobPosting))).all()}


async def role_text(role_id: uuid.UUID) -> str:
    """The text the role holds, stripped: its own description or its posting's copy ("" when none)."""
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id, populate_existing=True)
        return await posting_text.own_text(session, role)


def list_carries_texts(monkeypatch, system: str) -> None:
    """Read the list of the job system `system` as one that carries each posting's text (most systems' lists do). The
    shipped runbook of the system the tests stand on no longer asks its list for the texts (docs/PRD.md 28.8a, 2.38.0),
    and these tests are about an item a list gave with its text."""
    reader = adapters.ADAPTERS[system]
    fields = {**reader.feed.fields, "text": {"html": "content"}, "department": "departments.0.name"}
    monkeypatch.setattr(reader, "feed", reader.feed.model_copy(update={"fields": fields}))
