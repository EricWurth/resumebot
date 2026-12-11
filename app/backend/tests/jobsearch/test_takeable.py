"""Who may take a browser item: one `Taker` is asked (`takeable.ask`), rechecked (`takeable.recheck`) and counted
(`takeable.backlog`) by the same rules. One matrix of items runs through all three, and each rule that is written twice
(on a row and as a condition of a query) is checked to keep, in SQL, every row it keeps in Python. Every name here is
made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import takeable
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.jobsearch.work import hand_outs
from app.jobsearch.work import hours as night
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import POSTING_WORDS, save_criteria, save_settings

pytestmark = pytest.mark.usefixtures("made_up_boards")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)


def _item(key: str, *, kind: str = bp.SOURCE, domain: str = "alpha.test", priority: int = 0, code_only: bool = False,
          code_at: datetime | None = None, link: str | None = None, state: str = "waiting",
          next_at: datetime = NOW) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key,
        link=link or f"https://www.{domain}/jobs/{key}", domain=domain, state=state, tries=0, next_at=next_at,
        priority=priority, order_at=NOW, code_at=code_at, code_only=code_only, created_at=NOW)


def _id(key: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, key)


async def _seed(*rows: BrowserItem, domains: tuple[BrowserDomain, ...] = ()) -> None:
    async with db.session_factory()() as session:
        session.add_all([*rows, *domains])
        await session.commit()


def _keys(offered) -> list[str]:
    return [row.target for row, _ in offered]


async def _ask(taker: Taker, at: datetime = NOW) -> list[str]:
    async with db.session_factory()() as session:
        return _keys(await takeable.ask(session, taker, at))


async def _recheck(taker: Taker, at: datetime = NOW) -> list[str]:
    """`recheck` over every waiting item of the owner, as a caller that holds all of them would put it."""
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(BrowserItem).where(
            BrowserItem.owner == OWNER, BrowserItem.state == bp.WAITING))).all()
        return _keys(await takeable.recheck(session, taker, rows, at))


async def _backlog(worker: str = bp.WORKER, at: datetime = NOW) -> takeable.Backlog:
    async with db.session_factory()() as session:
        return await takeable.backlog(session, OWNER, worker, at)


def _taker(*, code: bool = False, mine: bool = False, claimed=(), kinds=(bp.SOURCE, bp.READ, bp.SCAN)) -> Taker:
    return Taker(OWNER, bp.WORKER, tuple(kinds), code_first=code, owners_only=mine, claimed=frozenset(claimed))


def _no_reader(monkeypatch, reading: bool = False) -> None:
    monkeypatch.setattr(takeable, "feed_reading", lambda: reading)
    monkeypatch.setattr(takeable, "board_unusable", lambda: None)  # the real board's own browser is no part of these


async def _world(monkeypatch) -> None:
    """One of each thing a taker is ruled by. The owner's priority 0, the backlog's 2; every domain is its own."""
    _no_reader(monkeypatch)
    tried = NOW - timedelta(hours=1)
    await _seed(
        _item("owners", domain="alpha.test", kind=bp.SCAN, code_at=tried),
        _item("backlog", domain="beta.test", priority=2, kind=bp.SCAN),
        _item("code-only", domain="gamma.test", code_only=True),
        _item("busy", domain="delta.test", kind=bp.SCAN),
        _item("busy-holder", domain="delta.test", kind=bp.SCAN, state="leased"),
        _item("claimed-elsewhere", domain="epsilon.test", kind=bp.SCAN),
        _item("stopped", domain="zeta.test", kind=bp.SCAN),
        _item("cooling", domain="eta.test", kind=bp.SCAN),
        _item("untried-read", domain="theta.test", kind=bp.READ),
        domains=(
            BrowserDomain(owner=OWNER, domain="zeta.test", blocks=0, stopped_at=NOW - timedelta(days=1)),
            BrowserDomain(owner=OWNER, domain="eta.test", blocks=1, cool_until=NOW + timedelta(hours=1)),
        ))
    async with db.session_factory()() as session:
        await hand_outs.claim(session, OWNER, hand_outs.BROWSER_READER, [_id("claimed-elsewhere")], "another", NOW)
        await session.commit()


async def test_a_session_is_offered_what_it_may_take_and_recheck_accepts_exactly_that(js, monkeypatch):
    await _world(monkeypatch)
    taker = _taker()
    offered = await _ask(taker)
    # in hand-out order: the read, then the scan the owner waits on, then the backlog's scan last of all
    assert offered == ["untried-read", "owners", "backlog"], (
        "not: code-only (no session is handed one), busy (a worker is on its domain), claimed-elsewhere (claimed for "
        "another session), stopped (a host a refusal stopped), cooling (beyond the wait)")
    assert await _recheck(taker) == offered, "recheck accepts what ask offers, in the same order"


async def test_a_session_is_handed_its_own_claim_and_the_owners_scope_keeps_only_the_owners_items(js, monkeypatch):
    await _world(monkeypatch)
    assert "claimed-elsewhere" in await _ask(_taker(claimed=[_id("claimed-elsewhere")]))
    owners = Taker.owners(OWNER, bp.WORKER)
    assert await _ask(owners) == ["untried-read", "owners"], "the backlog's scan is left out"
    assert await _recheck(owners) == ["untried-read", "owners"]


async def test_the_code_first_taker_is_offered_what_code_has_still_to_try(js, monkeypatch):
    await _world(monkeypatch)
    code = Taker.code(OWNER)
    code = Taker(OWNER, code.worker, code.kinds, code_first=True, owners_only=False)
    offered = await _ask(code)
    assert offered == ["code-only", "untried-read"], "an item only code takes, and a read code has not tried"
    assert await _recheck(code) == offered


async def test_the_boardone_read_holds_the_backlogs_boardone_items_and_never_the_owners(js, monkeypatch):
    _no_reader(monkeypatch, reading=True)
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)  # the hours are not its subject
    await _seed(_item("li-owners", domain="boardone.test", priority=0, link="https://www.boardone.test/jobs/view/1"),
                _item("li-backlog", domain="boardone.test", priority=2, link="https://www.boardone.test/jobs/view/2"),
                _item("other", domain="alpha.test", kind=bp.SCAN, priority=2))
    taker = _taker(code=True, kinds=takeable.CODE_KINDS)
    for who in (_taker(), taker):
        got = await _ask(who)
        assert "li-backlog" not in got and "li-owners" in got, got
        assert await _recheck(who) == got
    assert (await _backlog()).count == 2, "counted: the owner's Boardone item and the other item, not the held one"
    _no_reader(monkeypatch, reading=False)
    assert "li-backlog" in await _ask(_taker(code=True, kinds=takeable.CODE_KINDS))
    assert (await _backlog()).count == 3


async def test_the_session_scope_holds_what_the_install_limits_and_the_code_still_tries_it(js, monkeypatch):
    _no_reader(monkeypatch)
    await save_settings(OWNER, browser_domains=["alpha.test"])
    await _seed(_item("inside", kind=bp.SCAN, domain="alpha.test"), _item("outside", kind=bp.READ, domain="beta.test"))
    assert await _ask(_taker()) == ["inside"]
    assert await _recheck(_taker()) == ["inside"]
    assert await _ask(_taker(code=True, kinds=takeable.CODE_KINDS)) == ["outside"]


async def test_backlog_agrees_on_the_owners_rule_and_differs_only_on_claims_busy_cooling_and_stops(js, monkeypatch):
    await _world(monkeypatch)
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: False)
    by_day = await _backlog()
    assert by_day.count == 6, "by day only the owner's items count: not the backlog's scan, not code-only"
    assert by_day.since == NOW
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
    assert (await _backlog()).count == 7, "in the off hours the backlog's scan counts too"
    offered = await _ask(_taker())
    assert len(offered) == 3, (
        "ask leaves out what is busy, claimed for another session, stopped for good or cooling: backlog counts them "
        "(they wait for a worker, though not this moment)")


async def _all() -> list[BrowserItem]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserItem).where(BrowserItem.owner == OWNER))).all())


async def test_an_unknown_worker_is_refused_when_the_taker_is_made():
    with pytest.raises(KeyError):
        Taker.session(OWNER, "nobody")


# --- the twin predicates: the SQL keeps every row the Python keeps ------------------------------------------------


async def _sql_keeps(condition) -> set[str]:
    async with db.session_factory()() as session:
        found = await session.scalars(select(BrowserItem.target).where(BrowserItem.owner == OWNER, condition))
        return set(found.all())


async def test_each_rule_written_twice_keeps_in_sql_every_row_it_keeps_in_python(js):
    rows = [_item(f"{kind}-{priority}-{domain}", kind=kind, priority=priority, domain=domain)
            for kind in (bp.SOURCE, bp.READ, bp.SCAN, bp.MAP, bp.RECORD, bp.LISTING)
            for priority in (0, 1, bp.BACKLOG)
            for domain in ("boardone.test", "alpha.test")]
    await _seed(*rows)
    stored = await _all()
    owners_sql = await _sql_keeps(takeable.owners_items())
    assert {r.target for r in stored if takeable.owners_item(r)} == owners_sql
    held_sql = await _sql_keeps(takeable._held_for_feed_items())
    assert {r.target for r in stored if takeable.held_for_feed(r)} == held_sql
    assert held_sql and held_sql.isdisjoint(owners_sql), "the owner's own items are never held for the read"


async def test_a_posting_read_in_the_sites_own_browser_is_held_outside_the_off_hours_even_for_the_owner(
        js, monkeypatch):
    """The owner, 2026-11-20: the site's own browser opened a visible window for one posting at any hour. A `source`
    or `read` on a board only its own browser reads (`own_browser`) is taken only in the off hours, the
    owner's too, and waits there with no try used (the item is left as it is); `backlog` does not call it a stall."""
    _no_reader(monkeypatch)
    monkeypatch.setattr(takeable.registry, "own_browser", lambda host: "alpha.test" in (host or ""))
    monkeypatch.setattr(takeable.registry, "own_browser_hosts", lambda: ("www.alpha.test",))
    await _seed(_item("own-read", domain="alpha.test", kind=bp.READ, priority=0),
                _item("own-source", domain="alpha.test", kind=bp.SOURCE, priority=0))
    taker = Taker.code(OWNER)
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: False)
    assert await _ask(taker) == [] and await _recheck(taker) == []
    assert (await _backlog()).count == 0
    assert {i.tries for i in await _all()} == {0}
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
    assert sorted(await _ask(taker)) == ["own-read", "own-source"]
    assert (await _backlog()).count == 2


async def test_every_map_is_offered_only_in_the_map_window_the_owners_added_site_included(js, monkeypatch):
    """The owner, 2026-11-23 ("if i add a site, or ask you to add it, it waits until midnight. Thats the point of the
    timebox"; PRD 52.9, 37.16): a map of a site the owner added (priority 0) waits for the map window like one the app
    queued itself (priority 1), where 2026-11-22 let it go at any hour. `ask`, `recheck` and `backlog` agree."""
    _no_reader(monkeypatch)
    await _seed(_item("found", kind=bp.MAP, domain="alpha.test", priority=1),
                _item("added", kind=bp.MAP, domain="beta.test", priority=0))
    taker = Taker.session(OWNER, bp.PATHFINDER)
    for inside, expected in ((False, []), (True, ["found", "added"])):
        monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None, inside=inside: inside)
        async with db.session_factory()() as session:
            offered = _keys(await takeable.ask(session, taker, NOW))
            rows = (await session.scalars(select(BrowserItem).where(BrowserItem.owner == OWNER))).all()
            rechecked = _keys(await takeable.recheck(session, taker, rows, NOW))
        assert sorted(offered) == sorted(expected) and sorted(rechecked) == sorted(expected), inside
        assert (await _backlog(bp.PATHFINDER)).count == len(expected), "a map waiting for the window is no stall"
    for priority in (0, 1):
        assert not takeable.owners_item(_item("m", kind=bp.MAP, priority=priority))
        assert takeable.map_held(_item("m", kind=bp.MAP, priority=priority))
    assert not takeable.map_held(_item("m", kind=bp.MAP, priority=0), window_open=True)
    assert takeable.map_held(_item("m", kind=bp.MAP, priority=1), window_open=True)


async def test_every_recording_is_offered_only_in_the_map_window_the_owners_added_site_included(js, monkeypatch):
    """The owner, 2026-11-23 (PRD 52.9, 37.16): the recordings of a site the owner added (priority 0: its first, chain,
    demote and repair) wait for the map window like the app's own (priority 1); 2026-11-22 let them go at any hour.
    `ask` and `recheck` agree for the code-first worker, and the held one is no stall for `backlog`."""
    _no_reader(monkeypatch)
    await _seed(_item("found", kind=bp.RECORD, domain="alpha.test", priority=1),
                _item("added", kind=bp.RECORD, domain="beta.test", priority=0))
    taker = Taker.code(OWNER)
    for inside, expected in ((False, []), (True, ["found", "added"])):
        monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None, inside=inside: inside)
        async with db.session_factory()() as session:
            offered = _keys(await takeable.ask(session, taker, NOW))
            rows = (await session.scalars(select(BrowserItem).where(BrowserItem.owner == OWNER))).all()
            rechecked = _keys(await takeable.recheck(session, taker, rows, NOW))
        assert sorted(offered) == sorted(expected) and sorted(rechecked) == sorted(expected), inside
    for priority in (0, 1):
        assert takeable.map_held(_item("r", kind=bp.RECORD, priority=priority))
    assert not takeable.map_held(_item("r", kind=bp.RECORD, priority=0), window_open=True)


async def test_run_now_takes_a_map_and_a_recording_of_an_added_site_outside_the_window(js, monkeypatch):
    """Run now or Wake up on the kind (`pool.owner_running`) is the owner at the screen: the owner's map and recording
    are handed out at any hour then, as before; the door's `browser.try_item` never asks the window."""
    from app.jobsearch.pool import core as pool

    _no_reader(monkeypatch)
    await _seed(_item("map", kind=bp.MAP, domain="alpha.test", priority=0),
                _item("rec", kind=bp.RECORD, domain="beta.test", priority=0))
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: False)

    async def running(session, owner, kind, now=None):
        return True

    monkeypatch.setattr(pool, "owner_running", running)
    for taker, expected in ((Taker.session(OWNER, bp.PATHFINDER), ["map"]), (Taker.code(OWNER), ["rec"])):
        async with db.session_factory()() as session:
            assert _keys(await takeable.ask(session, taker, NOW)) == expected


async def test_the_owners_map_needs_only_the_window_not_room_in_the_budget_and_the_apps_needs_both(js, monkeypatch):
    """The owner's map stays outside the nightly budget (2026-11-22) but keeps to the window (2026-11-23), and the
    owners-only scope the pool asks with (`Taker.owners`) offers it inside the window."""
    from app.jobsearch.pool import budget

    _no_reader(monkeypatch)
    await _seed(_item("found", kind=bp.MAP, domain="alpha.test", priority=1),
                _item("added", kind=bp.MAP, domain="beta.test", priority=0))

    async def spent(session, owner, now=None):
        return "the nightly budget is reached"

    monkeypatch.setattr(budget, "hold", spent)
    for inside, expected in ((False, []), (True, ["added"])):
        monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None, inside=inside: inside)
        async with db.session_factory()() as session:
            assert _keys(await takeable.ask(session, Taker.session(OWNER, bp.PATHFINDER), NOW)) == expected
            assert _keys(await takeable.ask(session, Taker.owners(OWNER, bp.PATHFINDER), NOW)) == expected
        assert (await _backlog(bp.PATHFINDER)).count == len(expected), inside


async def test_a_map_the_app_queued_waits_inside_the_window_when_the_nights_budget_is_spent(js, monkeypatch):
    """The owner, 2026-11-22 ("they should be part of the nightly workload budget"): inside the map window the app's own
    map is offered only while `budget.hold` has room; the owner's map (priority 0) goes either way
    (inside the window)."""
    from app.jobsearch.pool import budget

    _no_reader(monkeypatch)
    await _seed(_item("found", kind=bp.MAP, domain="alpha.test", priority=1),
                _item("added", kind=bp.MAP, domain="beta.test", priority=0))
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
    taker = Taker.session(OWNER, bp.PATHFINDER)
    for reason, expected in (("the nightly budget is reached", ["added"]), (None, ["found", "added"])):
        async def hold(session, owner, now=None, reason=reason):
            return reason

        monkeypatch.setattr(budget, "hold", hold)
        async with db.session_factory()() as session:
            offered = _keys(await takeable.ask(session, taker, NOW))
        assert sorted(offered) == sorted(expected), reason


async def test_the_code_worker_is_not_offered_an_item_whose_job_system_group_rests(js, monkeypatch):
    """Found 2026-11-24: a job system's rest is kept on the system's group key beside the host's, and the code worker's
    ask read only the item's own host and domain, so a tenant host with no rest of its own was leased and settled
    'unreadable' every 15 minutes all night. The group's rest holds every tenant until it ends."""
    from app.jobsearch.fetch import groups

    _no_reader(monkeypatch)
    real = groups.group_of_host
    monkeypatch.setattr(groups, "group_of_host",
                        lambda host: "system:examplesys" if "tenant" in (host or "") else real(host))
    await _seed(_item("tenant-read", kind=bp.READ, domain="tenant-a.sys.test"),
                _item("other-read", kind=bp.READ, domain="other.test"),
                domains=(BrowserDomain(owner=OWNER, domain="system:examplesys", blocks=0, stopped_at=NOW,
                                       stopped_until=NOW + timedelta(hours=8)),))
    code = Taker(OWNER, bp.WORKER, takeable.CODE_KINDS, code_first=True, owners_only=False)
    assert await _ask(code) == ["other-read"], "the resting system's tenant is left waiting, untouched"
    assert await _recheck(code) == ["other-read"]
    assert set(await _ask(code, NOW + timedelta(hours=9))) == {"other-read", "tenant-read"}, "taken once it ends"


# --- the work follows the number (docs/PRD.md 24.15b) ----------------------------------------------------------------


async def _role(key: str, number: int, status: str = "first_impression") -> uuid.UUID:
    """A role of this stage holding this number (`queue_points`, the number the card and the list sort by)."""
    from app.jobsearch.measures.pay_place import match_key
    from app.jobsearch.models import Opportunity

    async with db.session_factory()() as session:
        role = Opportunity(id=_id(f"role-{key}"), owner=OWNER, slug=key, company=f"Initech {key}",
                           title=f"Director {key}",
                           match_key=match_key(f"Initech {key}", f"Director {key}"), origin="scout", status=status,
                           queue_points=number, url=f"https://www.alpha.test/jobs/{key}",
                           description=POSTING_WORDS)  # a challenger holds its posting's text (PRD 24.24)
        session.add(role)
        await session.commit()
        return role.id


async def _challenger_world(monkeypatch, size: int = 2, deck=(60, 56)) -> None:
    """A deck of `size` seats holding these numbers: the bar is the weakest, 56."""
    _no_reader(monkeypatch)
    await save_settings(second_impression_size=size)
    for at, number in enumerate(deck):
        await _role(f"deck{at}", number, "second_impression")


def _item_of(key: str, role: uuid.UUID, **fields) -> BrowserItem:
    """A waiting item of the app's own queueing (priority 1, the backlog's 2) about this role."""
    item = _item(key, **{"priority": 1, **fields})
    item.role_id = role
    return item


async def test_the_work_of_the_challengers_goes_by_number_across_the_kinds_ahead_of_the_rest(js, monkeypatch):
    await _challenger_world(monkeypatch)
    hi, mid, low, under = (await _role("hi", 90), await _role("mid", 80), await _role("low", 70),
                           await _role("under", 55))
    await _seed(
        _item_of("lookup-low", low, domain="alpha.test", priority=bp.BACKLOG),  # a followed board's lookup: backlog
        _item_of("read-hi", hi, domain="beta.test", kind=bp.READ),
        _item_of("source-mid", mid, domain="gamma.test"),
        _item_of("below-the-bar", under, domain="delta.test"),
        _item("not-a-role", domain="epsilon.test", priority=1))
    taker = _taker()
    offered = await _ask(taker)
    assert offered[:3] == ["read-hi", "source-mid", "lookup-low"], "best number first, whatever kind or backlog flag"
    assert set(offered[3:]) == {"below-the-bar", "not-a-role"}, "the rest keep the night's order, after them"
    assert (await _recheck(taker))[:3] == offered[:3], "recheck puts the challengers in the same order"


async def test_what_the_owner_asked_for_goes_before_a_challenger(js, monkeypatch):
    await _challenger_world(monkeypatch)
    hi = await _role("hi", 90)
    await _seed(_item_of("challenger", hi, domain="alpha.test"), _item("owners", domain="beta.test", priority=0),
                _item("added", domain="gamma.test", priority=bp.ADDED))
    assert await _ask(_taker()) == ["added", "owners", "challenger"], "the owner's and the added job's first"


async def test_a_challenger_on_a_resting_host_holds_nobody_the_next_is_taken(js, monkeypatch):
    await _challenger_world(monkeypatch)
    hi, mid = await _role("hi", 90), await _role("mid", 80)
    await _seed(_item_of("resting", hi, domain="alpha.test"), _item_of("next", mid, domain="beta.test"),
                domains=(BrowserDomain(owner=OWNER, domain="alpha.test", blocks=0,
                                       stopped_at=NOW - timedelta(days=1)),))
    assert (await _ask(_taker()))[0] == "next"


async def test_the_challengers_are_the_best_as_many_as_seats_are_open_when_there_is_no_bar(js, monkeypatch):
    await _challenger_world(monkeypatch, size=3, deck=(60, 56))  # one seat open: no bar
    a, b, c = await _role("a", 70), await _role("b", 90), await _role("c", 20)
    async with db.session_factory()() as session:
        got = await takeable.challengers(session, OWNER, 3)
    assert got == {b: 90}, "only as many of the best as there are open seats"
    assert c not in got and a not in got


async def test_the_bar_here_is_the_deck_bar_of_the_card(js, monkeypatch):
    from app.jobsearch.pipeline import deck

    await _challenger_world(monkeypatch, size=2, deck=(60, 56))
    above, level, under = await _role("above", 57), await _role("level", 56), await _role("under", 40)
    async with db.session_factory()() as session:
        got = await takeable.challengers(session, OWNER, 2)
    bar = deck.bar_of([60, 56], 2)
    assert bar.number == 56 and got == {above: 57}, "a number must beat the bar, not equal it"
    assert level not in got and under not in got


# --- the Followup needed chase goes best title first (docs/PRD.md 32.6; the owner, 2026-11-30) ------------------------


async def _words() -> None:
    """The made-up owner's target titles: the words "builders" and "program" count (the title screen's)."""
    from tests.support import PROFILE

    await save_criteria(target_roles=PROFILE["criteria"]["target_roles"], search_plan=[])


async def _followup(key: str, title: str, status: str = "followup_needed", **fields) -> uuid.UUID:
    """A role of this status with this title and no number."""
    from app.jobsearch.measures.pay_place import match_key
    from app.jobsearch.models import Opportunity

    async with db.session_factory()() as session:
        role = Opportunity(id=_id(f"role-{key}"), owner=OWNER, slug=key, company=f"Initech {key}", title=title,
                           match_key=match_key(f"Initech {key}", title), origin="scout", status=status,
                           url=f"https://www.alpha.test/jobs/{key}", **fields)
        session.add(role)
        await session.commit()
        return role.id


def _aged(item: BrowserItem, days: int) -> BrowserItem:
    item.order_at = NOW - timedelta(days=days)
    return item


async def test_followup_roles_are_read_by_the_words_their_title_holds_whatever_their_age_or_the_draw(js, monkeypatch):
    _no_reader(monkeypatch)
    await _words()
    none, one, two = (await _followup("none", "Welder"), await _followup("one", "Builders Welder"),
                      await _followup("two", "Builders Program Welder"))
    await _seed(_aged(_item_of("none", none, domain="alpha.test", kind=bp.READ), 0),  # the youngest, no word
                _aged(_item_of("one", one, domain="beta.test", kind=bp.READ), 5),
                _aged(_item_of("two", two, domain="gamma.test", kind=bp.READ), 30))  # the oldest, two words
    taker = _taker()
    for day in range(4):  # the day's draw changes nothing
        at = NOW + timedelta(days=day)
        assert await _ask(taker, at) == ["two", "one", "none"]
        assert await _recheck(taker, at) == ["two", "one", "none"]


async def test_followup_roles_with_as_many_words_keep_youngest_first(js, monkeypatch):
    _no_reader(monkeypatch)
    await _words()
    old, mid, new = [await _followup(k, "Builders Welder") for k in ("old", "mid", "new")]
    await _seed(_aged(_item_of("old", old, domain="alpha.test"), 9), _aged(_item_of("new", new, domain="beta.test"), 1),
                _aged(_item_of("mid", mid, domain="gamma.test"), 4))
    assert await _ask(_taker()) == ["new", "mid", "old"]


async def test_the_owners_asks_a_challenger_and_a_starred_role_stay_before_the_best_title(js, monkeypatch):
    await _challenger_world(monkeypatch)
    await _words()
    best = await _followup("best", "Builders Program Welder")
    star = await _followup("star", "Welder", favorited_at=NOW)
    hi = await _role("hi", 90)
    await _seed(_item_of("best", best, domain="alpha.test"),
                _item("starred", domain="beta.test", priority=0),  # a starred role's item is the owner's (priority 0)
                _item_of("challenger", hi, domain="gamma.test"), _item("added", domain="delta.test", priority=bp.ADDED))
    assert star  # the starred role itself is read through its priority 0 item above
    assert await _ask(_taker()) == ["added", "starred", "challenger", "best"]


async def test_a_role_that_is_not_followup_needed_keeps_the_nights_draw(js, monkeypatch):
    _no_reader(monkeypatch)
    await _words()
    ids = [await _followup(f"r{n}", "Builders Program" if n == 0 else "Welder", status="applied") for n in range(8)]
    await _seed(*(_aged(_item_of(f"r{n}", r, domain=f"d{n}.test", kind=bp.READ), 0) for n, r in enumerate(ids)))
    firsts = {(await _ask(_taker(), NOW + timedelta(days=n)))[0] for n in range(6)}
    assert firsts != {"r0"}, "the nights' draws, not the title, order a role that is not Followup needed"


async def test_with_no_target_words_the_followup_chase_goes_youngest_first(js, monkeypatch):
    _no_reader(monkeypatch)
    await save_criteria(target_roles=[], search_plan=[])
    a, b = await _followup("a", "Builders Program"), await _followup("b", "Welder")
    await _seed(_aged(_item_of("a", a, domain="alpha.test"), 8), _aged(_item_of("b", b, domain="beta.test"), 2))
    assert await _ask(_taker()) == ["b", "a"]
