"""A site-learning round that failed only because the site did not answer uses no round and waits for the next night
(docs/PRD.md 29.2): the check names the cause, `autostart.rounds_before` does not count such a round, and the project
is not offered to a session until the owner's next off hours begin. A round that failed on its own work counts as
before."""

from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.adapters import Listing
from app.jobsearch.fetch import polite
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import hours
from app.sites import autostart, plan_check, site_check
from app.sites import tools as site_tools
from app.sites.base import SITE_DOWN
from app.sites.models import ReviewReport
from tests.sites.builders import first_round
from tests.support import OWNER, load_profile


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://x.example.test/jobs")
    return httpx.HTTPStatusError("bad", request=request, response=httpx.Response(code, request=request))


def test_only_a_site_that_did_not_answer_is_down():
    assert site_check.site_down(httpx.ReadTimeout("slow")) is True
    assert site_check.site_down(httpx.RemoteProtocolError("closed")) is True
    assert site_check.site_down(_status_error(503)) is True
    assert site_check.site_down(_status_error(404)) is False


def test_a_checks_cause_is_site_down_only_when_every_finding_is_down_and_else_its_sorted_constant_sentences():
    down = site_check._finding("Nothing came back", "the site did not answer (ReadTimeout)", down=True)
    own = site_check._finding("Postings with no title", "2 of 9")
    no_link = site_check._finding("Postings with no link", "1 of 9")
    assert site_check._result([down], 0)["cause"] == SITE_DOWN
    # (2.48.0: a check that is off plan for another reason names it, the constant sentence `oversight` compares rounds
    # by; before, only the site being down was named. PRD 29.)
    assert site_check._result([down, own], 0)["cause"] == "Nothing came back + Postings with no title"
    assert site_check._result([own], 9)["cause"] == "Postings with no title"
    assert site_check._result([no_link, own], 9)["cause"] == "Postings with no link + Postings with no title"
    assert site_check._result([own, own], 9)["cause"] == "Postings with no title"
    assert "cause" not in site_check._result([], 9)


async def _next_plan(plan):
    return SimpleNamespace(version=plan.version + 1)


async def test_a_round_that_failed_only_because_the_site_was_down_uses_no_round(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, plan, _conn, _act = await first_round(
            session, check_says, differences={"a": ("the site did not answer (ReadTimeout)", SITE_DOWN),
                                               "b": ("the site did not answer (ReadTimeout)", SITE_DOWN)})
        assert await plan_check.site_was_down(session, project.id, plan.id) is True
        assert await autostart.rounds_before(session, project, await _next_plan(plan)) == 0


async def test_a_round_that_failed_on_its_own_work_still_uses_a_round(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, plan, _conn, _act = await first_round(
            session, check_says, differences={"a": ("the site did not answer (ReadTimeout)", SITE_DOWN),
                                               "b": "only 3 of 40 postings came back"})
        assert await plan_check.site_was_down(session, project.id, plan.id) is False
        assert await autostart.rounds_before(session, project, await _next_plan(plan)) == 1


async def test_a_project_whose_site_was_down_rests_to_a_later_days_ticked_hour_and_is_offered_after(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, plan, _conn, _act = await first_round(
            session, check_says, differences={"a": ("the site did not answer (ReadTimeout)", SITE_DOWN)})
        report = await session.scalar(select(ReviewReport).where(ReviewReport.project_id == project.id))
        settings = (await profile_store.current(session, OWNER)).settings
        assert await plan_check.resting_projects(session, OWNER, [project.id]) == {project.id}
        assert [w["project"].id for w in await site_tools.waiting_projects(session, OWNER)] == []
        after = hours.later_day_tick(settings, "scout_boards", report.updated_at) + timedelta(minutes=1)
        assert await plan_check.resting_projects(session, OWNER, [project.id], after) == set()


async def test_a_project_whose_round_failed_on_its_own_work_does_not_rest(js, check_says):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, _plan, _conn, _act = await first_round(
            session, check_says, differences={"a": "only 3 of 40 postings came back"})
        assert await plan_check.resting_projects(session, OWNER, [project.id]) == set()
        assert [w["project"].id for w in await site_tools.waiting_projects(session, OWNER)] == [project.id]


async def test_a_check_hit_by_our_own_connection_being_down_is_down_with_no_asks_not_to_be_read_finding(monkeypatch):
    """Found 2026-12-01 night diagnosis: `OwnConnectionDown` (a `Refused`) was worded as the site asking not to be read,
    with no down flag, so `site_was_down` was false and the round was counted. Nothing was read; no site refused."""
    from app.jobsearch.fetch.polite import OwnConnectionDown

    async def fake_site_id(_session, _data):
        return object()

    async def fake_skill(_session, _site_id):
        return SimpleNamespace(recipe="{}", version=1)

    async def fake_read(_recipe, *_more):
        return OwnConnectionDown("three pings failed"), ([], [])

    monkeypatch.setattr(site_check, "_site_id", fake_site_id)
    monkeypatch.setattr(site_check, "current_skill", fake_skill)
    monkeypatch.setattr(site_check, "parse_recipe", lambda _r: object())
    monkeypatch.setattr(site_check, "_read_site", fake_read)

    async def no_release(_session):
        return None

    monkeypatch.setattr(db, "release_if_free", no_release)
    found = await site_check.site_check(None, None, {"item": {"status": "tried"}})
    assert found["cause"] == SITE_DOWN
    assert all(f.get("down") for f in found["found"]) and found["found"]
    assert "asks not to be read" not in str(found["found"])


def _check_reads(monkeypatch, listing, samples=([], [])):
    async def fake_site_id(_session, _data):
        return object()

    async def fake_skill(_session, _site_id):
        return SimpleNamespace(recipe="{}", version=1)

    async def fake_read(_recipe, *_more):
        return listing, samples

    async def no_release(_session):
        return None

    monkeypatch.setattr(site_check, "_site_id", fake_site_id)
    monkeypatch.setattr(site_check, "current_skill", fake_skill)
    monkeypatch.setattr(site_check, "parse_recipe", lambda _r: object())
    monkeypatch.setattr(site_check, "_read_site", fake_read)
    monkeypatch.setattr(db, "release_if_free", no_release)


@pytest.mark.parametrize("own", [polite.Rested("the host is resting"), polite.Stopped("the host was stopped"),
                                 polite.EarlierRefusal("refused earlier")])
async def test_a_check_met_by_the_apps_own_rest_or_stop_is_not_run_and_is_no_finding(monkeypatch, own):
    """Found in the 2026-12-01 code review (site-learning-04): `Rested` and `Stopped` are the app's own state, not an
    answer of the site, yet the check worded them as the site asking not to be read and counted a round."""
    _check_reads(monkeypatch, own)
    found = await site_check.site_check(None, None, {"item": {"status": "tried"}})
    assert found["not_checked"] is True and found["found"] == []
    assert "asks not to be read" not in str(found)


async def test_a_check_met_by_a_site_that_refused_still_says_it_asks_not_to_be_read(monkeypatch):
    _check_reads(monkeypatch, polite.RobotsRefused("robots.txt disallows /jobs"))
    found = await site_check.site_check(None, None, {"item": {"status": "tried"}})
    assert "asks not to be read" in found["found"][0]["detail"] and not found["found"][0].get("down")


def test_site_refused_is_a_refusal_the_site_made_and_nothing_the_app_did():
    assert site_check.site_refused(polite.Refused("no")) is True
    assert site_check.site_refused(polite.RobotsRefused("no")) is True
    for own in (polite.Rested("x"), polite.TurnLate("x"), polite.Stopped("x"), polite.OwnConnectionDown("x"),
                polite.EarlierRefusal("x"),
                polite.NotPublic("x"), httpx.ReadTimeout("x"), ValueError("x")):
        assert site_check.site_refused(own) is False


@pytest.mark.parametrize("own", [polite.Rested("resting"), polite.Stopped("stopped"),
                                 polite.EarlierRefusal("refused earlier")])
async def test_a_sample_link_the_app_would_not_ask_is_not_opened_and_no_finding(own):
    class Fetch:
        async def get(self, url, **_kw):
            raise own

    findings, not_opened = await site_check._open_samples(Fetch(), ["https://x.example.test/jobs/1"])
    assert findings == [] and not_opened == ["https://x.example.test/jobs/1"]


async def test_a_sample_link_a_site_refused_is_still_a_finding():
    class Fetch:
        async def get(self, url, **_kw):
            raise polite.RobotsRefused("no")

    findings, not_opened = await site_check._open_samples(Fetch(), ["https://x.example.test/jobs/1"])
    assert findings[0]["what"] == "A sample link was refused" and not_opened == []


async def test_a_listing_cut_short_by_the_checks_own_time_is_not_checked_against_the_count(monkeypatch):
    """Found in the 2026-12-01 code review (site-learning-05): a board of 2,000 postings could never pass its count
    check, since the check's own 180 seconds ended the read."""
    cut = Listing([{"title": f"t{n}", "url": f"https://x.example.test/{n}"} for n in range(200)], True, None)

    async def run(_fetch, _recipe, **_kw):
        return cut

    async def samples(_fetch, _links):
        return [], []

    monkeypatch.setattr(site_check, "run_recipe", run)
    monkeypatch.setattr(site_check, "_open_samples", samples)
    monkeypatch.setattr(polite, "timeup", lambda _fetch: True)
    listing, _ = await site_check._read_site(object())
    assert isinstance(listing, polite.TurnLate)
    _check_reads(monkeypatch, listing)
    found = await site_check.site_check(None, None, {"item": {"status": "tried", "result": {"expected_count": 2000}}})
    assert found["not_checked"] is True and found["found"] == []


async def test_a_listing_cut_short_for_another_reason_is_still_counted(monkeypatch):
    cut = Listing([{"title": "t", "url": "https://x.example.test/1"}] * 10, True, None)

    async def run(_fetch, _recipe, **_kw):
        return cut

    async def samples(_fetch, _links):
        return [], []

    monkeypatch.setattr(site_check, "run_recipe", run)
    monkeypatch.setattr(site_check, "_open_samples", samples)
    monkeypatch.setattr(polite, "timeup", lambda _fetch: False)
    listing, _ = await site_check._read_site(object())
    assert listing is cut
