"""A remote posting that hires only in listed states, or leaves some out, is stopped by the work location gate when the
user's own state is shut out (the owner, 2026-12-14: "a remote job that will not hire in the owner's state is
stopped"; docs/PRD.md 30.2). The user's state is that of their home place; with none, the rule does nothing. Every
employer, town and sentence here is made up."""

import copy
import uuid
from datetime import date

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import gate_facts
from app.jobsearch.measures import dials, state_limits
from app.jobsearch.models import Opportunity
from app.jobsearch.postings import cleansed
from app.jobsearch.profile import schema as p
from tests.jobsearch.test_gate_paths_agree import give_copy, make_role, release_by
from tests.support import FIVE, OWNER, POSTING_WORDS, PROFILE, load_profile

TODAY = date(2026, 12, 14)
#: Remote anywhere in the country; hybrid and in person in an invented home town of the home state, Wisconsin.
HOME = {"remote": {"on": True, "locations": ["United States"]},
        "hybrid": {"on": True, "locations": ["Madison, WI"]},
        "in_person": {"on": True, "locations": ["Madison, WI"]}}
NO_HOME = {"remote": {"on": True, "locations": ["United States"]}}


def rules_of(location: dict) -> gating.Rules:
    data = copy.deepcopy(PROFILE)
    data["gates"] = {"location": location, "other": []}
    return gating.Rules.of(p.Profile.model_validate(data), today=TODAY, hard_pass=1, criteria=1)


def subject(text: str | None, **over) -> gating.Subject:
    base = {"company": "Initech", "location": "United States", "work_mode": "remote", "comp": None, "comp_min": None,
            "comp_max": None, "posted": TODAY, "found": None, "limits_text": text}
    return gating.Subject(**{**base, **over})


def stop_of(text: str | None, gates: dict = HOME, **over):
    return gating.check(subject(text, **over), rules_of(gates))


def shut(text: str, code: str = "WI") -> bool:
    return state_limits.shut_out(state_limits.limits_in(text), code) is not None


# --- the sentences that limit -----------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Initech is only able to hire employees who currently reside in AZ, CA, CO, FL, GA, IL, MA, NC, NJ, NV, NY, TX.",
    "Please note we can only hire candidates with a primary residence in the following states:\n- Arizona\n- California"
    "\n- Colorado\n- Texas\n- Utah",
    "Requirements\nMust be based in one of the following locations (North Carolina, South Carolina, Georgia, Florida)",
    "This role is open to candidates residing in any authorized state to include CA, OR, WA, NV, AZ.",
    "Fabrikam is currently able to employ remote workers in the following states: Arizona (AZ), California (CA), "
    "Washington, D.C., Texas (TX), Utah (UT).",
    "We support remote work from AZ, CA, CO, TX, and Ontario, but if you prefer in-person or hybrid, we have offices.",
    "Remote Work Notification: Contoso is only able to offer remote work to residents of Texas, Ohio, Utah, Florida.",
    "We are currently only open to remote employees residing in the following states: TX, OH, UT, FL, GA, CO.",
    "This is a remote position if you live in the following states only: Texas, Ohio, Utah and Florida.",
    "Fabrikam is only able to hire full-time salaried employees who currently reside in TX, OH, UT or FL, and "
    "full-time hourly employees who currently reside in TX, GA, NC.",
    "Contoso can only hire residents of Washington, D.C., Maryland, Virginia, Texas. Benefits start on day one.",
])
def test_a_list_of_states_a_posting_hires_in_shuts_out_a_state_it_leaves_off(text):
    assert shut(text)


@pytest.mark.parametrize("text", [
    "This position is not eligible for employment in the following states: Alaska, Delaware, Wisconsin.",
    "Unfortunately we are unable to hire individuals residing in Wisconsin, Hawaii or Alaska.",
    "We do not hire candidates residing in Wisconsin.",
    "This job is open to candidates in the US, excluding Alaska; Wisconsin.",
    "Fabrikam employs individuals residing in all US states except Hawaii, Wisconsin and Alaska.",
    "Please note we are not considering candidates who reside in the following states: Wisconsin, Hawaii, Alaska.",
    "This position is not eligible to be performed in Wisconsin, Hawaii, or the Virgin Islands.",
])
def test_a_list_of_states_a_posting_does_not_hire_in_shuts_out_the_state_on_it(text):
    assert shut(text)


@pytest.mark.parametrize("text", [
    "This position is not eligible for employment in the following states: Alaska, Delaware, Hawaii.",
    "We do not hire candidates residing in Alaska.",
    "This job is open to candidates in the US, excluding Alaska; Delaware.",
])
def test_an_exclusion_that_leaves_the_state_off_shuts_nothing_out(text):
    assert not shut(text)


def test_the_user_is_let_in_by_a_list_that_has_the_state_however_it_is_written():
    assert not shut("We can only hire residents of Texas, Utah, Wisconsin, Ohio.")
    assert not shut("We can only hire residents of TX, UT, WI, OH.")
    assert not shut("We can only hire residents of TX, UT, OH. Hourly roles are open to employees who reside in WI, "
                    "GA, FL.")


def test_a_second_list_for_other_employees_lets_the_state_in_if_it_has_it():
    text = ("Fabrikam can only hire salaried employees who currently reside in TX, OH, UT or FL, and hourly employees "
            "who currently reside in TX, GA, WI.")
    assert not shut(text)
    assert shut(text, "NY")


def test_the_words_in_or_me_ok_hi_are_not_states_but_codes_in_a_list_are():
    # In capitals, "IN" is a word here, so a user in Indiana is not in the list; "OR" in a list of codes is Oregon.
    assert shut("Fabrikam can only hire people RESIDING IN TX, OH, UT, FL, GA.", "IN")
    assert not shut("Fabrikam can only hire residents of TX, OH, IN, FL, GA.", "IN")
    assert not shut("Fabrikam can only hire residents of TX, OH, UT, OR, GA.", "OR")
    assert shut("Fabrikam can only hire residents of TX, OH, UT, FL, GA.", "OR")


def test_d_c_and_u_s_do_not_end_the_sentence():
    text = ("Fabrikam is based in the U.S. and can only hire residents of Washington, D.C., Maryland, Virginia, "
            "Texas.")
    assert shut(text) and not shut(text, "DC") and not shut(text, "TX")
    assert shut(text, "WA")  # Washington, D.C. is not the state of Washington


# --- what is no limit -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Based in New York, Colorado, Washington: $120,000 - $150,000.",
    "For candidates in California, Colorado and Washington the range is $100,000 to $130,000.",
    "The pay range for the states of Iowa, Ohio, Idaho and Maine is $70,000 to $85,000.",
    "Qualified applicants with arrest or conviction records will be considered under the San Francisco Fair Chance "
    "Ordinance and the laws of California, Illinois and New Jersey.",
    "Preference given to candidates currently residing in Texas, Ohio, Michigan, Illinois.",
    "We have offices in Texas, Ohio, Michigan and Illinois.",
    "Travel to Texas, Ohio, Michigan and Illinois up to 25 percent of the time.",
    "A licence to practise in Texas, Ohio, Michigan or Illinois is required.",
    "Our customers are hospitals in Texas, Ohio, Michigan and Illinois.",
    "This role is based in Madison, Wisconsin.",
    "You will join our teams in Madison, WI and Milwaukee, WI.",
    "Non-compete terms do not apply to employees working in Texas, Ohio, Michigan or Illinois.",
    "This position can be based in any of our Texas, Ohio or Michigan offices.",
    "Fabrikam has facilities in Texas, Ohio, Michigan and Illinois, as well as Canada.",
])
def test_a_sentence_that_is_not_about_where_people_may_live_is_no_limit(text):
    assert state_limits.limits_in(text) == ()


@pytest.mark.parametrize("text", [
    "This is a remote position supporting patients located in Texas, Ohio, Utah and Florida.",
    "Fabrikam employs over 2,000 people located in Texas, Ohio, Michigan and Illinois.",
    "Remote employees will support members living in Texas, Ohio, Utah and Florida.",
    "We are a fully remote team with remote employees based in 12 states, including Texas, Ohio, Utah and Florida.",
    "You will recruit nurses residing in Texas, Ohio, Utah and Florida.",
    "Remote role open to all; the territory is located in Texas, Ohio, Utah and Florida.",
    "Remote candidates can be located anywhere in the US, including Texas, Ohio and Utah.",
    "Our remote candidates can be located anywhere, with hubs in Texas, Ohio and Utah.",
    "This role offers remote work and supports clinics located in Texas, Ohio, Utah and Florida.",
    "We consider applicants regardless of where they live, and our founders are based in Texas, Ohio and Utah.",
    "Eligible employees working from Texas, Ohio and Utah receive extra leave.",
    "Our wellness plan is open to employees residing in Texas, Ohio, Utah and Florida.",
    "We are hiring nurses who support individuals residing in Texas, Ohio, Utah and Florida.",
    "Remote position. Patients must be located in Texas, Ohio, Utah or Florida.",
    "You must be able to hire employees residing in Texas, Ohio, Utah and Florida.",
    "Voting is only open to residents of Texas, Ohio, Utah and Florida.",
])
def test_where_other_people_live_is_no_closed_list(text):
    """Customers, patients, existing staff, a territory, or candidates who may live anywhere: the states named are not
    the ones the user must live in."""
    assert not shut(text)


@pytest.mark.parametrize("text, code", [
    ("Flexible time off is not available in California or the UK.", "CA"),
    ("Our medical plan is not available in Hawaii.", "HI"),
    ("This benefit is not available to employees who live in New York, Hawaii or Vermont.", "NY"),
    ("Overtime for this role is not available in California.", "CA"),
    ("Applicants are not required to disclose employment history in California.", "CA"),
    ("We do not accept unsolicited resumes from agencies in California.", "CA"),
    ("This role is not eligible for overtime except in California.", "CA"),
    ("AI tools are not used to evaluate candidates for employment in California.", "CA"),
    ("Background checks for remote employees cannot be performed in California.", "CA"),
    ("We serve clients in all US states except Hawaii.", "HI"),
    ("We do not offer remote support in California.", "CA"),
    ("Remote employees receive a wellness allowance in all US states except Hawaii.", "HI"),
])
def test_a_refusal_of_something_other_than_hiring_is_no_exclusion(text, code):
    """A benefit, a legal notice, agencies' resumes or where customers are served: nobody is refused the job."""
    assert not shut(text, code)


@pytest.mark.parametrize("text", [
    "Candidates are required to hold permanent residence in one of the following states: Texas, Ohio, or Utah.",
    "Fabrikam is limited to individuals residing in the following states: Texas, Ohio, Utah, Florida.",
    "This position is available to remote applicants residing in states/locations under Eastern or Central Standard "
    "Time: Texas, Ohio, Utah, Florida.",
    "We have fully remote options if you reside in one of the following states: Texas, Ohio, Utah, Florida.",
    "Agents: These roles sit in any of the following 4 states: TX, OH, UT, FL.",
    "Associates must work from one of the 4 states where Fabrikam Insurance has employees: TX, OH, UT, or FL.",
    "The consultant must be in TX, OH, UT, or FL.",
    "Contoso can only hire potential candidates with a primary residence in the following States: TX, OH, UT, FL.",
    "We only hire in the following states: Texas, Ohio, Utah, Florida.",
    "Location: US-Remote (TX, OH, UT, FL)",
    "This role will be remote, but is not eligible to be hired in CA, WI, NJ.",
    "Remote work environment (must be based in United States, currently not hiring in Wisconsin)",
    "At this time, we are unable to support hiring in Alaska and Wisconsin.",
    "We are unable to accommodate remote work from Hawaii, Wisconsin or Puerto Rico at this time.",
    "Contoso is not currently considering candidates for this role in Wisconsin, Seattle, or Boston.",
    "We are unable to hire employees located in Quebec or Ontario Provinces, Alaska, Wisconsin.",
    "This position may be performed remotely anywhere within the United States except the state of Wisconsin.",
    "This role is not available to residents of Wisconsin.",
    "You are not eligible for this position if you live in Wisconsin or Alaska.",
    "We are unable to consider applicants who do not meet the internet standard, or who live or work in Wisconsin.",
    "Applications are not accepted from residents of Wisconsin or Alaska.",
])
def test_the_ways_postings_say_who_is_hired_still_shut_out_the_state(text):
    assert shut(text)


def test_no_text_is_no_limit():
    assert state_limits.limits_in(None) == () and state_limits.limits_in("") == ()


# --- the user's state -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("place, code", [("Madison, WI", "WI"), ("Madison, Wisconsin", "WI"), ("Denver, CO", "CO"),
                                         ("Oakfield, IN", "IN"), ("Nowhereville", None), (None, None)])
def test_the_state_is_the_one_the_home_place_names(place, code):
    assert state_limits.home_state(place) == code


def test_the_home_place_is_the_one_the_app_already_holds():
    assert dials.home_place(rules_of(HOME).profile.gates) == "Madison, WI"
    assert dials.home_place(rules_of(NO_HOME).profile.gates) is None


# --- the gate ---------------------------------------------------------------------------------------------------

ONLY_TEXT = "Fabrikam can only hire employees who currently reside in AZ, CA, CO, TX, UT."
NOT_TEXT = "We are unable to hire individuals residing in Alaska, Wisconsin, Hawaii."


def test_a_remote_job_that_hires_only_in_other_states_is_stopped_by_the_location_gate():
    stop = stop_of(ONLY_TEXT)
    assert stop is not None and stop.gate.value == "location" and stop.gate_id == "location"
    assert "remote only for people living in AZ, CA, CO, TX, UT; Wisconsin is not listed" in stop.fact
    assert "Wisconsin is not listed" in stop.role_words


def test_a_remote_job_that_leaves_the_state_out_says_so_in_plain_words():
    stop = stop_of(NOT_TEXT)
    assert stop is not None and stop.gate.value == "location"
    assert "not open to people living in Alaska, Wisconsin, Hawaii" in stop.fact and "Wisconsin" in stop.fact


def test_a_remote_job_that_hires_in_the_users_state_is_not_stopped():
    assert stop_of("Fabrikam can only hire employees who currently reside in AZ, WI, CO, TX, UT.") is None
    assert stop_of("We are unable to hire individuals residing in Alaska, Delaware, Hawaii.") is None


def test_with_no_home_state_the_rule_does_nothing():
    assert stop_of(ONLY_TEXT, NO_HOME) is None
    assert stop_of(NOT_TEXT, NO_HOME) is None


def test_a_subject_with_no_copy_text_is_limited_by_nothing():
    assert stop_of(None) is None


@pytest.mark.parametrize("mode", ["hybrid", "onsite"])
def test_a_job_worked_in_one_of_the_users_own_places_is_never_stopped_by_it(mode):
    assert stop_of(ONLY_TEXT, work_mode=mode, location="Madison, WI") is None


def test_a_job_that_states_a_place_of_work_keeps_its_own_rule():
    stop = stop_of(ONLY_TEXT, work_mode="hybrid", location="Austin, TX")
    assert stop is not None and stop.gate_id == "location"
    assert "not listed" not in stop.fact  # it fails on its own place, not on the posting's list of states


def test_a_job_with_no_way_stated_and_no_town_is_closed_by_the_list_all_the_same():
    stop = stop_of(ONLY_TEXT, work_mode=None, location="United States")
    assert stop is not None and "Wisconsin is not listed" in stop.fact
    assert stop_of(ONLY_TEXT, work_mode=None, location=None) is not None


def test_a_job_with_no_way_stated_that_names_a_town_of_work_keeps_its_own_rule():
    assert stop_of(ONLY_TEXT, work_mode=None, location="Richmond, Virginia") is None


def test_the_role_a_copy_belongs_to_is_judged_on_the_copys_text():
    role = Opportunity(owner=OWNER, company="Initech", title="Lead", location="United States", move_type="remote",
                       found=TODAY)
    held = cleansed.GateCopy(id=uuid.uuid4(), locations=[], employer=None, work_mode=None, pay_min=None, pay_max=None,
                             partial=False, marks={}, text_clean=ONLY_TEXT + " " + "More about the job. " * 30)
    stop = gating.check(gating.role_subject(role, None, held), rules_of(HOME))
    assert stop is not None and stop.gate.value == "location" and "Wisconsin is not listed" in stop.fact
    assert gating.check(gating.role_subject(role, None, None), rules_of(HOME)) is None


# --- every path judges alike -------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["regate", "settle"])
async def test_the_fact_path_the_regate_and_the_settle_all_stop_a_remote_job_closed_to_the_state(js, how):
    """One subject (`gating.role_subject`) reads the copy's text on every path, so none of them lets a role the fact
    path stopped go."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, scoring=FIVE, gates={"location": HOME})
        role = await make_role(session, "Fabrikam", POSTING_WORDS + "\n" + ONLY_TEXT, location="Remote, US",
                               move_type="remote")
        await give_copy(session, role, locations=["Remote, US"], work_mode="remote")
        outcome = await gate_facts.process(session, role)
        assert outcome.state == gate_facts.STOPPED and role.status == stages.GATED_OUT
        assert role.screened_out_gate_id == "location"

        await release_by(session, how, role)

        assert role.status == stages.GATED_OUT and role.screened_out_gate_id == "location", (
            f"the {how} path released a remote role the posting closes to the user's state")
