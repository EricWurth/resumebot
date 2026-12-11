"""The fetch layer's night lines (2.48.0): the 15-minute meter, the pace-breach line, the one refusal line, stop set and
ended, lease waits, the plan, the light check, the tunnel and the compact robots line. Everything goes to
`night.log` through `app.night.fetch`; a line holds hosts only, never a path or a query.
Fakes only: made-up hosts, a mock transport, injected clocks, no network."""

import asyncio
import logging
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from app import db, egress
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.fetch import groups, host_stops, light_check, polite, refusal_log, traffic
from tests.support import DEFAULT_OWNER as OWNER

NIGHT = "app.night.fetch"
LOCAL_TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    traffic.meter.reset()
    refusal_log.new_night("none")
    refusal_log.new_night("2026-12-01")
    light_check.reset()
    clock = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(traffic, "CLOCK", lambda: clock.value)
    monkeypatch.setattr(refusal_log, "CLOCK", lambda: clock.value)
    yield clock
    task = traffic.meter.task
    if task is not None and not task.done():
        task.cancel()
    traffic.meter.reset()
    light_check.reset()
    refusal_log.new_night("none")


def lines(caplog, event: str) -> list[str]:
    """The night lines of one event, in order."""
    return [r.getMessage() for r in caplog.records
            if r.name == NIGHT and (r.getMessage() == event or r.getMessage().startswith(event + " "))]


def field(line: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\"[^\"]*\"|\S+)", line)
    assert found, f"{name} is not in {line}"
    return found.group(1).strip('"')


# --- the meter ----------------------------------------------------------------------------------------------------


def _read(host: str, status: int = 200, ms: float = 100, size: int = 1000, purpose: str = "feed") -> None:
    traffic.plain_request(host, purpose)
    traffic.plain_bytes(size, host)
    traffic.request_answered(host, status, ms)


def test_meter_lines_carry_pid_and_window_and_deltas_sum_across_two_pids(caplog, monkeypatch, fresh):
    caplog.set_level(logging.INFO)
    for pid, reads in ((111, 3), (222, 2)):  # two programs (or a restart): each writes its own window's deltas
        monkeypatch.setattr(traffic.os, "getpid", lambda pid=pid: pid)
        traffic.meter.reset()
        for _ in range(reads):
            _read("plain.example")
        _read("plain.example", 429)
        traffic.meter.flush()
    rows = lines(caplog, "meter")
    assert [field(r, "pid") for r in rows] == ["111", "222"]
    assert all(re.search(rf"window={LOCAL_TIME}/{LOCAL_TIME}", r) for r in rows), "a local window with its offset"
    assert sum(int(field(r, "req")) for r in rows) == 7, "the deltas of the two pids add up to the real traffic"
    assert "2xx:3,429:1" in rows[0] and field(rows[0], "wire_bytes_in") == "4000"
    assert field(rows[0], "via") == "plain" and field(rows[0], "purposes") == "feed:4"


def test_meter_writes_the_top_12_hosts_and_one_row_for_the_others_with_hosts_only(caplog):
    caplog.set_level(logging.INFO)
    for number in range(15):
        for _ in range(number + 1):
            _read(f"host{number:02d}.example")
    traffic.meter.flush()
    rows = lines(caplog, "meter")
    assert len(rows) == 13
    named = [field(r, "host") for r in rows]
    assert named[0] == "host14.example" and named[11] == "host03.example" and named[12] == "others"
    assert field(rows[12], "req") == str(1 + 2 + 3)
    [total] = lines(caplog, "meter.total")
    assert field(total, "plain_req") == str(sum(range(1, 16)))
    assert not re.search(r"https?://|/jobs|\?", " ".join(rows)), "a host, never a path or a query"


def test_page_loads_are_a_row_of_their_own_with_bytes_as_a_floor(caplog):
    caplog.set_level(logging.INFO)
    traffic.page_load("plain.example")
    traffic.request_answered("plain.example", 200, 900, traffic.PAGE)
    traffic.page_bytes(5000)
    traffic.meter.flush()
    [row] = lines(caplog, "meter")
    assert field(row, "via") == "page" and field(row, "req") == "1"
    [total] = lines(caplog, "meter.total")
    assert field(total, "page_loads") == "1" and field(total, "page_bytes_floor") == "5000"


async def test_the_stop_writes_the_last_window_before_the_loop_closes(caplog):
    caplog.set_level(logging.INFO)
    _read("plain.example")  # a request in a running loop starts the meter's task
    assert traffic.meter.task is not None
    await traffic.stop_meter()
    assert len(lines(caplog, "meter")) == 1 and len(lines(caplog, "meter.stop")) == 1
    assert lines(caplog, "meter.start"), "the start marker"
    await traffic.stop_meter()
    assert len(lines(caplog, "meter.stop")) == 1, "a second stop writes nothing again"


async def test_the_stop_writes_the_window_even_when_the_meters_task_will_not_drain(caplog):
    caplog.set_level(logging.INFO)

    async def stubborn():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(60)  # a drain that does not come

    task = asyncio.ensure_future(stubborn())
    traffic.meter.task = task
    await asyncio.sleep(0)
    _read("plain.example")
    await traffic.stop_meter(timeout=0.05)
    assert len(lines(caplog, "meter")) == 1 and len(lines(caplog, "meter.stop")) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_a_control_click_load_is_counted_in_the_request_count(tmp_path):
    driver = cf.PageDriver(tmp_path / cf.PROFILE_FOLDER)

    async def load(*args, **kwargs):
        return None

    class Tab:
        url = "https://jobs.example.test/a?x=1"
        wait_for_load_state = staticmethod(load)

    tab = Tab()
    asyncio.run(driver.loaded(tab))
    assert refusal_log._hosts["jobs.example.test"][0] == 1, "counted for the pace check and the request number"
    assert traffic.figures()["page_loads"] == 1


# --- the pace breach, the refusal, the held-back and the error lines ------------------------------------------------


def test_pace_breach_logs_the_first_three_per_host_per_hour_and_counts_the_rest(caplog, fresh):
    caplog.set_level(logging.WARNING)
    refusal_log.sent("plain.example", asked=1.0, fetcher=1)
    for _ in range(6):
        fresh.value += 0.1
        refusal_log.sent("plain.example", asked=1.0, fetcher=2)
    breaches = lines(caplog, "pace.breach")
    assert len(breaches) == 3
    first = breaches[0]
    assert field(first, "host") == "plain.example" and field(first, "gap") == "0.1" and field(first, "asked") == "1.0"
    assert field(first, "fetcher") != field(first, "prev_fetcher") and "caller=" in first and "purpose=" in first
    assert traffic.meter.entry("plain.example", "plain").over_pace == 6, "the rest are counted for the meter"
    fresh.value += 3700
    refusal_log.sent("plain.example", asked=1.0, fetcher=2)
    refusal_log.sent("plain.example", asked=1.0, fetcher=3)
    assert len(lines(caplog, "pace.breach")) == 4, "a new hour logs again"


def test_a_request_kept_to_its_pace_is_no_breach(caplog, fresh):
    caplog.set_level(logging.WARNING)
    refusal_log.sent("plain.example", asked=1.0, fetcher=1)
    fresh.value += 0.9
    refusal_log.sent("plain.example", asked=1.0, fetcher=2)
    assert lines(caplog, "pace.breach") == []


def test_one_refusal_line_per_event_with_headers_on_the_first_per_host_and_cookie_count_not_values(caplog, fresh):
    caplog.set_level(logging.WARNING)
    facts = refusal_log.Facts([("User-Agent", "x"), ("Cookie", "a=SECRETVALUE; b=2")], "h2", "TLSv1.3")
    for _ in range(2):
        refusal_log.sent("plain.example")
        refusal_log.refused("plain.example", 403, None, facts=facts)
    refusal_log.sent("other.example")
    refusal_log.refused("other.example", 403, None, facts=facts)
    first, second, other = lines(caplog, "refusal")
    assert field(first, "header_names") == "User-Agent,Cookie" and field(first, "cookies") == "2"
    assert "header_names" not in second and field(second, "cookies") == "2"
    assert "header_names" in other, "the first refusal of each host in a night"
    assert "SECRETVALUE" not in " ".join((first, second, other))
    refusal_log.new_night("2026-12-02")
    refusal_log.refused("plain.example", 403, None, facts=facts)
    assert "header_names" in lines(caplog, "refusal")[-1], "a new night says them again"


async def test_a_request_held_back_by_a_stop_is_said_once_an_hour_per_host_and_reason(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(host_stops, "stopped_reason", lambda host, now=None: "plain.example answered 403")
    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
                           per_host_seconds=0)
    for _ in range(3):
        with pytest.raises(polite.Stopped):
            await fetch.get("https://plain.example/jobs?q=secret")
    [said] = lines(caplog, "fetch.held")
    assert field(said, "host") == "plain.example" and field(said, "reason") == "stopped" and "secret" not in said
    assert traffic.meter.entry("plain.example", "plain").held_back == 3, "the rest are counted in the meter"


async def test_transport_errors_log_the_first_three_per_host_per_window_and_the_rest_are_counted(caplog):
    caplog.set_level(logging.INFO)

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectError("no route", request=request)

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    for _ in range(5):
        with pytest.raises(httpx.ConnectError):
            await fetch.get("https://plain.example/jobs")
    errors = lines(caplog, "fetch.error")
    assert len(errors) == 3 and field(errors[0], "kind") == "ConnectError"
    assert traffic.meter.entry("plain.example", "plain").errors == 5
    await traffic.stop_meter()


async def test_the_robots_line_is_one_compact_line_with_the_result(caplog):
    caplog.set_level(logging.INFO)

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 3\n")
        return httpx.Response(200, text="ok")

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    await fetch.get("https://kept.example/jobs")
    [said] = lines(caplog, "robots")
    assert field(said, "host") == "kept.example" and field(said, "result") == "kept" and field(said, "status") == "200"
    await traffic.stop_meter()


# --- stops --------------------------------------------------------------------------------------------------------


async def test_stop_set_and_ended_lines_carry_local_times_and_how_it_ended(js, caplog):
    caplog.set_level(logging.INFO)
    now = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "plain.example", now, "plain.example answered 403")
        await session.commit()
    [made] = lines(caplog, "stop.set")
    assert field(made, "key") == "plain.example" and field(made, "kind") == "stop"
    assert field(made, "refusals_before") == "0" and field(made, "refusals_after") == "1"
    assert re.fullmatch(LOCAL_TIME, field(made, "until")) and re.fullmatch(LOCAL_TIME, field(made, "at"))
    async with db.session_factory()() as session:
        assert await host_stops.clear_count(session, OWNER, "plain.example", datetime(2026, 12, 4, tzinfo=UTC))
        await session.commit()
    [cleared] = lines(caplog, "stop.ended")
    assert field(cleared, "how") == "success_clear" and re.fullmatch(LOCAL_TIME, field(cleared, "ended_at"))
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "other.example", now, "other.example answered 403")
        await host_stops.lift(session, OWNER, "other.example")
        await session.commit()
    assert field(lines(caplog, "stop.ended")[-1], "how") == "owner_lift"


def test_a_stop_that_runs_out_is_said_to_have_expired_once(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    now = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    monkeypatch.setattr(host_stops, "_stopped", {"plain.example": "plain.example answered 403"})
    monkeypatch.setattr(host_stops, "_ends", {"plain.example": now})
    assert host_stops.stopped_reason("plain.example", datetime(2026, 12, 2, tzinfo=UTC)) is None
    assert host_stops.stopped_reason("plain.example", datetime(2026, 12, 2, tzinfo=UTC)) is None
    [ended] = lines(caplog, "stop.ended")
    assert field(ended, "how") == "expired" and re.fullmatch(LOCAL_TIME, field(ended, "ended_at"))


async def test_a_refusal_at_a_host_with_a_stop_in_force_is_said_once_an_hour(js, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    later = datetime(2099, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(host_stops, "_stopped", {"plain.example": "answered 403"})
    monkeypatch.setattr(host_stops, "_ends", {"plain.example": later})
    for _ in range(3):
        await host_stops.record_fetch_refusal("plain.example", 403)
    [said] = lines(caplog, "stop.in_force")
    assert field(said, "counted") == "no" and re.fullmatch(LOCAL_TIME, field(said, "until"))


async def test_the_stops_loaded_at_start_are_said_with_their_count_and_soonest_ends(js, caplog):
    caplog.set_level(logging.INFO)
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    [said] = lines(caplog, "stops.loaded")
    assert field(said, "count") == "0" and field(said, "soonest_ends") == "none"


# --- leases, offsets, the plan ----------------------------------------------------------------------------------------


async def test_a_wait_over_60_seconds_logs_the_holder_and_how_long_it_held(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    clock = SimpleNamespace(value=5000.0)
    monkeypatch.setattr(groups, "now", lambda: clock.value)
    release, held = asyncio.Event(), asyncio.Event()

    async def holder():
        async with groups.site_turn("system:lease", "board-a", groups.BATCH):
            held.set()
            await release.wait()

    async def waiter():
        async with groups.site_turn("system:lease", "board-b", groups.BATCH):
            pass

    first = asyncio.create_task(holder())
    await held.wait()
    clock.value += 30
    second = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    clock.value += 120
    release.set()
    await asyncio.gather(first, second)
    [said] = lines(caplog, "lease.wait")
    assert field(said, "holder_site") == "board-a" and field(said, "held_for") == "30"
    assert field(said, "waited") == "120"
    assert field(said, "outcome") == "handed" and field(said, "site") == "board-b"


async def test_a_short_wait_is_not_said(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    clock = SimpleNamespace(value=5000.0)
    monkeypatch.setattr(groups, "now", lambda: clock.value)
    release, held = asyncio.Event(), asyncio.Event()

    async def holder():
        async with groups.site_turn("system:lease", "board-a", groups.BATCH):
            held.set()
            await release.wait()

    first = asyncio.create_task(holder())
    await held.wait()
    second = asyncio.create_task(groups.site_turn("system:lease", "board-b", groups.BATCH).__aenter__())
    await asyncio.sleep(0)
    clock.value += 20
    release.set()
    await asyncio.gather(first, second)
    assert lines(caplog, "lease.wait") == []


async def test_the_start_offset_sleep_of_a_group_is_logged_once_with_whether_a_lease_is_held(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-12-01", window_seconds=3600)
    async with night.turn("system:offset", "board-a"):
        pass
    async with night.turn("system:offset", "board-b"):
        pass
    [said] = lines(caplog, "offset.sleep")
    assert field(said, "group") == "system:offset" and field(said, "holding_lease") == "no" and len(slept) == 1


async def test_the_plan_line_says_counted_and_stored_and_warns_when_the_stored_count_would_shrink_by_over_half(
        js, caplog):
    caplog.set_level(logging.INFO)
    night = groups.Night("2026-12-01", window_seconds=3600)
    night.expect("system:plan", 4, 200)
    [plan] = lines(caplog, "plan.group")
    assert field(plan, "counted") == "200" and field(plan, "stored") == "200" and field(plan, "night") == "2026-12-01"
    assert "window_s=" in plan and "offset_s=" in plan and "planned_gap_s=" in plan
    async with db.session_factory()() as session:
        row = await groups.group_row(session, OWNER, "system:plan")
        row.last_requests = 100
        await session.flush()
        for i in range(4):  # the group's four boards are read: only a finished night may lower the stored count
            night.add(f"b{i}", "system:plan", "lane")
            night.done(f"b{i}")
        night.pacer("system:plan").done = 60
        await night.save_requests(session, OWNER, final=True)
        assert lines(caplog, "plan.shrink") == [], "60 of 100 is not over half gone"
        row.last_requests = 100
        night.pacer("system:plan").done = 20
        await night.save_requests(session, OWNER, final=True)
    [shrink] = lines(caplog, "plan.shrink")
    assert field(shrink, "stored") == "100" and field(shrink, "new") == "20"
    assert [r for r in caplog.records if r.getMessage().startswith("plan.shrink")][0].levelno == logging.WARNING


# --- the light check and the tunnel -----------------------------------------------------------------------------------


async def test_a_light_check_pause_logs_the_three_hosts_and_the_local_proxy_port_state_only(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(light_check, "on", True)
    monkeypatch.setattr(egress, "proxy_port_state", lambda: "closed")

    class Down:
        async def ping(self, url):
            return False

    for host in ("one.example", "two.example", "three.example"):
        await light_check.after(Down(), f"https://{host}/jobs?q=secret")
    [paused] = lines(caplog, "light.pause")
    assert field(paused, "hosts") == "one.example,two.example,three.example" and field(paused, "proxy_port") == "closed"
    assert "secret" not in paused and "http" not in paused
    traffic.meter.flush()  # the heartbeat rides the meter's flush: one line every 30 minutes while paused
    assert len(lines(caplog, "light.paused")) == 1
    traffic.meter.flush()
    assert len(lines(caplog, "light.paused")) == 1, "not twice inside 30 minutes"

    class Up:
        async def ping(self, url):
            return True

    await light_check.after(Up(), "https://one.example/")
    [resumed] = lines(caplog, "light.resume")
    assert field(resumed, "how") == "connected" and field(resumed, "host") == "one.example"


async def test_the_tunnel_says_a_change_of_verdict_and_not_each_check(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(egress, "_verdict", None)
    monkeypatch.setattr(egress, "proxy_port_state", lambda: "open")
    down = "The tunnel does not answer, so nothing was read."
    answers = [down, down, None]

    async def decide(_settings):
        return answers.pop(0)

    monkeypatch.setattr(egress, "_decide", decide)
    chosen = SimpleNamespace(wireguard_config="tunnel.conf", search_from="DE")
    for _ in range(3):
        await egress.verify(chosen)
    verdicts = lines(caplog, "tunnel.verdict")
    assert [field(v, "ok") for v in verdicts] == ["no", "yes"], "the repeated failure is one line"
    assert field(verdicts[0], "proxy_port") == "open"
    monkeypatch.setattr(egress, "proxy_url", lambda: "http://127.0.0.1:1")
    traffic.meter.flush()
    traffic.meter.flush()
    assert len(lines(caplog, "tunnel.hb")) == 1, "a tunnel line every 30 minutes at most"


async def test_the_first_tunnel_failure_of_a_window_is_said_and_the_rest_are_not(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(egress, "proxy_url", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(egress, "proxy_port_state", lambda: "closed")

    async def broken(proxy):
        raise httpx.ConnectError("no")

    monkeypatch.setattr(egress, "exit_country", broken)
    chosen = SimpleNamespace(wireguard_config="tunnel.conf", search_from="DE")
    for _ in range(3):
        assert await egress._decide(chosen) is not None
    assert len(lines(caplog, "tunnel.fail")) == 1


async def test_a_transport_error_line_says_the_request_number_the_wait_since_an_answer_and_the_connection(caplog,
                                                                                                         fresh):
    caplog.set_level(logging.INFO)
    calls = []

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(200, text="ok")
        raise httpx.ConnectError("closed", request=request)

    monkey_clock = fresh
    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    await fetch.get("https://plain.example/a")
    polite.CLOCK, saved = (lambda: monkey_clock.value + 30.0), polite.CLOCK
    try:
        with pytest.raises(httpx.ConnectError):
            await fetch.get("https://plain.example/b")
    finally:
        polite.CLOCK = saved
    [said] = lines(caplog, "fetch.error")
    assert field(said, "request_no") == "3", "robots.txt, the first page, then this one"
    assert field(said, "since_answer_s") != "none"
    assert field(said, "connection") == "unknown"
    await traffic.stop_meter()
