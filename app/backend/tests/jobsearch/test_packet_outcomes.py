"""`packets.outcomes` (docs/PRD.md path 50; the owner, 2026-12-02): what happened to the applications each writer
variant sent. A read: it writes nothing. Roles, employers and shas are made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity, Packet, StageMove
from app.jobsearch.owner_actions import REGISTRY, reading, runner
from app.jobsearch.owner_actions import packet_outcomes as action
from app.models.work import TrailEvent
from app.settings import settings
from tests.support import OWNER

T0 = datetime(2026, 11, 1, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


def _writer(sha="a" * 40, app="2.50.0"):
    return {"app": app, "files": {"instructions/jobsearch.composer": sha}, "models": {"Plan": "sonnet"}}


async def _app(slug, *, writer=None, version=1, status=stages.APPLIED, owner=OWNER, link=True, applied=T0,
               later=None, **fields) -> uuid.UUID:
    """A role that was applied to with a packet: its stage moves (applied, then `later` days after), its packet."""
    async with db.session_factory()() as s:
        role = Opportunity(owner=owner, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}", status=status,
                           origin="tracker", match_key=f"firm {slug}|lead {slug}", **fields)
        s.add(role)
        await s.flush()
        packet = Packet(owner=owner, role_id=role.id, version=version, status="ready",
                        writer=_writer() if writer is None else writer)
        s.add(packet)
        await s.flush()
        if link:
            role.applied_packet_id = packet.id
        s.add(StageMove(owner=owner, role_id=role.id, from_status="ready_to_launch", to_status=stages.APPLIED,
                        at=applied))
        if later:
            s.add(StageMove(owner=owner, role_id=role.id, from_status=stages.APPLIED, to_status=later[0],
                            at=applied + timedelta(days=later[1])))
        await s.commit()
        return role.id


async def _mail(role_id, event="mail_offer", at=T0 + timedelta(days=9)):
    async with db.session_factory()() as s:
        s.add(TrailEvent(owner=OWNER, at=at, actor="app", who="app", event=event, sentence="x",
                         link_kind="opportunity", link_id=role_id))
        await s.commit()


async def _read(**args) -> dict:
    async with db.read_session_factory()() as s:
        return (await reading.read(s, OWNER, "packets.outcomes", args))["result"]


def _by_slug(result):
    return {r["role"].split(" at ")[0].removeprefix("Lead "): r for r in result["applications"]}


async def test_the_outcome_goes_offer_then_interview_then_rejected(js):
    await _app("o", status=stages.REJECTED, landed_interview=True, ended_reason=stages.RECEIVED_OFFER)
    await _app("i", status=stages.REJECTED, landed_interview=True)
    await _app("r", status=stages.REJECTED)
    rows = _by_slug(await _read())
    assert (rows["o"]["outcome"], rows["i"]["outcome"], rows["r"]["outcome"]) == ("offer", "interview", "rejected")


async def test_an_offer_comes_from_a_mail_line_with_no_stage_move(js):
    role_id = await _app("m")
    await _mail(role_id)
    assert _by_slug(await _read())["m"]["outcome"] == "offer"


async def test_a_role_still_applied_is_open_and_never_no_reply(js):
    await _app("a")
    await _app("g", status=stages.GONE_QUIET)
    await _app("n", status=stages.APPLIED, ended_reason=stages.NO_REPLY)
    rows = _by_slug(await _read())
    assert (rows["a"]["outcome"], rows["g"]["outcome"], rows["n"]["outcome"]) == ("open", "no_reply", "no_reply")
    [variant] = (await _read())["summary"]
    assert (variant["open"], variant["no_reply"], variant["sent"]) == (1, 2, 3)


async def test_unstamped_and_unlinked_applications_are_in_no_variant_and_counted(js):
    await _app("s")
    await _app("old", writer={})
    await _app("nofiles", writer={"app": "2.49.0", "files": {}})
    await _app("free", link=False)
    result = await _read()
    assert [v["sent"] for v in result["summary"]] == [1]
    assert (result["unstamped_applications"], result["unlinked_applications"]) == (2, 1)
    assert {r["role"].split(" at ")[0] for r in result["applications"]} == {"Lead s", "Lead old", "Lead nofiles"}


async def test_other_file_shas_make_another_variant_and_equal_ones_the_same(js):
    await _app("a", writer=_writer("a" * 40))
    await _app("b", writer=_writer("a" * 40, app="2.50.1"))
    await _app("c", writer=_writer("b" * 40), landed_interview=True)
    summary = (await _read())["summary"]
    assert sorted(v["sent"] for v in summary) == [1, 2]
    two = next(v for v in summary if v["sent"] == 2)
    assert two["app_versions"] == ["2.50.0", "2.50.1"] and two["files"] == {"instructions/jobsearch.composer": "a" * 12}
    assert next(v for v in summary if v["sent"] == 1)["interviews"] == 1


async def test_days_to_first_reply_comes_from_the_first_move_out_of_applied_or_the_offer_line(js):
    await _app("mv", later=(stages.REJECTED, 4))
    offer = await _app("of")
    await _mail(offer)
    await _app("none")
    rows = _by_slug(await _read())
    assert (rows["mv"]["days_to_first_reply"], rows["of"]["days_to_first_reply"],
            rows["none"]["days_to_first_reply"]) == (4.0, 9.0, None)
    row = rows["mv"]
    assert row["packet_version"] == 1 and row["app"] == "2.50.0" and row["models"] == {"Plan": "sonnet"}
    assert row["applied_at"].startswith("2026-11-01") and "via_mail" not in row


async def test_another_owners_applications_are_not_read(js):
    await _app("mine")
    await _app("theirs", owner="someone-else")
    assert [r["role"] for r in (await _read())["applications"]] == ["Lead mine at Firm mine"]


async def test_the_limit_keeps_the_newest_applications(js):
    await _app("old", applied=T0)
    await _app("new", applied=T0 + timedelta(days=5))
    assert [r["role"] for r in (await _read(limit=1))["applications"]] == ["Lead new at Firm new"]


def test_the_offer_line_name_is_the_one_the_mail_writes():
    from app.jobsearch.mail import act
    assert action.OFFER_EVENT == act.OFFER_EVENT


def test_the_action_is_a_read_and_listed():
    assert REGISTRY["packets.outcomes"].writes is False
    assert "packets.outcomes" in {a["name"] for a in runner.listing()["actions"]}
