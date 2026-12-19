"""Roles in Followup needed that wait with no way forward for the code are closed as noise (the owner, 2026-11-13;
docs/PRD.md 32.6): a read that ended unreadable on its last try, a role with no address, a board page that is gone.
Every name and address is made up; nothing reaches the network."""

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import handback as bh
from app.jobsearch.browser import queue as bq
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import BrowserDomain, BrowserItem, Opportunity
from app.jobsearch.postings import noise
from app.jobsearch.profile import schema as profile_schema
from tests.builders import browser_world
from tests.jobsearch.test_browser_work import FRESH_PASS, _days_ago, _hard_pass
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out")

NOW = datetime(2026, 11, 19, 22, 0, tzinfo=UTC)
CODE = "code-test0003"


async def _role(n: int, **fields) -> uuid.UUID:
    async with db.session_factory()() as session:
        link = fields.pop("url", f"https://careers.northwind{n}.test/jobs/{n}")
        role = Opportunity(**{
            "owner": OWNER, "slug": f"role-{n}", "company": f"Initech {n}", "title": f"Programs Director {n}",
            "match_key": match_key(f"Initech {n}", f"Programs Director {n}"), "origin": "scout",
            "status": "followup_needed", "found": date(2026, 11, 18), "url": link, "board_url": link,
            "sourced_at": None, **fields})
        session.add(role)
        await session.commit()
        return role.id


async def _item(role_id: uuid.UUID, kind: str, state: str, result: str | None, **fields) -> None:
    async with db.session_factory()() as session:
        session.add(BrowserItem(**{
            "owner": OWNER, "kind": kind, "target": str(role_id), "role_id": role_id, "state": state, "tries": 3,
            "next_at": NOW, "created_at": NOW, "last_result": result, "last_note": "the page showed nothing",
            "link": "https://careers.northwind.test/jobs/1", "domain": "northwind.test", "priority": 2, **fields}))
        await session.commit()


async def _get(role_id: uuid.UUID) -> Opportunity:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role is not None
        return role


async def _sweep() -> int:
    async with db.session_factory()() as session:
        closed = await noise.sweep(session, OWNER)
        await session.commit()
        return closed


async def _read_handed_back(role_id: uuid.UUID, result: str, tries: int) -> str:
    async with db.session_factory()() as session:
        row = BrowserItem(owner=OWNER, kind="read", target=str(role_id), role_id=role_id, state="leased", tries=tries,
                          next_at=NOW, created_at=NOW, leased_by=CODE, link="https://careers.northwind.test/jobs/1",
                          domain="northwind.test", priority=2)
        session.add(row)
        await session.flush()
        state = await bh._read(session, OWNER, row, result, None, None, "the page showed nothing", None, None, NOW)
        await session.commit()
        return state


async def test_a_read_that_is_unreadable_on_its_last_try_closes_the_role_as_noise(js):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    assert await _read_handed_back(role_id, "unreadable", profile_schema.UNREADABLE_TRIES - 1) == "stuck"
    role = await _get(role_id)
    assert (role.status, role.ended_reason, role.browser_note) == ("gone_quiet", "noise", None)


async def test_a_read_that_is_unreadable_on_an_earlier_try_closes_nothing(js):
    await browser_world(extra_sites=False)
    role_id = await _role(2)
    assert await _read_handed_back(role_id, "unreadable", 0) == "waiting"
    assert (await _get(role_id)).status == "followup_needed"


async def test_an_owner_held_role_whose_read_ends_unreadable_is_not_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _role(3, favorited_at=NOW)
    assert await _read_handed_back(role_id, "unreadable", profile_schema.UNREADABLE_TRIES - 1) == "stuck"
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_role_waiting_with_a_stuck_unreadable_read_is_closed_by_the_sweep(js):
    await browser_world(extra_sites=False)
    role_id = await _role(4)
    await _item(role_id, "read", "stuck", "unreadable")
    assert await _sweep() == 1
    assert (await _get(role_id)).ended_reason == "noise"


async def test_a_read_ended_by_a_host_stop_is_not_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _role(5)
    await _item(role_id, "read", "stuck", "blocked")
    assert await _sweep() == 0
    role = await _get(role_id)
    assert (role.status, role.ended_reason) == ("followup_needed", None)


async def test_a_role_with_no_address_at_all_is_closed_as_noise_with_that_reason(js):
    await browser_world(extra_sites=False)
    role_id = await _role(6, url=None, board_url=None)
    has_apply = await _role(7, url=None, board_url=None, apply_url="https://careers.northwind7.test/apply/7")
    assert await _sweep() == 1
    role = await _get(role_id)
    assert (role.status, role.ended_reason) == ("gone_quiet", "noise")
    assert (await _get(has_apply)).status == "followup_needed"
    async with db.session_factory()() as session:
        from app.models.work import TrailEvent
        [line] = (await session.scalars(select(TrailEvent).where(
            TrailEvent.link_id == role_id, TrailEvent.event == noise.EVENT))).all()
    assert "no address" in (line.detail or "")


async def test_the_queues_refresh_closes_a_role_with_no_address(js):
    await browser_world(extra_sites=False)
    role_id = await _role(8, url="", board_url=" ")
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    assert (await _get(role_id)).ended_reason == "noise"


async def test_an_owner_held_role_with_no_address_is_not_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _role(9, url=None, board_url=None, favorited_at=NOW)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


# A listing item that is done and gone, or dropped: the board page is not coming back.
_PAGE_GONE = [pytest.param("done", "gone", id="gone"), pytest.param("dropped", None, id="dropped")]


@pytest.mark.parametrize(("state", "outcome"), _PAGE_GONE)
async def test_a_role_whose_board_page_is_gone_or_dropped_with_nothing_else_open_is_closed_as_noise(js, state, outcome):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    role_id = await _role(10, posted=_days_ago(100))  # the chase no longer wants it
    await _item(role_id, "listing", state, outcome)
    assert await _sweep() == 1
    assert (await _get(role_id)).ended_reason == "noise"


@pytest.mark.parametrize(("state", "outcome"), _PAGE_GONE)
async def test_a_fresh_role_whose_board_page_is_gone_or_dropped_is_left_for_the_queue_to_ask_again(js, state, outcome):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    role_id = await _role(12, posted=_days_ago(1))
    await _item(role_id, "listing", state, outcome)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_role_whose_board_page_is_gone_but_has_a_source_item_is_left(js):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    role_id = await _role(11, posted=_days_ago(100))
    await _item(role_id, "listing", "dropped", "gone")
    await _item(role_id, "source", "waiting", None, tries=0)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def _hand_move(role_id: uuid.UUID, note: str | None = None) -> None:
    from app.trail import service as trail

    async with db.session_factory()() as session:
        await trail.record(session, OWNER, event="role_moved", sentence="You moved it.", actor="person",
                           detail=note, link=("opportunity", role_id))
        await session.commit()


async def test_a_sourced_role_with_a_stuck_unreadable_read_is_closed_by_the_sweep(js):
    await browser_world(extra_sites=False)
    role_id = await _role(20, sourced_at=NOW, source_url="https://careers.northwind20.test/jobs/20", board_url=None)
    await _item(role_id, "read", "stuck", "unreadable")
    assert await _sweep() == 1
    assert (await _get(role_id)).ended_reason == "noise"


async def test_a_starred_sourced_role_with_a_stuck_unreadable_read_is_not_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _role(21, sourced_at=NOW, source_url="https://careers.northwind21.test/jobs/21", board_url=None,
                          favorited_at=NOW)
    await _item(role_id, "read", "stuck", "unreadable")
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_sourced_role_the_owner_moved_by_hand_is_not_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _role(22, sourced_at=NOW, source_url="https://careers.northwind22.test/jobs/22", board_url=None)
    await _item(role_id, "read", "stuck", "unreadable")
    await _hand_move(role_id)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_role_whose_only_hand_line_is_a_move_back_from_closed_is_closed_as_noise(js):
    from app.jobsearch.pipeline import placement

    await browser_world(extra_sites=False)
    role_id = await _role(24, sourced_at=NOW, source_url="https://careers.northwind24.test/jobs/24", board_url=None)
    await _item(role_id, "read", "stuck", "unreadable")
    await _hand_move(role_id, placement.MOVED_BACK_NOTE)
    assert await _sweep() == 1
    assert (await _get(role_id)).ended_reason == "noise"


async def test_a_role_with_a_move_back_and_an_ordinary_hand_move_is_not_closed(js):
    from app.jobsearch.pipeline import placement

    await browser_world(extra_sites=False)
    role_id = await _role(25, sourced_at=NOW, source_url="https://careers.northwind25.test/jobs/25", board_url=None)
    await _item(role_id, "read", "stuck", "unreadable")
    await _hand_move(role_id, placement.MOVED_BACK_NOTE)
    await _hand_move(role_id, "moved by hand")
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_role_with_a_waiting_board_page_is_left(js):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    role_id = await _role(25, posted=_days_ago(100))
    await _item(role_id, "listing", "waiting", None, tries=0)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_role_the_owner_moved_by_hand_with_a_dropped_board_page_is_left(js):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    role_id = await _role(26, posted=_days_ago(100))
    await _item(role_id, "listing", "dropped", None)
    await _hand_move(role_id)
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


async def test_a_stuck_unreadable_read_on_a_host_with_a_stop_in_force_is_left(js):
    await browser_world(extra_sites=False)
    role_id = await _role(27)
    await _item(role_id, "read", "stuck", "unreadable", domain="stopped.test",
                link="https://careers.stopped.test/jobs/27")
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="careers.stopped.test", blocks=0, stopped_at=NOW,
                                  stopped_for="refused", stopped_until=None))
        await session.commit()
    assert await _sweep() == 0
    assert (await _get(role_id)).status == "followup_needed"


JOB_SYSTEM_LINK = "https://careers.northwind.test/jobs/1"


async def _closed_by_the_job_systems_generic_note(n: int) -> uuid.UUID:
    """A role closed as noise by the old path: its read item ended unreadable, on the job system's generic note."""
    role_id = await _role(n)
    async with db.session_factory()() as session:
        row = BrowserItem(owner=OWNER, kind="read", target=str(role_id), role_id=role_id, state="leased",
                          tries=profile_schema.UNREADABLE_TRIES - 1, next_at=NOW, created_at=NOW, leased_by=CODE,
                          link=JOB_SYSTEM_LINK, domain="northwind.test", priority=2)
        session.add(row)
        await session.flush()
        note = f"{noise.JOB_SYSTEM_NOTE} (nothing whole came of it); its postings are read by code"
        await bh._read(session, OWNER, row, "unreadable", None, None, note, None, None, NOW)
        row.last_result, row.last_note = "unreadable", note  # what the hand-back keeps on the item
        await session.commit()
    assert (await _get(role_id)).ended_reason == "noise"
    return role_id


def _the_link_is_on(monkeypatch, system: str, refused: set[str]) -> None:
    from types import SimpleNamespace

    from app.jobsearch import ats
    from app.sites import robots_refused

    real = ats.parse
    monkeypatch.setattr(
        ats, "parse", lambda url: SimpleNamespace(system=system) if url == JOB_SYSTEM_LINK else real(url))

    async def held(_session, _owner, _now=None):
        return refused

    monkeypatch.setattr(robots_refused, "held", held)


async def test_a_role_closed_as_noise_because_the_job_systems_own_route_was_refused_is_put_back(js, monkeypatch):
    """Old: the closed role stayed closed though its posting may be open. New: it goes back the way a move back from
    Closed does (to where it was before the close) and its read waits again with no tries used."""
    await browser_world(extra_sites=False)
    role_id = await _closed_by_the_job_systems_generic_note(1)
    _the_link_is_on(monkeypatch, "a-system", {"a-system"})
    async with db.session_factory()() as session:
        assert await noise.reopen_refused(session, OWNER) == 1
        await session.commit()
    role = await _get(role_id)
    assert (role.status, role.ended_reason) == ("followup_needed", None)
    async with db.session_factory()() as session:
        item = (await session.scalars(select(BrowserItem).where(BrowserItem.role_id == role_id))).one()
    assert (item.state, item.tries, item.last_result) == ("waiting", 0, None)


async def test_a_role_closed_as_noise_on_a_refused_tenant_board_host_is_put_back_and_another_hosts_stays_closed(
        js, monkeypatch):
    """Item 11 follow-through (the owner, 2026-12-07; deep review 2): a refusal at one tenant board host holds that host
    only, so the roles closed as noise on it go back (the 2026-11-19 rule: a live posting is never closed because the
    reader's own route was refused) and a role on another tenant host of the same system stays closed."""
    from types import SimpleNamespace

    from app.jobsearch import ats
    from app.sites import robots_refused

    await browser_world(extra_sites=False)
    on_refused = await _closed_by_the_job_systems_generic_note(4)
    elsewhere = await _closed_by_the_job_systems_generic_note(5)
    async with db.session_factory()() as session:  # the second role's link names another tenant's board
        item = (await session.scalars(select(BrowserItem).where(BrowserItem.role_id == elsewhere))).one()
        item.link = "https://careers.northwind.test/jobs/2"
        await session.commit()
    boards = {JOB_SYSTEM_LINK: "acme", "https://careers.northwind.test/jobs/2": "borealis"}
    real = ats.parse
    monkeypatch.setattr(ats, "parse", lambda url: SimpleNamespace(
        system="a-system", board=SimpleNamespace(parts={"slug": boards[url]})) if url in boards else real(url))
    monkeypatch.setattr(robots_refused, "per_tenant", lambda key: True)
    monkeypatch.setattr(robots_refused, "read_host", lambda key, parts: f"{(parts or {}).get('slug')}.example.test")

    async def hosts(_session, _owner, _now=None):
        return {"acme.example.test"}

    async def held(_session, _owner, _now=None):
        return set()  # a per-tenant system is never held whole

    monkeypatch.setattr(robots_refused, "hosts", hosts)
    monkeypatch.setattr(robots_refused, "held", held)
    async with db.session_factory()() as session:
        assert await noise.reopen_refused(session, OWNER) == 1
        await session.commit()
    assert (await _get(on_refused)).ended_reason is None
    assert (await _get(elsewhere)).ended_reason == "noise"


async def test_a_role_closed_as_noise_on_a_job_system_whose_route_was_not_refused_stays_closed(js, monkeypatch):
    await browser_world(extra_sites=False)
    role_id = await _closed_by_the_job_systems_generic_note(2)
    _the_link_is_on(monkeypatch, "a-system", {"another-system"})
    async with db.session_factory()() as session:
        assert await noise.reopen_refused(session, OWNER) == 0
    assert (await _get(role_id)).ended_reason == "noise"


async def test_a_role_put_back_for_a_refused_job_system_is_not_closed_again_by_the_same_sweep(js, monkeypatch):
    """The sweep puts the role back first and then looks for roles to close: a moved-back role holds nothing, so
    only its read waiting again keeps it open until the next reader tries it."""
    await browser_world(extra_sites=False)
    role_id = await _closed_by_the_job_systems_generic_note(3)
    _the_link_is_on(monkeypatch, "a-system", {"a-system"})
    async with db.session_factory()() as session:
        assert await noise.sweep(session, OWNER) == 0
        await session.commit()
    role = await _get(role_id)
    assert (role.status, role.ended_reason) == ("followup_needed", None)


async def test_a_sweep_whose_only_candidates_are_refused_by_close_begins_no_write_transaction(js):
    await browser_world(extra_sites=False)
    await _hard_pass(FRESH_PASS)
    held = await _role(40, origin="owner")  # the owner's own role, with no address: refused by the owner guard
    await _item(held, "listing", "dropped", None)
    paged = await _role(41, posted=_days_ago(100))  # a board page still waiting: refused by the board-page guard
    await _item(paged, "listing", "waiting", None, tries=0)
    turns: list[int] = []
    db.turn_watchers.append(lambda *_a: turns.append(1))
    try:
        async with db.session_factory()() as session:
            assert await noise.sweep(session, OWNER) == 0
            await session.rollback()
    finally:
        db.turn_watchers.pop()
    assert turns == []
