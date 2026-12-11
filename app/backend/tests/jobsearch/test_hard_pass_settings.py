"""The three Hard pass settings that were fixed in code and now sit on the screen (the owner, 2026-11-19; docs/PRD.md
30.2 and 30.4): what a posting that states no way of working is taken as, the currency pay is read in, and whether a
role is closed when the employer takes its posting down. Each defaults to what the code did before. Every name, place
and figure here is made up."""

import copy
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import posting_facts
from app.jobsearch.measures.pay_place import (
    ASSUMED_WAY_WORDS,
    CURRENCIES,
    Gates,
    assumed_way_words,
    hourly_range,
    parse_comp_text,
    role_facts,
)
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import quiet
from app.jobsearch.pipeline import row as role_row
from app.jobsearch.profile import gates as profile_gates
from app.jobsearch.profile.schema import Profile
from app.jobsearch.profile.views import engine_gates
from app.models.work import TrailEvent
from tests.jobsearch.test_onsite_unless_stated import GATES, _line, _world
from tests.support import OWNER, PROFILE, load_profile

TODAY = datetime(2026, 11, 19, tzinfo=UTC).date()


# --- the way a posting that states none is taken as ------------------------------------------------------------------


def test_a_profile_stored_without_the_settings_loads_with_what_the_code_did_before():
    gates = profile_gates.GateSet.model_validate({})
    assert (gates.assumed_way, gates.pay_currency, gates.close_when_posting_gone) == ("onsite", "USD", True)
    plain = engine_gates(Profile.model_validate({"gates": {}}))
    assert (plain.assumed_way, plain.pay_currency) == ("onsite", "USD")


def test_an_unknown_or_blank_currency_loads_as_us_dollars_and_a_listed_one_is_kept():
    for stored, kept in [("", "USD"), ("zzz", "USD"), (None, "USD"), ("eur", "EUR"), ("GBP", "GBP")]:
        assert profile_gates.GateSet.model_validate({"pay_currency": stored}).pay_currency == kept


def test_the_gates_the_process_compares_carry_the_settings_of_all_and_of_a_role_tab():
    profile = Profile.model_validate({"gates": {
        "assumed_way": "remote", "pay_currency": "GBP",
        "by_role": {"r1": {"compensation": {"amount": 50_000, "against": "maximum"}}}}})
    gates = engine_gates(profile)
    assert (gates.assumed_way, gates.pay_currency) == ("remote", "GBP")
    own = gates.by_role["r1"]
    assert (own.assumed_way, own.pay_currency) == ("remote", "GBP")
    assert "£50,000" in own.says["compensation"]


@pytest.mark.parametrize(("way", "place", "result", "words"), [
    ("onsite", "Riverton, OH", gating.FAIL, ASSUMED_WAY_WORDS),  # today's behaviour, unchanged
    ("remote", "Riverton, OH", gating.PASS, "remote assumed"),  # remote is open anywhere
    ("hybrid", "Oakfield, OH", gating.PASS, "hybrid assumed"),  # a hybrid place
    ("hybrid", "Riverton, OH", gating.FAIL, "hybrid assumed"),  # none of the owner's places
    ("unknown", "Riverton, OH", gating.UNKNOWN, "check it"),  # held, never a pass or a fail
    ("unknown", "Fairview, OH", gating.UNKNOWN, "check it"),  # even where on site would pass
])
async def test_a_posting_that_states_no_way_is_judged_as_the_owner_chose(js, way, place, result, words):
    await _world("role", place, gates={**copy.deepcopy(GATES), "assumed_way": way})
    line = await _line()
    assert line.result == result
    assert words in line.fact and place in line.fact


async def test_a_stated_way_is_never_replaced_by_the_owners_assumed_one(js):
    await _world("role", "Riverton, OH", gates={**copy.deepcopy(GATES), "assumed_way": "unknown"})
    line = await _line(move_type="hybrid")
    assert line.result == gating.FAIL and "check it" not in line.fact


def test_the_words_of_an_assumed_way_name_the_way():
    assert assumed_way_words("onsite") == ASSUMED_WAY_WORDS
    assert assumed_way_words("remote").startswith("remote assumed")
    assert assumed_way_words("unknown") == "way of working not stated: check it"


# --- the currency pay is read in -------------------------------------------------------------------------------------


def test_us_dollars_are_read_as_before_and_other_money_is_left_as_posted():
    assert parse_comp_text("$120,000 - $160,000") == (120_000, 160_000)
    assert parse_comp_text("USD 40 - 50 an hour") == (83_200, 104_000)
    assert parse_comp_text("€80,000 - €100,000") == (None, None)
    assert parse_comp_text("C$90,000") == (None, None), "Canadian dollars are no US dollars"
    assert parse_comp_text("$90,000 CAD") == (None, None)


@pytest.mark.parametrize(("code", "text", "years"), [
    ("EUR", "€80,000 - €100,000", (80_000, 100_000)),
    ("EUR", "EUR 70K-90K", (70_000, 90_000)),
    ("GBP", "£60,000 to £75,000", (60_000, 75_000)),
    ("CAD", "C$85,000 - C$105,000", (85_000, 105_000)),
    ("CAD", "$85,000 - $105,000", (85_000, 105_000)),  # a plain dollar is the owner's own where they chose a dollar
    ("EUR", "$85,000 - $105,000", (None, None)),  # a dollar is no euro
    ("EUR", "£60,000", (None, None)),
    ("USD", "£60,000", (None, None)),
    ("CAD", "US$90,000", (None, None)),
    ("GBP", "£30 an hour", (62_400, 62_400)),
])
def test_pay_in_the_chosen_currency_is_read_and_pay_in_another_is_not(code, text, years):
    assert parse_comp_text(text, currency=code) == years


def test_every_listed_currency_is_read_by_its_own_mark():
    for code, cur in CURRENCIES.items():
        assert parse_comp_text(f"{cur.sign.strip()}80,000", currency=code) == (80_000, 80_000), code


def test_the_card_shows_the_currencys_own_sign_and_us_dollars_as_before():
    assert role_row._pay_words("€80,000 - €100,000", "Program Manager", "EUR") == "€80K–€100K"
    assert role_row._pay_words("£70 - £75 an hour", "Program Manager", "GBP") == "£70–£75 an hour"
    assert role_row._pay_words("$80,000 - $100,000", "Program Manager") == "$80K–$100K"
    assert role_row._pay_words("€80,000 - €100,000", "Program Manager") == "€80,000 - €100,000", (
        "pay in another currency than the owner's stays as it was posted")
    assert hourly_range("€70 - €75 an hour") is None and hourly_range("€70 - €75 an hour", "EUR") == (70.0, 75.0)


def test_the_pay_a_posting_text_states_is_read_in_the_owners_currency():
    text = "Compensation\nThe salary range is €80,000 - €100,000 a year."
    found, bands = posting_facts.pay_from_text(text, "EUR")
    assert found is not None and found.value == "€80,000-€100,000"
    assert [b[:2] for b in bands] == [(80_000, 100_000)]
    assert posting_facts.pay_from_text(text) == (None, []), "US dollars read no euro"
    assert posting_facts.extract(text, currency="EUR").bands[0][:2] == (80_000, 100_000)


def test_the_sentence_of_the_pay_gate_uses_the_currencys_sign():
    comp = profile_gates.Compensation(amount=95_000, against="ask")
    assert profile_gates.compensation_says(comp) == "Pay must be at least $95,000 a year, on the estimated ask."
    assert profile_gates.compensation_says(comp, "EUR") == "Pay must be at least €95,000 a year, on the estimated ask."


@pytest.mark.parametrize(("code", "comp", "stored", "judged"), [
    ("USD", "$80,000 - $90,000", {}, 90_000),  # today's behaviour: the posted maximum is compared with the floor
    ("USD", "$120,000 - $130,000", {}, 130_000),
    ("USD", "€80,000 - €90,000", {}, None),  # left as posted: nothing is compared
    ("USD", "C$80,000", {"comp_min": 80_000, "comp_max": 80_000}, None),  # even where a figure was stored
    ("EUR", "€80,000 - €90,000", {}, 90_000),
    ("EUR", "€120,000 - €130,000", {}, 130_000),
    ("EUR", "$80,000 - $90,000", {"comp_min": 80_000, "comp_max": 90_000}, None),
])
def test_the_pay_gate_judges_pay_in_the_owners_currency_only(code, comp, stored, judged):
    gates = Gates(comp_floor=100_000, comp_against="maximum", pay_currency=code)
    facts = role_facts({"company": "Firm", "title": "Lead", "comp": comp, **stored}, gates, TODAY)
    assert facts["comp_judged"] == judged, facts


# --- closing a role when the employer takes the posting down ----------------------------------------------------------


GONE = "https://jobs.example.test/gone"


async def _role(slug: str, status: str) -> None:
    async with db.session_factory()() as session:
        session.add(Opportunity(
            owner=OWNER, slug=slug, company="Firm Q", title="Lead Q", origin="scout", match_key=f"firm q|lead {slug}",
            status=status, found=TODAY, fit=3))
        await session.commit()


async def _lines(session, role_id) -> list[TrailEvent]:
    return list((await session.scalars(select(TrailEvent).where(
        TrailEvent.owner == OWNER, TrailEvent.link_id == role_id, TrailEvent.event == quiet.REMOVED_EVENT))).all())


async def test_a_role_whose_posting_is_gone_is_closed_by_default(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=copy.deepcopy(PROFILE["gates"]))
        await session.commit()
    await _role("q", stages.SECOND_IMPRESSION)
    async with db.session_factory()() as session:
        role = (await session.scalars(select(Opportunity))).one()
        assert await quiet.closes_when_gone(session, OWNER) is True
        assert await quiet.end_gone(session, role, GONE, "404 Not Found") is True
        assert role.status == stages.GONE_QUIET
        (line,) = await _lines(session, role.id)
        assert line.sentence == "Gone Quiet: the employer took the posting down."


async def test_a_role_whose_posting_is_gone_stays_with_a_note_when_the_owner_turned_the_close_off(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"close_when_posting_gone": False})
        await session.commit()
    await _role("q", stages.SECOND_IMPRESSION)
    async with db.session_factory()() as session:
        role = (await session.scalars(select(Opportunity))).one()
        assert await quiet.end_gone(session, role, GONE, "404 Not Found") is False
        assert role.status == stages.SECOND_IMPRESSION and role.ended_reason is None
        (line,) = await _lines(session, role.id)
        assert line.sentence == "The employer took the posting down; the role stays in Second Impression."
        assert "set not to close" in (line.detail or "") and GONE in (line.detail or "")
        assert await quiet.end_gone(session, role, GONE, "404 Not Found") is False
        assert len(await _lines(session, role.id)) == 1, "a second look at the same page adds no second note"


async def test_a_role_the_owner_applied_to_stays_with_its_old_note_whatever_the_switch(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=copy.deepcopy(PROFILE["gates"]))
        await session.commit()
    await _role("q", stages.APPLIED)
    async with db.session_factory()() as session:
        role = (await session.scalars(select(Opportunity))).one()
        assert await quiet.end_gone(session, role, GONE, "404 Not Found") is False
        assert role.status == stages.APPLIED
        (line,) = await _lines(session, role.id)
        assert "so the role is not moved" in (line.detail or "") and "set not to close" not in (line.detail or "")
