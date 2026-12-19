"""Nights played through the harness, scenario lane A: S2 (a first refusal pauses, a second stops for good, and what
counts toward nothing or only rests), S3 (two soft-limit signs in a row) and S8 (the grid: the backup at the end of
the day's last block even when that is midnight, Pause search activity over the start of a block, Run now outside the
ticked hours, and the grid on the owner's clock across both changes of the hour), S9 to S11 (a block's end and a
Pause in the middle of a read). Each night is a scenario as data that ends in `assert_clean(run(S))`. Made-up hosts
only; no network, no browser, no model; every night is on the virtual clock."""

import asyncio
import contextlib
import functools
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import db, timeutil
from app.jobsearch.profile.schema import WEEKDAYS, Settings
from app.jobsearch.work import hours
from tests.night import Board, Rule, Trace, _rules, _world, assert_clean, run
from tests.night._fakenet import ACTOR, BACKOFF, EMPTY, SOFT_SIGN, Answer
from tests.night._ledger import OK, REFUSAL, Row
from tests.night._rules_a import DAY, HOUR, NightA, block_end, hourly, local_ticked
from tests.night._seeds import SEEDS
from tests.support import made_once_for_the_run

NIGHT = frozenset(range(1, 7))
GRID = {d: NIGHT for d in range(7)}
HOST = "{}.example.test".format
A, B, D, P, Q, X, Y, H, J = (HOST(x) for x in "abdpqxyhi")
REFUSED = Answer(403, "no", label=REFUSAL)
#: A good first page of a listing that has a second.
MORE = Answer(200, "ok", headers=(("x-more", "1"),))
WAIT = (("Retry-After", "5"),)


def boards(keep: tuple[str, ...]) -> tuple[Board, ...]:
    """The boards of the hosts in `keep`, on five job systems that each stand for a rule: `refused` (two boards, a
    refusal on each listing, and again after the pause), `plain` (a bare 403 on one posting, a robots.txt that cannot
    be read), `limited` (a 429 answered again after its wait), `soft` (two empty searches in a row) and `forgot` (a
    refusal, a good first page, a refusal at its second page)."""
    every = (
        Board(A, "Alpha Works", "refused", ("Director of Programs",)),
        Board(B, "Bravo Works", "refused", ("Director of Operations",)),
        Board(D, "Delta Works", "plain", ("Director of People", "Director of Data")),
        Board(P, "Papa Works", "limited", ("Director of Quality",)),
        Board(Q, "Quebec Works", "limited", ("Director of Sales",)),
        Board(X, "Xray Works", "soft", ("Director of Legal",)),
        Board(Y, "Yankee Works", "soft", ("Director of Audit",)),
        Board(H, "Hotel Works", "forgot", ("Director of Finance",)),
        Board(J, "India Works", "forgot", ("Director of Planning",)))
    return tuple(b for b in every if b.host in keep)


RULES = (
    # S2: the first and the second listing request of a board is refused (the second is the one after its pause).
    Rule(A, REFUSED, path="/jobs", nth=(1, 2)), Rule(B, REFUSED, path="/jobs", nth=(1, 2)),
    # A bare 403 on one posting's own page, and a robots.txt that answers 503 once.
    Rule(D, Answer(403, "gone", label="posting_403"), path="/jobs/1"),
    Rule(D, Answer(503, "maintenance", label="robots_unreadable"), path="/robots.txt", nth=1),
    # A 429 that clears on the retry, then a 429 that answers 429 again (a back-off, then a rest).
    Rule(P, Answer(429, "slow", headers=WAIT, label=BACKOFF), path="/jobs", nth=1),
    Rule(P, Answer(429, "slow", headers=WAIT, label="rest"), path="/jobs", nth=1),
    # S3: an empty search, then a second page that comes back empty too.
    Rule(X, Answer(200, EMPTY, label=SOFT_SIGN), path="/jobs", nth=1),
    Rule(X, Answer(200, EMPTY, label="rest"), path="/jobs", nth=1),
    # A refusal on the first day; the third day's first page is fine and says there is a second, which is refused.
    Rule(H, REFUSED, path="/jobs", nth=1), Rule(H, MORE, path="/jobs", nth=1), Rule(H, REFUSED, path="/jobs", nth=1),
    Rule(J, REFUSED, path="/jobs", nth=1), Rule(J, MORE, path="/jobs", nth=1), Rule(J, REFUSED, path="/jobs", nth=1))


def scenario(keep: tuple[str, ...], days: int, seed: int) -> NightA:
    found = boards(keep)
    return NightA(grid=GRID, group_of={b.host: b.system for b in found}, seed=seed, days=days, boards=found,
                  rules=tuple(r for r in RULES if r.host in keep))


def s2_refusals_rests_and_soft_limits(seed: int) -> NightA:
    """S2 and S3, five days, nine boards in one night: two boards refused at the first read and again after the pause,
    a bare posting 403 and an unreadable robots.txt, a 429 answered again, two empty searches in a row, and two boards
    whose first refusal is forgotten by a good first page (a refusal, a good first page, a refusal at the second page,
    and a read after its pause: a pause, not a stop for good)."""
    return scenario((A, B, D, P, Q, X, Y, H, J), 5, seed)


@functools.cache
def refusals(seed: int):
    """The night on `seed`, played once for the run (`made_once_for_the_run`: the tests that read it are dealt to
    different workers, and each used to play it again)."""
    return made_once_for_the_run(f"s2-refusals-{seed}", lambda: run(s2_refusals_rests_and_soft_limits(seed)))


def rows_of(trace, host: str, status: str | None = None):
    found = sorted((r for r in trace.rows if r.scope == host), key=lambda r: r.t)
    return [r for r in found if status is None or r.status == status]


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_the_refusals_rests_and_soft_limits_break_no_rule(seed):
    assert_clean(refusals(seed))


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_a_first_listing_refusal_pauses_a_board_and_a_second_after_the_pause_stops_it_for_good(seed):
    trace = refusals(seed)
    for host in (A, B):
        refused = rows_of(trace, host, REFUSAL)
        assert len(refused) == 2, f"{host} was refused twice: the first and the one after its pause"
        assert refused[1].t - refused[0].t >= DAY, "a second refusal is a day or more after the first"
        assert rows_of(trace, host)[-1].t == refused[1].t, "nothing is sent to a board stopped for good"


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_a_pause_that_ends_inside_a_block_is_read_in_that_block_and_not_a_day_late(seed):
    trace = refusals(seed)
    grid = trace.scenario.grid
    for host in (A, B):
        first, second = rows_of(trace, host, REFUSAL)
        ends = _rules.pause_end(grid, first.t, False)
        over = block_end(grid, ends)
        assert over is not None and over - ends >= HOUR, "the scenario's pause ends inside a block with time left"
        assert ends <= second.t < over, f"{host} is read in the block its pause ends in, not a day later"


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_a_bare_403_on_a_posting_and_a_robots_that_cannot_be_read_count_for_nothing(seed):
    trace = refusals(seed)
    assert {r.status for r in rows_of(trace, D)} == {OK, "robots_unreadable", "posting_403"}
    assert [r.status for r in rows_of(trace, D)].count("robots_unreadable") == 1
    assert {int(r.t // DAY) for r in rows_of(trace, D, OK)} >= {0, 1}, "the board is read the day after"


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_a_429_answered_again_and_two_soft_signs_rest_the_whole_system_for_a_day_and_not_for_good(seed):
    trace = refusals(seed)
    for limited, other in ((P, Q), (X, Y)):
        rest = rows_of(trace, limited, "rest")
        assert len(rest) == 1
        quiet = [r for r in trace.rows if r.scope in (limited, other) and r.t > rest[0].t]
        assert quiet and min(r.t for r in quiet) - rest[0].t >= DAY, "no host of the system is read for a day"
        assert max(r.t for r in quiet) > 2 * DAY, "and it is read again: a rest is no stop for good"
    assert [r.status for r in rows_of(trace, P)][:3] == [OK, BACKOFF, "rest"], "the first 429 is only a back-off"
    assert [r.status for r in rows_of(trace, X)][:3] == [OK, SOFT_SIGN, "rest"], "one empty search is only a sign"


@pytest.mark.parametrize("seed", SEEDS)
def test_s2_a_good_read_forgets_the_first_refusal_so_the_next_one_is_a_pause_again(seed):
    trace = refusals(seed)
    for host in (H, J):
        refused = rows_of(trace, host, REFUSAL)
        assert len(refused) == 2 and refused[1].t - refused[0].t >= DAY, "a refusal, a good first page, a refusal"
        assert any(r.status == OK and refused[0].t < r.t < refused[1].t for r in rows_of(trace, host)), (
            f"{host}'s good first page came between the two refusals, which forgot the first")
        assert any(r.status == OK and r.t > refused[1].t for r in rows_of(trace, host)), f"{host} is read after it"


# --- S9: a block that ends in the middle of a read ---------------------------------------------------------------


#: Two one-hour blocks a day, 01:00 and 05:00: the first ends while the read is still asking for descriptions.
SPLIT = {d: frozenset({1, 5}) for d in range(7)}
#: Each posting's page takes twenty seconds, so the hour's block ends in the middle of the board's descriptions.
SLOW = Answer(200, "ok", latency=20.0)
ROLES = 90


def s9_a_block_ends_mid_read(seed: int) -> NightA:
    """S9, two days on a grid of two one-hour blocks: one board of ninety roles whose posting pages are slow, so the
    first block ends with descriptions still to read. What is in flight at the end finishes, nothing new starts, and
    the rest is read in the day's next block (CLAUDE.md, "a read cut at a block's end goes on in the day's next block,
    the item in flight finishes and nothing new starts")."""
    found = (Board(A, "Alpha Works", "refused", tuple(f"Director of Unit {n}" for n in range(ROLES))),)
    return NightA(grid=SPLIT, group_of={A: "refused"}, seed=seed, days=2, boards=found,
                  rules=(Rule(A, SLOW, path="/jobs/"),))


@functools.cache
def cut_mid_read(seed: int):
    return made_once_for_the_run(f"s9-cut-{seed}", lambda: run(s9_a_block_ends_mid_read(seed)))


@pytest.mark.parametrize("seed", SEEDS)
def test_s9_a_block_that_ends_mid_read_finishes_its_item_starts_nothing_new_and_goes_on_in_the_next_block(seed):
    trace = cut_mid_read(seed)
    first = [r for r in trace.rows if HOUR <= r.t < 2 * HOUR and r.scope == A]
    # The premise is a description in flight when the block ends. It used to be read as "more than ten requests in the
    # block", which the day-one pace does not give on every seed: a board never read before is planned at about four
    # requests (`plan.group counted=3`), so a long draw of the gap (seeds 20261215, 20261216, 12: 4 to 6 requests)
    # leaves few requests in the hour, though one is still in flight at its end on all 28 seeds tried.
    flying = [r for r in first if (r.board or "").startswith("/jobs/") and r.t + r.dur > 2 * HOUR]
    assert flying, "the scenario's first block holds a read that is still asking for descriptions at its end"
    late = [r for r in trace.rows if 2 * HOUR <= r.t < 5 * HOUR]
    assert not late, "nothing new starts after the block's end: " + "; ".join(r.line() for r in late)
    later = [r for r in trace.rows if 5 * HOUR <= r.t < 6 * HOUR and r.scope == A]
    assert later, "the day's next block goes on with the read"
    assert_clean(trace)


# --- S11: Pause search activity pressed in the middle of a read -----------------------------------------------------


LONG = {d: frozenset({1, 2, 3}) for d in range(7)}
#: The owner presses Pause halfway through a description request and Resume ninety seconds later. When the read reaches
#: its descriptions is the seed's draw: on seed 2 all ninety are read by t=11242, long before the pause this scenario
#: used to press at a fixed t=14010; on seed 12 the first block reads three; on seeds 1 and 3 the sixth begins less
#: than seven minutes before the block's end. So the instant is taken from the seed's own read (`midread_pause`).
PAUSE_INTO, PAUSE_FOR = SLOW.latency / 2, 90.0
#: The app's own look at the clock (`schedule.SCHEDULE_CHECK_SECONDS`): Resume asks for no look, and the next one starts
#: what is due (test_schedule_gates, "resuming needs no look"), so a Resume in the block's last five minutes leaves the
#: read to the day's next block. The scenario resumes with a look left in the block.
LOOK = 300.0


def s11_a_pause_mid_read(seed: int, pauses: tuple[tuple[float, float], ...] = (), days: int = 2) -> NightA:
    """S11, two days on a grid of one three-hour block and S9's board (ninety roles, posting pages of twenty seconds):
    the owner pauses search activity in the middle of a block (a description is in flight; `midread_pause` finds the
    seed's first such moment) and resumes it ninety seconds later, still inside the block with a look of the app's
    left. The item in flight finishes, no request begins until Resume, and
    the read goes on after it (CLAUDE.md, the grids: "scheduled work in flight stops after its current item ... and
    it lasts until Resume")."""
    found = (Board(A, "Alpha Works", "refused", tuple(f"Director of Unit {n}" for n in range(ROLES))),)
    return NightA(grid=LONG, group_of={A: "refused"}, seed=seed, days=days, boards=found, pauses=pauses,
                  rules=(Rule(A, SLOW, path="/jobs/"),))


def texts(trace: Trace) -> list[Row]:
    """The board's description requests (a posting's own page, `/jobs/<n>`), in the order they began."""
    return sorted((r for r in trace.rows if r.scope == A and (r.board or "").startswith("/jobs/")), key=lambda r: r.t)


def pause_in(probe: Trace) -> tuple[float, float] | None:
    """The first pause, in a night played with no pause, that holds S11's premise: pressed halfway through a description
    request, with more than five of the board's requests before it and descriptions still to come after it, and
    resumed with a look of the app's left in the same block. None when the night holds no such moment."""
    begun = texts(probe)
    for n, text in enumerate(begun[:-1]):
        start = text.t + PAUSE_INTO
        end, over = start + PAUSE_FOR, block_end(LONG, start)
        asked = sum(1 for r in probe.rows if HOUR <= r.t < start and r.scope == A)
        if over is not None and asked > 5 and end < over - LOOK and begun[n + 1].t > start:
            return start, end
    return None


@functools.cache
def midread_pause(seed: int) -> tuple[float, float]:
    """Where the owner's pause falls on this seed, from the same night played with no pause (it is the same night up to
    the moment he presses it): its first day, or both days when the first holds no such moment."""
    for days in (1, 2):
        probe = made_once_for_the_run(f"s11-probe-{seed}-{days}",
                                      lambda days=days: run(s11_a_pause_mid_read(seed, days=days)))
        if (found := pause_in(probe)) is not None:
            return found
    raise AssertionError(f"seed {seed}: no description request of the night leaves room for S11's pause")


@functools.cache
def paused_mid_read(seed: int):
    scene = s11_a_pause_mid_read(seed, pauses=(midread_pause(seed),))

    def play():
        with owner_hands(scene):
            return run(scene)

    return made_once_for_the_run(f"s11-pause-{seed}", play)


@pytest.mark.parametrize("seed", SEEDS)
def test_s11_a_pause_in_the_middle_of_a_read_finishes_its_item_starts_nothing_new_and_goes_on_after_resume(seed):
    trace = paused_mid_read(seed)
    start, end = midread_pause(seed)
    over = block_end(LONG, start)
    assert over is not None and end < over - LOOK, "the owner pauses and resumes inside a block, a look of the app left"
    before = [r for r in trace.rows if HOUR <= r.t < start and r.scope == A]
    assert len(before) > 5, "the scenario's read is still asking for descriptions when the owner pauses"
    in_flight = [r for r in texts(trace) if r.t < start < r.t + r.dur]
    assert in_flight, "a description request is in flight when the owner pauses"
    during = [r for r in trace.rows if start < r.t < end]
    assert not during, "nothing begins while search activity is paused: " + "; ".join(r.line() for r in during[:5])
    after = [r for r in texts(trace) if end <= r.t < over]
    assert after, "the read goes on with the board's descriptions once search activity is resumed"
    assert_clean(trace)


# --- S10: a block that ends while a listing request is in flight -------------------------------------------------


#: Every request to a board takes nearly a minute, so one is in flight across the block's end.
CRAWL = Answer(200, "ok", headers=(("x-more", "1"),), latency=58.0)
MANY = tuple(HOST(x) for x in "abcdefghijklmnopqrstuvwxyz")


def s10_a_block_ends_with_a_listing_in_flight(seed: int) -> NightA:
    """S10, one day on a grid of two one-hour blocks: twenty-six boards of one job system whose every answer takes
    fifty-eight seconds, so the first block ends with a request in flight and boards still to list. The request in
    flight finishes; no board's next page, and no feed the steps after the read ask for, is begun after the end
    (CLAUDE.md, "the item in flight finishes and nothing new starts")."""
    found = tuple(Board(host, f"Works {n}", "plain") for n, host in enumerate(MANY))
    return NightA(grid=SPLIT, group_of={b.host: b.system for b in found}, seed=seed, days=1, boards=found,
                  rules=tuple(Rule(host, CRAWL, path="/jobs") for host in MANY))


@functools.cache
def cut_mid_listing(seed: int):
    return made_once_for_the_run(f"s10-cut-{seed}", lambda: run(s10_a_block_ends_with_a_listing_in_flight(seed)))


@pytest.mark.parametrize("seed", SEEDS)
def test_s10_a_request_in_flight_at_a_blocks_end_finishes_and_no_step_begins_another_after_it(seed):
    trace = cut_mid_listing(seed)
    over = [r for r in trace.rows if r.t < 2 * HOUR < r.t + r.dur]
    assert over, "the scenario's first block ends with a request in flight"
    late = [r for r in trace.rows if 2 * HOUR <= r.t < 5 * HOUR]
    assert not late, "nothing new starts after the block's end: " + "; ".join(r.line() for r in late)
    assert_clean(trace)


# --- S8: the grid ------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def owner_hands(scene: NightA):
    """The owner's own hands in a night: at each instant of `scene.owner_runs` Run now on the board read, and over
    each span of `scene.pauses` Pause search activity, as the page does it (the ask `mission.run`, the fact that
    pauses the schedule and the ask `mission.schedule_pass` that stops a run in flight). What they start carries the
    actor `owner`, so the ledger says it was his."""
    real = _world.World.start_engine

    async def hands(world) -> None:
        from app.jobsearch.missions import asked  # noqa: F401 (registers the asks)
        from app.jobsearch.models import Mission
        from app.jobsearch.work import engine_asks, schedule_gate

        moves = sorted([(at, "run") for at in scene.owner_runs] + [(p[0], "pause") for p in scene.pauses]
                       + [(p[1], "resume") for p in scene.pauses])
        for at, move in moves:
            await asyncio.sleep(max(at - world.clock.t, 0.0))
            ACTOR.set(f"owner:{move}")
            with db.turn_for(f"owner {move}"):
                async with db.session_factory()() as session:
                    if move == "run":
                        mission = await session.scalar(select(Mission.id).where(Mission.key == "read_boards"))
                        await engine_asks.run_here(session, _world.OWNER, "mission.run", {"mission_id": str(mission)})
                    elif move == "pause":
                        await schedule_gate.pause(session, _world.OWNER)
                        await session.commit()
                        await engine_asks.run_here(session, _world.OWNER, "mission.schedule_pass", {})
                    else:
                        await schedule_gate.resume(session, _world.OWNER)
                        await session.commit()

    async def start_engine(self) -> None:
        await real(self)
        self.tasks.append(asyncio.create_task(hands(self), name="owner-hands"))

    _world.World.start_engine = start_engine
    try:
        yield
    finally:
        _world.World.start_engine = real


LATE = {d: frozenset({22, 23}) for d in range(7)}
PAUSE = (21 * HOUR, 22 * HOUR + 1800)


def s8_midnight_pause_and_run_now(seed: int) -> NightA:
    """S8, two days on a grid that ticks 22:00 to midnight: the day's last block ends at midnight, so the backup is
    due at midnight; the owner pauses search activity from 21:00 to 22:30 on the first day, across the start of the
    block (the scheduled read waits for him) and asks for a run at noon of the second, outside every ticked hour."""
    found = (Board(A, "Alpha Works", "refused", ("Director of Programs", "Director of Data")),)
    return NightA(grid=LATE, group_of={A: "refused"}, seed=seed, days=2, boards=found, pauses=(PAUSE,),
                  owner_runs=(DAY + 12 * HOUR,))


@functools.cache
def midnight(seed: int):
    scene = s8_midnight_pause_and_run_now(seed)
    with owner_hands(scene):
        return run(scene)


@pytest.mark.parametrize("seed", SEEDS)
def test_s8_the_backup_is_at_midnight_pause_holds_the_schedule_and_run_now_runs_outside_the_grid(seed):
    trace = midnight(seed)
    assert_clean(trace)
    assert [b.t for b in trace.backups][0] == DAY, "the day's last block ends at midnight and the backup is made then"
    by_hand = [r for r in trace.rows if r.actor_id.startswith("owner")]
    assert by_hand and min(r.t for r in by_hand) >= DAY + 12 * HOUR, "Run now at noon read at noon, outside the grid"
    assert not [r for r in by_hand if r.t // HOUR % 24 in (22, 23)]
    scheduled = [r for r in trace.rows if not r.actor_id.startswith("owner") and r.scope == A]
    assert scheduled and min(r.t for r in scheduled) >= PAUSE[1], "the scheduled read began once the pause was over"


#: The weeks round both changes of the hour of each zone in 2026, and the two days that lose and gain an hour.
CHANGES = {
    "America/New_York": (datetime(2026, 3, 6, 4, tzinfo=UTC), date(2026, 3, 8),
                         datetime(2026, 10, 30, 4, tzinfo=UTC), date(2026, 11, 1)),
    "Europe/London": (datetime(2026, 3, 27, 0, tzinfo=UTC), date(2026, 3, 29),
                      datetime(2026, 10, 23, 0, tzinfo=UTC), date(2026, 10, 25))}


@pytest.mark.parametrize("zone", sorted(CHANGES))
def test_s8_the_grid_is_read_on_the_owners_clock_across_both_changes_of_the_hour(zone, monkeypatch):
    from app.settings import settings

    monkeypatch.setattr(settings, "timezone", zone)
    monkeypatch.setattr(timeutil, "_chosen_zone", "")
    grid = frozenset({0, 1, 2, 3, 22, 23})
    shown = Settings.model_validate({"run_hours": {"read_boards": {d: sorted(grid) for d in WEEKDAYS}}})
    every_day = {n: grid for n in range(7)}
    spring, spring_day, fall, fall_day = CHANGES[zone]
    for start in (spring, fall):
        for instant in hourly(start, 8 * 24):
            assert hours.in_ticked(shown, "read_boards", instant) == local_ticked(every_day, zone, instant), (
                f"{instant.astimezone(ZoneInfo(zone))} in {zone}")
    # The day's ticked seconds: one cell fewer where an hour is skipped, one more where an hour is repeated.
    for day in (spring_day, fall_day):
        around = hourly(datetime.combine(day - timedelta(days=1), datetime.min.time(), UTC), 4 * 24)
        mine = [t for t in around if t.astimezone(ZoneInfo(zone)).date() == day and local_ticked(every_day, zone, t)]
        assert hours.ticked_in_day(shown, "read_boards", day) == len(mine) * HOUR, f"{day} in {zone}"
