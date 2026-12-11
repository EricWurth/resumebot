"""Figure `launch` (G14, docs/PRD.md path 50.5): what each Launch run of the day did. Every run is kept on the stored
row (`GoRun.kpi`, `browser/go.py`), so the door says, for each run pressed in the window: the tabs opened against the
roles taken, the cents a tab, the roles closed at the check and why, and, over the packets Launch asked for in the run,
the minutes they waited in the queue against the minutes their seats worked. The last run is given in full. Door only;
nothing here is on a screen. A day with no run says nothing."""

from datetime import datetime

from sqlalchemy import select

from app.jobsearch.figures import Figure, register
from app.jobsearch.models import GoRun, Packet, SeatRun
from app.jobsearch.owner_actions import launch_kpis
from app.jobsearch.profile import store as profile_store
from app.jobsearch.writing import packets


def _span(record: dict, end: datetime) -> tuple[datetime | None, datetime]:
    begun = launch_kpis._at(record.get("begun_at") or record.get("pressed_at"))
    return begun, launch_kpis._at(record.get("ended_at")) or end


async def _packet_time(session, owner: str, record: dict, end: datetime, settings) -> dict:
    """The packets Launch asked for while the run went: how many, what their seats cost, and their minutes."""
    begun, ended = _span(record, end)
    if begun is None:
        return {"packets": 0, "usd": 0.0, "queue_wait_min": 0.0, "work_min": 0.0}
    found = [p for p in (await session.scalars(select(Packet).where(
        Packet.owner == owner, Packet.instance_id.is_not(None), Packet.created_at >= begun,
        Packet.created_at <= ended))).all() if packets.launched(p)]
    seats: dict = {}
    if found:
        for r in (await session.scalars(select(SeatRun).where(
                SeatRun.instance_id.in_([p.instance_id for p in found])))).all():
            seats.setdefault(r.instance_id, []).append(r)
    usd = wait = work = 0.0
    for packet in found:
        runs = seats.get(packet.instance_id, [])
        usd += sum(launch_kpis.seat_usd(r, settings) for r in runs)
        worked = sum((r.ended_at - r.started_at).total_seconds() for r in runs if r.ended_at)
        ended_at = [r.ended_at for r in runs if r.ended_at]
        done = packet.written_at or (max(ended_at) if ended_at else None)
        total = (done - packet.created_at).total_seconds() if done and packet.created_at else worked
        work += worked
        wait += max(total - worked, 0.0)
    return {"packets": len(found), "usd": usd, "queue_wait_min": round(wait / 60, 1), "work_min": round(work / 60, 1)}


@register("launch")
async def section(session, owner, day, start, end) -> Figure | None:
    from app.jobsearch.browser.go import kept_kpis  # late: the page program must not load the engine's Launch module

    row = await session.get(GoRun, owner)
    runs = [r for r in kept_kpis(row.kpi if row is not None else None)
            if (at := launch_kpis._at(r.get("pressed_at"))) is not None and start <= at < end]
    if not runs:
        return None
    settings = (await profile_store.current(session, owner)).settings
    rows = []
    for record in runs:
        made = await _packet_time(session, owner, record, end, settings)
        tabs = record.get("roles_opened", 0)
        rows.append({
            **launch_kpis.run_row({k: v for k, v in record.items() if k != "closed_reasons"}),
            "closed_reasons": record.get("closed_reasons", {}),
            "tabs": tabs, "taken": record.get("roles_taken", 0), "packets": made["packets"],
            "cents_per_tab": round(made["usd"] * 100 / tabs, 2) if tabs and made["packets"] else None,
            "queue_wait_min": made["queue_wait_min"], "work_min": made["work_min"]})
    return Figure(door={"runs": rows, "last": rows[-1]})
