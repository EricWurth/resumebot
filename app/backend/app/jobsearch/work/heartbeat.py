"""The engine's hourly heartbeat in the night log (`night.log`, logger `app.night.hb`): one `hb` line for the process
and one line each for five sections, so one night can be read from the log alone.

- `hb`: program, pid, version, `boot=1` on the process's first line, seconds up, handlers running, `db=ok` or
  `db=unread` (the sections that need the database could not be read; the process part is written all the same).
- `hb.reach`: what the last hour reached: reads settled in the page browser by kind, and the sites' counts.
- `hb.data`: postings new in the hour, and the roles by status.
- `hb.cost`: Claude items of the hour by kind and their dollars, and Claude Code's own telemetry for it.
- `hb.bandwidth`: what this process downloaded (plain and page browser), as a total and as a change since the last line
  (`d_*`, left out on a process's first line, which has nothing to compare with), and Claude's estimated bytes.
- `hb.health`: to-dos due and the oldest one's wait, what the dispatcher and the pool did in the hour, what the doors
  refused by cause class, and the handlers that failed.

It also holds the hour's counters the other modules add to (`count`) and the one `say` they write night lines with.
A line is a count, a class or a name: never a secret, a URL, or text of a mail, a resume or a posting. It reads through
the read session and takes no write turn; it never raises (a failing log says nothing). Log only: it changes no stop,
pace or rule, and no screen shows it."""

import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta

from app import night_log

_log = logging.getLogger("app.night.hb")

#: The seconds between two beats. A call sooner than this less a minute (the tick is not exact) writes nothing.
EVERY = 3600.0
#: A test replaces it: the monotonic clock.
CLOCK = time.monotonic


def n(value: float | int) -> str:
    """A number as the text a night line carries (`night_log` keeps a bare number only for its allow-listed keys)."""
    return str(round(value, 4)) if isinstance(value, float) else str(value)


def say(event: str, *, warn: bool = False, **fields: object) -> None:
    """One night line from the work layer (WARNING when `warn`). Numbers are written as text. Never raises."""
    say_with(event, fields, warn=warn)


def say_with(event: str, fields: dict[str, object], *, warn: bool = False) -> None:
    """`say` with the fields as a dict."""
    try:
        shown = {k: (n(v) if isinstance(v, int | float) and not isinstance(v, bool) else v) for k, v in fields.items()}
        text = night_log.line(event, **shown)
        (_log.warning if warn else _log.info)(text)
    except Exception:  # a log that fails says nothing
        return


# --- the hour's counters ---------------------------------------------------------------------------------------------

#: What happened since the last beat, by name (`pool.start.research`, `door.mcp.mismatch`): the beat says them and
#: starts again. Bounded, so a name that varies without end cannot grow it.
_counts: Counter[str] = Counter()
_MAX_NAMES = 200


def count(name: str, by: int = 1) -> None:
    """Add to the hour's count of `name`. Never raises."""
    try:
        if name in _counts or len(_counts) < _MAX_NAMES:
            _counts[name] += by
    except Exception:
        return


def take(prefix: str) -> dict[str, int]:
    """The counts whose names begin with `prefix` (with it cut off), and forget them."""
    keys = [k for k in _counts if k.startswith(prefix)]
    taken = {k[len(prefix):]: _counts[k] for k in keys}
    for key in keys:
        del _counts[key]
    return taken


def packed(counts: dict[str, int], limit: int = 12) -> str:
    """`a:3,b:1` for a line, the biggest first, or `none`."""
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return ",".join(f"{k}:{v}" for k, v in ranked) or "none"


# --- handler failure episodes ----------------------------------------------------------------------------------------


def episode_due(failures: int) -> bool:
    """Whether the `failures`-th failure in a row of one handler is said: the 1st, 2nd, 5th and 10th, then each 25th."""
    return failures in (1, 2, 5, 10) or (failures >= 25 and failures % 25 == 0)


def handler_failed(topic: str, failures: int, error: str) -> None:
    """A handler failed (`failures` in a row for its topic): counted, and said at `episode_due` counts, with the
    exception's class name and never its message."""
    count(f"failed.{topic}")
    if episode_due(failures):
        say("handler.failing", warn=True, topic=topic, failures=failures, error=error)


def handler_recovered(topic: str, failures: int) -> None:
    """A handler that had failed `failures` times in a row succeeded."""
    if failures >= 2:
        say("handler.recovered", topic=topic, failures=failures)


# --- door refusals by cause class ------------------------------------------------------------------------------------


def cause_of_reason(reason: str | None) -> str:
    """The class of a token refusal's reason (`door.refusal_reason`): never the reason's words."""
    text = reason or ""
    if text.startswith("no Authorization"):
        return "no_header"
    if text.startswith("not a bearer"):
        return "not_bearer"
    if text.startswith("token file"):
        return "token_file"
    if text.startswith("token does not match"):
        return "mismatch"
    return "token"


def door_refused(door: str, cause: str) -> None:
    """A call to `door` was refused for a reason of class `cause` (`mismatch`, `domain`, `busy`, `too_large`, `bug`)."""
    count(f"door.{door}.{cause}")


# --- the beat ------------------------------------------------------------------------------------------------------

_state: dict = {"last": None, "began": CLOCK(), "previous": None}


def forget() -> None:
    """Clear the counters and the memory of the last beat (the tests', between cases)."""
    _counts.clear()
    _state.update(last=None, began=CLOCK(), previous=None)


def _floor_hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


async def _sections(session, owner: str, since: datetime, now: datetime, figures: dict,
                    previous: dict | None) -> list[tuple[str, dict]]:
    """The five sections' lines as (event, fields), read on `session`, which is a reader's."""
    from sqlalchemy import func, select

    from app.jobsearch.models import AgentSpend, BrowserAttempt, BrowserItem, JobPosting, Opportunity, Todo
    from app.jobsearch.work import scorecard

    out: list[tuple[str, dict]] = []
    settled = (await session.execute(
        select(BrowserAttempt.kind, func.count()).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= since, BrowserAttempt.at < now,
            BrowserAttempt.outcome != "no_result").group_by(BrowserAttempt.kind))).all()
    domains = int(await session.scalar(
        select(func.count(func.distinct(BrowserItem.domain))).select_from(BrowserAttempt).join(
            BrowserItem, BrowserItem.id == BrowserAttempt.item_id).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= since, BrowserAttempt.at < now,
            BrowserAttempt.outcome != "no_result")) or 0)
    out.append(("hb.reach", {
        "reads": sum(c for _, c in settled), "by_kind": packed({str(k): c for k, c in settled}),
        "sites_browser": domains, "plain_hosts_total": figures.get("plain_hosts", 0),
        "browser_hosts_total": figures.get("browser_hosts", 0)}))

    new = int(await session.scalar(select(func.count()).select_from(JobPosting).where(
        JobPosting.owner == owner, JobPosting.first_seen >= since, JobPosting.first_seen < now)) or 0)
    roles = (await session.execute(select(Opportunity.status, func.count()).where(
        Opportunity.owner == owner).group_by(Opportunity.status))).all()
    out.append(("hb.data", {"postings_new": new, "roles": packed({str(s): c for s, c in roles}, 10)}))

    items = (await session.execute(
        select(AgentSpend.kind, func.count(), func.coalesce(func.sum(AgentSpend.cost_usd), 0.0)).where(
            AgentSpend.owner == owner, AgentSpend.at >= since, AgentSpend.at < now).group_by(AgentSpend.kind))).all()
    api = await scorecard._claude_api(session, owner, _floor_hour(since), now)
    out.append(("hb.cost", {
        "items": sum(c for _, c, _ in items), "by_kind": packed({(k or "unknown"): c for k, c, _ in items}),
        "items_usd": round(sum(float(u) for _, _, u in items), 4), "api_requests": api["requests"],
        "api_usd": api["cost_usd"], "api_in_tokens": api["input_tokens"], "api_out_tokens": api["output_tokens"],
        "api_cache_read_tokens": api["cache_read_tokens"]}))

    bandwidth: dict[str, object] = {
        "plain_req": figures.get("plain_requests", 0), "plain_bytes": figures.get("plain_bytes", 0),
        "page_loads": figures.get("page_loads", 0), "page_bytes": figures.get("page_bytes", 0),
        "claude_est_up": api["est_upload_bytes"], "claude_est_down": api["est_download_bytes"]}
    if previous is not None:  # a process's first line has nothing to compare with
        for key, name in (("plain_requests", "d_plain_req"), ("plain_bytes", "d_plain_bytes"),
                          ("page_loads", "d_page_loads"), ("page_bytes", "d_page_bytes")):
            bandwidth[name] = max(figures.get(key, 0) - previous.get(key, 0), 0)
    out.append(("hb.bandwidth", bandwidth))

    due, oldest = (await session.execute(
        select(func.count(), func.min(Todo.posted_at)).where(Todo.owner == owner, Todo.not_before <= now))).one()
    waited = 0
    if oldest is not None:
        waited = int(max((now - (oldest if oldest.tzinfo else oldest.replace(tzinfo=now.tzinfo))).total_seconds(), 0))
    out.append(("hb.health", {"todos_due": int(due or 0), "oldest_wait": waited}))
    return out


def _hour() -> dict[str, object]:
    """What the other modules counted since the last beat, taken (and begun again)."""
    return {"pool": packed(take("pool.")), "handed": packed(take("handed.")), "dispatch": packed(take("dispatch.")),
            "doors": packed(take("door.")), "failed": packed(take("failed."))}


async def beat(owner: str, now: datetime | None = None) -> bool:
    """Write the hour's lines, unless the last beat was less than an hour ago (the first call of a process always
    writes, with `boot=1`). True when lines were written. Never raises: when the database cannot be read the process
    line says `db=unread` and the sections that need it are left out."""
    try:
        at = CLOCK()
        last = _state["last"]
        if last is not None and at - last < EVERY - 60:
            return False
        _state["last"] = at
        return await _write(owner, now, at, boot=last is None)
    except Exception:
        return False


async def _write(owner: str, now: datetime | None, at: float, *, boot: bool) -> bool:
    from app import db, program
    from app.jobsearch.fetch import traffic
    from app.jobsearch.work.queue import loop
    from app.settings import VERSION
    from app.timeutil import utc_now

    moment = now or utc_now()
    figures = traffic.figures()
    previous = _state["previous"]
    _state["previous"] = {k: figures.get(k, 0) for k in ("plain_requests", "plain_bytes", "page_loads", "page_bytes")}
    sections: list[tuple[str, dict]] | None
    try:
        async with db.read_session_factory()() as reader:
            sections = await _sections(reader, owner, moment - timedelta(seconds=EVERY), moment, figures, previous)
            await reader.commit()
    except Exception:
        sections = None
    head: dict[str, object] = {
        "program": getattr(program, "PROGRAM", None) or "-", "pid": os.getpid(), "version": VERSION,
        "up": int(at - _state["began"]), "handlers": loop.handlers_running(), "db": "ok" if sections else "unread"}
    if boot:
        head["boot"] = 1
    say_with("hb", head)
    hour = {**_hour(), "browser_peak_bytes": figures.get("browser_peak_bytes", 0)}
    for event, fields in sections or []:
        say_with(event, {**fields, **hour} if event == "hb.health" else fields)
    if sections is None:
        say_with("hb.health", hour)
    return True
