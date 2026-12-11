"""Agent Settings, the rest (docs/PRD.md 16.6; the owner, 2026-11-21: "make variables user interactable fields"):
whether a small model reads a posting's header, when a silent run is closed, when an agent shows as offline or stuck,
which Chrome the browser agents drive, the prices behind the dollar figures, the order of work, the stages whose
employers are researched and the bands of the ranking scale.

For each: the default is the value the code held before, a stored version without the field or with a bad value loads
with the default, and a changed value reaches its reader at its next read. (The screen is `AgentLimits.test.tsx`.)
Made-up names throughout."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.agents import roster
from app.harness import instructions as files
from app.jobsearch import stages
from app.jobsearch.gating import gate_facts
from app.jobsearch.pool import budget, cost_report
from app.jobsearch.profile import agent_models, prices, work_order
from app.jobsearch.profile import schema as profile
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import employer as employer_research
from app.jobsearch.research import rank
from app.jobsearch.work import session_kinds, stuck
from tests.employer_builders import make_employer, make_role
from tests.support import OWNER, load_profile, save_settings

#: This module runs the short-read setting itself (`conftest.haiku_reads_off` leaves it be).
real_short_read_setting = True

SONNET, HAIKU, OPUS = agent_models.SONNET, agent_models.HAIKU, agent_models.OPUS


async def _settings():
    async with db.session_factory()() as session:
        return (await profile_store.current(session, OWNER)).settings


async def _world() -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()


# --- the defaults are what the code held before ---------------------------------------------------------------------


def test_each_setting_defaults_to_what_the_code_held_before():
    s = profile.Settings()
    assert (s.small_model_reads_facts, s.silent_run_minutes, s.agent_offline_hours, s.agent_stuck_minutes) == (
        True, 120, 26, 30)
    assert (s.web_search_usd, s.fallback_input_usd, s.fallback_output_usd) == (0.01, 3.0, 15.0)
    assert {k: v.model_dump() for k, v in s.prices.items()} == {
        SONNET: {"input": 2.0, "cache_read": 0.2, "write_5m": 2.5, "write_1h": 4.0, "output": 10.0},
        HAIKU: {"input": 0.1, "cache_read": 0.01, "write_5m": 0.125, "write_1h": 0.2, "output": 0.5},
        OPUS: {"input": 2.0, "cache_read": 0.2, "write_5m": 2.5, "write_1h": 4.0, "output": 10.0}}
    assert s.research_stages == ["second_impression", "ready_to_launch", "applied", "active_discussion"]
    assert [(b.least, b.meaning) for b in s.ranking_bands] == [
        (90, "squarely one of the target roles at a level the candidate wants"), (70, "strong"),
        (50, "plausible with a stretch"), (30, "weak"), (0, "not a fit")]


def test_the_default_order_of_work_is_the_order_the_pool_handed_out_in_before():
    assert [(session_kinds.RUNGS[k].kind, session_kinds.RUNGS[k].gate, session_kinds.RUNGS[k].scope)
            for k in profile.Settings().work_order] == [
        ("seat", "launch", "launch"), ("parser", "ask", None), ("checker", "ask", None), ("gaps", "ask", None),
        ("seat", "owners", None), ("mail", "need", None), ("pathfinder", "maps", None),
        ("browser_reader", "scheduled", None), ("site", "need", None), ("seat", "scheduled", None),
        ("coach", "need", None), ("titles", "need", "facts"), ("researcher", "need", None),
        ("analysis", "need", None), ("search", "scheduled", None), ("titles", "spare", "tagging")]


def test_every_rung_the_walk_knows_is_one_the_screen_lists_and_the_other_way_round():
    assert set(session_kinds.RUNGS) == {r.key for r in work_order.RUNGS}
    assert session_kinds.ORDER == tuple(session_kinds.RUNGS[k] for k in work_order.DEFAULT)
    assert [w["key"] for w in agent_models.listing(profile.Settings())["work"]] == list(work_order.DEFAULT)


def test_a_version_stored_without_the_fields_loads_with_the_defaults():
    got = profile.parse("settings", {"stale_days": 30})
    assert got.silent_run_minutes == 120 and got.work_order == list(work_order.DEFAULT) and got.stale_days == 30
    assert got.prices[HAIKU].output == 0.5 and got.ranking_bands[0].least == 90


@pytest.mark.parametrize("bad", [0, -4, 2.5, "x", None, True, [], {}])
def test_a_stored_bad_number_reads_as_the_default_and_never_fails_the_load(bad):
    got = profile.Settings.model_validate({"silent_run_minutes": bad, "agent_offline_hours": bad,
                                           "agent_stuck_minutes": bad})
    assert (got.silent_run_minutes, got.agent_offline_hours, got.agent_stuck_minutes) == (120, 26, 30)


@pytest.mark.parametrize("bad", [-1, "x", None, True, [], {}])
def test_a_stored_bad_price_reads_as_the_default(bad):
    got = profile.Settings.model_validate({
        "web_search_usd": bad, "fallback_input_usd": bad, "fallback_output_usd": bad,
        "prices": {HAIKU: {"input": bad, "output": 1.5}, "claude-made-up": {"input": 9}, SONNET: bad}})
    assert (got.web_search_usd, got.fallback_input_usd, got.fallback_output_usd) == (0.01, 3.0, 15.0)
    assert got.prices[HAIKU].input == 0.1 and got.prices[HAIKU].output == 1.5, "one bad price, the rest as stored"
    assert got.prices[SONNET].output == 10.0 and set(got.prices) == {OPUS, SONNET, HAIKU}


def test_a_price_may_be_0_and_has_no_most():
    got = profile.Settings.model_validate({"web_search_usd": 0, "prices": {HAIKU: {"input": 0, "output": 1_000_000}}})
    assert got.web_search_usd == 0 and got.prices[HAIKU].input == 0 and got.prices[HAIKU].output == 1_000_000


@pytest.mark.parametrize("bad", [None, 3, "second_impression", {}, True])
def test_a_stored_bad_list_reads_as_the_default(bad):
    got = profile.Settings.model_validate({"work_order": bad, "research_stages": bad, "ranking_bands": bad})
    assert got.work_order == list(work_order.DEFAULT) and len(got.research_stages) == 4 and len(got.ranking_bands) == 5


def test_a_list_keeps_what_it_can_read_and_drops_the_rest():
    got = profile.Settings.model_validate({
        "work_order": ["search", "nonsense", "search", 4, "launch"],
        "research_stages": ["applied", "first_impression", "ready_to_launch"],
        "ranking_bands": [{"least": 40, "meaning": " middling "}, {"least": -3, "meaning": "x"},
                          {"least": 40, "meaning": "dup"}, {"least": 80, "meaning": ""},
                          {"least": 10, "meaning": "low"}, "junk"]})
    assert got.work_order == ["search", "launch"], "the owner's order, a repeat or a stranger left out"
    assert got.research_stages == ["ready_to_launch", "applied"], "only the stages offered, in the process's order"
    assert [(b.least, b.meaning) for b in got.ranking_bands] == [(40, "middling"), (10, "low")]
    none_left = profile.Settings.model_validate({"ranking_bands": [{"least": -1, "meaning": "x"}]})
    assert none_left.ranking_bands[0].least == 90, "no band left reads as the default scale"


def test_an_empty_order_and_no_stage_are_what_the_owner_chose():
    got = profile.Settings.model_validate({"work_order": [], "research_stages": []})
    assert got.work_order == [] and got.research_stages == []


@pytest.mark.parametrize("bad", ["firefox", None, 3, True, []])
def test_a_stored_bad_small_read_switch_reads_as_the_default(bad):
    assert profile.Settings.model_validate({"small_model_reads_facts": bad}).small_model_reads_facts is True


def test_settings_have_no_chrome_to_choose_and_a_version_saved_with_one_still_loads():
    """The owner, 2026-11-24: "Remove anything about chrome. we aren't using it." The choice of which Chrome the browser
    agents drive, and the hours its tabs stayed open, are retired: a stored version that holds them is read past."""
    assert "browser_chrome" not in profile.Settings.model_fields
    assert not {"launch_tab_hours", "other_tab_hours"} & set(profile.Settings.model_fields)
    old = profile.Settings.model_validate({"browser_chrome": "own", "launch_tab_hours": 5, "other_tab_hours": 2,
                                           "agent_stuck_minutes": 45})
    assert old.agent_stuck_minutes == 45
    assert "browser_chrome" not in old.model_dump()


# --- a changed value reaches its reader at its next read -------------------------------------------------------------


async def test_the_small_model_reads_only_while_the_owner_has_it_on(js):
    await _world()
    assert gate_facts.small_model_reads(await _settings()) is True
    async with db.session_factory()() as session:
        assert await gate_facts.waiting(session, OWNER) == [], "no role is waiting here, so nothing is handed out"
    await save_settings(OWNER, small_model_reads_facts=False)
    assert gate_facts.small_model_reads(await _settings()) is False
    async with db.session_factory()() as session:
        assert await gate_facts.waiting(session, OWNER) == []


async def test_a_run_is_closed_as_failed_after_the_minutes_the_owner_set(js):
    await _world()
    now = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
    cutoffs: list[datetime] = []

    async def find(cutoff):
        cutoffs.append(cutoff)
        return []

    async def close(row):
        return None

    async with db.session_factory()() as session:
        await stuck.settle_stuck(session, OWNER, now=now, since=None, what="a run", find=find, close=close)
    await save_settings(OWNER, silent_run_minutes=45)
    async with db.session_factory()() as session:
        await stuck.settle_stuck(session, OWNER, now=now, since=None, what="a run", find=find, close=close)
    assert cutoffs == [now - timedelta(minutes=120), now - timedelta(minutes=45)]


async def test_an_agent_is_offline_or_stuck_after_the_clocks_the_owner_set(js):
    await _world()
    async with db.session_factory()() as session:
        held = await roster.clocks(session, OWNER)
    assert (held.offline, held.stuck) == (timedelta(hours=26), timedelta(minutes=30))
    await save_settings(OWNER, agent_offline_hours=2, agent_stuck_minutes=60)
    async with db.session_factory()() as session:
        held = await roster.clocks(session, OWNER)
        assert await roster.live_for(session, OWNER) == timedelta(minutes=60)
    assert (held.offline, held.stuck) == (timedelta(hours=2), timedelta(minutes=60))
    assert not hasattr(held, "live"), "two clocks: the stuck minutes are also how long a silent session is alive"


def test_the_stuck_minutes_say_when_an_open_search_is_orphaned():
    run = type("Run", (), {"session_seen_at": datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
                           "started_at": datetime(2026, 11, 21, 8, 0, tzinfo=UTC), "session_id": "s"})()
    later = datetime(2026, 11, 21, 9, 45, tzinfo=UTC)
    assert roster.resume_if_stale(run, timedelta(minutes=30), later) is True
    run.session_seen_at = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
    assert roster.resume_if_stale(run, timedelta(minutes=60), later) is False


def test_the_runner_is_told_no_chrome_because_the_browser_jobs_work_in_the_page_browser_alone():
    told = agent_models.for_runner(profile.Settings())
    assert "browser" not in told and "browser_session_minutes" in told


USAGE = {"input_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000, "output_tokens": 1_000_000,
         "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000},
         "server_tool_use": {"web_search_requests": 3}}


def test_dollar_figures_are_worked_out_from_the_owners_prices():
    s = profile.Settings()
    assert cost_report.message_usd(SONNET, USAGE, s) == pytest.approx(2 + 0.2 + 2.5 + 4 + 10 + 0.03)
    assert cost_report.message_usd(HAIKU, USAGE, s) == pytest.approx(0.1 + 0.01 + 0.125 + 0.2 + 0.5 + 0.03)
    assert cost_report.message_usd("claude-made-up", USAGE, s) == cost_report.message_usd(SONNET, USAGE, s)
    changed = profile.Settings(web_search_usd=1, prices={HAIKU: {"input": 5}, OPUS: {"output": 100}})
    assert cost_report.message_usd(HAIKU, USAGE, changed) == pytest.approx(5 + 0.01 + 0.125 + 0.2 + 0.5 + 3)
    assert cost_report.message_usd(OPUS, USAGE, changed) == pytest.approx(2 + 0.2 + 2.5 + 4 + 100 + 3)
    assert cost_report.message_usd(SONNET, USAGE, changed) == pytest.approx(2 + 0.2 + 2.5 + 4 + 10 + 3), "its own row"


def test_a_session_that_reported_no_cost_is_guessed_at_the_owners_fallback_prices():
    body = {"input_tokens": 1_000_000, "output_tokens": 2_000_000}
    assert budget.cost_of(body, profile.Settings()) == pytest.approx(3 + 30)
    assert budget.cost_of(body, profile.Settings(fallback_input_usd=1, fallback_output_usd=0)) == pytest.approx(1)
    assert budget.cost_of({**body, "cost_usd": 0.5}, profile.Settings(fallback_input_usd=1)) == 0.5


def test_a_model_is_priced_on_its_own_row():
    assert [prices.key_of(m) for m in (HAIKU, SONNET, OPUS, None, "x")] == [HAIKU, SONNET, OPUS, SONNET, SONNET]


async def _employers_with_roles() -> None:
    async with db.session_factory()() as session:
        for name, status in (("Ondeck", stages.SECOND_IMPRESSION), ("Applied", stages.APPLIED),
                             ("Ready", stages.READY_TO_LAUNCH), ("Talking", stages.ACTIVE_DISCUSSION)):
            employer = await make_employer(session, name)
            session.add(make_role(employer, "Lead " + name, status))
        await session.commit()


async def test_only_employers_with_a_role_in_a_stage_the_owner_ticked_are_researched(js):
    await _world()
    await _employers_with_roles()

    async def picked() -> list[str]:
        async with db.session_factory()() as session:
            return sorted(e.name for e in await employer_research.picks(session, OWNER, None, 90))

    assert await picked() == ["Applied", "Ondeck", "Ready", "Talking"]
    await save_settings(OWNER, research_stages=["applied", "active_discussion"])
    assert await picked() == ["Applied", "Talking"]
    await save_settings(OWNER, research_stages=[])
    assert await picked() == []


def test_the_scale_reads_as_it_always_did_and_follows_the_owners_bands():
    default = profile.Settings().ranking_bands
    old = ("90 to 100 squarely one of the target roles at a level the candidate wants; 70 to 89 strong; "
           "50 to 69 plausible with a stretch; 30 to 49 weak; 0 to 29 not a fit")
    assert rank.scale(default) == old
    assert f"Scale: {old}. Use the whole range" in rank.how(default)
    own = profile.Settings(ranking_bands=[{"least": 0, "meaning": "no"}, {"least": 60, "meaning": "yes"}]).ranking_bands
    assert rank.scale(own) == "60 to 100 yes; 0 to 59 no"
    assert "Scale: 60 to 100 yes; 0 to 59 no. Use the whole range" in rank.how(own)
    assert not files.placeholders(rank.how(own))


async def test_a_ranker_is_told_the_scale_as_the_owner_has_it_now(js):
    await _world()
    async with db.session_factory()() as session:
        assert "90 to 100 squarely" in await rank.how_for(session, OWNER)
    await save_settings(OWNER, ranking_bands=[{"least": 0, "meaning": "anything"}])
    async with db.session_factory()() as session:
        assert "Scale: 0 to 100 anything. Use" in await rank.how_for(session, OWNER)


def test_the_rank_instruction_file_names_the_scale_as_a_placeholder_the_app_fills_in():
    text = files.read("instructions", "jobsearch.parser.rank")
    assert files.placeholders(text) == {"ranking_scale"}
    out = files.render(text, {"ranking_scale": rank.scale(profile.Settings().ranking_bands)})
    assert "Scale: 90 to 100 squarely one of the target roles" in out and not files.placeholders(out)


async def test_a_session_is_live_for_as_long_as_the_stuck_minutes_say_with_no_third_clock(js):
    await _world()
    seen = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
    work = type("W", (), {"run": type("R", (), {"session_seen_at": seen})()})()
    async with db.session_factory()() as session:
        held = await roster.clocks(session, OWNER)
    assert roster._session_state(None, work, seen + timedelta(minutes=29), held) == "live"
    assert roster._session_state(None, work, seen + timedelta(minutes=31), held) == "not_responding"
    await save_settings(OWNER, agent_stuck_minutes=60)
    async with db.session_factory()() as session:
        held = await roster.clocks(session, OWNER)
    assert roster._session_state(None, work, seen + timedelta(minutes=45), held) == "live"


def test_the_usage_limit_retry_defaults_to_the_half_hour_and_a_bad_value_reads_as_that():
    assert profile.Settings().usage_limit_retry_minutes == 30
    assert profile.parse("settings", {"stale_days": 30}).usage_limit_retry_minutes == 30
    for bad in (0, -5, "soon", None, True):
        assert profile.Settings(usage_limit_retry_minutes=bad).usage_limit_retry_minutes == 30, repr(bad)
    assert profile.Settings(usage_limit_retry_minutes=5).usage_limit_retry_minutes == 5
