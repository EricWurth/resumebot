"""The work layer's night lines (2.48.0): the hourly heartbeat (`hb`, with its five sections), the day digest after the
scorecard's line, `session.end`, the lost ended word's WARNING, the pool's and the hold's lines, the door refusals by
cause class, and the handler-failure episodes. Everything goes to `night.log` through `app.night.hb`; a line holds
counts, classes and names, never a secret, a URL query or text of a mail, a resume or a posting. Fakes only:
made-up rows, an injected clock, no network."""

import logging
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.fetch import traffic
from app.jobsearch.pool import budget
from app.jobsearch.work import door as door_module
from app.jobsearch.work import heartbeat, scorecard, session_lifecycle
from app.jobsearch.work.queue import handlers, loop
from tests.jobsearch.work_queue.support import OWNER
from tests.jobsearch.work_queue.test_consumer import Clock, post, table

NIGHT = "app.night.hb"


@pytest.fixture(autouse=True)
def fresh(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    heartbeat.forget()
    clock = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(heartbeat, "CLOCK", lambda: clock.value)
    door_module._told.clear()
    budget._held.clear()
    traffic.new_night()
    yield clock
    heartbeat.forget()
    door_module._told.clear()
    budget._held.clear()
    traffic.new_night()


def lines(caplog, event: str) -> list[str]:
    """The night lines of one event, in order."""
    return [r.getMessage() for r in caplog.records
            if r.name == NIGHT and (r.getMessage() == event or r.getMessage().startswith(event + " "))]


def everything(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == NIGHT]


def field(line: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\"[^\"]*\"|\S+)", line)
    assert found, f"{name} is not in {line}"
    return found.group(1).strip('"')


NOW = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


# --- the heartbeat ------------------------------------------------------------------------------------------------


async def test_the_heartbeat_reads_through_the_read_session_and_never_takes_a_write_turn(js, monkeypatch, caplog):
    def no_turn():
        raise AssertionError("the heartbeat took a write turn")

    monkeypatch.setattr(db, "session_factory", no_turn)
    assert await heartbeat.beat(OWNER, NOW) is True
    head = lines(caplog, "hb")[0]
    assert field(head, "db") == "ok"
    for event in ("hb.reach", "hb.data", "hb.cost", "hb.bandwidth", "hb.health"):
        assert len(lines(caplog, event)) == 1, event


async def test_the_heartbeat_fires_once_an_hour_with_boot_and_leaves_out_deltas_on_a_pids_first_line(js, caplog, fresh):
    assert await heartbeat.beat(OWNER, NOW) is True
    first = lines(caplog, "hb.bandwidth")[0]
    assert field(lines(caplog, "hb")[0], "boot") == "1"
    assert " d_plain_req=" not in first and " d_page_bytes=" not in first, "nothing to compare the first line with"
    fresh.value += 1800
    assert await heartbeat.beat(OWNER, NOW) is False, "half an hour is not an hour"
    assert len(lines(caplog, "hb")) == 1
    traffic.plain_request("one.example.test")
    traffic.plain_bytes(700, "one.example.test")
    fresh.value += 1800
    assert await heartbeat.beat(OWNER, NOW) is True
    second_head, second = lines(caplog, "hb")[1], lines(caplog, "hb.bandwidth")[1]
    assert " boot=" not in second_head
    assert field(second, "d_plain_req") == "1" and field(second, "d_plain_bytes") == "700"


async def test_a_database_failure_logs_the_process_part_and_db_unread_and_never_raises(js, monkeypatch, caplog):
    def broken():
        raise RuntimeError("the database is gone")

    monkeypatch.setattr(db, "read_session_factory", broken)
    assert await heartbeat.beat(OWNER, NOW) is True
    head = lines(caplog, "hb")
    assert len(head) == 1 and field(head[0], "db") == "unread" and field(head[0], "pid")
    assert not lines(caplog, "hb.reach") and not lines(caplog, "hb.cost"), "the sections need the database"
    assert lines(caplog, "hb.health"), "the process's own counts are said all the same"


async def test_no_secret_url_query_or_text_is_in_any_heartbeat_line(js, monkeypatch, caplog):
    door_module.log_refusal(logging.getLogger("t"), "mcp", "jobs.profile", "token file unreadable (/x/y/secret-token)")
    heartbeat.handler_failed("role.settle", 1, "ValueError")
    await heartbeat.beat(OWNER, NOW)
    text = "\n".join(r.getMessage() for r in everything(caplog))
    assert "http" not in text and "?" not in text and "secret" not in text and "/x/y" not in text


# --- the day digest -----------------------------------------------------------------------------------------------


def test_the_day_digest_follows_the_scorecard_line_with_the_same_figures(caplog):
    card = {"night": "2026-12-01", "reads_settled": {"total": 3, "by_kind": {"listing": 2, "read": 1}},
            "postings_new": 5, "sites_reached": {"page_browser": 2, "plain_hosts": None, "browser_hosts": 2},
            "claude_items": {"total": 3, "by_kind": {"scout": 2, "analyst": 1}, "usd": 1.5},
            "claude_api": {"requests": 7, "cost_usd": 0.75, "input_tokens": 100, "output_tokens": 50},
            "downloaded": {"plain_requests": None, "plain_bytes": None, "page_loads": None, "page_bytes": None,
                           "total_bytes": None},
            "browser_peak_bytes": None, "counters_measured": False}
    scorecard.digest(card)
    (line,) = lines(caplog, "day.digest")
    assert field(line, "night") == "2026-12-01" and field(line, "reads") == "3"
    assert field(line, "reads_by_kind") == "listing:2,read:1" and field(line, "postings_new") == "5"
    assert field(line, "claude_usd") == "1.5" and field(line, "api_requests") == "7"
    assert field(line, "plain_hosts") == "unknown" and field(line, "total_bytes") == "unknown", "never a zero"
    assert field(line, "measured") == "no"


# --- a session's end, and a lost word -----------------------------------------------------------------------------


async def test_session_end_says_the_kind_cost_and_flags_and_no_text_of_claude(js, caplog):
    body = {"session_id": "analyst-ab12", "state": "ended", "kind": "analyst", "runner": "session-2",
            "spend": {"cost_usd": 0.31, "input_tokens": 1200, "output_tokens": 340, "killed": True},
            "limit": {"resets_at": "tomorrow 9am SECRET-WORDS"},
            "usage_limit": "You have hit your limit SECRET-WORDS, it resets at 9am"}
    async with db.session_factory()() as session:
        await session_lifecycle.settle(session, OWNER, body)
        await session.commit()
    (line,) = lines(caplog, "session.end")
    assert field(line, "kind") == "analyst" and field(line, "runner") == "session-2"
    assert field(line, "cost_usd") == "0.31" and field(line, "in_tokens") == "1200"
    assert field(line, "cut") == "yes" and field(line, "limit") == "yes" and field(line, "usage_limit") == "yes"
    assert "SECRET" not in line and "resets" not in line and "hit your" not in line


async def test_an_ended_word_whose_cost_was_lost_logs_a_warning_with_the_cost(js, monkeypatch, caplog):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("the row was refused")

    monkeypatch.setattr(budget, "record", broken)
    body = {"session_id": "scout-77", "state": "ended", "kind": "scout",
            "spend": {"cost_usd": 2.5, "input_tokens": 10, "output_tokens": 5}}
    async with db.session_factory()() as session:
        await session_lifecycle.settle(session, OWNER, body)
        await session.commit()
    lost = [r for r in everything(caplog) if r.getMessage().startswith("session.cost_lost")]
    assert len(lost) == 1 and lost[0].levelno == logging.WARNING
    text = lost[0].getMessage()
    assert field(text, "cost_usd") == "2.5" and field(text, "why") == "failed" and field(text, "sid") == "scout-77"
    assert "the row was refused" not in text


async def test_a_spend_that_cannot_be_kept_for_want_of_a_session_is_said_as_lost(js, caplog):
    async with db.session_factory()() as session:
        assert await budget.record(session, OWNER, "", "scout", {"cost_usd": 1.25}) is None
    (line,) = [r.getMessage() for r in everything(caplog) if r.getMessage().startswith("session.cost_lost")]
    assert field(line, "cost_usd") == "1.25" and field(line, "why") == "no_session"


# --- the pool and its hold ----------------------------------------------------------------------------------------


def test_a_change_of_the_hold_is_said_once_and_every_ask_is_counted(caplog):
    st = budget.State(budget=10.0, spent=6.0, running=0.0, allowed=5.0, sessions=3)
    for _ in range(3):
        budget._say_hold("o", st, "pacing")
    budget._say_hold("o", st, None)
    assert len(lines(caplog, "pool.hold")) == 1 and field(lines(caplog, "pool.hold")[0], "cause") == "pacing"
    assert len(lines(caplog, "pool.hold_lifted")) == 1
    assert heartbeat.take("pool.hold.") == {"pacing": 3, "none": 1}


# --- the doors ----------------------------------------------------------------------------------------------------


def test_the_door_ledger_is_bounded_and_evicts_the_oldest(monkeypatch):
    now = SimpleNamespace(value=0.0)
    monkeypatch.setattr(door_module, "clock", lambda: now.value)
    log = logging.getLogger("door-test")
    for n in range(door_module._TOLD_KEEP + 30):
        now.value += 1
        door_module.log_refusal(log, "mcp", "t", f"token file unreadable (file-{n})")
    assert len(door_module._told) == door_module._TOLD_KEEP
    assert ("mcp", "token file unreadable (file-0)") not in door_module._told, "the oldest went first"
    assert ("mcp", f"token file unreadable (file-{door_module._TOLD_KEEP + 29})") in door_module._told


async def test_the_door_refusals_are_summed_by_cause_class_in_the_hours_line(js, caplog):
    log = logging.getLogger("door-test")
    for reason in ("token does not match", "token does not match", "no Authorization header",
                   "token file empty"):
        door_module.log_refusal(log, "mcp", "jobs.profile", reason)
    heartbeat.door_refused("mcp", "domain")
    await heartbeat.beat(OWNER, NOW)
    doors = field(lines(caplog, "hb.health")[0], "doors")
    assert doors == "mcp.mismatch:2,mcp.domain:1,mcp.no_header:1,mcp.token_file:1"
    assert heartbeat.take("door.") == {}, "the beat took them and began again"


def test_the_cause_class_names_never_carry_the_reason_words():
    assert heartbeat.cause_of_reason("token file unreadable (C:/secret/path: OSError)") == "token_file"
    assert heartbeat.cause_of_reason("not a bearer header") == "not_bearer"
    assert heartbeat.cause_of_reason(None) == "token"


# --- handler failures ---------------------------------------------------------------------------------------------


def test_handler_failure_episodes_are_said_at_1_2_5_10_and_each_25th():
    said = [n for n in range(1, 101) if heartbeat.episode_due(n)]
    assert said == [1, 2, 5, 10, 25, 50, 75, 100]


async def test_a_failing_topic_is_said_at_its_episodes_with_the_class_and_never_the_message(js, caplog):
    clock = Clock()
    d = loop.Dispatcher(OWNER, clock=clock, gaps=False, table=table(("test.first", _Boom())))
    await post("test.first")
    await d.pass_once()  # the first failure
    d.failing["test.first"] = 24
    clock.offset = timedelta(hours=5)  # past the to-do's back-off
    await d.pass_once()  # the 25th in a row
    said = [r for r in everything(caplog) if r.getMessage().startswith("handler.failing")]
    assert [field(r.getMessage(), "failures") for r in said] == ["1", "25"]
    assert all(r.levelno == logging.WARNING and field(r.getMessage(), "error") == "ValueError" for r in said)
    assert "secret posting" not in " ".join(r.getMessage() for r in said)
    assert heartbeat.take("failed.") == {"test.first": 2}


async def test_a_recovered_topic_says_how_long_it_had_failed(js, caplog):
    d = loop.Dispatcher(OWNER, clock=Clock(), gaps=False, table=table(("test.first", _Ok())))
    d.failing["test.first"] = 4
    await post("test.first")
    await d.pass_once()
    (line,) = lines(caplog, "handler.recovered")
    assert field(line, "failures") == "4" and "test.first" not in d.failing


class _Boom:
    async def __call__(self, _run: handlers.Run) -> handlers.Outcome:
        raise ValueError("a secret posting text")


class _Ok:
    async def __call__(self, _run: handlers.Run) -> handlers.Outcome:
        return handlers.Outcome()
