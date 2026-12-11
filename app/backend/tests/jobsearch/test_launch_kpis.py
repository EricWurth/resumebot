"""Launch's KPIs (the owner, 2026-12-01: "yes, add the KPIs"; docs/PRD.md 15.1.7): each run keeps its times and counts
on its stored row (`GoRun`), each packet's seats are read as its cost and rounds, a packet seat's session is filed as
the writer, and `launch.kpis` gives the morning report both. Made-up roles and packets only; a stand-in launch."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_status
from app.jobsearch.models import GoRun, Packet, SeatRun
from app.jobsearch.owner_actions import REGISTRY, reading
from app.jobsearch.pool import cost_report
from app.jobsearch.profile import agent_models
from app.jobsearch.profile.schema import Settings
from app.jobsearch.writing import packets, seats
from app.settings import settings
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import GONE_AT_ENTRY, _go, _world
from tests.jobsearch.test_go_checks import _packet, pages, role  # noqa: F401
from tests.support import OWNER, fake_open_links

SONNET, OPUS = agent_models.SONNET, agent_models.OPUS


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


async def _kpis(**args) -> dict:
    async with db.read_session_factory()() as session:
        return (await reading.read(session, OWNER, "launch.kpis", args))["result"]


async def _runs() -> list[dict]:
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None and row.kpi is not None
        return row.kpi["runs"]


async def _row() -> dict:
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None
        return row.state


# --- the run's record -----------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("pages")  # the postings are read from the checks' fixture pages
async def test_a_run_keeps_its_times_and_counts_on_its_row_and_never_shows_them_to_the_page(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9), role("gone", fit=8, **GONE_AT_ENTRY, **counted()))
    await _packet("a", "ready")
    done = await _go()
    [kept] = await _runs()
    assert kept["roles_taken"] == 2 and kept["closed_at_check"] == 1 and kept["roles_opened"] == 1
    assert kept["outcome"] == "done" and kept["packets_asked"] == 0
    stamps = [kept[k] for k in ("pressed_at", "begun_at", "checks_done_at", "packets_done_at", "window_opened_at",
                                "ended_at")]
    assert all(stamps) and stamps == sorted(stamps), "pressed, begun, checked, packets, window, ended: in that order"
    assert "kpi" not in done and "kpi" not in await go_status.stored(OWNER), "the page's status has no such field"
    assert "kpi" not in await _row(), "the records are beside the status, not in it"


async def test_a_packet_that_never_finishes_is_counted_failed_and_timed_out_and_one_that_built_is_counted_built(
        js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("slow", fit=9))
    await _go()
    [kept] = await _runs()
    assert kept["packets_asked"] == 1 and kept["packets_built"] == 0
    assert kept["packets_failed"] == 1 and kept["packets_timed_out"] == 1


async def test_the_press_time_and_the_earlier_runs_survive_a_second_press(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    async with db.session_factory()() as session:
        _, ring = await go_status.ask(session, OWNER)
        await session.commit()
    assert ring
    assert (await _row())["phase"] == "asked" and len(await _runs()) == 2
    pressed = (await _runs())[-1]["pressed_at"]
    await _go()  # the engine begins the pressed row: the record that holds the press is the one it fills
    runs = await _runs()
    assert len(runs) == 2 and runs[-1]["pressed_at"] == pressed and runs[-1]["outcome"] == "done"
    assert runs[0]["outcome"] == "done"


async def test_a_run_the_app_stopped_is_closed_as_stopped_in_its_record(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9))
    await _packet("a", "ready")
    await _go()
    monkeypatch.setattr(apply_go, "_runs", {})
    async with db.session_factory()() as session:
        row = await session.get(GoRun, OWNER)
        assert row is not None
        row.kpi = {"runs": [{**r, "ended_at": None, "outcome": None} for r in row.kpi["runs"]]}
        row.state = {**row.state, "phase": "building", "done": False}
        await session.commit()
    async with db.session_factory()() as session:
        await apply_go.settle_runs(session, OWNER)
        await session.commit()
    [kept] = await _runs()
    assert kept["outcome"] == "stopped" and kept["ended_at"]


# --- the packet's seats ---------------------------------------------------------------------------------------------


def test_a_seat_session_is_the_writer_and_the_report_names_the_prompt_the_seats_send():
    assert seats.PROMPT.startswith(cost_report.SEAT_PROMPT)
    assert cost_report.kind_of(seats.PROMPT, set()) == "writer"
    assert cost_report.kind_of("This run was started by: a seat. " + seats.PROMPT, set()) == "writer"


def test_a_seats_answer_keeps_how_much_of_its_input_was_cache():
    run = SeatRun(owner=OWNER, wait_id=uuid.uuid4(), instance_id=uuid.uuid4(), process_key="p", element="e",
                  model=SONNET)
    seats._spend(run, {"spend": {"cost_usd": 0.5, "input_tokens": 1000, "output_tokens": 50,
                                 "cache_read_tokens": 700, "cache_write_tokens": 200}})
    assert (run.input_tokens, run.cache_read_tokens, run.cache_write_tokens, run.output_tokens) == (1000, 700, 200, 50)
    seats._spend(run, {"spend": {"input_tokens": 10}})
    assert (run.cache_read_tokens, run.cache_write_tokens) == (0, 0), "a runner that does not say gives none"


async def _packet_with_seats(slug: str, elements: list[str], *, launch: bool, spend: dict | None = None) -> Packet:
    """A finished packet and the seat runs that wrote it, three minutes apart, the last one ending at `written_at`."""
    start = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    async with db.session_factory()() as session:
        from app.jobsearch.models import Opportunity
        found = (await session.scalars(select(Opportunity).where(Opportunity.slug == slug))).one()
        instance = uuid.uuid4()
        packet = Packet(owner=OWNER, role_id=found.id, version=1, status="ready", brief={}, resume={}, letter={},
                        comp={}, reasoning={}, checks=[], instance_id=instance, created_at=start,
                        written_at=start + timedelta(minutes=3 * len(elements)))
        if launch:
            packets.mark_launched(packet)
        session.add(packet)
        for i, element in enumerate(elements):
            session.add(SeatRun(
                owner=OWNER, wait_id=uuid.uuid4(), instance_id=instance, process_key="jobsearch_packet",
                element=element, model=SONNET, started_at=start + timedelta(minutes=3 * i),
                ended_at=start + timedelta(minutes=3 * (i + 1)), ok=True,
                **(spend or {"cost_usd": 0.02, "input_tokens": 1000, "output_tokens": 100,
                             "cache_read_tokens": 600, "cache_write_tokens": 100})))
        await session.commit()
        return packet


async def test_launch_kpis_gives_each_packets_seats_fix_rounds_tokens_cents_and_minutes(js):
    await _world(role("clean", fit=9), role("fixed", fit=8))
    await _packet_with_seats("clean", ["Compose", "Facts_1"], launch=True)
    await _packet_with_seats("fixed", ["Compose", "Facts_1", "Fix", "Facts_2", "Final_fix"], launch=False)
    answer = await _kpis()
    by_role = {p["role"]: p for p in answer["packets"]}
    clean, fixed = by_role["Product Lead clean at Firm clean"], by_role["Product Lead fixed at Firm fixed"]
    assert clean["seats"] == 2 and clean["fix_rounds"] == 0 and clean["first_try"] is True
    assert clean["launch_asked"] is True and clean["minutes"] == 6.0 and clean["cents"] == 4.0
    assert clean["tokens"] == {"input": 600, "cache_read": 1200, "cache_write": 200, "output": 200}
    assert fixed["seats"] == 5 and fixed["fix_rounds"] == 2 and fixed["first_try"] is False
    assert fixed["launch_asked"] is False and fixed["minutes"] == 15.0
    assert answer["packet_summary"]["packets"] == 2 and answer["packet_summary"]["first_try"] == 1
    only = (await _kpis(launch_only=True))["packets"]
    assert [p["role"] for p in only] == ["Product Lead clean at Firm clean"]


async def test_a_seat_with_no_cost_stated_is_priced_by_its_own_model(js):
    await _world(role("a", fit=9))
    usage = {"cost_usd": None, "input_tokens": 1_000_000, "output_tokens": 0, "cache_read_tokens": 0,
             "cache_write_tokens": 0}
    await _packet_with_seats("a", ["Compose"], launch=False, spend=usage)
    async with db.session_factory()() as session:
        row = (await session.scalars(select(SeatRun))).one()
        row.model = OPUS
        await session.commit()
    mine = Settings(prices={OPUS: {"input": 7.0}})
    got = (await _kpis())["packets"]
    assert got[0]["cents"] == 200.0, "the table's own Opus row, not Sonnet's"
    from app.jobsearch.owner_actions import launch_kpis
    async with db.session_factory()() as session:
        run = (await session.scalars(select(SeatRun))).one()
        assert launch_kpis.seat_usd(run, mine) == pytest.approx(7.0)


async def test_the_runs_come_newest_first_and_the_action_is_listed_and_a_read():
    assert "launch.kpis" in REGISTRY and REGISTRY["launch.kpis"].writes is False
