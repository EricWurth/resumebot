"""Builders the quiet-rule, browser-queue and cooperation tests share: an employer on the example system, a role, and a
posting of one. Synthetic data only: every employer, title and address is made up (reserved example domains)."""

from datetime import UTC, datetime

from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import JobPosting, Opportunity
from tests.support import EXAMPLE_SYSTEM, OWNER

#: The first read saw the postings; the read that found them gone came three days later (owner days are UTC there).
SEEN = datetime(2026, 10, 9, 5, 0, tzinfo=UTC)
READ = datetime(2026, 10, 12, 5, 0, tzinfo=UTC)
TITLE = "Operations Analyst"


async def _employer(session, name: str = "Acme", system: str = EXAMPLE_SYSTEM):
    employer = await employers.find_or_make(session, OWNER, name)
    employer.ats, employer.board = system, {"slug": name.lower()}
    await session.flush()
    return employer


def _role(slug: str, status: str = stages.APPLIED, **more) -> Opportunity:
    return Opportunity(
        owner=OWNER, slug=slug, company=more.pop("company", "Acme"), title=more.pop("title", TITLE), status=status,
        match_key=f"acme|{slug}", origin="scout", fit=3, **more)


def _posting(employer_id, ext_id: str, *, system: str = EXAMPLE_SYSTEM, role: Opportunity | None = None,
             closed: datetime | None = None, not_checked: datetime | None = None, **more) -> JobPosting:
    company = more.pop("company", "Acme")
    title = more.pop("title", TITLE)
    more.setdefault("url", f"https://boards.example.test/acme/jobs/{ext_id}")
    return JobPosting(
        owner=OWNER, employer_id=employer_id, ats=system, ext_id=ext_id, company=company, title=title,
        match_key=match_key(company, title), first_seen=SEEN, last_seen=SEEN, links=more.pop("links", []),
        closed_at=closed, not_checked_at=not_checked, opportunity_id=role.id if role else None, **more)
