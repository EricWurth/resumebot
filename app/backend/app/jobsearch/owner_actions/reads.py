"""The owner's read actions (docs/PRD.md path 50.5): they change nothing and have no dry run. The door rolls the session
back after one, so not even a bring-up-to-date a service makes while it reads is kept. Each answers plain data, small
enough to read in a turn."""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import bindparam, func, or_, select, text

from app import backups, db
from app import settings as app_settings
from app.agents import roster
from app.errors import NotFound
from app.jobsearch import facts, figures, judged, stages
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.fit import scoring
from app.jobsearch.missions import measures, record, run_counts
from app.jobsearch.models import (
    ORIGIN_SCOUT,
    BrowserDomain,
    BrowserItem,
    CostNight,
    HandOut,
    JobPosting,
    Mission,
    MissionRun,
    Opportunity,
    Packet,
)
from app.jobsearch.owner_actions.registry import Args, BadArguments, Ctx, NoArgs, Outcome, register
from app.jobsearch.pipeline import page as roles
from app.jobsearch.pipeline import reanalysis
from app.jobsearch.pool import core as pool
from app.jobsearch.pool import cost_report
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import analysis
from app.jobsearch.work import availability, hand_outs, night_backup, scorecard
from app.jobsearch.work import hours as night
from app.models.work import Notification, TrailEvent
from app.settings import VERSION, settings
from app.timeutil import iso_or_none, owner_zone, utc_now
from app.trail import service as trail

#: The most rows a read gives of a long list (the rest is counted): a reply is small enough to read in a turn.
MOST_ROWS = 60


def _when(at: datetime | None) -> str | None:
    return iso_or_none(at)


# --- health -----------------------------------------------------------------------------------------------------------


def _last_backup(now: datetime) -> dict:
    """The newest backup in the data folder's backups folder (the nightly backup's or the update's, compressed; or an
    older plain copy or Postgres dump, whichever is newer: `backups.files.listed`), and how old it is."""
    folder = app_settings.data_dir()
    found = backups.files.listed(folder / "backups") if folder else []
    if not found:
        return {"found": False, "age_hours": None}
    made = datetime.fromtimestamp(max(p.stat().st_mtime for p in found), UTC)
    return {"found": True, "at": _when(made), "age_hours": round((now - made).total_seconds() / 3600, 1)}


def _schedule_running() -> bool:
    """Whether the engine's schedule runs. The page program is always started with the schedule on; `stack.py start
    --hold` holds the engine's alone and records it in the run folder's `mode` file ("held" or "running"), so that file
    says more than this process's own setting. Without one (no stack), the setting is the answer."""
    folder = app_settings.data_dir()
    try:
        mode = (folder / "run" / "mode").read_text(encoding="utf-8").strip() if folder else ""
    except OSError:
        mode = ""
    return {"held": False, "running": True}.get(mode, settings.run_schedule)


@register("health", "Whether the app is up and working: the database, the version, the schedule, when housekeeping and "
          "the dispatcher last passed, the runners, Claude's usage hold and the age of the last backup.")
async def health(ctx: Ctx, args: NoArgs) -> Outcome:
    now = utc_now()
    rows = await roster.runner_rows(ctx.session, ctx.owner)
    runners = await roster.runners_view(ctx.session, ctx.owner, rows, now)
    hold = await availability.limit_until(ctx.session, ctx.owner, now=now)
    on = (await ctx.session.scalars(select(Mission).where(Mission.owner == ctx.owner, Mission.state == "on"))).all()
    stamps = await facts.get_many(ctx.session, ctx.owner, "last_pass:")
    return Outcome({
        "version": VERSION, "database": "ok" if await db.ping() else "unreachable",
        "schedule": {"running": _schedule_running(), "missions_on": sorted(m.key for m in on)},
        "housekeeping_last_pass": stamps.get("last_pass:housekeeping"),
        "dispatcher_last_pass": stamps.get("last_pass:dispatcher"),
        "runners": [{k: r[k] for k in ("name", "state", "task", "seen_at")} for r in runners],
        "usage_hold_until": _when(hold),
        "backup": {**_last_backup(now), **await night_backup.status(ctx.session, ctx.owner, now)}})


# --- queues -----------------------------------------------------------------------------------------------------------


def by_domain_row(state: str, kind: str, domain: str, n: int, row: BrowserDomain | None, now: datetime) -> dict:
    """One line of the browser queue's count by domain: the items of a state and kind on a domain, the read group of
    its job system, and when the domain's rest, pause or stop ends (the latest of them still ahead), else None."""
    ends = [x for x in (row.cool_until, row.next_page_at, row.stopped_until if row and host_stops.in_force(row, now)
                        else None) if x is not None and x > now] if row else []
    return {"state": state, "kind": kind, "domain": domain, "group": groups.group_of_host(domain), "items": n,
            "rest_until": _when(max(ends)) if ends else None}


@register("queues", "What waits: the pool's waiting counts by kind, claims held for sessions, the browser queue, the "
          "analyst's line, packets being written and the mission runs open.")
async def queues(ctx: Ctx, args: NoArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    held_kinds = (await s.scalars(select(HandOut.kind).where(
        HandOut.owner == owner, HandOut.session_id.is_(None), HandOut.lease_until > utc_now()).distinct())).all()
    browser = (await s.execute(select(BrowserItem.kind, func.count()).where(
        BrowserItem.owner == owner, BrowserItem.state == "waiting").group_by(BrowserItem.kind))).all()
    line = (await s.execute(select(
        func.count(), func.count().filter(Opportunity.analysis_claimed_at.is_not(None))).where(
        Opportunity.owner == owner, Opportunity.analysis_state == analysis.WAITING))).one()
    packets_writing = await s.scalar(select(func.count(Packet.id)).where(
        Packet.owner == owner, Packet.status == "writing"))
    open_runs = (await s.execute(
        select(MissionRun, Mission.key).join(Mission, Mission.id == MissionRun.mission_id).where(
            MissionRun.owner == owner, MissionRun.outcome == "running").order_by(MissionRun.started_at))).all()
    domains = (await s.execute(select(
        BrowserItem.state, BrowserItem.kind, BrowserItem.domain, func.count()).where(
        BrowserItem.owner == owner, BrowserItem.state.in_(("waiting", "leased"))).group_by(
        BrowserItem.state, BrowserItem.kind, BrowserItem.domain))).all()
    rests = {d.domain: d for d in (await s.scalars(select(BrowserDomain).where(BrowserDomain.owner == owner))).all()}
    now = utc_now()
    return Outcome({
        "by_domain": [by_domain_row(state, kind, domain, n, rests.get(domain), now)
                      for state, kind, domain, n in sorted(domains)],
        "pool_waiting": await pool.waiting_counts(s, owner),
        "claims_held": {kind: len(await hand_outs.held(s, owner, kind)) for kind in sorted(held_kinds)},
        "browser_waiting": {kind: n for kind, n in browser},
        "analyst_line": {"waiting": int(line[0]), "with_a_session": int(line[1])},
        "packets_being_written": int(packets_writing or 0),
        "open_mission_runs": [{"mission": key, "run": str(run.id), "started_by": run.started_by,
                               "started": _when(run.started_at), "summary": (run.summary or "")[:160]}
                              for run, key in open_runs]})


# --- night.summary ----------------------------------------------------------------------------------------------------


DEFAULT_DAY_RULE = ("night left out: the newest calendar day whose last ticked block has ended (today once it is over, "
                    "else yesterday; yesterday when no hour is ticked).")


def _outside_usd(data: dict | None) -> float:
    """Claude dollars the stored report holds for work that ran in no ticked hour (its `outside_ticked` blocks)."""
    blocks = ((data or {}).get("outside_ticked") or {}).values()
    return round(sum(float(b.get("usd") or 0.0) for b in blocks if isinstance(b, dict)), 4)


class NightArgs(Args):
    night: date | None = None


@register("night.summary", "One night's report (one calendar day): the mission runs of the day, postings new, kept and "
          "screened out by gate, the board feed's requests and stop, notices raised, the stored cost row (the ticked "
          "hours' sessions, with what ran outside them) and the tunnel's bytes. The answer states its window. night is "
          "a date (default: the last finished night; the answer says the rule).", NightArgs)
async def night_summary(ctx: Ctx, args: NightArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    day = args.night or cost_report.last_finished_night(await cost_report.settings_for(s, owner))
    start, end = cost_report.window(day)
    # The window is the owner's calendar day whatever the grids tick (the owner, 2026-11-28); the answer says so.
    window = {"from": _when(start), "to": _when(end), "zone": owner_zone().key, "kind": "calendar day"}
    runs = (await s.execute(
        select(MissionRun, Mission.key).join(Mission, Mission.id == MissionRun.mission_id).where(
            MissionRun.owner == owner, MissionRun.started_at >= start, MissionRun.started_at < end)
        .order_by(MissionRun.started_at))).all()
    mine = [JobPosting.owner == owner]
    new = [*mine, JobPosting.first_seen >= start, JobPosting.first_seen < end]
    created = int(await s.scalar(select(func.count()).select_from(JobPosting).where(*new)) or 0)
    # Kept is a posting whose role is still open: a role a gate stopped after it was made is screened out, not kept
    # (docs/PRD.md path 50), so kept and screened out add up to new.
    kept = int(await s.scalar(select(func.count()).select_from(JobPosting).join(
        Opportunity, Opportunity.id == JobPosting.opportunity_id).where(
        *new, Opportunity.status != stages.GATED_OUT)) or 0)
    role_gates = (await s.execute(select(Opportunity.screened_out_by, func.count()).select_from(JobPosting).join(
        Opportunity, Opportunity.id == JobPosting.opportunity_id).where(
        *new, Opportunity.status == stages.GATED_OUT).group_by(Opportunity.screened_out_by))).all()
    # Screened out is a posting with a reason (`filtered_by`): a posting that passed has `filtered_at` and no reason,
    # and no role yet, and is not screened out. A stop with no gate is the title check's, or one stored before gates
    # were kept, and says which.
    # Named, because the statistics say a null `opportunity_id` is rare (they leave nulls out) and the planner reads
    # the by-role index, every posting that has no role, instead (1 s warm, seconds cold on 250,000 postings). The
    # core select cannot say it for SQLite, so the statement is text.
    gates = (await s.execute(text(
        "SELECT stop_gate, judged_by, count(*) FROM js_postings INDEXED BY ix_js_postings_owner_night_stopped "
        "WHERE owner = :owner AND first_seen >= :start AND first_seen < :end AND opportunity_id IS NULL "
        "AND filtered_at IS NOT NULL AND filtered_by IS NOT NULL GROUP BY stop_gate, judged_by").bindparams(
        bindparam("start", type_=JobPosting.first_seen.type), bindparam("end", type_=JobPosting.first_seen.type)),
        {"owner": owner, "start": start, "end": end})).all()
    screened: dict[str, int] = {}
    for gate, judged_by, n in gates:
        name = gate or ("title check" if judged_by == judged.TITLE_CHECK else "unknown")
        screened[name] = screened.get(name, 0) + n
    for gate, n in role_gates:
        screened[gate or "unknown"] = screened.get(gate or "unknown", 0) + n
    counts = [await run_counts.of_run(s, run, key) for run, key in runs]
    measured = await measures.day(s, owner, day, runs=[(run, key) for run, key in runs])
    reads = [record.board_feed_of(run) for run, key in runs if key == record.READ]
    fed = next((r for r in reversed(reads) if r), None)
    notices = int(await s.scalar(select(func.count()).select_from(Notification).where(
        Notification.owner == owner, Notification.created_at >= start, Notification.created_at < end)) or 0)
    cost = await s.scalar(select(CostNight).where(CostNight.owner == owner, CostNight.night == day))
    stated = {"default_day_rule": DEFAULT_DAY_RULE} if args.night is None else {}
    return Outcome({
        "night": day.isoformat(), "from": window["from"], "to": window["to"], "window": window, **stated,
        "runs": [{"mission": key, "run": str(run.id), "started_by": run.started_by, "outcome": run.outcome,
                  "summary": run.summary or "", "started": _when(run.started_at), "ended": _when(run.ended_at),
                  "counts": got, "seconds": run_counts.seconds_of(run)}
                 for (run, key), got in zip(runs, counts, strict=True)],
        "runs_by_mission": measures.totals([(run, key) for run, key in runs], counts),
        "page_browser": measured["page_browser"], "missions_held": measured["held"], "left": measured["left"],
        "postings": {"new": created, "kept": kept,
                     "screened_out": screened},
        "board_feed": ({k: fed.get(k) for k in ("requests", "searches", "searches_read", "skipped", "stopped", "mode")}
                       if fed else None),
        "notifications_raised": notices,
        "scorecard": await scorecard.stored(s, owner, day),
        "measures": await figures.door(s, owner, day, start, end),
        "tunnel": (cost.data or {}).get("tunnel") if cost else None,
        # The stored row counts the sessions that began in a ticked hour (the background spend the budget counts);
        # the scorecard's Claude items are the whole calendar day. What ran in no ticked hour is shown beside it.
        "cost": ({"total_usd": cost.total_usd, "sessions": cost.sessions, "computed_at": _when(cost.computed_at),
                  "scope": "ticked hours", "outside_ticked_usd": _outside_usd(cost.data)} if cost else None)})


# --- role.state -------------------------------------------------------------------------------------------------------


class RoleArgs(Args):
    role: str


def _link_forms(ref: str) -> list[str]:
    """A link as given and the ways the app may hold it: with or without a trailing slash, without its query and
    fragment (the tracking parts a board adds: "?source=...", "?vs=..."), and without a trailing "/apply"."""
    bare = ref.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    out = [ref, ref.rstrip("/"), bare, bare.removesuffix("/apply")]
    return list(dict.fromkeys(x for x in out if x))


async def find_role(session, owner: str, ref: str) -> Opportunity:
    """The owner's role that `ref` names: a role id, a posting's link, or a job id (a posting's id on its board)."""
    ref = (ref or "").strip()
    try:
        found = await session.get(Opportunity, uuid.UUID(ref))
        if found is not None and found.owner == owner:
            return found
    except ValueError:
        pass
    if not ref:
        raise BadArguments("name a role: its id, a posting's link or a job id")
    forms = _link_forms(ref)
    role = await session.scalar(select(Opportunity).where(
        Opportunity.owner == owner, or_(Opportunity.url.in_(forms), Opportunity.source_url.in_(forms),
                                        Opportunity.apply_url.in_(forms))).limit(1))
    if role is None:
        role = await session.scalar(select(Opportunity).join(
            JobPosting, JobPosting.opportunity_id == Opportunity.id).where(
            JobPosting.owner == owner, or_(JobPosting.ext_id == ref, JobPosting.url.in_(forms),
                                           JobPosting.apply_url.in_(forms))).limit(1))
    if role is None:
        raise NotFound("no role of yours matches that id, link or job id")
    return role


@register("role.state", "One role as the app holds it: stage, fit, the gate that stopped it, research and claim state, "
          "its packets and its latest Activity lines. role is a role id, a posting link or a job id.", RoleArgs)
async def role_state(ctx: Ctx, args: RoleArgs) -> Outcome:
    s = ctx.session
    role = await find_role(s, ctx.owner, args.role)
    shown = await roles.detail(s, ctx.owner, role.id)
    facts = {k: v for k, v in shown["role"].items() if k != "description"}
    # What the role's row (`role_row.Row`) leaves to the screen, kept for the agent: the facts as stored.
    facts.update({
        "fit": None if scoring.has_no_percent(role) else scoring.own_fit(role), "fit_evidence": role.fit_evidence,
        "comp": role.comp, "where": " · ".join(x for x in (role.location, role.move_type) if x) or None,
        "found_at": iso_or_none(role.created_at) if role.origin == ORIGIN_SCOUT else None,
        "source_url": role.source_url, "source_kind": role.source_kind,
        "browser_note": role.browser_note if role.status in stages.PRE_READY else None})
    packets = (await s.scalars(select(Packet).where(Packet.role_id == role.id).order_by(Packet.version.desc()))).all()
    lines = (await s.scalars(select(TrailEvent).where(
        TrailEvent.owner == ctx.owner, TrailEvent.link_kind == "opportunity", TrailEvent.link_id == role.id)
        .order_by(TrailEvent.at.desc(), TrailEvent.id.desc()).limit(20))).all()
    return Outcome({
        "id": str(role.id), "role": facts, "stage": stages.LABELS.get(role.status, role.status),
        "stopped": ({"gate": role.screened_out_by, "step": role.screened_out_step, "why": role.screened_out_reason}
                    if role.status == stages.GATED_OUT else None),
        "research": {"state": role.analysis_state, "asked": _when(role.analysis_asked_at),
                     "claimed": _when(role.analysis_claimed_at), "done": _when(role.analysed_at)},
        "sourced": role.sourced_at is not None, "gates": shown["gates"], "summary": shown["summary"],
        "packets": [{"id": str(p.id), "version": p.version, "status": p.status, "made": _when(p.created_at)}
                    for p in packets],
        "activity": [{**trail.entry(r), "details": None} for r in lines]})


# --- stops.list -------------------------------------------------------------------------------------------------------


@register("stops.list", "What is stopped or held: the hosts a refusal stopped (host, when, what answered, and until "
          "when for a stop that ends), peak and off hours, and the paused missions.")
async def stops_list(ctx: Ctx, args: NoArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    now = utc_now()
    held = (await s.scalars(select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)).order_by(BrowserDomain.stopped_at))).all()
    stopped = [d for d in held if host_stops.in_force(d, now)]  # a feed's ends at the owner's next off hours start
    paused = (await s.scalars(select(Mission).where(Mission.owner == owner, Mission.state == "paused"))).all()
    prefs = (await profile_store.current(s, owner)).settings
    return Outcome({
        "hosts": [{"host": host_stops.rest_name(d.domain), "since": _when(d.stopped_at), "answered": d.stopped_for,
                   "until": _when(d.stopped_until), **({"system": d.domain} if d.domain.startswith("system:") else {})}
                  for d in stopped],
        "hours": {**night.peak_view(prefs), "in_ticked": night.in_ticked(prefs, night.DAY, utc_now())},
        "paused_missions": [{"mission": m.key, "name": m.name, "until": _when(m.paused_until)} for m in paused]})


# --- followup.count ---------------------------------------------------------------------------------------------------


@register("followup.count", "What could be done for the roles in Followup needed, counted (writes nothing): how many "
          "there are, how many are still worth chasing, share a posting with another role or have an employer whose "
          "job system is not known, the split by origin, how many the title screen and the place screen would close, "
          "and how many roles a board listing settled as the apply page still stand there. Each count shows up to "
          "five role ids.", NoArgs)
async def followup_count(ctx: Ctx, args: NoArgs) -> Outcome:
    from app.jobsearch.postings import followup_audit

    result = await followup_audit.count(ctx.session, ctx.owner)
    return Outcome(result, did=f"counted {result['total']:,} roles in Followup needed")


# --- reanalysis.compare -----------------------------------------------------------------------------------------------


@register("reanalysis.compare", f"The old and the new fit of the roles marked to be researched again, highest old fit "
          f"first (the first {MOST_ROWS} rows; the rest counted).")
async def reanalysis_compare(ctx: Ctx, args: NoArgs) -> Outcome:
    rows = await reanalysis.compare(ctx.session, ctx.owner)
    waiting = sum(1 for r in rows if r["after"] is None)
    return Outcome({"roles": len(rows), "not_researched_again_yet": waiting, "rows": rows[:MOST_ROWS],
                    "more": max(0, len(rows) - MOST_ROWS)})
