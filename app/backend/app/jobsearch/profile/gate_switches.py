"""The seven section switches of Hard pass, folded onto the rows' own ticks (docs/PRD.md 30.4, the owner, 2026-11-17/18:
"a role is stopped when any ticked row fails"). `GateSet.sections_off` is still read: the engine asks `section_on`. But
a document that names an off section is read as the same document with each row of that section unticked and the
switches empty, so a version stored before the ticks, a restored one or a save from an old page can never leave a
section and its rows disagreeing. The same fold is in migration 0172 (frozen there: a migration reads no app code).

What a switch does, and so what the fold keeps:
- All's `sections_off` governs All's own parts: the work location (Job posting), the lowest pay (Compensation), the
  employers gated on their own records with the names and the open-application limit (Company), and every line of
  `other` that names no role, by the line's section.
- A role's own `sections_off` (`by_role[id]`) governs only that role's own items: its work location and pay, and the
  lines that name it (`Gate.roles`). It never suppresses a line of All, which `lines_for` takes by All's switches alone.
- A line that names several roles is on for a posting matched to one role when that role has no tab or its tab has the
  line's section on. One tick cannot say different things for two roles, so a line whose roles disagree keeps only the
  roles it is on for in `roles`; a line that is on for none is unticked with its roles kept.
No text and no number is changed; the row's `on` and the line's `roles` are the only fields written."""

from pydantic import BaseModel

from app.jobsearch.profile import gate_words


def _plain(x):
    return x.model_dump() if isinstance(x, BaseModel) else x


def _off(ids) -> set[str]:
    return set(gate_words.in_order(ids, gate_words.SECTION_IDS))


def _ticked_off(part) -> dict:
    return {**(_plain(part) or {}), "on": False}


def _roles(line: dict) -> list[str]:
    return list(dict.fromkeys(r.strip() for r in line.get("roles") or [] if isinstance(r, str) and r.strip()))


def fold(data):
    """`data` (a GateSet's stored dict) with every off section written onto the rows, and the switches emptied. A
    document with no section off is returned as it came."""
    if not isinstance(data, dict):
        return data
    if any(i not in gate_words.SECTION_IDS for i in data.get("sections_off") or [] if isinstance(i, str)):
        return data  # an id that is no section: left for the field to refuse
    off = _off(data.get("sections_off"))
    tabs = {rid: _plain(t) for rid, t in (data.get("by_role") or {}).items()}
    tab_off = {rid: _off(t.get("sections_off")) for rid, t in tabs.items() if isinstance(t, dict)}
    if not off and not any(tab_off.values()):
        return data
    out = {**data, "sections_off": []}
    if "posting" in off:
        out["location"] = _ticked_off(data.get("location"))
    if "compensation" in off:
        out["compensation"] = _ticked_off(data.get("compensation"))
    if "company" in off:
        out["employers_on"] = False
        out["employer_limit"] = False
    lines = []
    for raw in data.get("other") or []:
        line = _plain(raw)
        if not isinstance(line, dict):
            lines.append(raw)
            continue
        section = line.get("section") or gate_words.GATE_HOME.get(line.get("kind") or "rule", "description")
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
        out["by_role"] = {rid: _fold_tab(t, tab_off.get(rid, set())) for rid, t in tabs.items()}
    return out


def _fold_tab(tab, off: set[str]):
    if not off or not isinstance(tab, dict):
        return tab
    out = {**tab, "sections_off": []}
    if "posting" in off:
        out["location"] = _ticked_off(tab.get("location"))
    if "compensation" in off:
        out["compensation"] = _ticked_off(tab.get("compensation"))
    return out
