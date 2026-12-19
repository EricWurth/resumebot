"""The nightly cost benchmark: what a night's Claude sessions cost at API
prices, by kind of session and per unit of output, from the lanes' Claude Code session transcripts, joined to the
database for the units (roles analysed, packets, postings read, items handed back, gate-fact reads) and for what each
role came to (reached Ready to Apply, or was gated out and at which step).

A night is one calendar day of the owner's (the owner, 2026-11-28: "Just one calendar day?"), midnight to midnight in
their time zone. The sessions that started in a ticked hour of it (`hours.DAY`, the grids of the missions that search)
are the night's. One row is stored for each night
(`js_cost_nights`), because the lanes prune their transcripts after a while; the Agents page shows the last night
and the last seven.

Prices are the API's per million tokens; a session's dollars are Claude Code's own figure for it (the `cost-state`
line a transcript ends with, which includes the side calls WebSearch and WebFetch make), or, for a transcript without
one, the tokens priced here. Each message is priced by its own model (Sonnet or Haiku) and its cache writes by their
lifetime.

Pure parsing is separate from the database: `read_night` reads transcripts, `build` joins them to the database. Services
flush; the route or command that owns the request commits.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jsonsql
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.figures import site_learning
from app.jobsearch.models import (
    BrowserAttempt,
    CheckJob,
    CostNight,
    GapCoachJob,
    GapRun,
    JobPosting,
    MailMessage,
    Opportunity,
    Packet,
    RoleRank,
    RoleTagJob,
    StageMove,
)
from app.jobsearch.profile import prices as price_table
from app.jobsearch.profile import store as profile_store
from app.jobsearch.stages import GATED_OUT, READY_TO_LAUNCH
from app.jobsearch.work import clock, functions, hours, resources
from app.models.work import TrailEvent
from app.timeutil import utc_now

#: The prices the dollar figures are worked out from (dollars per million tokens of each model, and what one web search
#: costs) are the owner's, in the profile's Settings (`prices`, `web_search_usd`; Agent Settings): the functions below
#: take the Settings they are worked out under, `s`.
#: The nights the Agents page lists.
NIGHTS_SHOWN = 7

#: The kinds of session, in the order they are listed, with what each hands on (the unit its cost is divided by).
KINDS = ("analyst", "browser_reader", "writer", "reader", "employer", "titles", "parser", "scout", "pathfinder", "site",
         "site_review", "rank", "mail", "coach", "gaps", "checker", "tags", "other")
UNIT_NAMES = {
    "analyst": "role analysed", "browser_reader": "item handed back", "writer": "packet", "reader": "posting read",
    "employer": "employer researched", "titles": "role read", "pathfinder": "site mapped",
    # A site's learning and the stronger agent's review of it share one unit, so the two rows are comparable.
    "site": "site learned", "site_review": "site learned",
    # The Haiku rank, the mail reader, the coach, Find Gaps, the roles checker and the one-off tagging (50.5, G12).
    "rank": "role ranked", "mail": "message read", "coach": "gap coached", "gaps": "gap run", "checker": "role checked",
    "tags": "role tagged",
}

#: How a seat's first message begins (`writing/seats.py` PROMPT, said again here so the report imports no writer).
SEAT_PROMPT = "Do the task in your instructions with the inputs given there."
#: How the stronger agent's review of a site project begins (`app/scout/scout.mjs`, its prompt).
SITE_REVIEW_PROMPT = "Review one site project"
_ROLE_ID = re.compile(r'"role":\{"id":"([0-9a-f-]{36})"')
_PACKET_ID = re.compile(r'"packet":"([0-9a-f-]{36})"')
_STARTED_BY = re.compile(r"^This run was started by:[^.]*\.\s*")
#: The calls that hand work back (an answer), and what a refusal of one looks like in its reply (door.py's `refusal`).
_ANSWER_TOOL = re.compile(r"report|submit|hand_back|board_found|not_found|propose|answer")
_REFUSED = re.compile(r'^\s*\{\s*"ok"\s*:\s*false')
#: A lane's own log line for a check-in for work that timed out (app/scout/scout.mjs), after its ISO time.
_ASK_TIMED_OUT = re.compile(r"^(\S+) asking for work failed: .*timeout")


#: The mode a parse or title reply was handed: a parse job's `kind`, a title item's `kind` (`role` to tag, `facts`).
_MODE = re.compile(
    r'\\?"kind\\?"\s*:\s*\\?"(rank|resume|profile|structure|recipe|claims|terms|posting|role|facts)\\?"')
_MODE_TOOLS = ("jobs_parse_next", "jobs_titles_next")


def kind_of(first_prompt: str, tools: set[str], modes: set[str] | frozenset[str] = frozenset()) -> str:
    """The kind of a session, from the first thing it was told and the tools it called. `modes` are the modes its
    parse or title replies were handed: a parser session that only ranked is `rank`, a title session that only tagged
    roles is `tags`; a mixed one stays the parser or the titles."""
    body = _STARTED_BY.sub("", first_prompt or "")
    joined = " ".join(tools)
    if "browser_skill" in joined or "Map the owner" in body:
        return "pathfinder"
    if body.startswith("Work the owner's browser items") or "resumebot-browser__browser_next_item" in tools:
        return "browser_reader"
    if body.startswith("Call jobs.analysis"):
        return "analyst"
    # A packet's seat is a single-turn session handed `seats.PROMPT` (the retired `Call jobs.packet` sessions are
    # still read in old transcripts): both are the writer, never "other" (found 2026-12-01).
    if body.startswith("Call jobs.packet") or body.startswith(SEAT_PROMPT):
        return "writer"
    if body.startswith("Call jobs.employer"):
        return "employer"
    if body.startswith("Call jobs.titles_next"):
        return "tags" if "role" in modes and "facts" not in modes else "titles"
    if body.startswith("Call jobs.parse_next"):
        return "rank" if modes == {"rank"} else "parser"
    if body.startswith("Call jobs.match_next"):
        return "checker"
    if body.startswith("Call jobs.gaps"):
        return "gaps"
    if body.startswith("Call jobs.mail"):
        return "mail"
    if body.startswith("Call jobs.coach"):
        return "coach"
    if "find job boa" in body:
        return "scout"
    if body.startswith("Call jobs.profile for your task, then jobs.read"):
        return "reader"
    if body.startswith(SITE_REVIEW_PROMPT):  # the stronger agent's one review of a site project (`oversight`)
        return "site_review"
    if "task_next" in joined or "plan_propose" in joined:
        return "site"
    return "other"


def model_class(model: str | None) -> str:
    """Which price list a model is on: Haiku's, else Sonnet's."""
    return "haiku" if "haiku" in (model or "").lower() else "sonnet"


def message_usd(model: str | None, usage: dict, s) -> float:
    """What one API message cost at the owner's prices (`s`, the profile's Settings), from its usage."""
    p = s.prices[price_table.key_of(model)]
    created = usage.get("cache_creation") or {}
    w1h = created.get("ephemeral_1h_input_tokens") or 0
    w5m = created.get("ephemeral_5m_input_tokens") or 0
    # A message that gives no split is a 5-minute write for what the split does not account for.
    w5m += max((usage.get("cache_creation_input_tokens") or 0) - w1h - w5m, 0)
    total = ((usage.get("input_tokens") or 0) * p.input
             + (usage.get("cache_read_input_tokens") or 0) * p.cache_read
             + w5m * p.write_5m + w1h * p.write_1h + (usage.get("output_tokens") or 0) * p.output)
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    searches = searches if isinstance(searches, int) else len(searches)
    return total / 1e6 + searches * s.web_search_usd


def _when(stamp: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
    except ValueError:
        return None


def read_session(path: Path, s) -> dict | None:
    """One transcript as its totals: kind, start, API calls (messages counted once), tokens, dollars, and the role or
    packet its first tool reply named. None when it holds no start time."""
    seen: dict[str, tuple[str | None, dict]] = {}
    first, start, cost_state = None, None, None
    tools: set[str] = set()
    modes: set[str] = set()
    names: dict[str, str] = {}
    answered = refused = webfetch = 0
    role_id = packet_id = None
    last_at: datetime | None = None
    called: dict[str, datetime | None] = {}  # tool_use id -> when it was asked
    door_s = page_s = 0.0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            start = start or _when(d.get("timestamp"))
            at = _when(d.get("timestamp"))
            last_at = at if at is not None and (last_at is None or at > last_at) else last_at
            kind = d.get("type")
            if kind == "cost-state":
                cost_state = d.get("totalCostUSD")
            message: dict = d["message"] if isinstance(d.get("message"), dict) else {}
            content = message.get("content")
            if kind == "user" and first is None and isinstance(content, str):
                first = content
            if kind == "assistant" and message.get("id"):
                seen[message["id"]] = (message.get("model"), message.get("usage") or {})  # the last copy wins
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use":
                        tools.add(str(block.get("name", "")).replace("mcp__", ""))
                        names[str(block.get("id"))] = str(block.get("name", ""))
                        called[str(block.get("id"))] = at
                        webfetch += block.get("name") == "WebFetch"
                    elif block.get("type") == "tool_result":
                        asked = called.get(str(block.get("tool_use_id")))
                        if asked is not None and at is not None:
                            took = max((at - asked).total_seconds(), 0.0)
                            who = names.get(str(block.get("tool_use_id")), "")
                            if who.startswith("mcp__resumebot-browser"):
                                page_s += took  # a page tool: the page browser at work
                            elif who.startswith("mcp__resumebot"):
                                door_s += took  # a door call: the app answering
                        text = block.get("content")
                        if isinstance(text, list):
                            text = " ".join(str(x.get("text", "")) for x in text if isinstance(x, dict))
                        if isinstance(text, str) and names.get(str(block.get("tool_use_id")), "").endswith(_MODE_TOOLS):
                            modes.update(_MODE.findall(text[:4000]))
                        if _ANSWER_TOOL.search(names.get(str(block.get("tool_use_id")), "")):
                            answered += 1
                            refused += bool(isinstance(text, str) and _REFUSED.match(text))
                        if role_id is not None and packet_id is not None:
                            continue
                        head = text[:4000] if isinstance(text, str) else ""
                        if role_id is None and (m := _ROLE_ID.search(head)):
                            role_id = m.group(1)
                        if packet_id is None and (m := _PACKET_ID.search(head[:300])):
                            packet_id = m.group(1)
    if start is None:
        return None
    tokens = defaultdict(int)
    models: dict[str, int] = defaultdict(int)
    computed = 0.0
    for model, usage in seen.values():
        models[model_class(model)] += 1
        tokens["input"] += usage.get("input_tokens") or 0
        tokens["cache_read"] += usage.get("cache_read_input_tokens") or 0
        tokens["output"] += usage.get("output_tokens") or 0
        created = usage.get("cache_creation") or {}
        w1h = created.get("ephemeral_1h_input_tokens") or 0
        w5m = (created.get("ephemeral_5m_input_tokens") or 0)
        w5m += max((usage.get("cache_creation_input_tokens") or 0) - w1h - w5m, 0)
        tokens["write_1h"] += w1h
        tokens["write_5m"] += w5m
        computed += message_usd(model, usage, s)
    return {
        "id": path.stem, "kind": kind_of(first or "", tools, modes), "start": start, "turns": len(seen),
        "tokens": dict(tokens), "models": dict(models),
        "usd": float(cost_state) if isinstance(cost_state, int | float) else computed,
        "computed_usd": computed, "role_id": role_id, "packet_id": packet_id,
        # 47.6: a session that never handed anything back found nothing to do; a refusal is an answer the app refused.
        "found_nothing": answered == 0, "refused": refused,
        # 2.48.0 (work/resources.py): the session's length from its first and last time, how much of it was the app
        # answering a door call or a page tool, and the WebFetch calls it made
        "seconds": max((last_at - start).total_seconds(), 0.0) if last_at is not None else 0.0,
        "door_s": door_s, "page_s": page_s, "webfetch": webfetch,
    }


def transcript_files(data: Path) -> list[Path]:
    """Every lane's session files: <data>/claude/<lane>/projects/<working folder>/*.jsonl (app/scout/lanes-local.mjs
    makes a Claude folder for each lane there)."""
    return sorted((data / "claude").glob("*/projects/*/*.jsonl"))


def read_night(data: Path, start: datetime, end: datetime, s) -> list[dict]:
    """The sessions that started in [start, end)."""
    out = []
    for path in transcript_files(data):
        try:
            if datetime.fromtimestamp(path.stat().st_mtime, UTC) < start:
                continue  # last written before the window opened: not tonight's
            session = read_session(path, s)
        except OSError:
            continue
        if session and start <= session["start"] < end:
            out.append(session)
    return out


def asks_timed_out(data: Path, start: datetime, end: datetime) -> int:
    """How many check-ins for work timed out in [start, end), from the lanes' own logs (<data>/logs/runs*.log). The
    ask comes before any session, so it belongs to no kind of work."""
    n = 0
    for path in sorted((data / "logs").glob("runs*.log")):
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    m = _ASK_TIMED_OUT.match(line)
                    if m and (at := _when(m.group(1))) and start <= at < end:
                        n += 1
        except OSError:
            continue
    return n


def window(night: date) -> tuple[datetime, datetime]:
    """The calendar day `night` as UTC times: from its midnight to the next (a day the clocks change is 23 or 25 hours
    long)."""
    return hours.day_start(night), hours.day_end(night)


def last_finished_night(s, now: datetime | None = None) -> date:
    """The newest day whose last ticked block has ended (`hours.last_block_end`): today when its last block is over,
    else an earlier one. With no ticked hour in the last few days, yesterday."""
    now = now or utc_now()
    day = hours.day_of(now)
    for back in range(0, 8):
        d = day - timedelta(days=back)
        ends = hours.last_block_end(s, hours.DAY, d)
        if ends is not None and ends <= now:
            return d
    return day - timedelta(days=1)


def _r(x: float) -> float:
    return round(x, 4)


def _kind_totals(sessions: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for s in sessions:
        k = out.setdefault(s["kind"], {
            "sessions": 0, "turns": 0, "input": 0, "cache_write": 0, "cache_write_1h": 0, "cache_read": 0, "output": 0,
            "usd": 0.0, "haiku_turns": 0, "found_nothing": 0, "refused": 0, "up_est_bytes": 0, "down_est_bytes": 0,
            "webfetch_calls": 0, "seconds": 0.0})
        t = s["tokens"]
        k["sessions"] += 1
        k["turns"] += s["turns"]
        k["input"] += t.get("input", 0)
        k["cache_write"] += t.get("write_5m", 0) + t.get("write_1h", 0)
        k["cache_write_1h"] += t.get("write_1h", 0)
        k["cache_read"] += t.get("cache_read", 0)
        k["output"] += t.get("output", 0)
        k["usd"] += s["usd"]
        # an estimate, labelled as one: four bytes a token (input, cache-read and cache-creation up; output down)
        k["up_est_bytes"] += (t.get("input", 0) + t.get("cache_read", 0) + t.get("write_5m", 0)
                              + t.get("write_1h", 0)) * BYTES_PER_TOKEN
        k["down_est_bytes"] += t.get("output", 0) * BYTES_PER_TOKEN
        k["webfetch_calls"] += s.get("webfetch", 0)
        k["seconds"] += s.get("seconds", 0.0)
        k["haiku_turns"] += s["models"].get("haiku", 0)
        k["found_nothing"] += bool(s.get("found_nothing"))
        k["refused"] += s.get("refused", 0)
    for k in out.values():
        k["usd"] = _r(k["usd"])
        k["seconds"] = round(k["seconds"], 1)
    return out


async def _count(session: AsyncSession, query) -> int:
    return int((await session.execute(query)).scalar() or 0)


async def _finished(session: AsyncSession, model, owner: str, start: datetime, end: datetime) -> int:
    """How many jobs of `model` ended done in [start, end)."""
    return await _count(session, select(func.count()).select_from(model).where(
        model.owner == owner, model.state == "done", model.finished_at >= start, model.finished_at < end))


async def _tagged(session: AsyncSession, owner: str, start: datetime, end: datetime) -> int:
    """The roles the one-off tagging gave a target role in [start, end): the `tagged` count of each job that began
    then (a job keeps no time per answer)."""
    rows = (await session.execute(select(RoleTagJob.counts).where(
        RoleTagJob.owner == owner, RoleTagJob.started_at >= start, RoleTagJob.started_at < end))).scalars().all()
    return sum(int((c or {}).get("tagged") or 0) for c in rows)


async def unit_counts(session: AsyncSession, owner: str, start: datetime, end: datetime) -> dict[str, int]:
    """What the night produced, by the unit each kind of session is measured in, from the database."""
    def events(name: str):
        return select(func.count(func.distinct(TrailEvent.link_id))).where(
            TrailEvent.owner == owner, TrailEvent.event == name, TrailEvent.at >= start, TrailEvent.at < end)

    reported = (await session.execute(select(TrailEvent.sentence).where(
        TrailEvent.owner == owner, TrailEvent.event == "scout_reported", TrailEvent.at >= start,
        TrailEvent.at < end))).scalars().all()
    read = sum(int(m.group(1)) for s in reported if (m := re.search(r"reported (\d+)", s or "")))
    # Only what a Claude session handed back: the app's own code-first workers (`browser_pace.is_code`, a session id
    # `code-...`) cost no Claude, so their attempts are in neither browser count.
    by_session = or_(BrowserAttempt.session_id.is_(None), not_(or_(
        BrowserAttempt.session_id == browser_pace.CODE, BrowserAttempt.session_id.like(browser_pace.CODE + "-%"))))
    handed = await _count(session, select(func.count()).select_from(BrowserAttempt).where(
        BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
        BrowserAttempt.outcome != "no_result", BrowserAttempt.kind != "map", by_session))
    mapped = await _count(session, select(func.count()).select_from(BrowserAttempt).where(
        BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
        BrowserAttempt.kind == "map", BrowserAttempt.outcome == "done", by_session))
    # The titles kind reads a role's header lines for the gate facts (`gating/gate_facts.py`) and tags roles with a
    # target role (`work/tagging.py`). Only the reads carry a time of their own (`gate_facts.haiku.answered`, an ISO
    # time in UTC); a tag keeps no time column, so tags are not counted here.
    first, last = start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()
    answered = jsonsql.field(Opportunity.gate_facts, "haiku", "answered")
    titles = await _count(session, select(func.count()).select_from(Opportunity).where(
        Opportunity.owner == owner, answered >= first, answered < last))
    ready = await _count(session, select(func.count(func.distinct(StageMove.role_id))).where(
        StageMove.owner == owner, StageMove.to_status == READY_TO_LAUNCH, StageMove.at >= start, StageMove.at < end))
    units = {
        "analyst": await _count(session, events("analysed")), "writer": await _count(session, events("packet_ready")),
        "reader": read, "browser_reader": handed, "titles": titles, "pathfinder": mapped,
        "employer": await _count(session, events("employer_researched")), "ready": ready,
        "site": await site_learning.learned(session, owner, start, end),
        # The kinds of 50.5 G12: each counted from the rows its work leaves in the window.
        "rank": await _count(session, select(func.count()).select_from(RoleRank).where(
            RoleRank.owner == owner, RoleRank.created_at >= start, RoleRank.created_at < end)),
        # Only the mail the small session decided; what the app's rules settled cost no Claude.
        "mail": await _count(session, select(func.count()).select_from(MailMessage).where(
            MailMessage.owner == owner, MailMessage.decided_by == "model", MailMessage.read_at >= start,
            MailMessage.read_at < end)),
        "coach": await _finished(session, GapCoachJob, owner, start, end),
        "gaps": await _finished(session, GapRun, owner, start, end),
        "checker": await _finished(session, CheckJob, owner, start, end),
        "tags": await _tagged(session, owner, start, end),
    }
    units["site_review"] = units["site"]
    return units


async def build(session: AsyncSession, owner: str, night: date, sessions: list[dict], start: datetime,
                end: datetime, timed_out: int = 0, day: dict[str, Any] | None = None,
                tail: dict[str, Any] | None = None, outside: list[dict] | None = None) -> dict:
    """One night's report: totals, each kind with its cost per unit, and what the roles came to. With the day's
    resource windows (`day`, `resources.read_day`) it also holds `functions` (each function's Claude cost, bandwidth,
    time and write turn), `system` and `head` (the machine and the per-job figures), `outside_ticked` (what ran in no
    ticked hour: Run now, Launch, packets, the backup) and `prev_tail` (`tail`: what ran after the last row).
    `outside` are the sessions that began in no ticked hour: their Claude figures go to `outside_ticked` (2.58.5),
    never to the headline."""
    kinds = _kind_totals(sessions)
    units = await unit_counts(session, owner, start, end)
    for name, k in kinds.items():
        n = units.get(name, 0)
        if name in UNIT_NAMES:
            k["unit"], k["units"] = UNIT_NAMES[name], n
            k["per_unit_usd"] = _r(k["usd"] / n) if n else None
    total = round(sum(k["usd"] for k in kinds.values()), 2)

    # What each role cost: the analyst's session names the role; the writer's names a packet, which names its role.
    packets = {}
    packet_ids = [uuid.UUID(s["packet_id"]) for s in sessions if s["packet_id"]]
    if packet_ids:
        packets = {str(p): str(r) for p, r in (await session.execute(
            select(Packet.id, Packet.role_id).where(Packet.id.in_(packet_ids)))).all()}
    cost_by_role: dict[str, float] = defaultdict(float)
    for s in sessions:
        if s["kind"] == "analyst" and s["role_id"]:
            cost_by_role[s["role_id"]] += s["usd"]
        elif s["kind"] == "writer" and s["packet_id"] in packets:
            cost_by_role[packets[s["packet_id"]]] += s["usd"]
    ids = [uuid.UUID(r) for r in cost_by_role]
    state = {}
    if ids:
        state = {str(i): (st, step, gate) for i, st, step, gate in (await session.execute(
            select(Opportunity.id, Opportunity.status, Opportunity.screened_out_step, Opportunity.screened_out_by)
            .where(Opportunity.id.in_(ids)))).all()}
    ready_ids = {str(r) for (r,) in (await session.execute(select(StageMove.role_id).where(and_(
        StageMove.owner == owner, StageMove.to_status == READY_TO_LAUNCH, StageMove.at >= start,
        StageMove.at < end)))).all()}
    wasted: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0.0])
    for role, usd in cost_by_role.items():
        status, step, gate = state.get(role, (None, None, None))
        if status == GATED_OUT:
            row = wasted[(str(step or "unknown"), str(gate or "unknown"))]
            row[0] += 1
            row[1] += usd
    direct = sum(u for r, u in cost_by_role.items() if r in ready_ids)
    ready = units["ready"]
    gated_usd = sum(v[1] for v in wasted.values())
    report = {
        "night": night.isoformat(), "from": start.isoformat(), "to": end.isoformat(),
        "total": {
            "usd": total, "sessions": len(sessions), "turns": sum(k["turns"] for k in kinds.values()),
            "input": sum(k["input"] for k in kinds.values()),
            "cache_write": sum(k["cache_write"] for k in kinds.values()),
            "cache_read": sum(k["cache_read"] for k in kinds.values()),
            "output": sum(k["output"] for k in kinds.values()),
            "found_nothing": sum(k["found_nothing"] for k in kinds.values()),
            "refused": sum(k["refused"] for k in kinds.values()),
            "asks_timed_out": timed_out,
        },
        "kinds": {k: kinds[k] for k in KINDS if k in kinds} | {k: v for k, v in kinds.items() if k not in KINDS},
        "roles": {
            "analysed": units["analyst"], "ready": ready,
            "usd_per_ready": _r(total / ready) if ready else None,
            "direct_usd_per_ready": _r(direct / len(ready_ids)) if ready_ids else None,
            "gated_usd": _r(gated_usd), "gated_roles": sum(v[0] for v in wasted.values()),
            "gated_by_stage": [
                {"stage": step, "gate": gate, "roles": n, "usd": _r(usd)}
                for (step, gate), (n, usd) in sorted(wasted.items(), key=lambda x: -x[1][1])],
        },
    }
    if day is not None:
        split = await browser_split(session, owner, start, end)
        claude = claude_by_function(sessions, split)
        counts = await function_units(session, owner, start, end, units)
        report["functions"] = functions_report(day, claude, counts)
        claude_gb = sum(c["up"] + c["down"] for c in claude.values()) / 1e9
        jobs = await jobs_added(session, owner, start, end)
        system, head = system_report(day, jobs, claude_gb, total, await earlier_data_gb(session, owner, night))
        report["system"], report["head"] = system, head
        report["outside_ticked"] = functions_report(day, claude_by_function(outside or [], split), {}, "out")
        if tail is not None:
            report["prev_tail"] = tail
    return report


# --- the night by function (2.48.0: bandwidth, time and the machine beside the Claude cost) ------------------------

#: The function each kind of Claude session works for (`work/functions.py`); a `browser_reader` session is split by the
#: kind of item each one handed back (`session_function_shares`).
KIND_FUNCTION = {
    "analyst": functions.ANALYSING, "writer": functions.PACKETS, "reader": functions.READING_SITES,
    "employer": functions.RESEARCHING, "titles": functions.SCREENING_TITLES, "parser": functions.PARSING,
    "scout": functions.FINDING_BOARDS, "rank": functions.PARSING, "mail": functions.MAIL,
    "coach": functions.COACHING, "gaps": functions.PARSING, "checker": functions.PARSING,
    "tags": functions.SCREENING_TITLES, "pathfinder": functions.LEARNING_SITES, "site": functions.LEARNING_SITES,
    "site_review": functions.LEARNING_SITES, "browser_reader": functions.READING_SITES, "other": functions.OTHER,
}
#: The bytes one token is estimated to take on the wire (an estimate, labelled as one: `work/scorecard.py`).
BYTES_PER_TOKEN = 4


def session_function_shares(session: dict, split: dict[str, dict[str, int]]) -> dict[str, float]:
    """How a session's cost is shared among functions: all to its kind's function, or (a browser reader) by the kinds
    of item it handed back."""
    if session["kind"] == "browser_reader":
        handed = split.get(session["id"]) or {}
        total = sum(handed.values())
        if total:
            shares: dict[str, float] = defaultdict(float)
            for item_kind, n in handed.items():
                shares[functions.of_item(item_kind)] += n / total
            return dict(shares)
    return {KIND_FUNCTION.get(session["kind"], functions.OTHER): 1.0}


def claude_by_function(sessions: list[dict], split: dict[str, dict[str, int]]) -> dict[str, dict]:
    """Per function: Claude dollars, sessions, the estimated bytes (up: input, cache-read and cache-creation tokens;
    down: output tokens; four bytes a token), WebFetch calls and the session seconds split into the app's door calls,
    page tools and model and queue gaps."""
    out: dict[str, dict] = defaultdict(lambda: {"usd": 0.0, "sessions": 0.0, "up": 0.0, "down": 0.0, "webfetch": 0.0,
                                                "door_s": 0.0, "page_s": 0.0, "session_s": 0.0})
    for s in sessions:
        t = s["tokens"]
        sent = t.get("input", 0) + t.get("cache_read", 0) + t.get("write_5m", 0) + t.get("write_1h", 0)
        up, down = sent * BYTES_PER_TOKEN, t.get("output", 0) * BYTES_PER_TOKEN
        for function, share in session_function_shares(s, split).items():
            row = out[function]
            row["usd"] += s["usd"] * share
            row["sessions"] += share
            row["up"] += up * share
            row["down"] += down * share
            row["webfetch"] += s.get("webfetch", 0) * share
            row["door_s"] += s.get("door_s", 0.0) * share
            row["page_s"] += s.get("page_s", 0.0) * share
            row["session_s"] += s.get("seconds", 0.0) * share
    return out


def _kb(n: float) -> float:
    return round(n / 1000.0, 1)


def function_block(function: str, mine: dict[str, Any] | None, claude: dict | None, units: int | None) -> dict:
    """One function's figures: Claude dollars and the unit it hands on, bandwidth (bodies only, plain and page browser
    and mail; the Claude channel is an estimate and kept apart), time (worker-seconds and the share the categories
    explain) and the write turn."""
    m = mine or {}
    c = claude or {}
    usd = round(c.get("usd", 0.0), 4)
    w, w_net = m.get("w", 0.0), m.get("w_net", 0.0)
    cats = clock.split(w, m.get("cats", {})) if m else {}
    held, stmt = m.get("t_held", 0.0), m.get("t_stmt", 0.0)
    session_s = c.get("session_s", 0.0)
    hosts = sorted(m.get("hosts", {}).items(), key=lambda kv: -kv[1][0])[:resources.TOP_HOSTS]
    return {
        "usd": usd, "sessions": round(c.get("sessions", 0.0), 2), "units": units, "unit": functions.UNITS.get(function),
        "cents_per_unit": round(100 * usd / units, 3) if units else None,
        "bandwidth": {
            "reqs": int(m.get("reqs", 0)),
            "kb_down": _kb(m.get("down", 0) + m.get("pdown", 0) + m.get("imap_down", 0)),
            "kb_up": _kb(m.get("up", 0) + m.get("pup", 0) + m.get("imap_up", 0)),
            "loads": int(m.get("loads", 0)), "page_kb": _kb(m.get("pdown", 0)), "late": int(m.get("late", 0)),
            "dead_failed_kb": _kb(m.get("dead_failed", 0)), "no_news_kb": _kb(m.get("no_news", 0)),
            "claude_mb_up_est": round(c.get("up", 0.0) / 1e6, 2),
            "claude_mb_down_est": round(c.get("down", 0.0) / 1e6, 2),
            "webfetch_calls": int(round(c.get("webfetch", 0.0))),
            "blank_loads": int(m.get("blank", 0)), "unsized": int(m.get("unsized", 0)),
            "failed_requests": int(m.get("req_failed", 0)),
            "kinds": m.get("kinds", {}), "status": m.get("status", {}), "resource_types": m.get("rtypes", {}),
            "hosts": {h: [int(r), round(kb)] for h, (r, kb) in hosts},
        },
        "seconds": {
            "w": round(w, 1), "w_net": round(w_net, 1), "c": round(m.get("c", 0.0), 1),
            "per_unit": round(w / units, 2) if units and w else None,
            "net_per_unit": round(w_net / units, 2) if units and w else None,
            "explained_pct": round(100 * (w - cats.get("other", 0.0)) / w, 1) if w else None,
            "categories": {k: round(v, 1) for k, v in sorted(cats.items(), key=lambda kv: -kv[1]) if v},
            "claude_session_s": round(session_s, 1),
            "claude_door_s": round(c.get("door_s", 0.0), 1), "claude_page_s": round(c.get("page_s", 0.0), 1),
            "claude_model_queue_s": round(max(session_s - c.get("door_s", 0.0) - c.get("page_s", 0.0), 0.0), 1),
        },
        "turn": {
            "held_s": round(held, 2), "wait_s": round(m.get("t_wait", 0.0), 2),
            "idle_s": round(max(held - stmt, 0.0), 2), "stmt_s": round(stmt, 2), "busy": m.get("busy", {}),
            "turns": int(m.get("t_n", 0)), "max_s": round(m.get("t_max", 0.0), 2),
            "read_hold_s": round(m.get("rt_held", 0.0), 2),
        },
        # not tied to a function: a lane runner is not told which claim it holds, so the runners' CPU and memory are
        # in `system` (per night only), never invented per function
        "claude_cli": {"cpu_s": None, "peak_mb": None},
    }


def _active(block: dict) -> bool:
    b, s, t = block["bandwidth"], block["seconds"], block["turn"]
    return bool(block["usd"] or block["sessions"] or b["reqs"] or b["loads"] or b["kb_down"] or b["kb_up"]
                or s["w"] or s["claude_session_s"] or t["held_s"] or t["wait_s"] or t["busy"])


def functions_report(day: dict[str, Any], claude: dict[str, dict], units: dict[str, int | None],
                     where: str = "in") -> dict[str, dict]:
    """Every function with anything to show, as its block (`function_block`): the windows of `where` (`in`: the ticked
    hours; `out`: the rest) with the Claude figures given (for `out`, those of the sessions that began outside)."""
    out: dict[str, dict] = {}
    for function in functions.FUNCTIONS:
        block = function_block(function, day[where].get(function), claude.get(function),
                               units.get(function) if where == "in" else None)
        if _active(block):
            out[function] = block
    return out


def _root_of(key: str) -> str:
    return key[len("cpu_s_"):]


def system_report(day: dict[str, Any], jobs: int, claude_gb: float, usd: float, history: list[float]
                  ) -> tuple[dict, dict]:
    """(`system`, `head`) of the night: the machine's and the app's own load and the per-job figures, from the ticked
    windows (`day['sys_in']`, the functions' figures) and every hour's bytes (`data_gb`). A per-job figure is None when
    no posting was added; `proj_gb_month` is None before seven days of rows (`history`: the earlier nights' totals)."""
    s_in, s_out = day["sys_in"], day["sys_out"]
    fns = list(day["in"].values())
    turn_held = sum(f.get("t_held", 0.0) for f in fns)
    turn_stmt = sum(f.get("t_stmt", 0.0) for f in fns)
    busy_n = int(sum(sum(f.get("busy", {}).values()) for f in fns))
    top = max(day["in"].items(), key=lambda kv: kv[1].get("t_max", 0.0), default=(None, {}))
    cpu_n = s_in.get("tree_cpu_pct_cnt", 0.0)
    data = sum(f.get(k, 0.0) for part in ("in", "out") for f in day[part].values()
               for k in ("down", "up", "pdown", "pup", "imap_down", "imap_up"))
    data_gb = data / 1e9
    total_gb = data_gb + claude_gb
    last7 = [*history[-6:], total_gb]
    series = day.get("db_series") or {}
    wins = sorted(series)
    roots = {k: v for k, v in s_in.items() if k.startswith("cpu_s_") and isinstance(v, float)}
    cpu_s = sum(roots.values())
    disk = [d["disk_free_gb_min"] for d in (s_in, s_out) if "disk_free_gb_min" in d]
    system = {
        "ram_peak_mb": round(s_in.get("tree_mb_max", 0.0), 1) or None, "ram_peak_at": s_in.get("tree_mb_at"),
        "ram_peak_what": "the app's own process tree",
        "total_ram_mb": round(s_in["total_mb_max"], 1) if s_in.get("total_mb_max") else None,
        "free_ram_min_gb": round(s_in["free_mb_min"] / 1024, 2) if "free_mb_min" in s_in else None,
        "free_ram_min_at": s_in.get("free_mb_at"),
        "outside_ram_peak_mb": round(s_in["mem_outside_mb_max"], 1) if "mem_outside_mb_max" in s_in else None,
        "outside_ram_peak_at": s_in.get("mem_outside_mb_at"),
        "outside_top5": s_in.get("outside_top5"),
        "commit_peak_pct": round(s_in["commit_pct_max"], 1) if "commit_pct_max" in s_in else None,
        "commit_peak_at": s_in.get("commit_pct_at"),
        "cpu_peak_pct": round(s_in.get("tree_cpu_pct_max", 0.0), 1) or None,
        "cpu_peak_at": s_in.get("tree_cpu_pct_at"),
        "cpu_avg_pct": round(s_in["tree_cpu_pct_sum"] / cpu_n, 1) if cpu_n else None,
        "machine_cpu_peak_pct": round(s_in.get("m_cpu_pct_max", 0.0), 1) or None,
        "tree_cpu_s": round(cpu_s, 1),
        "roots": {_root_of(k): {"cpu_s": round(v, 1), "peak_mb": round(s_in.get(f"mb_{_root_of(k)}_max", 0.0), 1),
                                "procs_max": int(s_in.get(f"procs_{_root_of(k)}_max", 0))}
                  for k, v in sorted(roots.items())},
        "turn_held_s": round(turn_held, 1), "turn_wait_s": round(sum(f.get("t_wait", 0.0) for f in fns), 1),
        "turn_max_s": round(top[1].get("t_max", 0.0), 2), "turn_max_fn": top[0],
        "turn_idle_pct": round(100 * max(turn_held - turn_stmt, 0.0) / turn_held, 1) if turn_held else None,
        "busy_n": busy_n,
        "loop_lag_max_s": round(s_in.get("loop_max_s_max", 0.0), 2),
        "loop_stalls": int(s_in.get("loop_b6", 0)),
        "pool_max_out": int(s_in.get("pool_out_max", 0)), "pool_waits": int(s_in.get("pool_wait_n", 0)),
        "db_mb": round(s_in.get("db_mb_max", 0.0), 1) or None,
        "db_growth_mb": round(series[wins[-1]] - series[wins[0]], 1) if len(wins) > 1 else None,
        "wal_peak_mb": round(s_in.get("wal_mb_max", 0.0), 1) or None,
        "disk_free_gb": round(min(disk), 1) if disk else None,
        "restarts": day["restarts"], "down_s_max_hour": None,
        "data_gb": round(data_gb, 3), "data_claude_gb_est": round(claude_gb, 3), "data_total_gb": round(total_gb, 3),
        "proj_gb_month": round(30 * sum(last7) / 7, 1) if len(last7) == 7 else None,
        "proj_worst_day_gb": round(max(last7), 2) if len(last7) == 7 else None,
        "claude_cli": {"cpu_s": round(s_in.get("cpu_s_lanes", 0.0), 1),
                       "peak_mb": round(s_in.get("mb_lanes_max", 0.0), 1)},
        "page_browser": {"cpu_s": round(s_in.get("cpu_s_page_browser", 0.0), 1),
                         "peak_mb": round(s_in.get("mb_page_browser_max", 0.0), 1)},
        "estimate_note": "app-metered bytes are bodies as counted (a floor); the Claude channel is tokens x 4",
    }
    wnet = sum(f.get("w_net", 0.0) for f in fns)
    kb = sum(f.get(k, 0.0) for f in fns for k in ("down", "up", "pdown", "pup", "imap_down", "imap_up")) / 1000
    head = {
        "jobs_added": jobs,
        "cents_per_job": round(100 * usd / jobs, 3) if jobs else None,
        "kb_per_job": round(kb / jobs, 1) if jobs else None,
        "claude_kb_per_job_est": round(claude_gb * 1e6 / jobs, 1) if jobs else None,
        "machine_s_per_job": round(cpu_s / jobs, 2) if jobs else None,
        "work_s_per_job": round(wnet / jobs, 2) if jobs else None,
    }
    return system, head


async def browser_split(session: AsyncSession, owner: str, start: datetime, end: datetime) -> dict[str, dict[str, int]]:
    """For each Claude session that handed browser items back: how many of each kind of item (`BrowserAttempt`)."""
    rows = (await session.execute(
        select(BrowserAttempt.session_id, BrowserAttempt.kind, func.count()).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome != "no_result", BrowserAttempt.session_id.is_not(None)).group_by(
            BrowserAttempt.session_id, BrowserAttempt.kind))).all()
    out: dict[str, dict[str, int]] = defaultdict(dict)
    for sid, kind, n in rows:
        out[str(sid)][str(kind)] = int(n)
    return out


async def function_units(session: AsyncSession, owner: str, start: datetime, end: datetime,
                         units: dict[str, int]) -> dict[str, int | None]:
    """The unit each function hands on, from the database (`unit_counts` and the browser items settled)."""
    rows = (await session.execute(
        select(BrowserAttempt.kind, func.count()).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome != "no_result").group_by(BrowserAttempt.kind))).all()
    by_kind = {str(k): int(n) for k, n in rows}
    pages = sum(by_kind.get(k, 0) for k in ("read", "listing"))
    sites = sum(by_kind.get(k, 0) for k in ("source", "scan", "record")) + units.get("reader", 0)
    return {functions.ANALYSING: units.get("analyst"), functions.PACKETS: units.get("writer"),
            functions.RESEARCHING: units.get("employer"), functions.SCREENING_TITLES: units.get("titles"),
            functions.LEARNING_SITES: units.get("pathfinder"), functions.READING_SITES: sites or None,
            functions.READING_ROLE_PAGES: pages or None}


async def jobs_added(session: AsyncSession, owner: str, start: datetime, end: datetime) -> int:
    """J: the postings first stored in [start, end), screened ones included."""
    return await _count(session, select(func.count()).select_from(JobPosting).where(
        JobPosting.owner == owner, JobPosting.first_seen >= start, JobPosting.first_seen < end))


async def earlier_data_gb(session: AsyncSession, owner: str, night: date) -> list[float]:
    """The `system.data_total_gb` of the nights before `night` (oldest first, at most six), for the month's
    projection."""
    rows = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night < night)
                                  .order_by(CostNight.night.desc()).limit(6))).scalars().all()
    got = [((r.data or {}).get("system") or {}).get("data_total_gb") for r in rows]
    return [float(g) for g in reversed(got) if isinstance(g, int | float)]


async def settings_for(session: AsyncSession, owner: str):
    """The settings in force (the grids the day's ticked hours are read from)."""
    return (await profile_store.current(session, owner)).settings


async def report_night(
    session: AsyncSession, owner: str, night: date, data: Path, *, store: bool = True, final: bool = False,
) -> dict | None:
    """Read the night's transcripts, join them to the database, and store the night's row (replacing the one there;
    `store=False` only reads). `final` marks the report as the day's last word (`note_final`). None, storing nothing,
    when no session started in the window, except the day's last word (`final`) where a row already exists."""
    s = (await profile_store.current(session, owner)).settings
    start, end = window(night)
    sessions = await asyncio.to_thread(read_night, data, start, end, s)
    # the headline is the sessions that began in a ticked hour; the rest are booked to `outside_ticked` (2.58.5)
    outside = [x for x in sessions if not hours.in_ticked(s, hours.DAY, x["start"])]
    sessions = [x for x in sessions if hours.in_ticked(s, hours.DAY, x["start"])]
    if not sessions and not outside and not (final and await _has_row(session, owner, night)):
        return None  # a finished day's last word is still a (zero-session) report where the tunnel meter began a row
    timed_out = await asyncio.to_thread(asks_timed_out, data, start, end)
    # the night log's windows (`work/resources.py`): the ticked hours' go to the headline, the rest to outside_ticked
    day = await asyncio.to_thread(
        resources.read_day, data, start, end, ticked=lambda win: hours.in_ticked(s, hours.DAY, win))
    tail = await previous_tail(session, owner, night, data)
    report = await build(session, owner, night, sessions, start, end, timed_out, day, tail, outside)
    if final:
        report["final"] = True
    if not store:
        return report
    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == night))).scalar()
    if row is None:
        row = CostNight(owner=owner, night=night)
        session.add(row)
    row.total_usd = report["total"]["usd"]
    row.sessions = report["total"]["sessions"]
    kept = (row.data or {}).get("tunnel")  # the tunnel's own bytes are counted by the engine (`fetch/tunnel_meter.py`)
    if kept is not None:
        report["tunnel"] = kept
    row.data = report
    row.computed_at = utc_now()
    await session.flush()
    return report


async def _has_row(session: AsyncSession, owner: str, night: date) -> bool:
    return await session.scalar(
        select(CostNight.id).where(CostNight.owner == owner, CostNight.night == night)) is not None


async def previous_tail(session: AsyncSession, owner: str, night: date, data: Path) -> dict | None:
    """Whatever ran after yesterday's row was built: the windows of the earlier night that begin after its row was
    stored (the day's last block had ended: Run now, Launch, packets, the backup), as function blocks. None when
    there is no earlier row or nothing came after it."""
    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night < night).order_by(
        CostNight.night.desc()).limit(1))).scalar()
    if row is None or row.computed_at is None:
        return None
    first, last = window(row.night)
    after = resources.window_start(max(row.computed_at.astimezone(UTC), first))
    seen = await asyncio.to_thread(resources.read_day, data, after, last, ticked=lambda _win: True)
    blocks = functions_report(seen, {}, {})
    return {"night": row.night.isoformat(), "from": after.isoformat(), "functions": blocks} if blocks else None


async def listing(session: AsyncSession, owner: str, limit: int = NIGHTS_SHOWN) -> list[dict]:
    """The newest nights, newest first."""
    rows = (await session.execute(select(CostNight).where(CostNight.owner == owner).order_by(
        CostNight.night.desc()).limit(limit))).scalars().all()
    return [r.data for r in rows]


def summary(report: dict) -> str:
    """The report in plain lines, for the command line."""
    t, roles = report["total"], report["roles"]
    lines = [f"night {report['night']} ({report['from']} to {report['to']})",
             f"total ${t['usd']:.2f}: {t['sessions']} sessions, {t['turns']} turns; input {t['input']:,}, cache write "
             f"{t['cache_write']:,}, cache read {t['cache_read']:,}, output {t['output']:,} tokens"]
    for name, k in report["kinds"].items():
        per = f"; {k['units']} {k['unit']}, ${k['per_unit_usd']:.3f} each" if k.get("per_unit_usd") is not None else ""
        bad = [f"{k[key]} {what}" for key, what in (("found_nothing", "found nothing"), ("refused", "answers refused"))
               if k.get(key)]
        lines.append(f"  {name}: ${k['usd']:.2f}, {k['sessions']} sessions, {k['turns']} turns{per}"
                     + ("; " + ", ".join(bad) if bad else ""))
    lines.append(f"  asks timed out: {t.get('asks_timed_out', 0)}; sessions that found nothing: "
                 f"{t.get('found_nothing', 0)}; answers refused: {t.get('refused', 0)}")
    ready = f"${roles['usd_per_ready']:.2f}" if roles["usd_per_ready"] is not None else "none reached"
    lines.append(f"roles: {roles['analysed']} analysed, {roles['ready']} reached Ready to Apply (night's cost per "
                 f"ready role: {ready}); ${roles['gated_usd']:.2f} spent on {roles['gated_roles']} roles since "
                 "gated out")
    lines += [f"  gated out at {g['stage']}/{g['gate']}: {g['roles']} roles, ${g['usd']:.2f}"
              for g in roles["gated_by_stage"]]
    return "\n".join(lines)


#: The days (by owner) whose transcripts were read and held no session: not read again every pass.
_EXAMINED: dict[str, date] = {}


def built(row: CostNight | None) -> bool:
    """Whether the day's row holds the report itself (its own keys), not only what the tunnel meter wrote early in the
    day (`fetch/tunnel_meter.py` creates the row holding just 'tunnel')."""
    data = row.data if row is not None else None
    return isinstance(data, dict) and "total" in data and "kinds" in data


async def night_due(session: AsyncSession, owner: str, data: Path | None) -> date | None:
    """The look of `note_night`, read only (it runs on a reader every few minutes): the newest finished day whose
    report is still to be built, or None when its report is built (a row holding only the tunnel's bytes is not
    built), when it was looked at and held no session, when the install keeps no transcripts, or while a Claude
    session is writing."""
    if data is None or not (data / "claude").is_dir():
        return None
    from app.jobsearch.work import night_backup  # it imports this package's neighbours

    # its own clock (PRD 17.11): the day's report reads the transcripts only Claude sessions write, so it is built once
    # none is writing, whatever else the backup waits for; a deferred pass retries next tick, and nothing below marks
    # the day done before then
    if not await night_backup.claude_idle(session, owner, utc_now()):
        return None
    night = last_finished_night(await settings_for(session, owner))
    if _EXAMINED.get(owner) == night:
        return None
    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == night))).scalar()
    if built(row):
        return None
    return night


async def note_night(session: AsyncSession, owner: str, data: Path | None) -> dict | None:
    """After the day's last ticked block: the newest finished day, worked out once. Nothing when its report is built
    (a row holding only the tunnel's bytes is not built), when it was looked at and held no session, or when the
    install keeps no transcripts."""
    night = await night_due(session, owner, data)
    if night is None or data is None:
        return None
    resources.flush()  # the open window's lines are written now, so the reading below holds this process's latest
    report = await report_night(session, owner, night, data)
    if report is None:
        _EXAMINED[owner] = night
    else:
        from app.jobsearch.work import scorecard  # it imports this module

        scorecard.night_digest(report)  # the day's night.fn, night.head and night.sys lines
    return report


_FINALISED: set[tuple[str, date]] = set()


async def note_final(session: AsyncSession, owner: str, night: date, data: Path | None, now: datetime) -> dict | None:
    """The day's report worked out once more at the day's end, once nothing is working, and marked `final`: the first
    one is built as soon as the last block ends, and work that settled after it (the engine's last flush, a read's
    last items) was missing from it (found 2026-12-03: the 12-02 row held $0 against $12.82 spent). Nothing when the
    row is already final, when this process did it (also a day with no session), when something is still working or
    when the install keeps no transcripts. A row that was not built before is logged like `note_night` does."""
    if data is None or not (data / "claude").is_dir() or (owner, night) in _FINALISED:
        return None
    from app.jobsearch.work import night_backup, scorecard  # they import this package's neighbours

    row = (await session.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == night))).scalar()
    if row is not None and (row.data or {}).get("final"):
        _FINALISED.add((owner, night))
        return None
    if not await night_backup.nothing_working(session, owner, now):
        return None
    was_built = built(row)
    resources.flush()  # the open window's lines are written now, so the reading holds this process's latest
    report = await report_night(session, owner, night, data, final=True)
    _FINALISED.add((owner, night))
    if report is not None and not was_built:
        scorecard.night_digest(report)
    return report
