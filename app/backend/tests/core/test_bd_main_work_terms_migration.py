"""Migration 0174 writes Leads business development and Main work onto the terms gate (docs/PRD.md 30.12 and 46.4, the
owner, 2026-11-18), and the app reads an old Main work line as the same gate (`profile/gates._as_terms`). Faithful: the
words the code searched for are the gate's terms, both gates search the whole posting with the Claude check on, and no
other line, id or word changes. Everything here is made up."""

import copy
import importlib.util
import re

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.measures import dials
from app.jobsearch.models import ProfileVersion
from app.jobsearch.profile import gates as pg

_path = db.BACKEND_DIR / "migrations" / "versions" / "0174_bd_and_main_work_terms_gates.py"
_spec = importlib.util.spec_from_file_location("migration_0174", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

OWNER = "tester"

#: The pattern the code searched with until 2.13.0 (`gating/posting_facts.py`), kept here only to show the terms read
#: the same sentences.
OLD_PATTERN = re.compile(
    r"\bsales\b|\bselling\b|business[\s-]+development|\bbiz[\s-]?dev\b|\bnew[\s-]+business\b|\bquotas?\b|\bbookings?\b|"
    r"\b(?:sales|business|revenue|deal|client|customer|prospect|opportunity|account)\s+pipelines?\b|"
    r"\brevenue\s+(?:targets?|goals?)\b|\bnew[\s-]+(?:clients?|customers?|accounts?|logos?)\b|"
    r"\bclos(?:e|es|ed|ing)\s+(?:\w+\s+){0,2}?(?:deals?|sales?|business|contracts?)\b", re.I)

WORDS = "wheelwrighting, harbor ledgering"
MAIN_WORK = {"id": "dial-main-work-must", "kind": "job_fact", "section": "posting", "on": True, "fact": "main_work",
             "op": "excludes", "value": WORDS, "roles": []}
BD_NO = {"id": "dial-business-development-must", "kind": "job_fact", "section": "posting", "on": True,
         "fact": "leads_bd", "op": "in", "value": "no", "roles": []}
BD_YES = {**BD_NO, "id": "bd-yes", "value": "yes"}
TITLE = {"id": "title", "kind": "job_fact", "section": "posting", "fact": "title", "op": "excludes", "value": "intern"}
AGE = {"id": "age", "kind": "posting_age", "section": "posting", "days": 30}
RULE = {"id": "rule", "kind": "rule", "section": "description", "text": "A made-up sentence. Verify: nothing."}


def doc(*lines: dict, **over) -> dict:
    return {"sections_off": [], "location": {"on": True}, "other": copy.deepcopy(list(lines)), "by_role": {},
            "notes": [], **over}


def line(converted: dict, id_: str) -> dict:
    return next(x for x in converted["other"] if x["id"] == id_)


@pytest.mark.parametrize("sentence", [
    "You will sell new business to the region.", "Own the sales pipeline.", "Carry a quota every quarter.",
    "Meet the bookings target.", "Win new clients and new accounts.", "Responsible for closing deals.",
    "Close sales with new customers.", "Hit the revenue target.", "Grow the revenue goals of the team.",
    "Own business development for the area.", "Support biz-dev and bizdev work.", "Help win new logos.",
    "Build a prospect pipeline.", "Lead selling to the public sector.", "Closed contracts last year.",
    "Plan and run the programs.", "Report on the data pipeline.", "Drive revenue growth and expand the customer base.",
    "Salesmanship is valued.", "We value a bookkeeping habit.", "Quotation marks matter.",
])
def test_the_terms_read_the_sentences_the_code_pattern_read(sentence):
    assert bool(dials.title_hits(sentence, ",".join(m.BD_TERMS))) == bool(OLD_PATTERN.search(sentence))


def test_the_one_wording_the_terms_cannot_say_is_a_gap_of_words_in_closing_a_deal():
    assert OLD_PATTERN.search("Close all the deals.")
    assert not dials.title_hits("Close all the deals.", ",".join(m.BD_TERMS))
    assert dials.title_hits("Close deals every month.", ",".join(m.BD_TERMS))


def test_main_work_becomes_a_terms_gate_with_its_words_the_whole_posting_and_the_claude_check_on():
    converted = m.convert(doc(MAIN_WORK))
    gate = line(converted, "dial-main-work-must")
    assert gate == {"id": "dial-main-work-must", "kind": "posting_terms", "section": "description", "on": True,
                    "fact": "main_work", "roles": [], "part": "description",
                    "terms": ["wheelwrighting", "harbor ledgering"], "claude_check": True}


def test_leads_business_development_that_stops_a_role_gets_the_code_list_as_its_terms():
    gate = line(m.convert(doc(BD_NO)), "dial-business-development-must")
    assert gate["kind"] == "posting_terms" and gate["fact"] == "leads_bd" and gate["part"] == "description"
    assert gate["terms"] == m.BD_TERMS and gate["claude_check"] is True
    assert "op" not in gate and "value" not in gate


def test_a_must_that_wants_business_development_stays_and_gets_the_list_so_the_roles_it_reads_are_unchanged():
    gate = line(m.convert(doc(BD_YES)), "bd-yes")
    assert gate["kind"] == "job_fact" and gate["op"] == "in" and gate["value"] == "yes" and gate["terms"] == m.BD_TERMS


def test_every_other_line_every_id_and_every_other_key_is_unchanged():
    d = doc(TITLE, MAIN_WORK, AGE, BD_NO, RULE, location={"on": False}, by_role={"a": {"sections_off": []}},
            notes=[{"id": "n"}])
    converted = m.convert(copy.deepcopy(d))
    assert [x["id"] for x in converted["other"]] == [x["id"] for x in d["other"]]
    for same in ("title", "age", "rule"):
        assert line(converted, same) == line(d, same)
    assert {k: v for k, v in converted.items() if k != "other"} == {k: v for k, v in d.items() if k != "other"}


@pytest.mark.parametrize("lines", [(), (TITLE, AGE, RULE)], ids=["no lines", "no dial line"])
def test_a_document_with_neither_dial_gets_nothing(lines):
    assert m.convert(doc(*lines)) is None


def test_a_second_run_changes_nothing():
    once = m.convert(doc(MAIN_WORK, BD_NO, BD_YES))
    assert m.convert(once) is None


def test_the_app_loads_what_the_migration_wrote_and_the_old_main_work_line_as_the_same_gate():
    converted = m.convert(doc(MAIN_WORK, BD_NO, BD_YES))
    loaded = pg.GateSet.model_validate(converted)
    by_id = {g.id: g for g in loaded.other}
    assert pg.GateSet.model_validate(doc(MAIN_WORK)).other[0].model_dump() == by_id["dial-main-work-must"].model_dump()
    main, bd, yes = by_id["dial-main-work-must"], by_id["dial-business-development-must"], by_id["bd-yes"]
    assert (main.dial_fact, bd.dial_fact, yes.dial_fact) == ("main_work", "leads_bd", None)
    assert main.section == bd.section == "description" and main.claude_check and bd.claude_check
    assert yes.kind == "job_fact" and yes.terms == m.BD_TERMS
    assert loaded.model_dump()["other"] == pg.GateSet.model_validate(loaded.model_dump()).model_dump()["other"]


def test_an_old_page_saving_the_business_development_line_leaves_a_gate_with_no_terms_for_the_user_to_list():
    gate = pg.Gate.model_validate(BD_NO)
    assert gate.dial_fact == "leads_bd" and gate.terms == [] and gate.claude_check and gate.part == "description"


def _put(session, owner: str, number: int, data: dict, kind: str = "gates") -> None:
    session.add(ProfileVersion(owner=owner, kind=kind, version=number, data=data, saved_by="owner", why=""))


async def _gates(session, owner: str):
    return (await session.execute(select(ProfileVersion).where(ProfileVersion.owner == owner,
                                                               ProfileVersion.kind == "gates")
                                  .order_by(ProfileVersion.version))).scalars().all()


async def test_each_owners_newest_version_gets_one_new_version_and_old_ones_are_untouched(js):
    newest = doc(MAIN_WORK, BD_NO)
    async with db.session_factory()() as session:
        _put(session, OWNER, 1, doc(TITLE))
        _put(session, OWNER, 2, newest)
        _put(session, "quiet", 1, doc(TITLE, AGE))
        _put(session, "other-kind", 1, doc(MAIN_WORK), kind="scoring")
        await session.commit()
    async with db.session_factory()() as session:
        assert await session.run_sync(lambda s: m.write_terms(s.connection())) == 1
        await session.commit()
    async with db.session_factory()() as session:
        rows = await _gates(session, OWNER)
        assert [r.version for r in rows] == [1, 2, 3] and rows[1].data == newest
        assert rows[2].saved_by == "migration 0174" and rows[2].why
        assert line(rows[2].data, "dial-main-work-must")["terms"] == ["wheelwrighting", "harbor ledgering"]
        assert [r.version for r in await _gates(session, "quiet")] == [1]
        assert await _gates(session, "other-kind") == []
        assert await session.run_sync(lambda s: m.write_terms(s.connection())) == 0
