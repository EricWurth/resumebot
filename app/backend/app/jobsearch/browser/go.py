"""The Go button on Ready to Launch: the day's roles are prepared first, then opened in one window. Pass 1 takes every
role of the day's list, top of the queue first, and checks it (its mail and its posting); when every role is checked,
the packets of the active roles are asked for together and waited for. Pass 2 then re-reads each prepared role and hands
the owner's browser one launch with every tab, in queue order. No tab of the owner's own browser opens before the last
packet is ready (the owner, 2026-12-01: "yes, go with prepare then open"; "No need to build a packet if it closed. I'd
check first, then use all 5 sessions for launch."; it replaces the one-role-at-a-time order of 2026-11-24, which opened
a window, checked the page and built the packet before it took the next role).

Ready to Launch holds the best N roles. Pressing Go starts a Launch run of its own at once (the owner, 2026-10-22),
outside the pool's queue and any day rule or peak hours, since it is the owner's action. The page shows a progress bar
and asks `progress`. The run's order of work is the process `playbooks/jobsearch/go.bpmn`: its steps are here. For each
role of the day's list, in order (the roles Go opened before come first, then the board's order, `board.ready_line`):

1. **Check** (`step_examine`, `go_checks.Examiner`). The owner's mail for an application already sent (the role moves to
   Applied), then whether the posting is still active: in code first (`go_checks.open_state`), and, when code cannot
   tell, through the page browser, one page load under its job system's turn (`go_checks.browser_verdict`). A posting
   found closed ends its role as Gone Quiet with its reason and leaves Ready to Launch: nothing is built for it and no
   tab is opened for it. A role that fails the checks for another reason (an employer applied to lately, no web
   address) is skipped with the reason on its card. A role that passes joins the run's list of roles to open.
2. **Wait** (`step_wait_packets`). Once the lap's roles are all checked, a role with no finished packet has one asked
   for (`packets.start`, marked Launch's), all of them together, and the run waits until each is done: the Launch rung
   (`session_kinds.hand_out`) hands them to any free session, up to the pool's five, whatever the owner's limit on
   active sessions, while the run prepares. A packet's clock is no-progress: it restarts whenever the packet's step or
   seat changes and does not run while the packet only waits for a free session. `progress` says which roles are being
   written and what each waits for (`building`); a writer that is not picked up, or a session that died, is said in
   `stalled` and `notes`, never left silent. A role whose packet the checks held, or the writer never sent, is left out
   with the reason on its card; the first packet not done in time stops the asking of the roles after it. A role whose
   packet is finished builds nothing.
3. **Open** (`step_open_all`), once, after the last lap. Each prepared role is read again (still Ready to Launch, its
   packet built, the owner's mail again, its posting in code alone: no page browser), a role found applied or closed
   gets no tab, and the rest are handed to the browser the owner chose for Launch (`open_links`: Chrome or Firefox,
   their own, never a window of the app's) in one launch: a new window with every role as a tab in queue order. The app
   cannot close a tab in the owner's browser, so the check comes first. Each opened role stays in Ready to Launch,
   marked opened with the time (`go_opened_at`), and keeps its place in the day's list: it becomes Applied when the
   owner's mail confirms the application (`go_checks.applied_by_mail`) or when the owner marks it.

A later Go takes every Ready role that is not Applied or closed again, and opens it again (the owner, 2026-10-22: a tab
opened earlier may be gone). When a role drops out while the run goes (closed, applied, a packet that could not be
built), the day's list is rebalanced and the roles that moved up are taken by the same run, up to 20 laps, and opened
in the same final launch.

When the chosen browser is not found, the pages open in the default browser and the reply says so; a browser that
cannot be started is said, and those roles are not marked opened (they stay Ready with their packets built, so the next
Go opens them without building again). A run that fails after roles were prepared opens those roles once; a run that is
cancelled or stopped opens nothing. A Go that opens nothing says why, never a silent "done". Each role opens at the
employer's own posting when sourcing found it, else its `apply_url`, else its `url` (`go_checks.link_of`); a role with
neither, or one whose link is not a web address, is skipped and said so. Nothing is clicked or filled in. Only a request
from this machine is served (`go_status.from_this_machine`). The run keeps its own sessions and commits as it goes.

The page reads the run's row (`GoRun`, `go_status.stored`), never this module's memory, so the page program answers
while the engine works. The engine writes the row whenever what the owner sees changes (`save`): when the button is
pressed, when the run begins, as each role is checked or built, when the roles being built, their steps or their
stalls change, when the tabs open, and at the end; nothing is written while nothing changes. If the engine stops
in the middle of a run, the page shows the run as it was left until the engine starts again and closes it as stopped
(`settle_runs`, a step of every start)."""

import asyncio
import copy
import logging
import os
import subprocess
import sys
import time
import uuid
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

from process_engine.engine import Engine
from process_engine.errors import ActionError
from process_engine.models import COMPLETED, OPEN, RUNNING, WAITING, ProcInstance, ProcWait
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import go_notes, process, stages
from app.jobsearch.actors import BY_APP
from app.jobsearch.browser import go_checks, go_status, launch_link
from app.jobsearch.browser.go_install_paths import MAC_APP_FOLDER, MAC_EXECUTABLE, WINDOWS_MAKER_FOLDER
from app.jobsearch.missions import busy
from app.jobsearch.models import GoRun, Opportunity, Packet
from app.jobsearch.pipeline import board, snapshot
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import PacketState
from app.jobsearch.work import engine_calls, hours, stuck
from app.jobsearch.writing import packets, seats
from app.settings import settings
from app.trail import service as trail

log = logging.getLogger(__name__)

#: Seconds between one tab and the next.
PAUSE = 1.0


#: Said in Go's reply when Chrome is not found.
NO_CHROME = "Chrome wasn't found, so the pages opened in your default browser."


def find_chrome() -> str | None:
    """Chrome's executable. On Windows: the standard folders, else the registry's App Paths entry. On macOS: the
    Applications folder, the machine's then the user's own. None elsewhere, and when it is not found."""
    if sys.platform == "darwin":
        inside = Path(MAC_APP_FOLDER) / "Contents" / "MacOS" / MAC_EXECUTABLE
        for root in (Path("/Applications"), Path.home() / "Applications"):
            if (root / inside).is_file():
                return str(root / inside)
        return None
    if sys.platform != "win32":
        return None
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(var)
        if root:
            exe = Path(root) / WINDOWS_MAKER_FOLDER / "Chrome" / "Application" / "chrome.exe"
            if exe.is_file():
                return str(exe)
    try:
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
                    exe = winreg.QueryValue(key, None)
            except OSError:
                continue
            if exe and Path(exe).is_file():
                return str(exe)
    except ImportError:
        pass
    return None


#: The two browsers Launch can open its tabs in (`Settings.launch_browser`; Chrome is the default).
CHROME, FIREFOX = launch_link.CHROME, launch_link.FIREFOX

#: Said in Go's reply when Firefox is chosen and not found.
NO_FIREFOX = "Firefox wasn't found, so the pages opened in your default browser."


def find_firefox() -> str | None:
    """Firefox's executable, found as `find_chrome` finds Chrome's. On Windows: the standard folders, else the
    registry's App Paths entry. On macOS: the Applications folder, the machine's then the user's own. None elsewhere,
    and when it is not found."""
    if sys.platform == "darwin":
        inside = Path("Firefox.app") / "Contents" / "MacOS" / "firefox"
        for root in (Path("/Applications"), Path.home() / "Applications"):
            if (root / inside).is_file():
                return str(root / inside)
        return None
    if sys.platform != "win32":
        return None
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(var)
        if root:
            exe = Path(root) / "Mozilla Firefox" / "firefox.exe"
            if exe.is_file():
                return str(exe)
    try:
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe") as key:
                    exe = winreg.QueryValue(key, None)
            except OSError:
                continue
            if exe and Path(exe).is_file():
                return str(exe)
    except ImportError:
        pass
    return None


def firefox_command(firefox: str, links: list[str], new_window: bool = True) -> list[str]:
    """The first link in a new window (`-new-window`, when `new_window`) and every other as a new tab (`-new-tab`) of
    the window Firefox last used, in order."""
    return [firefox, *(arg for n, link in enumerate(links)
                       for arg in (("-new-window" if new_window and n == 0 else "-new-tab"), link))]


def chrome_command(chrome: str, links: list[str], new_window: bool = True) -> list[str]:
    """With `new_window`, one new window and the links as its tabs in order; without it, the links as new tabs of the
    window Chrome last used. No `--user-data-dir`, so the everyday profile."""
    return [chrome, *(["--new-window"] if new_window else []), *links]


async def open_links(links: list[str], pause: float | None = None, browser: str = CHROME,
                     new_window: bool = True) -> str | None:
    """Open the links in Chrome, or in Firefox when `browser` says so: with `new_window` the first in a new window, and
    every other link (or every link, without it) as a new tab of the browser's last window. When the chosen browser is
    not found, in the default browser, and the note says so, never silently. Returns a note, or None."""
    if not links:
        return None
    firefox = browser == FIREFOX
    exe = await asyncio.to_thread(find_firefox if firefox else find_chrome)
    if exe is not None:
        await asyncio.to_thread(subprocess.Popen, (firefox_command if firefox else chrome_command)(exe, links,
                                                                                                      new_window))
        return None
    gap = PAUSE if pause is None else pause
    for n, link in enumerate(links):
        if n:
            await asyncio.sleep(gap)
        await asyncio.to_thread(webbrowser.open_new if new_window and n == 0 else webbrowser.open_new_tab, link)
    return NO_FIREFOX if firefox else NO_CHROME


#: What Go calls to open the links (tests replace it so no browser starts).
go_launch = open_links


async def _launch_browser(owner: str) -> str:
    """The browser the owner chose for Launch (`Settings.launch_browser`)."""
    async with db.session_factory()() as session:
        return (await profile_store.current(session, owner)).settings.launch_browser


def _entry(role: Opportunity) -> dict:
    return {"id": str(role.id), "title": role.title, "company": role.company}


def _line(why: str) -> str:
    return why[:1].upper() + why[1:]


def _set_note(role: Opportunity, kind: str, why: str, now: datetime) -> bool:
    """Say on the role why Launch passed it over or did not reach it (`go_notes`), with the time, in `go_skip`. A real
    skip reason stands (it is the more exact word), and a note already saying the same keeps its first time. True when
    the role was changed."""
    if role.go_skip and not go_notes.is_note(role.go_skip):
        return False
    if role.go_skip and role.go_skip.startswith(kind) and why in role.go_skip:
        return False
    role.go_skip = go_notes.words(kind, why, hours.when_words(now, now))
    return True


async def _clear_notes(session: AsyncSession, owner: str) -> None:
    """A new run clears the notes the one before left: each is true of that run only."""
    for role in (await session.scalars(select(Opportunity).where(
            Opportunity.owner == owner, Opportunity.status == stages.READY_TO_LAUNCH,
            Opportunity.go_skip.is_not(None)))).all():
        if go_notes.is_note(role.go_skip):
            role.go_skip = None


def _note_left_out(rechecking: list[Opportunity], ungraded: list[Opportunity], now: datetime) -> int:
    """Record why the day's list leaves each of these Ready to Launch roles out (`board.ready_split`)."""
    changed = sum(_set_note(r, go_notes.PASSED, go_notes.RECHECKING, now) for r in rechecking)
    return changed + sum(_set_note(r, go_notes.PASSED, go_notes.UNGRADED, now) for r in ungraded)


def _said(role: Opportunity, why: str) -> bool:
    """Whether the role already says why the day's list leaves it out: a note of that reason, or a real skip."""
    return bool(role.go_skip) and (not go_notes.is_note(role.go_skip) or why in role.go_skip)


#: How often the run looks at the packets it waits for, and the longest it waits (a packet not done by then is skipped,
#: and that is said).
POLL_SECONDS = 3.0
#: The longest Go waits for one packet with no progress (written and read): its clock restarts whenever the packet's
#: step or seat changes and does not run while it only waits for a free session; then it stops, and the roles after it
#: are not built.
MAX_WAIT_SECONDS = 20 * 60.0
#: How long a packet may wait with no session holding it before the page is told the Launch writer is not picking it up.
STALL_SECONDS = 90.0

#: The engine's own working copy of each owner's run, and its task. The page reads neither: it reads the row
#: (`go_status.stored`), which `save` writes from this copy.
_runs: dict[str, dict] = {}
_tasks: dict[str, asyncio.Task] = {}


def progress(owner: str) -> dict:
    """What Go is doing now, or did last: `phase` (checking, opening, building, done), `total` roles of the day's list
    that are to open, `built` of them with a finished packet, `checked` of the `check_total` postings looked at, the
    roles `opened` and `skipped` (with why) and `notes`; while a packet is being built, `current` (the role and `step`,
    what it waits for) and, when no session has taken it or one died, `stalled` (a sentence).
    Idle when Go has not run since the app started."""
    run = _runs.get(owner)
    if run is None:
        return {**go_status.fresh(), "phase": "idle", "done": True}
    return {k: v for k, v in run.items() if not k.startswith("_")}


def running(owner: str) -> bool:
    task = _tasks.get(owner)
    return task is not None and not task.done()


def _spawn(owner: str) -> None:
    """Make Go's task for the owner and keep it in `_tasks`. This is what `engine_calls.start("go", owner)` runs where
    the local door is installed; `start` does not call it itself."""
    if running(owner):  # a second bell for a run that goes starts nothing
        return

    @db.background_work  # the background limits, though the owner's request started it (`db.background`)
    async def run() -> None:
        try:
            await go(owner)
        except Exception as exc:  # the page is told, and the run ends
            log.warning("Go failed", exc_info=True)
            _runs[owner] = {**_runs[owner], "phase": "stopped", "done": True,
                            "notes": [*_runs[owner]["notes"], f"Launch in Browser stopped: {type(exc).__name__}."]}
            await save(owner)

    _tasks[owner] = asyncio.create_task(run())


engine_calls.register("go", _spawn)


async def start(owner: str) -> dict:
    """Start Go in the background unless it is running already; returns what it is doing."""
    if running(owner):
        return progress(owner)
    _runs[owner] = go_status.fresh()
    engine_calls.start("go", owner)
    return progress(owner)


async def _newest_packet(session: AsyncSession, role: Opportunity) -> Packet | None:
    """The role's newest packet, a failed one included; None when it has none."""
    return (await session.scalars(select(Packet).where(Packet.role_id == role.id)
                                  .order_by(Packet.version.desc()).limit(1))).first()


def _built(newest: str | None, role: Opportunity) -> bool:
    """Whether the role's packet passed its checks (a role from the old tracker has the tracker's word,
    `packet_complete`)."""
    if newest is None:
        return role.packet_complete
    return newest == PacketState.READY


async def _ask(session: AsyncSession, owner: str, role: Opportunity) -> str | None:
    """Ask for the role's packet, marked Launch's (the dedicated Launch writer takes it): None when asked, else why it
    cannot be (an employer nobody named, research out of date, no master resume)."""
    try:
        packet = await packets.start(session, owner, role.id, by=BY_APP)
    except packets.SentBack:
        return packets.SENT_BACK_SKIP
    except packets.PacketError as exc:
        return str(exc)
    packets.mark_launched(packet)
    await session.flush()
    return None


#: The longest command line the browser is handed: Windows' own limit is 32,767 characters. Links past it stay Ready.
MAX_COMMAND = 30_000


def _opened(session: AsyncSession, owner: str, state: dict, role: Opportunity, link: str, now: datetime,
            why: str) -> None:
    """Say the role opened: `go_opened_at` is set, on its history and in the run's status."""
    role.go_check, role.go_checked_at, role.go_skip = go_checks.OPEN, now, None
    role.go_opened_at = now
    trail.add(session, owner, event="go_opened", actor="app", who=trail.APP_WHO, link=("opportunity", role.id),
              sentence=f"{role.title} at {role.company} was opened in the browser. It stays in Ready to Launch until "
                       "your mail confirms the application or you mark it Applied.")
    state["opened"].append({**_entry(role), "url": link, "why": why[:1].upper() + why[1:] + "."})


#: What a packet being built waits for, as the page says it (by `seats.claim_state`).
STEPS = {"unclaimed": "waiting for a writer session to start", "dropped": "waiting for a writer session to start",
         "working": "the writer is putting it together"}


def _note(state: dict, text: str) -> None:
    """Add a note to the status once: the same sentence is never listed twice."""
    if text not in state["notes"]:
        state["notes"].append(text)


def _skip(state: dict, role: Opportunity, why: str) -> None:
    role.go_skip = why
    if packets.is_packet_failure_skip(why):  # the day it failed: the next press that day does not ask again
        role.go_checked_at = datetime.now(UTC)
    state["skipped"].append({**_entry(role), "why": why})


#: Every run's record is kept, compact (the owner, 2026-12-01: "yes, add the KPIs"; `owner_actions/launch_kpis.py`;
#: docs/PRD.md path 50.5, G14): no run is trimmed off the row, and a record holds counts, times and a few short reasons.
#: The longest a reason is kept.
REASON_CHARS = 80


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


def new_kpi(pressed_at: str | None = None) -> dict:
    """A run's record of times and counts: when it was pressed, when its checks, its packets and its window were done,
    how many roles it took, found closed at the check, and how its packets ended."""
    return {"pressed_at": pressed_at or _stamp(), "begun_at": None, "checks_done_at": None, "packets_done_at": None,
            "window_opened_at": None, "ended_at": None, "outcome": None, "roles_taken": 0, "closed_at_check": 0,
            "packets_asked": 0, "packets_built": 0, "packets_failed": 0, "packets_timed_out": 0, "roles_opened": 0,
            "closed_reasons": {}}


def _kpi(state: dict) -> dict:
    """The record of the run going (the last of `_kpi`, which holds the runs kept before it)."""
    return state["_kpi"][-1] if state.get("_kpi") else {}


def _count(state: dict, key: str, n: int = 1) -> None:
    if state.get("_kpi"):
        _kpi(state)[key] = _kpi(state).get(key, 0) + n


def _count_closed(state: dict, why: str) -> None:
    """A role found closed at the check: counted, and counted under its reason."""
    _count(state, "closed_at_check")
    if state.get("_kpi"):
        reasons = _kpi(state).setdefault("closed_reasons", {})
        key = why[:REASON_CHARS] or "no reason said"
        reasons[key] = reasons.get(key, 0) + 1


def _mark(state: dict, **fields) -> None:
    if state.get("_kpi"):
        _kpi(state).update(fields)


def _end_kpi(state: dict, outcome: str) -> None:
    """The run ended: said once, with how."""
    if state.get("_kpi") and not _kpi(state).get("ended_at"):
        _mark(state, ended_at=_stamp(), outcome=outcome)


def kept_kpis(kpi: dict | None) -> list[dict]:
    """The runs' records a row holds (`GoRun.kpi`), as a list."""
    runs = (kpi or {}).get("runs")
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


async def save(owner: str) -> None:
    """Keep the run's status in the database (`GoRun`): the row is what the page reads (`go_status.stored`), in
    whichever program serves the page. A status that is the same as the one last kept is not written again, so a run
    that waits takes no turn of the writer while nothing the owner sees changes."""
    run = _runs.get(owner)
    if run is None:
        return
    shown = {k: v for k, v in run.items() if not k.startswith("_")}
    if run.get("_waiting"):  # the roles not yet taken are kept with the status, never shown (`settle_runs`)
        shown["waiting"] = run["_waiting"]
    records = {"runs": run["_kpi"]} if run.get("_kpi") else None  # kept beside the status, never shown with it
    if run.get("_kept") == shown and run.get("_kept_kpi") == records:
        return
    kept = copy.deepcopy(shown)  # the run goes on changing its lists in place: what was kept must not change with them
    kept_records = copy.deepcopy(records)
    async with db.session_factory()() as session:
        row = await session.get(GoRun, owner)
        if row is None:
            session.add(GoRun(owner=owner, state=kept, kpi=kept_records))
        else:
            row.state, row.updated_at = kept, datetime.now(UTC)
            if kept_records is not None:
                row.kpi = kept_records
        await session.commit()
    run["_kept"], run["_kept_kpi"] = kept, kept_records


#: What the page is told of a run that was going when the app stopped.
STOPPED = ("The app stopped while Launch in Browser was running, so nothing was opened. Press it again: what is "
           "checked and built is kept, and what is not goes on.")


async def settle_runs(session: AsyncSession, owner: str) -> None:
    """A step of every start (`loops/startup.py`), in the caller's session, which the caller commits. A run lives in
    the engine's own process, so a row left unfinished was cut short by the stop: it is closed as stopped (`phase`
    stopped, with what it had done), never left "running" for the page to watch. A row in phase `asked` is a run the
    page asked for that nothing began: it is begun, once (the row says `checking` before the run is started). The look
    is on a reader, so a start with nothing to close takes no turn here. A run's process (`playbooks/jobsearch/go.bpmn`)
    that a stop left open is cancelled first, whatever the row says: the run saves `done` before its last step is
    complete. Nothing while this program's own run is going."""
    if running(owner):
        return
    async with db.read_session_factory()() as reader:
        left_open = await _open_instances(reader, owner)
        seen = await reader.get(GoRun, owner)
    for instance_id in left_open:
        await stuck.cancel_instance(session, instance_id, "the app stopped", "Launch in Browser")
    if left_open:
        await session.flush()
    if seen is None or not seen.state or seen.state.get("done", False):
        return
    row = await session.get(GoRun, owner)  # looked at again under the turn, before it is written
    if row is None or not row.state or row.state.get("done", False):
        return
    state = {**go_status.fresh(), **row.state}
    if state["phase"] == "asked":
        _runs[owner] = go_status.fresh()
        row.state, row.updated_at = go_status.fresh(), datetime.now(UTC)
        await session.flush()
        engine_calls.start("go", owner)
        return
    await _note_unreached(session, owner, state)
    state.pop("waiting", None)
    runs = copy.deepcopy(kept_kpis(row.kpi))
    if runs and not runs[-1].get("ended_at"):
        runs[-1].update(ended_at=_stamp(), outcome="stopped")
        row.kpi = {"runs": runs}
    state.update(phase="stopped", done=True, current=None, building=[], stalled=None)
    _note(state, STOPPED)
    row.state, row.updated_at = state, datetime.now(UTC)
    await session.flush()


async def _note_unreached(session: AsyncSession, owner: str, state: dict) -> None:
    """A run cut short by the app stopping: the roles it had not taken (`waiting`, and the one being checked) are said
    not to have been reached, with why, in the caller's session."""
    ids = {i for i in [*state.get("waiting", []), (state.get("current") or {}).get("id")] if i}
    if not ids:
        return
    now = datetime.now(UTC)
    for role in (await session.scalars(select(Opportunity).where(
            Opportunity.owner == owner, Opportunity.status == stages.READY_TO_LAUNCH,
            Opportunity.go_opened_at.is_(None)))).all():
        if str(role.id) in ids:
            _set_note(role, go_notes.NOT_REACHED, go_notes.APP_STOPPED, now)
    await session.flush()


#: What goes wrong with a role's packet, for the supervisor (`supervise`).
DIED_TWICE, FAILED_TWICE, REFUSED = "died_twice", "failed_twice", "refused"


async def supervise(session: AsyncSession, owner: str, role: Opportunity, problem: str,
                    dossier: list[str]) -> str | None:
    """The one place Launch deals with trouble (the owner, 2026-10-22: a supervisor only when something goes wrong, no
    session in the normal path). It is given the one problem with what is known (`dossier`: the checks' findings and the
    run's notes for the role) and either asks the writer again with those notes (returns None) or gives up with a plain
    reason for the owner (returns the reason). It asks again once; a second trouble for the same role is final."""
    packet = await _newest_packet(session, role)
    if packet is not None and packet.status == PacketState.WRITING:  # its session is gone: let it go, ask again
        # its process too: a session handed the old seat would draft the failed packet beside the new one
        await stuck.cancel_instance(session, packet.instance_id, "its writer's session is gone", "Launch in Browser")
        packet.status = PacketState.FAILED
        await session.flush()
    if packet is not None and packet.feedback.startswith(RETRY_WORDS):
        found = dossier[0] if dossier else "the writer did not finish it"
        return f"{packets.PACKET_FAILURE_SKIPS[0]}: {found}. Ask for it from its page, or edit the master resume."
    notes = "; ".join(dossier[:3]) or "the writer's session did not finish"
    try:
        asked = await packets.start(session, owner, role.id, f"{RETRY_WORDS} {notes}", by=BY_APP)
    except (packets.PacketError, packets.SentBack) as exc:
        return f"The packet could not be built again: {exc}"
    packets.mark_launched(asked)
    await session.flush()
    return None


#: What a packet asked for again by the supervisor starts with, so a second trouble is told from a first.
RETRY_WORDS = "Launch asked again after a problem:"
#: The supervisor (tests replace it).
supervisor = supervise


class _Build:
    """One role's packet being built: what the run knows of its writer. A packet no session holds is asked about; a
    session that dies while drafting is counted, and two deaths, two failures, or a packet the checks hold are handed to
    the supervisor, nothing else is."""

    def __init__(self, role_id) -> None:
        self.role_id = role_id
        self.began = time.monotonic()  # the no-progress clock: restarted by any change (`_moved`)
        self.mark: tuple | None = None  # what the packet was at the last look: a change is progress
        self.unheld_since: float | None = None
        self.was_writing = False
        self.said_stall = False
        self.deaths = 0
        self.failures = 0
        self.entry: dict = {}
        self.step = STEPS["unclaimed"]

    async def look(self, state: dict, owner: str, longest: float) -> str | None:
        """One look: None while it waits, else `built`, `skipped` or `timeout`."""
        if await self._only_waiting(state, longest):  # the look every few seconds takes no writer's turn
            return None
        async with db.session_factory()() as session:
            role = await session.get(Opportunity, self.role_id)
            if role is None:
                return "skipped"
            self.entry = _entry(role)
            packet = await _newest_packet(session, role)
            status = packet.status if packet is not None else None
            if _built(status, role):
                state["built"] += 1
                await session.commit()
                return "built"
            trouble = None
            if status == PacketState.FAILED:
                self.failures += 1
                if self.failures == 1:  # a first failure is asked for again by code, no supervisor
                    if (why := await _ask(session, owner, role)) is not None:
                        _skip(state, role, _line(why))
                        await session.commit()
                        return "skipped"
                    self.deaths, self.said_stall, self.was_writing, self.began = 0, False, False, time.monotonic()
                    _note(state, f"{role.title} at {role.company}: the writer did not finish it, so it was asked for "
                          "again.")
                    await session.commit()
                    return None
                trouble = FAILED_TWICE
            elif status == PacketState.HELD:
                trouble = REFUSED
            elif self.deaths >= 2:
                trouble = DIED_TWICE
            if trouble is not None:
                dossier = [f"{c.get('check', 'a check')}: {'; '.join(c.get('problems') or [])}".strip(": ")
                           for c in packets.failures(packet.checks if packet is not None else [])]
                # Only the checks' findings: the run's notes (pulled forward, asked again, a session died) describe
                # the run, not why the packet failed, and must never become the reason the owner reads.
                why = await supervisor(session, owner, role, trouble, dossier)
                if why is None:
                    self.deaths, self.said_stall, self.was_writing, self.began = 0, False, False, time.monotonic()
                    _note(state, f"{role.title} at {role.company}: the packet was asked for again after a problem.")
                    await session.commit()
                    return None
                _skip(state, role, why)
                await session.commit()
                return "skipped"
            if packet is not None and status == PacketState.WRITING:
                claim = await seats.claim_state(session, packet.instance_id)
                busy = await seats.writer_busy(session, owner)
                self._watch(state, role, claim, busy)
                self._moved((status, claim, await _open_seats(session, packet.instance_id)),
                            waiting=claim == "unclaimed" and busy)
            else:
                self._moved((status,), waiting=False)
            await session.commit()
        if time.monotonic() - self.began >= longest:
            async with db.session_factory()() as session:
                if (role := await session.get(Opportunity, self.role_id)) is not None:
                    _skip(state, role, "Its packet wasn't finished in time.")
                await session.commit()
            return "timeout"
        return None

    async def _only_waiting(self, state: dict, longest: float) -> bool:
        """Whether this look only watches a packet still being written (nothing finished, failed or held, no session
        dead twice, the no-progress wait not up), read on a reader: True when it did, with the progress marks kept. A
        look that has anything to write is made on the writer's session."""
        if self.deaths >= 2:
            return False
        async with db.read_session_factory()() as reader:
            role = await reader.get(Opportunity, self.role_id)
            packet = await _newest_packet(reader, role) if role is not None else None
            if role is None or packet is None or packet.status != PacketState.WRITING or _built(packet.status, role):
                return False
            entry = _entry(role)
            claim = await seats.claim_state(reader, packet.instance_id)
            busy = await seats.writer_busy(reader, role.owner)
            mark = (packet.status, claim, await _open_seats(reader, packet.instance_id))
        self.entry = entry
        self._watch(state, role, claim, busy)
        self._moved(mark, waiting=claim == "unclaimed" and busy)
        return time.monotonic() - self.began < longest  # the wait is up: the writer's session says so

    def _moved(self, mark: tuple, *, waiting: bool) -> None:
        """The no-progress clock: it restarts when the packet's status, its claim or its open seat changed since the
        last look, and does not run while the packet only waits its turn for a free session."""
        if waiting or mark != self.mark:
            self.mark, self.began = mark, time.monotonic()

    def _watch(self, state: dict, role: Opportunity, claim: str, busy: bool = False) -> None:
        """Say what the packet waits for; a packet no session holds long enough, or one whose drafting session died, is
        said once on the status. A session died only when it let its step go unanswered (`dropped`): each step of a
        packet is a session of its own, so a next step no session has taken yet (`unclaimed`) is waiting its turn, and
        while a session is writing another packet it is not stalled either."""
        self.step = STEPS[claim]
        now = time.monotonic()
        if claim == "working":
            self.unheld_since, self.said_stall = None, False
            self.was_writing = True
            state["stalled"] = None
            return
        if busy and claim == "unclaimed":  # the writer lane works on another packet: this one waits its turn
            self.unheld_since = None
            return
        self.unheld_since = now if self.unheld_since is None else self.unheld_since
        if claim == "dropped" and not self.said_stall:  # drafting stopped: the session died
            self.said_stall, self.was_writing = True, False
            self.deaths += 1
            why = (f"The session writing the packet for {role.title} at {role.company} stopped before it was done. "
                   "The packet is waiting for the next session to take it.")
            state["stalled"] = why
            _note(state, why)
        elif now - self.unheld_since >= STALL_SECONDS and not self.said_stall:
            self.said_stall = True
            why = (f"No writer session has picked up the packet for {role.title} at {role.company} yet. "
                   "Sessions may all be busy, paused or stopped: check Agents.")
            state["stalled"] = why
            _note(state, why)


async def _open_seats(session: AsyncSession, instance_id) -> tuple:
    """The seats of a packet's process that wait for a session now (a step taken or answered changes them)."""
    if instance_id is None:
        return ()
    return tuple(sorted(str(i) for i in (await session.scalars(select(ProcWait.id).where(
        ProcWait.instance_id == instance_id, ProcWait.status == OPEN, ProcWait.kind == "agent"))).all()))


async def _ask_next(state: dict, owner: str, role_id) -> _Build | None:
    """This role's turn: its packet is asked for (marked Launch's), or an unfinished one is joined and reclaimed from a
    dead session. None when it cannot be asked for (the role is skipped with the reason)."""
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        if role is None:
            return None
        packet = await _newest_packet(session, role)
        if packet is not None and packet.status == PacketState.WRITING:
            packets.mark_launched(packet)  # a mission's, an earlier Go's or a dead session's: a free session takes it
        elif _built(packet.status if packet is not None else None, role):
            pass  # finished meanwhile: the next look counts it
        elif packet is not None and packet.status == PacketState.HELD:
            pass  # refused by the checks: the supervisor is told (`_Build.look`), the packet is not replaced here
        elif (why := await _ask(session, owner, role)) is not None:
            _skip(state, role, _line(why))
            await session.commit()
            return None
        await session.commit()
    return _Build(role_id)




#: The most laps one run makes (each lap after the first is a rebalance after a role dropped out); the run also stops
#: when a lap finds nothing new.
MAX_ROUNDS = 20


def _add_skips(state: dict, entries: list[dict]) -> None:
    """Add skipped roles to the status once each (a role walked again in a later round is not listed twice)."""
    have = {x["id"] for x in state["skipped"]}
    for entry in entries:
        if entry["id"] not in have:
            state["skipped"].append(entry)
            have.add(entry["id"])


async def _say_pulled(state: dict, ids: list, paired: int) -> int:
    """Name each role pulled forward into the day's list, with the skipped or closed role it took the place of (the
    skipped roles not yet paired, in the order they dropped out). Returns how many of the skipped are paired now."""
    async with db.session_factory()() as session:
        for role_id in ids:
            role = await session.get(Opportunity, role_id)
            if role is None:
                continue
            said = f"Pulled forward: {role.title} at {role.company}"
            if paired < len(state["skipped"]):
                lost = state["skipped"][paired]
                said += f", in place of {lost['title']} at {lost['company']}"
                paired += 1
            _note(state, said + ".")
    return paired


def _held() -> bool:
    """Whether the app was started held (`stack.py start --hold`): the engine's schedule is off (the one place it
    knows, `settings.run_schedule`), so no dispatcher takes a turn and no writer lane runs."""
    return not settings.run_schedule


HELD_NOTE = "The app was started held, so no turn of the pipeline is waited for and no writer runs."
HELD_WHY = ("The app was started held, so no writer runs and this packet was not built: start the app normally and "
            "press Launch in Browser again.")


async def _turn(owner: str) -> None:
    """A turn of the pipeline, run by its loop and waited for (`schedule.pipeline_turn`), so Launch sees the day's list
    rebalanced. Launch never runs the turn itself: two turns at once fought over the same rows. A held app has no loop
    to run it: none is asked for or waited on."""
    if _held():
        return
    from app.jobsearch.loops import schedule  # the schedule reads the Go checks, which read this module

    await schedule.pipeline_turn(owner)


def _subject(owner: str) -> str:
    """What a run's process is about (`jobsearch-go:` is not the Agents run list's `jobsearch:`)."""
    return f"jobsearch-go:{owner}"


async def _open_instances(session: AsyncSession, owner: str) -> list[uuid.UUID]:
    return list((await session.scalars(select(ProcInstance.id).where(
        ProcInstance.process_key == process.GO, ProcInstance.subject == _subject(owner),
        ProcInstance.status.in_((RUNNING, WAITING))))).all())


async def _run_step(engine: Engine, instance_id: uuid.UUID) -> bool:
    """Do the step the run's process waits at, in a session of its own, and commit it with the process's move to the
    next step. False when the process has ended (done, failed or cancelled). An action's named error goes to the engine
    as one; any other failure marks the process failed (in a session of its own, so it holds) and is raised."""
    step = None
    try:
        async with db.read_session_factory()() as reader:  # where the process waits: no writer's turn for the look
            where = await engine.where_is(reader, instance_id)
            if where["status"] not in (RUNNING, WAITING):
                return False
            waits = [w for w in where["waiting_for"] if w["kind"] == "deferred"]
            if not waits:
                raise RuntimeError(f"the run waits at '{where['step']}', which no code does")
            step = waits[0]["step"]
            action = engine.registry.get(waits[0]["payload"]["action"])
            instance = await reader.get(ProcInstance, instance_id)
            if action is None or instance is None:
                raise RuntimeError(f"the run's step '{step}' has no action to run")
            data = copy.deepcopy(instance.data or {})
        async def attempt() -> bool:
            async with db.session_factory()() as session:  # the step opens sessions of its own
                try:
                    result = await action.fn(session, instance, copy.deepcopy(data))
                except ActionError as error:
                    await session.rollback()
                    await engine.complete(session, instance_id, step, error=error.code, error_message=error.message)
                else:
                    await engine.complete(session, instance_id, step, result)
                await session.commit()
                return True

        return await busy.retrying(f"the run's step '{step}'", attempt)  # a busy database is waited out (PRD 28.17)
    except Exception as exc:
        if step is not None:
            try:
                async with db.session_factory()() as session:
                    await engine.complete(session, instance_id, step, error="step_failed",
                                          error_message=f"{type(exc).__name__}: {exc}"[:300])
                    await session.commit()
            except Exception:
                log.exception("couldn't mark Launch in Browser's process failed")
        raise


#: What the page is told a role is waiting for while its posting is looked at.
CHECKING = "checking whether the posting is still open"

#: The run's private working state, in `_runs[owner]`: never shown or kept.
_PRIVATE = ("_kpi", "_examiner", "_handing_over", "_opening", "_queue", "_target", "_passed", "_lost", "_failed",
            "_handled", "_paired", "_pulled", "_laps", "_skipped_before", "_ready", "_pending", "_stopped", "_ended",
            "_launched", "_open_began",
            "_waiting")


def _left(state: dict) -> int:
    """How many roles of the day's list are still to be taken: none once the day's places are filled."""
    return len(state["_queue"]) if state["_passed"] < state["_target"] else 0


def _recount(state: dict) -> None:
    """`total`: the roles that passed the checks and were not lost to a skip, and the roles the walk may still reach."""
    ahead = min(max(state["_target"] - state["_passed"], 0), len(state["_queue"]))
    state["total"] = state["_passed"] - state["_lost"] + ahead
    state["_waiting"] = [str(i) for i in state["_queue"]]  # kept with the status: what a stop leaves unreached


async def step_begin(owner: str, data: dict) -> dict:
    """Begin: the run's status starts fresh and is kept at once. The run's private working state (`_`-keys, never
    shown or kept) is `_runs[owner]`: the steps of `playbooks/jobsearch/go.bpmn` read and write it."""
    state = _runs.get(owner) if running(owner) else None
    state = _runs[owner] = state if state is not None else go_status.fresh()
    state.update(go_status.fresh())
    for key in _PRIVATE:
        state.pop(key, None)
    async with db.read_session_factory()() as reader:
        row = await reader.get(GoRun, owner)
    kept = copy.deepcopy(kept_kpis(row.kpi if row is not None else None))
    if not kept or kept[-1].get("begun_at"):  # a run not pressed on the page (a door run): pressed now
        kept.append(new_kpi())
    kept[-1] = {**new_kpi(kept[-1].get("pressed_at")), **kept[-1], "begun_at": _stamp()}
    state["_kpi"] = kept
    await save(owner)
    return {}


async def step_turn(owner: str, data: dict) -> dict:
    """Turn_first: the day's list is rebalanced."""
    await _turn(owner)
    return {}


def _opened_in(line: list[Opportunity], failed: set) -> int:
    """The roles of the day's list that Launch opened before and that have not failed this run: they hold no seat (the
    owner's go on the accuracy plan, 2026-12-12), so the target counts only the roles never opened."""
    return sum(1 for r in line if r.go_opened_at is not None and r.id not in failed)


async def step_check(owner: str, data: dict) -> dict:
    """Check_roles: the day's list, in the order the roles are taken: the roles Go opened before first, then the board's
    order (`board.ready_line`). The owner's mail for an application already sent moves its role to Applied first. No
    role is checked here: each is checked at its own turn (`step_examine`). `left`: the roles waiting."""
    state = _runs[owner]
    async with db.session_factory()() as session:
        await go_checks.applied_by_mail(session, owner)
        line, target, rechecking, ungraded = await board.ready_split(session, owner)
        await _clear_notes(session, owner)
        _note_left_out(rechecking, ungraded, datetime.now(UTC))
        examiner = go_checks.Examiner(owner)
        await examiner.open(session)
        await session.commit()
    state["_examiner"] = examiner  # from here a failed step still closes it
    line = sorted(line, key=lambda r: r.go_opened_at is None)  # roles opened before keep coming first (stable)
    target += _opened_in(line, set())  # a role opened before holds no seat: only the others count against the size
    state.update(_queue=[r.id for r in line], _target=target, _passed=0, _lost=0, _failed=set(), _handled=set(),
                 _paired=0, _pulled=set(), _laps=1, _skipped_before=0, _ready=[], _pending=[], _stopped=False)
    state.update(check_total=min(target, len(line)), checked=0)
    if not line:
        _note(state, "Nothing in Ready to Launch to open: no role is waiting there that is not Applied or closed.")
    _recount(state)
    await save(owner)
    return {"left": _left(state)}


#: What one examine changes in the run's working state: put back when the step raises, so its retry repeats nothing.
_EXAMINED = ("checked", "skipped", "notes", "_kpi", "built", "_passed", "_lost", "_paired", "_ready", "_pending",
             "phase", "current")


async def step_examine(owner: str, data: dict) -> dict:
    """Examine: the next role of the day's list is checked: the owner's mail, then whether its posting is still active
    (`go_checks.Examiner`: in code, and through the page browser when code cannot tell). A role that passes joins the
    list to open (`_ready`) and, when it has no finished packet, the list of packets to ask for (`_pending`: they are
    asked together once the lap's roles are all checked, `step_wait_packets`, so a role that is closed has none). A role
    that is closed, applied, or fails another check is skipped with its reason and the next is taken; a role that needs
    a packet when the app is held is skipped here (no writer runs)."""
    state = _runs[owner]
    if not _left(state):
        return {"left": 0}
    role_id = state["_queue"].pop(0)
    state["_handled"].add(role_id)
    before = copy.deepcopy({k: state.get(k) for k in _EXAMINED})
    try:
        return await _examine_one(owner, state, role_id)
    except BaseException:  # a busy database retries the step: the role is still the next one, nothing counted twice
        state["_queue"].insert(0, role_id)
        state["_handled"].discard(role_id)
        state["_failed"].discard(role_id)
        state.update(before)
        raise


async def _examine_one(owner: str, state: dict, role_id: uuid.UUID) -> dict:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        if role is None or role.status != stages.READY_TO_LAUNCH:
            state["_failed"].add(role_id)
            return {"left": _left(state)}
        state["phase"], state["current"] = "checking", {**_entry(role), "step": CHECKING}
        await db.release(session)
        await save(owner)
        found = await state["_examiner"].examine(session, role)
        state["checked"] = min(state["checked"] + 1, state["check_total"])
        _count(state, "roles_taken")
        if not found.active:
            _count_closed(state, (found.skipped[-1].get("why") or "") if found.skipped else "")
        built, lost = False, None
        if found.active:
            packet = await _newest_packet(session, role)
            built = _built(packet.status if packet is not None else None, role)
            if not built and _held():
                lost = HELD_WHY
                _note(state, HELD_NOTE)
                _skip(state, role, lost)
        await session.commit()
    _add_skips(state, found.skipped)
    for note in found.notes:
        _note(state, note)
    state["current"] = None
    if not found.active:
        state["_failed"].add(role_id)
    else:
        state["_passed"] += 1  # a role the run skips from here on keeps its seat, as a skipped role always has
        state["_lost"] += 1 if lost else 0
    if found.active and not lost:
        if role_id in state["_pulled"]:
            state["_paired"] = await _say_pulled(state, [role_id], state["_paired"])
        state["_ready"].append(role_id)
        if built:
            state["built"] += 1
        else:
            state["_pending"].append(role_id)
    _recount(state)
    await save(owner)
    return {"left": _left(state)}


#: What the wait for packets changes in the run's working state: put back when the step raises, so its retry waits for
#: the same roles (`step_examine` does the same for its own).
_WAITED = (*_EXAMINED, "_stopped", "building", "stalled")


async def step_wait_packets(owner: str, data: dict) -> dict:
    """Wait_packets: every role checked in the lap that has no finished packet has one asked for, all together, and the
    run waits for all of them. A packet that is finished, skipped or not done in the longest wait with no progress
    (`_Build.look`) is settled alone: the others go on. A role whose packet could not be asked for or built is left
    out (said, and it counts as dropped out, so the day's list is refilled); the first packet not done in time stops
    the asking of the roles after it (`_stopped`), and the run opens what is ready."""
    state = _runs[owner]
    examiner = state.get("_examiner")
    if examiner is not None:
        await examiner.idle()  # the checks of the lap are done: nothing of them is held while the packets are written
    _mark(state, checks_done_at=_stamp())
    gap, longest = data["poll"], data["wait"]
    before = copy.deepcopy({k: state.get(k) for k in _WAITED})
    try:
        return await _wait_for_packets(owner, state, gap, longest)
    except BaseException:  # a busy database retries the step: its roles are still to wait for, nothing counted twice
        state.update(before)
        raise


async def _wait_for_packets(owner: str, state: dict, gap: float, longest: float) -> dict:
    pending, state["_pending"] = list(state["_pending"]), []
    builds: dict = {}
    for role_id in pending:
        if (build := await _ask_next(state, owner, role_id)) is None:  # said: its packet could not be asked for
            _count(state, "packets_failed")
            state["_lost"] += 1
            state["_ready"].remove(role_id)
        else:
            builds[role_id] = build
    if builds:
        state["phase"] = "building"
    while builds:
        for role_id, build in list(builds.items()):
            result = await build.look(state, owner, longest)
            if result is None:
                continue
            del builds[role_id]
            _count(state, "packets_asked")
            if result == "built":
                _count(state, "packets_built")
            else:
                _count(state, "packets_failed")
                state["_lost"] += 1
                state["_ready"].remove(role_id)
            if result == "timeout":
                _count(state, "packets_timed_out")
                state["_stopped"] = True
        state["building"] = [{**b.entry, "step": b.step} for b in builds.values() if b.entry]
        state["current"] = state["building"][0] if state["building"] else None
        _recount(state)
        await save(owner)
        if builds:
            await asyncio.sleep(gap)
    state["current"], state["building"], state["stalled"] = None, [], None
    _mark(state, packets_done_at=_stamp())
    _recount(state)
    await save(owner)
    return {}


async def step_lap(owner: str, data: dict) -> dict:
    """Lap_end: the day's list was taken once. `fill`: the writers were not given up on and a role dropped out (was
    skipped or closed) while the run went, so the day's list is rebalanced."""
    state = _runs[owner]
    return {"fill": not state["_stopped"] and len(state["skipped"]) != state["_skipped_before"]}


async def step_refill(owner: str, data: dict) -> dict:
    """Refill: something dropped out, so the day's list is rebalanced at once and the roles that moved up into Ready to
    Launch are taken by the same run (each is checked at its turn, and named when it passes). `again`: there is a role
    not taken yet and a place for it; `round`: the lap just made, counting from 1."""
    state = _runs[owner]
    await _turn(owner)
    async with db.read_session_factory()() as reader:
        line, target, rechecking, ungraded = await board.ready_split(reader, owner)
    if (any(not _said(r, go_notes.RECHECKING) for r in rechecking)
            or any(not _said(r, go_notes.UNGRADED) for r in ungraded)):
        async with db.session_factory()() as session:  # a role newly left out is said; the look above took no turn
            held = {r.id: r for r in (await session.scalars(select(Opportunity).where(
                Opportunity.id.in_([r.id for r in (*rechecking, *ungraded)])))).all()}
            _note_left_out([held[r.id] for r in rechecking if r.id in held],
                           [held[r.id] for r in ungraded if r.id in held], datetime.now(UTC))
            await session.commit()
    line = sorted(line, key=lambda r: r.go_opened_at is None)
    handled, failed = state["_handled"], state["_failed"]
    target += _opened_in(line, failed)
    queue = [r.id for r in line if r.id not in handled]
    state.update(_queue=queue, _target=target, _pulled=set(queue),
                 _passed=sum(1 for r in line if r.id in handled and r.id not in failed))
    again = bool(queue) and state["_passed"] < target
    made = state["_laps"]
    if again:
        state["_laps"] += 1
        state["_skipped_before"] = len(state["skipped"])
        state["check_total"] += min(len(queue), target - state["_passed"])
        _recount(state)
        await save(owner)
    return {"again": again, "round": made}


def _why_ended(state: dict) -> str:
    """Why the run ended with roles still waiting, in a clause for a role's note (`go_notes`)."""
    if state.get("_ended"):
        return go_notes.FAILED_RUN.format(what=state["_ended"])
    if state.get("_passed", 0) >= state.get("_target", 0):
        return go_notes.PLACES_FILLED
    return go_notes.RAN_OUT


async def _note_not_reached(state: dict) -> None:
    """The roles the run never took (the queue's rest) are told why: the day's places were filled, the run failed,
    or its laps ran out. Said on each role (`go_skip`, with the time)."""
    ids = [i for i in state.get("_queue", []) if i not in state.get("_handled", set())]
    if not ids:
        return
    why, now = _why_ended(state), datetime.now(UTC)
    async with db.session_factory()() as session:
        for role in (await session.scalars(select(Opportunity).where(
                Opportunity.id.in_(ids), Opportunity.status == stages.READY_TO_LAUNCH,
                Opportunity.go_opened_at.is_(None)))).all():
            _set_note(role, go_notes.NOT_REACHED, why, now)
        await session.commit()


async def _passed_for_browser(owner: str, ids: list[uuid.UUID]) -> None:
    """Say on each role that its page was not opened because the browser could not be started."""
    async with db.session_factory()() as session:
        now = datetime.now(UTC)
        for role in (await session.scalars(select(Opportunity).where(Opportunity.id.in_(ids)))).all():
            if role.go_opened_at is None:
                _set_note(role, go_notes.PASSED, go_notes.NO_BROWSER, now)
        await session.commit()


def _drop(state: dict, owner: str, role: Opportunity, why: str, *, said: bool = True) -> None:
    """A prepared role that is not to open: said on the status (and on its card, unless it already says why)."""
    if said and not role.go_skip:
        role.go_skip = why
    state["skipped"].append({**_entry(role), "why": why})


async def step_open_all(owner: str, data: dict) -> dict:
    """Open_all: the roles that passed the run are opened in one window of the owner's browser, in queue order. Each
    is read again first (a long run goes by since it was checked): still Ready to Launch, its packet built, the owner's
    mail read again (an application sent meanwhile moves the role to Applied), its posting looked at in code alone, no
    page browser (closed: Gone Quiet with its reason). A role not to open is said and gets no tab. The browser is then
    given every link in one launch, in a new window; when it cannot be started the roles stay Ready, marked nothing,
    their packets built for the next Go. Links past `MAX_COMMAND` characters stay Ready and a note says so. Nothing is
    held in a transaction while the browser is started. A run with nothing prepared opens nothing."""
    state = _runs[owner]
    if state.get("_launched") is None:  # a retry after the window was opened goes straight to marking the roles
        if (links := await _open_prepare(owner, state)) is None:
            return {}
        if not links:
            state["_ready"] = []
            return {}
        browser = await _launch_browser(owner)
        state["_opening"] = True  # a failure from here on never opens a second window (`_hand_over_if_failed`)
        try:
            note = await go_launch([link for _, link in links], browser=browser, new_window=True)
        except OSError as exc:
            _note(state, f"The browser could not be started ({type(exc).__name__}), so nothing was opened.")
            await _passed_for_browser(owner, [r.id for r, _ in links])
            state["_ready"] = []
            await save(owner)
            return {}
        if note:
            _note(state, note)
        _mark(state, window_opened_at=_stamp(), roles_opened=len(links))
        # remembered: a busy retry of the marking repeats no launch, and its list starts from what it was
        state["_launched"] = {"links": [(r.id, link) for r, link in links], "browser": browser,
                              "opened": copy.deepcopy(state["opened"])}
    launched = state["_launched"]
    state["opened"] = copy.deepcopy(launched["opened"])
    async with db.session_factory()() as session:
        stamp = datetime.now(UTC)
        for role_id, link in launched["links"]:
            if (found := await session.get(Opportunity, role_id)) is not None:
                await snapshot.opened(session, owner, found, snapshot.LAUNCH)  # what the matcher said of it (0B)
                _opened(session, owner, state, found, link, stamp,
                        "opened in Firefox" if launched["browser"] == FIREFOX else "opened in the browser")
        await session.commit()
    state["_ready"] = []  # only now: until the marking is kept, a retry still has the roles
    state["_launched"] = None
    await save(owner)
    return {}


async def _open_prepare(owner: str, state: dict) -> list[tuple[Opportunity, str]] | None:
    """Open_all's first part: each ready role is read again and the links to open are returned; None when nothing is
    prepared (and `_ready` is cleared). `_ready` stays until the roles are marked, so a busy retry finds them, and the
    run's lists start from what they were when the step began, so a retry says nothing twice."""
    ready = list(state.get("_ready", []))
    state.setdefault("_open_began", {"skipped": copy.deepcopy(state["skipped"])})
    state["skipped"] = copy.deepcopy(state["_open_began"]["skipped"])
    state["current"], state["building"], state["stalled"] = None, [], None
    if not ready:
        state.pop("_open_began", None)
        await save(owner)
        return None
    state["phase"], state["total"] = "opening", len(ready)
    await save(owner)
    now = datetime.now(UTC)
    async with db.session_factory()() as session:
        await go_checks.applied_by_mail(session, owner)
        held = {r.id: r for r in (await session.scalars(select(Opportunity).where(Opportunity.id.in_(ready)))).all()}
        roles: list[Opportunity] = []
        for role_id in ready:
            role = held.get(role_id)
            if role is None or role.status != stages.READY_TO_LAUNCH:
                if role is not None:
                    state["skipped"].append({**_entry(role), "why": "It is no longer in Ready to Launch."})
                continue
            packet = await _newest_packet(session, role)
            if not _built(packet.status if packet is not None else None, role):
                _drop(state, owner, role, "Its packet isn't finished.")
                continue
            roles.append(role)
        left = await go_checks.recheck(session, owner, roles, now)
        links: list[tuple[Opportunity, str]] = []
        size = 0
        for role in roles:
            if role.id in left:
                state["skipped"].append({**_entry(role), "why": left[role.id]})
                continue
            link = go_checks.link_of(role) or ""
            if size + len(link) + 1 > MAX_COMMAND:
                _note(state, "Too many tabs for one browser launch: the roles past the limit stay in Ready to Launch "
                      "for the next one.")
                _drop(state, owner, role, "Too many tabs for one launch.", said=False)
                continue
            size += len(link) + 1
            links.append((role, link))
        await session.commit()
    state.pop("_open_began", None)
    state["total"] = len(links)
    if not links:
        await save(owner)
    return links


async def step_hand_over(owner: str, data: dict) -> dict:
    """Hand_over: the run's checks end, the tabs are the owner's (the app never navigates, closes or minimizes them),
    then a turn of the pipeline. Said to be begun first, so a failure inside it does not run it twice (`go`'s safety
    net)."""
    state = _runs[owner]
    state["_handing_over"] = True
    examiner = state.pop("_examiner", None)
    state["current"], state["building"] = None, []
    if examiner is not None:
        await examiner.close()
    try:
        await _note_not_reached(state)
    except Exception:  # a note is never worth failing the hand-over for
        log.warning("Launch could not note the roles it did not reach", exc_info=True)
    await save(owner)
    await _turn(owner)
    return {}


async def step_finish(owner: str, data: dict) -> dict:
    """Finish: a run that opened nothing says so, and the run is done."""
    state = _runs[owner]
    if not state["opened"] and not state["skipped"] and not state["notes"]:
        _note(state, "Launch opened nothing and found nothing to say why. Press it again, or check Agents.")
    state["phase"], state["done"] = "done", True
    _end_kpi(state, "done")
    await save(owner)
    return {}


async def _hand_over_if_failed(owner: str, error: BaseException) -> None:
    """The safety net of `go`: a step failed after the checks began. A run that failed with an error opens the roles it
    had prepared, once (never one that was cancelled or stopped, and never again after a failure inside the open call
    itself), then the checks are closed and the closing turn is made (the error that follows is the step's own). Before
    the checks began, as today, nothing is done; once the hand-over has begun, it is not run again."""
    state = _runs.get(owner)
    if state is not None:
        _end_kpi(state, "failed" if isinstance(error, Exception) else "stopped")
    if state is not None and state.get("_examiner") is not None and not state.get("_handing_over"):
        if isinstance(error, Exception) and not state.get("_opening"):
            try:
                await step_open_all(owner, {})
            except Exception:  # the open is a courtesy of the net: the hand-over still follows
                log.warning("Launch could not open the roles it had prepared", exc_info=True)
        await step_hand_over(owner, {})


async def go(owner: str, *, poll: float | None = None, wait: float | None = None) -> dict:
    """Run Go (the module's words) and return what it did, as `progress` says: `opened`, `skipped` and `notes`. `poll`
    and `wait` are the seconds between looks at the packet being built and the longest wait for one. When a role is
    skipped or closed, the day's list is rebalanced at once and the roles that move up into Ready to Launch are taken by
    the same run, until the day's places are filled or Second Impression has nothing left. The order of the steps is
    the process `playbooks/jobsearch/go.bpmn`, run by the engine, one step at a time, each in a session of its own. A
    step that fails ends the run by raising, after the checks were closed."""
    data = {"owner": owner, "poll": POLL_SECONDS if poll is None else poll,
            "wait": MAX_WAIT_SECONDS if wait is None else wait}
    try:
        engine = process.stepped_engine()
        async with db.session_factory()() as session:
            for earlier in await _open_instances(session, owner):
                await stuck.cancel_instance(session, earlier, "a later Go began", "Launch in Browser")
            instance = await engine.start(session, process.GO, data, subject=_subject(owner))
            await session.commit()
            instance_id = instance.id
        while await _run_step(engine, instance_id):
            pass
        async with db.read_session_factory()() as reader:
            ended = await reader.get(ProcInstance, instance_id)
        if ended is None or ended.status != COMPLETED:
            raise RuntimeError("the run's process did not finish")
    except BaseException as exc:
        if (state := _runs.get(owner)) is not None:
            state["_ended"] = type(exc).__name__ if isinstance(exc, Exception) else "the run was stopped"
        await _hand_over_if_failed(owner, exc)
        raise
    return progress(owner)
