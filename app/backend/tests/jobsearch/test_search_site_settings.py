"""What the search reads and how sites are read, as the owner's settings (docs/PRD.md 30.3a and 30.5d; the owner,
2026-11-21: "make variables user interactable fields"): results per search and the search focus (What to look for),
and how often a site is scanned and a filtered board read in full, the details a site is asked for in a night, the
most pages and minutes of one site read, the rules that switch a site off, and the websites the browser may work on
(Where to look).

For each: the default is the value the code held before, a changed value reaches the reader at its next read, and a
stored version without the field, or with a bad value, loads with the default. (The screen's edit is
`SearchSites.test.tsx`; the board reader's pages are the board reader's test in `restricted_runbooks/tests/`;
the scan cadence is in `test_browser_code.py`;
the websites list is in `test_budget_scope_refusals.py`.) Made-up names throughout."""

import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from process_engine.models import ProcInstance
from pydantic import ValidationError
from sqlalchemy import select

from app import db
from app.jobsearch.browser import reader as browser_reader
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.browser.recipes import page_run
from app.jobsearch.fetch import polite
from app.jobsearch.missions import search_run as run
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads
from app.jobsearch.profile import schema as profile
from app.sites import autostart, read_probe, skills
from tests.employer_builders import make_employer, make_site
from tests.support import OWNER, load_profile, save_criteria, save_settings

# What each setting was in code before it was on the screen: the one place a test names the old number.
OLD_SETTINGS = {"scan_again_hours": 8, "full_read_every_days": 6.5, "details_a_night": 400, "site_read_pages": 400,
                "learn_tries": 2, "learn_rounds": 15, "recheck_after_days": 30,
                "rechecks_a_night": 10}


def test_each_setting_defaults_to_what_the_code_held_before():
    s = profile.Settings()
    assert {k: getattr(s, k) for k in OLD_SETTINGS} == OLD_SETTINGS
    assert s.browser_domains == []
    c = profile.Criteria()
    assert (c.results_per_search, c.default_focus) == (20, "all of the profile's target functions")


def test_a_version_stored_without_the_fields_loads_with_the_defaults():
    assert profile.parse("settings", {"stale_days": 30}) == profile.Settings(stale_days=30)
    assert profile.parse("criteria", {"company": "A made-up kind."}).results_per_search == 20


@pytest.mark.parametrize("bad", [0, -4, 2.5, "x", None, True, [], {}])
def test_a_stored_bad_value_reads_as_the_default_and_never_fails_the_load(bad):
    stored = {k: bad for k in OLD_SETTINGS if k != "full_read_every_days" or bad != 2.5}  # days may carry a fraction
    got = profile.Settings.model_validate(stored)
    assert {k: getattr(got, k) for k in stored} == {k: OLD_SETTINGS[k] for k in stored}
    assert profile.Criteria.model_validate({"results_per_search": bad}).results_per_search == 20


def test_a_number_has_a_least_of_one_and_no_most():
    big = profile.Settings(scan_again_hours=1, full_read_every_days=1.0, details_a_night=10**9, site_read_pages=10**9,
                           learn_tries=10**6, learn_rounds=10**6, recheck_after_days=10**5,
                           rechecks_a_night=10**6)
    assert (big.scan_again_hours, big.full_read_every_days, big.details_a_night) == (1, 1.0, 10**9)
    assert profile.Criteria(results_per_search=10**7).results_per_search == 10**7
    with pytest.raises(ValidationError):
        profile.Settings.model_validate({"full_read_every_days": 0.5, "extra": 1})  # an unknown field is still refused


def test_a_blank_search_focus_reads_as_the_default_and_a_typed_one_is_kept_tidied():
    assert profile.Criteria(default_focus="   ").default_focus == profile.DEFAULT_FOCUS
    assert profile.Criteria(default_focus=" the  data roles ").default_focus == "the data roles"


# --- Search focus -------------------------------------------------------------------------------------------------


async def _focus_of_the_round(**start) -> str:
    async with db.session_factory()() as session:
        started = await run.start_round(session, OWNER, **start)
        await session.commit()
        instance = await session.get(ProcInstance, started.instance_id)
        assert instance is not None
        return instance.data["focus"]


async def test_a_search_with_no_focus_is_aimed_at_the_owners_search_focus(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    assert await _focus_of_the_round() == "all of the profile's target functions", "unset: today's words"
    async with db.session_factory()() as session:
        started = (await session.scalars(select(run.SearchRun))).one()
        started.status = "done"
        await session.commit()
    await save_criteria(OWNER, default_focus="the data roles")
    assert await _focus_of_the_round() == "the data roles"


async def test_a_focus_given_to_search_now_wins_over_the_search_focus(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_criteria(OWNER, default_focus="the data roles")
    assert await _focus_of_the_round(focus="banks") == "banks"


# --- How often a filtered board is read in full ---------------------------------------------------------------------


def test_a_filtered_board_is_read_in_full_as_often_as_the_owner_says(monkeypatch):
    now = datetime(2026, 11, 20, 1, 0, tzinfo=UTC)
    employer = SimpleNamespace(read_full_at=now - timedelta(days=3), read_asked="k", board={}, ats="x")
    default = inspect.signature(postings.plan).parameters["full_read_every_days"].default
    assert default == 6.5, "unset: half a day short of a week, as before"
    monkeypatch.setattr(postings, "read_key", lambda e, w: "k")  # the board's own fingerprint is not under test
    assert postings.plan(employer, None, now).new_days == 4, "three days since the full read: only what is new"
    assert postings.plan(employer, None, now, full_read_every_days=2).new_days is None, "past two days: full"
    assert postings.plan(employer, None, now, full_read_every_days=30).new_days == 4


# --- Detail pages a site is asked for in a night ---------------------------------------------------------------------


async def test_a_sites_night_asks_for_as_many_detail_pages_as_the_owner_allows(js, monkeypatch):
    asked: list[str] = []

    async def read_detail(_fetch, _recipe, ext_id):
        asked.append(ext_id)
        return SimpleNamespace(text=f"text of {ext_id}")

    monkeypatch.setattr(skills, "parse_recipe", lambda _r: skills.RequestRecipe.model_construct(detail=object()))
    monkeypatch.setattr(skills, "read_detail", read_detail)
    assert inspect.signature(recipe_live.with_details).parameters["details_a_night"].default == 400
    row = SimpleNamespace(owner=OWNER, recipe={})

    def listing():
        return SimpleNamespace(postings=[{"ext_id": f"e{i}"} for i in range(5)])

    async with db.session_factory()() as session:
        assert await recipe_live.with_details(session, polite.Fetcher(), row, listing(), None) == 5, "unset: all five"
        asked.clear()
        assert await recipe_live.with_details(session, polite.Fetcher(), row, listing(), None, 2) == 2
    assert asked == ["e0", "e1"]


# --- Most pages and most minutes of one site read ---------------------------------------------------------------------


def test_one_site_read_is_held_to_the_owners_pages_and_has_no_minutes_of_its_own():
    run_args = inspect.signature(page_run.run).parameters
    assert (run_args["seconds"].default, run_args["most_pages"].default) == (None, 400), "unset: as before"
    assert site_reads._page_limits(None) == {}
    assert site_reads._page_limits(profile.Settings(site_read_pages=7)) == {"most_pages": 7}


# --- When a site is switched off ---------------------------------------------------------------------------------


async def test_a_site_whose_learning_failed_as_often_as_the_owner_allows_is_switched_off(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, learn_tries=2)
    async with db.session_factory()() as session:
        site = make_site(await make_employer(session, "Co one"), "https://one.example.test/jobs", on=True)
        session.add(site)
        await session.flush()
        await browser_reader.learn_failed(session, [site], "the page changed")
        assert site.on is True and site.learn_tries == 1, "one failed learn is within two"
        await browser_reader.learn_failed(session, [site], "the page changed")
        assert (site.on, site.off_by) == (False, "app"), "the second is the owner's limit"


async def test_by_default_two_failed_learns_switch_a_site_off(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        site = make_site(await make_employer(session, "Co two"), "https://two.example.test/jobs", on=True)
        session.add(site)
        await session.flush()
        await browser_reader.learn_failed(session, [site], "the page changed")
        assert site.on is True
        await browser_reader.learn_failed(session, [site], "the page changed")
        assert site.on is False


async def test_a_project_is_given_up_after_as_many_rounds_as_the_owner_allows(js, monkeypatch):
    async def after_rounds(n: int) -> bool:
        async def before(_session, _project, _plan):
            return n

        monkeypatch.setattr(autostart, "rounds_before", before)
        async with db.session_factory()() as session:
            return await autostart.over_cap(session, SimpleNamespace(owner=OWNER), None)  # type: ignore[arg-type]

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    assert [await after_rounds(n) for n in (14, 15)] == [False, True], "unset: the old fifteen"
    await save_settings(OWNER, learn_rounds=3)
    assert [await after_rounds(n) for n in (2, 3)] == [False, True]


def _answers(request):
    import httpx

    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="")
    return httpx.Response(200, html="<html><title>Jobs</title><body>" + "Open roles. " * 200 + "</body></html>")


async def _looked_at(**settings) -> set[str]:
    """Three sites the app switched off 45, 20 and 3 days ago, each one that can be read now: the ones the night looked
    at again (and so switched on), with the owner's `settings` in force."""
    from app.sites.models import Site
    from app.timeutil import utc_now
    from tests.jobsearch.test_inbox_quality import _fetcher

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        ids = {}
        for name, age in (("old", 45), ("mid", 20), ("new", 3)):
            site = make_site(await make_employer(session, f"Co {name}"), f"https://{name}.example.test/jobs",
                             on=False, off_by="app", off_note="it asks not to be read",
                             off_at=utc_now() - timedelta(days=age))
            session.add(site)
            await session.flush()
            ids[name] = site.id
        await session.commit()
    await save_settings(OWNER, **settings)
    async with db.session_factory()() as session:
        fetch = _fetcher(_answers)
        try:
            await read_probe.recheck_unreadable(session, OWNER, fetch)
        finally:
            await fetch.close()
        await session.commit()
        return {name for name, site_id in ids.items() if (await session.get(Site, site_id)).on}


async def test_by_default_a_switched_off_site_is_looked_at_again_after_a_month(js):
    assert await _looked_at() == {"old"}


async def test_the_owners_days_decide_when_a_switched_off_site_is_looked_at_again(js):
    assert await _looked_at(recheck_after_days=10) == {"old", "mid"}


async def test_the_owners_most_a_night_limits_the_looks_longest_unchecked_first(js):
    assert await _looked_at(recheck_after_days=1, rechecks_a_night=1) == {"old"}
