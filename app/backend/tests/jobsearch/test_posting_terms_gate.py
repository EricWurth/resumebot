"""The Hard pass gate that searches one part of a posting for the user's terms (docs/PRD.md 30.4, 30.12): the app cuts
the part from the held text in code, finds whole words in any case, and stops the role naming the part, the sentence and
the term; a posting with no such part passes with a note; with the Claude check on, only the matching sentences go to
the short read, whose answer must quote the line. Nothing here calls a model: `take_answers` stands in for the reader.
Every term, name and sentence is made up."""

import copy
from datetime import date

import pytest
from pydantic import ValidationError

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import gate_facts, posting_terms, regate
from app.jobsearch.models import Opportunity
from app.jobsearch.profile import gates as pg
from app.jobsearch.profile import schema as p
from tests.jobsearch.test_gate_facts import hand, read, world
from tests.support import FIVE, OWNER, PROFILE, load_profile

TODAY = date(2026, 11, 18)


@pytest.fixture
def haiku_on(monkeypatch):
    monkeypatch.setattr(gate_facts, "small_model_reads", lambda settings: True)


FILLER = ("The programs reach families across the county. The team plans each one, staffs it with volunteers, keeps "
          "the records and reports to the board every quarter. Days are busy and the work is steady.")
DUTY = "You will carry a quota for the region."
OTHER_DUTY = "Plan and run the weekly programs."
ASIDE = "We do not ask you to carry a quota."


def posting(*duties: str, tail: tuple[str, ...] = ()) -> str:
    return "\n".join(["Programs Lead", "", "About the job", FILLER, "", "Responsibilities", *duties, "",
                      "Required qualifications", "Five years of experience planning programs.", *tail])


def gate(terms=("quota",), part="responsibilities", claude_check=False, **over) -> dict:
    return {"id": "terms-1", "kind": "posting_terms", "part": part, "terms": list(terms),
            "claude_check": claude_check, **over}


def rules_with(*gates: dict) -> gating.Rules:
    data = copy.deepcopy(PROFILE)
    data["gates"] = {"location": {}, "other": list(gates)}
    return gating.Rules.of(p.Profile.model_validate(data), today=TODAY, hard_pass=1, criteria=1)


def subject(text: str | None, stored: dict | None = None) -> gating.Subject:
    return gating.Subject(company="Fabrikam", location=None, work_mode=None, comp=None, comp_min=None, comp_max=None,
                          posted=TODAY, found=None, text=text, stored=stored)


def line_of(rules: gating.Rules, s: gating.Subject) -> gating.Line:
    (line,) = [x for x in gating.results(s, rules) if x.id == "terms-1"]
    return line


# --- the gate as data ------------------------------------------------------------------------------------------------


def test_the_gate_sits_in_the_part_it_searches_and_takes_its_terms_as_a_list_or_a_comma_line():
    g = pg.Gate.model_validate({"id": "a", "kind": "posting_terms", "part": "preferred", "terms": "Quota, quota, sell"})
    assert g.section == "preferred" and g.terms == ["Quota", "sell"] and g.claude_check is False
    assert pg.gate_says(g) == "Stop when the preferred qualifications has any of: Quota, sell."
    assert "Claude check" in pg.gate_says(g.model_copy(update={"claude_check": True}))


def test_a_part_that_is_not_one_of_the_five_text_parts_is_refused():
    for part in ("company", "posting", "whole"):
        with pytest.raises(ValidationError):
            pg.Gate.model_validate({"id": "a", "kind": "posting_terms", "part": part, "terms": ["x"]})


def test_a_gate_stored_without_the_new_fields_loads_unchanged():
    g = pg.Gate.model_validate({"id": "a", "kind": "rule", "text": "A made-up rule."})
    assert g.section == "description" and g.terms == [] and g.claude_check is False


# --- the check -------------------------------------------------------------------------------------------------------


def test_a_term_in_the_part_stops_and_the_reason_names_the_part_the_sentence_and_the_term():
    line = line_of(rules_with(gate()), subject(posting(OTHER_DUTY, DUTY)))
    assert line.result == gating.FAIL
    stop = gating.stop_of(line)
    assert stop.role_words == f'The responsibilities has "quota": "{DUTY}"'
    assert stop.posting_words == stop.role_words and stop.gate.value == "rule"


def test_no_term_in_the_part_passes():
    assert line_of(rules_with(gate()), subject(posting(OTHER_DUTY))).result == gating.PASS


def test_a_term_outside_the_part_is_not_a_hit():
    text = posting(OTHER_DUTY, tail=(DUTY,))  # after the qualifications: not a duty
    assert line_of(rules_with(gate()), subject(text)).result == gating.PASS
    whole = line_of(rules_with(gate(part="description")), subject(text))
    assert whole.result == gating.FAIL, "Description is all of it"


def test_a_posting_with_no_such_part_passes_with_a_note_and_never_searches_the_whole_text():
    text = f"Programs Lead\n\nAbout the job\n{FILLER}\n{DUTY}\n"
    line = line_of(rules_with(gate()), subject(text))
    assert line.result == gating.PASS
    assert "no responsibilities part" in line.fact


def test_a_posting_with_no_text_yet_is_unknown_and_passes():
    assert line_of(rules_with(gate()), subject(None)).result == gating.UNKNOWN


def test_a_gate_with_no_terms_decides_nothing():
    assert line_of(rules_with(gate(terms=())), subject(posting(DUTY))).result == gating.UNKNOWN


def test_terms_are_whole_words_in_any_case():
    rules = rules_with(gate(terms=("sell",)))
    assert line_of(rules, subject(posting("You will SELL the programs."))).result == gating.FAIL
    assert line_of(rules, subject(posting("You will work with a seller of programs."))).result == gating.PASS
    assert line_of(rules, subject(posting("You will sell-through the programs."))).result == gating.FAIL


def test_with_the_claude_check_on_a_hit_waits_for_the_read_and_passes_meanwhile():
    line = line_of(rules_with(gate(claude_check=True)), subject(posting(DUTY)))
    assert line.result == gating.UNKNOWN and "waiting for a Claude read" in line.fact


def test_with_the_claude_check_on_the_stored_answer_decides_and_the_stop_quotes_the_line():
    g = pg.Gate.model_validate(gate(claude_check=True))
    key = posting_terms.key(g)
    yes = {key: {"value": "yes", "quote": DUTY, "by": "haiku"}}
    no = {key: {"value": "no", "quote": ASIDE, "by": "haiku"}}
    rules = rules_with(gate(claude_check=True))
    line = line_of(rules, subject(posting(DUTY), yes))
    assert line.result == gating.FAIL
    assert gating.stop_of(line).role_words == f'The responsibilities has "quota": "{DUTY}"'
    assert line_of(rules, subject(posting(ASIDE), no)).result == gating.PASS


def test_an_answer_given_to_other_words_is_not_read_for_an_edited_gate():
    old = pg.Gate.model_validate(gate(claude_check=True))
    stored = {posting_terms.key(old): {"value": "no", "quote": "", "by": "haiku"}}
    edited = rules_with(gate(terms=("quota", "bookings"), claude_check=True))
    assert line_of(edited, subject(posting(DUTY), stored)).result == gating.UNKNOWN, "asked again, not judged on it"


def test_only_the_matching_sentences_are_given_to_the_read():
    g = pg.Gate.model_validate(gate(claude_check=True))
    found = posting_terms.hits(posting(OTHER_DUTY, DUTY, ASIDE), g)
    assert posting_terms.lines_for_read(found).splitlines() == [DUTY, ASIDE]


def test_a_dropped_matching_sentence_stays_owed():
    """Deep review 2, item 55: the read is given every matching sentence, so none is reported read and never judged."""
    g = pg.Gate.model_validate(gate(claude_check=True))
    duties = [f"You will carry a quota of {n} accounts for the region and report on them every week of the year."
              for n in range(1, 40)]
    found = posting_terms.hits(posting(*duties), g)
    assert len(found) == 39
    assert posting_terms.lines_for_read(found).splitlines() == [h.sentence for h in found]


# --- the gate-facts step and the Claude read -------------------------------------------------------------------


def ONLY(*gates: dict) -> dict:
    return {"location": {}, "other": list(gates)}


def terms_answer(role_id, g: dict, value: str, quote: str = "") -> dict:
    key = posting_terms.key(pg.Gate.model_validate(g))
    return {"id": str(role_id)[:8], "kind": "facts", "facts": {"terms": {key: {"value": value, "quote": quote}}}}


async def stored_role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id)


async def test_the_step_stops_a_role_whose_part_holds_a_term_before_anyone_analyses_it(js):
    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY), {}), ("Initech", posting(OTHER_DUTY), {}),
                      gates=ONLY(gate()))
    outcome, role = await read(ids["Fabrikam"])
    assert outcome.state == gate_facts.STOPPED and role.status == stages.GATED_OUT
    assert role.screened_out_gate_id == "terms-1" and DUTY in role.screened_out_reason
    assert (await read(ids["Initech"]))[0].state == gate_facts.CLEAR


async def test_with_the_claude_check_on_the_read_is_given_only_the_matching_sentences(js, haiku_on):
    g = gate(claude_check=True)
    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY, ASIDE), {}), gates=ONLY(g))
    outcome, role = await read(ids["Fabrikam"])
    assert outcome.state == gate_facts.WAITS and role.gate_facts["haiku"]["asks"] == [gate_facts.ASK_TERMS]
    async with db.session_factory()() as session:
        (item,) = await hand(session)
    (entry,) = item["terms_lines"]
    assert entry["lines"].splitlines() == [DUTY, ASIDE] and entry["terms"] == ["quota"]
    assert OTHER_DUTY not in str(item) and "About the job" not in str(item)


async def test_a_yes_on_a_quoted_line_stops_the_role_and_a_no_passes_it(js, haiku_on):
    g = gate(claude_check=True)
    ids = await world(("Fabrikam", posting(DUTY), {}), ("Initech", posting(ASIDE), {}), gates=ONLY(g))
    for role_id in ids.values():
        await read(role_id)
    async with db.session_factory()() as session:
        await hand(session)
        taken = await gate_facts.take_answers(session, OWNER, [terms_answer(ids["Fabrikam"], g, "yes", DUTY),
                                                               terms_answer(ids["Initech"], g, "no", ASIDE)])
        await session.commit()
    assert taken["stopped"] == 1 and taken["problems"] == []
    stopped, passed = await stored_role(ids["Fabrikam"]), await stored_role(ids["Initech"])
    assert stopped.status == stages.GATED_OUT and DUTY in stopped.screened_out_reason
    assert passed.status == stages.SECOND_IMPRESSION


async def test_a_yes_whose_quote_is_not_in_the_posting_is_dropped_and_stops_nothing(js, haiku_on):
    g = gate(claude_check=True)
    ids = await world(("Fabrikam", posting(DUTY), {}), gates=ONLY(g))
    await read(ids["Fabrikam"])
    async with db.session_factory()() as session:
        await hand(session)
        taken = await gate_facts.take_answers(session, OWNER, [terms_answer(ids["Fabrikam"], g, "yes", "Made up.")])
        await session.commit()
    assert taken["stopped"] == 0 and taken["problems"]
    assert (await stored_role(ids["Fabrikam"])).status == stages.SECOND_IMPRESSION


async def test_a_yes_quoting_a_line_outside_the_gates_part_is_not_accepted(js, haiku_on):
    g = gate(claude_check=True)
    other = "Comfort working toward a quota is a plus."
    ids = await world(("Fabrikam", posting(OTHER_DUTY, ASIDE, tail=(other,)), {}), gates=ONLY(g))
    await read(ids["Fabrikam"])
    async with db.session_factory()() as session:
        await hand(session)
        taken = await gate_facts.take_answers(session, OWNER, [terms_answer(ids["Fabrikam"], g, "yes", other)])
        await session.commit()
    assert taken["stopped"] == 0 and taken["problems"]
    assert (await stored_role(ids["Fabrikam"])).status == stages.SECOND_IMPRESSION


async def test_a_gate_added_after_a_role_was_read_asks_it_once_more_and_nothing_else(js, haiku_on):
    g = gate(claude_check=True)
    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY), {}), gates=ONLY())
    await read(ids["Fabrikam"])
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=ONLY(g))
        await session.commit()
    outcome, role = await read(ids["Fabrikam"])
    assert outcome.state == gate_facts.WAITS and role.gate_facts["haiku"]["asks"] == [gate_facts.ASK_TERMS]


# --- the re-gate -----------------------------------------------------------------------------------------------------


async def test_saving_the_gate_stops_at_once_the_roles_whose_part_holds_a_term_and_leaves_the_rest(js):
    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY), {}), ("Initech", posting(OTHER_DUTY), {}),
                      gates=ONLY())
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=ONLY(gate()))
        await session.commit()
    async with db.session_factory()() as session:
        report = await regate.run(session, OWNER, cause="Hard pass was saved")
        await session.commit()
    assert report.roles_stopped == 1
    stopped = await stored_role(ids["Fabrikam"])
    assert stopped.status == stages.GATED_OUT and DUTY in stopped.screened_out_reason
    assert (await stored_role(ids["Initech"])).status == stages.SECOND_IMPRESSION


async def test_the_regate_passes_a_role_whose_posting_has_no_such_part(js):
    ids = await world(("Fabrikam", f"Programs Lead\n\nAbout the job\n{FILLER}\n{DUTY}\n", {}), gates=ONLY())
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates=ONLY(gate()))
        await session.commit()
    async with db.session_factory()() as session:
        await regate.run(session, OWNER, cause="Hard pass was saved")
        await session.commit()
    assert (await stored_role(ids["Fabrikam"])).status == stages.SECOND_IMPRESSION, "no responsibilities part: passes"


# --- everywhere a role is judged, the held text is read ---------------------------------------------------------------


async def test_the_role_page_shows_a_terms_gate_stopping_the_role_with_its_reason_not_unknown(js):
    from app.jobsearch.pipeline import page

    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY), {}), ("Initech", posting(OTHER_DUTY), {}),
                      gates=ONLY(gate()))
    async with db.read_session_factory()() as session:
        stopped = (await page.detail(session, OWNER, ids["Fabrikam"]))["gates"]
        clear = (await page.detail(session, OWNER, ids["Initech"]))["gates"]
    (line,) = [g for g in stopped if g["id"] == "terms-1"]
    assert line["result"] == gating.FAIL and DUTY in str(line)
    assert [g for g in clear if g["id"] == "terms-1"][0]["result"] == gating.PASS


async def test_the_deck_gate_turn_stops_a_role_a_terms_gate_stops(js):
    from app.jobsearch.pipeline import deck

    ids = await world(("Fabrikam", posting(OTHER_DUTY, DUTY), {"status": stages.CLEANSED_DATA}),
                      ("Initech", posting(OTHER_DUTY), {"status": stages.CLEANSED_DATA}), gates=ONLY(gate()))
    async with db.session_factory()() as session:
        assert await deck.gate(session, OWNER) == 1
        await session.commit()
    stopped, clear = await stored_role(ids["Fabrikam"]), await stored_role(ids["Initech"])
    assert stopped.status == stages.GATED_OUT and stopped.screened_out_gate_id == "terms-1"
    assert DUTY in stopped.screened_out_reason and clear.status == stages.CLEANSED_DATA


LONG_DUTY = ("Coordinate volunteers, schedule the sites, order supplies, keep the records, answer the families, "
             "report to the board, train the new staff, visit the partners, balance the budget, review each case, "
             "audit the files, plan the events, track the donations, write the notes, hold the weekly calls, "
             "update the calendar, meet the donors, greet the guests, file the reports, mail the letters, "
             "sort the mail, carry a quota")


def test_a_term_past_the_four_hundredth_character_is_still_in_what_the_claude_read_is_given():
    assert len(LONG_DUTY) > 400 and LONG_DUTY.index("quota") > 400
    g = pg.Gate.model_validate(gate(claude_check=True))
    found = posting_terms.hits(posting(LONG_DUTY), g)
    assert found and "quota" in posting_terms.lines_for_read(found)


def test_a_stop_on_a_long_sentence_quotes_the_term_it_names():
    line = line_of(rules_with(gate()), subject(posting(LONG_DUTY)))
    assert line.result == gating.FAIL
    quoted = gating.stop_of(line).role_words.split(': "', 1)[1]
    assert "quota" in quoted
