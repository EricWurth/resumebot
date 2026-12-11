"""Launch in Browser's order is a playbook (`playbooks/jobsearch/go.bpmn`, docs/PRD.md path 18): the file's flow, its
four conditions and its data model; its steps register without loading the runner; a step that fails still closes the
run's checks and makes the closing turn, and a failure before the checks began raises its own error and does neither.
Everything here is made up; the fake launch and the made-up roles are those of `test_apply_go_tabs.py`."""

import asyncio
import re
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from process_engine.model import GATEWAY, SERVICE
from process_engine.models import CANCELLED, COMPLETED, ProcHistory, ProcInstance
from sqlalchemy import select

from app import db
from app.config import settings
from app.errors import Busy
from app.jobsearch import process, stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks, go_status
from app.jobsearch.fetch import polite
from app.jobsearch.missions import busy
from app.jobsearch.models import GoRun
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import (
    GONE_AT_ENTRY,
    _go,
    _link,
    _one_place,
    _packet,
    _roles,
    _world,
    role,
)
from tests.jobsearch.test_go_checks import fixture_internet
from tests.support import OWNER, fake_open_links

BACKEND = Path(__file__).resolve().parents[2]
FILE = Path(settings.playbooks_path) / "jobsearch" / "go.bpmn"

def test_the_file_loads_and_its_conditions_read_the_files_numbers():
    go = process.build_library().get(process.GO)
    steps = [e for e in go.elements.values() if e.kind == SERVICE]
    assert [(e.id, e.action) for e in steps] == [
        ("Begin", "jobs.go_begin"), ("Turn_first", "jobs.go_turn"), ("Check_roles", "jobs.go_check"),
        ("Examine", "jobs.go_examine"), ("Wait_packets", "jobs.go_wait_packets"), ("Lap_end", "jobs.go_lap"),
        ("Refill", "jobs.go_refill"), ("Open_all", "jobs.go_open_all"), ("Hand_over", "jobs.go_hand_over"),
        ("Finish", "jobs.go_finish")]
    assert [e.id for e in go.elements.values() if e.kind == GATEWAY] == ["Gw_next", "Gw_dropped", "Gw_more"]
    assert {f.id: (f.source, f.target, f.condition) for f in go.flows.values() if f.condition} == {
        "F_role": ("Gw_next", "Examine", "line.left > 0"),
        "F_dropped": ("Gw_dropped", "Refill", "lap.fill = true"),
        "F_more": ("Gw_more", "Examine", "refill.again = true and refill.round < 20")}
    ways = {(f.source, f.target) for f in go.flows.values()}
    assert {("Check_roles", "Gw_next"), ("Examine", "Gw_next"), ("Gw_next", "Wait_packets"),
            ("Wait_packets", "Lap_end"), ("Lap_end", "Gw_dropped"), ("Gw_dropped", "Open_all"),
            ("Gw_more", "Open_all"), ("Refill", "Gw_more"), ("Open_all", "Hand_over"), ("Hand_over", "Finish")} <= ways
    assert not {"Open_one", "Build_one"} & set(go.elements), "no tab opens inside the per-role loop"
    assert [f.id for f in go.flows.values() if f.is_default] == ["F_none", "F_not_dropped", "F_done"]
    rounds = int(re.search(r"refill\.round &lt; (\d+)", FILE.read_text(encoding="utf-8")).group(1))
    assert apply_go.MAX_ROUNDS == rounds == 20, "the code's number is the shipped default of the file's"


def test_the_data_paths_are_declared():
    paths = re.findall(r'porter:field path="([^"]+)"', FILE.read_text(encoding="utf-8"))
    assert paths == ["owner", "poll", "wait", "line", "line.left", "lap", "lap.fill", "refill", "refill.again",
                     "refill.round"]
    assert "checked.roles" not in paths, "no gateway reads it"


def test_the_actions_register_without_loading_the_runner():
    code = "\n".join([
        "import sys",
        "from app.jobsearch import process",
        "process.load_actions()",
        "from process_engine.registry import actions",
        "assert 'jobs.go_begin' in actions.names() and 'jobs.go_finish' in actions.names()",
        "loaded = [m for m in ('app.jobsearch.browser.go', 'app.jobsearch.browser.code') if m in sys.modules]",
        "assert not loaded, loaded",
    ])
    done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-1500:]


def _spy_on_hand_over(monkeypatch) -> dict:
    """How many turns of the pipeline and how many hand-overs a run made."""
    seen = {"turns": 0, "finished": 0}
    hand_over = apply_go.step_hand_over

    async def turn(owner: str) -> None:
        seen["turns"] += 1

    async def counted_hand_over(owner, data):
        seen["finished"] += 1
        return await hand_over(owner, data)

    monkeypatch.setattr(apply_go, "_turn", turn)
    monkeypatch.setattr(apply_go, "step_hand_over", counted_hand_over)
    return seen


async def test_a_failing_step_still_hands_over_and_the_run_says_it_stopped(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    seen = _spy_on_hand_over(monkeypatch)

    async def boom(owner, data):
        raise RuntimeError("the writer's door fell off")

    monkeypatch.setattr(apply_go, "step_wait_packets", boom)
    await apply_go.start(OWNER)
    await asyncio.wait_for(apply_go._tasks[OWNER], 30)
    said = apply_go.progress(OWNER)
    assert said["done"] is True and "Launch in Browser stopped: RuntimeError." in said["notes"]
    assert seen == {"turns": 2, "finished": 1}, "the first turn and the hand-over's: it ran once"
    assert opened == [_link("a")], "the role was prepared before the step failed: the failed run opens it, once"
    assert (await _roles())["a"].go_opened_at is not None


async def test_a_failure_before_the_checks_begin_ends_with_the_real_error_and_no_turn(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9, **counted()))
    seen = _spy_on_hand_over(monkeypatch)

    async def mail(session, owner, now=None):
        raise ValueError("the checks could not read")

    monkeypatch.setattr(go_checks, "applied_by_mail", mail)
    with pytest.raises(ValueError, match="the checks could not read"):
        await _go()
    assert seen == {"turns": 1, "finished": 0}, "only the first turn: the checks never began, so no closing turn"


async def test_a_run_that_goes_well_hands_over_once(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    seen = _spy_on_hand_over(monkeypatch)
    done = await _go()
    assert opened == [_link("a")] and done["done"] is True
    assert seen == {"turns": 2, "finished": 1}


def _flaky_checks(monkeypatch, fails):
    """`go_checks.applied_by_mail` that raises each error of `fails` in turn, then reads as it does; waits are
    recorded."""
    real, tried, waits = go_checks.applied_by_mail, [], []

    async def mail(session, owner, now=None):
        tried.append(1)
        if len(tried) <= len(fails):
            raise fails[len(tried) - 1]
        return await real(session, owner, now)

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(go_checks, "applied_by_mail", mail)
    monkeypatch.setattr(busy, "sleep", sleep)
    return tried, waits


async def test_a_go_step_that_finds_the_database_busy_is_tried_again_and_the_run_finishes(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    tried, waits = _flaky_checks(monkeypatch, [Busy("the turn did not come"), Busy("the turn did not come")])
    done = await _go()
    assert opened == [_link("a")] and done["done"] is True and len(tried) == 4, (
        "three tries of the first read (two busy), and the mail is read again at the open")
    assert waits == [busy.BUSY_WAIT_SECONDS, 2 * busy.BUSY_WAIT_SECONDS]
    assert [i.status for i in await _instances()] == [COMPLETED]


async def test_a_go_step_that_fails_for_another_reason_is_not_tried_again(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9, **counted()))
    tried, waits = _flaky_checks(monkeypatch, [ValueError("the checks could not read")])
    with pytest.raises(ValueError, match="the checks could not read"):
        await _go()
    assert len(tried) == 1 and waits == []



# --- the run is the engine's: the order is the file's -----------------------------------------------------------------


async def _instances() -> list[ProcInstance]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(ProcInstance).where(ProcInstance.process_key == process.GO)
                                           .order_by(ProcInstance.created_at))).all())


async def _steps_of(instance: ProcInstance) -> list[str]:
    """The steps the run completed, in order (the engine's history: a step's `complete` row)."""
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(ProcHistory).where(ProcHistory.instance_id == instance.id)
                                      .order_by(ProcHistory.seq))).all()
    return [r.from_element for r in rows if r.kind == "complete"]


async def test_go_runs_through_the_engine_in_the_files_order(js, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    done = await _go()
    assert opened == [_link("a")] and done["done"] is True and done["phase"] == "done", (
        "b has no packet and the wait is none: it is left out of the one window, not opened before its packet")
    (instance,) = await _instances()
    assert instance.status == COMPLETED and instance.subject == f"jobsearch-go:{OWNER}"
    assert await _steps_of(instance) == ["Begin", "Turn_first", "Check_roles", *ROLE, *ROLE, "Wait_packets", "Lap_end",
                                         "Open_all", "Hand_over", "Finish"], (
        "a quiet run: every role checked, the packets waited for, nothing dropped out, no refill lap, one open")


async def _closed_and_pulled_forward(monkeypatch) -> list[str]:
    """Role a's posting is closed, so c moves up from Second Impression into its one place."""
    opened: list[str] = []
    monkeypatch.setattr(polite, "make", fixture_internet())  # the checks find a's posting closed, in code
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _world(role("a", fit=9, **GONE_AT_ENTRY, **counted()),
                 role("c", fit=2, status=stages.SECOND_IMPRESSION, **counted()))
    await _one_place()
    await _packet("a", "ready")
    await _packet("c", "ready")
    return opened


#: One role's turn: checked (its packet is asked for, with the lap's others, in Wait_packets).
ROLE = ["Examine"]


async def test_a_dropped_role_takes_the_refill_lap_and_a_quiet_round_does_not(js, monkeypatch):
    opened = await _closed_and_pulled_forward(monkeypatch)
    done = await _go()
    assert opened == [_link("c")] and [o["title"] for o in done["opened"]] == ["Product Lead c"]
    (first,) = await _instances()
    assert await _steps_of(first) == ["Begin", "Turn_first", "Check_roles", "Examine", "Wait_packets", "Lap_end",
                                      "Refill", *ROLE, "Wait_packets", "Lap_end", "Open_all", "Hand_over",
                                      "Finish"], (
        "a was found closed, so nothing was built or opened for it; the day's list was refilled once, then quiet")
    await _go()  # nothing drops out this time (a stays closed, c is open): no refill
    _, second = await _instances()
    assert "Refill" not in await _steps_of(second)


async def test_the_twentieth_lap_refills_and_takes_no_twenty_first(js, monkeypatch):
    """Every lap finds a role dropped out and a role to pull forward (made-up: the end of the lap says a role dropped
    out and the refill puts a role in the queue)."""
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9, **counted()))
    await _packet("a", "ready")
    laps = {"examine": 0, "refill": 0}
    real_examine = apply_go.step_examine

    async def lap_end(owner, data):
        return {"fill": True}

    async def examine(owner, data):
        laps["examine"] += 1
        return await real_examine(owner, data)

    async def refill(owner, data):
        laps["refill"] += 1
        apply_go._runs[owner]["_queue"] = [uuid.uuid4()]  # a role that moved up
        return {"again": True, "round": laps["refill"]}

    monkeypatch.setattr(apply_go, "step_lap", lap_end)
    monkeypatch.setattr(apply_go, "step_examine", examine)
    monkeypatch.setattr(apply_go, "step_refill", refill)
    done = await _go()
    assert laps == {"examine": 20, "refill": 20} and done["done"] is True, "the 20th lap still refills; no 21st follows"
    (instance,) = await _instances()
    steps = await _steps_of(instance)
    assert steps[-4:] == ["Refill", "Open_all", "Hand_over", "Finish"] and steps.count("Refill") == 20


async def test_the_order_comes_from_the_file_not_the_code(js, monkeypatch):
    """A copy of go.bpmn whose first gateway never takes its condition: a role that would have been pulled forward is
    not, though the code's own steps are unchanged."""
    process.load_actions()
    library = process.ProcessLibrary()
    for path in sorted(process.process_dir().glob("*.bpmn")):
        text = path.read_text(encoding="utf-8")
        if path.name == "go.bpmn":
            text = text.replace("lap.fill = true<", "lap.fill = true and lap.fill = false<")
            assert "lap.fill = false" in text
        library.load(text, catalog=process.catalog(), registry=process.registry)
    library.validate()
    engine = process.AppEngine(library, process.registry, catalog=process.catalog(),
                               deferred=frozenset(process.registry.names()))
    monkeypatch.setattr(process, "stepped_engine", lambda: engine)
    opened = await _closed_and_pulled_forward(monkeypatch)
    done = await _go()
    assert opened == [] and done["opened"] == [], "c was not pulled forward: the file said no refill"
    (instance,) = await _instances()
    assert "Refill" not in await _steps_of(instance)


# --- a stop leaves a run's process open: the next start cancels it --------------------------------------------------


async def _leave_open() -> uuid.UUID:
    """A run's process begun and left at its first step, as a stop of the app leaves one."""
    async with db.session_factory()() as session:
        instance = await process.stepped_engine().start(session, process.GO, {"owner": OWNER, "poll": 0, "wait": 0},
                                                        subject=f"jobsearch-go:{OWNER}")
        await session.commit()
        return instance.id


async def _settle() -> None:
    async with db.session_factory()() as session:
        await apply_go.settle_runs(session, OWNER)
        await session.commit()


async def _status(instance_id: uuid.UUID) -> str:
    async with db.session_factory()() as session:
        found = await session.get(ProcInstance, instance_id)
        assert found is not None
        return found.status


async def _keep_row(**state) -> None:
    async with db.session_factory()() as session:
        session.add(GoRun(owner=OWNER, state={**go_status.fresh(), **state}, updated_at=datetime.now(UTC)))
        await session.commit()


async def test_settle_runs_cancels_an_instance_the_stop_left_open(js):
    instance_id = await _leave_open()
    await _keep_row(phase="building", done=False)
    await _settle()
    assert await _status(instance_id) == CANCELLED
    kept = await go_status.stored(OWNER)
    assert kept["phase"] == "stopped" and kept["done"] is True


async def test_settle_runs_cancels_an_open_instance_behind_a_done_row(js):
    instance_id = await _leave_open()
    await _keep_row(phase="done", done=True)  # Finish saved `done`, and the stop came before its step was complete
    await _settle()
    assert await _status(instance_id) == CANCELLED
    assert (await go_status.stored(OWNER))["phase"] == "done", "the finished run's row is left as it was"


async def test_settle_runs_touches_nothing_while_this_programs_run_is_going(js, monkeypatch):
    instance_id = await _leave_open()
    await _keep_row(phase="building", done=False)
    going = asyncio.create_task(asyncio.Event().wait())
    monkeypatch.setitem(apply_go._tasks, OWNER, going)
    try:
        await _settle()
    finally:
        going.cancel()
        await asyncio.gather(going, return_exceptions=True)
    assert await _status(instance_id) != CANCELLED
    assert (await go_status.stored(OWNER))["phase"] == "building"
