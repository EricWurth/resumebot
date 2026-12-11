"""Figure `rescore` (docs/PRD.md path 50.5, measure G11): what a re-check of the roles did after a profile edit or a
release: how many it checked, how many changed stage, how long it took and how many waited. Door only: the one
Activity row at its end is the owner's surface. Every name, number and place is made up."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.figures import rescore
from app.jobsearch.gating import regate
from app.jobsearch.models import Opportunity
from app.jobsearch.work import day_tally
from app.models.work import TrailEvent
from tests.support import FIVE, OWNER, POSTING_WORDS, load_profile

NOW = datetime.now(UTC)
GATES = {"location": {"remote": {"on": True}, "hybrid": {"on": True, "locations": ["Oakfield"]},
                      "in_person": {"on": True, "locations": ["Oakfield"]}}}
SAVED = "Hard pass version 2 was saved"
STALE = "Some stops were judged under an older Hard pass than the one in force"


async def make_role(session, name: str, *, remote: bool) -> Opportunity:
    role = Opportunity(
        owner=OWNER, slug=name, company=name, title="Programs Lead", origin="scout", fit=3,
        match_key=f"{name}|programs lead", status=stages.FIRST_IMPRESSION, found=NOW.date(),
        url=f"https://jobs.example.test/{name}", description=POSTING_WORDS, source_kind="employer", sourced_at=NOW,
        source_url=f"https://jobs.example.test/{name}",
        location="Remote, US" if remote else "US, OH, Riverton", move_type="remote" if remote else "hybrid")
    session.add(role)
    await session.flush()
    return role


async def three_roles(session) -> None:
    await load_profile(session, OWNER, scoring=FIVE, gates=GATES)
    await make_role(session, "Fabrikam", remote=True)
    await make_role(session, "Contoso", remote=True)
    await make_role(session, "Northwind", remote=False)
    await session.commit()


async def door() -> dict | None:
    async with db.session_factory()() as session:
        got = await rescore.section(session, OWNER, NOW.date(), NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    return None if got is None else got.door


async def lines() -> list[TrailEvent]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(TrailEvent).where(TrailEvent.event == rescore.EVENT))).all())


async def test_a_pass_over_three_roles_of_which_one_moves_records_it_and_says_so_once(js):
    day_tally.reset()
    async with db.session_factory()() as session:
        await three_roles(session)
        await regate.run(session, OWNER, cause=SAVED)
        await session.commit()
    got = await door()
    assert got is not None and len(got["passes"]) == 1
    one = got["passes"][0]
    assert one["trigger"] == "profile edit" and one["finished"] is True and one["roles"] == 3
    assert one["moved"] == {"first_impression->gated_out": 1} and one["backlog_peak"] == 3
    said = await lines()
    assert len(said) == 1
    assert said[0].sentence.startswith("Re-scored 3 roles after your profile edit: 1 moved stage")
    async with db.session_factory()() as session:
        tally = await day_tally.read(session, OWNER, rescore.day_of(NOW))
    assert tally["sums"]["rescore:roles"] == 3 and tally["sums"]["rescore:moved"] == 1


async def test_a_pass_cut_by_an_engine_stop_is_shown_unfinished_and_never_counted_done(js):
    day_tally.reset()
    async with db.session_factory()() as session:
        await three_roles(session)
        token = regate._halt_when.set(lambda: True)
        try:
            report = await regate.run(session, OWNER, cause=SAVED)
        finally:
            regate._halt_when.reset(token)
        await session.commit()
    assert report.halted
    one = (await door())["passes"][0]
    assert one["finished"] is False and one["roles"] is None and one["moved"] == {}
    assert await lines() == []
    async with db.session_factory()() as session:
        tally = await day_tally.read(session, OWNER, rescore.day_of(NOW))
    assert "rescore:roles" not in tally["sums"]


async def test_a_dry_run_records_nothing(js):
    async with db.session_factory()() as session:
        await three_roles(session)
        await regate.run(session, OWNER, cause=SAVED, dry_run=True)
        await session.commit()
    assert await door() is None and await lines() == []


async def test_the_cause_names_the_trigger():
    assert rescore.trigger_of(SAVED) == "profile edit"
    assert rescore.trigger_of(STALE) == "release"
    assert rescore.trigger_of("Claude asked for the gates to be checked again on demand") == "owner"


async def test_a_day_with_no_pass_says_nothing(js):
    assert await door() is None

