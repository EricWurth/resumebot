"""The missions' clocks and retries, and what Find Gaps and the Coach ask, as the owner's settings
(docs/PRD.md 30.7; the owner, 2026-11-21: "make variables user interactable fields").

For each: the default is the value the code held before, a changed value reaches the reader at its next read, and a
stored version without the field, or with a bad value, loads with the default. (The mission's own screen is
`MissionsScreen.test.tsx`; the board read, the morning tabs, the idle gap, the posting check and the
board's copy each have a test beside the code they govern, named for the setting.) Made-up names throughout."""

from datetime import UTC, datetime, timedelta

import pytest

from app.harness import instructions as files
from app.jobsearch.browser import leases
from app.jobsearch.gaps import coach as gap_coach
from app.jobsearch.gaps import runs as find_gaps
from app.jobsearch.gaps import sample as gap_sample
from app.jobsearch.missions import numbers as N
from app.jobsearch.models import BrowserItem
from app.jobsearch.profile import schema as profile
from app.jobsearch.work import instruction_files
from tests.support import OWNER, load_profile, save_settings

NOW = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)

# What each setting was in code before it was on the screen: the one place a test names the old number.
OLD_SETTINGS = {
    "idle_search_gap_hours": 4,
    "board_read_grace_minutes": 30,
    "board_read_resume_hours": 20,
    "morning_tabs_late_minutes": 75,
    "posting_check_from": "06:45",
    "posting_check_until": "07:45",
    "posting_check_fresh_hours": 12,
    "postings_per_check": 15,
    "unreadable_retry_hours": 24,
    "unreadable_tries": 3,
    "gap_postings_most": 10,
    "gap_postings_fewest": 5,
    "coach_questions_per_theme": 2,
    "opener_seconds_fewest": 60,
    "opener_seconds_most": 90,
    "opener_words_fewest": 120,
    "opener_words_most": 240,
    "coach_first_recruiter_screen": 2,
    "coach_first_hiring_manager": 5,
    "coach_first_panel": 1,
    "coach_first_executive": 2,
}
WHOLE = [k for k, v in OLD_SETTINGS.items() if isinstance(v, int)]
CLOCKS = ["posting_check_from", "posting_check_until"]


def test_each_setting_defaults_to_what_the_code_held_before():
    s = profile.Settings()
    assert {k: getattr(s, k) for k in OLD_SETTINGS} == OLD_SETTINGS


def test_a_version_stored_without_the_fields_loads_with_the_defaults():
    got = profile.parse("settings", {"stale_days": 30})
    assert {k: getattr(got, k) for k in OLD_SETTINGS} == OLD_SETTINGS and got.stale_days == 30


@pytest.mark.parametrize("bad", [0, -4, 2.5, "x", None, True, [], {}])
def test_a_stored_bad_value_reads_as_the_default_and_never_fails_the_load(bad):
    got = profile.Settings.model_validate({k: bad for k in WHOLE})
    assert {k: getattr(got, k) for k in WHOLE} == {k: OLD_SETTINGS[k] for k in WHOLE}


@pytest.mark.parametrize("bad", [0, 7, "6:7", "25:00", "noon", None, [], True])
def test_a_stored_bad_time_reads_as_the_default(bad):
    got = profile.Settings.model_validate({k: bad for k in CLOCKS})
    assert (got.posting_check_from, got.posting_check_until) == ("06:45", "07:45")


def test_a_time_is_kept_as_hours_and_minutes_and_the_least_is_one_with_no_most():
    got = profile.Settings.model_validate({"posting_check_from": "6:05", "board_read_grace_minutes": 100000})
    assert got.posting_check_from == "06:05" and got.board_read_grace_minutes == 100000
    assert profile.Settings.model_validate({"unreadable_tries": 1}).unreadable_tries == 1
    assert profile.Settings(unreadable_tries=0).unreadable_tries == 3, "a stored 0 reads as the default"


# --- on the Missions screen -----------------------------------------------------------------------------------------


def test_each_setting_is_a_field_on_the_screen_of_the_mission_or_the_section_it_governs():
    where = {n.name: key for key, section in N.NUMBERS.items() for n in section}
    assert {k: where[k] for k in OLD_SETTINGS} == {
        "idle_search_gap_hours": N.SCOUT, "board_read_grace_minutes": N.READ,
        "board_read_resume_hours": N.READ, "morning_tabs_late_minutes": N.GO, "posting_check_from": N.GO,
        "posting_check_until": N.GO, "posting_check_fresh_hours": N.GO, "postings_per_check": N.GO,
        "unreadable_retry_hours": N.BROWSER,
        "unreadable_tries": N.BROWSER, "gap_postings_most": N.GAPS, "gap_postings_fewest": N.GAPS,
        "coach_questions_per_theme": N.GAPS, "opener_seconds_fewest": N.GAPS, "opener_seconds_most": N.GAPS,
        "opener_words_fewest": N.GAPS, "opener_words_most": N.GAPS,
        "coach_first_recruiter_screen": N.GAPS, "coach_first_hiring_manager": N.GAPS, "coach_first_panel": N.GAPS,
        "coach_first_executive": N.GAPS}
    by_name = {n.name: n for section in N.NUMBERS.values() for n in section}
    for name in OLD_SETTINGS:
        n = by_name[name]
        assert n.help.endswith(".") and n.label, name
        assert n.kind == ("time" if name in CLOCKS else "whole"), name
        if n.kind == "whole":
            assert n.low == 1 and n.high is None and not n.optional, f"{name}: a least of one and no most"


async def test_a_save_is_the_next_settings_version_and_the_next_read_has_it(js):
    await load_profile_for_save()
    async with js_session() as session:
        version = await N.save(session, OWNER, {"board_read_grace_minutes": 90, "posting_check_from": "5:30",
                                                "gap_postings_most": 12}, by="owner")
        await session.commit()
    assert version is not None
    async with js_session() as session:
        from app.jobsearch.profile import store

        got = (await store.current(session, OWNER)).settings
    assert (got.board_read_grace_minutes, got.posting_check_from, got.gap_postings_most) == (90, "05:30", 12)
    assert got.unreadable_tries == 3, "every other field is kept"


@pytest.mark.parametrize("values, words", [
    ({"gap_postings_fewest": 11}, "can't be more than the most"),
    ({"gap_postings_most": 4}, "can't be more than the most"),
    ({"opener_seconds_fewest": 91}, "fewest seconds of the opener can't be more"),
    ({"opener_words_most": 100}, "fewest words of the opener can't be more"),
    ({"posting_check_from": "08:00"}, "must start before it stops"),
    ({"posting_check_until": "06:00"}, "must start before it stops"),
])
async def test_a_pair_that_makes_no_sense_together_is_refused_in_words(js, values, words):
    await load_profile_for_save()
    async with js_session() as session:
        with pytest.raises(N.NumbersError, match=words):
            await N.save(session, OWNER, values, by="owner")


def test_a_number_under_one_is_refused_and_a_blank_one_too():
    for name in ("board_read_grace_minutes", "unreadable_tries"):
        for raw in (0, -1, 2.5, "", None):
            with pytest.raises(N.NumbersError):
                N.check({name: raw})


# --- the reader takes the value at its next read ---------------------------------------------------------------------


async def test_an_unreadable_try_waits_the_owners_hours_and_ends_at_the_owners_tries(js):
    await save_settings(OWNER, unreadable_retry_hours=6, unreadable_tries=2)
    async with js_session() as session:
        row = BrowserItem(owner=OWNER, kind="read", target="x", state="leased", tries=0, created_at=NOW, next_at=NOW,
                          priority=1, link="https://a.test/1", domain="a.test")
        assert await leases._retry(session, row, NOW) == "waiting"
        assert row.next_at == NOW + timedelta(hours=6)
        assert await leases._retry(session, row, NOW) == "stuck", "the second of two tries"


async def test_a_map_item_is_never_stuck_by_the_tries(js):
    await save_settings(OWNER, unreadable_tries=1)
    async with js_session() as session:
        row = BrowserItem(owner=OWNER, kind="map", target="x", state="leased", tries=0, created_at=NOW, next_at=NOW,
                          priority=1, link="https://a.test/1", domain="a.test")
        assert await leases._retry(session, row, NOW) == "waiting"


# --- Find Gaps and the Coach ---------------------------------------------------------------------------------------


async def test_a_run_reads_the_owners_fewest_to_most_postings_and_the_fewest_is_never_over_the_most(js):
    async with js_session() as session:
        assert await gap_sample.reads(session, OWNER) == (5, 10)
    await save_settings(OWNER, gap_postings_fewest=2, gap_postings_most=3)
    async with js_session() as session:
        assert await gap_sample.reads(session, OWNER) == (2, 3)
    await save_settings(OWNER, gap_postings_fewest=9, gap_postings_most=4)  # a stored pair that is out of order
    async with js_session() as session:
        assert await gap_sample.reads(session, OWNER) == (4, 4)


def _stored(n: int) -> list[gap_sample.Stored]:
    return [gap_sample.Stored("role", str(i), f"Employer {i}", "Lead", None, "text") for i in range(n)]


def test_a_sample_is_one_posting_from_each_of_up_to_the_most_employers():
    got, employers = gap_sample.draw(_stored(8), most=3)
    assert len(got) == 3 and employers == 8
    assert len(gap_sample.draw(_stored(8), most=10)[0]) == 8


def test_found_postings_are_held_to_the_owners_fewest_and_most():
    raw = [{"employer": f"Employer {i}", "title": "Lead", "url": f"https://careers{i}.example.net/job"}
           for i in range(4)]
    out, problems = find_gaps.check_found(raw[:1], None, 2, 3)
    assert len(out) == 1 and any("at least 2 postings" in p for p in problems)
    _, problems = find_gaps.check_found(raw, None, 2, 3)
    assert any("at most 3 postings" in p for p in problems)
    out, problems = find_gaps.check_found(raw[:3], None, 2, 3)
    assert len(out) == 3 and problems == []


def test_too_few_names_the_owners_fewest():
    assert "needs at least 7, each from a different employer" in find_gaps.too_few("Lead", 2, 7)


def test_the_coach_asks_up_to_the_owners_questions_for_a_theme():
    themes = {"t1": "Budget ownership"}
    three = [{"theme": "t1", "question": f"Question {i}?"} for i in range(3)]
    asked, problems = gap_coach.check_questions(three, themes, 3)
    assert len(asked["t1"]) == 3 and problems == []
    _, problems = gap_coach.check_questions(three, themes, 2)
    assert problems == ["t1 has 3 questions; at most 2: keep the sharpest"]
    _, problems = gap_coach.check_questions([], themes, 1)
    assert "up to 1 for each theme" in problems[0]


OPENER = {"opener_seconds_fewest", "opener_seconds_most", "opener_words_fewest", "opener_words_most"}
FIRST_CHOICES = {"coach_first_recruiter_screen", "coach_first_hiring_manager", "coach_first_panel",
                 "coach_first_executive"}


@pytest.mark.parametrize("kind, name, numbers", [
    ("instructions", "jobsearch.gaps", {"gap_postings_most", "gap_postings_fewest"}),
    ("templates", "jobsearch.gaps.report", {"gap_postings_most", "gap_postings_fewest"}),
    ("instructions", "jobsearch.coach.clarify", {"coach_questions_per_theme"}),
    ("templates", "jobsearch.coach.clarify", {"coach_questions_per_theme"}),
    ("instructions", "jobsearch.coach", OPENER | FIRST_CHOICES),
    ("templates", "jobsearch.coach.report", OPENER),
])
def test_the_files_name_the_numbers_as_placeholders_the_app_fills_in(kind, name, numbers):
    text = files.read(kind, name)
    assert files.placeholders(text) == numbers
    out = files.render(text, dict.fromkeys(numbers, 7))
    assert not files.placeholders(out) and "7" in out


async def test_a_file_the_owner_saved_before_the_numbers_were_placeholders_is_served_as_they_wrote_it(js):
    old = "Send at least 5 postings and at most 10."
    assert files.render(old, {"gap_postings_most": 3, "gap_postings_fewest": 2}) == old
    async with js_session() as session:
        text = await instruction_files.read(session, OWNER, "instructions", "jobsearch.gaps")
    assert "{{gap_postings_most}}" in text, "the file is read as it is: the placeholders are filled at hand-out"


def js_session():
    from app import db

    return db.session_factory()()


async def load_profile_for_save() -> None:
    async with js_session() as session:
        await load_profile(session, OWNER)
        await session.commit()


def test_the_opener_numbers_are_the_owners_with_a_pair_read_in_order():
    from app.jobsearch.interviews import coach_checks

    assert coach_checks.opener_numbers(profile.Settings()) == {
        "opener_seconds_fewest": 60, "opener_seconds_most": 90, "opener_words_fewest": 120, "opener_words_most": 240}
    got = coach_checks.opener_numbers(profile.Settings(opener_seconds_fewest=50, opener_seconds_most=30,
                                                       opener_words_fewest=10, opener_words_most=20))
    assert got["opener_seconds_fewest"] == 30 and got["opener_seconds_most"] == 30 and got["opener_words_most"] == 20


def test_the_coachs_first_choice_questions_are_the_owners_by_round():
    from app.jobsearch.interviews import coach_checks

    assert coach_checks.budget_of(profile.Settings()) == {
        "recruiter_screen": 2, "hiring_manager": 5, "panel": 1, "executive": 2}
    got = profile.Settings(coach_first_panel=4, coach_first_executive="x", coach_first_hiring_manager=0)
    assert coach_checks.budget_of(got) == {"recruiter_screen": 2, "hiring_manager": 5, "panel": 4, "executive": 2}
    assert coach_checks.budget_numbers(got)["coach_first_panel"] == 4


def test_the_budget_check_reads_the_owners_numbers():
    from tests.jobsearch import coach_builders as b

    report = b.good_report()
    firsts = [q for q in report["ask"] if q.get("priority") == 1]
    assert firsts, "the good report asks first-choice questions"
    n = len(firsts)
    kind = firsts[0]["round"]
    ctx = b.context(budget={**b.context().budget, kind: n})
    assert not [p for p in coach_checks_check(report, ctx) if "first-choice" in p]
    ctx = b.context(budget={**b.context().budget, kind: n - 1})
    assert [p for p in coach_checks_check(report, ctx) if "first-choice" in p and f"budget is {n - 1}" in p]


def coach_checks_check(report, ctx):
    from app.jobsearch.interviews import coach_checks

    return coach_checks.check_report(report, ctx)
