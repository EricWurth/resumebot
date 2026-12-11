"""`writers.check`: the daily Plan-Do-Check-Act read of the packet writers (the owner, 2026-12-05: "yes, build it with
daily checks"; docs/PRD.md 10.7). Packets are grouped by writer variant (the stamp of 10.6, the same key and id as
`packets.outcomes`), and each variant says how many packets, how often the first try held, the fix rounds, cents and
minutes a packet took, how often the owner asked again, and what became of the applications it sent. A variant with
`READY_AT` packets is marked ready to decide; none is named best. A read: it writes nothing and has no screen. The
`writers` figure of `night.summary` (50.5a) gives the same answer."""

from typing import Any

from sqlalchemy import select

from app.jobsearch.models import Packet, SeatRun
from app.jobsearch.owner_actions import launch_kpis, packet_outcomes
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import PacketState

#: Packets a variant needs before its numbers are fit to decide on (a constant, not a setting).
READY_AT = 15
UNSTAMPED = "unstamped"
OUTCOMES = ("interviews", "offers", "rejected", "no_reply", "open")
_COUNTED = {"offer": "offers", "interview": "interviews"}


def _mean(values: list[float], places: int = 2) -> float | None:
    return round(sum(values) / len(values), places) if values else None


async def check(s, owner: str) -> dict[str, Any]:
    """Every variant's numbers, most packets first, unstamped last. Reads only."""
    found = (await s.scalars(select(Packet).where(
        Packet.owner == owner, Packet.instance_id.is_not(None), Packet.status != PacketState.WRITING.value
    ).order_by(Packet.created_at))).all()
    if not found:
        return {"variants": [], "ready_at": READY_AT, "packets": 0}
    by_instance: dict = {}
    for run in (await s.scalars(select(SeatRun).where(
            SeatRun.instance_id.in_([p.instance_id for p in found])).order_by(SeatRun.started_at))).all():
        by_instance.setdefault(run.instance_id, []).append(run)
    newest: dict = {}
    versions = await s.execute(select(Packet.role_id, Packet.version).where(Packet.owner == owner))
    for role_id, version in versions.all():
        newest[role_id] = max(newest.get(role_id, 0), version)
    settings = (await profile_store.current(s, owner)).settings
    groups: dict[str, dict[str, Any]] = {}
    for packet in found:
        stamp = packet.writer if isinstance(packet.writer, dict) else {}
        files = stamp.get("files") or {}
        key = packet_outcomes.variant_key(files) if files else UNSTAMPED
        g = groups.setdefault(key, {"files": files, "apps": set(), "rows": [], "redone": 0})
        g["rows"].append(launch_kpis.packet_row(packet, by_instance.get(packet.instance_id, []), settings))
        g["redone"] += newest.get(packet.role_id, 0) > packet.version
        if stamp.get("app"):
            g["apps"].add(stamp["app"])
    applications, _ = await packet_outcomes.application_rows(s, owner)
    sent: dict[str, dict[str, int]] = {}
    for row in applications:
        if not row["files"]:
            continue
        counts = sent.setdefault(packet_outcomes.variant_key(row["files"]), {"sent": 0, **dict.fromkeys(OUTCOMES, 0)})
        counts["sent"] += 1
        counts[_COUNTED.get(row["outcome"]) or row["outcome"]] += 1
    variants = []
    for key, g in groups.items():
        rows, n = g["rows"], len(g["rows"])
        variants.append({
            "variant_id": UNSTAMPED if key == UNSTAMPED else packet_outcomes.variant_id(key),
            "files": {name: str(sha)[:12] for name, sha in sorted(g["files"].items())},
            "app_versions": sorted(g["apps"]),
            "packets": n, "first_try_rate": round(sum(r["first_try"] for r in rows) / n, 2),
            "mean_fix_rounds": _mean([r["fix_rounds"] for r in rows]),
            "mean_cents": _mean([r["cents"] for r in rows]),
            "mean_minutes": _mean([r["minutes"] for r in rows if r["minutes"] is not None], 1),
            "redo_rate": round(g["redone"] / n, 2),
            "outcomes": sent.get(key, {"sent": 0, **dict.fromkeys(OUTCOMES, 0)}),
            "ready_to_decide": key != UNSTAMPED and n >= READY_AT,
            "first_packet_at": rows[0]["asked_at"], "last_packet_at": rows[-1]["asked_at"]})
    variants.sort(key=lambda v: (v["variant_id"] == UNSTAMPED, -v["packets"]))
    return {"variants": variants, "ready_at": READY_AT, "packets": len(found)}


@register("writers.check", "The daily check of the packet writers: for each writer variant (the instruction files' "
          "names and shas; unstamped packets apart) the packets, first-try rate, mean fix rounds, cents and minutes, "
          "how often the owner asked again, and what became of the applications it sent, with ready_to_decide once "
          "a variant has 15 packets. Names no winner.", Args)
async def writers_check(ctx: Ctx, args: Args) -> Outcome:
    return Outcome(result=await check(ctx.session, ctx.owner))
