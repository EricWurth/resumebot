"""A posting of a job system whose list carries the texts waits for its board's read (docs/PRD.md 28.8a; the owner,
2026-12-08: "yes, A and B").

A job system whose runbook asks its list for the descriptions (`read.fields` has a `text`) brings every listed
posting's text in the one request that reads the board. Reading those postings' texts one request at a time ahead of
the boards (`texts_first`, the step after the boards) would spend about a hundred an hour on what a board read gives in
bulk, and hold the boards back. So such a posting is left to its board until the board has been read with that list
since the posting last lacked a text, and is read one by one only when a board read left it without one (it is no
longer listed, or its item had no text).

What the rows already hold stands for "since": a board read that ended whole writes a mark in the employer's `sources`
(`MARK`: `since`, the first read of the board by a list that carries the texts, and `full_at`, the last read of the
whole board by it, not one of only what is new, and not one cut short). A posting first seen at or after `since` was
listed by a list that carried the text, so whatever that gave is all the list has; a posting first seen before it (or
of a board with no mark at all) waits until `full_at` says the whole board was read."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import Employer, JobPosting
from app.sites import registry

#: The mark in an employer's `sources` of the board reads that carried texts.
MARK = "list_text"


def carries(system: str | None) -> bool:
    """Whether the job system's runbook asks its list for the postings' texts (`read.fields` has a `text`)."""
    runbook = registry.get(system)
    return bool(runbook and runbook.read and "text" in (runbook.read.get("fields") or {}))


def _day(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def note_read(employer: Employer, now: datetime, *, whole: bool) -> None:
    """A board read ended well: say on the employer that its list was read with the texts, and, when `whole` (the whole
    board, not cut short), that every posting it still lists has had its text from the list. Nothing for a job system
    whose list carries none, and nothing written when the mark already says it."""
    if not carries(employer.ats):
        return
    sources = employer.sources or {}
    mark = dict(sources.get(MARK) or {})
    mark.setdefault("since", now.isoformat())
    if whole:
        mark["full_at"] = now.isoformat()
    if mark != sources.get(MARK):
        employer.sources = {**sources, MARK: mark}


def waits(employer: Employer, first_seen: datetime) -> bool:
    """Whether a posting first seen at `first_seen` waits for its board (see the module)."""
    if not carries(employer.ats):
        return False
    mark = (employer.sources or {}).get(MARK) or {}
    if mark.get("full_at"):
        return False
    since = _day(mark.get("since"))
    return since is None or first_seen < since


async def waiting_clause(session: AsyncSession, owner: str) -> ColumnElement | None:
    """The condition that leaves out the postings that wait for their board (`waits`), for a query of
    `JobPosting`; None when none do. Worked out from the employers of the job systems whose list carries the texts."""
    systems = [s for s in registry.order() if carries(s)]
    if not systems:
        return None
    rows = (await session.execute(select(Employer.id, Employer.ats, Employer.sources).where(
        Employer.owner == owner, Employer.ats.in_(systems)))).all()
    whole_board: list = []
    partly: list[ColumnElement] = []
    for employer_id, system, sources in rows:
        mark = (sources or {}).get(MARK) or {}
        if mark.get("full_at"):
            continue
        since = _day(mark.get("since"))
        if since is None:
            whole_board.append(employer_id)
        else:
            partly.append(and_(JobPosting.employer_id == employer_id, JobPosting.ats == system,
                               JobPosting.first_seen < since))
    held = [JobPosting.employer_id.in_(whole_board), *partly] if whole_board else partly
    return not_(or_(*held)) if held else None
