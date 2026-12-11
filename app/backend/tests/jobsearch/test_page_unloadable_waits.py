"""A page the page browser cannot load at all (a load that timed out, a network-level load error) counts like a site
that is down (the owner, 2026-12-08: "yes count it like a site that's down"; PRD 28.5, 28.5c, 48.14): it spends no try,
closes no role as Noise and is tried again on the first ticked hour of a later calendar day, with no cap on repeats. A
refusal, a bot check, a 404, a page that loads with no text, a crashed tab and a closed browser keep the handling they
had (the 2026-11-13 ruling: a role code cannot read is closed as noise). Fake readers and a fake tab: no browser, no
network."""

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import db, night_log
from app.jobsearch import stages
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import handback as bh
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import takeable
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.fetch import fault, host_stops, light_check, polite
from app.jobsearch.models import BrowserItem, Opportunity
from app.jobsearch.profile import schema as profile_schema
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import hours
from tests.builders import WORKER, browser_world, hand_back, items, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_work import _role as session_role
from tests.jobsearch.test_noise import _lines
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0002"
ROLE_ID = uuid.uuid5(uuid.NAMESPACE_URL, "the-role")
HOST = "careers.northwind1.test"
UNLOADED = browser_code.PageUnloadable("a page of the page browser would not load: Page.goto: Timeout 60000ms exceeded")
#: (kind, code_only): every kind of item code reads, and the code-only slice of the two role kinds
KINDS = [(bp.LISTING, False), (bp.RECORD, False), (bp.READ, False), (bp.READ, True), (bp.SOURCE, True),
         (bp.SOURCE, False)]


@pytest.fixture(autouse=True)
def chosen(monkeypatch):
    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def _item(monkeypatch, kind: str, code_only: bool, reader, *, tries: int = 0, n: int = 0,
                host: str = HOST) -> uuid.UUID:
    """One waiting item of `kind` for a role in Followup needed, read by the fake `reader` (`n`: a later one)."""
    if n == 0:
        await browser_world(extra_sites=False)

    async def not_made(*args, **kwargs) -> int:
        return 0

    monkeypatch.setattr(bq, "refresh", not_made)  # the queue is not asked to remake or drop items: the test's own stays
    async with db.session_factory()() as session:
        role = Opportunity(id=ROLE_ID if n == 0 else uuid.uuid4(), owner=OWNER, slug=f"role-{n + 1}",
                           company="Northwind Cooperative", title=f"Operations Lead {n}",
                           status="followup_needed", origin="scout", match_key=f"northwind|operations-lead-{n}",
                           found=date(2026, 11, 1))
        session.add(role)
        await session.flush()
        item = BrowserItem(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"{kind}-{code_only}-{n}"), owner=OWNER, kind=kind, target=str(role.id),
            role_id=None if kind == bp.RECORD else role.id, link=f"https://{host}/jobs/7001", domain=host,
            site=host if kind == bp.RECORD else None, state="waiting", tries=tries, next_at=NOW, priority=0,
            order_at=NOW, created_at=NOW, code_only=code_only)
        session.add(item)
        await session.commit()
        item_id = item.id
    monkeypatch.setattr(browser_code, "listing_by_code", reader)
    monkeypatch.setattr(browser_code, "source_by_code", reader)
    monkeypatch.setattr(browser_code, "read_by_code", reader)
    monkeypatch.setattr(recipe_record, "record_by_code", reader)
    bp.code_running(OWNER, True)
    return item_id


def _raising(fault_):
    async def read(*args, **kwargs):
        raise fault_

    return read


def _returning(answer: dict):
    async def read(*args, **kwargs):
        return answer

    return read


async def _after(item_id: uuid.UUID) -> BrowserItem:
    async with db.session_factory()() as session:
        return await session.get(BrowserItem, item_id)


async def _later_day(code_only: bool, now: datetime = NOW) -> datetime:
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    return hours.later_day_tick(settings, takeable.grid_of_item(code_only), now)


@pytest.fixture
def passed_on(monkeypatch):
    """The ids of the items code handed on to a session."""
    seen: list = []

    async def spy(session, owner, sid, item_id, why, now=None):
        seen.append(item_id)

    monkeypatch.setattr(browser_code.browser_door, "code_pass_on", spy)
    return seen


# --- the classifier (one pure function) -------------------------------------------------------------------------


@pytest.mark.parametrize("detail", [
    "Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to \"https://x.test/\", waiting until \"load\"",
    "Page.wait_for_load_state: Timeout 60000ms exceeded",
    "Page.goto: net::ERR_CONNECTION_RESET at https://x.test/",
    "Page.goto: net::ERR_CONNECTION_REFUSED at https://x.test/",
    "Page.goto: NS_ERROR_NET_RESET",
    "Page.goto: NS_ERROR_CONNECTION_REFUSED",
    "Page.goto: connection closed while loading",
    "Page.goto: connection refused",
    "Page.goto: connection reset by peer",
])
def test_a_page_that_cannot_be_loaded_at_all_is_unloadable(detail):
    assert bp.unloadable_text(detail) is True


@pytest.mark.parametrize("detail", [
    "Page.evaluate: Target crashed",
    "Page.goto: Target page, context or browser has been closed",
    "Browser has been closed",
    "Page.goto: Protocol error (Page.navigate): Cannot navigate to invalid URL about:nowhere",
    "Page.goto: NS_ERROR_PROXY_CONNECTION_REFUSED",
    "Page.goto: NS_ERROR_PROXY_FORBIDDEN",
    "the page said no",
    "Page.goto: NS_ERROR_UNKNOWN_HOST",
    "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.test/",
    "Page.goto: name not resolved",
    "",
])
def test_a_crashed_tab_a_closed_browser_and_the_tunnel_are_not_unloadable(detail):
    assert bp.unloadable_text(detail) is False


async def test_a_timeout_with_no_words_is_unloadable_at_the_browsers_load():
    """The outer wait of a load that never answers raises asyncio's own empty `TimeoutError` (`PageDriver.navigate`)."""
    driver = object.__new__(cf.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, night_log.Bounded(256)

    async def never(*_a, **_k):
        raise TimeoutError()

    class Tab:
        goto = staticmethod(never)
        url = "about:blank"

    with pytest.raises(browser_code.PageUnloadable, match="would not load"):
        await driver.navigate(Tab(), f"https://{HOST}/x")


async def test_a_load_error_of_the_network_is_unloadable_and_a_crash_is_not_at_the_browsers_load():
    driver = object.__new__(cf.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, night_log.Bounded(256)

    def tab(message: str):
        async def goto(*_a, **_k):
            raise RuntimeError(message)

        return type("Tab", (), {"goto": staticmethod(goto), "url": "about:blank"})()

    with pytest.raises(browser_code.PageUnloadable):
        await driver.navigate(tab("Page.goto: net::ERR_CONNECTION_RESET"), f"https://{HOST}/x")
    with pytest.raises(cf.PageWouldNotLoad) as crashed:
        await driver.navigate(tab("Page.goto: Target crashed"), f"https://{HOST}/x")
    assert not isinstance(crashed.value, browser_code.PageUnloadable)


async def test_a_document_that_answered_a_refusal_and_then_timed_out_is_no_unloadable_page():
    """The refusal comes first: a 403 or 429 the document answered is read as the site's answer, as it was."""
    driver = object.__new__(cf.PageDriver)
    driver._seen, driver._went, driver._tags = {}, {}, night_log.Bounded(256)

    class Tab:
        url = "about:blank"

        async def goto(self, *_a, **_k):
            driver._seen[self].append(SimpleNamespace(status=429, request=SimpleNamespace(resource_type="document")))
            raise RuntimeError("Page.goto: Timeout 60000ms exceeded")

    tab = Tab()
    with pytest.raises(cf.PageWouldNotLoad) as refused:
        await driver.navigate(tab, f"https://{HOST}/x")
    assert not isinstance(refused.value, browser_code.PageUnloadable)


# --- the note ---------------------------------------------------------------------------------------------------


def test_the_note_reads_as_a_site_that_is_down_and_as_nothing_else():
    note = f"{bp.NO_LOAD_NOTE} (Page.goto: Timeout 60000ms exceeded)"
    assert not bh._NO_TAB.search(note), "no tab was missing: the hand-back must not rest it as one"
    assert fault.own_failure(note) is False
    assert host_stops.is_site_down(note) is True
    assert fault.judge(fault.Note(note)).whose is fault.Whose.SITE_DOWN
    assert len(bh._note(note, "say why")) == len(note) <= bp.NOTE_MAX
    assert "browser would not" not in bp.NO_LOAD_NOTE and "tab" not in bp.NO_LOAD_NOTE


# --- every kind of item waits for a later day ------------------------------------------------------------------


@pytest.mark.parametrize("start_tries", [0, profile_schema.UNREADABLE_TRIES])
@pytest.mark.parametrize(("kind", "code_only"), KINDS)
async def test_an_item_whose_page_cannot_be_loaded_waits_for_a_later_day_with_no_try(
        js, monkeypatch, passed_on, kind, code_only, start_tries):
    item_id = await _item(monkeypatch, kind, code_only, _raising(UNLOADED), tries=start_tries)
    await browser_code.code_once(OWNER, CODE, NOW)
    item = await _after(item_id)
    assert (item.state, item.tries) == ("waiting", start_tries)
    assert item.next_at == await _later_day(code_only)
    assert item.next_at - NOW > timedelta(hours=1)
    assert (item.last_note or "").startswith(bp.NO_LOAD_NOTE) and "Timeout 60000ms" in item.last_note
    assert "page of the page browser" not in item.last_note, "the browser's own words read as a missing tab"
    assert passed_on == [], "no session is handed a page the browser cannot load"
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, ROLE_ID)
    assert (role.status, role.ended_reason) == ("followup_needed", None)
    assert await _lines(ROLE_ID) == []  # nothing closed it as noise


@pytest.mark.parametrize(("kind", "code_only"), [(bp.LISTING, False), (bp.READ, True), (bp.SOURCE, True)])
async def test_it_is_tried_again_each_later_day_without_end(js, monkeypatch, passed_on, kind, code_only):
    item_id = await _item(monkeypatch, kind, code_only, _raising(UNLOADED))
    at = NOW
    for _ in range(profile_schema.UNREADABLE_TRIES + 3):
        await browser_code.code_once(OWNER, CODE, at)
        item = await _after(item_id)
        assert (item.state, item.tries) == ("waiting", 0)
        at = item.next_at
    assert item.next_at > NOW + timedelta(days=profile_schema.UNREADABLE_TRIES)
    assert await _lines(ROLE_ID) == []


# --- what keeps today's handling -------------------------------------------------------------------------------


@pytest.mark.parametrize("fault_", [
    browser_code.BrowserUnavailable("the page could not be asked: Page.evaluate: Target crashed"),
    browser_code.PageCrashed("a tab of the page browser crashed"),
    browser_code.BrowserUnavailable("a page of the page browser would not load: Page.goto: Target crashed"),
])
async def test_a_crashed_tab_is_still_a_counted_try(js, monkeypatch, fault_):
    item_id = await _item(monkeypatch, bp.LISTING, False, _raising(fault_))
    await browser_code.code_once(OWNER, CODE, NOW)
    assert (await _after(item_id)).tries == 1


async def test_a_closed_browser_still_waits_a_quarter_of_an_hour_with_no_try(js, monkeypatch):
    item_id = await _item(monkeypatch, bp.LISTING, False,
                          _raising(browser_code.BrowserUnavailable("browser has been closed")))
    await browser_code.code_once(OWNER, CODE, NOW)
    item = await _after(item_id)
    assert (item.state, item.tries, item.next_at) == ("waiting", 0, NOW + bh.TAB_RETRY)


@pytest.mark.parametrize("answer", [
    {"result": bp.UNREADABLE, "note": "nothing to show"},  # a page that loaded with no text
    {"result": bp.GONE, "note": "the page said 404 not found"},
    {"result": bp.BLOCKED, "note": "403 forbidden: a bot check stayed"},
])
async def test_a_page_that_loaded_keeps_the_handling_it_had(js, monkeypatch, answer):
    item_id = await _item(monkeypatch, bp.LISTING, False, _returning(answer))
    await browser_code.code_once(OWNER, CODE, NOW)
    item = await _after(item_id)
    assert item.last_result == answer["result"]
    assert not (item.last_note or "").startswith(bp.NO_LOAD_NOTE)
    if answer["result"] == bp.UNREADABLE:
        assert item.tries == 1


async def test_our_own_connection_being_down_keeps_its_quarter_of_an_hour(js, monkeypatch):
    item_id = await _item(monkeypatch, bp.LISTING, False, _raising(UNLOADED))

    async def own(fetch, url):
        return light_check.Verdict(light_check.OWN)

    monkeypatch.setattr(light_check, "on", True)
    monkeypatch.setattr(light_check, "after", own)
    await browser_code.code_once(OWNER, CODE, NOW)
    item = await _after(item_id)
    assert (item.state, item.tries, item.next_at) == ("waiting", 0, NOW + bh.TAB_RETRY)


async def test_the_one_light_ping_is_made_for_it_as_for_a_site_that_is_down(js, monkeypatch):
    item_id = await _item(monkeypatch, bp.LISTING, False, _raising(UNLOADED))
    asked: list[str] = []

    async def down(fetch, url):
        asked.append(url)
        return light_check.Verdict(light_check.DOWN)

    monkeypatch.setattr(light_check, "on", True)
    monkeypatch.setattr(light_check, "after", down)
    await browser_code.code_once(OWNER, CODE, NOW)
    item = await _after(item_id)
    assert len(asked) == 1 and HOST in asked[0]
    assert (item.state, item.tries, item.next_at) == ("waiting", 0, await _later_day(False))


async def test_three_sites_in_a_row_that_cannot_be_loaded_pause_reading_as_three_that_are_down(js, monkeypatch):
    """The three-hosts-in-a-row pause counts it as it counts a site that is down: each page's one light ping fails, the
    third pauses reading, and no further page is loaded (`page_guards`)."""
    ids = []
    for n, host in enumerate(("careers.one-employer.test", "careers.two-employer.test", "careers.three-employer.test")):
        ids.append(await _item(monkeypatch, bp.READ, True, _raising(UNLOADED), n=n, host=host))

    async def not_connected(self, url):
        return False

    monkeypatch.setattr(polite.Fetcher, "ping", not_connected)
    monkeypatch.setattr(light_check, "on", True)
    light_check.reset()
    for n in range(len(ids)):
        await browser_code.code_once(OWNER, CODE, NOW + timedelta(minutes=n))
    assert [(await _after(i)).tries for i in ids] == [0, 0, 0]
    assert light_check.paused()
    with pytest.raises(browser_code.ConnectionDown):
        await browser_code.page_guards()
    light_check.reset()


# --- a session's hand-back --------------------------------------------------------------------------------------


async def test_a_session_that_met_a_page_that_would_not_load_uses_no_try_and_waits_for_a_later_day(js):
    await browser_world(extra_sites=False)
    await session_role(1)
    got = await next_item(WORKER, NOW)
    bh.note_page_unloaded(got["item"]["item_id"])  # the app's own digest could not load the page
    await hand_back(WORKER, got["item"]["item_id"], "not_found", now=NOW, note="the page never opened for me")
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert row.next_at == await _later_day(bool(row.code_only))
    assert stages.NOISE not in (row.last_note or "")


async def test_a_session_note_alone_never_makes_a_page_unloadable(js):
    await browser_world(extra_sites=False)
    await session_role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "not_found", now=NOW, note="no posting with this title on the site")
    assert (await items(kind="source"))[0].tries == 1
