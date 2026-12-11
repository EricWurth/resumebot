"""Bot checks are counted (the owner, 2026-11-20: "I am seeing a lot of cloudflare warnings. We should track how often
that is happening on sites, as part of failure tracking."; docs/PRD.md 28.x and 30): every bot check a host shows is one
row with the host, the time and the way the app was reading, written where a check already stops a host; the handling
is unchanged. Where to look counts a site's hosts' rows of the last 14 days. Every host is made up; no network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import go_checks
from app.jobsearch.browser.recipes import html_run
from app.jobsearch.fetch import bot_checks, host_stops
from app.jobsearch.models import BotCheck, BrowserDomain
from app.sites import refusals, skills, where_view
from app.sites.models import Site
from tests.builders import WORKER, browser_world, hand_back, next_item
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through usefixtures)
from tests.jobsearch.test_browser_work import NOW, _role
from tests.support import DEFAULT_OWNER as OWNER

HOST = "board.example.test"
CHECK_PAGE = "<html><body>Just a moment... verify you are human</body></html>"
TODAY = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


async def checks() -> list[BotCheck]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BotCheck).order_by(BotCheck.at))).all())


@pytest.fixture
async def stops(js):
    """The host stops, loaded as the engine loads them at its start."""
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, TODAY)
    yield
    host_stops.reset()


def guard(fetch=None) -> refusals.Guard:
    return refusals.Guard(refusals.table_for(), HOST, skills.SkillError, fetch)


async def pace_of(domain: str) -> BrowserDomain:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == domain))


# --- the recipe path: the refusal table's guard --------------------------------------------------------------------


async def test_a_page_with_no_postings_that_is_a_bot_check_is_a_row_and_the_stop_says_so(stops):
    with pytest.raises(skills.SkillError):
        await guard().page(CHECK_PAGE, None, None, 0)
    [row] = await checks()
    assert (row.host, row.via, row.owner) == (HOST, bot_checks.RECIPE, OWNER)
    pace = await pace_of(HOST)
    assert pace.stopped_for == f"{HOST} showed a bot check", "not 'answered 403'"
    assert pace.refusals == 1, "handled as before: the first refusal pauses the host"


async def test_a_plain_403_is_a_refusal_and_no_bot_check(stops):
    with pytest.raises(skills.SkillError):
        await guard().status(403)
    assert await checks() == []
    assert (await pace_of(HOST)).stopped_for == f"{HOST} answered 403"


async def test_a_503_whose_page_shows_the_challenge_words_is_a_bot_check_and_not_a_rest(stops):
    one = guard()
    with pytest.raises(skills.SkillError) as end:
        await one.status(503, CHECK_PAGE)
    assert end.value.refused is True and one.rests.row == 0, "a stop, not a rest"
    assert [c.via for c in await checks()] == [bot_checks.RECIPE]


async def test_a_503_with_an_ordinary_page_is_still_a_rest(stops):
    one = guard()
    assert await one.status(503, "<html><body>Back soon, we are updating.</body></html>") == refusals.REST
    assert await checks() == []


class Reply:
    def __init__(self, status: int, text: str = "") -> None:
        self.status_code, self.text, self.content, self.url = status, text, text.encode(), f"https://{HOST}/jobs"


async def test_an_html_recipes_list_page_that_answers_a_challenge_status_is_a_bot_check(stops):
    class Fetch:
        refused_hosts: set[str] = set()

        async def get(self, url):
            return Reply(202, "")

    with pytest.raises(skills.SkillError):
        await html_run._list_page(Fetch(), guard(), f"https://{HOST}/jobs")
    assert [(c.host, c.via) for c in await checks()] == [(HOST, bot_checks.RECIPE)]


# --- the hand-back path: a session, the code worker, the board's own browser -----------------------------------------


@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "made_up_boards")
async def test_a_session_that_hands_back_a_bot_check_is_a_row_seen_by_a_session(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="a Cloudflare bot check")
    [row] = await checks()
    assert row.via == bot_checks.SESSION and row.at == NOW


@pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "made_up_boards")
async def test_a_session_that_hands_back_a_plain_refusal_records_no_bot_check(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="HTTP 403: the site refused the page")
    assert await checks() == []


# --- the code reader's detection -------------------------------------------------------------------------------------


@pytest.mark.parametrize("words", [
    "Just a moment...", "Checking your browser before accessing the site",
    "Verifying you are human. This may take a few seconds", "Please verify you are human", "Security verification"])
def test_the_code_reader_tells_the_words_of_a_bot_check(words):
    page = f"<html><body><p>{words}</p></body></html>"
    assert browser_code.page_state(page, "https://x.example.test/job/1") == browser_code.STATE_CHECK


# --- Go's check of a posting in the app's Chrome ---------------------------------------------------------------------


async def test_a_bot_check_in_go_s_tab_check_is_a_row_and_stops_the_host_and_stays_unknown(stops):
    page = SimpleNamespace(html=CHECK_PAGE, url=f"https://{HOST}/job/1", status=200)
    verdict = await go_checks.checked_verdict(page, f"https://{HOST}/job/1", TODAY.date())
    assert verdict == (go_checks.UNKNOWN, "")
    [row] = await checks()
    assert (row.host, row.via) == (HOST, bot_checks.CODE)
    assert host_stops.stopped_reason(HOST), "refused like the others"


async def test_a_posting_page_that_is_no_bot_check_records_nothing(stops):
    page = SimpleNamespace(html="<html><body><h1>Programs Lead</h1> " + "words " * 80 + "</body></html>",
                           url=f"https://{HOST}/job/1", status=200)
    await go_checks.checked_verdict(page, f"https://{HOST}/job/1", TODAY.date())
    assert await checks() == [] and host_stops.stopped_reason(HOST) is None


# --- Where to look ----------------------------------------------------------------------------------------------------


async def test_a_site_counts_its_hosts_bot_checks_of_the_last_14_days_and_no_others(js):
    async with db.session_factory()() as session:
        made = {"owner": OWNER, "kind": "board", "created_at": TODAY}
        quiet = Site(url="https://quiet.example.test", list_name="search", on=True, **made)
        site = Site(url=f"https://{HOST}", list_name="search", on=True, **made)
        avoided = Site(url="https://avoided.example.test", list_name="avoid", on=False, **made)
        session.add_all([quiet, site, avoided])
        for host, days in ((HOST, 1), (f"jobs.{HOST}", 13), (HOST, 15), ("elsewhere.example.test", 1),
                           ("avoided.example.test", 1)):
            session.add(BotCheck(owner=OWNER, host=host, at=datetime.now(UTC) - timedelta(days=days),
                                 via=bot_checks.CODE))
        await session.commit()
        rows = {r["id"]: r for r in await where_view.listing(session, OWNER, with_roles=False)}
    assert rows[str(site.id)]["bot_checks"] == 2, "the host and a subdomain, not the 15 days old one"
    assert rows[str(quiet.id)]["bot_checks"] == 0
    assert rows[str(avoided.id)]["bot_checks"] == 0


# --- the page browser's name (found when a check seen there raised and was never recorded, 2026-11-29) --------------


async def test_a_bot_check_the_page_browser_saw_is_recorded_as_code_and_still_counts_as_a_refusal(stops):
    await host_stops.record_fetch_refusal(f"https://{HOST}/jobs", 403, f"{HOST} showed a bot check", via="camoufox")
    [row] = await checks()
    assert (row.host, row.via) == (HOST, bot_checks.CODE)
    assert host_stops.stopped_reason(HOST)  # the refusal counted as before: the host is paused
    with pytest.raises(ValueError):
        async with db.session_factory()() as session:
            await bot_checks.add(session, OWNER, HOST, "nonsense")
