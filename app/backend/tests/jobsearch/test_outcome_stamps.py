"""The outcome stamps (docs/PRD.md path 10; the owner, 2026-12-02): what wrote a packet (the instruction files' sha and
version, the models, the app's version) and which packet an application sent (`Opportunity.applied_packet_id`).
Everything is made up."""

import uuid
from datetime import date

from sqlalchemy import select, text

from app import db
from app.jobsearch import stages
from app.jobsearch.mail import act as mail_act
from app.jobsearch.models import MailMessage, Opportunity, Packet
from app.jobsearch.pipeline import board
from app.jobsearch.work import instruction_files
from app.jobsearch.writing import packets
from app.settings import VERSION
from tests.builders import packet_setup, write_packet
from tests.support import OWNER

WRITER_FILES = {
    "instructions/jobsearch.planner", "instructions/jobsearch.composer", "instructions/jobsearch.facts",
    "instructions/jobsearch.fixer", "instructions/jobsearch.arbitrator",
    "templates/jobsearch.plan", "templates/jobsearch.packet", "templates/jobsearch.facts.report",
    "templates/jobsearch.fix", "templates/jobsearch.arbitrator.report",
}


async def _ask(role_id) -> uuid.UUID:
    async with db.session_factory()() as session:
        packet = await packets.start(session, OWNER, role_id)
        await session.commit()
        return packet.id


async def _packet(packet_id) -> Packet:
    async with db.session_factory()() as session:
        return await session.get(Packet, packet_id)


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id)


async def _add_packet(role_id, version, status) -> uuid.UUID:
    async with db.session_factory()() as session:
        packet = Packet(owner=OWNER, role_id=role_id, version=version, status=status)
        session.add(packet)
        await session.commit()
        return packet.id


async def _apply_by_hand(role_id) -> None:
    async with db.session_factory()() as session:
        await board.move(session, OWNER, role_id, stages.APPLIED)
        await session.commit()


async def test_a_packet_is_stamped_with_every_writer_file_and_the_app_version(js):
    role_id = await packet_setup()
    packet = await _packet(await _ask(role_id))
    files = packet.writer["files"]
    assert WRITER_FILES <= set(files)
    for stamp in files.values():
        assert len(stamp["sha"]) == 64 and stamp["version"] == 1
    assert packet.writer["app"] == VERSION


async def test_an_edited_file_stamps_a_different_sha_and_version(js):
    role_id = await packet_setup()
    first_id = await _ask(role_id)
    before = (await _packet(first_id)).writer["files"]["instructions/jobsearch.composer"]
    async with db.session_factory()() as session:
        shipped = await instruction_files.read(session, OWNER, "instructions", "jobsearch.composer")
        await instruction_files.save(session, OWNER, "instructions", "jobsearch.composer", shipped + "\nBe brief.", "t")
        await session.commit()
    await write_packet()  # the first packet is filed; the next ask is a new version
    after = (await _packet(await _ask(role_id))).writer["files"]
    assert after["instructions/jobsearch.composer"]["version"] == 2 != before["version"]
    assert after["instructions/jobsearch.composer"]["sha"] != before["sha"]
    assert after["instructions/jobsearch.facts"]["version"] == 1


async def test_filing_adds_the_models_each_seat_ran_on(js):
    role_id = await packet_setup()
    packet_id = await _ask(role_id)
    await write_packet()
    writer = (await _packet(packet_id)).writer
    assert {"Plan", "Compose"} <= set(writer["models"])
    assert all(isinstance(m, str) and m for m in writer["models"].values())
    assert writer["files"] and writer["app"] == VERSION  # the gather stamp stays


async def test_the_owner_moving_a_role_to_applied_links_the_packet_sent(js):
    role_id = await packet_setup()
    ready = await _add_packet(role_id, 1, "ready")
    await _apply_by_hand(role_id)
    assert (await _role(role_id)).applied_packet_id == ready


async def test_a_mail_confirmation_links_the_packet_sent(js):
    role_id = await packet_setup()
    ready = await _add_packet(role_id, 1, "ready")
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        row = MailMessage(owner=OWNER, message_key="k1", sender="jobs@example.test", subject="Thanks for applying",
                          day=date(2026, 11, 1), state="acted", sender_key="example.test")
        await mail_act.applied(session, OWNER, role, row)
        await session.commit()
    assert (await _role(role_id)).applied_packet_id == ready


async def test_launch_reading_the_owners_mail_links_the_packet_sent(js):
    from app.jobsearch.browser import go_checks
    from app.mailmine.message import Seen

    role_id = await packet_setup()
    ready = await _add_packet(role_id, 1, "ready")
    seen = Seen(sender_key="example.test", sender_name="Globex", subject="Application received",
                day=date(2026, 11, 1), text="", bulk=False)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        await go_checks._applied(session, OWNER, role, seen)
        await session.commit()
    assert (await _role(role_id)).applied_packet_id == ready


async def test_the_link_is_set_once(js):
    role_id = await packet_setup()
    first = await _add_packet(role_id, 1, "ready")
    await _apply_by_hand(role_id)
    await _add_packet(role_id, 2, "ready")  # a newer packet built later
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.status = stages.ACTIVE_DISCUSSION
        await session.commit()
        role.status = stages.APPLIED  # and a second move to Applied
        await session.commit()
    assert (await _role(role_id)).applied_packet_id == first


async def test_no_packet_leaves_the_link_empty(js):
    role_id = await packet_setup()
    await _apply_by_hand(role_id)
    assert (await _role(role_id)).applied_packet_id is None


async def test_a_ready_packet_wins_over_a_newer_replaced_one_and_replaced_is_used_when_none_is_ready(js):
    first = await packet_setup()
    ready = await _add_packet(first, 1, "ready")
    await _add_packet(first, 2, "replaced")
    await _add_packet(first, 3, "held")
    await _apply_by_hand(first)
    assert (await _role(first)).applied_packet_id == ready
    async with db.session_factory()() as session:
        other = Opportunity(owner=OWNER, slug="x", company="Initech", title="Lead", fit=5, origin="scout",
                            match_key="initech|lead", status="second_impression")
        session.add(other)
        await session.commit()
        other_id = other.id
    await _add_packet(other_id, 1, "replaced")
    newest = await _add_packet(other_id, 2, "replaced")
    await _apply_by_hand(other_id)
    assert (await _role(other_id)).applied_packet_id == newest


async def test_deleting_the_packet_empties_the_link(js):
    role_id = await packet_setup()
    await _add_packet(role_id, 1, "ready")
    await _apply_by_hand(role_id)
    async with db.session_factory()() as session:
        await session.execute(text("DELETE FROM js_packets"))
        await session.commit()
        got = await session.scalar(select(Opportunity.applied_packet_id).where(Opportunity.id == role_id))
    assert got is None
