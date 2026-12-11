"""What marks a posting as stopped by the filter (docs/PRD.md 30.2): open, filtered, with a reason, and no role made
from it (`stopped_where`), and the words the Gated out column says when the title check stopped it."""

from sqlalchemy import exists, func, select

from app.jobsearch import stages
from app.jobsearch.models import JobPosting, Opportunity

#: What a posting the title check stopped says, in the Gated out column.
TITLE_DID_NOT_MATCH = "Title didn't match your role tabs"


def stopped_where(owner: str):
    """The postings that are stopped: open, filtered, with a reason, and not a role."""
    return (JobPosting.owner == owner, JobPosting.is_open, JobPosting.filtered_at.is_not(None),
            JobPosting.filtered_by.is_not(None), JobPosting.opportunity_id.is_(None))



async def counts(session, owner: str) -> dict[str, dict[str, int]]:
    """How many each line of Hard pass stopped, by the line's id: `roles` (Gated out by it) and `postings` (stopped by
    it and no role made of them), each counted once and only while open: a role whose posting is closed or not
    checked, and a posting that is, are left out. A role is credited to the first line it failed. One function for
    the page's per-row numbers, so the two units are never mixed in one figure."""
    closed_posting = exists().where(JobPosting.opportunity_id == Opportunity.id, ~JobPosting.is_open)
    roles = (await session.execute(
        select(Opportunity.screened_out_gate_id, func.count()).where(
            Opportunity.owner == owner, Opportunity.status == stages.GATED_OUT,
            Opportunity.screened_out_gate_id.is_not(None), ~closed_posting)
        .group_by(Opportunity.screened_out_gate_id))).tuples().all()
    postings = (await session.execute(
        select(JobPosting.stop_gate_id, func.count()).where(
            JobPosting.owner == owner, JobPosting.is_open, JobPosting.stop_gate_id.is_not(None),
            JobPosting.opportunity_id.is_(None)).group_by(JobPosting.stop_gate_id))).tuples().all()
    return {"roles": {line: n for line, n in roles if line is not None},
            "postings": {line: n for line, n in postings if line is not None}}
