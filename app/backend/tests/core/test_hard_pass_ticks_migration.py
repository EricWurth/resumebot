"""Migration 0172 writes Hard pass's section switches onto its rows' ticks (docs/PRD.md 30.4, the owner, 2026-11-17/18),
and the app reads an old document by the same fold (`profile/gate_switches.py`). Faithful: every text and number is
unchanged, and what each tab checks is what the switches said. Everything here is made up."""

import copy
import importlib.util
import json

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.models import ProfileVersion
from app.jobsearch.profile import gate_switches
from app.jobsearch.profile import gates as pg

_path = db.BACKEND_DIR / "migrations" / "versions" / "0172_hard_pass_section_switches_to_ticks.py"
_spec = importlib.util.spec_from_file_location("migration_0172", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

OWNER = "tester"
PLACE = {"remote": {"on": True, "locations": ["Springdale"]}, "in_person": {"on": True, "locations": ["Oakfield"]}}
ROLE_PLACE = {"remote": {"on": True}, "hybrid": {"on": True, "locations": ["Lakeside"]}}
ROLES = [None, "builders", "makers", "plain", "unmatched"]
SWITCHES = [
    [],
    ["company"],
    ["posting"],
    ["compensation"],
    ["responsibilities", "description"],
    ["company", "posting", "description", "responsibilities", "qualifications", "preferred", "compensation"],
]


def line(id_: str, kind: str = "posting_age", section: str | None = None, roles: list[str] | None = None, **more):
    return {"id": id_, "kind": kind, **({"section": section} if section else {}), "roles": roles or [], **more}


def doc(**over) -> dict:
    base = {
        "sections_off": [], "location": PLACE, "compensation": {"amount": 90_000, "against": "minimum"},
        "employer_limit": True, "employer_names": ["globex"], "notes": [],
        "other": [
            line("age", days=30),
            line("no-pe", "employer_fact", fact="ownership", op="!=", value="pe"),
            line("travel", "rule", "responsibilities", text="Travel of 20% or more."),
            line("tight", "rule", "qualifications", roles=["builders"], text="Ten years asked."),
            line("shared", "rule", "description", roles=["builders", "makers"], text="A made-up sentence."),
            line("gone", "posting_age", roles=["makers"], days=7),
        ],
        "by_role": {
            "builders": {"sections_off": ["qualifications", "compensation"], "location": ROLE_PLACE,
                         "compensation": {"amount": 120_000}},
            "makers": {"sections_off": ["description", "posting"], "location": ROLE_PLACE},
            "plain": {"sections_off": [], "compensation": {"amount": 70_000}},
        },
    }
    return {**base, **copy.deepcopy(over)}


def old_verdict(d: dict) -> dict:
    """What the previous engine checked, read straight off the switches (not through the app's models): for All and for
    each role, which lines are checked and whether the work location, the pay and the employers are checked."""
    off = set(d["sections_off"])
    tabs = d["by_role"]
    out = {"all": {"location": "posting" not in off, "pay": "compensation" not in off,
                   "employers": "company" not in off, "limit": d["employer_limit"] and "company" not in off}}
    for rid, tab in tabs.items():
        out[rid] = {"location": "posting" not in tab["sections_off"], "pay": "compensation" not in tab["sections_off"]}
    for target in ROLES:
        mine = tabs.get(target) if target else None
        lines = []
        for g in d["other"]:
            section = g.get("section") or m.GATE_HOME[g["kind"]]
            if not g["roles"]:
                if section not in off:
                    lines.append(g["id"])
            elif target in g["roles"] and (mine is None or section not in mine["sections_off"]):
                lines.append(g["id"])
        out[f"lines:{target}"] = lines
    return out


def new_verdict(g: pg.GateSet) -> dict:
    """The same, read from the app's models (the ways and the amount are set in `doc`, so the switch is the whole of
    `checks_location` and `checks_pay`)."""
    out = {"all": {"location": g.location.on and g.section_on("posting"),
                   "pay": g.compensation.on and g.section_on("compensation"),
                   "employers": g.checks_employers(), "limit": g.limits_employers()}}
    for rid, tab in g.by_role.items():
        out[rid] = {"location": tab.location.on and tab.section_on("posting"),
                    "pay": tab.compensation.on and tab.section_on("compensation")}
    for target in ROLES:
        out[f"lines:{target}"] = [x.id for x in g.lines_for(target)]
    return out


def words_and_numbers(x):
    """Every string and number in the document, with the keys the fold writes left out."""
    if isinstance(x, dict):
        skipped = ("on", "roles", "sections_off", "employers_on", "employer_limit")
        return [(k, words_and_numbers(v)) for k, v in sorted(x.items()) if k not in skipped]
    if isinstance(x, list):
        return [words_and_numbers(v) for v in x]
    return x


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_app_checks_what_the_switches_said(off):
    d = doc(sections_off=off)
    assert new_verdict(pg.GateSet.model_validate(d)) == old_verdict(d)


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_migration_checks_what_the_switches_said(off):
    d = doc(sections_off=off)
    folded = m.fold(copy.deepcopy(d))
    assert folded is not None  # the made-up roles' own tabs always have a part off
    assert new_verdict(pg.GateSet.model_validate(folded)) == old_verdict(d)
    assert folded["sections_off"] == [] and all(t["sections_off"] == [] for t in folded["by_role"].values())


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_the_migration_and_the_app_fold_the_same_way(off):
    d = doc(sections_off=off)
    assert m.fold(copy.deepcopy(d)) == gate_switches.fold(copy.deepcopy(d))


@pytest.mark.parametrize("off", SWITCHES, ids=lambda s: "+".join(s) or "none")
def test_no_text_and_no_number_is_changed(off):
    d = doc(sections_off=off)
    folded = m.fold(copy.deepcopy(d))
    assert json.dumps(words_and_numbers(folded)) == json.dumps(words_and_numbers(d))


def test_a_line_naming_two_roles_keeps_only_the_roles_it_was_on_for():
    shared = next(x for x in m.fold(doc())["other"] if x["id"] == "shared")
    assert shared["roles"] == ["builders"] and "on" not in shared


def test_a_line_on_for_none_of_its_roles_is_unticked_and_keeps_its_roles():
    d = doc()
    d["other"].append(line("never", "rule", "description", roles=["makers"], text="x"))
    never = next(x for x in m.fold(d)["other"] if x["id"] == "never")
    assert never["on"] is False and never["roles"] == ["makers"]


def test_a_role_switch_never_unticks_a_line_of_all():
    folded = m.fold(doc(by_role={"makers": {"sections_off": ["description", "posting"]}}))
    assert all(x.get("on", True) for x in folded["other"] if not x["roles"])


def test_a_document_with_nothing_off_is_left_alone():
    quiet = doc(by_role={"plain": {"sections_off": []}})
    assert m.fold(quiet) is None
    assert gate_switches.fold(quiet) == quiet


def test_a_second_fold_changes_nothing():
    once = m.fold(doc(sections_off=["company", "posting"]))
    assert m.fold(once) is None and gate_switches.fold(once) == once


def test_an_old_page_saving_a_switch_cannot_leave_a_section_and_its_rows_disagreeing():
    g = pg.GateSet.model_validate(doc(sections_off=["posting", "company"], by_role={}))
    assert g.sections_off == []
    assert not g.location.on and not g.employers_on and not g.employer_limit
    ticks = {x.id: x.on for x in g.other}
    assert ticks["age"] is False and ticks["no-pe"] is False and ticks["travel"] is True


def _put(session, owner: str, number: int, data: dict, kind: str = "gates") -> None:
    session.add(ProfileVersion(owner=owner, kind=kind, version=number, data=data, saved_by="owner", why=""))


async def _gates(session, owner: str):
    return (await session.execute(select(ProfileVersion).where(ProfileVersion.owner == owner,
                                                               ProfileVersion.kind == "gates")
                                  .order_by(ProfileVersion.version))).scalars().all()


async def test_each_owners_newest_version_gets_one_new_version_and_old_ones_are_untouched(js):
    newest = doc(sections_off=["company"], by_role={})
    async with db.session_factory()() as session:
        _put(session, OWNER, 1, doc(sections_off=["posting"], by_role={}))
        _put(session, OWNER, 2, newest)
        _put(session, "quiet", 1, doc(by_role={}))
        _put(session, "other-kind", 1, doc(sections_off=["company"], by_role={}), kind="scoring")
        await session.commit()
    async with db.session_factory()() as session:
        assert await session.run_sync(lambda s: m.tick_rows(s.connection())) == 1
        await session.commit()
    async with db.session_factory()() as session:
        rows = await _gates(session, OWNER)
        assert [r.version for r in rows] == [1, 2, 3] and rows[1].data == newest
        assert rows[0].data["sections_off"] == ["posting"]
        assert rows[2].saved_by == "migration 0172" and rows[2].why and rows[2].data["sections_off"] == []
        assert rows[2].data["employers_on"] is False
        assert [r.version for r in await _gates(session, "quiet")] == [1]
        assert await _gates(session, "other-kind") == []
        assert await session.run_sync(lambda s: m.tick_rows(s.connection())) == 0
