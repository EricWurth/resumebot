"""night.verdict (docs/PRD.md path 50.5; the owner, 2026-12-03, D13): did the night finish without error. One read-only
action with no screen and no setting: eight checks, each yes or no with its evidence, and `clean` when all eight
are yes. It reads what the app already writes (the database, `night.log`, the program logs, the nightly check's own
log) and writes nothing, not even a log. A check whose source is missing is no, with the evidence "not recorded";
the action never raises."""

import asyncio
import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app import settings as app_settings
from app.jobsearch.models import BrowserAttempt, CostNight, MissionRun
from app.jobsearch.owner_actions import board_reads
from app.jobsearch.owner_actions.reads import DEFAULT_DAY_RULE, NightArgs, _when
from app.jobsearch.owner_actions.registry import Ctx, Outcome, register
from app.jobsearch.pool import cost_report
from app.jobsearch.work import hours, night_backup, resources
from app.timeutil import owner_zone, utc_now

NOT_RECORDED = "not recorded"

#: What happens on a good night and is never counted as an error: (name, pattern read against an error's text or a
#: reason's note, case-insensitive).
EXPECTED_NOT_ERRORS: tuple[tuple[str, str], ...] = (
    ("bot checks and their pauses", r"bot[ _-]?check|paused for a day|pause[sd]? the host"),
    ("a 429 rest", r"\b429\b|rate limit|rested"),
    ("robots.txt not read for plain reads", r"robots\.txt"),
    ("boards unread because the time or pace ran out", r"unread|ran out of time|time ran out|pace ran out"),
    ("the page browser's hourly restart", r"page browser.{0,40}restart|hourly restart"),
    ("dispatch.refused", r"dispatch\.refused"),
    ("the scout finding 0 roles", r"found 0 roles|0 roles found|no roles found"),
)
#: The attempt outcomes that are the site's answer, not a fault (a block is the rule's own pause).
EXPECTED_OUTCOMES = frozenset({"blocked", "done", "text", "gone", "no_result"})
#: A browser item settled unreadable for one of these reasons is a defect of ours (a reason's name in its note).
DEFECT_REASONS: tuple[str, ...] = ("entity", "pop-up", "popup", "pace-turn", "pace_turn", "pace turn")
UNREADABLE_OUTCOMES = ("unreadable", "not_found")
#: A mission run that failed with one of these in its summary ended by the owner's time rule, not by a fault.
TIME_RULE_WORDS: tuple[str, ...] = ("time box", "timebox", "time rule", "out of time", "ticked hour", "time ran out")
MAX_SAME_REASON_HOLDS = 3
MAX_TURN_HELD_S = 5.0
MAX_ENGINE_GAP_S = 30.0
MIN_FREE_MB = 1.5 * 1024
BACKUP_WITHIN = timedelta(hours=2)
PROGRAM_LOGS = ("engine.log", "page.log")

_HELD = re.compile(r'browser\.item id=(\S+) .*?outcome=held.*?reason=("[^"]*"|\S+)')
_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\S+) (\S+) (\d+) (\w+) (\S+): (.*)$")


def _expected(text: str) -> str | None:
    for name, pattern in EXPECTED_NOT_ERRORS:
        if re.search(pattern, text, re.IGNORECASE):
            return name
    return None


class _Missing(Exception):
    """A check's source cannot be read: the check is no, "not recorded"."""


def _logs(folder: Path | None, names: tuple[str, ...]) -> list[Path]:
    if folder is None:
        return []
    found: list[Path] = []
    for name in names:
        found += [p for p in sorted((folder / "logs").glob(name + "*")) if p.is_file()]
    return found


def _error_blocks(paths: list[Path], start: datetime, end: datetime) -> list[tuple[str, str, bool]]:
    """(time, text, has a traceback) of each ERROR line of the window, with the lines that follow it."""
    out: list[tuple[str, str, bool]] = []
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        current: list[Any] | None = None
        for line in lines:
            got = _LINE.match(line)
            if got:
                current = None
                try:
                    at = datetime.fromisoformat(got.group(1))
                except ValueError:
                    continue
                if got.group(4) == "ERROR" and start <= at < end:
                    current = [got.group(1), got.group(6), False]
                    out.append(current)  # type: ignore[arg-type]
            elif current is not None:
                current[1] += "\n" + line
                if line.startswith("Traceback"):
                    current[2] = True
    return [(a, b, c) for a, b, c in out]


def _code_holds(paths: list[Path], start: datetime, end: datetime) -> Counter[tuple[str, str]]:
    """How often each (item, reason) was held untried by the code worker in the window: those holds write no attempt
    row, only a `browser.item ... outcome=held` line."""
    counts: Counter[tuple[str, str]] = Counter()
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            got = _HELD.search(line)
            if got is None:
                continue
            try:
                at = datetime.fromisoformat(line.split(" ", 1)[0])
            except ValueError:
                continue
            if start <= at < end:
                counts[(got.group(1), got.group(2).strip('"'))] += 1
    return counts


def _day_log(folder: Path | None, start: datetime, end: datetime, s) -> dict[str, Any]:
    day = resources.read_day(folder, start, end, ticked=lambda win: hours.in_ticked(s, hours.DAY, win))
    if not day["windows"]:
        raise _Missing
    return day


def _check_up(day: dict[str, Any]) -> tuple[bool, Any]:
    return day["restarts"] == 0, {"restarts": day["restarts"], "windows_logged": len(day["windows"])}


def _check_turn_and_gap(day: dict[str, Any]) -> tuple[bool, Any]:
    # the turn.window lines list only ten places (ranked by total held time); a function's own peak is exact for all
    held = max([row[4] for row in day["turn_in"].values()] + [fn.get("t_max", 0.0) for fn in day["in"].values()],
               default=0.0)
    gap = max((day[k].get("loop_max_s_max", 0.0) for k in ("sys_in",)), default=0.0)
    return held <= MAX_TURN_HELD_S and gap <= MAX_ENGINE_GAP_S, {
        "turn_held_max_s": round(held, 2), "engine_gap_max_s": round(gap, 2)}


def _check_memory(day: dict[str, Any], stored_gb: float | None) -> tuple[bool, Any]:
    mins = [day[k]["free_mb_min"] for k in ("sys_in", "sys_out") if "free_mb_min" in day[k]]
    if mins:
        low = min(mins)
    elif stored_gb is not None:
        low = stored_gb * 1024
    else:
        raise _Missing
    return low >= MIN_FREE_MB, {"free_min_gb": round(low / 1024, 2), "needs_at_least_gb": round(MIN_FREE_MB / 1024, 2)}


def _nightly_check(folder: Path | None, day: date) -> tuple[bool, Any]:
    """The 7:30 nightly check's own log for the day after: its exit line (read only)."""
    if folder is None:
        raise _Missing
    path = folder / "logs" / f"nightly-check-{(day + timedelta(days=1)).isoformat()}.md"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise _Missing from None
    exits = [ln.strip() for ln in text.splitlines() if re.search(r"\bexit\b", ln, re.IGNORECASE)]
    if not exits:
        raise _Missing
    code = re.search(r"exit\D{0,12}(-?\d+)", exits[-1], re.IGNORECASE)
    return bool(code and int(code.group(1)) == 0), exits[-1][:200]


def _backup(folder: Path | None, ends: datetime) -> tuple[bool, Any]:
    from app import backups

    if folder is None:
        raise _Missing
    found = backups.files.listed(folder / "backups")
    if not found:
        raise _Missing
    # an update's backup (marked) is the release's rollback, not the engine's nightly one
    made = [datetime.fromtimestamp(p.stat().st_mtime, ends.tzinfo) for p in found
            if not backups.files.is_marked(p.name)]
    if not made:
        return False, {"last_block_ended": _when(ends), "backup_made": None, "newest_backup": None}
    near = [m for m in made if ends <= m <= ends + BACKUP_WITHIN]
    return bool(near), {"last_block_ended": _when(ends), "backup_made": _when(max(near)) if near else None,
                        "newest_backup": _when(max(made))}


async def _build(ctx: Ctx, day: date, start: datetime, end: datetime) -> list[dict[str, Any]]:
    s, owner = ctx.session, ctx.owner
    settings = await cost_report.settings_for(s, owner)
    folder = app_settings.data_dir()
    checks: list[tuple[str, Callable[[], Any]]] = []
    cell: dict[str, Any] = {}

    async def log_day() -> dict[str, Any]:
        if "day" not in cell:
            cell["day"] = await asyncio.to_thread(_day_log, folder, start, end, settings)
        return cell["day"]

    cost = await s.scalar(select(CostNight).where(CostNight.owner == owner, CostNight.night == day))

    async def up():
        return _check_up(await log_day())

    async def sessions():
        failed = [r for r in (await s.execute(select(MissionRun).where(
            MissionRun.owner == owner, MissionRun.started_at >= start, MissionRun.started_at < end,
            MissionRun.outcome == "failed"))).scalars()
            if not any(w in (r.summary or "").lower() for w in TIME_RULE_WORDS)]
        if cost is None or not cost_report.built(cost):
            raise _Missing
        kinds = (cost.data or {}).get("kinds") or {}
        # Two different counts of the cost report: tool calls the app answered "ok": false (a refusal of what a session
        # asked), and sessions that handed nothing back (they found nothing to do). Only the first fails the check.
        refused = sum(int(k.get("refused", 0)) for k in kinds.values() if isinstance(k, dict))
        found_nothing = sum(int(k.get("found_nothing", 0)) for k in kinds.values() if isinstance(k, dict))
        timed_out = await asyncio.to_thread(cost_report.asks_timed_out, folder, start, end) if folder else 0
        return not failed and refused == 0 and timed_out == 0, {
            "runs_failed": [(r.summary or "")[:120] for r in failed], "answers_refused": refused,
            "sessions_found_nothing": found_nothing, "asks_timed_out": timed_out, "sessions": cost.sessions}

    async def errors():
        paths = _logs(folder, PROGRAM_LOGS)
        if not paths:
            raise _Missing
        found = [(a, b) for a, b, tb in await asyncio.to_thread(_error_blocks, paths, start, end)
                 if tb and _expected(b) is None]
        rows = (await s.execute(select(BrowserAttempt.outcome, BrowserAttempt.note).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome.in_(UNREADABLE_OUTCOMES)))).all()
        defects = Counter(next(w for w in DEFECT_REASONS if w in (note or "").lower())
                          for _, note in rows if any(w in (note or "").lower() for w in DEFECT_REASONS)
                          and _expected(note or "") is None)
        return not found and not defects, {
            "errors_with_traceback": len(found), "first": [f"{a} {b.splitlines()[0][:160]}" for a, b in found[:3]],
            "unreadable_for_a_defect": dict(defects), "defect_reasons_counted": list(DEFECT_REASONS)}

    async def holds():
        rows = (await s.execute(select(BrowserAttempt.item_id, BrowserAttempt.outcome, func.count()).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome.not_in(EXPECTED_OUTCOMES)).group_by(
            BrowserAttempt.item_id, BrowserAttempt.outcome))).all()
        over = [{"item": str(i), "reason": o, "times": n} for i, o, n in rows if n > MAX_SAME_REASON_HOLDS]
        logged = await asyncio.to_thread(_code_holds, _logs(folder, ("engine.log",)), start, end)
        over += [{"item": i, "reason": r, "times": n} for (i, r), n in logged.items() if n > MAX_SAME_REASON_HOLDS]
        return not over, {"over_three": over[:10], "limit": MAX_SAME_REASON_HOLDS}

    async def turn_gap():
        return _check_turn_and_gap(await log_day())

    async def housekeeping():
        ends = night_backup.day_ends(settings, day)
        ok_backup, backup = await asyncio.to_thread(_backup, folder, ends)
        nightly_ok, nightly = await asyncio.to_thread(_nightly_check, folder, day)
        built = cost_report.built(cost)
        return ok_backup and built and nightly_ok, {
            "backup": backup, "cost_row_built": built, "nightly_check_exit": nightly}

    async def memory():
        stored = ((cost.data or {}).get("system") or {}).get("free_ram_min_gb") if cost else None
        return _check_memory(await log_day(), stored)

    async def order():
        return await board_reads.order_check(s, owner, day)

    checks = [("up all night", up), ("sessions ok", sessions), ("no uncaught error", errors),
              ("no item held over three times for one reason", holds),
              ("no write turn over 5 s and no engine gap over 30 s", turn_gap),
              ("backup, cost row and nightly check", housekeeping), ("free memory stayed over 1.5 GB", memory),
              ("boards unread longest went first", order)]
    out: list[dict[str, Any]] = []
    day_ends = night_backup.day_ends(settings, day)
    unfinished = (f"{NOT_RECORDED}: day not finished (ends {day_ends.astimezone(owner_zone()).strftime('%H:%M')})"
                  if utc_now() < day_ends else NOT_RECORDED)
    for n, (name, run) in enumerate(checks, 1):
        try:
            ok, evidence = await run()
        except _Missing:
            ok, evidence = False, unfinished
        except Exception as exc:  # a source that cannot be read is a check with a reason, never an error
            ok, evidence = False, f"{NOT_RECORDED}: {type(exc).__name__}: {str(exc)[:120]}"
        out.append({"n": n, "name": name, "ok": bool(ok), "evidence": evidence})
    return out


@register("night.verdict", "Did the night finish without error: eight checks (up all night, sessions ok, no uncaught "
          "error, no item held over three times for one reason, no write turn over 5 s or engine gap over 30 s, "
          "backup and cost row and nightly check, free memory over 1.5 GB, boards unread longest went first), each "
          "yes or no with its evidence, and clean when all eight are yes. A source that is missing is no, "
          "'not recorded'. Reads only. night is a date (default: the last finished night; the answer says the rule and "
          "its window).", NightArgs)
async def night_verdict(ctx: Ctx, args: NightArgs) -> Outcome:
    day = args.night or cost_report.last_finished_night(await cost_report.settings_for(ctx.session, ctx.owner))
    start, end = cost_report.window(day)
    checks = await _build(ctx, day, start, end)
    stated = {"default_day_rule": DEFAULT_DAY_RULE} if args.night is None else {}
    return Outcome({
        "night": day.isoformat(),
        "window": {"from": _when(start), "to": _when(end), "zone": owner_zone().key, "kind": "calendar day"},
        **stated, "clean": all(c["ok"] for c in checks), "checks": checks,
        "expected_not_errors": [name for name, _ in EXPECTED_NOT_ERRORS]})
