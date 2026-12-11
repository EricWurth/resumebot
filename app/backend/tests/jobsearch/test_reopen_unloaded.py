"""Roles closed as Noise because their page could not be loaded are reopened (the owner, 2026-12-08: "yes to both, and
yes count it like a site that's down"): `followup.reopen_unloaded` puts back the roles whose code-only item ended
unreadable on a note that says the page failed to load at all (a timeout, a network error), resets their items, and
leaves a crashed tab, a refusal, a bot check and every other Noise closure closed. Made-up names and links; the
closures are built from the old behaviour's notes, since the app no longer writes them."""

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import handback as bh
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import BrowserItem, Opportunity
from app.jobsearch.owner_actions.registry import REGISTRY, Ctx
from app.jobsearch.postings import noise
from app.jobsearch.profile import schema as profile_schema
from app.models.work import TrailEvent
from tests.builders import browser_world
from tests.jobsearch.test_owner_actions import _snapshot
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out")

NOW = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
CODE = "code-test0003"
TIMEOUT = "the page failed the browser (Timeout 30000ms exceeded.)"
NET = "the page failed the browser (net::ERR_CONNECTION_RESET at https://careers.northwind.test/jobs/1)"
READ_FORM = "the page failed the browser (a page of the page browser would not load: Timeout 45000ms exceeded.)"
CRASHED = "the page failed the browser (Target crashed)"
BOT_CHECK = "a bot check stood in front of the page"


async def _role(n: int, **fields) -> uuid.UUID:
    async with db.session_factory()() as session:
        link = f"https://careers.northwind{n}.test/jobs/{n}"
        role = Opportunity(**{
            "owner": OWNER, "slug": f"role-{n}", "company": f"Initech {n}", "title": f"Programs Director {n}",
            "match_key": match_key(f"Initech {n}", f"Programs Director {n}"), "origin": "scout",
            "status": "followup_needed", "found": date(2026, 12, 7), "url": link, "board_url": link,
            "sourced_at": None, **fields})
        session.add(role)
        await session.commit()
        return role.id


async def _closed(n: int, note: str, kind: str = "listing", **fields) -> uuid.UUID:
    """A role closed as noise the old way: its code-only item handed back unreadable on its last try with `note`."""
    role_id = await _role(n, **fields)
    async with db.session_factory()() as session:
        row = BrowserItem(owner=OWNER, kind=kind, target=str(role_id), role_id=role_id, state="leased",
                          tries=profile_schema.UNREADABLE_TRIES - 1, next_at=NOW, created_at=NOW, leased_by=CODE,
                          code_only=True, link=f"https://careers.northwind{n}.test/jobs/{n}",
                          domain=f"northwind{n}.test", priority=2)
        session.add(row)
        await session.flush()
        role = await session.get(Opportunity, role_id)
        assert role is not None
        if kind == "listing":
            await bh._listing(session, OWNER, row, role, "unreadable", None, note, None, NOW)
        elif kind == "source":
            await bh._source(session, OWNER, row, role, "not_found", None, None, note, None, NOW)
        else:
            await bh._read(session, OWNER, row, "unreadable", None, None, note, None, None, NOW)
        row.last_result, row.last_note = "not_found" if kind == "source" else "unreadable", note
        await session.commit()
    assert (await _get(role_id)).ended_reason == "noise", "the old path closed it"
    return role_id


async def _add_item(role_id: uuid.UUID, n: int, note: str, kind: str = "listing", state: str = "stuck",
                    result: str = "unreadable") -> None:
    """Another code-only item of a closed role, stuck (or dropped) on its own note."""
    async with db.session_factory()() as session:
        session.add(BrowserItem(owner=OWNER, kind=kind, target=f"{role_id}-{n}", role_id=role_id, state=state, tries=3,
                                next_at=NOW, created_at=NOW, code_only=True, last_result=result, last_note=note,
                                link=f"https://careers.northwind{n}.test/jobs/{n}", domain=f"northwind{n}.test",
                                priority=2))
        await session.commit()


async def _get(role_id: uuid.UUID) -> Opportunity:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role is not None
        return role


async def _items(role_id: uuid.UUID) -> list[BrowserItem]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserItem).where(BrowserItem.role_id == role_id))).all())


async def _run(*, dry_run: bool = False, cap: int | None = None) -> dict:
    async with db.session_factory()() as session:
        got = await (noise.reopen_unloaded(session, OWNER, dry_run=dry_run) if cap is None
                     else noise.reopen_unloaded(session, OWNER, dry_run=dry_run, cap=cap))
        await session.commit()
        return got


async def test_a_listing_closure_on_a_timeout_or_net_error_is_reopened_with_its_item_waiting_again(js):
    await browser_world(extra_sites=False)
    timed_out, reset = await _closed(1, TIMEOUT), await _closed(2, NET)
    got = await _run()
    assert got["reopened"] == 2
    for role_id in (timed_out, reset):
        role = await _get(role_id)
        assert (role.status, role.ended_reason) == ("followup_needed", None)
        (item,) = await _items(role_id)
        assert (item.state, item.tries, item.last_result, item.last_note) == ("waiting", 0, None, None)
        assert item.next_at is not None and item.next_at.replace(tzinfo=UTC) > NOW


async def test_a_read_form_closure_is_reopened_too(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(3, READ_FORM, kind="read")
    got = await _run()
    assert got["reopened"] == 1
    assert (await _get(role_id)).ended_reason is None
    (item,) = await _items(role_id)
    assert (item.state, item.tries, item.last_result, item.last_note) == ("waiting", 0, None, None)


async def test_an_item_the_queue_already_dropped_is_reopened_too(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(4, TIMEOUT)
    async with db.session_factory()() as session:
        (item,) = (await session.scalars(select(BrowserItem).where(BrowserItem.role_id == role_id))).all()
        item.state = "dropped"
        await session.commit()
    assert (await _run())["reopened"] == 1
    (item,) = await _items(role_id)
    assert (item.state, item.last_note) == ("waiting", None)


async def test_a_crashed_tab_a_bot_check_and_any_other_noise_stay_closed(js):
    await browser_world(extra_sites=False)
    crashed = await _closed(5, CRASHED)
    bot = await _closed(6, BOT_CHECK, kind="read")
    other = await _closed(7, "the page showed nothing")
    got = await _run()
    assert got["reopened"] == 0
    for role_id in (crashed, bot, other):
        assert (await _get(role_id)).ended_reason == "noise"
        assert (await _items(role_id))[0].last_note


async def test_a_role_the_owner_closed_himself_or_holds_is_left(js):
    from app.jobsearch.pipeline import placement, quiet
    from app.trail import service as trail

    await browser_world(extra_sites=False)
    own = await _closed(8, TIMEOUT)
    async with db.session_factory()() as session:  # the owner closed it himself: no line by the code checker
        await session.execute(TrailEvent.__table__.delete().where(TrailEvent.link_id == own))
        await session.commit()
    starred = await _closed(9, TIMEOUT)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, starred)
        assert role is not None
        role.favorited_at = NOW
        await session.commit()
    handed = await _closed(10, TIMEOUT)
    async with db.session_factory()() as session:  # a hand line later than the closure
        role = await session.get(Opportunity, handed)
        assert role is not None
        await trail.record(session, OWNER, event=placement.MOVED_EVENT, sentence="Moved by hand.", actor="person",
                           tier="result", link=("opportunity", handed), detail="moved")
        await session.commit()
        assert await quiet.hand_since(session, OWNER, [handed], undo_is_hand=False)
    got = await _run(dry_run=True)
    assert got["would_reopen"] == 0 and got["held_by_owner"] == 2
    assert (await _run())["reopened"] == 0
    for role_id in (own, starred, handed):
        assert (await _get(role_id)).ended_reason == "noise"


async def test_a_dry_run_writes_nothing_and_says_what_it_would_do_with_ids_and_hosts_only(js):
    await browser_world(extra_sites=False)
    await _closed(11, TIMEOUT)
    await _closed(12, READ_FORM, kind="read")
    await _closed(13, CRASHED)
    before = await _snapshot()
    got = await _run(dry_run=True)
    assert await _snapshot() == before
    assert got["would_reopen"] == 2 and got["left_by_rule"] == 1 and got["held_by_owner"] == 0
    assert got["forms"] == {"page_failed": 1, "would_not_load": 1}
    assert got["remaining"] == 0
    assert len(got["sample"]) == 2 and all(set(s) == {"role", "host"} for s in got["sample"])
    assert "Initech" not in repr(got) and "Timeout" not in repr(got)


async def test_a_second_call_reopens_nothing(js):
    await browser_world(extra_sites=False)
    await _closed(14, TIMEOUT)
    assert (await _run())["reopened"] == 1
    again = await _run()
    assert again["reopened"] == 0 and again["remaining"] == 0


async def test_the_sweep_does_not_close_a_reopened_role_again_before_its_item_is_tried(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(15, TIMEOUT, kind="read")
    await _run()
    async with db.session_factory()() as session:
        assert await noise.sweep(session, OWNER) == 0
        await session.commit()
    assert (await _get(role_id)).status == stages.FOLLOWUP_NEEDED


async def test_one_call_reopens_at_most_the_cap_and_counts_the_rest(js):
    await browser_world(extra_sites=False)
    for n in (16, 17, 18):
        await _closed(n, TIMEOUT)
    got = await _run(cap=2)
    assert got["reopened"] == 2 and got["remaining"] == 1
    assert (await _run(cap=2))["reopened"] == 1


async def test_the_action_is_a_write_and_its_dry_run_changes_nothing(js):
    from app.jobsearch.owner_actions import runner  # noqa: F401  (the registry is filled by importing it)

    action = REGISTRY["followup.reopen_unloaded"]
    assert action.writes is True
    await browser_world(extra_sites=False)
    await _closed(19, TIMEOUT)
    before = await _snapshot()
    async with db.session_factory()() as session:
        outcome = await action.run(Ctx(session=session, owner=OWNER, dry_run=True), action.inputs())
    assert outcome.result["would_reopen"] == 1
    assert await _snapshot() == before


async def test_a_role_with_another_item_stuck_on_a_different_note_is_left_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(20, "the job system gave no whole text", kind="read")
    await _add_item(role_id, 21, TIMEOUT)
    assert (await _run(dry_run=True))["would_reopen"] == 0
    got = await _run()
    assert got["reopened"] == 0 and got["left_by_rule"] == 1
    assert (await _get(role_id)).ended_reason == "noise"
    assert {i.last_note for i in await _items(role_id)} == {"the job system gave no whole text", TIMEOUT}


async def test_a_role_with_another_dropped_item_on_a_different_note_is_left_closed(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(22, TIMEOUT)
    await _add_item(role_id, 23, "the page showed nothing", state="dropped")
    got = await _run()
    assert got["reopened"] == 0 and got["left_by_rule"] == 1
    assert (await _get(role_id)).ended_reason == "noise"


async def test_a_source_closure_whose_page_would_not_load_is_reopened(js):
    await browser_world(extra_sites=False)
    role_id = await _closed(24, TIMEOUT, kind="source")
    (item,) = await _items(role_id)
    assert item.last_result == "not_found"
    assert (await _run())["reopened"] == 1
    assert (await _get(role_id)).ended_reason is None
    (item,) = await _items(role_id)
    assert (item.state, item.tries, item.last_result, item.last_note) == ("waiting", 0, None, None)


async def test_an_empty_timeout_detail_is_reopened_and_counted_on_its_own(js):
    await browser_world(extra_sites=False)
    await _closed(25, "the page failed the browser ()")
    await _closed(26, TIMEOUT)
    dry = await _run(dry_run=True)
    assert dry["would_reopen"] == 2 and dry["empty_timeout"] == 1
    got = await _run()
    assert got["reopened"] == 2 and got["empty_timeout"] == 1


async def test_roles_are_put_back_in_batches_each_in_its_own_turn(js, monkeypatch):
    await browser_world(extra_sites=False)
    for n in range(27, 32):
        await _closed(n, TIMEOUT)
    monkeypatch.setattr(noise, "REOPEN_BATCH", 2, raising=False)
    released: list[int] = []
    real = db.release_if_free

    async def counting(session):
        released.append(1)
        return await real(session)

    monkeypatch.setattr(db, "release_if_free", counting)
    got = await _run()
    assert got["reopened"] == 5
    assert len(released) >= 2, "the writer's turn is let go between batches"
