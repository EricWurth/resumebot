"""The night's scorecard (`work/scorecard.py`): reads settled, new postings, sites reached, Claude items by kind, bytes
and the page browser's peak memory, kept for the day once its last ticked block has ended, returned whole by
`night.summary`, and the browser queue counted by domain. Fakes only: made-up rows, the meter's own counters, an
injected clock."""

import json
import logging
import uuid
from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch import facts
from app.jobsearch.browser.camoufox import SharedBrowser
from app.jobsearch.fetch import day_counts, traffic
from app.jobsearch.missions import core as missions
from app.jobsearch.models import AgentSpend, BrowserAttempt, BrowserDomain, BrowserItem, CostNight, JobPosting
from app.jobsearch.owner_actions import runner
from app.jobsearch.work import day_tally, hours, scorecard
from tests.jobsearch.test_night_backup import MORNING, WINDOW_PROFILE
from tests.support import OWNER, load_profile


@pytest.fixture(autouse=True)
def _fresh_meter():
    """Each test reads the meter alone: it begins empty and is emptied after, in any order or worker."""
    traffic.new_night()
    yield
    traffic.new_night()


DAY = date(2026, 11, 22)
AT = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)


def _item(domain: str, state: str = "waiting", kind: str = "listing") -> BrowserItem:
    return BrowserItem(id=uuid.uuid4(), owner=OWNER, kind=kind, target=str(uuid.uuid4()), link=f"https://{domain}/x",
                       domain=domain, state=state, tries=0, next_at=AT, priority=1, order_at=AT, code_only=False,
                       created_at=AT)


async def _seed_day() -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        a, b = _item("one.example.test", "done"), _item("two.example.test", "done", "read")
        session.add_all([a, b])
        await session.flush()
        for item, outcome in ((a, "done"), (a, "done"), (b, "done"), (b, "no_result")):
            session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind=item.kind, session_id="code-1", at=AT,
                                       outcome=outcome))
        session.add(JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats="feedsys", ext_id="1", company="Acme",
                               title="Analyst", match_key="acme|analyst", first_seen=AT, last_seen=AT, links=[]))
        session.add_all([AgentSpend(owner=OWNER, session_id=f"s{i}", kind=kind, cost_usd=0.5, at=AT)
                         for i, kind in enumerate(("scout", "scout", "analyst"))])
        await session.commit()


COUNTERS = {"plain_requests": 4, "plain_bytes": 1_000, "page_loads": 3, "page_bytes": 5_000,
            "browser_peak_bytes": 2 * 1024 ** 3, "plain_hosts": 2, "browser_hosts": 2}


async def test_the_scorecard_fills_every_field_from_the_days_rows_and_the_meter(js):
    await _seed_day()
    async with db.session_factory()() as session:
        card = await scorecard.measure(session, OWNER, DAY, counters=COUNTERS)
    assert card["reads_settled"] == {"total": 3, "by_kind": {"listing": 2, "read": 1}}, "a lease that ran out is none"
    assert card["postings_new"] == 1
    assert card["sites_reached"] == {"page_browser": 2, "plain_hosts": 2, "browser_hosts": 2}
    assert card["claude_items"] == {"total": 3, "by_kind": {"analyst": 1, "scout": 2}, "usd": 1.5}
    assert card["downloaded"]["total_bytes"] == 6_000
    assert card["browser_peak_bytes"] == 2 * 1024 ** 3
    assert "3 reads settled" in scorecard.line(card) and "2.00 GB" in scorecard.line(card)


def test_the_meter_keeps_the_largest_memory_the_hosts_reached_and_forgets_them_with_the_night():
    traffic.memory(1_000)
    traffic.memory(3_000)
    traffic.memory(2_000)
    traffic.plain_request("A.example.test")
    traffic.plain_request("a.example.test")
    traffic.page_load("b.example.test")
    got = traffic.figures()
    assert (got["browser_peak_bytes"], got["plain_hosts"], got["browser_hosts"], got["plain_requests"]) == (
        3_000, 1, 1, 2)
    traffic.new_night()
    assert traffic.figures()["browser_peak_bytes"] == 0 and traffic.figures()["plain_hosts"] == 0


async def test_the_browsers_thirty_second_look_feeds_the_peak():
    def looked(profile):
        return 7_000

    shared = SharedBrowser(memory=looked)
    await shared._too_big(type("D", (), {"profile": None})())
    assert traffic.figures()["browser_peak_bytes"] == 7_000


async def test_a_restart_that_lost_the_counters_stores_them_unknown_not_zero(js):
    await _seed_day()
    after = {**COUNTERS, "plain_requests": 0, "plain_bytes": 0, "page_loads": 0, "page_bytes": 0,
             "browser_peak_bytes": 0, "plain_hosts": 0, "browser_hosts": 0, "started": AT.replace(hour=5)}
    async with db.session_factory()() as session:
        card = await scorecard.measure(session, OWNER, DAY, counters=after)
        whole = await scorecard.measure(session, OWNER, DAY, counters={**COUNTERS, "started": AT.replace(hour=1)})
    assert card["counters_measured"] is False
    assert card["downloaded"] == dict.fromkeys(("plain_requests", "plain_bytes", "page_loads", "page_bytes",
                                                "total_bytes"))
    assert card["browser_peak_bytes"] is None and card["sites_reached"]["plain_hosts"] is None
    assert card["reads_settled"]["total"] == 3, "what the database holds is still counted"
    assert "downloaded unknown" in scorecard.line(card)
    assert whole["counters_measured"] is True and whole["downloaded"]["total_bytes"] == 6_000


async def test_the_scorecard_is_kept_once_when_the_last_block_ends_and_one_line_goes_to_the_log(
        js, caplog, monkeypatch):
    await _seed_day()
    day_tally.reset()
    day_counts.reset()
    traffic.memory(1024 ** 3)
    day_counts.note(MORNING)  # the engine's minute: the meter's peak goes to the day's tally, which the card reads
    day_tally._first[hours.day_of(MORNING)] = "2026-11-22T01:00:00+00:00"  # counting began before the day's work
    caplog.set_level(logging.INFO, logger=scorecard.log.name)
    assert await scorecard.note_if_due(OWNER, MORNING) is True
    assert await scorecard.note_if_due(OWNER, MORNING) is False, "once for a day"
    async with db.session_factory()() as session:
        card = await scorecard.stored(session, OWNER, DAY)
    assert card is not None and card["reads_settled"]["total"] == 3 and card["browser_peak_bytes"] == 1024 ** 3
    assert [r.getMessage() for r in caplog.records if "night scorecard" in r.getMessage()] == [scorecard.line(card)]


async def test_night_summary_gives_the_scorecard_and_a_runs_summary_in_full(js):
    await _seed_day()
    long = "x" * 900
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        await missions.open_run(session, OWNER, missions.READ, started_by="test", summary=long, started={}, at=AT)
        await facts.put(session, OWNER, scorecard.key_of(DAY), json.dumps({"night": "2026-11-22", "postings_new": 9}))
        await session.commit()
    async with db.session_factory()() as session:
        got = await runner.read(session, OWNER, "night.summary", {"night": "2026-11-22"})
    result = got["result"]
    assert result["scorecard"] == {"night": "2026-11-22", "postings_new": 9}
    assert [r["summary"] for r in result["runs"]] == [long], "not cut at 200 characters"


async def test_queues_count_the_browser_items_by_state_kind_domain_group_and_rest(js):
    async with db.session_factory()() as session:
        session.add_all([_item("one.example.test"), _item("one.example.test"),
                         _item("two.example.test", "leased", "read"),
                         _item("three.example.test", "done")])
        session.add(BrowserDomain(owner=OWNER, domain="one.example.test", cool_until=datetime(2999, 1, 1, tzinfo=UTC)))
        await session.commit()
        got = await runner.read(session, OWNER, "queues", {})
    rows = {(r["state"], r["kind"], r["domain"]): r for r in got["result"]["by_domain"]}
    assert set(rows) == {("waiting", "listing", "one.example.test"), ("leased", "read", "two.example.test")}
    one = rows[("waiting", "listing", "one.example.test")]
    assert one["items"] == 2 and one["group"] and one["rest_until"].startswith("2999-01-01")
    assert rows[("leased", "read", "two.example.test")]["rest_until"] is None


async def test_the_card_carries_the_tunnels_bytes_when_the_day_has_them_and_none_when_not(js):
    await _seed_day()
    async with db.session_factory()() as session:
        card = await scorecard.measure(session, OWNER, DAY, counters=COUNTERS)
    assert card["tunnel"] is None and "tunnel unknown" in scorecard.line(card), "not a zero"
    got = {"rx_bytes": 2_000_000_000, "tx_bytes": 500_000_000, "total_bytes": 2_500_000_000, "total_gb": 2.5,
           "shares": None, "measured_from": "2026-11-22T01:00:00+00:00"}
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=0.0, sessions=0, data={"tunnel": got}))
        await session.commit()
    async with db.session_factory()() as session:
        card = await scorecard.measure(session, OWNER, DAY, counters=COUNTERS)
    assert card["tunnel"] == got and "tunnel 2.50 GB" in scorecard.line(card)


async def test_the_minutes_look_at_a_day_whose_cost_is_final_takes_no_writers_turn(js, tmp_path, monkeypatch):
    """Deep review 2, item 59: `_final_cost` opened a writer's session to read the cost row every minute, though the
    row was final and there was nothing to write. It looks on a reader first and takes the turn only when the day's
    cost is still to be worked out again."""
    await _seed_day()
    (tmp_path / "claude").mkdir()
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=1.0, sessions=1, data={"final": True}))
        await session.commit()
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        await scorecard._final_cost(OWNER, MORNING)
    finally:
        db.turn_watchers.remove(asked.append)
    assert asked == [], "a final row was read under the writer's turn"
