"""Go on Ready to Launch (`apply_go.go`, the owner 2026-10-16 and the simplified statuses): the day's roles are checked
one at a time, top first, every role before any tab (the owner, 2026-12-01: "yes, go with prepare then open";
docs/PRD.md 15.1.7); the packets of the active roles are asked for together and waited for; then one launch opens
every prepared role as a tab of one new window. Each opened role is marked opened, staying in Ready to Launch until
the mail confirms it or the owner marks it Applied. A held or failed packet leaves its role out with its reason; then
the deck moves up and backfills. The order itself is pinned in `test_go_one_at_a_time.py` and `test_go_open_all.py`. A
stand-in launch (tests.support.fake_open_links), and packets made straight in the table, or asked for as the app
asks."""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks, go_status
from app.jobsearch.missions import numbers as mission_numbers
from app.jobsearch.models import GoRun, Opportunity, Packet
from app.jobsearch.pipeline import board
from app.jobsearch.pipeline import deck as pipeline
from app.jobsearch.pool import core as pool
from app.jobsearch.writing import packets, seats
from tests.builders import counted, save_documents
from tests.jobsearch.test_go_checks import _add, _packet, _roles, _trail, pages, role  # noqa: F401
from tests.support import OWNER, fake_open_links, go_that_leaves_nothing_running, load_profile

TODAY = date.today()
GONE = "https://careers.example.test/gone"  # code finds this posting closed (tests.jobsearch.test_go_checks.PAGES)
#: A role whose posting is closed that the check on entering Ready to Launch has already looked at (its check is dated
#: after the move into Ready, `entered_unchecked`), so only Go's own check finds the posting gone.
GONE_AT_ENTRY = {"apply_url": GONE, "go_check": go_checks.ENTERED,
                 "go_checked_at": datetime.now(UTC) + timedelta(hours=1)}


def _link(slug: str) -> str:
    return f"https://careers.example.test/open/{slug}"


async def _set_packets(slug: str, status: str) -> None:
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == slug))).one()
        for row in (await session.scalars(select(Packet).where(Packet.role_id == found.id))).all():
            row.status = status
        await session.commit()


async def _packets_of(slug: str) -> list[Packet]:
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == slug))).one()
        return list((await session.scalars(select(Packet).where(Packet.role_id == found.id)
                                           .order_by(Packet.version))).all())


async def _world(*roles: Opportunity) -> None:
    """The made-up profile and master resume (a packet is written from them) and the roles."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await save_documents(session)
        await session.commit()
    await _add(*roles)


async def _go(**kw) -> dict:
    return await apply_go.go(OWNER, poll=0, wait=0, **kw)


# --- 1. a finished packet opens and the role is marked opened ------------------------------------------------------


async def test_a_role_with_a_finished_packet_opens_and_is_marked_opened_in_ready_to_launch(js, monkeypatch):
    opened: list[str] = []
    calls: list = []
    windows: list = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened, calls, windows))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    done = await _go()
    assert opened == [_link("a"), _link("b")], "in the day's order, each at the employer's own address"
    assert calls == [("chrome", [_link("a"), _link("b")])], "one launch of the chosen browser carries every link"
    assert windows == ["window"], "in a new window, each link a tab of it"
    assert [o["title"] for o in done["opened"]] == ["Product Lead a", "Product Lead b"]
    assert done["phase"] == "done" and done["done"] is True and done["total"] == 2 and done["built"] == 2
    assert done["skipped"] == []
    roles = await _roles()
    assert roles["a"].status == roles["b"].status == stages.READY_TO_LAUNCH
    assert roles["a"].go_opened_at is not None and roles["b"].go_opened_at is not None
    assert roles["a"].go_check == go_checks.OPEN and roles["a"].go_skip is None
    [line, _other] = await _trail("go_opened")
    assert "stays in Ready to Launch" in line.sentence
    assert apply_go.progress(OWNER) == done, "the page reads the same after the run"


# --- 2. a role with no packet gets one asked, and opens only once it is done ----------------------------------------


async def test_a_role_with_no_packet_is_waited_for_and_its_page_opens_only_once_its_packet_is_done(js, monkeypatch):
    """The owner, 2026-12-01 (was 2026-11-24, the page opened first and the packet was built after it)."""
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9))
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        for _ in range(500):  # until the app has asked for the packet (the writer's sessions would take it)
            if await _packets_of("a"):
                break
            await asyncio.sleep(0.01)
        [asked] = await _packets_of("a")
        assert asked.status == "writing" and asked.version == 1
        for _ in range(500):  # until Go says it is building (a busy machine takes longer than 0.1 s)
            if apply_go.progress(OWNER)["phase"] == "building":
                break
            await asyncio.sleep(0.01)
        assert opened == [], "no tab opens while the packet is being built"
        assert (await _roles())["a"].status == stages.READY_TO_LAUNCH
        assert apply_go.progress(OWNER)["phase"] == "building" and not apply_go.progress(OWNER)["done"]
        await _set_packets("a", "ready")  # the writer sent it and the checks passed it
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert opened == [_link("a")] and [o["title"] for o in done["opened"]] == ["Product Lead a"]
    assert (await _roles())["a"].status == stages.READY_TO_LAUNCH
    [asking] = await _trail("packet_asked")
    assert asking.actor == "app" and asking.link_id == asked.role_id, "the app asked, not the owner"


async def test_a_packet_never_finished_in_time_leaves_the_role_in_ready_to_launch_with_the_reason(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9))
    done = await _go()
    assert opened == [], "its packet is not done: no tab opens for it (the app cannot close one)"
    assert [s["why"] for s in done["skipped"]] == ["Its packet wasn't finished in time."]
    found = (await _roles())["a"]
    assert found.status == stages.READY_TO_LAUNCH and found.go_skip == "Its packet wasn't finished in time."
    assert len(await _packets_of("a")) == 1, "the packet is still being written: the next Go waits for it, no second"


async def test_a_failed_packet_never_blocks_its_role_the_next_go_asks_for_another(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "failed", attempts=0)  # an earlier night's packet no session ever began
    await _go()
    versions = await _packets_of("a")
    assert [(p.version, p.status) for p in versions] == [(1, "failed"), (2, "writing")]


# --- 4. a held or failed packet is skipped --------------------------------------------------------------------------


async def test_trouble_goes_to_the_supervisor_a_refused_packet_and_a_second_failure_not_a_first(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    asked: list[tuple[str, str]] = []

    async def supervisor(session, owner, role, problem, dossier):
        asked.append((role.slug, problem))
        return f"Supervisor's reason for {role.slug}."

    monkeypatch.setattr(apply_go, "supervisor", supervisor)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    await _packet("a", "held")  # the checks found problems
    await _packet("b", "writing")  # still being written when Go starts
    await _packet("c", "ready")
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _stage_of_b())  # a was dealt with first (the supervisor skipped it)
        assert apply_go.progress(OWNER)["opened"] == [], "no tab opens while a packet is being built"
        await _set_packets("b", "failed")  # the writer never sent it: the first failure is asked for again by code
        await _until(lambda: _versions("b", 2))
        assert ("b", apply_go.FAILED_TWICE) not in asked
        await _set_packets("b", "failed")  # and the second goes to the supervisor
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert opened == [_link("c")], "a and b were skipped with their reasons: only c, whose packet is built, opens"
    assert sorted(asked) == [("a", apply_go.REFUSED), ("b", apply_go.FAILED_TWICE)]
    why = {s["title"]: s["why"] for s in done["skipped"]}
    assert why == {"Product Lead a": "Supervisor's reason for a.", "Product Lead b": "Supervisor's reason for b."}
    roles = await _roles()
    assert roles["a"].go_skip == why["Product Lead a"] and roles["b"].go_skip == why["Product Lead b"]
    assert roles["a"].status == roles["b"].status == stages.READY_TO_LAUNCH, "they stay for the owner"
    assert roles["c"].go_skip is None and roles["c"].go_opened_at is not None
    assert len(await _packets_of("a")) == 1, "a refused packet is not replaced by Go itself"


async def _built_n(n: int) -> bool:
    return apply_go.progress(OWNER)["built"] >= n


async def _versions(slug: str, n: int) -> bool:
    return len(await _packets_of(slug)) >= n


async def _stage_of_b() -> bool:
    return any(b["title"] == "Product Lead b" for b in apply_go.progress(OWNER)["building"])


async def test_the_supervisor_is_not_called_when_every_packet_goes_well(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    calls: list = []

    async def supervisor(*args):
        calls.append(args)

    monkeypatch.setattr(apply_go, "supervisor", supervisor)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _versions("b", 1))
        await _set_packets("b", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert calls == [] and len(done["opened"]) == 2


async def test_the_supervisor_asks_again_once_with_the_notes_then_gives_the_owner_a_plain_reason(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "held")
    async with db.session_factory()() as session:
        packet = (await session.scalars(select(Packet))).one()
        packet.checks = [{"check": "Dates", "ok": False, "blocking": True, "detail": "a date is missing",
                          "problems": ["a date is missing"]}]
        await session.commit()
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _versions("a", 2))
        second = (await _packets_of("a"))[1]
        assert second.feedback.startswith(apply_go.RETRY_WORDS) and "a date is missing" in second.feedback
        assert packets.launched(second)
        await _set_packets("a", "held")
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    [skipped] = done["skipped"]
    assert skipped["why"].startswith("The packet could not be built:") and "Ask for it from its page" in skipped["why"]
    assert done["done"] is True and done["opened"] == [], "its packet failed: no tab opens for it"


async def test_the_run_is_kept_in_the_database_and_a_lost_run_reads_as_stopped_with_what_it_did(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    monkeypatch.setattr(apply_go, "_runs", {})  # the app restarted
    kept = await go_status.stored(OWNER)
    assert kept["phase"] == "done" and [o["title"] for o in kept["opened"]] == ["Product Lead a"]
    async with db.session_factory()() as session:  # a run that was going when the app stopped
        row = await session.get(GoRun, OWNER)
        assert row is not None
        row.state = {**row.state, "phase": "building", "done": False}
        await session.commit()
    going = await go_status.stored(OWNER)
    assert going["phase"] == "building" and going["done"] is False, "the page reads the row as it stands"
    async with db.session_factory()() as session:  # the app starts again, and closes what the stop cut short
        await apply_go.settle_runs(session, OWNER)
        await session.commit()
    lost = await go_status.stored(OWNER)
    assert lost["phase"] == "stopped" and lost["done"] is True and len(lost["opened"]) == 1
    assert any("The app stopped while Launch in Browser was running" in n for n in lost["notes"])


# --- 5. an opened role keeps its place until it is Applied; then the deck moves up ----------------------------------


async def test_an_opened_role_stays_in_ready_but_holds_no_seat_so_the_deck_moves_up_at_once(js, monkeypatch):
    # Old: the opened role held the one place of the day until it was Applied. New (the accuracy plan, the owner's go,
    # 2026-12-12): it stays in Ready to Launch but holds no seat, so the best on deck takes the place at once.
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    # Both have a Second Impression (research made by the findings), so their fit is their score: a 100%, c 40%.
    await _world(role("a", fit=9, **counted()), role("c", fit=2, status=stages.SECOND_IMPRESSION, **counted()),
                 role("d", fit=6, status=stages.FIRST_IMPRESSION))
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"second_impression_size": 1, "ready_to_launch_size": 1}, by="owner")
        await session.commit()
    await _packet("a", "ready")
    done = await _go()
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"] and opened == [_link("a")]
    roles = await _roles()
    assert roles["a"].status == stages.READY_TO_LAUNCH and roles["a"].go_opened_at is not None
    assert roles["c"].status == stages.READY_TO_LAUNCH, "the opened role holds no seat: the on-deck role takes it"
    assert roles["d"].status == stages.FIRST_IMPRESSION, "nothing backfills an unread role"
    async with db.session_factory()() as session:  # the owner marks it Applied
        await board.move(session, OWNER, roles["a"].id, stages.APPLIED)
        await pipeline.run(session, OWNER)
        await session.commit()
    roles = await _roles()
    assert roles["a"].status == stages.APPLIED
    assert roles["c"].status == stages.READY_TO_LAUNCH, "the researched role keeps the place it took"
    # Replaced behaviour (the best-of queue): Second Impression holds only read roles, so d is not backfilled onto it;
    # it stays in First Impression, marked to be read, and goes to Second Impression once Sonnet has read it.
    assert roles["d"].status == stages.FIRST_IMPRESSION, "an unread role stays in First Impression"


# --- 6. no Chrome of the app's own ----------------------------------------------------------------------------------


async def test_go_opens_every_role_in_firefox_when_the_owner_chose_it(js, monkeypatch):
    opened: list[str] = []
    launched: list[tuple] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened, launched))
    await _world(role("a", fit=9), role("b", fit=8))
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"launch_browser": "firefox"}, by="owner")
        await session.commit()
    await _packet("a", "ready")
    await _packet("b", "ready")
    done = await _go()
    assert launched == [("firefox", [_link("a"), _link("b")])]
    assert not any("Firefox" in n for n in done["notes"]), "a choice, not a failure"
    assert all("Firefox" in o["why"] for o in done["opened"]) and len(done["opened"]) == 2


# --- the page's two routes ------------------------------------------------------------------------------------------



async def test_the_progress_route_is_idle_before_go_has_run_and_reads_the_last_run_after(js, client, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    idle = (await client.get("/api/v1/apply/go")).json()
    assert idle["phase"] == "idle" and idle["done"] is True and idle["opened"] == [] and idle["total"] == 0
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await apply_go.go(OWNER, poll=0, wait=0)
    body = (await client.get("/api/v1/apply/go")).json()
    assert body["phase"] == "done" and body["done"] is True and set(body) == set(apply_go.progress(OWNER))
    assert [o["title"] for o in body["opened"]] == ["Product Lead a"] and body["skipped"] == []
    assert body["total"] == 1 and body["built"] == 1


async def test_posting_go_starts_it_in_the_background_and_answers_at_once_with_the_progress(client, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    monkeypatch.setattr(apply_go, "MAX_WAIT_SECONDS", 0)
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    started = await client.post("/api/v1/apply/go")
    assert started.status_code == 200
    assert started.json()["done"] is False and started.json()["phase"] == "asked", (
        "it answers before Go is done: the row the press wrote"
    )
    assert apply_go.running(OWNER) or apply_go.progress(OWNER)["done"]
    await asyncio.wait_for(apply_go._tasks[OWNER], 30)
    body = (await client.get("/api/v1/apply/go")).json()
    assert body["done"] is True and [o["title"] for o in body["opened"]] == ["Product Lead a"]
    assert opened == [_link("a")] and (await _roles())["a"].status == stages.READY_TO_LAUNCH


async def test_posting_go_while_it_runs_starts_no_second_run(client, monkeypatch):
    gate = asyncio.Event()
    calls: list[str] = []

    async def go(owner, **kw):
        calls.append(owner)
        await gate.wait()
        return {}

    monkeypatch.setattr(apply_go, "go", go)
    first = await client.post("/api/v1/apply/go")
    await asyncio.sleep(0)
    second = await client.post("/api/v1/apply/go")
    assert first.status_code == second.status_code == 200
    assert calls == [OWNER], "one run at a time"
    gate.set()
    await asyncio.wait_for(apply_go._tasks[OWNER], 30)


async def test_only_a_request_from_this_machine_starts_go(client, monkeypatch):
    monkeypatch.setattr(go_status, "THIS_MACHINE", ("10.0.0.1",))
    refused = await client.post("/api/v1/apply/go")
    assert refused.status_code == 403 and apply_go.running(OWNER) is False


async def test_an_opened_role_keeps_its_place_and_a_second_go_opens_it_again(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    await _go()
    assert opened == [_link("a"), _link("b")]
    again = await _go()
    assert opened == [_link("a"), _link("b")] * 2, "not yet Applied: its earlier tab may be gone, so it opens again"
    assert [o["title"] for o in again["opened"]] == ["Product Lead a", "Product Lead b"] and again["skipped"] == []
    roles = await _roles()
    # nothing makes them Applied but the mail or the owner
    assert roles["a"].status == roles["b"].status == stages.READY_TO_LAUNCH
    assert roles["a"].go_opened_at is not None


async def test_a_browser_that_cannot_be_started_is_said_and_marks_nothing_opened_and_the_next_go_opens_it(
        js, monkeypatch):
    async def broken(links, pause=None, browser="chrome", new_window=True):
        raise OSError("no such program")

    monkeypatch.setattr(apply_go, "go_launch", broken)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    done = await _go()
    assert sum("could not be started" in n for n in done["notes"]) == 1 and done["opened"] == []
    roles = await _roles()
    assert roles["a"].status == roles["b"].status == stages.READY_TO_LAUNCH
    assert roles["a"].go_opened_at is None, "opened_at is set only once the browser was handed the links"
    assert roles["b"].go_opened_at is None
    assert len(await _packets_of("a")) == 1, "the packets stay built for the next Launch"
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _go()
    roles = await _roles()
    assert opened == [_link("a"), _link("b")]
    assert roles["a"].go_opened_at is not None and roles["b"].go_opened_at is not None


async def test_a_go_that_opens_nothing_says_why_and_is_never_a_silent_done(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world()
    done = await _go()
    assert done["phase"] == "done" and done["opened"] == [] and done["skipped"] == []
    assert any("Nothing in Ready to Launch" in n for n in done["notes"])


# --- Launch is a run of its own: built roles open at once, the rest are built one after another ----------------------


async def _until(check, seconds: float = 10.0) -> None:
    """Wait up to `seconds` of wall time for `check()`. By the clock, not a count of short sleeps: on Windows a 10 ms
    sleep is under the clock's resolution and returns at once, so 500 of them were a fifth of a second."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


async def _hold(session_id: str = "launch-1") -> None:
    """A session takes the seat that waits (`seats.take`), as the runner does."""
    async with db.session_factory()() as session:
        assert (await seats.take(session, OWNER, session_id))["seat"] is not None
        await session.commit()


async def _let_go(session_id: str = "launch-1") -> None:
    """The session ends without answering: its seat is freed (`seats.release`), as the runner's end does."""
    async with db.session_factory()() as session:
        assert await seats.release(session, OWNER, session_id) == 1
        await session.commit()


async def _limit(n: int) -> None:

    async with db.session_factory()() as session:
        await pool.set_active_sessions(session, OWNER, n)
        await session.commit()


async def _has_building(n: int) -> bool:
    return len(apply_go.progress(OWNER)["building"]) >= n


async def _has_packets(slug: str) -> bool:
    return bool(await _packets_of(slug))


async def test_a_packet_no_session_picks_up_is_said_on_the_status_and_a_session_that_dies_is_too(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    monkeypatch.setattr(apply_go, "STALL_SECONDS", 0)
    await _world(role("a", fit=9))
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _has_packets("a"))
        await _until(lambda: _stalled())
        assert "No writer session has picked up the packet for Product Lead a" in apply_go.progress(OWNER)["stalled"]
        assert any("Sessions may all be busy" in n for n in apply_go.progress(OWNER)["notes"])
        await _hold()
        await _until(lambda: _step(apply_go.STEPS["working"]))
        assert apply_go.progress(OWNER)["stalled"] is None, "a session took it: nothing is stalled"
        await _let_go()  # the session died: its seat is freed
        await _until(lambda: _stalled())
        assert "stopped before it was done" in apply_go.progress(OWNER)["stalled"]
        await _set_packets("a", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"] and done["stalled"] is None


async def test_a_packet_waiting_its_turn_behind_a_busy_writer_is_not_stalled(js, monkeypatch):
    """Launch said "stalled" for a packet that only waited behind another one being written (here a packet a mission
    asked for: Launch itself builds one packet at a time)."""
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    clock = [1000.0]  # Go's no-progress clock is the test's: frozen until the writer is busy, then past the stall wait
    monkeypatch.setattr(apply_go, "time", type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])}))
    await _world(role("a", fit=9), role("z", fit=5, status=stages.SECOND_IMPRESSION, **counted()))
    await _one_place()  # a holds the day's one place: z waits in Second Impression, its packet being written
    async with db.session_factory()() as session:
        other = (await session.scalars(select(Opportunity).where(Opportunity.slug == "z"))).one()
        await packets.start(session, OWNER, other.id, by="app")
        await session.commit()
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _has_packets("a"))
        await _hold()  # one writer session holds one of the two seats; the other packet waits its turn
        for _ in range(40):
            await asyncio.sleep(0.025)
            clock[0] += apply_go.STALL_SECONDS  # every look is a whole stall wait later: only a busy writer spares it
            assert apply_go.progress(OWNER)["stalled"] is None, "the writer is busy, not stalled"
        await _set_packets("a", "ready")
        await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()


async def test_a_packet_step_no_session_has_taken_is_unclaimed_and_one_a_session_let_go_is_dropped(js):
    await _world(role("a", fit=9))
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == "a"))).one()
        packet = await packets.start(session, OWNER, found.id, by="app")
        await session.commit()
        instance = packet.instance_id
    async with db.session_factory()() as session:
        assert await seats.claim_state(session, instance) == "unclaimed", "a step no session has taken waits its turn"
    await _hold()
    async with db.session_factory()() as session:
        assert await seats.claim_state(session, instance) == "working"
    await _let_go()
    async with db.session_factory()() as session:
        assert await seats.claim_state(session, instance) == "dropped", "the session that held it let it go"


def test_a_packets_next_step_waiting_for_a_writer_is_no_session_dying():
    """Launch failed a packet that was still being written: each step of a packet is a session of its own, and the next
    step waiting behind the writer's other packets was counted as the last step's session dying, twice."""
    build, state = apply_go._Build("a"), {"notes": [], "stalled": None}
    shown = type("Role", (), {"title": "Product Lead", "company": "Example Co"})()
    for _ in range(3):  # a packet of three steps: each written, then the next waits for a writer
        build._watch(state, shown, "working")
        build._watch(state, shown, "unclaimed", busy=True)
        build._watch(state, shown, "unclaimed", busy=False)
    assert build.deaths == 0 and not any("stopped before it was done" in n for n in state["notes"])
    build._watch(state, shown, "working")
    build._watch(state, shown, "dropped", busy=True)
    assert build.deaths == 1 and "stopped before it was done" in state["stalled"]


async def _stalled() -> bool:
    return bool(apply_go.progress(OWNER)["stalled"])


async def _step(step: str) -> bool:
    return (apply_go.progress(OWNER)["current"] or {}).get("step") == step


async def test_go_stops_waiting_when_packets_are_not_done_in_time_and_says_none_were_built(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9), role("b", fit=8))
    done = await _go()
    assert opened == [], "no packet is done, so nothing opens"
    assert {s["title"]: s["why"] for s in done["skipped"]} == {
        "Product Lead a": "Its packet wasn't finished in time.",
        "Product Lead b": "Its packet wasn't finished in time."}
    assert len(await _packets_of("a")) == 1 and len(await _packets_of("b")) == 1, (
        "both were asked together (once every role was checked); the next Go joins them, it asks for no second")


async def test_an_existing_packet_being_written_is_joined_and_marked_launchs(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "writing")  # a mission asked for it earlier
    await _go()
    [joined] = await _packets_of("a")
    assert packets.launched(joined)


async def test_the_status_leaves_out_the_runs_private_parts(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    assert set(apply_go.progress(OWNER)) == {"phase", "total", "built", "checked", "check_total", "opened", "skipped",
                                              "notes", "current", "building", "stalled", "done"}


async def test_a_launch_packets_seat_is_the_one_a_free_pool_session_is_told_to_take_and_a_note_is_listed_once(
        js, monkeypatch):
    """A Launch run asks for the packet and marks it Launch's, and the Launch lane is told to take its seat; the same
    note twice is listed once."""
    from app.jobsearch.work import session_kinds

    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9), role("b", fit=8))
    task = asyncio.create_task(apply_go.go(OWNER, poll=0.01, wait=30))
    try:
        await _until(lambda: _step(apply_go.STEPS["unclaimed"]))
        assert packets.launched((await _packets_of("a"))[0]), "the one in turn is asked for and marked Launch's"
        async with db.session_factory()() as session:
            assert await session_kinds.next_kind(session, OWNER) == session_kinds.SEAT
        state = apply_go._runs[OWNER]
        apply_go._note(state, "x")
        apply_go._note(state, "x")
        assert state["notes"].count("x") == 1
        await _set_packets("a", "ready")
        await _until(lambda: _has_built(1))
        await _until(lambda: _has_packets("b"))
        await _set_packets("b", "ready")
        done = await asyncio.wait_for(task, 30)
    finally:
        if not task.done():
            task.cancel()
    assert done["built"] == 2 and done["skipped"] == [] and len(done["opened"]) == 2


async def _has_built(n: int) -> bool:
    return apply_go.progress(OWNER)["built"] >= n


# --- a role skipped or closed during the run is replaced from Second Impression in the same run ---------------------


async def _one_place() -> None:
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"second_impression_size": 1, "ready_to_launch_size": 1}, by="owner")
        await session.commit()


@pytest.mark.usefixtures("pages")  # the postings are read from the checks' fixture pages
async def test_a_closed_posting_is_replaced_from_second_impression_in_the_same_run_and_the_status_names_it(
        js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()),
                 role("c", fit=2, status=stages.SECOND_IMPRESSION, **counted()))
    await _one_place()
    await _packet("a", "ready")
    await _packet("c", "ready")
    done = await _go()
    roles = await _roles()
    assert roles["a"].status == stages.GONE_QUIET
    assert roles["c"].status == stages.READY_TO_LAUNCH and roles["c"].go_opened_at is not None
    assert opened == [_link("c")], "a's posting was found closed by the checks, and c's opened in the same run"
    assert [o["title"] for o in done["opened"]] == ["Product Lead c"]
    assert "Pulled forward: Product Lead c at Firm c, in place of Product Lead a at Firm a." in done["notes"]


@pytest.mark.usefixtures("pages")  # the postings are read from the checks' fixture pages
async def test_the_run_stops_pulling_forward_when_second_impression_has_nothing_left(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()),
                 role("c", fit=2, status=stages.SECOND_IMPRESSION, apply_url=GONE, **counted()))
    await _one_place()
    await _packet("a", "ready")
    await _packet("c", "ready")
    done = await _go()
    roles = await _roles()
    assert roles["a"].status == roles["c"].status == stages.GONE_QUIET
    assert opened == [] and done["opened"] == [] and done["phase"] == "done"
    assert [s["title"] for s in done["skipped"]] == ["Product Lead a"], "c was ended by the check on entering Ready"


async def test_a_role_launch_skips_keeps_its_seat_so_no_other_role_is_pulled_forward_in_its_stead(js, monkeypatch):
    """The owner, 2026-11-21: "either they are valid psotings or they aren't": a role Launch skips (here, an employer
    whose packet was not finished in time) holds a Ready to Launch seat like any other, so the column keeps the owner's
    size and the next role waits on deck (the rule of 2026-10-22, a skipped role holds no place, is gone)."""
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9, **counted()), role("c", fit=2, status=stages.SECOND_IMPRESSION, **counted()))
    await _one_place()
    await _packet("c", "ready")  # a has none: Launch skips it, "Its packet wasn't finished in time."
    done = await _go()
    roles = await _roles()
    assert roles["a"].status == stages.READY_TO_LAUNCH and roles["a"].go_skip, "it stays, with its reason"
    assert roles["c"].status == stages.SECOND_IMPRESSION and roles["c"].go_opened_at is None
    assert opened == [], "no tab opens for a role whose packet was not done"
    assert [s["title"] for s in done["skipped"]] == ["Product Lead a"]


async def test_a_role_with_no_address_leaves_ready_to_launch_and_launch_never_lists_it(js, monkeypatch):
    """The owner, 2026-11-21: "If we don't have a link, it shouldn't be in ready to launch." A role whose addresses are
    not web addresses goes back to Second Impression at the deck's pass, before Go meets it (it used to stay in Ready,
    skipped by Go with "no apply link")."""
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == "b"))).one()
        found.apply_url = found.url = found.source_url = "not a web address"
        await session.commit()
    done = await _go()
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"]
    assert (await _roles())["b"].status == stages.SECOND_IMPRESSION, "no link, no place in Ready to Launch"


async def test_every_role_opened_or_skipped_is_listed_with_its_reason(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")  # b has no packet: Launch skips it, "Its packet wasn't finished in time."
    done = await _go()
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"] and done["opened"][0]["why"]
    assert [s["title"] for s in done["skipped"]] == ["Product Lead b"] and done["skipped"][0]["why"]


# --- no Go run outlives its test (`go_that_leaves_nothing_running`, tests/support.py; every test runs in it) ----------


async def _never(owner, **kw):
    await asyncio.Event().wait()


async def test_a_go_that_never_ends_is_cancelled_and_waited_for_when_the_block_ends(monkeypatch):
    monkeypatch.setattr(apply_go, "go", _never)
    async with go_that_leaves_nothing_running():
        await apply_go.start(OWNER)
        assert apply_go.running(OWNER)
        left_going = apply_go._tasks[OWNER]
    assert left_going.cancelled(), "cancelled, and done: the block waited for it"


async def test_the_block_starts_with_no_go_running_and_no_last_run_whatever_an_earlier_test_left(monkeypatch):
    monkeypatch.setattr(apply_go, "go", _never)
    await apply_go.start(OWNER)  # what an earlier test left going (the fixture around this test cancels it)
    assert apply_go.running(OWNER)
    async with go_that_leaves_nothing_running():
        assert apply_go.running(OWNER) is False and apply_go.progress(OWNER)["phase"] == "idle"


# --- the database writer is not held while the browser is launched (a held turn refused the owner's saves as busy) ---


def _launch_that_waits(calls: list[bool], gate: asyncio.Event | None = None, entered: asyncio.Event | None = None):
    """A stand-in launch that records whether a transaction was held when it was called, and may wait on `gate`."""

    async def launch(links, pause=None, browser="chrome", new_window=True):
        calls.append(db.in_transaction())
        if entered is not None:
            entered.set()
        if gate is not None:
            await gate.wait()

    return launch


async def test_go_launch_holds_no_transaction(js, monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(apply_go, "go_launch", _launch_that_waits(calls))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    done = await _go()
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"]
    assert calls == [False], "the browser is launched outside a database transaction"


async def test_owner_write_not_blocked_while_go_waits_on_the_launch(js, monkeypatch):
    gate, entered = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(apply_go, "go_launch", _launch_that_waits([], gate, entered))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    running = asyncio.create_task(_go())
    try:
        await asyncio.wait_for(entered.wait(), 30)  # Go is now waiting on the browser
        await asyncio.wait_for(_set_packets("b", "ready"), 5)  # an owner's write commits at once, not busy
    finally:
        gate.set()
        await running


# --- 4b. a skip reason names the packet's trouble, never the run's notes ---------------------------------------------


async def _look_at_a_twice_failed_packet(notes: list[str], checks: list[dict]) -> str:
    """The real supervisor on a role whose packet was held after Launch already asked again: the reason it stores."""
    await _world(role("a", fit=9))
    await _packet("a", "held", feedback=f"{apply_go.RETRY_WORDS} an earlier note")
    async with db.session_factory()() as session:
        (await session.scalars(select(Packet))).one().checks = checks
        await session.commit()
    state = {"notes": notes, "skipped": [], "built": 0}
    role_id = (await _roles())["a"].id
    assert await apply_go._Build(role_id).look(state, OWNER, 60) == "skipped"
    return (await _roles())["a"].go_skip


async def test_a_pulled_forward_note_never_becomes_the_reason_a_packet_could_not_be_built(js):
    why = await _look_at_a_twice_failed_packet(
        ["Pulled forward: Product Lead a at Firm a, in place of Product Lead z at Firm z.",
         "Product Lead a at Firm a: the writer did not finish it, so it was asked for again."], [])
    assert "Pulled forward" not in why and "asked for again" not in why
    assert why.startswith("The packet could not be built: the writer did not finish it.")


async def test_the_reason_comes_from_the_checks_findings_when_the_packet_failed_its_checks(js):
    why = await _look_at_a_twice_failed_packet(
        ["Pulled forward: Product Lead a at Firm a."],
        [{"check": "Dates", "ok": False, "blocking": True, "detail": "x", "problems": ["a date is missing"]}])
    assert why.startswith("The packet could not be built: Dates: a date is missing.")


async def test_roles_launch_opened_before_do_not_count_against_the_batch_target(js, monkeypatch):
    """A role Launch opened leaves the Ready seats (the owner's go on the accuracy plan, 2026-12-12), so the batch of
    new roles is the full size beside it, not the size less the opened ones."""
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9, go_opened_at=datetime.now(UTC) - timedelta(days=1)), role("b", fit=8),
                 role("c", fit=7), role("d", fit=6))
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"second_impression_size": 1, "ready_to_launch_size": 2}, by="owner")
        await session.commit()
    for slug in "abcd":
        await _packet(slug, "ready")
    await _go()
    assert {_link("b"), _link("c")} <= set(opened), "two roles never opened are taken beside the opened one"
    assert _link("d") not in opened
