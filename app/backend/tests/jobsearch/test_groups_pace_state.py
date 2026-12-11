"""Deep review 2 (app 2.58.1), the pace state of the read groups (`fetch/groups.py`): a browser page gap is not a plain
back-off (item 22), a first read later than the union grid's start is no restart (23), a subset of the boards keeps the
day's order (70), a night made with no window gets one (71), and the code worker's pace slot counts the first-request
wait (75). Made-up job systems, a clock and sleep of the test's own, seeded draws."""

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import groups, polite
from app.jobsearch.models import ReadGroup
from app.jobsearch.postings import index as postings
from app.jobsearch.profile import schema
from app.settings import settings
from app.sites import registry
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import save_settings

GROUP = "system:sysa"


@pytest.fixture
def systems(monkeypatch):
    """One made-up job system, `sysa`, with its hosts under `sysa.test`."""
    boards = {"sysa.test": SimpleNamespace(key="sysa", kind="job_system", public_api=True)}

    def for_host(host):
        host = (host or "").lower()
        return next((r for d, r in boards.items() if host == d or host.endswith("." + d)), None)

    monkeypatch.setattr(registry, "for_host", for_host)
    real = registry.current()

    class Stand:  # the real registry, with the made-up runbook
        runbooks = list(boards.values())

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(registry, "current", Stand)
    monkeypatch.setitem(adapters.ADAPTERS, "sysa", object())
    return boards


@pytest.fixture(autouse=True)
def _utc_and_fresh(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    groups._NIGHTS.clear()
    groups._DEFAULT.clear()
    monkeypatch.setattr(groups, "ACTIVE", None)
    yield
    groups._NIGHTS.clear()
    groups._DEFAULT.clear()


def _at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 1, hour, minute, second, tzinfo=UTC)


# --- item 22: a back-off apart from the browser page gap ---------------------------------------------------------


async def test_a_browser_page_gap_is_not_restored_as_a_plain_back_off(js, systems):
    """The browser queue keeps its next page in `ReadGroup.next_page_at` (45 to 150 seconds ahead): a restart read it
    as a 429 back-off and raised the plain floor for the whole day, never lowered."""
    async with db.session_factory()() as session:
        session.add(ReadGroup(owner=OWNER, group_key=GROUP, next_page_at=datetime.now(UTC) + timedelta(seconds=45)))
        await session.commit()
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, _at(2), [GROUP])
    assert night.pacer(GROUP).floor == groups.PUBLIC_API_FLOOR


async def test_a_back_off_kept_before_a_restart_raises_the_floor_after_it(js, systems):
    await groups._save_floor(GROUP, 30.0)
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, _at(2), [GROUP])
    assert 25.0 < night.pacer(GROUP).floor <= 30.0


# --- item 23: a restart is judged against the reading mission's grid -------------------------------------------


async def test_a_first_read_later_than_the_union_start_is_not_a_restart(js, systems):
    """The boards' grid begins at 3, the others' at 1: the union's block began at 1, but a first read at 3:00:30 is
    not a restart (it took the block's whole two hours as 'under way' and was given no start offset)."""
    grids = {m: schema.grid_of(range(1, 7)) for m in schema.NETWORK_MISSIONS}
    grids["read_boards"] = schema.grid_of(range(3, 7))
    await save_settings(OWNER, run_hours=grids)
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, _at(3, 0, 30), [GROUP])
    assert night.restarted is False


async def test_a_process_that_finds_the_block_well_under_way_is_a_restart(js, systems):
    grids = {m: schema.grid_of(range(1, 7)) for m in schema.NETWORK_MISSIONS}
    await save_settings(OWNER, run_hours=grids)
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, _at(4, 0), [GROUP])
    assert night.restarted is True


# --- item 70: a subset keeps the day's order ----------------------------------------------------------------------


def test_the_boards_left_for_the_next_block_keep_the_days_order():
    at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    boards = [SimpleNamespace(name=f"b{i}", fetched_at=None if i % 3 == 0 else at - timedelta(days=i))
              for i in range(12)]

    def nights(b):
        return postings.nights_unread(b, at)

    for k in range(20):
        night = groups.Night(f"day{k}")
        whole = night.order("g", boards, lambda b: b.fetched_at is None, nights)
        left = [b for b in boards if b.name not in {whole[0].name, whole[3].name, whole[7].name}]
        again = night.order("g", left, lambda b: b.fetched_at is None, nights)
        assert [b.name for b in again] == [b.name for b in whole if b in left], f"day{k}"


# --- item 71: a night made with no window gets one -----------------------------------------------------------------


async def test_a_night_made_with_no_window_is_given_one_by_a_later_read(js, systems, monkeypatch):
    monkeypatch.setattr(groups, "now", lambda: 1000.0)
    token = polite.READ_BY.set(995.0)  # the read's time was already over when the night was made
    try:
        async with db.session_factory()() as session:
            night = await groups.begin(session, OWNER, _at(2), [GROUP])
    finally:
        polite.READ_BY.reset(token)
    assert night.end is None
    async with db.session_factory()() as session:
        again = await groups.begin(session, OWNER, _at(2, 5), [GROUP])
    assert again is night and night.end is not None and night.end > 1000.0
    assert night.pacer(GROUP).end == night.end


# --- item 75: the code worker's pace slot counts the first request's wait ---------------------------------------


async def test_a_calm_systems_first_request_slot_is_the_start_offset_the_pace_wait_sleeps(systems, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "is_calm", lambda g: True)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-12-01", window_seconds=21600)
    monkeypatch.setattr(groups, "ACTIVE", night)
    slot = groups.plain_slot_in(GROUP)
    assert slot == pytest.approx(night.offset(GROUP))
    token = groups.nightly()
    try:
        await groups.pace_wait("a.sysa.test", 0.0)
    finally:
        groups._NIGHTLY.reset(token)
    assert slept == [pytest.approx(slot)]


async def test_another_systems_first_request_slot_is_anchored_and_runs_out(systems, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "is_calm", lambda g: False)
    night = groups.Night("2026-12-01", window_seconds=21600, rng=random.Random(1))
    monkeypatch.setattr(groups, "ACTIVE", night)
    first = groups.plain_slot_in(GROUP)
    assert 0.0 < first <= groups.START_WITHIN
    clock[0] += 50.0
    assert groups.plain_slot_in(GROUP) == pytest.approx(first - 50.0), "no new draw each ask: it must run out"
    clock[0] += groups.START_WITHIN
    assert groups.plain_slot_in(GROUP) == 0.0


async def test_another_systems_pace_wait_sleeps_nothing_after_its_slot_has_run_out(systems, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    monkeypatch.setattr(groups, "is_calm", lambda g: False)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(groups, "sleep", sleep)
    night = groups.Night("2026-12-01", window_seconds=21600, rng=random.Random(1))
    monkeypatch.setattr(groups, "ACTIVE", night)
    first = groups.plain_slot_in(GROUP)
    assert first > 0.0
    clock[0] += first  # the code worker takes the item only once the slot has run out
    assert groups.plain_slot_in(GROUP) == 0.0
    token = groups.nightly()
    try:
        await groups.pace_wait("a.sysa.test", 0.0)
    finally:
        groups._NIGHTLY.reset(token)
    assert sum(slept) == pytest.approx(0.0), "the slot and the sleep are one planned moment, not two draws"


def test_a_group_that_is_no_job_system_has_no_slot(monkeypatch):
    monkeypatch.setattr(groups, "ACTIVE", groups.Night("2026-12-01", window_seconds=21600))
    assert groups.plain_slot_in("plain.test") == 0.0
