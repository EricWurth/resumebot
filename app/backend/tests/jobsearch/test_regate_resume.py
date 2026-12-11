"""The re-gate that keeps the log current skips what is closed, resumes instead of repeating, and is not a start-up
step (the owner, 2026-11-18: "Any edit to hard gates shouldn't check anything already closed."; docs/PRD.md 39.14,
39.25). Found on a live update: the start re-judged every posting and every Gated out role, minutes of work before the
engine served, and a killed start left the same work for the next. Everything here is made up."""

import asyncio
from datetime import timedelta

from sqlalchemy import select, update

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.gating import regate, sift
from app.jobsearch.loops import startup
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import index
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import keep_current
from tests.jobsearch.test_keep_current import NOW, gates, posting, role, stopped_pay
from tests.support import OWNER, load_profile

CLOSED = NOW - timedelta(days=3)
#: What the pay gate says of a stop under version 2 (the lowest pay 50,000), word for word, as a full run restates it.
CURRENT_WORDS = "Pay must be at least $50,000 a year, on the posted maximum."


async def _profile_two() -> None:
    """Hard pass at version 2 (the lowest pay 50,000) after a version 1 (95,000) that stops are left over from."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(95_000), scoring={"asks": []})
        await profile_store.save(session, OWNER, "gates", gates(50_000), by="test")
        await session.commit()


def _stop_under(version: int) -> dict:
    return {"filtered_by": "Pay must be at least $95,000 a year.", "judged_by": "gate", "judged_by_version": version,
            "stop_gate": "compensation", "stop_gate_id": "compensation", "stop_hard_pass": version}


async def _postings() -> dict[str, JobPosting]:
    async with db.read_session_factory()() as session:
        return {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}


async def _roles() -> dict[str, Opportunity]:
    async with db.read_session_factory()() as session:
        return {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}


async def test_a_closed_posting_is_not_judged_by_a_regate_and_not_counted_as_stale_but_an_open_one_is(js):
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([
            posting(fab, "open-stale", 80_000, **_stop_under(1)),
            posting(fab, "closed-stale", 80_000, closed_at=CLOSED, **_stop_under(1)),
            posting(fab, "open-pass", 40_000, route="roles"),
            posting(fab, "closed-pass", 40_000, route="roles", closed_at=CLOSED),
        ])
        await session.commit()
        assert await regate.stale(session, OWNER) == 1, "only the open stop under the older Hard pass is counted"
        report = await regate.run(session, OWNER, cause="a test")
        await session.commit()
    assert report.postings == 2, "the closed ones were not read"
    rows = await _postings()
    assert rows["open-stale"].filtered_by is None, "an open stop that no longer holds is released"
    assert rows["open-pass"].filtered_by is not None, "an open posting a gate stops now is stopped"
    assert (rows["closed-stale"].filtered_by, rows["closed-stale"].stop_hard_pass) == (_stop_under(1)["filtered_by"], 1)
    assert rows["closed-pass"].filtered_by is None, "a closed posting is left exactly as it was"


async def test_a_gated_out_role_whose_postings_are_all_closed_is_not_judged_nor_counted(js):
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([role(slug, stages.GATED_OUT, 80_000, **stopped_pay(1)) for slug in
                         ("closed", "listed", "mixed", "none")])
        await session.flush()
        ids = {r.slug: r.id for r in (await session.scalars(select(Opportunity))).all()}
        session.add_all([
            posting(fab, "c1", 80_000, opportunity_id=ids["closed"], closed_at=CLOSED),
            posting(fab, "l1", 80_000, opportunity_id=ids["listed"]),
            posting(fab, "m1", 80_000, opportunity_id=ids["mixed"], closed_at=CLOSED),
            posting(fab, "m2", 80_000, opportunity_id=ids["mixed"]),
        ])
        await session.commit()
        assert await regate.stale(session, OWNER) == 3, "the role whose postings are all closed is not counted"
        report = await regate.run(session, OWNER, cause="a test")
        await session.commit()
    roles = await _roles()
    assert (roles["closed"].status, roles["closed"].screened_out_hard_pass) == (stages.GATED_OUT, 1), "left as it was"
    for slug in ("listed", "mixed", "none"):
        assert roles[slug].status == stages.FIRST_IMPRESSION, f"{slug}: still listed, or no posting, so it is judged"
    assert report.roles == 3


async def test_a_closed_posting_that_comes_back_open_is_judged_then_by_the_one_gate_check(js):
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([posting(fab, "back", 80_000, closed_at=CLOSED, **_stop_under(1)),
                         posting(fab, "owners", 80_000, closed_at=CLOSED, owner_override=True, **_stop_under(1)),
                         posting(fab, "closed", 80_000, closed_at=CLOSED, **_stop_under(1))])
        await session.commit()
    async with db.session_factory()() as session:
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        index._reopened(rows["back"])
        index._reopened(rows["owners"])
        await session.commit()
        assert rows["back"].closed_at is None and rows["back"].filtered_at is None, "it waits for the filter again"
        assert rows["owners"].filtered_by is not None, "a posting the owner asked to read anyway is not the filter's"
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), NOW, only=[rows["back"].id])
        await session.commit()
    rows = await _postings()
    assert (rows["back"].filtered_by, rows["back"].route) == (None, "roles"), "judged under the gates in force"
    assert rows["closed"].filtered_by is not None and rows["closed"].closed_at is not None, "a closed one is left"


async def test_the_start_does_not_re_gate_and_asking_twice_for_the_background_run_makes_one(js, monkeypatch):
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add(posting(fab, "stale", 80_000, **_stop_under(1)))
        await session.commit()
        called: list[str] = []

        async def refused(*args, **kwargs):
            called.append("catch_up")

        monkeypatch.setattr(regate, "catch_up", refused)
        await startup.run_startup_fixups(session, OWNER)
        await session.commit()
        assert called == [], "no start-up step re-gates: the engine serves first"
    release, runs = asyncio.Event(), []

    async def held(session, owner, *, stop=None):
        runs.append(owner)
        await release.wait()
        return {"gates": None, "scores": None}

    monkeypatch.setattr(keep_current, "run", held)
    first, second = keep_current.start_background(OWNER), keep_current.start_background(OWNER)
    assert first is second, "one run, however many asks"
    release.set()
    await first
    assert runs == [OWNER]
    assert keep_current.start_background(OWNER) is not first, "once it is done a later ask is a run of its own"
    await asyncio.sleep(0)


async def _log(stale: int, current: int, passed: int = 0) -> None:
    """`stale` open stops under Hard pass 1 that version 2 no longer holds, `current` open stops under version 2 that
    hold, and `passed` open postings that pass."""
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([posting(fab, f"stale{n}", 80_000, **_stop_under(1)) for n in range(stale)])
        session.add_all([posting(fab, f"current{n}", 30_000, **{**_stop_under(2), "filtered_by": CURRENT_WORDS})
                         for n in range(current)])
        session.add_all([posting(fab, f"pass{n}", 80_000, route="roles") for n in range(passed)])
        await session.commit()


async def test_a_catch_up_judges_only_what_is_not_under_the_hard_pass_in_force_and_a_second_judges_nothing(js):
    await _log(stale=3, current=7)
    async with db.session_factory()() as session:
        report = await regate.catch_up(session, OWNER)
        await session.commit()
    assert report is not None and report.postings == 3, "3 stale of 10, so 3 were judged, not 10"
    rows = await _postings()
    assert all(rows[f"stale{n}"].filtered_by is None for n in range(3))
    assert all(rows[f"current{n}"].filtered_by == CURRENT_WORDS for n in range(7)), "a current stop is not touched"
    turns: list[float] = []
    db.turn_watchers.append(turns.append)
    try:
        async with db.session_factory()() as session:
            again = await regate.catch_up(session, OWNER)
            assert again is None, "nothing is stale now"
            assert await keep_current.run(session, OWNER) == {"gates": None, "scores": None}
    finally:
        db.turn_watchers.remove(turns.append)
    assert turns == [], "a second run judges nothing and takes no writer's turn"


async def test_a_run_told_to_stop_ends_after_the_slice_it_committed_and_the_next_finishes(js, monkeypatch):
    monkeypatch.setattr(regate, "CHUNK", 2)
    await _log(stale=6, current=0)
    asked: list[int] = []

    def stop() -> bool:
        asked.append(1)  # asked after the page is read (1), then after each slice that is committed
        return len(asked) >= 2

    async with db.session_factory()() as session:
        report = await regate.catch_up(session, OWNER, stop=stop)
        await session.commit()
    assert report is not None and report.halted
    released = sum(1 for p in (await _postings()).values() if p.filtered_by is None)
    assert released == 2, "the one slice before the stop is committed, no more"
    async with db.session_factory()() as session:
        assert await regate.stale(session, OWNER) == 4, "the rest is found again"
        done = await regate.catch_up(session, OWNER)
        await session.commit()
        assert done is not None and not done.halted and done.postings_released == 4, "it finishes what is left"
        assert await regate.stale(session, OWNER) == 0
    assert all(p.filtered_by is None for p in (await _postings()).values())


def _shape(posts: dict[str, JobPosting], roles: dict[str, Opportunity]) -> dict:
    return {
        "postings": {k: (p.filtered_by, p.stop_gate, p.stop_hard_pass, p.route, p.judged_by) for k, p in posts.items()},
        "roles": {k: (r.status, r.screened_out_by, r.screened_out_gate_id, r.screened_out_hard_pass)
                  for k, r in roles.items()}}


async def test_a_catch_up_over_a_mixed_set_ends_where_a_full_run_ends_over_the_same_open_set(js):
    await _profile_two()
    async with db.session_factory()() as session:
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add_all([
            posting(fab, "stale-released", 80_000, **_stop_under(1)),
            posting(fab, "stale-kept", 30_000, **_stop_under(1)),
            posting(fab, "stale-none", 80_000, filtered_by="Pay must be at least $95,000 a year.", judged_by="gate"),
            posting(fab, "current", 30_000, **{**_stop_under(2), "filtered_by": CURRENT_WORDS}),
            posting(fab, "passes", 80_000, route="roles"),
            posting(fab, "newly-stopped", 30_000, route="roles"),
            posting(fab, "closed", 80_000, closed_at=CLOSED, **_stop_under(1)),
        ])
        session.add_all([
            role("back", stages.GATED_OUT, 80_000, **stopped_pay(1)),
            role("still", stages.GATED_OUT, 30_000, **stopped_pay(1)),
            role("held", stages.GATED_OUT, 30_000, **stopped_pay(2)),
            role("found", stages.SECOND_IMPRESSION, 200_000),
            role("too-low", stages.SECOND_IMPRESSION, 30_000),
        ])
        await session.commit()
    before = _shape(await _postings(), await _roles())
    async with db.session_factory()() as session:
        await regate.run(session, OWNER, cause="a full run")
        await session.commit()
    full = _shape(await _postings(), await _roles())
    assert full != before
    async with db.session_factory()() as session:  # put every row back as it was, then resume
        for key, (by, gate, version, route, judged_by) in before["postings"].items():
            await session.execute(update(JobPosting).where(JobPosting.ext_id == key).values(
                filtered_by=by, stop_gate=gate, stop_hard_pass=version, route=route, judged_by=judged_by,
                stop_gate_id=gate, judged_by_version=version, filtered_at=NOW))
        for key, (status, by, gate_id, version) in before["roles"].items():
            await session.execute(update(Opportunity).where(Opportunity.slug == key).values(
                status=status, screened_out_by=by, screened_out_gate_id=gate_id, screened_out_hard_pass=version))
        await session.commit()
    assert _shape(await _postings(), await _roles())["roles"] == before["roles"]
    async with db.session_factory()() as session:
        report = await regate.catch_up(session, OWNER)
        await session.commit()
    assert report is not None
    resumed = _shape(await _postings(), await _roles())
    differs = {(kind, key): (full[kind][key], resumed[kind][key]) for kind in full for key in full[kind]
               if full[kind][key] != resumed[kind][key]}
    assert not differs, "a resumed run ends in the state a full run reaches"
