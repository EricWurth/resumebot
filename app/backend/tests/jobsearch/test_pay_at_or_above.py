"""A pay line that says "at or above" counts its own amount (docs/PRD.md 30.6): `op` ">=" on an `above` amount line,
"<=" on a line that is not `above`. A line with no op stays strict. Every place that judges a pay tier agrees. Made-up
pay."""

from app import db
from app.jobsearch.fit import comp, scoring
from app.jobsearch.profile import schema as p
from app.jobsearch.profile import store as profile_store
from tests.support import OWNER, load_profile

LEVELS = [
    {"id": "high", "section": "compensation", "says": "Above 160", "points": 2, "amount": 160000, "checked_by": "app"},
    {"id": "mid", "section": "compensation", "says": "At or above 140", "points": 1, "amount": 140000,
     "checked_by": "app", "op": ">="},
]


def _profile(asks=(), groups=()) -> p.Profile:
    return p.Profile.model_validate({"scoring": {"asks": list(asks), "groups": list(groups)}})


def _row(members) -> dict:
    return {"id": "row-5", "kind": "best", "section": "compensation", "points": 0, "members": members}


def test_a_line_that_says_at_or_above_earns_its_own_amount_and_one_that_says_over_does_not():
    strict = p.Ask(id="s", says="x", amount=140000, points=1)
    at_least = p.Ask(id="a", says="x", amount=140000, points=1, op=">=")
    assert not scoring.pay_tier_met(strict, 140000) and scoring.pay_tier_met(at_least, 140000)
    assert scoring.pay_tier_met(at_least, 140001) and not scoring.pay_tier_met(at_least, 139999)


def test_an_under_line_that_says_at_most_counts_its_own_amount_and_a_mismatched_op_stays_strict():
    under = p.Ask(id="u", says="x", amount=100000, points=1, above=False)
    at_most = p.Ask(id="m", says="x", amount=100000, points=1, above=False, op="<=")
    odd = p.Ask(id="o", says="x", amount=100000, points=1, above=False, op=">=")
    assert not scoring.pay_tier_met(under, 100000) and scoring.pay_tier_met(at_most, 100000)
    assert not scoring.pay_tier_met(odd, 100000)


def test_a_likely_ask_of_exactly_the_amount_earns_the_at_or_above_point_in_a_first_match_row_and_not_the_strict_one():
    prof = _profile(groups=[_row(LEVELS)])
    assert [a.id for a in scoring.pay_tiers_met(140000, prof)] == ["mid"]
    assert comp.pay_points(140000, prof) == (1, "At or above 140")
    assert comp.pay_points(160000, prof) == (1, "At or above 140"), "above 160 stays strict"
    assert comp.pay_points(160001, prof)[0] == 2
    fit = scoring.compute({"asks": []}, prof, facts={"ask": 140000})
    assert fit["total"] == 1


def test_a_lone_ask_and_the_app_decided_answer_agree_with_the_tier():
    prof = _profile(asks=[LEVELS[1]])
    assert comp.pay_points(140000, prof) == (1, "At or above 140")
    fit = scoring.compute({"asks": []}, prof, facts={"ask": 140000})
    row = {a["id"]: a for a in fit["asks"]}["mid"]
    assert (row["answer"], row["by"]) == ("met", "app")


async def test_a_save_keeps_op_on_an_amount_line_and_a_changed_op_makes_a_new_version(js):
    async with db.session_factory()() as session:
        strict = [{**LEVELS[1]}]
        strict[0].pop("op")
        await load_profile(session, OWNER, scoring={"asks": strict})
        made = await profile_store.save(session, OWNER, "scoring", {"asks": [LEVELS[1]]}, by="test")
        assert made is not None, "only the op changed, and that is a new version"
        prof = await profile_store.current(session, OWNER)
        assert prof.scoring.asks[0].op == ">="
        assert comp.pay_points(140000, prof) == (1, "At or above 140")
