"""The owner's `browser.try_item` action (docs/PRD.md path 50.5): it runs one queued browser item through the code
worker's own path, at any hour, and settles it as the worker does. A dry run names the item and changes nothing; a held
item, a stopped host, a session's item and an unknown site are refused in words. Fake page-browser driver: no browser,
no network, no sleeping."""

from datetime import timedelta

import pytest

from app import db
from app import settings as app_settings
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import queue as bq
from app.jobsearch.models import BrowserDomain
from app.jobsearch.owner_actions import runner
from app.jobsearch.research import analysis
from app.sites.models import Site
from app.timeutil import utc_now
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import NOW, ONE, _role, _sourced, static_page
from tests.jobsearch.test_camoufox_code_worker import FakeDriver
from tests.jobsearch.test_owner_actions import _snapshot
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "example_world")

HOST = "careers.northwind1.test"
SKIP = ("js_action_runs", "js_trail_events")


@pytest.fixture(autouse=True)
def page_browser(monkeypatch):
    FakeDriver.made, FakeDriver.pages, FakeDriver.gate = [], {}, None
    monkeypatch.setattr(cf, "_shared", cf.SharedBrowser(make=FakeDriver, idle=60))
    monkeypatch.setattr(app_settings.settings, "owner", OWNER)

    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def _queued(*numbers: int) -> None:
    await browser_world(extra_sites=False)
    for n in numbers:
        if n == 1:
            await _sourced(1)
        else:  # another role sourced at a page of the same host
            link = f"https://{HOST}/jobs/{n}"
            await _role(n, url=link, board_url=f"https://www.{ONE}/jobs/view/{1000 + n}", source_url=link,
                        source_kind="employer", sourced_at=NOW, analysis_state=analysis.NO_TEXT)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url=f"https://{HOST}/jobs", kind="job_board", read_by="browser",
                         created_at=NOW))
        await session.commit()


async def test_a_dry_run_names_the_item_and_changes_nothing(js):
    await _queued(1)
    before = await _snapshot(skip=SKIP)
    dry = await runner.do(OWNER, "browser.try_item", {"site": HOST}, True)
    assert dry["ok"] is True and "run the read item" in dry["said"]
    assert dry["result"]["kind"] == "read" and dry["result"]["host"] == HOST and dry["result"]["tries"] == 0
    assert dry["result"]["would_run"] is True and dry["result"]["browser"] == "camoufox"
    assert await _snapshot(skip=SKIP) == before and FakeDriver.made == []


async def test_a_site_runs_its_oldest_waiting_item_and_settles_it_as_the_code_worker_does(js):
    await _queued(1, 2)
    FakeDriver.pages[f"https://{HOST}/jobs/1"] = {"html": static_page()}
    FakeDriver.pages[f"https://{HOST}/jobs/2"] = {"html": static_page(title="Programs Director 2")}
    async with db.session_factory()() as session:  # the second item was queued first
        both = await items(kind="read")
        oldest = next(r for r in both if r.link.endswith("/2"))
        (await session.get(type(oldest), oldest.id)).created_at = NOW - timedelta(hours=1)
        await session.commit()
    ran = await runner.do(OWNER, "browser.try_item", {"site": HOST})
    assert ran["ok"] is True, ran
    got = ran["result"]
    assert (got["status"], got["item"], got["kind"], got["host"]) == ("ran", str(oldest.id), "read", HOST)
    assert got["outcome"]["state"] == "done" and got["outcome"]["result"] == "text" and "seconds" in got
    assert FakeDriver.made[0].visited == [f"https://{HOST}/jobs/2"]
    states = {str(r.id): r.state for r in await items(kind="read")}
    assert sorted(states.values()) == ["done", "waiting"] and states[str(oldest.id)] == "done"


async def test_one_item_by_its_id_runs_whatever_the_hour_and_the_item_waiting_for_a_retry(js):
    await _queued(1)
    row = (await items(kind="read"))[0]
    async with db.session_factory()() as session:
        (await session.get(type(row), row.id)).next_at = utc_now() + timedelta(days=2)
        await session.commit()
    FakeDriver.pages[f"https://{HOST}/jobs/1"] = {"html": static_page()}
    ran = await runner.do(OWNER, "browser.try_item", {"item": str(row.id)})
    assert ran["result"]["status"] == "ran" and (await items(kind="read"))[0].state == "done"


async def test_a_held_item_is_refused_in_words_and_never_run(js):
    await _queued(1)
    row = (await items(kind="read"))[0]
    async with db.session_factory()() as session:
        held = await session.get(type(row), row.id)
        held.state, held.leased_by, held.lease_until = "leased", "browser-abc", utc_now() + timedelta(minutes=5)
        await session.commit()
    ran = await runner.do(OWNER, "browser.try_item", {"item": str(row.id)})
    assert ran["result"]["status"] == "refused" and "held by browser-abc" in ran["result"]["refusal"]
    assert FakeDriver.made == [] and (await items(kind="read"))[0].state == "leased"
    bysite = await runner.do(OWNER, "browser.try_item", {"site": HOST})
    assert bysite["result"]["status"] == "refused" and "no waiting browser item" in bysite["result"]["refusal"]


async def test_a_stopped_host_is_refused_in_words_and_never_run(js):
    await _queued(1)
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain=HOST, blocks=1, stopped_at=utc_now(), stopped_for="403",
                                  refusals=1, stopped_until=utc_now() + timedelta(hours=5)))
        await session.commit()
    ran = await runner.do(OWNER, "browser.try_item", {"site": HOST})
    assert ran["result"]["status"] == "refused" and "stopped or resting" in ran["result"]["refusal"]
    assert FakeDriver.made == [] and (await items(kind="read"))[0].state == "waiting"


async def test_an_unknown_site_and_an_unknown_item_are_refused(js):
    await _queued(1)
    for args in ({"site": "nowhere.example.test"}, {"item": "00000000-0000-0000-0000-000000000000"}, {}):
        ran = await runner.do(OWNER, "browser.try_item", args)
        assert ran["ok"] is False, (args, ran)
    assert FakeDriver.made == []


async def test_a_session_s_map_item_is_refused_in_words(js):
    await _queued()
    async with db.session_factory()() as session:
        from app.jobsearch.models import BrowserItem

        session.add(BrowserItem(owner=OWNER, kind="map", target=HOST, site=HOST, link=f"https://{HOST}/jobs",
                                domain="northwind1.test", state="waiting", next_at=NOW - timedelta(days=1),
                                created_at=NOW))
        await session.commit()
    ran = await runner.do(OWNER, "browser.try_item", {"site": HOST})
    assert ran["result"]["status"] == "refused" and "session's" in ran["result"]["refusal"]
    assert (await items(kind="map"))[0].state == "waiting"
