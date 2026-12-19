"""The start's step "employer records" asks for the writer's turn only when a role can be linked: a role whose company
keys to nothing (a name that is all parenthesis) can never be linked, so it is left out by the look on a reader, and a
start with only such roles waits for no turn. Made-up data only."""

from datetime import date

from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer, Opportunity
from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import OWNER, load_profile


async def _roles(*companies: str) -> None:
    """One role per company, each committed on its own so each has its own `created_at`, in the order given."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        for n, company in enumerate(companies):
            session.add(Opportunity(owner=OWNER, slug=f"r{n}", company=company, title=f"Lead {n}", fit=3,
                                    origin="tracker", match_key=f"r{n}|lead", status="second_impression",
                                    found=date.today()))
            await session.commit()


async def test_a_role_whose_company_keys_to_nothing_takes_no_writer_turn_at_settle(js):
    await _roles("(Retail)")
    async with db.session_factory()() as session:
        with turns_recorded() as turns:
            result = await employers.settle(session, OWNER)
    assert result == {"linked": 0}
    assert not turns.waits and not turns.ends, "settle asked for the writer's turn for a role that cannot be linked"


async def test_two_names_sharing_a_key_are_still_named_by_the_older_role_beside_one_that_cannot_be_linked(js):
    await _roles("(Retail)", "Globex Inc.", "GLOBEX", "Initech")
    async with db.session_factory()() as session:
        assert await employers.link_roles(session, OWNER) == 3
        await session.commit()
        names = {e.name for e in (await session.scalars(select(Employer))).all()}
        roles = {r.company: r.employer_id for r in (await session.scalars(select(Opportunity))).all()}
    assert names == {"Globex Inc.", "Initech"}
    assert roles["(Retail)"] is None
    assert roles["Globex Inc."] == roles["GLOBEX"] is not None
