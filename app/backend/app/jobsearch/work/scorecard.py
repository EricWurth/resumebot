"""The night's scorecard (the owner, 2026-12-01: "every token should be justified"; "the most amount of work with the
fewest possible amount of resources"): one record for each calendar day of what the day's work came to and what it
cost in resources, so one night can be set beside another. Reads settled by the page browser (by kind), new postings,
sites reached, Claude items by kind, bytes downloaded and the page browser's peak memory.

**Where it comes from.** The reads, postings and Claude items are counted from the database for the day's window
(`pool/cost_report.window`). The bytes, the sites and the peak memory are the engine's own memory counters
(`fetch/traffic.py`: the existing meter, plain reads as the wire sent them and the page browser's answers as it
counted them, so a floor; the memory is the 30-second look the browser already takes). The engine carries the meter's
change into the day's tally every minute (`fetch/day_counts.py`, `work/day_tally.py`), so the figures are the whole
calendar day whatever restarted in it; the card says when counting began (`counters_from`), and the figures are unknown
(null) only when the engine began counting after the day's first work.

**Where it goes.** The minute tick asks (`note_if_due`): when the day's last ticked block has ended (the same moment
the nightly backup uses) and the day has no record, one is stored as an engine fact (`scorecard:<date>`, JSON, no
migration), and one line goes to the log (engine.log). `night.summary` returns it whole. Nothing here changes a stop,
a pace or a rule, and no screen shows it."""

import json
import logging
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import facts
from app.jobsearch.fetch import tunnel_meter
from app.jobsearch.models import AgentSpend, BrowserAttempt, BrowserItem, ClaudeApiRequests, CostNight, JobPosting
from app.jobsearch.pool import cost_report
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import day_tally, heartbeat, night_backup

log = logging.getLogger(__name__)

#: The engine fact that holds the day the last scorecard covered: `day:<the owner's date>`.
COVERED = "scorecard:covered"


def key_of(day: date) -> str:
    return f"scorecard:{day.isoformat()}"


async def measure(session: AsyncSession, owner: str, day: date, *, counters: dict | None = None) -> dict:
    """The day's scorecard: the database's counts for its window, with the day's tally of the engine's counters
    (`work/day_tally.py`, kept across a restart; or `counters` for a test, which carries a process `started`)."""
    start, end = cost_report.window(day)
    settled = (await session.execute(
        select(BrowserAttempt.kind, func.count()).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome != "no_result").group_by(BrowserAttempt.kind))).all()
    domains = int(await session.scalar(
        select(func.count(func.distinct(BrowserItem.domain))).select_from(BrowserAttempt).join(
            BrowserItem, BrowserItem.id == BrowserAttempt.item_id).where(
            BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end,
            BrowserAttempt.outcome != "no_result")) or 0)
    new = int(await session.scalar(select(func.count()).select_from(JobPosting).where(
        JobPosting.owner == owner, JobPosting.first_seen >= start, JobPosting.first_seen < end)) or 0)
    claude = (await session.execute(
        select(AgentSpend.kind, func.count(), func.coalesce(func.sum(AgentSpend.cost_usd), 0.0)).where(
            AgentSpend.owner == owner, AgentSpend.at >= start, AgentSpend.at < end).group_by(AgentSpend.kind))).all()
    if counters is not None:
        c = counters
        began = c.get("started")
        counters_from = began.isoformat() if began is not None else None
    else:
        got = await day_tally.read(session, owner, day)
        c = {**got["sums"], **got["maxes"], **{k: len(v) for k, v in got["sets"].items()}}
        counters_from = got.get("first_at")
        began = datetime.fromisoformat(counters_from) if counters_from else None
        if began is None:
            began = datetime.max.replace(tzinfo=UTC)  # nothing was counted for the day: unknown, not zero
    tunnel = (await session.scalar(select(CostNight.data).where(CostNight.owner == owner, CostNight.night == day)) or {}
              ).get("tunnel")
    # The tally says when the engine began counting the day (`first_at`, kept across restarts): counting that began
    # after the day's first work holds only part of it, and what it did not measure is stored as unknown (None), never
    # as zero.
    first = [t for t in (await session.scalar(select(func.min(BrowserAttempt.at)).where(
        BrowserAttempt.owner == owner, BrowserAttempt.at >= start, BrowserAttempt.at < end)),
        await session.scalar(select(func.min(JobPosting.first_seen)).where(
            JobPosting.owner == owner, JobPosting.first_seen >= start, JobPosting.first_seen < end)),
        await session.scalar(select(func.min(AgentSpend.at)).where(
            AgentSpend.owner == owner, AgentSpend.at >= start, AgentSpend.at < end))) if t is not None]
    measured = not (began is not None and first and began > _aware(min(first)))

    def count(name: str) -> int | None:
        return c.get(name, 0) if measured else None

    def total() -> int | None:
        return c.get("plain_bytes", 0) + c.get("page_bytes", 0) if measured else None

    return {
        "night": day.isoformat(),
        "reads_settled": {"total": sum(n for _, n in settled), "by_kind": {k: n for k, n in sorted(settled)}},
        "postings_new": new,
        "sites_reached": {"page_browser": domains, "plain_hosts": count("plain_hosts"),
                          "browser_hosts": count("browser_hosts")},
        "claude_items": {"total": sum(n for _, n, _ in claude),
                         "by_kind": {(k or "unknown"): n for k, n, _ in sorted(claude, key=lambda r: r[0] or "")},
                         "usd": round(sum(float(u) for _, _, u in claude), 4)},
        "claude_api": await _claude_api(session, owner, start, end),
        "downloaded": {"plain_requests": count("plain_requests"), "plain_bytes": count("plain_bytes"),
                       "page_loads": count("page_loads"), "page_bytes": count("page_bytes"),
                       "total_bytes": total()},
        "browser_peak_bytes": (c.get("browser_peak_bytes", 0) or None) if measured else None,
        "tunnel": tunnel,
        "counters_measured": measured,
        "counters_from": counters_from,
    }


#: The bytes one token is guessed to take on the wire.
BYTES_PER_TOKEN = 4


def estimate_bytes(
    *, input_tokens: int, cache_read_tokens: int, cache_creation_tokens: int, output_tokens: int,
) -> tuple[int, int]:
    """An estimate, not a measurement, of what Claude's requests sent and received: upload is the input, cache-read and
    cache-creation tokens, download the output tokens, each at four bytes a token (the owner, 2026-12-01, the bandwidth
    question). Claude Code's telemetry counts tokens, not bytes on the wire."""
    sent = input_tokens + cache_read_tokens + cache_creation_tokens
    return sent * BYTES_PER_TOKEN, output_tokens * BYTES_PER_TOKEN


async def _claude_api(session: AsyncSession, owner: str, start: datetime, end: datetime) -> dict:
    """Claude Code's own telemetry for the window (`pool/claude_otel.py`): requests, tokens and cost in all, by kind and
    by lane, with the estimated bytes."""
    rows = (await session.execute(
        select(ClaudeApiRequests.kind, ClaudeApiRequests.lane, func.sum(ClaudeApiRequests.requests),
               func.sum(ClaudeApiRequests.input_tokens), func.sum(ClaudeApiRequests.output_tokens),
               func.sum(ClaudeApiRequests.cache_read_tokens), func.sum(ClaudeApiRequests.cache_creation_tokens),
               func.sum(ClaudeApiRequests.cost_usd)).where(
            ClaudeApiRequests.owner == owner, ClaudeApiRequests.hour >= start, ClaudeApiRequests.hour < end).group_by(
            ClaudeApiRequests.kind, ClaudeApiRequests.lane))).all()
    counts = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
    total = dict.fromkeys(counts, 0)
    usd = 0.0
    by_kind: dict[str, dict] = {}
    by_lane: dict[str, int] = {}
    for kind, lane, *figures, cost in sorted(rows, key=lambda r: (r[0], r[1])):
        got = {n: int(v or 0) for n, v in zip(counts, figures, strict=True)}
        into = by_kind.setdefault(kind, {**dict.fromkeys(counts, 0), "cost_usd": 0.0})
        for n in counts:
            into[n] += got[n]
            total[n] += got[n]
        into["cost_usd"] += float(cost or 0)
        usd += float(cost or 0)
        by_lane[str(lane)] = by_lane.get(str(lane), 0) + got["requests"]
    for figures in by_kind.values():
        figures["cost_usd"] = round(figures["cost_usd"], 4)
    up, down = estimate_bytes(
        input_tokens=total["input_tokens"], cache_read_tokens=total["cache_read_tokens"],
        cache_creation_tokens=total["cache_creation_tokens"], output_tokens=total["output_tokens"])
    return {**total, "cost_usd": round(usd, 4), "by_kind": by_kind, "by_lane": by_lane, "est_upload_bytes": up,
            "est_download_bytes": down, "estimate": True}


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def line(card: dict) -> str:
    """The scorecard as the one line the log carries."""
    items = card["claude_items"]
    peak = card.get("browser_peak_bytes")
    tunnel = card.get("tunnel")
    tunnel_said = f"tunnel {tunnel['total_gb']:.2f} GB" if tunnel else "tunnel unknown"
    kinds = ", ".join(f"{k} {n}" for k, n in items["by_kind"].items()) or "none"
    reads = ", ".join(f"{k} {n}" for k, n in card["reads_settled"]["by_kind"].items()) or "none"
    sites = card["sites_reached"]
    plain_hosts = "unknown" if sites["plain_hosts"] is None else sites["plain_hosts"]
    bytes_ = card["downloaded"]["total_bytes"]
    total = "unknown" if bytes_ is None else f"{bytes_:,} bytes"
    return (f"night scorecard {card['night']}: {card['reads_settled']['total']} reads settled ({reads}); "
            f"{card['postings_new']} new postings; sites reached {sites['page_browser']} by the page browser, "
            f"{plain_hosts} plain; claude items {items['total']} ({kinds}), ${items['usd']:.2f}; "
            f"downloaded {total}; browser peak "
            f"{'%.2f GB' % (peak / 1024 ** 3) if peak else 'unknown'}; "
            f"{tunnel_said}")


def digest(card: dict) -> None:
    """The scorecard as one night-log line (`day.digest`) beside the engine log's sentence: the same figures as
    key=value, where a figure the engine's counters did not measure (a restart) is `unknown`, never a zero.
    Never raises."""
    try:
        def known(value: object) -> object:
            return "unknown" if value is None else value

        items, api, got = card["claude_items"], card.get("claude_api") or {}, card["downloaded"]
        sites = card["sites_reached"]
        heartbeat.say(
            "day.digest", night=card["night"], reads=card["reads_settled"]["total"],
            reads_by_kind=heartbeat.packed(card["reads_settled"]["by_kind"]), postings_new=card["postings_new"],
            sites_browser=sites["page_browser"], plain_hosts=known(sites["plain_hosts"]),
            browser_hosts=known(sites["browser_hosts"]), claude_items=items["total"],
            claude_by_kind=heartbeat.packed(items["by_kind"]), claude_usd=items["usd"],
            api_requests=api.get("requests", 0), api_usd=api.get("cost_usd", 0.0),
            api_in_tokens=api.get("input_tokens", 0), api_out_tokens=api.get("output_tokens", 0),
            plain_requests=known(got["plain_requests"]), plain_bytes=known(got["plain_bytes"]),
            page_loads=known(got["page_loads"]), page_bytes=known(got["page_bytes"]),
            total_bytes=known(got["total_bytes"]), browser_peak_bytes=known(card.get("browser_peak_bytes")),
            measured=bool(card.get("counters_measured")))
    except Exception:  # a log that fails says nothing
        return


def _peak_facts(system: dict) -> dict[str, str]:
    """The three RAM facts of the night.sys line, each with the clock time of its own window: the app's own process
    tree, the machine's free minimum and what the machine uses outside the app (never mixed into one incident)."""
    def at(stamp: object) -> str:
        text = str(stamp or "")
        return f"_at_{text[11:16]}" if len(text) >= 16 and text[10] == "T" else ""

    out: dict[str, str] = {}
    if system.get("ram_peak_mb") is not None:
        out["app_tree_peak"] = f"{system['ram_peak_mb'] / 1024:.1f}GB{at(system.get('ram_peak_at'))}"
    if system.get("free_ram_min_gb") is not None:
        out["machine_free_min"] = f"{system['free_ram_min_gb']:.2f}GB{at(system.get('free_ram_min_at'))}"
    if system.get("outside_ram_peak_mb") is not None:
        out["outside_app_peak"] = f"{system['outside_ram_peak_mb'] / 1024:.1f}GB{at(system.get('outside_ram_peak_at'))}"
    if system.get("outside_top5"):
        out["outside_top5"] = str(system["outside_top5"])
    return out


def night_digest(report: dict) -> None:
    """The day's resource lines in the night log, after the scorecard's sentence (`line`): one `night.fn` for each
    function (the cost row's `functions`: dollars, the unit and the cents for one, the kilobytes, the time without the
    owner's pace, the write turn and how much of it was idle, Busy refusals), one `night.head` (the per-job figures)
    and one `night.sys` (the machine and the app's own load). A figure the day does not have is `none`. Never raises."""
    try:
        def shown(value: object) -> object:
            return "none" if value is None else value

        night = report.get("night")
        for function, f in (report.get("functions") or {}).items():
            b, s, t = f["bandwidth"], f["seconds"], f["turn"]
            kb = (b["kb_down"] or 0) + (b["kb_up"] or 0)
            held = t["held_s"]
            heartbeat.say(
                "night.fn", night=night, function=function, usd=f["usd"], sessions=f["sessions"],
                units=shown(f["units"]), unit=(f["unit"] or "none").replace(" ", "_"),
                cents_per_unit=shown(f["cents_per_unit"]), kb=round(kb, 1),
                kb_per_unit=round(kb / f["units"], 1) if f["units"] else "none", loads=b["loads"],
                w_net_s=s["w_net"], s_net_per_unit=shown(s["net_per_unit"]), explained_pct=shown(s["explained_pct"]),
                turn_held_s=held, turn_idle_pct=round(100 * t["idle_s"] / held, 1) if held else "none",
                busy=int(sum(t["busy"].values())), cli_cpu_s=shown(f["claude_cli"]["cpu_s"]))
        head = report.get("head")
        if head:
            heartbeat.say_with("night.head", {"night": night, **{k: shown(v) for k, v in head.items()}})
        system = report.get("system")
        if system:
            flat = {k: shown(v) for k, v in system.items() if not isinstance(v, dict) and k != "estimate_note"}
            for root, got in (system.get("roots") or {}).items():
                flat[f"cpu_s_{root}"], flat[f"peak_mb_{root}"] = got["cpu_s"], got["peak_mb"]
            flat.update(_peak_facts(system))
            heartbeat.say_with("night.sys", {"night": night, **flat})
    except Exception:  # a log that fails says nothing
        return


async def stored(session: AsyncSession, owner: str, day: date) -> dict | None:
    """The day's stored scorecard, or None when none was made."""
    text = await facts.get(session, owner, key_of(day))
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


async def record_backlog(session: AsyncSession, owner: str, day: date, now: datetime) -> None:
    """The day's closing backlog, put in its tally: for each mission and kind of browser item, what waits (a sum) and
    the oldest one's age in hours (a max), so the day keeps what it ended with (`figures/backlog.py`, G6). A read only;
    the caller flushes the tally."""
    from app.jobsearch.figures import backlog

    waiting_by = await backlog.waiting_now(session, owner, now)
    # a kind with nothing waiting records a zero: a day that ended empty is told apart from one that said nothing
    for group, kind in dict.fromkeys([*backlog.covered(), *waiting_by]):
        waiting, oldest = waiting_by.get((group, kind), (0, 0.0))
        day_tally.add(day, backlog.wait_key(group, kind), waiting)
        day_tally.top(day, backlog.oldest_key(group, kind), oldest)


async def note_if_due(owner: str, now: datetime) -> bool:
    """When the day's last ticked block has ended and the day has no scorecard: make it, keep it and log its line. True
    when one was made. A day is done once (`COVERED`). Then the day's cost report is worked out once more at the day's
    end (`note_final`)."""
    made = await _card_if_due(owner, now)
    await _final_cost(owner, now)
    return made


async def _final_cost(owner: str, now: datetime) -> None:
    """The day's cost row, worked out again once nothing is working and marked final, so the morning read holds what
    settled after the first build (`cost_report.note_final`). A figure that fails says nothing and changes nothing."""
    try:
        from app import settings as app_settings  # the data folder of the transcripts

        async with db.read_session_factory()() as reader:
            s = (await profile_store.current(reader, owner)).settings
            covered = night_backup.night_key(s, now)
            if covered is None:
                return
            night = date.fromisoformat(covered.removeprefix("day:"))
            data = app_settings.data_dir()
            # The look is made first with no turn (deep review 2, item 59): the writer's is taken only when the day's
            # cost is still to be worked out again, not every minute for a row that is final.
            if not await _final_is_owed(reader, owner, night, data, now):
                return
        async with db.session_factory()() as session:
            if await cost_report.note_final(session, owner, night, data, now):
                await session.commit()
    except Exception:
        log.warning("the day's cost report was not worked out again", exc_info=True)


async def _final_is_owed(reader, owner: str, night: date, data, now: datetime) -> bool:
    """The look `cost_report.note_final` makes first, on a reader: false when it would do nothing (no transcripts kept,
    this process did the day already, the row is final, or something is still working). True hands the day to
    `note_final` itself, which looks again under the turn."""
    if data is None or not (data / "claude").is_dir() or (owner, night) in cost_report._FINALISED:
        return False
    row = (await reader.execute(select(CostNight).where(CostNight.owner == owner, CostNight.night == night))).scalar()
    if row is not None and (row.data or {}).get("final"):
        cost_report._FINALISED.add((owner, night))
        return False
    return await night_backup.nothing_working(reader, owner, now)


async def _card_if_due(owner: str, now: datetime) -> bool:
    async with db.read_session_factory()() as reader:
        s = (await profile_store.current(reader, owner)).settings
        covered = night_backup.night_key(s, now)
        if covered is None or await facts.get(reader, owner, COVERED) == covered:
            return False
        day = date.fromisoformat(covered.removeprefix("day:"))
    await tunnel_meter.flush(owner, day)  # the tunnel's bytes so far, so the card holds them
    await day_tally.flush(owner)  # and the day's counters
    async with db.read_session_factory()() as reader:
        card = await measure(reader, owner, day)
    async with db.session_factory()() as session:
        await facts.put(session, owner, key_of(day), json.dumps(card))
        await facts.put(session, owner, COVERED, covered)
        await session.commit()
    try:  # the closing backlog goes in the day's tally after the day is covered, so a retry never adds it twice
        async with db.read_session_factory()() as reader:
            await record_backlog(reader, owner, day, now)
        await day_tally.flush(owner, day)
    except Exception:  # a figure that fails says nothing and changes nothing
        log.warning("the closing backlog was not recorded", exc_info=True)
    log.info(line(card))
    digest(card)
    return True
