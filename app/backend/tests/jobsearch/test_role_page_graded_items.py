"""The role page's graded items (docs/PRD.md 24.15c, the owner, 2026-12-11): an item that asks for years shows the
credit its years earn, and a duty that stands in for a posting with no qualifications is labelled a duty. Display
only. Everything here is made up."""

from types import SimpleNamespace

from app.jobsearch.pipeline.page import _with_graded_items

PROFILE = SimpleNamespace(scoring=SimpleNamespace(grade_requirements=SimpleNamespace(
    required_proven=2, required_transferable=0, required_unproven=-2,
    preferred_proven_or_transferable=1, preferred_unproven=0)))
ROW = [{"kind": "grade", "required": {"proven": 2, "transferable": 0, "unproven": 0},
        "responsibilities": None, "preferred": None}]


def _items(analysis: dict) -> list[dict]:
    row = _with_graded_items([dict(ROW[0])], SimpleNamespace(analysis=analysis), PROFILE)[0]
    return row["items"]


def test_an_item_with_years_shows_its_credit():
    got = _items({"required": [
        {"item": "Plans budgets", "class": "P", "by": "analyst", "from": ["m1"], "years_asked": 5, "years_have": 4},
        {"item": "Writes", "class": "P", "by": "analyst", "from": ["m1"]}]})
    assert got[0]["years"] == {"asked": 5, "have": 4, "credit": 0.89, "text": "4 of 5 years: 89%"}
    assert "years" not in got[1]


def test_years_show_no_credit_for_an_item_the_owner_classed_or_with_no_cited_line():
    got = _items({"required": [
        {"item": "A", "class": "P", "by": "owner", "from": ["m1"], "years_asked": 5, "years_have": 1},
        {"item": "B", "class": "U", "by": "analyst", "years_asked": 5, "years_have": 1}]})
    assert all("years" not in it for it in got)


def test_a_stand_in_duty_is_labelled_a_duty_and_an_ordinary_item_is_not():
    got = _items({"required": [{"item": "Runs the desk", "class": "P", "by": "analyst", "from_duties": True},
                               {"item": "A licence", "class": "P", "by": "analyst"}]})
    assert [it.get("duty") for it in got] == [True, None]
