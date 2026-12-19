"""The browser queue tells the read groups which job systems have an item it could hand out now (`groups.set_ready`),
so a new board's turn stands back for them (the owner, 2026-12-03: leads already held go before new reads). Docs owed:
PRD (the browser queue and the group lease). Made-up hosts under `.test`; a host's group is replaced; no network."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.fetch import groups
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.jobsearch.profile.schema import WEEKDAYS
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import save_settings

pytestmark = pytest.mark.usefixtures("made_up_boards")

GROUP = "system:kanbana"
BROWSER_ONLY = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)  # ticked for Read in your browser only
FOLLOW_ONLY = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)  # ticked for Follow up only
NEITHER = datetime(2026, 11, 19, 13, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def one_system(monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    groups._READY.clear()
    real = groups.group_of_host
    monkeypatch.setattr(groups, "group_of_host",
                        lambda host: GROUP if host and host.endswith("alpha.test") else real(host))
    yield
    groups._READY.clear()


def _item(key: str, *, kind: str = bp.READ, domain: str = "alpha.test", code_only: bool = False,
          at: datetime = BROWSER_ONLY) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key,
        link=f"https://www.{domain}/jobs/{key}", domain=domain, state="waiting", tries=0, next_at=at, priority=1,
        order_at=at, code_at=None, code_only=code_only, created_at=at)


async def _grids(*, browser=(3,), follow=(9,)) -> None:
    await save_settings(run_hours={"read_browser": {d: list(browser) for d in WEEKDAYS},
                                   "followup": {d: list(follow) for d in WEEKDAYS}})
    await _mission_states(browser="on", follow="on")  # only items of a mission that is on are ready (28.5k)


async def _seed(*rows) -> None:
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()


async def _ask(at: datetime, taker: Taker | None = None) -> list[str]:
    taker = taker or Taker.code(OWNER)
    async with db.session_factory()() as session:
        return [row.target for row, _ in await takeable.ask(session, taker, at)]


async def test_an_item_in_a_group_held_by_a_board_turn_is_not_handed_out_but_its_group_is_ready(js):
    await _grids()
    await _seed(_item("held"))
    async with groups.site_turn(GROUP, "board-x", groups.TURN):
        assert await _ask(BROWSER_ONLY) == [], "a held group's item is never handed out"
        assert groups.ready_for(GROUP) == 1, "but a read of it could run the moment the lease is free"


async def test_a_group_with_a_leased_item_still_counts_its_waiting_items_as_ready(js):
    """The item the worker holds is between its lease and its page lease for seconds; while it is, the group's other
    items stay ready, or a board turn takes the group lease in the gap (docs/PRD.md 28.5k, 2.58.5)."""
    await _grids()
    leased = _item("leased")
    leased.state = "leased"
    await _seed(leased, _item("waiting"))
    assert await _ask(BROWSER_ONLY) == [], "the group's one read at a time: nothing is handed out"
    assert groups.ready_for(GROUP) == 1, "but a read of it is waiting for the lease the moment it is free"


async def test_an_item_in_a_free_group_is_handed_out_and_its_group_is_ready(js):
    await _grids()
    await _seed(_item("free"))
    assert await _ask(BROWSER_ONLY) == ["free"]
    assert groups.ready_for(GROUP) == 1


async def test_a_full_ask_with_nothing_ready_clears_the_takers_note(js):
    await _grids()
    groups.set_ready(f"{bp.WORKER}:code", {GROUP: 4})
    assert await _ask(BROWSER_ONLY) == []
    assert groups.ready_for(GROUP) == 0


async def test_a_followup_item_makes_its_group_ready_in_a_followup_hour_with_the_browsers_grid_not_ticked(js):
    await _grids()
    await _seed(_item("follow", kind=bp.SOURCE, code_only=True))
    async with groups.site_turn(GROUP, "board-x", groups.TURN):
        await _ask(FOLLOW_ONLY)
        assert groups.ready_for(GROUP) == 1


async def test_an_item_under_the_browsers_grid_alone_makes_its_group_ready(js):
    await _grids()
    await _seed(_item("other"))
    async with groups.site_turn(GROUP, "board-x", groups.TURN):
        await _ask(BROWSER_ONLY)
        assert groups.ready_for(GROUP) == 1


async def test_a_followup_item_outside_its_grid_is_not_ready_and_holds_no_board_back(js):
    await _grids()
    await _seed(_item("follow", kind=bp.SOURCE, code_only=True))
    async with groups.site_turn(GROUP, "board-x", groups.TURN):
        await _ask(BROWSER_ONLY)  # the browser's hour is not the Follow up grid's
        assert groups.ready_for(GROUP) == 0
        await _ask(NEITHER)
        assert groups.ready_for(GROUP) == 0


async def test_an_item_of_a_stopped_host_is_not_ready(js):
    await _grids()
    await _seed(_item("stopped"), BrowserDomain(
        owner=OWNER, domain="alpha.test", stopped_at=BROWSER_ONLY, stopped_until=BROWSER_ONLY + timedelta(days=1),
        stopped_for="made up"))
    await _ask(BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 0


async def test_an_item_whose_pace_is_beyond_the_wait_is_not_ready(js):
    await _grids()
    await _seed(_item("cooling"), BrowserDomain(
        owner=OWNER, domain="alpha.test", cool_until=BROWSER_ONLY + bp.WAIT_UP_TO + timedelta(hours=1)))
    await _ask(BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 0


async def test_a_recheck_never_changes_the_note(js):
    await _grids()
    row = _item("held")
    await _seed(row)
    groups.set_ready(f"{bp.WORKER}:code", {GROUP: 7})
    async with db.session_factory()() as session:
        await takeable.recheck(session, Taker.code(OWNER), [row], BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 7


# --- a code worker does not take an item whose plain-read pace slot is far off (docs/PRD.md 28.5o) ---


@pytest.fixture
def plain_clock(monkeypatch):
    """A group clock a test sets, and the group's pacer last at 1000.0 with a planned gap of 400 seconds."""
    clock = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "ACTIVE", None)
    pacer = groups.Pacer(1.0)
    pacer.last = 1000.0
    pacer.end = 1000.0 + 400.0
    pacer.left = 1
    monkeypatch.setitem(groups._DEFAULT, GROUP, pacer)
    return clock


async def test_the_slot_the_queue_counts_is_the_gap_the_pace_wait_sleeps(js, plain_clock, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(groups, "sleep", sleep)
    monkeypatch.setattr(groups, "draw", lambda mean, least, rng: mean)  # the planned mean, undrawn
    plain_clock[0] = 1100.0
    slot = groups.plain_slot_in(GROUP)
    await groups.pace_wait("a.alpha.test", 0.0)
    assert slot == pytest.approx(200.0)  # the mean left at 1100 (300) less the 100 s since the last request
    assert slept == [pytest.approx(slot)]


async def test_an_item_whose_pace_slot_is_far_off_is_not_taken_while_another_groups_item_is(js, plain_clock):
    await _grids()
    await _seed(_item("far"), _item("near", domain="plain-other.test"))
    assert await _ask(BROWSER_ONLY) == ["near"], "400 s of pace left: not leased to burn the worker's wall"


async def test_an_item_whose_pace_slot_is_near_is_taken_and_the_worker_told_to_wait(js, plain_clock):
    await _grids()
    await _seed(_item("far"))
    plain_clock[0] = 1000.0 + 390.0  # the slot is within what a worker waits for
    assert await _ask(BROWSER_ONLY) == ["far"], "no starvation: the slot comes and the item is taken"


def _linked(key: str, host: str) -> BrowserItem:
    item = _item(key, kind=bp.SOURCE, domain="beta.test")
    item.link = f"https://{host}/jobs/{key}"
    return item


async def test_an_item_whose_link_host_is_the_held_group_is_not_handed_out_but_stays_ready(js):
    """A board visit holds the site's lease under the group of its own host (`careers.beta.test`), the employer's item
    carries the bare domain: the item is held by where its link leads, not offered to wait out the lease untried."""
    await _grids()
    await _seed(_linked("on-held", "careers.beta.test"), _linked("elsewhere", "jobs.beta.test"))
    async with groups.site_turn("careers.beta.test", "board-x", groups.TURN):
        assert await _ask(BROWSER_ONLY) == ["elsewhere"], "only the item whose link host is not held is offered"
        assert groups.ready_for("beta.test") == 2, "the held item still counts as ready, under its domain group"


# --- the note tells only of items something will take (docs/PRD.md 28.5k) ---


async def _mission_states(*, browser: str, follow: str) -> None:
    from tests.builders import mission_of

    async with db.session_factory()() as session:
        for key, state in ((takeable.MISSION, browser), (takeable.FOLLOW_MISSION, follow)):
            (await mission_of(session, OWNER, key)).state = state
        await session.commit()


async def test_a_code_item_of_a_paused_followup_mission_leaves_its_group_not_ready(js):
    await _grids()
    await _mission_states(browser="on", follow="paused")
    await _seed(_item("follow", kind=bp.SOURCE, code_only=True))
    await _ask(FOLLOW_ONLY)
    assert groups.ready_for(GROUP) == 0, "nothing takes an item of a paused mission, so no board turn waits for it"


async def test_a_browser_item_of_a_paused_read_mission_leaves_its_group_not_ready(js):
    await _grids()
    await _mission_states(browser="paused", follow="on")
    await _seed(_item("other"))
    await _ask(BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 0


async def test_an_item_of_a_mission_that_is_on_still_makes_its_group_ready(js):
    await _grids()
    await _mission_states(browser="on", follow="paused")
    await _seed(_item("other"))
    await _ask(BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 1


async def test_a_session_looking_ahead_for_a_paced_item_does_not_report_its_group_as_ready(js):
    from app.jobsearch.browser import items

    await _grids()
    await _seed(_item("later", at=BROWSER_ONLY + timedelta(minutes=5)))
    async with db.session_factory()() as session:
        taker = await Taker.session(OWNER, bp.WORKER).decided(session, BROWSER_ONLY)
        await items._paced_ahead(session, taker, BROWSER_ONLY)
    assert groups.ready_for(GROUP) == 0, "an item ready in five minutes is not ready now"


# --- only a read of a role the app holds is ready, and only in an hour its taker may act (docs/PRD.md 28.5k) ---


async def _pool_path(at: datetime, monkeypatch) -> list[str]:
    """What the pool does to start a session: `queue.free` for the walk, then `handable` for the claim."""
    from app.jobsearch.browser import queue

    async def sites(session, owner):
        return {"made-up": []}

    monkeypatch.setattr(queue.br, "pullable_sites", sites)
    async with db.session_factory()() as session:
        await queue.free(session, OWNER, bp.WORKER, at)
        await takeable.handable(session, OWNER, bp.WORKER, at)
    return [GROUP] if groups.ready_for(GROUP) else []


async def test_a_session_item_outside_the_browsers_grid_leaves_its_group_not_ready(js, monkeypatch):
    tried = _item("tried")
    tried.code_at = FOLLOW_ONLY
    await _grids()
    await _seed(tried, _item("fresh", kind=bp.SCAN))
    async with groups.site_turn(GROUP, "board-x", groups.TURN):
        assert await _pool_path(FOLLOW_ONLY, monkeypatch) == [], "no session may take it now: no board turn waits"
        assert await _pool_path(NEITHER, monkeypatch) == []


async def test_a_scan_inside_the_grid_is_handed_out_but_does_not_make_its_group_ready(js):
    await _grids()
    await _seed(_item("scan", kind=bp.SCAN))
    taker = Taker.session(OWNER, bp.WORKER)
    assert await _ask(BROWSER_ONLY, taker) == ["scan"]
    assert groups.ready_for(GROUP) == 0, "a site's new listings are not a role the app already holds"


async def test_a_map_and_a_record_do_not_make_their_group_ready(js):
    await _grids()
    await _seed(_item("map", kind=bp.MAP), _item("record", kind=bp.RECORD))
    await _ask(BROWSER_ONLY, Taker.session(OWNER, bp.PATHFINDER))
    assert groups.ready_for(GROUP) == 0


async def test_a_roles_read_inside_the_grid_makes_its_group_ready_for_a_session(js, monkeypatch):
    tried = _item("tried")
    tried.code_at = BROWSER_ONLY
    await _grids()
    await _seed(tried, _item("scan", kind=bp.SCAN))
    assert await _ask(BROWSER_ONLY, Taker.session(OWNER, bp.WORKER)) == ["tried", "scan"]
    assert groups.ready_for(GROUP) == 1, "the read counts, the scan beside it does not"
    assert await _pool_path(BROWSER_ONLY, monkeypatch) == [GROUP]
