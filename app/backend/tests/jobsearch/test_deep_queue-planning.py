"""Deep review of the browser queue, lane queue-planning (findings 19, 24, 34, 35, 36, 53, 54, 57): what the plan keeps
and reopens, how the backlog is recorded, and what the hand-out reads. Made-up hosts and roles; fixed times."""

import uuid
from datetime import UTC, date, datetime, timedelta

from app import db
from app.jobsearch.browser import go_checks, takeable
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.fetch import groups
from app.jobsearch.figures import backlog
from app.jobsearch.models import POSTING_NOT_FOUND, BrowserDomain, BrowserItem
from app.jobsearch.postings import chase
from app.jobsearch.work import day_tally, scorecard
from tests.builders import browser_world
from tests.jobsearch.test_go_checks import _add, role
from tests.jobsearch.test_shared_hosts_board_scope import HOST, A, shared  # noqa: F401  (the fixture)
from tests.jobsearch.test_takeable import NOW as TAKEABLE_NOW
from tests.jobsearch.test_takeable import _ask, _item, _no_reader, _seed, _taker
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import OWNER as GO_OWNER

NOW = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)


def _wanted_is(monkeypatch, wanted: dict) -> None:
    async def fake(*_a, **_k):
        return wanted

    monkeypatch.setattr(bq, "_wanted", fake)


def _scan(host: str = "alpha.test", **fields) -> BrowserItem:
    base = dict(id=uuid.uuid4(), owner=OWNER, kind=bp.SCAN, target=host, site=host, link=f"https://www.{host}/",
                domain=host, state="waiting", tries=0, next_at=NOW, priority=1, order_at=None, code_only=False,
                created_at=NOW - timedelta(days=30))
    return BrowserItem(**{**base, **fields})


# --- 19 -----------------------------------------------------------------------------------------------------------


async def test_a_ready_role_whose_gone_posting_hard_pass_kept_gets_no_browser_look_again(js):
    now = datetime.now(UTC)
    kept = role("kept", go_check=go_checks.BROWSER, go_checked_at=now, analysis={POSTING_NOT_FOUND: True},
                apply_url="https://www.board.test/jobs/view/1")
    live = role("live", go_check=go_checks.LOOKING, go_checked_at=now, apply_url="https://www.board.test/jobs/view/2")
    await _add(kept, live)
    async with db.session_factory()() as session:
        got = await go_checks.browser_checks(session, GO_OWNER, now)
    assert [link for _, link in got] == ["https://www.board.test/jobs/view/2"]


# --- 24 and 34 ----------------------------------------------------------------------------------------------------


async def test_a_waiting_scan_keeps_the_place_a_reopen_gave_it(js, monkeypatch):
    await browser_world()
    done = NOW - timedelta(days=2)
    await _seed(_scan(order_at=done))
    _wanted_is(monkeypatch, {(bp.SCAN, "alpha.test"): bq._spec(site="alpha.test", link="https://www.alpha.test/",
                                                              domain="alpha.test")})
    async with db.session_factory()() as session:
        plan = await bq._plan(session, OWNER, NOW)
    assert plan is not None and plan.fills == {}, "the scanned-longest-ago order is not written over with None"


async def test_a_reopened_scan_is_aged_from_its_reopening_and_goes_by_when_it_was_done(js, monkeypatch):
    await browser_world()
    done = NOW - timedelta(days=2)
    await _seed(_scan(state="done", done_at=done))
    _wanted_is(monkeypatch, {(bp.SCAN, "alpha.test"): bq._spec(site="alpha.test", link="https://www.alpha.test/",
                                                              domain="alpha.test")})
    async with db.session_factory()() as session:
        plan = await bq._plan(session, OWNER, NOW)
    assert plan is not None
    (values,) = plan.reopens.values()
    assert values["created_at"] == NOW and values["order_at"] == done


# --- 35 -----------------------------------------------------------------------------------------------------------


async def test_the_closing_backlog_writes_a_zero_for_a_kind_with_nothing_waiting(js):
    day_tally.reset()
    day = date(2026, 11, 19)
    async with db.session_factory()() as session:
        await scorecard.record_backlog(session, OWNER, day, NOW)
    tally = await _tally(day)
    for group, kind in backlog.covered():
        assert tally["sums"][backlog.wait_key(group, kind)] == 0
    assert "end:wait:followup:scan" not in tally["sums"], "the code-only slice holds no scan"
    day_tally.reset()


async def _tally(day: date) -> dict:
    async with db.session_factory()() as session:
        return await day_tally.read(session, OWNER, day)


# --- 36 -----------------------------------------------------------------------------------------------------------


def test_a_refusal_met_at_another_address_holds_the_item_while_that_hosts_stop_is_in_force():
    note = "a bot check (at https://www.beta.test/jobs/1)"
    assert bq._blocked_elsewhere(note, "alpha.test", {"beta.test"}) is True
    assert bq._blocked_elsewhere(note, "alpha.test", {"gamma.test"}) is False
    assert bq._blocked_elsewhere("a bot check", "alpha.test", {"beta.test"}) is False


async def test_a_blocked_item_stays_stuck_while_the_host_its_refusal_was_met_at_is_stopped(js, monkeypatch):
    await browser_world()
    stuck = _scan(state="stuck", kind=bp.SOURCE, target="one", link="https://www.alpha.test/a", domain="alpha.test",
                  last_result=bp.BLOCKED, last_note="a bot check (at https://www.beta.test/jobs/1)")
    await _seed(stuck)
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="beta.test", stopped_at=NOW - timedelta(hours=1),
                                  stopped_until=NOW + timedelta(hours=5), stopped_for="a bot check"))
        await session.commit()
    spec = bq._spec(link="https://www.alpha.test/a", domain="alpha.test")
    _wanted_is(monkeypatch, {(bp.SOURCE, "one"): spec})
    async with db.session_factory()() as session:
        plan = await bq._plan(session, OWNER, NOW)
    assert plan is not None and plan.reopens == {} and not plan.thaws
    later = NOW + timedelta(hours=6)
    async with db.session_factory()() as session:
        plan = await bq._plan(session, OWNER, later)
    assert plan is not None and len(plan.thaws) == 1


# --- 57 -----------------------------------------------------------------------------------------------------------


async def test_a_stuck_item_is_no_item_ahead_of_the_next_roles_in_the_freshness_walk(js, monkeypatch):
    stuck_role, live_role = uuid.uuid4(), uuid.uuid4()
    await _seed(_scan(state="stuck", kind=bp.READ, target=str(stuck_role), domain="alpha.test"))
    seen: list = []

    async def capture(_session, _owner, entries, _now, _held):
        seen.extend(entries)
        return set()

    monkeypatch.setattr(chase, "unreachable", capture)

    async def none(*_a, **_k):
        return {}

    monkeypatch.setattr(takeable, "matches_of", none)
    out = {(bp.READ, str(role_id)): bq._spec(role_id=role_id, domain="alpha.test", code_only=True, priority=bp.BACKLOG)
           for role_id in (stuck_role, live_role)}
    async with db.session_factory()() as session:
        await bq._unreachable(session, OWNER, out, NOW, chase.HeldOnce())
    assert [e[0] for e in seen] == [live_role]


# --- 53 -----------------------------------------------------------------------------------------------------------


async def test_an_item_of_a_board_on_a_host_stopped_as_a_whole_is_not_offered(shared, monkeypatch):  # noqa: F811
    _no_reader(monkeypatch)
    item = _item("on-board", kind=bp.READ, domain="apisys.example.test", priority=0, link=f"{A}j/ABC123")
    await _seed(item, domains=(BrowserDomain(owner=OWNER, domain=HOST, stopped_at=TAKEABLE_NOW - timedelta(hours=1),
                                             stopped_until=None, stopped_for="a bot check"),))
    assert await _ask(_taker(code=True, kinds=(bp.READ,)), TAKEABLE_NOW) == []


# --- 54 -----------------------------------------------------------------------------------------------------------


async def test_an_owners_scope_ask_leaves_the_full_asks_ready_note_alone(js, monkeypatch):
    _no_reader(monkeypatch)
    told: list = []
    monkeypatch.setattr(groups, "set_ready", lambda taker, ready: told.append((taker, dict(ready))))
    await _seed(_item("one", kind=bp.SCAN, domain="alpha.test", priority=0))
    async with db.session_factory()() as session:
        await takeable.ask(session, takeable.Taker.owners(OWNER, bp.WORKER), NOW)
        assert told == []
        await takeable.ask(session, takeable.Taker.session(OWNER, bp.WORKER, owners_only=None), NOW)
    assert len(told) == 1
