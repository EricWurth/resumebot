"""A mailbox login the provider refuses tells the owner once and pauses Read the mail (docs/PRD.md 14.8; the owner,
2026-12-13: yes). Unreachable, dropped and timed-out reads are not refusals. A working login, checked again or connected
again, switches the mission back on and closes the notice, unless the owner had paused the mission. Made-up mail, a fake
mailbox, no network."""

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.actors import BY_APP
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission, MissionChange
from app.mailmine import imap
from app.models.work import Notification
from tests.jobsearch.made_up_sites_b import made_up_boards, made_up_mail  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_mail_login import PASSWORD, FakeBox, key_file  # noqa: F401  (key_file is autouse there)
from tests.jobsearch.test_mail_poll_quiet import (  # noqa: F401  (the helpers and the autouse reset)
    REFUSED,
    _forgotten,
    _poll,  # pyright: ignore[reportPrivateUsage]
)
from tests.jobsearch.test_mail_sync import OWNER, _mission, mailbox  # noqa: F401  (mailbox is a fixture)

pytestmark = pytest.mark.usefixtures("made_up_mail")
LOGIN = {"username": "me@own-domain.example", "password": PASSWORD, "host": "mail.own-domain.example"}


async def _state(mission_id) -> str:
    async with db.session_factory()() as session:
        return (await session.get(Mission, mission_id)).state


async def _turn_on() -> Mission:
    mission, _ = await _mission()
    async with db.session_factory()() as session:
        row = await session.get(Mission, mission.id)
        await missions.resume(session, row, by=BY_APP, why="a mailbox was connected")
        await session.commit()
    return mission


async def _notes() -> list[Notification]:
    async with db.session_factory()() as session:
        found = await session.scalars(select(Notification).where(Notification.kind == "mail_login_refused"))
        return list(found.all())


def _fail_with(monkeypatch, box, sentence: str) -> None:
    def failing(login):
        raise imap.MailReadError(sentence)

    monkeypatch.setattr(box.__class__, "__call__", lambda self, login: failing(login))


async def test_a_refused_login_pauses_the_mission_and_tells_the_owner_once(js, mailbox, monkeypatch):  # noqa: F811
    mission = await _turn_on()
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    assert await _state(mission.id) == "paused"
    async with db.session_factory()() as session:
        newest = (
            await session.execute(
                select(MissionChange)
                .where(MissionChange.mission_id == mission.id)
                .order_by(MissionChange.at.desc())
                .limit(1)
            )
        ).scalar_one()
    assert newest.by == BY_APP and "refused" in (newest.why or "")
    [note] = await _notes()
    assert note.read_at is None and "Your mailbox" in (note.body or "") and "paused" in (note.body or "")
    assert PASSWORD not in f"{note.title} {note.body}"
    mail_sync._failing.clear()  # pyright: ignore[reportPrivateUsage]
    # the owner starts a run by hand: it still tries, and tells nothing new
    async with db.session_factory()() as session:
        for run in (await session.scalars(select(missions.MissionRun))).all():
            run.outcome = "failed"
        await session.commit()
    await _poll(monkeypatch)
    assert len(await _notes()) == 1


@pytest.mark.parametrize("sentence", ["Couldn't reach the inbox's server.", "The connection to the inbox dropped."])
async def test_an_unreachable_or_dropped_read_changes_nothing(js, mailbox, monkeypatch, sentence):  # noqa: F811
    mission = await _turn_on()
    _fail_with(monkeypatch, mailbox, sentence)
    await _poll(monkeypatch)
    assert await _state(mission.id) == "on" and await _notes() == []


async def test_a_mission_the_owner_paused_is_left_as_it_was_and_tells_nothing(js, mailbox, monkeypatch):  # noqa: F811
    mission = await _turn_on()
    async with db.session_factory()() as session:
        await missions.pause(session, await session.get(Mission, mission.id), by="owner", why="not now")
        await session.commit()
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    assert await _state(mission.id) == "paused" and await _notes() == []


async def test_a_working_login_checked_again_switches_it_on_and_closes_the_notice(js, mailbox, monkeypatch, client):  # noqa: F811
    mission, _ = await _mission()
    await client.put("/api/v1/mail-login", json=LOGIN)
    assert await _state(mission.id) == "on"
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    assert await _state(mission.id) == "paused"
    monkeypatch.setattr(go_mail, "open_inbox", FakeBox())
    assert (await client.post("/api/v1/mail-login/test")).json()["ok"] is True
    assert await _state(mission.id) == "on"
    [note] = await _notes()
    assert note.read_at is not None


async def test_connecting_again_switches_it_on_and_a_later_outage_tells_again(js, mailbox, monkeypatch, client):  # noqa: F811
    mission, _ = await _mission()
    await client.put("/api/v1/mail-login", json=LOGIN)
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    await client.put("/api/v1/mail-login", json=LOGIN)
    assert await _state(mission.id) == "on"
    assert [n.read_at is not None for n in await _notes()] == [True]
    mail_sync._failing.clear()  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        for run in (await session.scalars(select(missions.MissionRun))).all():
            run.outcome = "failed"
        await session.commit()
    await _poll(monkeypatch)
    assert sorted(n.read_at is None for n in await _notes()) == [False, True]


async def test_a_working_check_leaves_a_mission_the_owner_paused_paused(js, mailbox, monkeypatch, client):  # noqa: F811
    mission, _ = await _mission()
    await client.put("/api/v1/mail-login", json=LOGIN)
    async with db.session_factory()() as session:
        await missions.pause(session, await session.get(Mission, mission.id), by="owner", why="not now")
        await session.commit()
    monkeypatch.setattr(go_mail, "open_inbox", FakeBox())
    assert (await client.post("/api/v1/mail-login/test")).json()["ok"] is True
    assert await _state(mission.id) == "paused"


async def _later_run_by_hand(monkeypatch, box):
    """The mailbox accepts the login again and the owner starts a run by hand (the earlier runs are over)."""
    mail_sync._failing.clear()  # pyright: ignore[reportPrivateUsage]
    async with db.session_factory()() as session:
        for run in (await session.scalars(select(missions.MissionRun))).all():
            run.outcome = "failed"
        await session.commit()
    monkeypatch.setattr(go_mail, "open_inbox", box)
    await _poll(monkeypatch)


async def test_a_run_by_hand_that_signs_in_closes_the_notice_and_switches_it_on(js, mailbox, monkeypatch):  # noqa: F811
    mission = await _turn_on()
    working = mailbox.__class__.__call__
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    assert await _state(mission.id) == "paused"
    monkeypatch.setattr(mailbox.__class__, "__call__", working)  # the mailbox accepts the login again
    mailbox.messages = []
    await _later_run_by_hand(monkeypatch, mailbox)
    assert await _state(mission.id) == "on"
    [note] = await _notes()
    assert note.read_at is not None


async def test_a_run_by_hand_that_signs_in_leaves_a_mission_the_owner_paused_paused(js, mailbox, monkeypatch):  # noqa: F811
    mission = await _turn_on()
    working = mailbox.__class__.__call__
    _fail_with(monkeypatch, mailbox, REFUSED)
    await _poll(monkeypatch)
    async with db.session_factory()() as session:
        await missions.pause(session, await session.get(Mission, mission.id), by="owner", why="not now")
        await session.commit()
    monkeypatch.setattr(mailbox.__class__, "__call__", working)
    mailbox.messages = []
    await _later_run_by_hand(monkeypatch, mailbox)
    assert await _state(mission.id) == "paused"
    [note] = await _notes()
    assert note.read_at is not None
