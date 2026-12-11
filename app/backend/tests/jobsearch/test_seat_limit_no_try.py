"""A seat session that ended at Claude's usage limit is no failed try (docs/PRD.md availability: a failed session costs
nothing; `seats.MAX_TRIES`). The runner flags the answer `no_try`: an internal field of its own call."""
from sqlalchemy import select

from app import db
from app.jobsearch.models import Packet, SeatRun
from app.jobsearch.writing import packets, seats
from tests.builders import packet_setup
from tests.support import OWNER


async def _hit_the_limit(n: int) -> dict:
    async with db.session_factory()() as session:
        taken = (await seats.take(session, OWNER, f"s-{n}"))["seat"]
        await session.commit()
    async with db.session_factory()() as session:
        reply = await seats.answer(session, OWNER, taken["id"],
                                   {"text": "", "error": "usage limit: You've hit your session limit", "no_try": True})
        await session.commit()
        return reply


async def test_three_limit_hits_leave_the_tries_intact_and_the_packet_step_is_not_failed(js):
    role_id = await packet_setup()
    async with db.session_factory()() as session:
        packet = await packets.start(session, OWNER, role_id, "")
        await session.commit()
        packet_id = packet.id
    for n in range(seats.MAX_TRIES):
        reply = await _hit_the_limit(n)
        assert reply["ok"] is False and reply["taken"] is False
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun))).all()
        assert len(runs) == seats.MAX_TRIES
        assert all(r.ok is None and r.ended_at is not None and "usage limit" in r.error for r in runs)
        assert not any(r.ok is False for r in runs), "no try was counted"
        assert (await session.get(Packet, packet_id)).status != "failed"
        assert (await seats.take(session, OWNER, "s-next"))["seat"] is not None, "the seat is handed out again"


async def test_an_ordinary_error_without_the_flag_is_still_a_counted_try(js):
    role_id = await packet_setup()
    async with db.session_factory()() as session:
        await packets.start(session, OWNER, role_id, "")
        await session.commit()
    async with db.session_factory()() as session:
        taken = (await seats.take(session, OWNER, "s-1"))["seat"]
        await session.commit()
    async with db.session_factory()() as session:
        reply = await seats.answer(session, OWNER, taken["id"], {"text": "", "error": "Claude did not finish"})
        await session.commit()
        assert reply["tries_left"] == seats.MAX_TRIES - 1
