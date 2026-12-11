"""Each refusal is logged with the requests before it and the wait asked for (the owner, 2026-11-24: refusals from the
app's pace, or from the exit's address? A refusal on request 2 is not about pace, one on request 300 may be). Log only.
Made-up hosts and job system; no network; an injected clock; the real logging set-up."""

import logging
from types import SimpleNamespace

import httpx
import pytest

from app import log_setup
from app.jobsearch import adapters
from app.jobsearch.fetch import polite, refusal_log
from app.sites import registry


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    now = SimpleNamespace(value=100.0)
    monkeypatch.setattr(refusal_log, "CLOCK", lambda: now.value)
    monkeypatch.setattr(refusal_log.egress, "exit_name", lambda: "Examplia")
    refusal_log.new_night("none")
    refusal_log.new_night("2026-11-23")
    yield now
    refusal_log.new_night("none")


@pytest.fixture
def system(monkeypatch):
    boards = {"sysa.test": SimpleNamespace(key="sysa", name="Sysa", kind="job_system", public_api=True)}
    monkeypatch.setattr(registry, "for_host", lambda host: next(
        (r for d, r in boards.items() if (host or "").lower() == d or (host or "").lower().endswith("." + d)), None))
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())


def _lines(caplog) -> list[str]:
    """The refusal lines of the night log (one line per refusal since 2.48.0)."""
    return [r.getMessage() for r in caplog.records
            if r.name == "app.night.fetch" and r.getMessage().startswith("refusal ")]


def test_a_refusal_writes_one_line_with_every_field(caplog, fresh, system):
    caplog.set_level(logging.WARNING)
    refusal_log.sent("acme.sysa.test")
    fresh.value += 30
    refusal_log.sent("acme.sysa.test")
    refusal_log.sent("beta.sysa.test")
    fresh.value += 12
    refusal_log.refused("acme.sysa.test", 429, "90")
    (line,) = _lines(caplog)
    for part in ("host=acme.sysa.test", "status=429", "requests_host=2", "requests_system=3", "since_first_s=42",
                 "retry_after=90", "exit=Examplia", "ok_before=0", "gap_prev=30.0", "action=recorded"):
        assert part in line.split(), part


def test_a_host_with_no_job_system_and_no_wait_says_none(caplog, fresh):
    caplog.set_level(logging.WARNING)
    refusal_log.sent("plain.example")
    refusal_log.refused("plain.example", refusal_log.BOT_CHECK)
    (line,) = _lines(caplog)
    assert 'status="bot check"' in line and "requests_host=1" in line and "requests_system=none" in line
    assert "retry_after=none" in line


def test_the_counts_begin_again_with_a_new_search_day(caplog):
    caplog.set_level(logging.WARNING)
    for _ in range(5):
        refusal_log.sent("plain.example")
    refusal_log.new_night("2026-11-23")  # the same day: kept
    refusal_log.refused("plain.example", 403)
    refusal_log.new_night("2026-11-24")
    refusal_log.sent("plain.example")
    refusal_log.refused("plain.example", 403)
    first, second = _lines(caplog)
    assert "requests_host=5" in first and "requests_host=1" in second


async def test_the_polite_fetchers_429_writes_the_line_with_the_requests_sent_so_far(caplog):
    caplog.set_level(logging.WARNING)

    def handle(request):
        return httpx.Response(429, headers={"Retry-After": "0"}) if request.url.path == "/jobs" else httpx.Response(404)

    with pytest.raises(polite.Refused):
        await polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0).get(
            "https://plain.example/jobs")
    lines = _lines(caplog)
    assert len(lines) == 2 and "host=plain.example status=429" in lines[0] and "retry_after=0" in lines[0]
    assert "requests_host=2" in lines[0], "robots.txt and the first ask"
    assert "requests_host=3" in lines[1], "the asked-again"
    assert "action=floor_doubled" in lines[0]


def test_a_warning_from_the_fetchers_logger_reaches_the_engine_logs_handler(capsys, monkeypatch):
    """The real set-up (`log_setup.configure_logging`, which the engine calls as it starts): the refusal's one night
    line ends on the handler that writes the engine log (stderr)."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", logging.WARNING)
    log_setup.configure_logging()
    refusal_log.refused("plain.example", 429, "5")
    err = capsys.readouterr().err
    assert "app.night.fetch: refusal host=plain.example status=429" in err


def test_a_job_systems_night_line_counts_requests_answers_and_the_shortest_gap(caplog, fresh, system, monkeypatch):
    from datetime import UTC, datetime

    wall = SimpleNamespace(value=datetime(2026, 11, 28, 1, 4, tzinfo=UTC))
    monkeypatch.setattr(refusal_log, "WALL", lambda: wall.value)
    refusal_log.sent("acme.sysa.test")
    refusal_log.answered("acme.sysa.test", 200)
    fresh.value += 31
    refusal_log.sent("beta.sysa.test")
    refusal_log.answered("beta.sysa.test", 429)
    fresh.value += 60
    wall.value = datetime(2026, 11, 28, 6, 52, tzinfo=UTC)
    refusal_log.sent("acme.sysa.test")
    refusal_log.answered("acme.sysa.test", 500)
    first = datetime(2026, 11, 28, 1, 4, tzinfo=UTC).astimezone().strftime("%H:%M%z")
    last = datetime(2026, 11, 28, 6, 52, tzinfo=UTC).astimezone().strftime("%H:%M%z")
    assert refusal_log.night_line("system:sysa") == (
        f"job system sysa tonight: 3 requests {first} to {last}; 1 answered, 1 answered 429, 1 other; "
        "shortest gap 31 s; gaps median 46 s, longest 60 s; not rested")
    refusal_log.rested("system:sysa")
    assert refusal_log.night_line("system:sysa").endswith(f"rested {last}")
    caplog.set_level(logging.INFO)
    refusal_log.write_night_line("system:sysa")
    [night] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("job_system.night")]
    assert "system=sysa requests=3" in night and "median_gap_s=46" in night and "longest_gap_s=60" in night
    local_first = datetime(2026, 11, 28, 1, 4, tzinfo=UTC).astimezone().isoformat(timespec="seconds")
    assert local_first in night, "local time, with the offset"


def test_a_new_search_day_starts_the_night_line_again(fresh, system):
    refusal_log.sent("acme.sysa.test")
    refusal_log.new_night("2026-11-24")
    assert refusal_log.night_line("system:sysa") is None


def test_a_host_of_no_job_system_writes_no_night_line(caplog, fresh, system):
    caplog.set_level(logging.INFO)
    refusal_log.sent("plain.test")
    refusal_log.answered("plain.test", 200)
    refusal_log.write_night_line("plain.test")
    assert refusal_log.night_line("plain.test") is None
    assert not [r for r in caplog.records if r.getMessage().startswith("job_system.night")]


def _request_records(caplog) -> list[str]:
    return _lines(caplog)


async def test_a_refusal_writes_the_request_record_with_cookie_and_authorization_values_as_their_length(caplog, fresh):
    """The owner, 2026-11-28 (question 4 D): log the request's headers and protocol with each refusal. Log only."""
    caplog.set_level(logging.WARNING)

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429, headers={"Retry-After": "7"})

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    await fetch.get("https://plain.example/jobs", headers={"Authorization": "Bearer secret-value-1",
                                                           "Cookie": "a=secret-cookie-1; b=secret-cookie-2",
                                                           "X-Csrf-Token": "secret-token-1"}, patient=False)
    [record, *_] = _request_records(caplog)
    assert "host=plain.example status=429" in record and "has_retry_after=yes" in record
    assert "cookies=2" in record and "kind=page" in record and "vpn=no" in record
    assert "requests_host=2" in record, "robots.txt, then the ask"
    assert "protocol=" in record and "tls=" in record
    assert "authorization,cookie,x-csrf-token" in record, "the names in the order sent, never a value"
    for secret in ("secret-value-1", "secret-cookie-1", "secret-cookie-2", "secret-token-1"):
        assert secret not in record
    await fetch.get("https://plain.example/other", headers={"Cookie": "a=1"}, patient=False)
    assert "header_names=" not in _request_records(caplog)[1], "headers: the first refusal of a host in a night only"


async def test_a_bot_check_refusal_and_a_robots_refusal_write_the_record_with_their_kinds(caplog, fresh):
    caplog.set_level(logging.WARNING)

    def handle(request):
        return httpx.Response(401) if request.url.path == "/robots.txt" else httpx.Response(200, text="ok")

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    await fetch.get("https://plain.example/jobs")
    [record] = _request_records(caplog)
    assert "status=401" in record and "kind=robots" in record and "has_retry_after=no" in record


def test_the_record_names_a_kind_a_caller_says_and_nothing_logs_a_value(caplog, fresh):
    caplog.set_level(logging.WARNING)
    with refusal_log.reading(refusal_log.FEED):
        refusal_log.refused("plain.example", 403, None, facts=refusal_log.Facts(
            [("Cookie", "x=1"), ("Accept", "*/*")], "h2", "TLSv1.3 alpn=h2"))
    [record] = _request_records(caplog)
    assert "kind=feed" in record and "protocol=h2" in record and "tls=\"TLSv1.3 alpn=h2\"" in record
    assert "header_names=Cookie,Accept" in record and "cookies=1" in record and "x=1" not in record
