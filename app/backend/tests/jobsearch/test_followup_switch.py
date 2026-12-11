"""Follow up's own switch decides its items; Read in your browser's decides the rest (docs/PRD.md 25.10; the owner,
2026-12-09: "yes, include the follow up fix too"). An item of the code-only slice (`BrowserItem.code_only`) is handed
out only while the Follow up mission is on, every other item only while Read in your browser is on; the app's
code worker
takes from both and skips a paused mission's items, which keep waiting; a session never takes a code-only item. A new
install's Follow up is on. Every name is made up."""

import importlib.util
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from app import db
from app.jobsearch import actors
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import takeable
from app.jobsearch.missions import record
from app.jobsearch.missions.kinds.followup import KIND
from app.jobsearch.models import BrowserItem
from app.jobsearch.owner_actions import runner
from app.jobsearch.profile.schema import WEEKDAYS
from tests.builders import browser_world, mission_of
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import save_settings

pytestmark = pytest.mark.usefixtures("made_up_boards")

AT = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)  # ticked for both missions' grids below


def _item(key: str, domain: str, *, code_only: bool) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=bp.READ, target=key,
        link=f"https://www.{domain}/jobs/{key}", domain=domain, state="waiting", tries=0, next_at=AT,
        priority=bp.BACKLOG, order_at=AT, code_at=None, code_only=code_only, created_at=AT)


async def _world(monkeypatch, *, browser_on: bool, follow_on: bool) -> None:
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await save_settings(run_hours={"read_browser": {d: [9] for d in WEEKDAYS}, "followup": {d: [9] for d in WEEKDAYS}})
    await browser_world(resumed=browser_on, extra_sites=False)
    async with db.session_factory()() as session:
        follow = await mission_of(session, OWNER, record.FOLLOWUP)
        follow.state = "on" if follow_on else "paused"
        session.add_all([_item("follow", "alpha.test", code_only=True), _item("other", "beta.test", code_only=False)])
        await session.commit()


async def _taken_by_code() -> list[str]:
    got = []
    for n in range(2):
        async with db.session_factory()() as session:
            row = await bd.code_take(session, OWNER, f"code-test000{n}", AT)
            await session.commit()
            if row is not None:
                got.append(row.target)
    return sorted(got)


async def test_with_follow_up_paused_the_code_worker_takes_the_other_item_and_not_the_followup_one(js, monkeypatch):
    await _world(monkeypatch, browser_on=True, follow_on=False)
    assert await _taken_by_code() == ["other"]


async def test_with_the_browser_paused_the_code_worker_takes_the_followup_item_and_a_session_is_told_it_is_paused(
        js, monkeypatch):
    await _world(monkeypatch, browser_on=False, follow_on=True)
    assert await _taken_by_code() == ["follow"]
    async with db.session_factory()() as session:
        why = await bd._why_not(session, OWNER, bp.WORKER, AT)
    assert why is not None and "paused" in why


async def test_both_on_the_code_worker_takes_both(js, monkeypatch):
    await _world(monkeypatch, browser_on=True, follow_on=True)
    assert await _taken_by_code() == ["follow", "other"]


async def _states(browser_on: bool, follow_on: bool) -> None:
    async with db.session_factory()() as session:
        (await mission_of(session, OWNER, record.BROWSER)).state = "on" if browser_on else "paused"
        (await mission_of(session, OWNER, record.FOLLOWUP)).state = "on" if follow_on else "paused"
        await session.commit()


async def test_the_queue_is_planned_while_only_one_mission_is_on(js, monkeypatch):
    await _world(monkeypatch, browser_on=True, follow_on=True)
    for browser_on, follow_on in ((True, False), (False, True)):
        await _states(browser_on, follow_on)
        async with db.session_factory()() as session:
            assert await bq._plan(session, OWNER, AT) is not None
    await _states(False, False)
    async with db.session_factory()() as session:
        assert await bq._plan(session, OWNER, AT) is None, "both paused: nothing planned"


async def test_try_item_refuses_a_followup_item_while_follow_up_is_paused_with_words(js, monkeypatch):
    await _world(monkeypatch, browser_on=True, follow_on=False)
    ran = await runner.do(OWNER, "browser.try_item", {"item": str(_item("follow", "alpha.test", code_only=True).id)})
    assert ran["result"]["status"] == "refused" and "Follow up is paused" in ran["result"]["refusal"]
    ran = await runner.do(OWNER, "browser.try_item", {"item": str(_item("other", "beta.test", code_only=False).id)})
    assert "Follow up is paused" not in (ran["result"].get("refusal") or ""), "the other mission's item is not refused"


def test_a_new_installs_follow_up_starts_on():
    assert KIND.first(None).state == "on"


# --- migration 0211 ------------------------------------------------------------------------------------------------

_path = db.BACKEND_DIR / "migrations" / "versions" / "0211_followup_on.py"


def _migration():
    spec = importlib.util.spec_from_file_location("migration_0211", _path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _tables():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    missions_t = sa.Table("js_missions", meta, sa.Column("id", sa.Uuid, primary_key=True),
                          sa.Column("owner", sa.String), sa.Column("key", sa.String), sa.Column("state", sa.String),
                          sa.Column("paused_until", sa.DateTime))
    changes = sa.Table("js_mission_changes", meta, sa.Column("id", sa.Uuid, primary_key=True),
                       sa.Column("owner", sa.String), sa.Column("mission_id", sa.Uuid), sa.Column("at", sa.DateTime),
                       sa.Column("by", sa.String), sa.Column("what", sa.Text), sa.Column("why", sa.Text))
    meta.create_all(engine)
    return engine, missions_t, changes


def test_migration_0211_follows_the_head():
    m = _migration()
    assert (m.revision, m.down_revision) == ("0211", "0210")


def test_migration_0211_switches_on_an_untouched_paused_follow_up_and_keeps_a_hand_paused_one_paused():
    m = _migration()
    engine, missions_t, changes = _tables()
    untouched, by_hand, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(sa.insert(missions_t), [
            {"id": untouched, "owner": "a", "key": "followup", "state": "paused"},
            {"id": by_hand, "owner": "b", "key": "followup", "state": "paused"},
            {"id": other, "owner": "a", "key": "read_browser", "state": "paused"}])
        conn.execute(sa.insert(changes), [
            {"id": uuid.uuid4(), "owner": "a", "mission_id": untouched, "by": actors.BY_APP, "what": "Made."},
            {"id": uuid.uuid4(), "owner": "b", "mission_id": by_hand, "by": actors.BY_APP, "what": "Made."},
            {"id": uuid.uuid4(), "owner": "b", "mission_id": by_hand, "by": "the owner", "what": "Paused."}])
        m.convert(conn)
        state = dict(conn.execute(sa.select(missions_t.c.id, missions_t.c.state)).all())
        said = conn.execute(sa.select(changes.c.what, changes.c.by).where(changes.c.mission_id == untouched,
                                                                          changes.c.what == "Resumed.")).all()
        again = m.convert(conn)
    assert state[untouched] == "on" and state[by_hand] == "paused" and state[other] == "paused"
    assert said == [("Resumed.", actors.BY_APP)]
    assert again == 0, "a second run changes nothing"
