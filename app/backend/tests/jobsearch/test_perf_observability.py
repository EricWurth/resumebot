"""Performance round 1, lane 1A: the measuring lines of debug mode (`handler.run`, `gate.late`, `route.window`,
`hub.window`, and the `unchanged` field of `board.read`). They are written to the night log only when debug mode is on,
hold counts, seconds and names (never a key, a path asked, a URL or a secret), and change no behaviour. Fakes only."""

import asyncio
import logging
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import db, log_setup, settings
from app.jobsearch.fetch import groups
from app.jobsearch.pipeline import live, live_hub
from app.jobsearch.work import clock, windows
from app.jobsearch.work.queue import handlers, loop, steps
from tests.jobsearch.work_queue.support import OWNER
from tests.jobsearch.work_queue.test_consumer import Clock, Spy, post, table


def night(caplog, event: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith("app.night")
            and r.getMessage().split(" ")[0] == event]


def field(line: str, key: str) -> str:
    return dict(p.split("=", 1) for p in line.split(" ")[1:] if "=" in p)[key]


@pytest.fixture(autouse=True)
def quiet(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    windows._gates.clear()
    log_setup._routes.clear()
    live_hub._counts.clear()
    yield
    loop.stop_tracing()  # a traced run leaves its hooks on `db` for the process
    windows._gates.clear()
    log_setup._routes.clear()
    live_hub._counts.clear()


@pytest.fixture
def debug(monkeypatch):
    monkeypatch.setattr(settings.settings, "debug", True)


@pytest.fixture
def not_debug(monkeypatch):
    monkeypatch.setattr(settings.settings, "debug", False)


# --- handler.run ----------------------------------------------------------------------------------------------------


async def test_a_handler_run_says_wall_cpu_causes_keys_and_whether_it_changed(js, debug, caplog):
    spy = Spy(outcome=handlers.Outcome(changed=3))
    d = loop.Dispatcher(OWNER, clock=Clock(), table=table(("test.first", spy)), gaps=False)
    await post("test.first", "*", cause="sweep")
    await post("test.first", "role-a", cause="settle")
    await post("test.first", "role-b", cause="settle")
    await d.pass_once()
    (line,) = night(caplog, "handler.run")
    assert field(line, "topic") == "test.first" and field(line, "todos") == "3" and field(line, "keys") == "3"
    assert field(line, "causes") == "settle:2,sweep:1" and field(line, "star") == "yes"
    assert field(line, "changed") == "3" and field(line, "anything_changed") == "yes" and field(line, "ok") == "yes"
    assert float(field(line, "wall_s")) >= 0 and float(field(line, "cpu_s")) >= 0
    assert "role-a" not in line, "no key's text is written"


async def test_a_handler_that_changed_nothing_and_one_that_failed_say_so(js, debug, caplog):
    async def boom(_run):
        raise ValueError("secret posting text")

    ok = loop.Dispatcher(OWNER, clock=Clock(), table=table(("test.first", Spy())), gaps=False)
    await post("test.first", "a")
    await ok.pass_once()
    bad = loop.Dispatcher(OWNER, clock=Clock(), table={"test.second": handlers.Handler(
        "test.second", None, "db", 0, timedelta(0), boom)}, gaps=False)
    await post("test.second", "a")
    await bad.pass_once()
    first, second = night(caplog, "handler.run")
    assert field(first, "anything_changed") == "no" and field(first, "ok") == "yes"
    assert field(second, "ok") == "no" and "secret posting text" not in second


async def test_no_handler_line_is_written_with_debug_off(js, not_debug, caplog):
    d = loop.Dispatcher(OWNER, clock=Clock(), table=table(("test.first", Spy())), gaps=False)
    await post("test.first", "a")
    await d.pass_once()
    assert night(caplog, "handler.run") == []


async def _one_write(_run):
    from sqlalchemy import text

    async with db.session_factory()() as session:
        await session.execute(text("SELECT 1"))
        await session.commit()


async def test_a_settle_run_says_its_steps_with_their_names_and_the_turn_held_and_waited(js, debug, caplog):
    spy = Spy(work=_one_write)
    d = loop.Dispatcher(OWNER, clock=Clock(), table=table(("role.settle", spy)), gaps=False)
    await post("role.settle", "*", cause="sweep")
    await d.pass_once()
    (line,) = night(caplog, "handler.run")
    assert float(field(line, "turn_held_s")) >= 0 and float(field(line, "turn_wait_s")) >= 0
    assert field(line, "turns") == "1" and field(line, "others") == "0"
    _line_number, count, wall, held, waited = field(line, "s1").split(":")[-5:]
    assert "test_perf_observability" in field(line, "s1") and count == "1"
    assert float(wall) >= float(held) >= 0 and float(waited) >= 0
    assert "SELECT" not in line, "names and counts only: never a statement or a row"


def test_a_trace_adds_each_transaction_by_place_and_names_the_longest_steps_first():
    trace = loop.RunTrace()
    trace.turn("app.jobsearch.x.alpha:step_a:10 < app.jobsearch.x.alpha:run:5", 0.25, 1.5)
    trace.turn("app.jobsearch.x.alpha:step_a:10", 0.0, 0.5)
    trace.turn("app.jobsearch.x.beta:step_b:20", 3.0, None)  # refused: it waited and held nothing
    trace.read("app.jobsearch.x.gamma:look:30", 0.75)
    trace.read(None, 0.01)  # a quick reader: counted, no place
    fields = trace.fields(10.0, steps=True)
    assert (fields["turns"], fields["busy"], fields["reads"]) == (3, 1, 2)
    assert (fields["turn_held_s"], fields["turn_wait_s"], fields["read_s"]) == (2.0, 3.25, 0.76)
    assert fields["unseen_s"] == 10.0 - 2.0 - 3.25 - 0.76
    assert fields["s1"] == "beta.step_b:20:1:3.0:0.0:3.0"
    assert fields["s2"] == "alpha.step_a:10:2:2.25:2.0:0.25"
    assert fields["s3"] == "gamma.look:30:1:0.75:0.0:0.0" and "s4" not in fields
    assert "s1" not in trace.fields(10.0, steps=False)


def steps_of(line: str) -> dict[str, list[str]]:
    """The steps a `handler.run` line names: name -> [count, wall, held, waited]."""
    said = dict(p.split("=", 1) for p in line.split(" ")[1:] if "=" in p)
    parts = [v.rsplit(":", 4) for k, v in said.items() if k[0] == "s" and k[1:].isdigit()]
    return {name: figures for name, *figures in parts}


async def test_the_real_settle_run_names_every_step_of_the_turn_with_one_wall_time_each(js, debug, caplog):
    """The app's own handler, through its own table: each step by its own name, whichever helper began its
    transactions, the ones that only read too."""
    d = loop.Dispatcher(OWNER, table={"role.settle": handlers.HANDLERS["role.settle"]}, gaps=False)
    await post("role.settle", "*", cause="sweep")
    await d.pass_once()
    (line,) = night(caplog, "handler.run")
    assert field(line, "ok") == "yes"
    said = steps_of(line)
    assert {"gate_facts", "stop_waiting", "built_out", "advance", "gate", "employers_for_deck", "favorites",
            "mark_for_reads", "employer_limit", "rebalance", "ready_check"} <= set(said)
    for name in ("advance", "rebalance", "stop_waiting"):
        count, wall, held, waited = said[name]
        assert int(count) >= 1 and float(wall) >= float(held) >= 0 and float(waited) >= 0, name
    assert float(said["stop_waiting"][2]) == 0.0, "with nothing to take out it only reads, and is on the line"


def test_the_places_left_off_the_line_are_added_up_in_a_remainder():
    trace = loop.RunTrace()
    for n in range(1, 7):
        trace.turn(f"app.jobsearch.x.alpha:step_{n}:{n}", 0.5, float(n))
    fields = trace.fields(30.0, steps=True)
    assert fields["s1"] == "alpha.step_6:6:1:6.5:6.0:0.5" and fields["s4"].startswith("alpha.step_3:") and (
        "s5" not in fields)
    assert fields.get("rest") == "2:4.0:3.0:1.0", "steps 1 and 2: count, wall, held, waited"


def test_a_step_has_one_wall_time_over_its_readers_its_turn_and_what_is_between_them(monkeypatch):
    at = {"now": 100.0}
    monkeypatch.setattr(steps, "PERF", lambda: at["now"])
    trace = loop.RunTrace()
    token = loop.RUN.set(trace)
    try:
        with steps.step("advance") as then:
            trace.read("app.jobsearch.x.lifecycle:settle:30", 0.5)
            trace.turn("app.jobsearch.x.lifecycle:settle:40", 0.25, 1.5)
            at["now"] += 4.0
            with steps.step("inner"):  # a step inside a step is part of it
                at["now"] += 1.0
            then("keep")
            trace.turn("app.jobsearch.x.lifecycle:settle:40", 0.5, None)  # refused: it waited and held nothing
            at["now"] += 0.5
        trace.turn("app.jobsearch.x.coverage:judge:89", 0.0, 0.1)
    finally:
        loop.RUN.reset(token)
    fields = trace.fields(6.0, steps=True)
    assert [fields[f"s{n}"] for n in (1, 2, 3)] == [
        "advance:1:5.0:1.5:0.25", "keep:1:0.5:0.0:0.5", "coverage.judge:89:1:0.1:0.1:0.0"]
    assert "s4" not in fields and "rest" not in fields


def test_a_step_outside_a_traced_run_does_nothing():
    with steps.step("advance") as then:
        then("keep")
    assert loop.RUN.get() is None


async def test_a_run_that_is_not_settle_or_details_says_no_steps_and_a_details_run_does(js, debug, caplog):
    first = loop.Dispatcher(OWNER, clock=Clock(), table=table(("test.first", Spy(work=_one_write))), gaps=False)
    await post("test.first", "a")
    await first.pass_once()
    second = loop.Dispatcher(OWNER, clock=Clock(), table=table(("role.details", Spy(work=_one_write))), gaps=False)
    await post("role.details", "a")
    await second.pass_once()
    plain, details = night(caplog, "handler.run")
    assert "s1" not in dict(p.split("=", 1) for p in plain.split(" ")[1:] if "=" in p)
    assert field(details, "turns") == "1" and "s1" in dict(p.split("=", 1) for p in details.split(" ")[1:] if "=" in p)
    assert field(plain, "turns") == "1", "every run says its turns; only the two named topics list steps"


async def test_a_run_says_how_many_other_handlers_were_in_flight(js, debug, caplog):
    release = asyncio.Event()

    async def hold(_run):
        await release.wait()

    async def go(_run):
        release.set()

    slow, quick = Spy(work=hold), Spy(work=go)
    d = loop.Dispatcher(OWNER, clock=Clock(), table=table(("test.first", slow), ("test.second", quick)), gaps=False)
    await post("test.first", "a")
    await post("test.second", "a")
    await d.pass_once()
    by_topic = {field(line, "topic"): line for line in night(caplog, "handler.run")}
    assert field(by_topic["test.second"], "others") == "1" and field(by_topic["test.first"], "others") == "1"


def test_a_meter_takes_wall_and_thread_cpu_once(monkeypatch):
    times = iter([10.0, 12.5])
    cpus = iter([1.0, 1.75])
    monkeypatch.setattr(clock, "PERF", lambda: next(times))
    monkeypatch.setattr(clock, "THREAD", lambda: next(cpus))
    meter = clock.Meter()
    meter.stop()  # before start: nothing
    assert meter.began is None and meter.wall == 0.0
    meter.start()
    meter.stop()
    meter.stop()  # a second stop changes nothing
    assert (meter.wall, meter.cpu) == (2.5, 0.75)


# --- gate.late ------------------------------------------------------------------------------------------------------


def test_gate_lateness_is_summed_and_written_once_a_window(debug, caplog):
    for seconds in (0.1, 3.0, 12.0):
        windows.late("lease", seconds)
    windows.turn_ended(0.5, 0.2)
    windows.flush_gates()
    lease, turn = night(caplog, "gate.late")
    assert field(lease, "gate") == "lease" and field(lease, "n") == "3" and field(lease, "max_s") == "12"
    assert field(lease, "over_2s") == "2" and field(lease, "over_10s") == "1"
    assert field(turn, "gate") == "turn" and field(turn, "n") == "1"
    windows.flush_gates()
    assert len(night(caplog, "gate.late")) == 2, "a window with nothing says nothing"


def test_gate_lateness_keeps_nothing_with_debug_off(not_debug, caplog):
    windows.late("lease", 5.0)
    windows.flush_gates()
    assert night(caplog, "gate.late") == [] and windows._gates == {}


async def test_a_lease_handed_to_a_waiter_counts_how_late_the_waiter_began(debug, caplog):
    held, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with groups.site_turn("late-test", "site-a"):
            held.set()
            await release.wait()

    async def waiter():
        await held.wait()
        async with groups.site_turn("late-test", "site-b"):
            return True

    first, second = asyncio.create_task(holder()), asyncio.create_task(waiter())
    await held.wait()
    await asyncio.sleep(0.01)  # the waiter is queued
    release.set()
    assert await second and await first is None
    windows.flush_gates()
    (line,) = night(caplog, "gate.late")
    assert field(line, "gate") == "lease" and field(line, "n") == "1"
    assert groups._lease("late-test").handed == {}, "nothing is left behind"


# --- route.window ---------------------------------------------------------------------------------------------------


def _page() -> FastAPI:
    app = FastAPI()

    @app.get("/roles/{role_id}")
    async def role(role_id: str):
        return {"id": role_id}

    @app.get("/broken")
    async def broken():
        return JSONResponse({"x": 1}, status_code=500)

    app.add_middleware(log_setup.RouteTiming)
    return app


async def _get(app: FastAPI, *paths: str) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for path in paths:
            await c.get(path)


async def test_a_route_window_names_the_template_never_the_path_asked(debug, caplog):
    await _get(_page(), "/roles/secret-id-1?key=hunter2", "/roles/secret-id-2", "/broken", "/nowhere")
    windows.flush_all()
    lines = night(caplog, "route.window")
    assert lines
    joined = " ".join(lines)
    assert "secret-id" not in joined and "hunter2" not in joined
    role = next(x for x in lines if "route=GET_/roles/{role_id}" in x or '"GET /roles/{role_id}"' in x)
    assert field(role, "n") == "2"
    assert any(field(x, "errors") == "1" for x in lines if "broken" in x)
    assert any("unmatched" in x for x in lines)


async def test_a_route_window_writes_nothing_with_debug_off(not_debug, caplog):
    await _get(_page(), "/roles/1")
    windows.flush_all()
    assert night(caplog, "route.window") == [] and log_setup._routes == {}


async def test_the_live_stream_is_not_timed(debug, caplog):
    app = FastAPI()

    @app.get("/api/v1/live")
    async def stream():
        return {"ok": True}

    app.add_middleware(log_setup.RouteTiming)
    await _get(app, "/api/v1/live")
    assert log_setup._routes == {}


# --- hub.window -----------------------------------------------------------------------------------------------------


class _Sink:
    def __init__(self):
        self.sent = []

    def announce(self, owner, items):
        self.sent.append((owner, items))


async def test_the_hub_counts_what_arrives_what_is_heard_and_what_is_sent(debug, monkeypatch, caplog):
    monkeypatch.setattr(live_hub.Hub, "_heard", lambda self, owner, kind: kind == "role")
    monkeypatch.setattr(live, "COUNTS_AFTER_SECONDS", 0.0)
    sink = _Sink()
    hub = live_hub.Hub(lambda kind, ids: None, sink)  # type: ignore[arg-type]
    hub.arrive("o", [("role", "1", []), ("role", "2", []), ("agent", "9", []), ("resync", "", [])])
    await hub.settle()
    live_hub.flush_counts()
    (line,) = night(caplog, "hub.window")
    assert field(line, "arrived") == "4" and field(line, "unheard") == "1" and field(line, "windows") == "1"
    assert field(line, "items_sent") == "2" and field(line, "resyncs_asked") == "1"
    live_hub.flush_counts()
    assert len(night(caplog, "hub.window")) == 1


async def test_the_hub_counts_nothing_with_debug_off(not_debug, monkeypatch, caplog):
    sink = _Sink()
    hub = live_hub.Hub(lambda kind, ids: None, sink)  # type: ignore[arg-type]
    hub.arrive("o", [("resync", "", [])])
    live_hub.flush_counts()
    assert night(caplog, "hub.window") == [] and live_hub._counts == {}
