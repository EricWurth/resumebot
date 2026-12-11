"""`packets.outcomes`: what happened to the applications each writer variant sent (the owner, 2026-12-02; docs/PRD.md
path 50). A read of the roles whose application is stamped with its packet (`Opportunity.applied_packet_id`) and the
packet's writer stamp (`Packet.writer`). The outcome is worked out at read time and stored nowhere; the action writes
nothing, sends nothing and has no screen. A variant is a set of instruction
files by name and sha; none is named best."""

import hashlib
import json
from datetime import datetime
from typing import Any

from pydantic import Field
from sqlalchemy import func, select

from app.jobsearch import stages
from app.jobsearch.models import Opportunity, Packet, StageMove
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.models.work import TrailEvent

#: The history line a mail's offer is (`mail/act.py` `OFFER_EVENT`, which a test holds this equal to): the owner's door
#: loads no engine module, and that file imports many. An offer moves no stage, so the line is the only sign of it.
OFFER_EVENT = "mail_offer"


class OutcomeArgs(Args):
    limit: int = Field(100, ge=1, le=500, description="How many applications to read, newest first.")


def outcome_of(role: Opportunity, offered: bool) -> str:
    """What became of an application, the first that fits. Still Applied is open: no reply is not known until the app
    or the owner says so (Gone Quiet, or the end reason no reply)."""
    if offered or role.ended_reason == stages.RECEIVED_OFFER:
        return "offer"
    if role.landed_interview:
        return "interview"
    if role.status == stages.REJECTED:
        return "rejected"
    if role.status == stages.GONE_QUIET or role.ended_reason == stages.NO_REPLY:
        return "no_reply"
    return "open"


def _days(first: datetime, later: datetime | None) -> float | None:
    return round((later - first).total_seconds() / 86400, 1) if later is not None else None


def variant_key(files: dict) -> str:
    """What tells two writers apart: the sorted names and shas of their instruction files."""
    return json.dumps(sorted(files.items()))


def variant_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:8]


async def application_rows(s, owner: str) -> tuple[list[dict], int]:
    """Every application stamped with its packet, newest first, and the count of applied roles with no packet link."""
    found = (await s.execute(
        select(Opportunity, Packet).join(Packet, Packet.id == Opportunity.applied_packet_id)
        .where(Opportunity.owner == owner, Packet.owner == owner))).all()
    unlinked = await s.scalar(select(func.count()).select_from(Opportunity).where(
        Opportunity.owner == owner, Opportunity.applied_packet_id.is_(None),
        Opportunity.id.in_(select(StageMove.role_id).where(StageMove.owner == owner,
                                                           StageMove.to_status == stages.APPLIED))))
    ids = [r.id for r, _ in found]
    moves: dict = {}
    offers: dict = {}
    if ids:
        for role_id, to, at in (await s.execute(
                select(StageMove.role_id, StageMove.to_status, StageMove.at).where(StageMove.role_id.in_(ids))
                .order_by(StageMove.at))).all():
            moves.setdefault(role_id, []).append((to, at))
        for role_id, at in (await s.execute(
                select(TrailEvent.link_id, TrailEvent.at).where(
                    TrailEvent.owner == owner, TrailEvent.event == OFFER_EVENT, TrailEvent.link_kind == "opportunity",
                    TrailEvent.link_id.in_(ids)).order_by(TrailEvent.at))).all():
            offers.setdefault(role_id, at)
    rows = []
    for role, packet in found:
        history = moves.get(role.id, [])
        applied = next((at for to, at in history if to == stages.APPLIED), None)
        if applied is None:
            continue
        out_of = next((at for to, at in history if to != stages.APPLIED and at > applied), None)
        replies = [at for at in (out_of, offers.get(role.id)) if at is not None and at > applied]
        writer = packet.writer if isinstance(packet.writer, dict) else {}
        rows.append({
            "role": f"{role.title} at {role.company}", "role_id": str(role.id), "applied_at": applied.isoformat(),
            "packet_version": packet.version, "app": writer.get("app"), "files": writer.get("files") or {},
            "models": writer.get("models") or {}, "outcome": outcome_of(role, role.id in offers),
            "days_to_first_reply": _days(applied, min(replies) if replies else None)})
    rows.sort(key=lambda r: r["applied_at"], reverse=True)
    return rows, unlinked or 0


@register("packets.outcomes", "What happened to the applications each writer variant sent: for each variant (the "
          "instruction files' names and shas) how many were sent and how many got an interview, an offer, a rejection, "
          "no reply or are still open, and each application (role, packet version, app version, files, models, "
          "outcome, days to the first reply). Applications with no writer stamp or no packet link are counted apart.",
          OutcomeArgs)
async def packet_outcomes(ctx: Ctx, args: OutcomeArgs) -> Outcome:
    rows, unlinked = await application_rows(ctx.session, ctx.owner)
    rows = rows[:args.limit]
    variants: dict[str, dict[str, Any]] = {}
    unstamped = 0
    for row in rows:
        if not row["files"]:
            unstamped += 1
            continue
        key = variant_key(row["files"])
        v = variants.setdefault(key, {
            "variant_id": variant_id(key), "app_versions": set(),
            "files": {name: str(sha)[:12] for name, sha in sorted(row["files"].items())}, "sent": 0,
            **{o: 0 for o in ("interviews", "offers", "rejected", "no_reply", "open")}})
        v["sent"] += 1
        v["app_versions"].add(row["app"])
        counted = {"offer": "offers", "interview": "interviews"}.get(row["outcome"]) or row["outcome"]
        v[counted] += 1
    summary = [{**v, "app_versions": sorted(a for a in v["app_versions"] if a)} for v in variants.values()]
    return Outcome(result={"summary": summary, "applications": rows, "unstamped_applications": unstamped,
                           "unlinked_applications": unlinked})
