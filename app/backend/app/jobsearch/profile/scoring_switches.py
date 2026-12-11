"""The seven section switches of Prioritization, folded onto the rows' own ticks (docs/PRD.md 30.6 and 30.9, the owner,
2026-11-17/18: one checklist, each row ticked). `Scoring.sections_off` is still read: the engine asks `section_on`. But
a document that names an off section is read as the same document with each row of that section unticked and the
switches empty, so a version stored before the ticks, a restored one or a save from an old page can never leave a
section and its rows disagreeing. The same fold is in migration 0173 (frozen there: a migration reads no app code).

What a switch does, and so what the fold keeps:
- All's `sections_off` governs the asks and groups that name no role, by their section, and the two rows of the graded
  requirements: Required items by Qualifications and Preferred items by Preferred (`Scoring.grades_required`,
  `grades_preferred`).
- A role's own `sections_off` (`by_role[id]`) governs only the asks and groups that name that role. It never suppresses
  an item of All's, which counts by All's switches alone.
- An item that names several roles counts for a posting matched to one of them when that role has no tab or its tab has
  the item's section on. One tick cannot say different things for two roles, so an item whose roles disagree keeps only
  the roles it is on for in `roles` (a group's statements follow it); an item that is on for none of its roles is
  unticked with its roles kept.
- A scoring that was never given the built-in Responsibilities ask is given it when it is read, and that ask lives in
  the Responsibilities section: with that section off in All it is made unticked, so it counts as it did.
No text and no number is changed; a row's `on`, an item's `roles`, the two requirement ticks and (for the case above)
the one built-in ask are the only things written."""

from pydantic import BaseModel

from app.jobsearch.profile import gate_words


def _plain(x):
    return x.model_dump() if isinstance(x, BaseModel) else x


def _off(ids) -> set[str]:
    return set(gate_words.in_order(ids, gate_words.SECTION_IDS))


def _roles(item: dict) -> list[str]:
    return list(dict.fromkeys(r.strip() for r in item.get("roles") or [] if isinstance(r, str) and r.strip()))


def _item(item: dict, off: set[str], tab_off: dict[str, set[str]]) -> dict:
    """One ask or group with the switches written onto it."""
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


def _built_in_unticked(data: dict) -> list[dict]:
    """The built-in Responsibilities ask, unticked, for a scoring that is about to be given it (see the top)."""
    from app.jobsearch.profile.scoring import built_in_asks
    ids = {a.get("id") for a in data.get("asks") or [] if isinstance(a, dict)}
    ids |= {g.get("id") for g in data.get("groups") or [] if isinstance(g, dict)}
    ids |= {m.get("id") for g in data.get("groups") or [] if isinstance(g, dict)
            for m in g.get("members") or [] if isinstance(m, dict)}
    return [{**a.model_dump(), "on": False} for a in built_in_asks({i for i in ids if isinstance(i, str)})]


def fold(data):
    """`data` (a Scoring's stored dict) with every off section written onto the rows, and the switches emptied. A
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
    asks = [_item(a, off, tab_off) if isinstance(a, dict) else a for a in (_plain(x) for x in data.get("asks") or [])]
    given = data.get("built_ins_given") or []
    if ("responsibilities" in off and "responsibilities" not in given
            and not any(isinstance(a, dict) and a.get("derived") == "responsibilities" for a in asks)):
        asks = [*asks, *_built_in_unticked(data)]
    out["asks"] = asks
    out["groups"] = [_item(g, off, tab_off) if isinstance(g, dict) else g
                     for g in (_plain(x) for x in data.get("groups") or [])]
    grade = _plain(data.get("grade_requirements"))
    if isinstance(grade, dict):
        out["grade_requirements"] = {
            **grade,
            "required_on": grade.get("required_on", True) and "qualifications" not in off,
            "preferred_on": grade.get("preferred_on", True) and "preferred" not in off}
    if tabs:
        out["by_role"] = {rid: {**t, "sections_off": []} if isinstance(t, dict) and tab_off.get(rid) else t
                          for rid, t in tabs.items()}
    return out
