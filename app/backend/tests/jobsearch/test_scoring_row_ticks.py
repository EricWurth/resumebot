"""Each row of Prioritization has its own tick (the owner, 2026-11-17/18: one checklist, a row counts when it is
ticked; docs/PRD.md 30.6, 30.9). An unticked ask, row or graded side counts for nothing: no points earned and none
possible. A document saved before the ticks reads as on, and a new graded weight cannot be negative. Made-up lines."""

from app.jobsearch.fit import scoring
from app.jobsearch.profile import schema as p
from app.jobsearch.profile import scoring as ps
from app.jobsearch.profile import store as profile_store
from tests.support import GRADED_ON


def _ask(ident: str, points: int, **more) -> dict:
    return {"id": ident, "section": "description", "says": f"Made-up line {ident}", "points": points, **more}


def _profile(scoring_doc: dict) -> p.Profile:
    return p.Profile.model_validate({"scoring": {"built_ins_given": ["responsibilities"], **scoring_doc}})


def _answers(*ids: str) -> dict:
    return {"asks": [{"id": i, "answer": "met", "evidence": f"made-up evidence for {i}"} for i in ids]}


def test_an_old_document_reads_every_row_as_ticked():
    scoring_doc = ps.Scoring.model_validate({"asks": [_ask("a", 2)], "groups": [
        {"id": "g", "kind": "any", "points": 1, "members": [_ask("m1", 0), _ask("m2", 0)]}],
        "grade_requirements": GRADED_ON})
    assert scoring_doc.asks[0].on and scoring_doc.groups[0].on
    assert scoring_doc.grade_requirements.required_on and scoring_doc.grade_requirements.preferred_on


def test_an_unticked_ask_earns_nothing_and_leaves_what_a_role_can_earn():
    prof = _profile({"asks": [_ask("a", 2), _ask("b", 3, on=False)]})
    assert scoring.possible(prof) == 2
    result = scoring.compute(_answers("a"), prof)
    assert result["possible"] == 2 and result["earned"] == 2
    assert [a.id for a in prof.asks_for(None)] == ["a"]


def test_an_unticked_row_takes_its_statements_with_it_and_its_answers_are_set_aside():
    row = {"id": "g", "kind": "any", "points": 4, "on": False, "members": [_ask("m1", 0), _ask("m2", 0)]}
    prof = _profile({"asks": [_ask("a", 2)], "groups": [row]})
    assert scoring.possible(prof) == 2
    ticked = _profile({"asks": [_ask("a", 2)], "groups": [{**row, "on": True}]})
    assert scoring.possible(ticked) == 6


def test_a_tick_and_its_section_switch_must_both_be_on():
    prof = _profile({"asks": [_ask("a", 2), _ask("b", 3)], "sections_off": ["description"]})
    assert scoring.possible(prof) == 0, "the section switch is still read beside the tick"


def test_each_graded_side_counts_only_with_its_own_tick():
    both = _profile({"grade_requirements": GRADED_ON})
    assert scoring.grading_best(both)["required"] > 0 and scoring.grading_best(both)["preferred"] > 0
    assert both.scoring.grades_required() and both.scoring.grades_preferred()
    no_required = _profile({"grade_requirements": {**GRADED_ON, "required_on": False}})
    assert not no_required.scoring.grades_required() and no_required.scoring.grades_preferred()
    assert scoring.grading_best(no_required)["required"] == 0 and scoring.grading_best(no_required)["preferred"] > 0
    no_preferred = _profile({"grade_requirements": {**GRADED_ON, "preferred_on": False}})
    assert no_preferred.scoring.grades_required() and not no_preferred.scoring.grades_preferred()
    assert scoring.grading_best(no_preferred)["preferred"] == 0


def test_a_new_negative_graded_weight_is_refused_and_a_stored_one_is_let_through_unchanged():
    kept = {"grade_requirements": {**GRADED_ON, "required_unproven": -2}}
    assert profile_store.negative_lines("scoring", kept) == ["grade_requirements.required_unproven"]
    assert profile_store.negative_lines("scoring", kept, kept) == [], "already stored with the same number"
    changed = {"grade_requirements": {**GRADED_ON, "required_unproven": -5}}
    assert profile_store.negative_lines("scoring", changed, kept) == ["grade_requirements.required_unproven"]
    assert profile_store.negative_lines("scoring", {"grade_requirements": {**GRADED_ON, "required_unproven": 0}}) == []
