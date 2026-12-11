"""Hard pass's seven section switches become the ticks of its rows (PRD 30.4, the owner, 2026-11-17/18: "a role is
stopped when any ticked row fails").

Each owner's newest Hard pass (`gates`) that names a section in `sections_off`, on All or on a role's tab, gets one new
version, saved by this migration with the reason below; nothing else is touched and no stored version is edited. In it:
- a line (`other`) in an off section gets `on: false`; a line of a role is judged by that role's tab alone, as the
  engine did, and never by All's, and a line naming several roles keeps only the roles it was on for (`roles`), or is
  unticked when it was on for none;
- Job posting off sets `location.on: false` (the ways and places stay), Compensation off sets `compensation.on: false`
  (the amount stays), Company off sets `employers_on: false` and `employer_limit: false`;
- a role's own tab turns its own location and pay off the same way;
- every `sections_off` is emptied (the field stays, and the app reads an old document by the same fold).
No text and no number is changed. An owner whose newest version has no section off gets nothing; a second run finds
every list empty and changes nothing. A migration reads no app code: the section homes and the reason are frozen below.
Forward only.

Revision ID: 0172
Revises: 0171
"""

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0172"
down_revision = "0171"
branch_labels = None
depends_on = None

SECTIONS = ("company", "posting", "description", "responsibilities", "qualifications", "preferred", "compensation")
GATE_HOME = {"rule": "description", "employer_fact": "company", "posting_age": "posting", "job_fact": "posting"}
SAVED_BY = "migration 0172"
WHY = ("Hard pass has one tick per row now, in place of a switch per section. The rows of each section you had "
       "switched off are unticked, so nothing that was off turns on; nothing else changed.")

_JSON = sa.JSON()
versions = sa.table("profile_versions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                    sa.column("kind", sa.String), sa.column("version", sa.Integer), sa.column("data", _JSON),
                    sa.column("saved_by", sa.String), sa.column("why", sa.Text),
                    sa.column("saved_at", sa.DateTime(timezone=True)))


def _off(ids) -> set[str]:
    return {s for s in SECTIONS if s in {i for i in ids or [] if isinstance(i, str)}}


def _roles(line: dict) -> list[str]:
    return list(dict.fromkeys(r.strip() for r in line.get("roles") or [] if isinstance(r, str) and r.strip()))


def _tab(tab: dict, off: set[str]) -> dict:
    if not off:
        return tab
    out = {**tab, "sections_off": []}
    if "posting" in off:
        out["location"] = {**(tab.get("location") or {}), "on": False}
    if "compensation" in off:
        out["compensation"] = {**(tab.get("compensation") or {}), "on": False}
    return out


def fold(data: dict) -> dict | None:
    """The document with its switches written onto its rows, or None when no section is off anywhere."""
    off = _off(data.get("sections_off"))
    tabs = data.get("by_role") or {}
    tab_off = {rid: _off(t.get("sections_off")) for rid, t in tabs.items() if isinstance(t, dict)}
    if not off and not any(tab_off.values()):
        return None
    out = {**data, "sections_off": []}
    if "posting" in off:
        out["location"] = {**(data.get("location") or {}), "on": False}
    if "compensation" in off:
        out["compensation"] = {**(data.get("compensation") or {}), "on": False}
    if "company" in off:
        out["employers_on"] = False
        out["employer_limit"] = False
    lines = []
    for line in data.get("other") or []:
        if not isinstance(line, dict):
            lines.append(line)
            continue
        section = line.get("section") or GATE_HOME.get(line.get("kind") or "rule", "description")
        roles = _roles(line)
        if not roles:
            lines.append({**line, "on": False} if section in off else line)
            continue
        active = [r for r in roles if section not in tab_off.get(r, ())]
        if len(active) == len(roles):
            lines.append(line)
        elif active:
            lines.append({**line, "roles": active})
        else:
            lines.append({**line, "on": False})
    out["other"] = lines
    if tabs:
        out["by_role"] = {rid: _tab(t, tab_off.get(rid, set())) if isinstance(t, dict) else t
                          for rid, t in tabs.items()}
    return out


def tick_rows(bind) -> int:
    """Add the next version of each owner's Hard pass that has a section off. Returns how many were added."""
    newest: dict[str, sa.Row] = {}
    for row in bind.execute(sa.select(versions.c.owner, versions.c.version, versions.c.data)
                            .where(versions.c.kind == "gates").order_by(versions.c.owner, versions.c.version)).all():
        newest[row.owner] = row
    added = 0
    for owner, row in newest.items():
        data = row.data if isinstance(row.data, dict) else json.loads(row.data)
        folded = fold(data)
        if folded is None:
            continue
        bind.execute(sa.insert(versions).values(
            id=uuid.uuid4(), owner=owner, kind="gates", version=row.version + 1, data=folded,
            saved_by=SAVED_BY, why=WHY, saved_at=datetime.now(UTC)))
        added += 1
    return added


def upgrade() -> None:
    tick_rows(op.get_bind())


def downgrade() -> None:
    pass
