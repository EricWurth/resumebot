"""Launch prepares every role first and opens one window at the end (the owner, 2026-12-01: "yes, go with prepare then
open"; "No need to build a packet if it closed. I'd check first, then use all 5 sessions for launch."; docs/PRD.md
15.1.7, 24.20). Pass 1 checks every role's mail and posting before any packet is asked, asks the packets of the active
roles together and waits for all of them; Pass 2 re-reads each prepared role, then hands the owner's browser one launch
with every tab, in queue order. A failure or a timeout leaves a role out (Ready, said), a cancel opens nothing. Made-up
roles, a launch stand-in that logs each call, a page browser stand-in; nothing real is opened."""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch import go_notes, stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks
from app.jobsearch.fetch import polite
from app.jobsearch.missions import busy
from app.jobsearch.models import Opportunity, Packet
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import (
    GONE_AT_ENTRY,
    _go,
    _has_building,
    _has_packets,
    _hold,
    _link,
    _one_place,
    _packets_of,
    _roles,
    _set_packets,
    _until,
    _world,
)
from tests.jobsearch.test_go_checks import _packet, fixture_internet, role
from tests.jobsearch.test_go_one_at_a_time import CLOSED_PAGE, Log, _slug
from tests.support import OWNER


class Launches:
    """Every call to the owner's browser, as `(links, new_window)`."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[tuple[list[str], bool]] = []

        async def launch(links, pause=None, browser="chrome", new_window=True):
            self.calls.append(([_slug(link) for link in links], new_window))

        monkeypatch.setattr(apply_go, "go_launch", launch)


async def _ready_and_go(poll: float = 0.01, wait: float = 30):
    return asyncio.create_task(apply_go.go(OWNER, poll=poll, wait=wait))


async def _stop(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_no_window_opens_before_the_last_packet_is_ready_and_then_one_call_carries_every_tab(js, monkeypatch):
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    task = await _ready_and_go()
    try:
        await _until(lambda: _has_packets("c"))
        await _set_packets("a", "ready")
        await _set_packets("b", "ready")
        await asyncio.sleep(0.2)
        assert launches.calls == [], "two of three packets are ready: nothing of the owner's browser is touched"
        await _set_packets("c", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        await _stop(task)
    assert launches.calls == [(["a", "b", "c"], True)], "one launch, a new window, every tab in queue order"
    assert [o["title"] for o in done["opened"]] == ["Product Lead a", "Product Lead b", "Product Lead c"]
    assert done["phase"] == "done" and done["total"] == 3 and done["built"] == 3


async def test_every_role_is_checked_before_any_packet_is_asked_and_a_closed_role_gets_none(js, monkeypatch):
    log = Log(monkeypatch, {_link("b"): CLOSED_PAGE})
    launches = Launches(monkeypatch)
    real = apply_go._ask

    async def ask(session, owner, role_):
        log.events.append(f"ask {role_.slug}")
        return await real(session, owner, role_)

    monkeypatch.setattr(apply_go, "_ask", ask)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    task = await _ready_and_go()
    try:
        await _until(lambda: _has_packets("c"))
        assert log.events == ["page a", "page b", "page c", "ask a", "ask c"], (
            "all three are checked first; b's posting is closed, so no packet is asked for it")
        await _set_packets("a", "ready")
        await _set_packets("c", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        await _stop(task)
    assert [s["title"] for s in done["skipped"]] == ["Product Lead b"] and "closed" in done["skipped"][0]["why"]
    assert await _packets_of("b") == [] and (await _roles())["b"].status == stages.GONE_QUIET
    assert launches.calls == [(["a", "c"], True)]


async def test_a_role_that_closes_during_the_wait_gets_no_tab_and_goes_to_gone_quiet(js, monkeypatch):
    launches = Launches(monkeypatch)
    fresh = {"go_check": go_checks.OPEN, "go_checked_at": datetime.now(UTC)}  # Pass 1 takes them as they stand
    await _world(role("a", fit=9, **fresh), role("b", fit=8, **fresh))
    await _packet("a", "ready")
    await _packet("b", "ready")
    real, real_wait, waited = go_checks._code_check, apply_go.step_wait_packets, []

    async def closed_for_a(fetch, role_, link, today):
        if role_.slug == "a" and waited:  # the posting closes after Pass 1 looked at it
            return go_checks.CLOSED, "the posting says it no longer takes applications"
        return await real(fetch, role_, link, today)

    async def wait(owner, data):
        done_ = await real_wait(owner, data)
        waited.append(1)
        return done_

    monkeypatch.setattr(go_checks, "_code_check", closed_for_a)
    monkeypatch.setattr(apply_go, "step_wait_packets", wait)
    done = await _go()
    assert launches.calls == [(["b"], True)]
    roles = await _roles()
    assert roles["a"].status == stages.GONE_QUIET and roles["a"].go_opened_at is None
    assert [s["title"] for s in done["skipped"]] == ["Product Lead a"] and "closed" in done["skipped"][0]["why"]


async def test_a_role_the_mail_confirms_during_the_wait_gets_no_tab(js, monkeypatch):
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    real = go_checks.applied_by_mail
    calls: list[int] = []

    async def mail(session, owner, now=None):
        calls.append(1)
        if len(calls) >= 2:  # the confirmation arrives while the packets are written: Pass 2 reads the mail again
            found = (await session.scalars(select(Opportunity).where(Opportunity.slug == "a"))).one()
            found.status = stages.APPLIED
            await session.flush()
        return await real(session, owner, now)

    monkeypatch.setattr(go_checks, "applied_by_mail", mail)
    done = await _go()
    assert len(calls) >= 2 and launches.calls == [(["b"], True)]
    assert (await _roles())["a"].go_opened_at is None
    assert [(s["title"], s["why"]) for s in done["skipped"]] == [
        ("Product Lead a", "It is no longer in Ready to Launch.")]


async def test_a_packet_that_is_no_longer_finished_when_the_window_opens_gets_no_tab_and_says_so(js, monkeypatch):
    """R-LCH-06: Pass 2 reads each packet again; one that stopped being finished during the wait is left out, said."""
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    real_wait = apply_go.step_wait_packets

    async def wait(owner, data):
        done_ = await real_wait(owner, data)
        await _set_packets("a", "held")  # a's packet is no longer finished by the time the window opens
        return done_

    monkeypatch.setattr(apply_go, "step_wait_packets", wait)
    done = await _go()
    assert launches.calls == [(["b"], True)]
    assert [(s["title"], s["why"]) for s in done["skipped"]] == [("Product Lead a", "Its packet isn't finished.")]
    found = (await _roles())["a"]
    assert found.go_opened_at is None and found.status == stages.READY_TO_LAUNCH


async def test_a_packet_that_cannot_be_built_leaves_its_role_out_of_the_window_with_the_reason(js, monkeypatch):
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    why = "Supervisor's reason for a."

    async def supervisor(session, owner, role_, problem, dossier):
        return why

    monkeypatch.setattr(apply_go, "supervisor", supervisor)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "held")
    await _packet("b", "ready")
    done = await _go()
    assert launches.calls == [(["b"], True)], "a's packet was refused: it is not in the window"
    assert [s["why"] for s in done["skipped"]] == [why]
    found = (await _roles())["a"]
    assert found.go_skip == why and found.go_opened_at is None and found.status == stages.READY_TO_LAUNCH


async def test_a_role_pulled_forward_by_a_refill_lap_is_waited_for_and_opens_in_the_same_final_call(js, monkeypatch):
    monkeypatch.setattr(polite, "make", fixture_internet())  # code finds a's posting closed
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()),
                 role("c", fit=2, status=stages.SECOND_IMPRESSION, **counted()))
    await _one_place()
    task = await _ready_and_go()
    try:
        await _until(lambda: _has_packets("c"))
        await asyncio.sleep(0.15)
        assert launches.calls == [] and (await _roles())["a"].status == stages.GONE_QUIET
        await _set_packets("c", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        await _stop(task)
    assert launches.calls == [(["c"], True)]
    assert "Pulled forward: Product Lead c at Firm c, in place of Product Lead a at Firm a." in done["notes"]


async def test_a_packet_not_done_in_time_stops_the_asking_and_the_run_opens_what_is_ready(js, monkeypatch):
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    await _packet("a", "ready")
    await _packet("b", "ready")
    done = await _go()  # no wait at all: c's packet, asked for, is not finished
    assert launches.calls == [(["a", "b"], True)]
    assert [s["why"] for s in done["skipped"]] == ["Its packet wasn't finished in time."]
    assert (await _roles())["c"].go_opened_at is None and len(await _packets_of("c")) == 1
    assert apply_go._runs[OWNER]["_stopped"] is True


async def test_no_clock_runs_on_a_packet_that_only_waits_for_a_free_session_and_wait_zero_times_out_at_once(js):
    await _world(role("a", fit=9), role("b", fit=8))
    state = {"notes": [], "skipped": [], "built": 0, "stalled": None}
    first = await apply_go._ask_next(state, OWNER, (await _roles())["a"].id)
    second = await apply_go._ask_next(state, OWNER, (await _roles())["b"].id)
    assert first is not None and second is not None
    await _hold()  # one session takes a's first step: b waits for a free session
    assert await first.look(state, OWNER, 0.05) is None and await second.look(state, OWNER, 0.05) is None
    await asyncio.sleep(0.12)
    assert await second.look(state, OWNER, 0.05) is None, "b only waits its turn: its clock does not run"
    assert await first.look(state, OWNER, 0.05) == "timeout", "a is held and makes no progress: its clock ran out"
    assert await second.look(state, OWNER, 0) == "timeout", "wait 0 times out at once, whatever it waits for"


async def test_a_step_or_a_seat_that_changes_restarts_the_clock(js):
    await _world(role("a", fit=9))
    state = {"notes": [], "skipped": [], "built": 0, "stalled": None}
    build = await apply_go._ask_next(state, OWNER, (await _roles())["a"].id)
    assert build is not None
    assert await build.look(state, OWNER, 0.2) is None
    await asyncio.sleep(0.15)
    await _hold()  # a session takes the seat: that is progress
    assert await build.look(state, OWNER, 0.2) is None
    await asyncio.sleep(0.15)
    assert await build.look(state, OWNER, 0.2) is None, "0.3 s since the ask, but only 0.15 s since the last change"
    await asyncio.sleep(0.1)
    assert await build.look(state, OWNER, 0.2) == "timeout"


async def test_a_failed_run_opens_the_prepared_roles_once_and_says_where_it_stopped(js, monkeypatch):
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    for slug in ("a", "b", "c"):
        await _packet(slug, "ready")
    real = go_checks.Examiner.examine
    turns: list[int] = []

    async def examine(self, session, role_):
        turns.append(1)
        if len(turns) == 2:
            raise ValueError("the check broke")
        return await real(self, session, role_)

    monkeypatch.setattr(go_checks.Examiner, "examine", examine)
    with pytest.raises(ValueError):
        await _go()
    assert launches.calls == [(["a"], True)], "a was prepared: it opens, once, in the failed run's closing"
    roles = await _roles()
    assert roles["a"].go_opened_at is not None
    assert go_notes.NOT_REACHED in roles["c"].go_skip and "ValueError" in roles["c"].go_skip


async def test_a_failure_inside_the_open_call_never_opens_a_second_window(js, monkeypatch):
    calls: list[list[str]] = []

    async def breaks(links, pause=None, browser="chrome", new_window=True):
        calls.append(list(links))
        raise ValueError("the window broke")

    monkeypatch.setattr(apply_go, "go_launch", breaks)
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    with pytest.raises(ValueError):
        await _go()
    assert len(calls) == 1


async def test_a_cancelled_run_opens_nothing_and_its_packets_are_joined_by_the_next_go(js, monkeypatch):
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    task = await _ready_and_go()
    try:
        await _until(lambda: _has_packets("b"))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    finally:
        await _stop(task)
    assert launches.calls == [] and (await _roles())["a"].go_opened_at is None
    [asked] = await _packets_of("b")
    assert asked.status == "writing"
    await _set_packets("b", "ready")
    await _go()
    assert launches.calls == [(["a", "b"], True)] and len(await _packets_of("b")) == 1


async def test_a_run_with_nothing_to_open_makes_no_launch_call(js, monkeypatch):
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()))
    done = await _go()
    assert launches.calls == [] and done["done"] is True and done["opened"] == []


async def test_every_packet_is_asked_at_once_whatever_the_owners_session_limit(js, monkeypatch):
    """The owner, 2026-12-01: "use all 5 sessions for launch": Launch's packets are not held to the owner's limit on
    active sessions (`session_kinds._walk`), so Go asks every packet together and the pool builds them side by side."""
    from app.jobsearch.pool import core as pool

    Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    async with db.session_factory()() as session:
        await pool.set_active_sessions(session, OWNER, 1)
        await session.commit()
    task = await _ready_and_go()
    try:
        await _until(lambda: _has_building(3))
        async with db.session_factory()() as session:
            writing = (await session.scalars(select(Packet).where(Packet.status == "writing"))).all()
        assert len(writing) == 3
        for slug in ("a", "b", "c"):
            await _set_packets(slug, "ready")
        await asyncio.wait_for(task, 30)
    finally:
        await _stop(task)


# --- a Busy retry of a step repeats nothing (PRD 28.17, 15.1.7) ---------------------------------------------------


def _no_waiting(monkeypatch) -> None:
    async def sleep(seconds):
        return None

    monkeypatch.setattr(busy, "sleep", sleep)


async def test_a_busy_examine_is_retried_on_the_same_role_first(js, monkeypatch):
    _no_waiting(monkeypatch)
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    examined: list[str] = []
    real = go_checks.Examiner.examine

    async def examine(self, session, role_):
        examined.append(role_.slug)
        if len(examined) == 1:
            raise Busy("the turn did not come")
        return await real(self, session, role_)

    monkeypatch.setattr(go_checks.Examiner, "examine", examine)
    await _go()
    assert examined[:2] == ["a", "a"], "the retry examines the role the busy try took, not the next one"
    assert launches.calls == [(["a", "b"], True)]


async def _busy_once_after(monkeypatch, owner_module, name):
    """Wrap `owner_module.name` so it raises Busy once, after it has run."""
    real, tried = getattr(owner_module, name), []

    async def wrapped(*args, **kwargs):
        done_ = await real(*args, **kwargs)
        if not tried:
            tried.append(1)
            raise Busy("the turn did not come")
        return done_

    monkeypatch.setattr(owner_module, name, wrapped)
    return tried


async def test_a_busy_first_commit_of_the_open_is_retried_and_no_ready_role_is_dropped(js, monkeypatch):
    _no_waiting(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    tried = await _busy_once_after(monkeypatch, go_checks, "recheck")
    done = await _go()
    assert tried == [1]
    assert launches.calls == [(["a", "b"], True)], "launched once, with every role"
    assert [o["title"] for o in done["opened"]] == ["Product Lead a", "Product Lead b"]
    roles = await _roles()
    assert roles["a"].go_opened_at is not None and roles["b"].go_opened_at is not None


async def test_a_busy_second_commit_of_the_open_launches_nothing_twice_and_marks_each_role_once(js, monkeypatch):
    _no_waiting(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    real, tried = apply_go._opened, []

    def opened(session, owner, state, role_, link, now, why):
        real(session, owner, state, role_, link, now, why)
        if not tried and len(state["opened"]) == 2:
            tried.append(1)
            raise Busy("the turn did not come")

    monkeypatch.setattr(apply_go, "_opened", opened)
    done = await _go()
    assert tried == [1]
    assert launches.calls == [(["a", "b"], True)], "the retry does not open the window again"
    assert [o["title"] for o in done["opened"]] == ["Product Lead a", "Product Lead b"], "each role listed once"
    roles = await _roles()
    assert roles["a"].go_opened_at is not None and roles["b"].go_opened_at is not None


async def test_a_run_that_crashes_after_opening_roles_ends_stopped_with_the_failure_note_last(js, monkeypatch):
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9))
    await _packet("a", "ready")

    async def boom(owner, data):
        raise RuntimeError("the hand over broke")

    monkeypatch.setattr(apply_go, "step_hand_over", boom)
    apply_go._spawn(OWNER)
    await apply_go._tasks[OWNER]
    state = apply_go.progress(OWNER)
    assert launches.calls and state["phase"] == "stopped" and state["done"] is True
    assert state["notes"][-1] == "Launch in Browser stopped: RuntimeError."
