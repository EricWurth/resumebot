"""The small hidden numbers, now fields (docs/PRD.md 14, 21.4, 30.12 and 39.32; the owner, 2026-11-21: "make variables
user interactable fields"): how old a posting may be and still be fresh and what it gains, the mail tabs left out when
the inbox is read, how far back a layoff counts as recent, and the two stage sizes.

For each: the default is the value the code held before, a stored version without the field or with a bad value loads
with the default, and a changed value reaches its reader. (The screens are `FreshRow`, `MailTabs` and `LayoffWindow` in
the frontend; the mail read is `test_mail_sync.py`.) Made-up names throughout."""

from datetime import date

import pytest

from app.jobsearch.employers import core as employers
from app.jobsearch.fit.role_order import effective_fit, queue_key
from app.jobsearch.gating.check import Rules
from app.jobsearch.models import Employer
from app.jobsearch.profile import schema as profile
from app.mailmine import imap
from tests.support import OWNER, PROFILE


def test_each_setting_defaults_to_what_the_code_held_before():
    s = profile.Settings()
    assert (s.fresh_days, s.fresh_bonus, s.layoff_window_days) == (14, 6, 730)
    assert s.mail_leave_out_tabs == ["promotions", "social", "forums"]
    assert (s.second_impression_size, s.ready_to_launch_size) == (15, 15)


def test_a_version_stored_without_the_fields_loads_with_the_defaults():
    old = {k: v for k, v in profile.Settings().model_dump(mode="json").items()
           if k not in {"fresh_days", "fresh_bonus", "layoff_window_days", "mail_leave_out_tabs"}}
    s = profile.Settings.model_validate(old)
    assert (s.fresh_days, s.fresh_bonus, s.layoff_window_days, s.mail_leave_out_tabs) == (
        14, 6, 730, ["promotions", "social", "forums"])


@pytest.mark.parametrize("bad", [None, 0, -4, "x", True, 2.5])
def test_a_stored_bad_number_reads_as_the_default_and_never_fails_the_load(bad):
    s = profile.Settings.model_validate({"fresh_days": bad, "layoff_window_days": bad, "second_impression_size": bad,
                                         "ready_to_launch_size": bad})
    assert (s.fresh_days, s.layoff_window_days, s.second_impression_size, s.ready_to_launch_size) == (14, 730, 15, 15)


def test_a_bonus_of_zero_is_kept_and_a_bad_one_reads_as_the_default():
    assert profile.Settings.model_validate({"fresh_bonus": 0}).fresh_bonus == 0
    assert profile.Settings.model_validate({"fresh_bonus": -1}).fresh_bonus == 6
    assert profile.Settings.model_validate({"fresh_bonus": "lots"}).fresh_bonus == 6


def test_the_mail_tabs_are_plain_words_each_once_and_a_bad_value_reads_as_the_default():
    read = lambda v: profile.Settings.model_validate({"mail_leave_out_tabs": v}).mail_leave_out_tabs  # noqa: E731
    assert read([" Updates ", "updates", "a b", 4, "", "social"]) == ["updates", "social"]
    assert read([]) == [], "an empty list is the owner's choice to leave none out"
    assert read("promotions") == read(None) == ["promotions", "social", "forums"]


def test_the_fresh_numbers_reach_the_queue_order():
    assert effective_fit(70, 14) == 76.0 and effective_fit(70, 15) == 70.0
    assert effective_fit(70, 20, fresh_days=30) == 76.0
    assert effective_fit(70, 3, fresh_days=14, fresh_bonus=10) == 80.0
    assert effective_fit(70, 3, fresh_bonus=0) == 70.0
    assert queue_key(64, 20, None, 30, 6) < queue_key(69, 90), "a posting fresh under a longer window gains the bonus"
    assert queue_key(64, 20) > queue_key(69, 90), "and under the default it does not"


def _employer() -> Employer:
    return Employer(owner=OWNER, key="x", name="X", sectors=[], offices=[], aliases=[],
                    events=[{"kind": "layoff", "date": "2026-03"}], sources={"events": {"source": "news"}})


def test_the_layoff_window_reaches_the_employer_facts_and_the_gates_rules():
    today = date(2026, 6, 1)
    assert employers.facts(_employer(), today)["layoffs_in_2_years"] == 1
    assert employers.facts(_employer(), today, 30)["layoffs_in_2_years"] == 0
    narrow = profile.Profile.model_validate({**PROFILE, "settings": {**PROFILE["settings"], "layoff_window_days": 30}})
    assert Rules.of(narrow, today=today).facts(_employer())["layoffs_in_2_years"] == 0
    assert Rules.of(profile.Profile.model_validate(PROFILE), today=today).facts(_employer())["layoffs_in_2_years"] == 1


def test_the_tabs_left_out_are_the_ones_asked_of_the_server():
    since = date(2026, 6, 1)
    said = imap.raw_search(since, ["offer"], ["promotions", "social"])
    assert said == "after:2026/06/01 (offer) -category:promotions -category:social"
    assert "-category" not in imap.raw_search(since, ["offer"], [])


def test_the_employers_in_play_are_asked_of_the_server_as_senders_and_a_name_that_is_not_plain_letters_is_dropped():
    """PRD 14.3: mail from the employers of the roles the owner is working is searched for, not only filtered after."""
    since = date(2026, 6, 1)
    assert imap.raw_search(since, ["offer"], [], ["acmeexample", "3m inc", "Acme"]).strip() == (
        "after:2026/06/01 (offer OR from:acmeexample)")
    said = imap.terms_search(since, ["offer"], ["acmeexample", "a&b", "x y"])
    assert said == 'SINCE 01-Jun-2026 OR SUBJECT "offer" (OR BODY "offer" FROM "acmeexample")'
    assert "a&b" not in said and "x y" not in said
    assert imap.terms_search(since, ["offer"]) == imap.terms_search(since, ["offer"], [])
    assert imap.raw_search(since, ["offer"]).strip() == "after:2026/06/01 (offer)"
