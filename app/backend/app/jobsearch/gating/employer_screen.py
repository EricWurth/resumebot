"""The employer screen (the owner, 2026-11-25: "USUALLY on a job board the company name is shown alongside the title.
Can we filter on that?"; "yes build it"; PRD 30.1 step 3b): a posting read from a job board whose company is an employer
whose own board the night reads is stored, stopped with its reason, and not read further: its page is not opened, no
role is made from it and no browser item is queued for it. The employer's own board gives the same posting, with its
own text.

**One check for every job board.** `read_employers` is the set (the night's own: `sites/read_set.py`, less a gated
employer and one whose host or job system is stopped or resting at that moment), asked by name or alias with the
employers' own normaliser (`gating.EmployerIndex`). The large board's signed-in reader, the sift (every posting a job
board brought, whoever read it), the recipes' detail reads and the browser's handed-back cards all ask it.

**What is a job board's posting** (`from_a_board`): one read through a job site's skill or the owner's browser
(`ats.JOB_SITE`, `ats.BROWSER`), never the employer's own board, a job system's board, a role's posting (`ats.OF_ROLES`)
or one the owner asked to read anyway. A posting whose `employer_id` is the matched employer's own is the employer's
board and is never screened.

**What it never does.** It never drops a posting: the stop is stored with its reason (`REASON`) so the row shows where
it went. It decides again every night from that night's state (`read_employers`): a stop made does not follow the
employer's board when it later fails, is stopped or is switched off. It is not a gate of Hard pass: a re-gate keeps
a stop whose employer's board is still read and releases one whose board is not (`regate.py`), so no role is lost on
both paths."""

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import ats
from app.jobsearch.fetch import host_stops
from app.jobsearch.gating.check import EmployerIndex, Stop
from app.jobsearch.models import Employer
from app.jobsearch.states import StopGate, StopStep
from app.sites import read_set

#: The id of the line (`js_postings.stop_gate_id`), and what a stop says of itself, in the owner's words.
LINE = "employer_board"
REASON = "its employer's own board is read"
SAYS = "Its employer's own board is read."
#: A posting's `ats` when it was read from a job board, not from an employer's own: a job site's skill or the owner's
#: browser (`ats.JOB_SITE`, `ats.BROWSER`).
JOB_BOARDS = (ats.BROWSER, ats.JOB_SITE)


def from_a_board(posting) -> bool:
    """Whether a posting was read from a job board and the owner did not ask to read it anyway."""
    return getattr(posting, "ats", None) in JOB_BOARDS and not getattr(posting, "owner_override", False)


class ReadEmployers:
    """The employers whose own board is read tonight, asked by a company's name or alias."""

    def __init__(self, rows: Iterable[Employer] = ()) -> None:
        self.rows = list(rows)
        # asked by a company's name alone: no group's board is looked at
        self.index = EmployerIndex(self.rows, boards=())

    def __bool__(self) -> bool:
        return bool(self.rows)

    def find(self, company: str | None) -> Employer | None:
        return self.index.find(company)

    def covers(self, company: str | None, employer_id: uuid.UUID | None = None) -> bool:
        """Whether a job board's posting of this company is one of an employer whose own board is read. `employer_id`
        is the source the posting came from: the employer's own board is never screened."""
        found = self.index.find(company)
        return found is not None and found.id != employer_id

    def screens(self, posting) -> bool:
        """Whether this posting is one a job board brought of an employer whose own board is read."""
        return bool(self.rows) and from_a_board(posting) and self.covers(
            getattr(posting, "company", None), getattr(posting, "employer_id", None))


def stop_of(company: str | None) -> Stop:
    """The stop of a screened posting: made by code, of the step of the gates, as a stop that says where it went."""
    return Stop(step=StopStep.GATE, gate=StopGate.SITE, gate_id=LINE, says=SAYS, fact=company or "",
                posting_words=REASON, role_words=f"{SAYS.rstrip('.')} ({company})." if company else SAYS)


async def read_employers(session: AsyncSession, owner: str, *, now: datetime | None = None) -> ReadEmployers:
    """The employers whose own board is read tonight: the night's set (`read_set.employers`), not gated, and whose board
    is not on a host stopped or resting now (`host_stops.stopped_reason`: a refusal's stop, a soft limit's rest, a
    runbook that did not load). A job system the owner switched off, or a site with no skill that works, is not in the
    night's set. A board with no address on record stands."""
    watched = [e for e in await read_set.employers(session, owner) if not e.gated]
    addresses = await read_set.board_addresses(session, owner, [e.id for e in watched])
    return ReadEmployers(e for e in watched if not (
        (url := addresses.get(e.id)) and host_stops.stopped_reason(url, now)))
