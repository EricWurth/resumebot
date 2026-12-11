"""Prioritization's section switches written onto the rows' ticks (docs/PRD.md 30.6, 30.9; the owner, 2026-11-17/18:
one checklist, each row ticked).

Each owner's newest scoring version with a section off gets one new version: the asks and groups of an off section
unticked, the two requirement rows ticked as Qualifications and Preferred were, `sections_off` emptied (All's and each
role's). What a switch did is in `app/jobsearch/profile/scoring_switches.py`, which the app reads an old document by (a
migration reads no app code, so the fold is copied here). No old version is edited, no text or number is changed, and a
second run finds nothing off and writes nothing. Nothing is done on a downgrade."""

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0173"
down_revision = "0172"
branch_labels = None
depends_on = None

SECTIONS = ("company", "posting", "description", "responsibilities", "qualifications", "preferred", "compensation")
SAVED_BY = "migration 0173"
WHY = ("Prioritization has one tick per row now, in place of a switch per section. The rows of each section you had "
       "switched off are unticked, so nothing that was off turns on; nothing else changed.")
#: The built-in Responsibilities ask, as the app makes it for a scoring that was never given it (copied: a migration
#: reads no app code).
BUILT_IN = {"id": "matches-responsibilities", "section": "responsibilities",
            "says": "Matches the role's responsibilities", "points": 3, "derived": "responsibilities"}

_JSON = sa.JSON()
versions = sa.table("profile_versions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                    sa.column("kind", sa.String), sa.column("version", sa.Integer), sa.column("data", _JSON),
                    sa.column("saved_by", sa.String), sa.column("why", sa.Text),
                    sa.column("saved_at", sa.DateTime(timezone=True)))


def _off(ids) -> set[str]:
    return {s for s in SECTIONS if s in {i for i in ids or [] if isinstance(i, str)}}


def _roles(item: dict) -> list[str]:
    return list(dict.fromkeys(r.strip() for r in item.get("roles") or [] if isinstance(r, str) and r.strip()))


def _item(item, off: set[str], tab_off: dict[str, set[str]]):
    if not isinstance(item, dict):
        return item
    section = item.get("section") or "description"
    roles = _roles(item)
    if not roles:
        return {**item, "on": False} if section in off else item
    active = [r for r in roles if section not in tab_off.get(r, ())]
    if len(active) == len(roles):
        return item
    if not active:
        return {**item, "on": False}
    out = {**item, "roles": active}
    if isinstance(item.get("members"), list):
        out["members"] = [{**m, "roles": active} if isinstance(m, dict) else m for m in item["members"]]
    return out


def fold(data: dict) -> dict | None:
    """The document with its switches written onto its rows, or None when no section is off anywhere."""
    off = _off(data.get("sections_off"))
    tabs = data.get("by_role") or {}
    tab_off = {rid: _off(t.get("sections_off")) for rid, t in tabs.items() if isinstance(t, dict)}
    if not off and not any(tab_off.values()):
        return None
    out = {**data, "sections_off": []}
    asks = [_item(a, off, tab_off) for a in data.get("asks") or []]
    if ("responsibilities" in off and "responsibilities" not in (data.get("built_ins_given") or [])
            and not any(isinstance(a, dict) and a.get("derived") == "responsibilities" for a in asks)):
        taken = {x.get("id") for x in asks if isinstance(x, dict)}
        taken |= {g.get("id") for g in data.get("groups") or [] if isinstance(g, dict)}
        taken |= {m.get("id") for g in data.get("groups") or [] if isinstance(g, dict)
                  for m in g.get("members") or [] if isinstance(m, dict)}
        ident, n = BUILT_IN["id"], 2
        while ident in taken:
            ident, n = f"{BUILT_IN['id']}-{n}", n + 1
        asks.append({**BUILT_IN, "id": ident, "on": False})
    out["asks"] = asks
    out["groups"] = [_item(g, off, tab_off) for g in data.get("groups") or []]
    grade = data.get("grade_requirements")
    if isinstance(grade, dict):
        out["grade_requirements"] = {
            **grade,
            "required_on": grade.get("required_on", True) and "qualifications" not in off,
            "preferred_on": grade.get("preferred_on", True) and "preferred" not in off}
    if tabs:
        out["by_role"] = {rid: {**t, "sections_off": []} if isinstance(t, dict) and tab_off.get(rid) else t
                          for rid, t in tabs.items()}
    return out


def tick_rows(bind) -> int:
    """Add the next version of each owner's Prioritization that has a section off. Returns how many were added."""
    newest: dict[str, sa.Row] = {}
    for row in bind.execute(sa.select(versions.c.owner, versions.c.version, versions.c.data)
                            .where(versions.c.kind == "scoring").order_by(versions.c.owner, versions.c.version)).all():
        newest[row.owner] = row
    added = 0
    for owner, row in newest.items():
        data = row.data if isinstance(row.data, dict) else json.loads(row.data)
        folded = fold(data)
        if folded is None:
            continue
        bind.execute(sa.insert(versions).values(
            id=uuid.uuid4(), owner=owner, kind="scoring", version=row.version + 1, data=folded,
            saved_by=SAVED_BY, why=WHY, saved_at=datetime.now(UTC)))
        added += 1
    return added


def upgrade() -> None:
    tick_rows(op.get_bind())


def downgrade() -> None:
    pass
