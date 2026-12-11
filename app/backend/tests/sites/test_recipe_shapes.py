"""The recipe the scout writes and the recipe the app reads are one contract (docs/PRD.md path 29.2): the scout is sent
the shapes generated from the schema (`skills.recipe_shapes`), the template's examples parse, and the doors refuse a
kind the night's fetcher cannot run."""

import json
import re

import pytest

from app import db
from app.harness import instructions as hi
from app.sites import recipe_ops, skills, tools
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.support import OWNER

HOST = "careers.example.test"
#: One valid recipe of each kind the fetcher cannot run (browser is the owner's browser session's).
POSTING = {"kind": "posting", "host": HOST, "url_pattern": rf"https://{HOST}/job/(?P<ext_id>R-\d+)",
           "detail": {"url": f"https://{HOST}/api/{{ext_id}}", "description": "body"}}
PAGE = {"kind": "page", "url": f"https://{HOST}/jobs", "links": "a.job"}
HTML_POSTING = {"kind": "html_posting", "host": HOST, "url_pattern": rf"https://{HOST}/job/\d+", "jsonld": True}
NOT_RUN = {"posting": POSTING, "page": PAGE, "html_posting": HTML_POSTING}


def _literal(model, field: str) -> list[str]:
    return list(model.model_fields[field].annotation.__args__)


def test_recipe_shapes_lists_every_paging_value_from_the_schema():
    shapes = skills.recipe_shapes()
    paging = shapes["parts"]["Paging"]
    values = _literal(skills.Paging, "param")
    assert values == ["offset", "page", "cursor"]
    for value in values:
        assert value in paging
    assert shapes["placeholders"] == list(skills.PLACEHOLDERS)
    assert shapes["search_blanks"] == list(skills.BLANKS)
    assert shapes["posting_fields"] == list(skills.FIELDS)
    assert shapes["transform_ops"] == _literal(recipe_ops.Transform, "op")
    assert set(shapes["recipes"]) == {"adapter", "request", "list_page"}
    assert {"Paging", "Detail", "DetailPart", "Limits", "Since", "SinceChoice", "Transform"} <= set(shapes["parts"])
    text = json.dumps(shapes)
    for recorded in skills._RECORDED:
        assert recorded not in text


def test_recipe_shapes_say_the_sites_own_name_goes_in_name():
    paging = skills.recipe_shapes()["parts"]["Paging"]
    assert "always" in paging and "site's own" in paging and "name" in paging


def test_recipe_shapes_stay_small():
    assert len(json.dumps(skills.recipe_shapes())) < 3_200


async def test_reading_site_skill_brings_the_shapes_and_no_other_document_does(js, example_world):  # noqa: F811
    async with db.session_factory()() as session:
        skill = await tools.doc_read(session, OWNER, "site.skill")
        other = await tools.doc_read(session, OWNER, "site.read")
    assert skill["recipe_shapes"] == skills.recipe_shapes()
    assert "recipe_shapes" not in other


def test_every_example_in_the_skill_template_parses():
    text = hi.read("templates", "site.skill")
    examples = [json.loads(m) for m in re.findall(r"^`(\{\"kind\".*\})`$", text, flags=re.M)]
    assert {e["kind"] for e in examples} >= {"adapter", "request", "list_page"}
    for example in examples:
        if example["kind"] == "adapter":
            assert set(example) <= set(skills.AdapterRecipe.model_fields)
        else:
            skills.parse_recipe(example)


def test_the_template_leaves_the_value_lists_to_the_shapes():
    text = hi.read("templates", "site.skill")
    assert "recipe_shapes" in text and "`cursor`" in text and "embedded" in text
    assert "`offset` (counts" not in text


def test_the_example_recipes_of_the_unrunnable_kinds_are_valid():
    for kind, recipe in NOT_RUN.items():
        assert skills.parse_recipe(recipe).kind == kind
        assert kind not in skills.TRY_KINDS


@pytest.mark.parametrize("kind", sorted(NOT_RUN))
def test_refuse_untried_names_what_to_write(kind):
    from app.sites.base import PlanEngineError

    with pytest.raises(PlanEngineError) as caught:
        skills.refuse_untried(skills.parse_recipe(NOT_RUN[kind]))
    text = f"{caught.value} {caught.value.how_to_fix}"
    assert kind in text and "list_page" in text and "needs_browser" in text
