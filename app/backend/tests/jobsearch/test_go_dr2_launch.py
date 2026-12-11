"""Launch's packets, checks and mail, after deep review 2 (2.58.1; docs/PRD.md 15.1.7, 24.20, 28.5): a busy wait for
packets keeps its roles, a dead packet's process is cancelled, a stopped host gets no page load, a closed posting that
Hard pass keeps is checked once, a mail-confirmed Applied carries the mail's day, a build's wait reads on a reader and a
role whose packet failed is not asked again the same day. Made-up roles and hosts only."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch import stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks
from app.jobsearch.fetch import host_stops
from app.jobsearch.mail import login as mail_login
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import Opportunity, Packet, StageMove
from app.timeutil import aware, owner_zone
from tests.jobsearch.test_apply_go_tabs import _go, _world
from tests.jobsearch.test_go_checks import (
    TODAY,
    FakeInbox,
    _add,
    _mail,
    _roles,
    pages,  # noqa: F401  (the fixture)
    role,
)
from tests.jobsearch.test_go_one_at_a_time import Log
from tests.jobsearch.test_go_open_all import Launches, _no_waiting
from tests.support import OWNER


async def _set_packet_rows(slug: str, status: str) -> None:
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == slug))).one()
        session.add(Packet(owner=OWNER, role_id=found.id, version=1, status=status, brief={}, resume={}, letter={},
                           comp={}, reasoning={}, checks=[]))
        await session.commit()


async def test_a_busy_database_in_the_middle_of_the_packet_wait_keeps_the_roles_it_was_waiting_for(js, monkeypatch):
    """Deep review 2, item 3: the wait emptied its own list before its first commit, so the retry had nothing to wait
    for and Pass 2 dropped every role as "Its packet isn't finished"."""
    _no_waiting(monkeypatch)
    Log(monkeypatch)
    launches = Launches(monkeypatch)
    await _world(role("a", fit=9), role("b", fit=8))

    async def ask(session, owner, role_):
        session.add(Packet(owner=owner, role_id=role_.id, version=1, status="writing", brief={}, resume={}, letter={},
                           comp={}, reasoning={}, checks=[]))
        await session.flush()

    looks: list[int] = []

    async def look(self, state, owner, longest):
        looks.append(1)
        if len(looks) == 1:
            raise Busy("the turn did not come")
        await _finish(self.role_id)
        state["built"] += 1
        return "built"

    async def _finish(role_id):
        async with db.session_factory()() as session:
            for row in (await session.scalars(select(Packet).where(Packet.role_id == role_id))).all():
                row.status = "ready"
            await session.commit()

    monkeypatch.setattr(apply_go, "_ask", ask)
    monkeypatch.setattr(apply_go._Build, "look", look)
    done = await _go()
    assert launches.calls == [(["a", "b"], True)], "the retry waited for both packets, so both roles open"
    assert done["skipped"] == []


async def test_the_supervisor_cancels_the_process_of_a_packet_it_lets_go(js, monkeypatch):
    """Deep review 2, item 4: a dead packet was marked failed but its process instance stayed, so a session could be
    handed the old seat and draft a failed packet beside the new one."""
    await _world(role("a", fit=9))
    instance = uuid.uuid4()
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity))).one()
        session.add(Packet(owner=OWNER, role_id=found.id, version=1, status="writing", brief={}, resume={}, letter={},
                           comp={}, reasoning={}, checks=[], instance_id=instance))
        await session.commit()
    cancelled: list = []

    async def cancel(session, instance_id, why, what):
        cancelled.append(instance_id)
        return True

    async def start(*args, **kwargs):
        raise apply_go.packets.PacketError("not now")

    monkeypatch.setattr(apply_go.stuck, "cancel_instance", cancel)
    monkeypatch.setattr(apply_go.packets, "start", start)
    async with db.session_factory()() as session:
        found = (await session.scalars(select(Opportunity))).one()
        await apply_go.supervise(session, OWNER, found, apply_go.DIED_TWICE, [])
        await session.commit()
    assert cancelled == [instance]


async def test_a_host_the_app_has_stopped_gets_no_browser_look(js, monkeypatch):
    """Deep review 2, item 38: Launch's browser look loaded a posting on a host that was stopped or resting."""
    loaded: list[str] = []

    async def page(link):
        loaded.append(link)
        raise RuntimeError("no page here")

    monkeypatch.setattr(go_checks, "browser_page", page)
    monkeypatch.setattr(host_stops, "stopped_reason", lambda host, now=None: "refused")
    got = await go_checks.browser_verdict("https://careers.example.test/open/a", TODAY)
    assert got == (go_checks.UNKNOWN, "") and loaded == []
    monkeypatch.setattr(host_stops, "stopped_reason", lambda host, now=None: None)
    await go_checks.browser_verdict("https://careers.example.test/open/a", TODAY)
    assert loaded == ["https://careers.example.test/open/a"], "a host that is not stopped is looked at as before"


async def test_a_closed_posting_hard_pass_keeps_is_checked_on_entering_ready_once(js, pages, monkeypatch):  # noqa: F811
    """Deep review 2, item 39: it was never stamped, so every pipeline turn fetched it again and it filled the batch."""
    from tests.support import load_profile
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"close_when_posting_gone": False})
        await session.commit()
    await _add(role("a", fit=6, apply_url="https://careers.example.test/gone", go_check=go_checks.OPEN,
                    go_checked_at=datetime.now(UTC) - timedelta(days=2)))
    async with db.session_factory()() as session:
        assert len(await go_checks.entered_unchecked(session, OWNER)) == 1
        await go_checks.check_entered(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        assert await go_checks.entered_unchecked(session, OWNER) == [], "not looked at again"
    got = (await _roles())["a"]
    assert got.status == "ready_to_launch"
    assert got.go_check not in (go_checks.OPEN, go_checks.ENTERED, go_checks.BROWSER)
    assert not go_checks._fresh(got, datetime.now(UTC), timedelta(hours=12)), "and Launch still does not open it"


async def test_an_applied_move_from_the_mail_carries_the_mails_day(js, pages, monkeypatch):  # noqa: F811
    """Deep review 2, item 40: Applied was dated the day the mail was read, so the gap and quiet clocks started late."""
    box = FakeInbox([])

    async def found(session, owner):
        return go_mail.Login("imap.example.test", 993, "me", "secret")

    monkeypatch.setattr(mail_login, "find", found)
    monkeypatch.setattr(go_mail, "open_inbox", box)
    sent = TODAY - timedelta(days=4)
    box.messages = [_mail(1, "Thank you for applying to Product Lead a", "Firm a Careers <no-reply@firma.example.test>",
                          "We received your application for Product Lead a at Firm a.", day=sent)]
    await _add(role("a", fit=6, go_opened_at=datetime.now(UTC)))
    async with db.session_factory()() as session:
        assert await go_checks.applied_by_mail(session, OWNER) == 1
        await session.commit()
    async with db.session_factory()() as session:
        move = (await session.scalars(select(StageMove).where(StageMove.to_status == stages.APPLIED))).one()
    assert aware(move.at).astimezone(owner_zone()).date() == sent  # type: ignore[union-attr]


async def test_a_build_waiting_for_its_writer_takes_no_writer_turn(js, monkeypatch):
    """Deep review 2, item 42: the look every few seconds per packet read on a writer's session."""
    await _world(role("a", fit=9))
    await _set_packet_rows("a", "writing")
    build = apply_go._Build((await _roles())["a"].id)
    state = apply_go.go_status.fresh()

    def refuse():
        raise AssertionError("a writer's session was taken to look at a packet that is only being written")

    monkeypatch.setattr(db, "session_factory", refuse)
    assert await build.look(state, OWNER, 600.0) is None


async def test_a_role_whose_packet_failed_is_not_checked_or_asked_again_the_same_day(js, pages):  # noqa: F811
    """Deep review 2, item 46 (the owner, 2026-12-07): the next press cleared the skip and asked again."""
    why = "The packet could not be built: a check held it."
    now = datetime.now(UTC)
    await _world(role("a", fit=9, go_skip=why, go_check=go_checks.OPEN, go_checked_at=now),
                 role("b", fit=8, go_skip=why, go_check=go_checks.OPEN, go_checked_at=now - timedelta(days=2)))
    async with db.session_factory()() as session:
        examiner = go_checks.Examiner(OWNER, now)
        await examiner.open(session)
        roles = {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}
        same_day = await examiner.examine(session, roles["a"])
        another_day = await examiner.examine(session, roles["b"])
        await examiner.close()
    assert same_day.active is False and roles["a"].go_skip == why
    assert another_day.active is True and roles["b"].go_skip is None, "a later day tries it again"
