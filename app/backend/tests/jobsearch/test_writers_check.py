"""`writers.check` and the `writers` figure (docs/PRD.md 10.7; the owner, 2026-12-05): packets grouped by writer
variant with first try, fix rounds, cents, minutes, redo rate and outcomes, ready to decide at 15, no winner named.
A read. Made-up roles, shas and seats."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch import figures, stages
from app.jobsearch.models import Opportunity, Packet, SeatRun, StageMove
from app.jobsearch.owner_actions import REGISTRY, reading, writers_check
from app.settings import settings
from tests.support import OWNER

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


def _writer(sha):
    return {"app": "2.54.3", "files": {"instructions/jobsearch.composer": sha * 40}} if sha else {}


async def _packet(slug, sha, *, fixes=0, cents=2.0, version=1, status="ready", role_id=None, applied=None,
                  owner=OWNER) -> uuid.UUID:
    """A finished packet with a Compose seat, `fixes` Fix seats at `cents` in all, three minutes a seat."""
    async with db.session_factory()() as s:
        if role_id is None:
            role = Opportunity(owner=owner, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}",
                               status=stages.APPLIED if applied else "ready_to_launch", origin="tracker",
                               match_key=f"firm {slug}|lead {slug}")
            s.add(role)
            await s.flush()
            role_id = role.id
        instance = uuid.uuid4()
        elements = ["Compose"] + ["Fix"] * fixes
        packet = Packet(owner=owner, role_id=role_id, version=version, status=status, instance_id=instance,
                        writer=_writer(sha), created_at=T0, written_at=T0 + timedelta(minutes=3 * len(elements)))
        s.add(packet)
        await s.flush()
        for i, element in enumerate(elements):
            s.add(SeatRun(owner=owner, wait_id=uuid.uuid4(), instance_id=instance, process_key="jobsearch_packet",
                          element=element, model="sonnet", started_at=T0 + timedelta(minutes=3 * i),
                          ended_at=T0 + timedelta(minutes=3 * (i + 1)), ok=True, cost_usd=cents / 100 / len(elements),
                          input_tokens=10, output_tokens=10, cache_read_tokens=0, cache_write_tokens=0))
        if applied:
            role = await s.get(Opportunity, role_id)
            role.applied_packet_id = packet.id
            role.landed_interview = applied == "interview"
            s.add(StageMove(owner=owner, role_id=role_id, from_status="ready_to_launch", to_status=stages.APPLIED,
                            at=T0 + timedelta(days=1)))
        await s.commit()
        return role_id


async def _check() -> dict:
    async with db.read_session_factory()() as s:
        return (await reading.read(s, OWNER, "writers.check", {}))["result"]


def _by_id(result):
    return {v["variant_id"]: v for v in result["variants"]}


async def test_packets_group_by_variant_with_their_rates_and_unstamped_apart(js):
    await _packet("a1", "a", cents=2.0)
    await _packet("a2", "a", fixes=2, cents=4.0)
    await _packet("b1", "b", fixes=1, cents=1.0)
    await _packet("u1", None)
    got = await _check()
    a, b = [v for v in got["variants"] if v["variant_id"] != "unstamped"][:2]
    assert (a["packets"], b["packets"]) == (2, 1), "most packets first"
    assert a["first_try_rate"] == 0.5 and a["mean_fix_rounds"] == 1.0 and a["mean_cents"] == 3.0
    assert a["mean_minutes"] == 6.0, "(3 + 9) / 2"
    assert b["first_try_rate"] == 0.0 and b["mean_fix_rounds"] == 1.0
    assert got["variants"][-1]["variant_id"] == "unstamped" and got["variants"][-1]["packets"] == 1
    assert got["packets"] == 4 and a["ready_to_decide"] is False


async def test_a_packet_the_owner_asked_again_for_counts_as_a_redo(js):
    role = await _packet("r", "a")
    await _packet("r", "a", version=2, role_id=role)
    await _packet("s", "a")
    [v] = (await _check())["variants"]
    assert v["packets"] == 3 and v["redo_rate"] == pytest.approx(0.33)


async def test_outcomes_come_from_the_applications_the_variant_sent(js):
    await _packet("i", "a", applied="interview")
    await _packet("o", "a", applied="open")
    await _packet("n", "a")
    [v] = (await _check())["variants"]
    assert v["outcomes"] == {"sent": 2, "interviews": 1, "offers": 0, "rejected": 0, "no_reply": 0, "open": 1}


async def test_fifteen_packets_make_a_variant_ready_to_decide_and_unstamped_never(js):
    for i in range(writers_check.READY_AT):
        await _packet(f"a{i}", "a")
    for i in range(writers_check.READY_AT):
        await _packet(f"u{i}", None)
    await _packet("b", "b")
    got = _by_id(await _check())
    assert [v["ready_to_decide"] for v in got.values()] == [True, False, False]
    assert "winner" not in str(got).lower()


async def test_a_packet_still_being_written_and_another_owners_are_left_out(js):
    await _packet("w", "a", status="writing")
    await _packet("x", "a", owner="someone-else")
    assert (await _check()) == {"variants": [], "ready_at": writers_check.READY_AT, "packets": 0}


async def test_the_figure_says_the_same_and_nothing_when_there_are_no_packets(js):
    async with db.read_session_factory()() as s:
        assert await figures.SECTIONS["writers"](s, OWNER, T0.date(), T0, T0) is None
    await _packet("a", "a")
    async with db.read_session_factory()() as s:
        got = await figures.SECTIONS["writers"](s, OWNER, T0.date(), T0, T0)
    assert got is not None and got.door == await _check()


def test_the_action_is_a_registered_read():
    assert "writers.check" in REGISTRY and REGISTRY["writers.check"].writes is False
