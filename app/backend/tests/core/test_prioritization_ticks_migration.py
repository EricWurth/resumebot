"""Migration 0173 writes Prioritization's section switches onto its rows' ticks (docs/PRD.md 30.6 and 30.9, the owner,
2026-11-17/18), and the app reads an old document by the same fold (`profile/scoring_switches.py`). Faithful: every text
and number is unchanged, and what each tab counts is what the switches said. Everything here is made up."""

import copy
import importlib.util
import json

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.models import ProfileVersion
from app.jobsearch.profile import scoring as ps
from app.jobsearch.profile import scoring_switches
from tests.support import GRADED_ON

_path = db.BACKEND_DIR / "migrations" / "versions" / "0173_prioritization_section_switches_to_ticks.py"
_spec = importlib.util.spec_from_file_location("migration_0173", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

OWNER = "tester"
ROLES = [None, "builders", "makers", "plain", "unmatched"]
SWITCHES = [
    [],
    ["description"],
    ["qualifications"],
    ["preferred"],
    ["responsibilities", "description"],
    ["company", "posting", "description", "responsibilities", "qualifications", "preferred", "compensation"],
]


def ask(id_: str, section: str = "description", roles: list[str] | None = None, points: int = 2, **more) -> dict:
    return {"id": id_, "section": section, "roles": roles or [], "says": f"Made-up line {id_}", "points": points,
            **more}


def group(id_: str, section: str = "description", roles: list[str] | None = None) -> dict:
    return {"id": id_, "kind": "any", "section": section, "roles": roles or [], "points": 3,
            "members": [ask(f"{id_}-1", points=0), ask(f"{id_}-2", points=0)]}


def doc(**over) -> dict:
    base = {
        "sections_off": [], "built_ins_given": ["responsibilities"], "grade_requirements": GRADED_ON,
        "asks": [
            ask("a"), ask("b", "company"), ask("c", "responsibilities"), ask("d", "qualifications", ["builders"]),
            ask("shared", "description", ["builders", "makers"]), ask("gone", "preferred", ["makers"]),
            ask("pay", "compensation", points=1),
        ],
        "groups": [group("g"), group("g-q", "qualifications", ["builders", "makers"])],
        "by_role": {
            "builders": {"sections_off": ["qualifications", "compensation"]},
            "makers": {"sections_off": ["description", "preferred"]},
            "plain": {"sections_off": []},
        },
        "suggestions": [{"id": "s1", "kind": "any", "asks": ["a", "b"], "points": 1, "why": "made-up"}],
        "match_weight": 0.4, "notes": [],
    }
    return {**base, **copy.deepcopy(over)}


def old_verdict(d: dict) -> dict:
    """What the previous engine counted, read straight off the switches: for each tab, the ids of the asks and groups
    that count (an item counts for a role it names by that role's tab, and for no role by All's), and whether each
    graded side counts."""
    off = set(d["sections_off"])
    tabs = d["by_role"]
    out = {"required": bool(d["grade_requirements"]) and "qualifications" not in off,
           "preferred": bool(d["grade_requirements"]) and "preferred" not in off}
    for target in ROLES:
        mine = tabs.get(target) if target else None
        ids = []
        for it in [*d["asks"], *d["groups"]]:
            if not it["roles"]:
                counts = it["section"] not in off
            else:
                counts = target in it["roles"] and (mine is None or it["section"] not in mine["sections_off"])
            if counts:
                ids.append(it["id"])
        out[f"items:{target}"] = ids
    return out


def new_verdict(s: ps.Scoring) -> dict:
    out = {"required": s.grades_required(), "preferred": s.grades_preferred()}
    for target in ROLES:
        out[f"items:{target}"] = [
            it.id for it in [*s.asks, *s.groups]
            if s.item_on(it, target) and (not it.roles or target in it.roles)]
    return out


def words_and_numbers(x):
    """Every string and number in the document, with the keys the fold writes left out."""
    if isinstance(x, dict):
        skipped = ("on", "roles", "sections_off", "required_on", "preferred_on")
        return [(k, words_and_numbers(v)) for k, v in sorted(x.items()) if k not in skipped]
    if isinstance(x, list):
        return [words_and_numbers(v) for v in x]
    return x


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_app_counts_what_the_switches_said(off):
    d = doc(sections_off=off)
    scoring = ps.Scoring.model_validate(d)
    assert scoring.sections_off == [] and all(t.sections_off == [] for t in scoring.by_role.values())
    assert [a.id for a in scoring.asks] == [a["id"] for a in d["asks"]], "no ask is added or taken away"
    assert new_verdict(scoring) == old_verdict(d)


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_migration_counts_what_the_switches_said(off):
    d = doc(sections_off=off)
    folded = m.fold(copy.deepcopy(d))
    assert folded is not None  # the made-up roles' own tabs always have a part off
    assert new_verdict(ps.Scoring.model_validate(folded)) == old_verdict(d)
    assert folded["sections_off"] == [] and all(t["sections_off"] == [] for t in folded["by_role"].values())


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_migration_and_the_app_fold_the_same_way(off):
    d = doc(sections_off=off)
    assert m.fold(copy.deepcopy(d)) == scoring_switches.fold(copy.deepcopy(d))


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_no_text_and_no_number_is_changed(off):
    d = doc(sections_off=off)
    folded = m.fold(copy.deepcopy(d))
    assert json.dumps(words_and_numbers(folded)) == json.dumps(words_and_numbers(d))


def test_the_two_requirement_rows_follow_qualifications_and_preferred():
    grade = m.fold(doc(sections_off=["qualifications"]))["grade_requirements"]
    assert grade["required_on"] is False and grade["preferred_on"] is True
    grade = m.fold(doc(sections_off=["preferred"]))["grade_requirements"]
    assert grade["required_on"] is True and grade["preferred_on"] is False


def test_a_row_the_owner_already_unticked_stays_unticked():
    folded = m.fold(doc(sections_off=["preferred"], grade_requirements={**GRADED_ON, "required_on": False}))
    assert folded["grade_requirements"]["required_on"] is False


def test_a_scoring_with_no_graded_row_gets_none():
    assert m.fold(doc(sections_off=["preferred"], grade_requirements=None))["grade_requirements"] is None


def test_an_ask_naming_two_roles_keeps_only_the_roles_it_was_on_for():
    shared = next(x for x in m.fold(doc())["asks"] if x["id"] == "shared")
    assert shared["roles"] == ["builders"] and "on" not in shared


def test_a_group_naming_two_roles_takes_its_statements_with_it():
    row = next(x for x in m.fold(doc())["groups"] if x["id"] == "g-q")
    assert row["roles"] == ["makers"] and all(x["roles"] == ["makers"] for x in row["members"])
    loaded = next(g for g in ps.Scoring.model_validate(doc()).groups if g.id == "g-q")
    assert loaded.roles == ["makers"] and [x.roles for x in loaded.members] == [["makers"], ["makers"]]


def test_an_ask_on_for_none_of_its_roles_is_unticked_and_keeps_its_roles():
    never = next(x for x in m.fold(doc())["asks"] if x["id"] == "gone")
    assert never["on"] is False and never["roles"] == ["makers"]


def test_a_role_switch_never_unticks_an_ask_of_all():
    folded = m.fold(doc(by_role={"makers": {"sections_off": ["description", "preferred"]}}))
    assert all(x.get("on", True) for x in folded["asks"] if not x["roles"])
    assert all(x.get("on", True) for x in folded["groups"] if not x["roles"])


def test_the_built_in_ask_of_a_scoring_never_given_it_is_made_unticked_when_responsibilities_is_off():
    d = doc(sections_off=["responsibilities"], built_ins_given=[])
    folded = m.fold(copy.deepcopy(d))
    built = [a for a in folded["asks"] if a.get("derived") == "responsibilities"]
    assert len(built) == 1 and built[0]["on"] is False
    assert ps.Scoring.model_validate(folded) == ps.Scoring.model_validate(scoring_switches.fold(copy.deepcopy(d)))
    loaded = ps.Scoring.model_validate(d)
    assert [a.on for a in loaded.asks if a.derived == "responsibilities"] == [False]


def test_a_document_with_nothing_off_is_left_alone():
    quiet = doc(by_role={"plain": {"sections_off": []}})
    assert m.fold(quiet) is None
    assert scoring_switches.fold(quiet) == quiet


def test_a_second_fold_changes_nothing():
    once = m.fold(doc(sections_off=["qualifications", "preferred"]))
    assert m.fold(once) is None and scoring_switches.fold(once) == once


def test_an_old_page_saving_a_switch_cannot_leave_a_section_and_its_rows_disagreeing():
    s = ps.Scoring.model_validate(doc(sections_off=["description", "qualifications"], by_role={}))
    assert s.sections_off == []
    ticks = {a.id: a.on for a in s.asks}
    assert ticks["a"] is False and ticks["b"] is True and ticks["d"] is True, "d names a role that has no tab"
    assert not s.grades_required() and s.grades_preferred()


def test_an_id_that_is_no_section_is_still_refused():
    with pytest.raises(ValueError, match="sections_off"):
        ps.Scoring.model_validate({"sections_off": ["somewhere"]})


def _put(session, owner: str, number: int, data: dict, kind: str = "scoring") -> None:
    session.add(ProfileVersion(owner=owner, kind=kind, version=number, data=data, saved_by="owner", why=""))


async def _versions(session, owner: str, kind: str = "scoring"):
    return (await session.execute(select(ProfileVersion).where(ProfileVersion.owner == owner,
                                                               ProfileVersion.kind == kind)
                                  .order_by(ProfileVersion.version))).scalars().all()


async def test_each_owners_newest_version_gets_one_new_version_and_old_ones_are_untouched(js):
    newest = doc(sections_off=["qualifications"], by_role={})
    async with db.session_factory()() as session:
        _put(session, OWNER, 1, doc(sections_off=["description"], by_role={}))
        _put(session, OWNER, 2, newest)
        _put(session, "quiet", 1, doc(by_role={}))
        _put(session, "other-kind", 1, doc(sections_off=["qualifications"], by_role={}), kind="gates")
        await session.commit()
    async with db.session_factory()() as session:
        assert await session.run_sync(lambda s: m.tick_rows(s.connection())) == 1
        await session.commit()
    async with db.session_factory()() as session:
        rows = await _versions(session, OWNER)
        assert [r.version for r in rows] == [1, 2, 3] and rows[1].data == newest
        assert rows[0].data["sections_off"] == ["description"]
        assert rows[2].saved_by == "migration 0173" and rows[2].why and rows[2].data["sections_off"] == []
        assert rows[2].data["grade_requirements"]["required_on"] is False
        assert [r.version for r in await _versions(session, "quiet")] == [1]
        assert await _versions(session, "other-kind") == []
        assert await session.run_sync(lambda s: m.tick_rows(s.connection())) == 0
