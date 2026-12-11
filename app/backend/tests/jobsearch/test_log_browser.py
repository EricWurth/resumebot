"""The browser's night lines (2.48.0): one `browser.item` line for each turn of an item (settled, held or handed back),
the lease holder on a hold, a WARNING for a slow or often tried item, the 5-minute browser sample while a browser is
up, the browser's start, restart and crash with their reasons, and rate-limited hand-back gate refusals. Everything
goes to `night.log` through `app.night.fetch`; a line holds hosts and names only, never a path or a query. Fakes only:
made-up hosts, no browser, no network, no sleeps."""

import contextlib
import logging
import re
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import handback
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.handback import BrowserWorkError
from app.jobsearch.fetch import groups, traffic
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import CAREERS, NOW, _sourced, no_browser  # noqa: F401  (the fixture)
from tests.support import DEFAULT_OWNER as OWNER

browser_world_marks = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")
NIGHT = "app.night.fetch"
CODE = "code-test0001"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    clock = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(traffic, "CLOCK", lambda: clock.value)
    traffic._limits.clear()
    yield clock
    traffic._limits.clear()
    groups._LEASES.clear()  # a test's made-up lease holder must not hide a group from the next test


def lines(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == NIGHT and r.getMessage().split(" ")[0] == event]


def field(line: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\"[^\"]*\"|\S+)", line)
    assert found, f"{name} is not in {line}"
    return found.group(1).strip('"')


# --- browser.item -------------------------------------------------------------------------------------------------


def test_an_item_line_names_its_outcome_group_and_where_the_seconds_went(caplog):
    timing = browser_code.Timing(pace_wait=12.0, lock_wait=3.0, read=4.0, paged=True)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        browser_code.say_item(browser_code.SETTLED, "item-1", "read", "alpha.test", timing, None, result="found")
    (record,) = lines(caplog, "browser.item")
    text = record.getMessage()
    assert record.levelno == logging.INFO
    assert field(text, "outcome") == "settled" and field(text, "group") == "alpha.test"
    assert field(text, "path") == "code" and field(text, "pace_wait") == "12.0" and field(text, "lock_wait") == "3.0"
    assert field(text, "read") == "4.0" and field(text, "result") == "found" and field(text, "tries") == "0"


@pytest.mark.parametrize("outcome", [browser_code.HELD, browser_code.HANDED_BACK])
def test_a_failed_turn_logs_the_waits_it_was_in_and_why(caplog, outcome):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        browser_code.say_item(outcome, "item-2", "read", "alpha.test", browser_code.Timing(lock_wait=40.0), None,
                              reason="it took too long", last_wait="the page gap of alpha.test")
    text = lines(caplog, "browser.item")[0].getMessage()
    assert field(text, "outcome") == outcome and field(text, "lock_wait") == "40.0"
    assert "page gap of alpha.test" in text and "it took too long" in text


def test_the_waits_helper_names_the_last_wait_or_nothing():
    assert browser_code._waits(None) == {}
    assert browser_code._waits(SimpleNamespace(last_wait=None)) == {}
    assert browser_code._waits(SimpleNamespace(last_wait="a gap")) == {"last_wait": "a gap"}


def test_an_item_over_300_seconds_is_a_warning(monkeypatch, caplog):
    monkeypatch.setattr(browser_code.time, "monotonic", lambda: 1000.0)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        browser_code.say_item("settled", "a", "read", "alpha.test", None, 1000.0 - 301.0)
        browser_code.say_item("settled", "b", "read", "alpha.test", None, 1000.0 - 299.0)
    slow, quick = lines(caplog, "browser.item")
    assert slow.levelno == logging.WARNING and field(slow.getMessage(), "took") == "301.0"
    assert quick.levelno == logging.INFO


def test_an_item_on_its_third_try_is_a_warning(caplog):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        browser_code.say_item("settled", "a", "read", "alpha.test", None, None, tries=2)
        browser_code.say_item("settled", "b", "read", "alpha.test", None, None, tries=3)
    second, third = lines(caplog, "browser.item")
    assert second.levelno == logging.INFO and third.levelno == logging.WARNING


def test_an_item_line_carries_no_address_or_query(caplog):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        browser_code.say_item("held", "a", "read", "alpha.test", None, None,
                              reason="could not load https://alpha.test/jobs/1?token=secret")
    text = lines(caplog, "browser.item")[0].getMessage()
    assert "token" not in text and "/jobs/1" not in text and "alpha.test" in text


def test_a_hold_names_the_holder_site_and_how_long_it_held_and_nothing_else(monkeypatch):
    lease = groups._Lease()
    lease.site, lease.since, lease.holders = "beta.test", 100.0, ["turn"]
    monkeypatch.setattr(groups, "now", lambda: 160.0)

    async def run():
        groups._LEASES.setdefault(__import__("asyncio").get_running_loop(), {})[
            groups.group_of_host("alpha.test")] = lease
        return browser_code.lease_holder("alpha.test")

    import asyncio

    assert asyncio.run(run()) == {"holder_site": "beta.test", "held_for": 60}


@browser_world_marks
async def test_an_item_held_by_another_sites_lease_logs_one_held_line_with_the_holder(js, monkeypatch, caplog):
    await browser_world(extra_sites=False)
    await _sourced(1)

    async def read(job, hosts, turn):
        lease = groups._Lease()
        lease.site, lease.since, lease.holders = "beta.test", 100.0, ["turn"]
        monkeypatch.setattr(groups, "now", lambda: 160.0)
        import asyncio

        groups._LEASES.setdefault(asyncio.get_running_loop(), {})[groups.group_of_host(job.domain)] = lease
        raise browser_code.LeaseHeld("the page could not be loaded now")

    monkeypatch.setattr(browser_code, "read_by_code", read)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        assert await browser_code.code_once(OWNER, CODE, NOW) is True
    (record,) = lines(caplog, "browser.item")
    text = record.getMessage()
    assert field(text, "outcome") == "held" and field(text, "holder_site") == "beta.test"
    assert field(text, "held_for") == "60" and field(text, "hold_for") != "0"
    assert "http" not in text and "?" not in text


@browser_world_marks
async def test_a_settled_item_logs_one_settled_line_and_a_passed_on_one_logs_handed_back(js, monkeypatch, caplog):
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)

    async def read(job, hosts, turn):
        timing = browser_code._timing.get()
        timing.pace_wait, timing.paged = 7.0, True
        return {"result": bp.GONE, "url": link, "note": "The listing says: closed"}

    monkeypatch.setattr(browser_code, "read_by_code", read)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        assert await browser_code.code_once(OWNER, CODE, NOW) is True
    (record,) = lines(caplog, "browser.item")
    text = record.getMessage()
    assert field(text, "outcome") == "settled" and field(text, "result") == bp.GONE
    assert field(text, "pace_wait") == "7.0" and field(text, "path") == "code" and "closed" not in text
    assert (await items(kind="read"))[0].state == "done"


# --- the browser's own lines --------------------------------------------------------------------------------------


class _Driver:
    crashed = False
    last_memory = 2 * 1024 ** 3
    _busy = ("a", "b")

    async def start(self):
        pass

    async def stop(self):
        pass

    @contextlib.asynccontextmanager
    async def tab(self):
        yield object()


async def test_the_sample_is_said_only_while_a_driver_is_up(caplog):
    shared = cf.SharedBrowser(make=_Driver, idle=3600)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        assert shared.sample() is False
        assert lines(caplog, "browser.sample") == []
        shared.driver = _Driver()
        assert shared.sample() is True
    (record,) = lines(caplog, "browser.sample")
    text = record.getMessage()
    assert field(text, "tabs") == "2" and field(text, "memory_mb") == "2048" and field(text, "crashed") == "no"


async def test_the_sampler_ends_with_its_browser_and_runs_every_five_minutes(monkeypatch, caplog):
    assert cf.SAMPLE_SECONDS == 300.0
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(cf.asyncio, "sleep", sleep)
    shared = cf.SharedBrowser(make=_Driver, idle=3600)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        await shared._sampling()  # no driver up: one look, then it ends
    assert slept == [300.0] and lines(caplog, "browser.sample") == []


async def test_a_browser_start_says_why_and_a_restart_says_its_reason(monkeypatch, caplog):
    monkeypatch.setattr(cf, "MAX_AGE_SECONDS", 0.0)
    shared = cf.SharedBrowser(make=_Driver, idle=3600)
    with caplog.at_level(logging.INFO, logger=NIGHT):
        async with shared.tab("jobs.example.test"):
            pass
        async with shared.tab("jobs.example.test"):
            pass
    starts, restarts = lines(caplog, "browser.start"), lines(caplog, "browser.restart")
    assert [field(r.getMessage(), "reason") for r in starts] == ["first start", "it has been up 0 minutes"]
    # 2.54.4: a browser that is due restarts when its last read lets go of it, so each of the two tabs ends in one
    assert len(restarts) == 2 and restarts[0].levelno == logging.WARNING
    assert field(restarts[0].getMessage(), "reason") == "it has been up 0 minutes"
    await shared.close()
    if shared._sampler is not None:
        shared._sampler.cancel()


# --- the hand-back's gates ----------------------------------------------------------------------------------------


def test_a_gate_refusal_logs_its_measured_values_and_only_three_an_hour(caplog, fresh):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        for _ in range(5):
            with pytest.raises(BrowserWorkError):
                handback._note("no", "say why")
    said = lines(caplog, "handback.refused")
    assert len(said) == 3
    text = said[0].getMessage()
    assert field(text, "gate") == "note_length" and field(text, "length") == "2"
    assert field(text, "min") == str(handback.NOTE_MIN) and field(text, "max") == str(handback.NOTE_MAX)
    fresh.value += 3601.0
    with caplog.at_level(logging.INFO, logger=NIGHT):
        with pytest.raises(BrowserWorkError):
            handback._note("no", "say why")
    assert len(lines(caplog, "handback.refused")) == 4


def test_each_gate_has_its_own_hourly_allowance_and_no_line_holds_the_text(caplog):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        for _ in range(4):
            with pytest.raises(BrowserWorkError):
                handback._note("x" * (handback.NOTE_MAX + 50), "say why")
        with pytest.raises(BrowserWorkError):
            handback._whole("")
    said = lines(caplog, "handback.refused")
    assert [field(r.getMessage(), "gate") for r in said] == ["note_length"] * 3 + ["text_missing"]
    assert all("xxxx" not in r.getMessage() for r in said)


def test_a_note_that_passes_logs_no_refusal(caplog):
    with caplog.at_level(logging.INFO, logger=NIGHT):
        assert handback._note("the page said the role is closed", "say why")
    assert lines(caplog, "handback.refused") == []
