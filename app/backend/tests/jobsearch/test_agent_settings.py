"""Agent Settings (docs/PRD.md 16.6, the owner, 2026-11-19): the model and effort of each kind of agent, the session
limits and the time zone are the owner's, kept in the profile's Settings. Each default is what ran before the choice
was on the screen; a changed setting changes what the runner is told, what a seat runs on, the browser's boxes and the
owner's clock. Everything is made up."""

import pytest
from pydantic import ValidationError

from app import db, timeutil
from app.jobsearch.profile import agent_models, schema
from app.jobsearch.profile import store as profile_store
from app.jobsearch.writing import library, packet_writer, seats  # noqa: F401  (the seats register themselves)
from tests.support import OWNER, load_profile


async def _settings(**change) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        current = (await profile_store.current(session, OWNER)).settings.model_dump(mode="json")
        await profile_store.save(session, OWNER, "settings", {**current, **change}, by="test")
        await session.commit()


def _runner_door(monkeypatch) -> None:
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: True)


# --- the defaults are what ran before -------------------------------------------------------------------------------


def test_the_defaults_are_what_the_runner_ran_on_before_the_choice_was_on_the_screen():
    told = agent_models.for_runner(schema.Settings())
    sonnet, haiku = ("claude-sonnet-5-5", "medium"), ("claude-haiku-5-5", "low")
    got = {k: (v["model"], v["effort"]) for k, v in told["kinds"].items()}
    assert got == {"main": sonnet, "browser_reader": sonnet, "pathfinder": sonnet, "titles": haiku, "parser": haiku,
                   "checker": haiku, "researcher": haiku, "mail": haiku}
    assert (told["longest_session_minutes"], told["most_steps"], told["browser_session_minutes"]) == (45, 80, None)
    s = schema.Settings()
    assert (s.source_item_minutes, s.read_item_minutes, s.scan_item_minutes) == (5, 5, 15)
    assert s.browser_items_per_session == 8
    assert s.timezone == "" and s.agent_models == {}


def test_every_writing_step_the_app_registers_is_a_kind_on_the_screen_and_the_other_way_round():
    registered = {agent_models.seat_key(p, e) for p, e in seats.SEATS}
    on_screen = {k.key for k in agent_models.KINDS if k.group == "writing"}
    assert registered == on_screen


# --- what the owner changes -----------------------------------------------------------------------------------------


def test_a_chosen_model_or_effort_changes_that_kind_alone_and_a_half_choice_keeps_the_other_default():
    s = schema.Settings(agent_models={"titles": {"model": "claude-opus-5-5"}, "mail": {"effort": "high"}})
    kinds = agent_models.for_runner(s)["kinds"]
    assert kinds["titles"] == {"model": "claude-opus-5-5", "effort": "low"}
    assert kinds["mail"] == {"model": "claude-haiku-5-5", "effort": "high"}
    assert kinds["parser"] == {"model": "claude-haiku-5-5", "effort": "low"}


def test_a_model_or_effort_the_app_does_not_know_and_a_kind_that_is_none_are_refused_in_words():
    with pytest.raises(ValidationError, match="one of claude-opus-5-5"):
        schema.Settings(agent_models={"main": {"model": "made-up-model"}})
    with pytest.raises(ValidationError, match="one of none, low"):
        schema.Settings(agent_models={"main": {"effort": "extreme"}})
    with pytest.raises(ValidationError, match="not a kind of agent: nobody"):
        schema.Settings(agent_models={"nobody": {"model": "claude-opus-5-5"}})


def test_the_limits_have_a_least_and_no_most():
    big = schema.Settings(longest_session_minutes=100_000, most_steps=100_000, browser_session_minutes=100_000,
                          source_item_minutes=999, read_item_minutes=999, scan_item_minutes=999,
                          browser_items_per_session=10_000)
    assert big.most_steps == 100_000 and big.browser_items_per_session == 10_000
    for field in ("longest_session_minutes", "most_steps", "browser_session_minutes", "source_item_minutes",
                  "read_item_minutes", "scan_item_minutes", "browser_items_per_session"):
        with pytest.raises(ValidationError):
            schema.Settings(**{field: 0})


def test_a_zone_that_is_not_a_zone_is_refused_and_blank_is_the_installs():
    assert schema.Settings(timezone=" Europe/Paris ").timezone == "Europe/Paris"
    assert schema.Settings(timezone=None).timezone == ""
    with pytest.raises(ValidationError, match="no time zone called 'Mars/Olympus'"):
        schema.Settings(timezone="Mars/Olympus")


# --- the runner is told by the app, not its environment --------------------------------------------------------------


async def test_the_runner_asks_the_app_what_to_run_on_and_hears_the_owners_choice(client, monkeypatch):
    _runner_door(monkeypatch)
    await _settings()
    first = (await client.get("/api/v1/agent/session-settings")).json()
    assert first["kinds"]["main"] == {"model": "claude-sonnet-5-5", "effort": "medium"}
    assert (first["longest_session_minutes"], first["most_steps"], first["browser_session_minutes"]) == (45, 80, None)
    await _settings(agent_models={"main": {"model": "claude-opus-5-5", "effort": "high"}}, longest_session_minutes=90,
                    most_steps=200, browser_session_minutes=30)
    then = (await client.get("/api/v1/agent/session-settings")).json()
    assert then["kinds"]["main"] == {"model": "claude-opus-5-5", "effort": "high"}
    assert (then["longest_session_minutes"], then["most_steps"], then["browser_session_minutes"]) == (90, 200, 30)
    monkeypatch.setattr("app.jobsearch.routes.runner.token_ok", lambda header: False)
    assert (await client.get("/api/v1/agent/session-settings")).status_code == 401


async def test_the_screen_is_given_the_choices_the_defaults_and_what_each_kind_runs_on_now(client):
    await _settings(agent_models={"titles": {"model": "claude-sonnet-5-5"}})
    got = (await client.get("/api/v1/agent-kinds/models")).json()
    assert got["models"] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert "none" in got["efforts"] and "xhigh" in got["efforts"]
    by = {k["key"]: k for k in got["kinds"]}
    assert by["titles"]["model"] == "claude-sonnet-5-5" and by["titles"]["default"]["model"] == "claude-haiku-5-5"
    compose = by["jobsearch_packet:Compose"]
    assert compose["group"] == "writing" and compose["model"] == "claude-opus-5-5"


# --- a writing step's seat ------------------------------------------------------------------------------------------


async def test_a_seat_runs_on_the_steps_default_and_on_the_owners_choice_once_made(js):
    key = agent_models.seat_key(seats.process.PACKET, packet_writer.COMPOSE)
    fix = agent_models.seat_key(seats.process.PACKET, packet_writer.FIX)
    await _settings()
    async with db.session_factory()() as session:
        chosen = (await profile_store.current(session, OWNER)).settings.agent_models
    assert agent_models.choice(chosen, key) == ("claude-opus-5-5", "none")
    assert agent_models.choice(chosen, fix) == ("claude-sonnet-5-5", "low")
    assert agent_models.effort_or_none("none") is None and agent_models.effort_or_none("low") == "low"
    await _settings(agent_models={key: {"model": "claude-sonnet-5-5", "effort": "high"}})
    async with db.session_factory()() as session:
        chosen = (await profile_store.current(session, OWNER)).settings.agent_models
    assert agent_models.choice(chosen, key) == ("claude-sonnet-5-5", "high")


# --- the owner's clock ----------------------------------------------------------------------------------------------


async def test_the_zone_the_owner_chose_is_the_clock_every_day_and_night_is_read_on(client):
    assert timeutil.owner_zone().key == "UTC"
    await _settings(timezone="Pacific/Kiritimati")
    assert (await client.get("/api/v1/me")).json()["timezone"] == "Pacific/Kiritimati"
    assert timeutil.owner_zone().key == "Pacific/Kiritimati"
    await _settings(timezone="")
    assert (await client.get("/api/v1/me")).json()["timezone"] == "UTC", "blank is the install's zone"


async def test_the_runner_is_told_the_owners_usage_limit_retry_minutes(client, monkeypatch):
    _runner_door(monkeypatch)
    await _settings(usage_limit_retry_minutes=5)
    assert (await client.get("/api/v1/agent/session-settings")).json()["usage_limit_retry_minutes"] == 5
    await _settings(usage_limit_retry_minutes=30)
    assert (await client.get("/api/v1/agent/session-settings")).json()["usage_limit_retry_minutes"] == 30
