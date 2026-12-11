"""A refusal or a bot check stops a host for good (the project rules: "a refusal is a stop"; docs/PRD.md path 28): the
browser's
queue ends the domain's items with the reason instead of resting them, and the app's own fetcher skips the host in later
runs. A 429 or a rate-limit page is still only a rest. Boardone is the one exception (2026-11-05, docs/PRD.md
48.14 d): its stop lasts until the owner's next off hours start and then it is read again. No network; made-up names."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import queue as bq
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.models import BrowserDomain, BrowserItem, Opportunity
from tests.builders import ONE, WORKER, WORKER_B, browser_world, hand_back, in_session, items, lease, next_item
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_browser_work import NOW, _role
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import before_the_lock

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "made_up_boards")

BOARDONE = "boardone.test"
#: A refusal met by day, and one met inside the made-up owner's ticked hours (1 to 7 AM, UTC in the tests). A pause
#: lasts a day from the refusal (PRD 25.10: the owner, 2026-11-28, "Next block after 24 hours have passed"), stored as
#: that moment; the grid then picks the first ticked hour at or after it, which the gates in front of the work do.
BY_DAY = datetime(2026, 11, 5, 14, 0, tzinfo=UTC)
IN_THE_NIGHT = datetime(2026, 11, 6, 3, 0, tzinfo=UTC)
A_DAY_ON_BY_DAY = BY_DAY + timedelta(days=1)
THE_NIGHT_AFTER = IN_THE_NIGHT + timedelta(days=1)
#: What a refusal met at `NOW` (22:00 UTC on 10-09, the time the queue tests keep) is stopped until.
NOW_STARTS = NOW + timedelta(days=1)


async def _pace(domain: str) -> BrowserDomain:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == domain))


async def test_a_first_bot_check_pauses_the_domain_and_its_items_wait_and_the_second_ends_them_with_the_reason(js):
    """Old: the first refusal stopped the domain for good and ended its items stuck. New (the owner, 2026-11-19,
    "make it two refusals"): the first pauses it to the next off hours start and its items wait, with no try used and no
    note on a role; a refusal after that pause is the second and stops it for good."""
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    await _role(2)
    got = await next_item(WORKER, NOW)
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="a Cloudflare bot check")
    pace = await _pace(ONE)  # the host that refused, not its domain
    assert (pace.stopped_at, pace.stopped_until, pace.refusals) == (NOW, NOW_STARTS, 1)
    assert pace.cool_until is None, "nothing rests: a stop is not a rest"
    assert "first refusal" in reply["note"]
    assert {r.state for r in await items(kind="source")} == {"waiting"}, "the one it held and the one waiting both wait"
    assert {r.tries for r in await items(kind="source")} == {0}
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role_id)).browser_note is None
    later = NOW_STARTS + timedelta(hours=2)
    got = await next_item(WORKER, later)
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=later, note="a Cloudflare bot check again")
    pace = await _pace(ONE)
    assert (pace.stopped_at, pace.stopped_until, pace.refusals) == (later, None, 2)
    assert "second refusal" in reply["note"]
    assert {r.state for r in await items(kind="source")} == {"stuck"}, "the one it held and the one waiting both end"
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
    assert "Cloudflare" in role.browser_note
    assert (await next_item(WORKER, later + timedelta(days=30)))["stop"] is True


@pytest.mark.parametrize("note", [
    "Browser could not open any tab (Target.createTarget: the tab did not open); page never loaded",
    "the browser's tab did not open twice",
    "DevTools websocket connection lost while loading the page",
    "the browser timed out before the page finished loading"])
async def test_our_own_browser_failing_is_no_stop_and_no_rest_and_the_item_is_tried_again(js, note):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    pace = await _pace("example.test")
    assert pace is None or (pace.stopped_at is None and pace.cool_until is None and not pace.blocks)
    assert "stopped" not in reply.get("note", "") and reply["item"] == "waiting"


async def test_a_scan_the_browser_failed_to_load_ends_as_a_plain_failure_not_a_stop(js):
    await browser_world()
    item_id = await lease("scan", ONE)
    note = "DevTools connection refused: browser is not running"
    reply = await hand_back(WORKER, item_id, "blocked", now=NOW, note=note)
    assert reply["ok"] and reply["result"] == "failed"
    domain = (await items(kind="scan"))[0].domain
    pace = await _pace(domain)
    assert pace is None or (pace.stopped_at is None and pace.cool_until is None)


async def test_a_rate_limit_page_is_still_only_a_rest(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="a rate-limit page, too many requests")
    pace = await _pace("example.test")
    assert pace.stopped_at is None and pace.cool_until == NOW + timedelta(hours=1)
    assert (await items(kind="source"))[0].state == "waiting"


async def test_waiting_items_of_a_stopped_domain_are_ended_by_the_next_look(js):
    await browser_world(extra_sites=False)
    await _role(1)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    assert (await items(kind="source"))[0].state == "waiting"
    await in_session(WORKER, lambda s: _stop(s, ONE, NOW))
    ended = await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW))
    assert ended >= 1 and (await items(kind="source"))[0].state == "stuck"
    assert await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)) == 0, "once"


async def _for_good(session, domain, now, why="answered 403"):
    """A stop for good: a first refusal two days before, whose pause is over, and the second at `now` (the owner,
    2026-11-19: two refusals)."""
    await host_stops.stop(session, OWNER, domain, now - timedelta(days=2), why)
    return await host_stops.stop(session, OWNER, domain, now, why)


async def _stop(session, domain, now):
    await _for_good(session, domain, now)


async def _stuck_by_a_stop(role_number: int = 1):
    """A role with its source item ended by a stop of its site, as a refusal does (the note is the stop's)."""
    await browser_world(extra_sites=False)
    role_id = await _role(role_number)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    await in_session(WORKER, lambda s: _stop(s, ONE, NOW))
    await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW))
    (row,) = await items(kind="source")
    assert row.state == "stuck" and row.last_result == "blocked"
    return role_id


async def _lift(domain: str) -> None:
    """What the owner does in the data to read a site again: the stop's two columns cleared."""
    async with db.session_factory()() as session:
        pace = await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == domain))
        pace.stopped_at = pace.stopped_for = None
        await session.commit()


async def test_an_item_a_stop_ended_comes_back_when_the_stop_is_gone_and_its_role_loses_the_stops_note(js):
    """The owner, 2026-11-15: a stop that is lifted brings back the items it ended."""
    role_id = await _stuck_by_a_stop()
    await _lift(ONE)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    (row,) = await items(kind="source")
    assert (row.state, row.tries, row.last_result, row.last_note, row.done_at) == ("waiting", 0, None, None, None)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role_id)).browser_note is None


async def test_an_item_a_stop_ended_stays_stuck_while_its_host_is_still_stopped(js):
    role_id = await _stuck_by_a_stop()
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW + timedelta(hours=1)))
    (row,) = await items(kind="source")
    assert row.state == "stuck" and row.last_result == "blocked"
    async with db.session_factory()() as session:
        assert "is stopped" in (await session.get(Opportunity, role_id)).browser_note


async def test_an_item_that_ended_unreadable_after_its_tries_stays_stuck_when_no_stop_is_in_force(js):
    await browser_world(extra_sites=False)
    await _role(1)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    async with db.session_factory()() as session:
        row = (await session.scalars(select(BrowserItem).where(BrowserItem.kind == "source"))).one()
        row.state, row.tries, row.last_result = "stuck", 3, "unreadable"
        await session.commit()
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    (row,) = await items(kind="source")
    assert (row.state, row.tries, row.last_result) == ("stuck", 3, "unreadable")


def _fetcher(handle) -> polite.Fetcher:
    """The site's answers are the test's, except that it has no robots.txt: an answer that is not a file or no file (a
    429 or a 403 for it too) is no word that everything is allowed, and nothing is read (the owner, 2026-11-27)."""
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else handle(request)

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)


async def test_a_403_stops_the_host_in_later_runs_too(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    seen: list = []

    def handle(request):
        seen.append(request)
        return httpx.Response(403 if request.url.path == "/jobs" else 404)

    try:
        first = _fetcher(handle)
        try:
            await first.get("https://careers.pfizer-like.test/jobs")
            raise AssertionError("a 403 is a stop")
        except polite.Refused:
            pass
        pace = await _pace("careers.pfizer-like.test")
        assert pace.stopped_at is not None and "403" in pace.stopped_for
        host_stops.reset()  # a new run: the app's start loads what is stored
        async with db.session_factory()() as session:
            await host_stops.load(session, OWNER)
        asked = len(seen)
        try:
            await _fetcher(handle).get("https://careers.pfizer-like.test/other")
            raise AssertionError("the host stays stopped")
        except polite.Refused as exc:
            assert "stopped" in str(exc)
        assert len(seen) == asked, "nothing was sent"
    finally:
        host_stops.reset()


async def test_a_429_rests_the_host_but_never_stops_it_for_good(js):
    """Old: a 429 with a Retry-After over the cap came back as a 429 reply with nothing recorded. New (the owner,
    2026-11-24, "Yes to the first four."): it raises Rested and records a rest to the next off hours; still no stop for
    good (the row has an end time and no refusals counted)."""
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    try:
        fetch = _fetcher(lambda r: httpx.Response(429, headers={"Retry-After": "9999"}) if r.url.path == "/jobs"
                         else httpx.Response(404))
        with pytest.raises(polite.Rested):
            await fetch.get("https://slow.example/jobs")
        assert host_stops.stopped_reason("slow.example")
        row = await _pace("slow.example")
        assert row is not None and row.stopped_until is not None and row.refusals == 0
    finally:
        host_stops.reset()




async def test_a_403_stops_only_the_host_that_refused_not_its_sister_hosts(js):
    """One board page's 403 stopped the registrable domain, and with it the job system's API host and
    every other employer's board on the shared platform. A stop applies to the host that refused (PRD path 28)."""
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    seen: list = []

    def handle(request):
        seen.append(request.url.host)
        return httpx.Response(403 if request.url.host == "boards.shared.test" else 200, text="ok")

    try:
        try:
            await _fetcher(handle).get("https://boards.shared.test/one")
            raise AssertionError("a 403 is a stop")
        except polite.Refused:
            pass
        assert host_stops.stopped_reason("boards.shared.test")
        assert host_stops.stopped_reason("api.shared.test") is None
        assert (await _fetcher(handle).get("https://api.shared.test/v1/boards")).status_code == 200
        domain = await _pace("shared.test")
        assert domain is None or domain.stopped_at is None
    finally:
        host_stops.reset()


async def test_a_bot_check_on_one_host_leaves_the_items_on_a_sister_host_of_the_domain_waiting(js):
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        for name, host in (("a", "boards.shared.test"), ("b", "jobs.shared.test")):
            session.add(BrowserItem(owner=OWNER, kind="read", target=name, domain="shared.test",
                                    link=f"https://{host}/x", state="waiting", next_at=NOW))
        await session.commit()
        await _for_good(session, "boards.shared.test", NOW)
        await session.commit()
    await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW))
    states = {r.target: r.state for r in await items(kind="read")}
    assert states == {"a": "stuck", "b": "waiting"}


@contextlib.asynccontextmanager
async def _the_turn_held_by_another_writer():
    """Another writer holds the database's one writer turn (it has read, and has not yet ended its transaction) until
    the block ends."""
    holds, let_go = asyncio.Event(), asyncio.Event()

    async def the_other_writer() -> None:
        async with db.session_factory()() as other:
            await other.execute(select(BrowserItem.id).limit(1))
            holds.set()
            await let_go.wait()
            await other.rollback()

    holder = asyncio.ensure_future(the_other_writer())
    await holds.wait()
    try:
        yield let_go
    finally:
        let_go.set()
        await holder


async def _a_stopped_domains_waiting_item() -> BrowserItem:
    await browser_world(extra_sites=False)
    await _role(1)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, NOW))
    (item, *_) = await items(kind="source")
    await in_session(WORKER, lambda s: _stop(s, ONE, NOW))
    return item


async def test_the_end_of_a_stopped_domains_items_waits_for_the_writer_turn_and_then_ends_every_item(js):
    """The database has one writer: while another writer holds the turn the end waits for it (it is not refused and
    leaves nothing out), and once the turn is free it ends every waiting item of the stopped domain."""
    await _a_stopped_domains_waiting_item()
    async with _the_turn_held_by_another_writer() as let_go:
        ending = asyncio.ensure_future(
            in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)))
        await asyncio.sleep(0.2)
        assert not ending.done(), "it waits for the turn"
        let_go.set()
        assert await asyncio.wait_for(ending, 30) >= 1
    assert {r.state for r in await items(kind="source")} == {"stuck"}


async def test_the_end_of_a_stopped_domains_items_that_is_not_given_the_turn_in_time_is_told_busy_and_changes_nothing(
        js, monkeypatch):
    from app.errors import Busy

    await _a_stopped_domains_waiting_item()
    monkeypatch.setattr(db, "LOCK_TIMEOUT_MS", 100)
    async with _the_turn_held_by_another_writer():
        with pytest.raises(Busy):
            await asyncio.wait_for(
                in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)), 3)
    assert {r.state for r in await items(kind="source")} == {"waiting"}, "nothing changed"
    assert await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)) >= 1, "the next look ends it"
    assert {r.state for r in await items(kind="source")} == {"stuck"}


async def _one_item_on_a_stopped_host() -> BrowserItem:
    """A waiting item on `boards.shared.test`, which has refused: the one `end_waiting` finds."""
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        session.add(BrowserItem(owner=OWNER, kind="read", target="a", domain="shared.test",
                                link="https://boards.shared.test/x", state="waiting", next_at=NOW))
        await session.commit()
        await _for_good(session, "boards.shared.test", NOW)
        await session.commit()
    (item,) = await items(kind="read")
    return item


async def test_an_item_whose_link_moved_to_a_host_that_did_not_refuse_since_the_read_is_not_ended(js, monkeypatch):
    """The end reads the items with no lock and names the host of each from its link (`item_key`): a refresh that
    rewrote the link between the read and the lock leaves an item for a host nobody stopped, which the end leaves
    waiting (it once failed with a KeyError on that host)."""
    item = await _one_item_on_a_stopped_host()

    async def a_refresh_moves_the_link():
        async with db.session_factory()() as other:
            (await other.get(BrowserItem, item.id)).link = "https://jobs.shared.test/x"
            await other.commit()

    before_the_lock(monkeypatch, a_refresh_moves_the_link)
    assert await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)) == 0
    (after,) = await items(kind="read")
    assert (after.state, after.link) == ("waiting", "https://jobs.shared.test/x")


async def test_a_waiting_item_a_session_leased_since_the_read_is_not_ended_with_its_worker_at_it(js, monkeypatch):
    """A leased item finishes with its worker: one that left Waiting between the read and the lock is left as it is
    (the lock's `where` on its state)."""
    item = await _one_item_on_a_stopped_host()

    async def a_session_leases_it():
        async with db.session_factory()() as other:
            row = await other.get(BrowserItem, item.id)
            row.state, row.leased_by, row.lease_until = "leased", WORKER_B, NOW + timedelta(minutes=5)
            await other.commit()

    before_the_lock(monkeypatch, a_session_leases_it)
    assert await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)) == 0
    (after,) = await items(kind="read")
    assert (after.state, after.leased_by, after.last_result) == ("leased", WORKER_B, None)


# --- Boardone's stop ends at the owner's next off hours start (2026-11-05; docs/PRD.md 48.14 d) --------------------


async def _stop_at(host: str, now: datetime, why: str = "a security check") -> None:
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, host, now, why)
        await session.commit()


async def _stop_for_good_at(host: str, now: datetime, why: str = "answered 403") -> None:
    """A host that is not a night's stop is stopped for good by its second refusal: a first two days before."""
    async with db.session_factory()() as session:
        await _for_good(session, host, now, why)
        await session.commit()


async def test_a_refusal_at_boardone_stops_it_until_the_next_off_hours_start_and_every_other_host_for_good(js):
    """Old: a stop for boardone.test was for good, kept until someone edited the data, and ended the waiting items of
    every role found there. New: it ends at the next start of the owner's off hours; any other host is unchanged."""
    await _stop_at(BOARDONE, IN_THE_NIGHT)
    await _stop_for_good_at("boards.shared.test", IN_THE_NIGHT)
    li, other = await _pace(BOARDONE), await _pace("boards.shared.test")
    assert (li.stopped_at, li.stopped_until) == (IN_THE_NIGHT, THE_NIGHT_AFTER), "met in the night: the night after"
    assert li.stopped_for == "a security check" and li.cool_until is None
    assert (other.stopped_at, other.stopped_until) == (IN_THE_NIGHT, None), "any other host: for good"


async def test_a_refusal_at_boardone_met_by_day_stops_it_until_that_nights_start(js):
    await _stop_at("www.boardone.test", BY_DAY)  # as the fetcher names it: one record for the domain
    assert (await _pace(BOARDONE)).stopped_until == A_DAY_ON_BY_DAY


async def test_a_stop_in_force_keeps_its_first_time_and_reason_and_a_lapsed_one_is_made_again(js):
    await _stop_at(BOARDONE, IN_THE_NIGHT, "the first check")
    await _stop_at(BOARDONE, IN_THE_NIGHT + timedelta(hours=1), "a second one, met by a page already on its way")
    first = await _pace(BOARDONE)
    assert (first.stopped_at, first.stopped_for, first.stopped_until) == (
        IN_THE_NIGHT, "the first check", THE_NIGHT_AFTER)
    again = THE_NIGHT_AFTER + timedelta(hours=2)
    await _stop_at(BOARDONE, again, "a check, a night later")
    later = await _pace(BOARDONE)
    assert (later.stopped_at, later.stopped_for, later.stopped_until) == (
        again, "a check, a night later", again + timedelta(days=1))


async def test_a_boardone_stop_that_was_for_good_before_stays_for_good(js):
    """A stop already on record (made before the change, or by hand in the data) is not given an end by a later one."""
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain=BOARDONE, stopped_at=BY_DAY - timedelta(days=3),
                                  stopped_for="www.boardone.test answered 403"))
        await session.commit()
    await _stop_at(BOARDONE, IN_THE_NIGHT)
    row = await _pace(BOARDONE)
    assert row.stopped_until is None and row.stopped_for == "www.boardone.test answered 403"
    assert host_stops.in_force(row, IN_THE_NIGHT + timedelta(days=400))


async def test_the_stop_is_in_force_until_the_start_and_then_boardone_is_read_again_by_itself(js, monkeypatch):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, IN_THE_NIGHT)
    await _stop_at(BOARDONE, IN_THE_NIGHT)
    row = await _pace(BOARDONE)
    assert host_stops.in_force(row, THE_NIGHT_AFTER - timedelta(seconds=1))
    assert not host_stops.in_force(row, THE_NIGHT_AFTER), "at the start it is read again"
    for instant, stopped in ((IN_THE_NIGHT + timedelta(hours=1), True), (THE_NIGHT_AFTER - timedelta(seconds=1), True),
                             (THE_NIGHT_AFTER, False), (THE_NIGHT_AFTER + timedelta(days=30), False)):
        monkeypatch.setattr(host_stops, "utc_now", lambda at=instant: at)
        assert bool(host_stops.stopped_reason("www.boardone.test")) is stopped, instant


async def test_after_a_restart_only_a_stop_still_in_force_is_loaded(js):
    await _stop_at(BOARDONE, IN_THE_NIGHT)
    await _stop_for_good_at("boards.shared.test", IN_THE_NIGHT)
    for restart, boardone_stopped in ((IN_THE_NIGHT + timedelta(hours=2), True), (THE_NIGHT_AFTER, False)):
        host_stops.reset()
        async with db.session_factory()() as session:
            assert await host_stops.load(session, OWNER, restart) == (2 if boardone_stopped else 1)
        assert bool(host_stops.stopped_reason(BOARDONE, restart)) is boardone_stopped
        assert host_stops.stopped_reason("boards.shared.test", restart + timedelta(days=90)), "for good"


async def test_waiting_items_of_a_boardone_stopped_until_the_night_wait_and_no_role_is_given_a_note(js):
    """Old: the stop ended every waiting item stuck with the reason, and the reason went on up to 400 roles' cards.
    New: they wait for the start, with nothing written onto a role."""
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    async with db.session_factory()() as session:
        session.add(BrowserItem(owner=OWNER, kind="listing", target="a", domain=BOARDONE, state="waiting",
                                link="https://www.boardone.test/jobs/view/7001/", next_at=NOW, role_id=role_id))
        await session.commit()
    await _stop_at(BOARDONE, NOW)
    assert await in_session(WORKER, lambda s: host_stops.end_waiting(s, OWNER, NOW)) == 0
    [item] = await items(kind="listing")
    assert (item.state, item.last_note) == ("waiting", None)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role_id)).browser_note is None


async def test_a_session_that_meets_a_refusal_at_boardone_stops_it_until_the_night_and_its_item_waits_for_it(js):
    """The session's hand-back is the same stop as the app's own code's: the item goes back to waiting for the start
    with no try used, no note is written onto the role, and at the start it is handed out again."""
    await browser_world(extra_sites=False)
    link = "https://www.boardone.test/jobs/view/7001/"
    role_id = await _role(1, url=link, board_url=link)
    got = await next_item(WORKER, NOW)
    assert got["item"]["kind"] == "source" and got["item"]["domain"] == BOARDONE
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="a security check page")
    pace = await _pace(BOARDONE)
    assert (pace.stopped_at, pace.stopped_until) == (NOW, NOW_STARTS), "NOW is 22:00: the window opens at 1 AM"
    [item] = await items(kind="source")
    assert (item.state, item.tries, item.next_at) == ("waiting", 0, NOW_STARTS)
    async with db.session_factory()() as session:
        assert (await session.get(Opportunity, role_id)).browser_note is None
    assert "for good" not in reply["note"] and "stopped until" in reply["note"] and reply["item"] == "waiting"
    again = await next_item(WORKER, NOW_STARTS)
    assert again["item"]["item_id"] == got["item"]["item_id"], "handed out again at the start"
    await hand_back(WORKER, again["item"]["item_id"], "blocked", now=NOW_STARTS,
                    note="a rate-limit page, too many requests")
    assert (await _pace(BOARDONE)).cool_until == NOW_STARTS + timedelta(hours=1), (
        "a slow-down after the stop rests an hour, as the first one does: the stop was no block in a row")


async def test_a_403_from_linkedins_guest_search_stops_it_until_the_next_start_and_the_next_night_reads_again(
        js, monkeypatch):
    """The night's guest reader reads through the polite fetcher, which keeps a refusal as a stop (`host_stops`): a 403
    in the night stops it for the rest of that night and the day, and the night after it is read again."""
    monkeypatch.setitem(polite.HOST_SECONDS, "www.boardone.test", 0.0)
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, IN_THE_NIGHT)
    at, sent = [IN_THE_NIGHT], []
    monkeypatch.setattr(host_stops, "utc_now", lambda: at[0])

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        sent.append(at[0])
        return httpx.Response(403 if len(sent) == 1 else 200, text="ok")

    search = "https://www.boardone.test/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=made-up"
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(handle).get(search)
        assert (await _pace(BOARDONE)).stopped_until == THE_NIGHT_AFTER
        at[0] = IN_THE_NIGHT + timedelta(hours=3)  # the same day, a fresh run of the fetcher
        with pytest.raises(polite.Refused, match="stopped"):
            await _fetcher(handle).get(search)
        assert sent == [IN_THE_NIGHT], "nothing was sent while it was stopped"
        at[0] = THE_NIGHT_AFTER
        assert (await _fetcher(handle).get(search)).status_code == 200
        assert sent == [IN_THE_NIGHT, THE_NIGHT_AFTER], "read again"
    finally:
        host_stops.reset()


async def test_the_owners_list_of_stops_shows_a_stop_only_while_it_is_in_force_and_says_when_it_ends(js, monkeypatch):
    from app.jobsearch.owner_actions import reads, runner

    await _stop_at(BOARDONE, IN_THE_NIGHT)
    await _stop_for_good_at("boards.shared.test", IN_THE_NIGHT)
    hosts = {}
    for instant in (IN_THE_NIGHT + timedelta(hours=1), THE_NIGHT_AFTER):
        monkeypatch.setattr(reads, "utc_now", lambda at=instant: at)
        async with db.session_factory()() as session:
            hosts[instant] = (await runner.read(session, OWNER, "stops.list", {}))["result"]["hosts"]
    during = {h["host"]: h["until"] for h in hosts[IN_THE_NIGHT + timedelta(hours=1)]}
    assert during == {BOARDONE: THE_NIGHT_AFTER.isoformat(), "boards.shared.test": None}
    assert [h["host"] for h in hosts[THE_NIGHT_AFTER]] == ["boards.shared.test"], "Boardone is read again"


# --- one stop for Boardone, whichever of its hosts refused, and every reader asks the record (review, 2026-11-05) -----


async def test_a_stop_at_any_host_of_boardone_is_the_one_stop_of_boardone_and_the_queue_holds_it(js):
    """Found by review (2026-11-05): `ends_with_the_night` took any boardone.test host, but the record was kept under
    the host that refused (`uk.boardone.test`), so an item on `www.boardone.test` was still handed out and the rest of
    Boardone went on being read. A stop at a Boardone host is kept under the domain, which is what every reader asks;
    every other host stays a stop of its own host, for good (docs/PRD.md 48.14 d)."""
    await browser_world(extra_sites=False)
    link = "https://www.boardone.test/jobs/view/7001/"
    await _role(1, url=link, board_url=link)
    await _stop_at("uk.boardone.test", NOW)
    await _stop_for_good_at("jobs.shared.test", NOW)
    assert await _pace("uk.boardone.test") is None, "one record for Boardone"
    assert (await _pace(BOARDONE)).stopped_until == NOW_STARTS
    other = await _pace("jobs.shared.test")
    assert (other.stopped_at, other.stopped_until) == (NOW, None), "any other host: its own, for good"
    first = await next_item(WORKER, NOW)  # the Boardone item would have been handed out first: it is held
    assert first["item"]["domain"] != BOARDONE, "the item on www.boardone.test is held by a stop at uk.boardone.test"
    again = await next_item(WORKER_B, NOW_STARTS)
    assert again["item"]["domain"] == BOARDONE, "and is handed out again at the start"


async def test_a_stop_at_a_sub_host_of_boardone_is_held_by_the_fetcher_and_the_deck_on_every_host(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, IN_THE_NIGHT)
        await host_stops.stop(session, OWNER, "uk.boardone.test", IN_THE_NIGHT, "a security check")
        await session.commit()
    try:
        for host in ("www.boardone.test", "uk.boardone.test", "boardone.test"):
            assert host_stops.stopped_reason(host, IN_THE_NIGHT + timedelta(hours=1)), host
        assert host_stops.stopped_reason("www.boardone.test", THE_NIGHT_AFTER) is None, "and it ends for all of them"
        assert host_stops.stopped_reason("jobs.shared.test") is None
    finally:
        host_stops.reset()


async def test_a_403_the_fetcher_meets_at_a_sub_host_of_boardone_is_the_same_one_stop(js, monkeypatch):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, IN_THE_NIGHT)
    monkeypatch.setattr(host_stops, "utc_now", lambda: IN_THE_NIGHT)
    try:
        await host_stops.record_fetch_refusal("uk.boardone.test", 403)
        assert await _pace("uk.boardone.test") is None and (await _pace(BOARDONE)).stopped_until == THE_NIGHT_AFTER
        assert host_stops.stopped_reason("www.boardone.test", IN_THE_NIGHT + timedelta(hours=1))
    finally:
        host_stops.reset()


async def test_a_stop_another_process_made_is_taken_up_when_a_reader_asks_the_record(js):
    """Found by review (2026-11-05): the stopped hosts were loaded at the app's start and added to by this process, so
    the hand-run command's stop (a separate process, written to the record) was invisible to the fetcher and the deck
    until a restart. `host_stops.refresh` reads the record and takes a stop in force into this process's snapshot; it
    never clears one, and a stop this process holds that has no record (the snapshot's own) is answered as it was."""
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, IN_THE_NIGHT)
        assert host_stops.stopped_reason("www.boardone.test", IN_THE_NIGHT) is None
        session.add(BrowserDomain(owner=OWNER, domain=BOARDONE, stopped_at=IN_THE_NIGHT, stopped_until=THE_NIGHT_AFTER,
                                  stopped_for="www.boardone.test answered 403"))
        await session.commit()
        later = IN_THE_NIGHT + timedelta(hours=1)
        assert await host_stops.refresh(session, OWNER, "www.boardone.test", later) == "www.boardone.test answered 403"
        assert host_stops.stopped_reason("www.boardone.test", later), "the fetcher holds off now"
        assert host_stops.stopped_reason("www.boardone.test", THE_NIGHT_AFTER) is None, "with the record's own end"
        assert await host_stops.refresh(session, OWNER, "www.boardone.test", THE_NIGHT_AFTER) is None, "run out"
        assert await host_stops.refresh(session, OWNER, "jobs.shared.test", later) is None
        host_stops._stopped["held.shared.test"] = "answered 403"  # a stop only this process holds
        assert await host_stops.refresh(session, OWNER, "held.shared.test", later) == "answered 403"
    host_stops.reset()


# --- two refusals (the owner, 2026-11-19: "make it two refusals") ----------------------------------------------------

AFTER_THE_PAUSE = NOW_STARTS + timedelta(hours=2)


async def test_a_refusal_while_a_stop_is_in_force_is_not_counted(js):
    """Parallel requests and items already out meet the same wall: only the first of them is the refusal."""
    await _stop_at("jobs.shared.test", NOW, "first")
    await _stop_at("jobs.shared.test", NOW + timedelta(minutes=5), "met by a page already on its way")
    pace = await _pace("jobs.shared.test")
    assert (pace.refusals, pace.stopped_at, pace.stopped_for, pace.stopped_until) == (1, NOW, "first", NOW_STARTS)


async def test_a_refusal_after_the_pause_is_the_second_and_stops_the_host_for_good(js):
    await _stop_at("jobs.shared.test", NOW)
    await _stop_at("jobs.shared.test", AFTER_THE_PAUSE, "the second one")
    pace = await _pace("jobs.shared.test")
    assert (pace.refusals, pace.stopped_at, pace.stopped_until) == (2, AFTER_THE_PAUSE, None)
    await _stop_at("jobs.shared.test", AFTER_THE_PAUSE + timedelta(days=30), "never counted past the second")
    assert (await _pace("jobs.shared.test")).refusals == 2


async def test_the_pause_of_a_first_refusal_ends_no_item_and_the_load_does_not_take_it_for_a_nights_stop(js):
    """The trap: a paused host carries `stopped_until` like a night's stop, and a record that held it as one would take
    the second refusal for another night's. After a restart the second refusal is still for good."""
    await _stop_at("jobs.shared.test", NOW)
    async with db.session_factory()() as session:
        assert await host_stops.load(session, OWNER, NOW) == 1
        assert await host_stops.end_waiting(session, OWNER, NOW) == 0, "a pause ends no waiting item"
    assert "jobs.shared.test" not in host_stops._ending and "jobs.shared.test" in host_stops._counted
    assert host_stops.ends_with_the_night("jobs.shared.test") is False
    await _stop_at("jobs.shared.test", AFTER_THE_PAUSE)
    pace = await _pace("jobs.shared.test")
    assert (pace.refusals, pace.stopped_until) == (2, None)


async def test_a_site_whose_runbook_says_it_stops_for_the_night_never_counts_and_is_never_stopped_for_good(js):
    await _stop_at(BOARDONE, IN_THE_NIGHT)
    await _stop_at(BOARDONE, THE_NIGHT_AFTER + timedelta(hours=2))
    await _stop_at(BOARDONE, THE_NIGHT_AFTER + timedelta(days=2, hours=2))
    pace = await _pace(BOARDONE)
    assert pace.refusals == 0 and pace.stopped_until is not None


async def test_a_page_read_after_the_pause_forgets_the_first_refusal_so_the_next_is_a_first_again(js):
    await browser_world(extra_sites=False)
    await _role(1)
    await _stop_at(ONE, NOW)
    got = await next_item(WORKER, AFTER_THE_PAUSE)
    reply = await hand_back(WORKER, got["item"]["item_id"], "found", now=AFTER_THE_PAUSE,
                            url="https://boards.feedsys.test/initech1/jobs/401")
    assert reply["item"] == "done"
    pace = await _pace(ONE)
    assert (pace.refusals, pace.stopped_at, pace.stopped_until) == (0, None, None)
    await _stop_at(ONE, AFTER_THE_PAUSE + timedelta(days=10))
    assert (await _pace(ONE)).refusals == 1, "a first refusal again, not a second"


async def test_a_page_the_fetcher_reads_after_the_pause_forgets_the_first_refusal(js):
    host = "careers.pfizer-like.test"
    await _stop_at(host, NOW)
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER, AFTER_THE_PAUSE)
    try:
        assert host in host_stops._counted
        reply = await _fetcher(lambda r: httpx.Response(200, text="<html>jobs</html>")).get(f"https://{host}/jobs")
        assert reply.status_code == 200
        pace = await _pace(host)
        assert (pace.refusals, pace.stopped_at) == (0, None) and host not in host_stops._counted
    finally:
        host_stops.reset()


async def test_the_fetcher_pauses_a_host_at_its_first_403_and_stops_it_for_good_at_the_second_after_the_pause(js):
    host = "careers.pfizer-like.test"
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    try:
        with pytest.raises(polite.Refused):
            await _fetcher(lambda r: httpx.Response(403)).get(f"https://{host}/jobs")
        pace = await _pace(host)
        assert pace.refusals == 1 and pace.stopped_until is not None
        with pytest.raises(polite.Refused, match="stopped"):
            await _fetcher(lambda r: httpx.Response(200)).get(f"https://{host}/jobs")
        await host_stops.record_fetch_refusal(host, 403)  # a request already on its way: not counted
        assert (await _pace(host)).refusals == 1
        async with db.session_factory()() as session:  # the pause is over: a restart, then another 403
            row = await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == host))
            row.stopped_until = datetime.now(UTC) - timedelta(minutes=1)  # judged by the wall clock
            await session.commit()
        host_stops.reset()
        async with db.session_factory()() as session:
            await host_stops.load(session, OWNER)
        with pytest.raises(polite.Refused):
            await _fetcher(lambda r: httpx.Response(403)).get(f"https://{host}/jobs")
        pace = await _pace(host)
        assert (pace.refusals, pace.stopped_until) == (2, None)
    finally:
        host_stops.reset()


@pytest.mark.parametrize("note", [
    "HTTP 503 service unavailable", "the site is down for maintenance", "ERR_CONNECTION_CLOSED; the page did not load",
    "the connection was closed twice", "the server did not respond", "502 bad gateway"])
async def test_a_site_that_is_down_or_in_maintenance_is_no_refusal_and_the_item_is_tried_again(js, note):
    """Old: a session's `blocked` that said so was a stop for good. New (the owner, 2026-11-19, "one site doing
    maintenence or being down doesn't mean its broken forever"): it goes back as a plain failure."""
    assert host_stops.is_site_down(note) is True
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    pace = await _pace(ONE)
    assert pace is None or (pace.stopped_at is None and pace.cool_until is None and not pace.refusals)
    assert reply["result"] != "blocked" and reply["item"] == "waiting"
    assert "stopped" not in reply.get("note", "") and "paused" not in reply.get("note", "")


@pytest.mark.parametrize("note", [
    "the page listed 500 jobs and then stopped answering questions", "found 503 results, none readable"])
def test_a_bare_number_in_the_5xx_range_is_not_a_site_being_down(note):
    assert host_stops.is_site_down(note) is False


@pytest.mark.parametrize("note", [
    "HTTP 403 forbidden", "a CAPTCHA, then the connection was closed", "503 from a bot check page",
    "the site refused the page (503 and a security check)"])
def test_a_note_that_names_a_refusal_is_one_whatever_else_it_says(note):
    assert host_stops.is_site_down(note) is False


# --- a pause is a day from the refusal, and a refusal after it is on a later day (PRD 25.10, 2026-11-28) -------------
# Old (2026-11-24): a first refusal paused to the start of the NEXT night's off hours, so one met at 00:00:40 was paused
# to 01:00 the same morning and the retry at 01:00:32 was the second. New: the pause is 24 hours from the refusal
# ("Next block after 24 hours have passed"), stored as that moment; each mission's grid then picks the first ticked
# hour at or after it, so the retry is never inside the pause and never on the refusal's own day.

BEFORE_THE_NIGHT = datetime(2026, 11, 24, 0, 0, 40, tzinfo=UTC)
THIS_NIGHTS_START = datetime(2026, 11, 24, 1, 0, tzinfo=UTC)
NEXT_NIGHTS_START = THIS_NIGHTS_START + timedelta(days=1)


async def test_a_refusal_met_just_before_a_ticked_hour_is_not_spent_twice_in_one_night(js):
    """Found 2026-11-24: a refusal at 00:00:40 paused to 01:00 and the 01:00:32 retry was the second."""
    await _stop_at("jobs.shared.test", BEFORE_THE_NIGHT)
    pace = await _pace("jobs.shared.test")
    assert pace.stopped_until == BEFORE_THE_NIGHT + timedelta(days=1)
    await _stop_at("jobs.shared.test", THIS_NIGHTS_START + timedelta(seconds=32), "met in the pause")
    assert (await _pace("jobs.shared.test")).refusals == 1, "inside the pause, so counted for nothing"


async def test_a_rest_lasts_a_day_whatever_the_hour_and_counts_toward_nothing(js):
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "jobs.shared.test", BEFORE_THE_NIGHT, host_stops.REST_WORDS, rest=True)
        await session.commit()
    pace = await _pace("jobs.shared.test")
    assert (pace.stopped_until, pace.refusals) == (BEFORE_THE_NIGHT + timedelta(days=1), 0)


def test_a_rest_stored_before_the_grid_still_reads_as_a_rest():
    assert host_stops.is_rest("x, rested until the next off hours") is True
    assert host_stops.is_rest(f"x, so it is {host_stops.REST_WORDS}") is True
    assert host_stops.is_rest("answered 403") is False
    from app.jobsearch.fetch import soft_limits
    assert host_stops.is_rest(soft_limits.Signs("jobs.shared.test", met=["a", "b"]).reason()) is True


async def test_a_site_the_user_added_pauses_two_days_from_the_refusal(js, monkeypatch):
    monkeypatch.setattr(host_stops, "is_added_site", lambda host: host == "added.shared.test")
    await _stop_at("added.shared.test", BEFORE_THE_NIGHT)
    assert (await _pace("added.shared.test")).stopped_until == BEFORE_THE_NIGHT + timedelta(days=2)
    async with db.session_factory()() as session:
        await host_stops.stop(session, OWNER, "other.shared.test", BEFORE_THE_NIGHT, "x", rest=True)
        await session.commit()
    assert (await _pace("other.shared.test")).stopped_until == BEFORE_THE_NIGHT + timedelta(days=1), "a rest is a day"
