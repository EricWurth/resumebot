"""A site project that fails for the same reason three counted rounds in a row gets one review by a stronger agent, then
two rounds on its fix, then a rest (docs/PRD.md 29; the owner, 2026-12-01: "Rather than stopping ... designate an
oversight path. Escalate to a stronger agent for a single call"). The rule is `sites/oversight.py`; the check names its
cause (`site_check`) and the round's file routes on it. Made-up sites only."""

import inspect
import re
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import select

from app import db
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import door, hours
from app.sites import (
    agent_calls,
    autostart,
    check_flow,
    escalation,
    oversight,
    paging_check,
    resolution,
    site_check,
)
from app.sites.base import SITE_DOWN
from app.sites.models import Plan, PlanItemAction, PlanTask, PlanTaskStatus, Project
from tests.sites.builders import (
    SUMMARY,
    first_round,
    item,
    new_project,
    new_site,
    propose,
    revise,
    run_items,
    take,
)
from tests.support import OWNER, load_profile, save_settings

A, B, C = "Postings with no title", "Nothing came back", "Postings with no link"


@contextmanager
def _as(claim):
    token = door.caller.set(door.Caller(claim=claim))
    try:
        yield
    finally:
        door.caller.reset(token)


async def _finish_act(session, project, conn, act):
    """The scout ends Act: a review Act is taken by the session the app's claim was made for."""
    if (act.data or {}).get("oversight") and not act.data["oversight"].get("claim"):
        act.data = {**act.data, "oversight": {**act.data["oversight"], "claim": "claim-1"}}
    with _as((act.data or {}).get("oversight", {}).get("claim")):
        task = await take(session, project, conn)
    assert task.id == act.id
    await agent_calls.complete_act(session, project, task, conn.id, summary=SUMMARY, resolution=None)


async def _play(session, check_says, rounds, *, project=None, conn=None, start=0, skip=()):
    """Run one round for each entry of `rounds` (the differences the checks say, `{}` all on plan): the first from a
    fresh project (or `project`'s next plan), each ended by its Act. Returns `(project, plans, conn, acts)`."""
    from app.agents import roster

    project = project or await new_project(session)
    conn = conn or await roster.ensure_roster(session, OWNER)
    plans, acts = [], []
    if start:  # the round before ended in a review that is still open: its session finishes it
        open_act = await session.scalar(select(PlanTask).where(
            PlanTask.project_id == project.id, PlanTask.action == PlanItemAction.act,
            PlanTask.status == PlanTaskStatus.todo))
        if open_act is not None:
            await _finish_act(session, project, conn, open_act)
    for n, differences in enumerate(rounds, start=start):
        if n == 0:
            sent = await propose(session, project, item("a"), item("b"))
        else:
            sent = await revise(session, project, n, item("a"), item("b"))
        assert sent.started
        check_says.clear()
        check_says.update(differences)
        ends = {k: "done" if k not in differences else "the page said otherwise" for k in ("a", "b")}
        for task in (await session.scalars(select(PlanTask).where(
                PlanTask.plan_id == sent.plan.id, PlanTask.action == PlanItemAction.do))).all():
            if task.item_key in skip:
                task.status = PlanTaskStatus.skipped
        await session.flush()
        await run_items(session, project, conn, {k: v for k, v in ends.items() if k not in skip})
        made, why = await check_flow.advance_plan_checks(session, project, sent.plan)
        plans.append(sent.plan)
        if why != "act_ready":
            return project, plans, conn, acts
        acts.append(made)
        if n < start + len(rounds) - 1:
            await _finish_act(session, project, conn, made)
    return project, plans, conn, acts


async def _state(session, project, plan):
    from app.sites.records import report_for_version

    return await oversight.state(session, project, plan, await report_for_version(session, project.id, plan.version))


def _same(cause):
    return {"a": ("the page said otherwise", cause), "b": ("the page said otherwise", cause)}


# --- (a) three same-cause counted rounds give a review --------------------------------------------------------


async def test_three_counted_rounds_that_share_a_cause_give_a_review(js, check_says):
    async with db.session_factory()() as session:
        project, plans, _conn, acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        assert [await _state(session, project, p) for p in plans[:2]] == ["", ""]
        review = await oversight.review_act(session, project)  # made when the third report was written
        assert review is not None and review.id == acts[-1].id and review.plan_version == 3
        assert review.data["oversight"]["model"] == "claude-opus-5-5"
        assert review.data["oversight"]["causes"] == [A]
        assert [t.data.get("oversight") for t in acts[:2]] == [None, None]


async def test_two_rounds_with_one_cause_or_a_round_with_none_in_between_give_none(js, check_says):
    async with db.session_factory()() as session:
        project, plans, _conn, _acts = await _play(session, check_says, [_same(A), _same(A)])
        assert [await _state(session, project, p) for p in plans] == ["", ""]
    async with db.session_factory()() as session:
        # the middle round's checks name no cause (an older row), so it breaks the streak
        project, plans, _conn, _acts = await _play(
            session, check_says, [_same(A), {"a": "the page said otherwise", "b": "the page said otherwise"}, _same(A)])
        assert [await _state(session, project, p) for p in plans] == ["", "", ""]
        assert await oversight.review_act(session, project) is None


async def test_rounds_that_share_no_one_cause_give_none(js, check_says):
    async with db.session_factory()() as session:
        project, plans, _conn, _acts = await _play(session, check_says, [_same(A), _same(B), _same(A)])
        assert await _state(session, project, plans[-1]) == ""


async def test_a_round_with_several_causes_shares_any_one_of_them(js, check_says):
    async with db.session_factory()() as session:
        both = {"a": ("x", f"{A} + {B}"), "b": ("x", C)}
        project, plans, _conn, acts = await _play(
            session, check_says, [both, {"a": ("x", B), "b": ("x", B)}, {"a": ("x", f"{B} + {C}"), "b": ("x", A)}])
        assert acts[-1].data["oversight"]["causes"] == [B] and plans[-1].version == 3


# --- (b) a site-down round neither counts nor breaks the streak ----------------------------------------------


async def test_a_site_down_round_neither_counts_nor_breaks_the_streak(js, check_says):
    async with db.session_factory()() as session:
        down = {"a": ("the site did not answer", SITE_DOWN), "b": ("the site did not answer", SITE_DOWN)}
        project, plans, _conn, acts = await _play(session, check_says, [_same(A), _same(A), down, _same(A)])
        counted = await oversight.counted_rounds(session, project, plans[-1])
        assert [p.version for p in counted] == [1, 2, 4]
        review = await oversight.review_act(session, project)
        assert review is not None and review.plan_version == 4 and acts[-1].id == review.id


# --- (c) a round whose explore item never ran carries UNTRIED ---------------------------------------------------


async def test_a_round_whose_item_never_ran_carries_the_untried_cause(js, check_says):
    async with db.session_factory()() as session:
        project, plans, _conn, _acts = await _play(session, check_says, [{}], skip=("b",))
        assert await oversight.round_causes(session, project.id, plans[0]) == {oversight.UNTRIED}


async def test_three_rounds_in_which_an_item_never_ran_give_a_review(js, check_says):
    async with db.session_factory()() as session:
        project, plans, _conn, acts = await _play(session, check_says, [{}, {}, {}], skip=("b",))
        assert acts[-1].data["oversight"]["causes"] == [oversight.UNTRIED]


# --- (d) after a review: two rounds, then a rest, at most one review ------------------------------------------


async def test_after_a_review_the_first_failing_round_gives_none_and_the_second_a_rest(js, check_says):
    async with db.session_factory()() as session:
        project, plans, conn, _acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        more_project, more_plans, _c, _a = await _play(
            session, check_says, [_same(A), _same(B)], project=project, conn=conn, start=3)
        assert [await _state(session, project, p) for p in more_plans] == ["", "rest"]
        assert more_project.finished_at is not None, "the round's own step rested the project"
        assert project.finish_summary == oversight.RESTED_REASON and project.resolution["outcome"].startswith("Rested")
        assert plans  # the review's own round


async def test_a_round_that_names_no_cause_between_the_fix_rounds_gives_no_rest(js, check_says):
    async with db.session_factory()() as session:
        project, _plans, conn, _acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        _p, more, _c, _a = await _play(
            session, check_says, [{"a": "the page said otherwise", "b": "the page said otherwise"}, _same(A)],
            project=project, conn=conn, start=3)
        assert [await _state(session, project, p) for p in more] == ["", ""]
        assert project.finished_at is None


async def test_a_second_review_is_never_asked_for(js, check_says):
    async with db.session_factory()() as session:
        project, _plans, conn, _acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        _p, more, _c, _a = await _play(
            session, check_says, [{"a": "the page said otherwise", "b": "the page said otherwise"}, _same(C),
                                  _same(C), _same(C)], project=project, conn=conn, start=3)
        reviews = [t for t in (await session.scalars(select(PlanTask).where(
            PlanTask.project_id == project.id, PlanTask.action == PlanItemAction.act))).all()
            if (t.data or {}).get("oversight")]
        assert len(reviews) == 1 and more


# --- (e) an accepted verdict -----------------------------------------------------------------------------------


async def test_an_accepted_round_gives_none(js, check_says):
    async with db.session_factory()() as session:
        project, plan, _conn, _act = await first_round(session, check_says)
        assert await _state(session, project, plan) == ""


# --- (f) the history ----------------------------------------------------------------------------------------------


async def test_the_history_of_a_sixteen_round_project_fits_its_budget_and_keeps_the_newest_round_whole(js, check_says):
    await save_settings(OWNER, learn_rounds=40)
    async with db.session_factory()() as session:
        words = "x" * 190
        rounds = [{"a": (f"round {n} {words}", [A, B][n % 2]), "b": (words, [A, B][n % 2])} for n in range(16)]
        project, plans, _conn, _acts = await _play(session, check_says, rounds)
        rows = await oversight.history(session, project)
        assert len(str(rows)) <= oversight.HISTORY_BUDGET_CHARS + 2_000
        assert rows[0]["version"] == plans[-1].version, "newest first"
        assert {"version", "plan", "report", "findings", "causes", "items"} <= set(rows[0])
        assert [r["version"] for r in rows] == sorted((r["version"] for r in rows), reverse=True)
        assert rows[0]["items"] and all(set(i) == {"key", "status", "outcome"} for i in rows[0]["items"])
        assert rows[1].get("learned") == SUMMARY["learned"] and rows[1].get("next") == SUMMARY["next"]
        assert len(rows) < 16 or len(str(rows)) < oversight.HISTORY_BUDGET_CHARS


async def test_the_scouts_own_off_plan_reason_is_tagged_so_its_free_words_never_decide_the_cause():
    for reason in ("the page needed a login", "the listing was empty today"):
        found = await site_check.site_check(None, None, {"item": {"status": "off_plan", "outcome_reason": reason}})
        assert found["cause"] == site_check.ITEM_OFF_PLAN and found["found"][0]["what"] == reason
        assert found["difference"] == reason


def test_a_paging_finding_is_tagged_with_its_fixed_sentence_and_no_sentence_has_a_plus_in_it():
    found = paging_check.findings(paging_check.SEARCH, paging_check.REPEATS, False, 10, 10)
    assert {f["what"] for f in found} == {paging_check.PAGING_REPEATS, paging_check.SEARCH_DOES_NOT_NARROW}
    assert site_check._result(found, 20)["cause"] == " + ".join(sorted({f["what"] for f in found}))
    sentences = re.findall(r'_finding\(\s*"([^"]+)"', inspect.getsource(site_check))
    sentences += [paging_check.PAGING_REPEATS, paging_check.PAGING_STOPS_EARLY, paging_check.SEARCH_DOES_NOT_NARROW]
    assert sentences and not [s for s in sentences if " + " in s], sentences


# --- (h) a rested project is started fresh on a later day ---------------------------------------------------------


async def _rested(session, check_says):
    project, _plans, _conn, _acts = await _play(session, check_says, [_same(A)])
    await escalation.end_project(session, project, oversight.RESTED_REASON, ending=resolution.RESTED)
    return project


async def test_a_project_that_rested_gets_a_fresh_one_at_the_first_ticked_hour_of_a_later_day(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project = await _rested(session, check_says)
        site = await session.get(type(await new_site(session, "https://other.example.test/")), project.site_id)
        settings = (await profile_store.current(session, OWNER)).settings
        tick = hours.later_day_tick(settings, "scout_boards", project.finished_at)
        assert await autostart._why_project(session, site, settings=settings, now=project.finished_at) is None
        assert await autostart._why_project(session, site, settings=settings, now=tick - timedelta(minutes=1)) is None
        found = await autostart._why_project(session, site, settings=settings, now=tick)
        assert found == (autostart.RESTED, None)


async def test_a_project_the_owner_stopped_is_not_started_again_by_itself(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, _plans, _conn, _acts = await _play(session, check_says, [_same(A)])
        await escalation.stop_for_good(session, project)
        site = await session.get(type(await new_site(session, "https://other.example.test/")), project.site_id)
        settings = (await profile_store.current(session, OWNER)).settings
        later = hours.later_day_tick(settings, "scout_boards", project.finished_at) + timedelta(days=3)
        assert await autostart._why_project(session, site, settings=settings, now=later) is None


async def test_the_fresh_project_is_told_what_the_review_said(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, _plans, conn, acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        await _finish_act(session, project, conn, acts[-1])
        await escalation.end_project(session, project, oversight.RESTED_REASON, ending=resolution.RESTED)
        words = await oversight.fresh_start_words(session, project)
        assert words.startswith("An earlier project on this site rested after a stronger review. It said: ")
        assert SUMMARY["learned"] in words and SUMMARY["next"] in words and len(words) <= 1_000


# --- (h2) the owner's round limit counts across rests -----------------------------------------------------------------


async def test_learn_rounds_counts_across_a_run_of_rested_projects(js, check_says):
    await save_settings(OWNER, learn_rounds=6)
    async with db.session_factory()() as session:
        first, _plans, _conn, _acts = await _play(
            session, check_says, [_same(A), _same(B), _same(A), _same(B), _same(A)])
        await escalation.end_project(session, first, oversight.RESTED_REASON, ending=resolution.RESTED)
        fresh = await _fresh_for(session, first)
        assert await oversight.carried_rounds(session, fresh) == 5
        _p, plans, conn, _a = await _play(session, check_says, [_same(C)], project=fresh)
        sent = await revise(session, fresh, 1, item("a"), item("b"))
        assert not sent.started, "5 rounds before the rest and 1 since are 6: the second round is over the limit"
        assert fresh.finished_at is not None


async def _fresh_for(session, rested):
    from app.sites import projects

    return await projects.create_project(session, OWNER, rested.site_id, "Learn it again", "Its listings can be read",
                                         created_by="you")


async def _plan_of(session, project, version):
    return await session.scalar(select(Plan).where(Plan.project_id == project.id, Plan.version == version))


async def test_a_project_that_ended_another_way_breaks_the_run_of_rested_ones(js, check_says):
    await save_settings(OWNER, learn_rounds=6)
    async with db.session_factory()() as session:
        first, _plans, _conn, _acts = await _play(session, check_says, [_same(A), _same(B), _same(A)])
        await escalation.stop_for_good(session, first)  # stopped by the owner: not a rest
        fresh = await _fresh_for(session, first)
        plan = await _plan_of(session, first, 1)
        assert await oversight.carried_rounds(session, fresh) == 0
        assert plan is not None


# --- (i) who may take the review -------------------------------------------------------------------------------------


async def test_a_review_act_is_taken_only_by_the_session_the_claim_was_made_for(js, check_says):
    async with db.session_factory()() as session:
        project, _plans, _conn, acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        review = acts[-1]
        ordinary = acts[0]
        with _as(None):
            assert oversight.may_take(review) is False and oversight.may_take(ordinary) is True
        with _as("c-1"):
            assert oversight.may_take(review) is False
        review.data = {**review.data, "oversight": {**review.data["oversight"], "claim": "c-1"}}
        with _as("c-1"):
            assert oversight.may_take(review) is True
        with _as("c-2"):
            assert oversight.may_take(review) is False


async def test_a_claim_for_the_site_session_while_the_review_waits_records_its_id_over_any_earlier_one(js, check_says):
    from types import SimpleNamespace

    async with db.session_factory()() as session:
        project, _plans, _conn, acts = await _play(session, check_says, [_same(A), _same(A), _same(A)])
        review = acts[-1]
        await oversight.record_claim(session, OWNER, SimpleNamespace(id="claim-1", items=[str(project.id)]))
        assert review.data["oversight"]["claim"] == "claim-1"
        await oversight.record_claim(session, OWNER, SimpleNamespace(id="claim-2", items=[str(project.id)]))
        assert review.data["oversight"]["claim"] == "claim-2"
        from app.sites import projects

        other = await projects.create_project(
            session, OWNER, (await new_site(session, "https://elsewhere.example.test/")).id, "Another", "Its listings",
            created_by="you")
        await oversight.record_claim(session, OWNER, SimpleNamespace(id="claim-3", items=[str(other.id)]))
        assert review.data["oversight"]["claim"] == "claim-2"
        assert isinstance(project, Project)
