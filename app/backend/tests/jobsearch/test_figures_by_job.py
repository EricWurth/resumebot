"""Figure `by_job` (docs/PRD.md path 50.5, G2): the day's cost row's functions block on the morning read. Door only.
Made-up rows, fixed days, no model calls."""

from datetime import date

from app import db
from app.jobsearch.figures import by_job
from app.jobsearch.models import CostNight
from app.jobsearch.owner_actions import runner
from tests.support import OWNER

DAY = date(2026, 11, 10)


def _block(usd=0.0, sessions=0.0, w=0.0, loads=0, kb_down=0.0, kb_up=0.0, units=None, unit=None) -> dict:
    return {"usd": usd, "sessions": sessions, "units": units, "unit": unit,
            "bandwidth": {"loads": loads, "kb_down": kb_down, "kb_up": kb_up}, "seconds": {"w": w}}


async def _store(**data) -> None:
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=1.0, sessions=1, data=data))
        await session.commit()


async def test_a_stored_cost_row_appears_under_measures_by_job_per_function(js):
    await _store(functions={
        "analysing": _block(usd=2.0, sessions=2.0, w=100.0, loads=0, kb_down=10.0, units=4, unit="role analysed"),
        "reading_sites": _block(w=300.0, loads=7, kb_down=2000.0, kb_up=50.0, units=3, unit="site read"),
    }, system={"ram_peak_mb": 900}, head={"jobs": 7})
    async with db.session_factory()() as session:
        got = (await runner.read(session, OWNER, "night.summary", {"night": DAY.isoformat()}))["result"]
    mine = got["measures"]["by_job"]
    assert mine["functions"]["analysing"] == {
        "usd": 2.0, "seconds": 100.0, "loads": 0, "bytes_kb": 10.0, "units": 4, "unit": "role analysed",
        "per_unit": {"usd": 0.5, "seconds": 25.0}}
    assert mine["system"] == {"ram_peak_mb": 900} and mine["head"] == {"jobs": 7} and mine["final"] is False


async def test_a_code_only_function_carries_no_dollars_only_time_loads_and_kilobytes(js):
    await _store(functions={"careers_looks": _block(w=60.0, loads=5, kb_down=400.0, kb_up=1.0)})
    async with db.session_factory()() as session:
        got = await by_job.section(session, OWNER, DAY, None, None)
    block = got.door["functions"]["careers_looks"]
    assert block["usd"] is None and block["per_unit"]["usd"] is None
    assert (block["seconds"], block["loads"], block["bytes_kb"]) == (60.0, 5, 401.0)


async def test_no_function_loses_its_seconds_in_the_door(js):
    blocks = {"other": _block(w=11.5), "queue_work": _block(w=88.5), "packets": _block(usd=1.0, sessions=1.0, w=50.0)}
    await _store(functions=blocks)
    async with db.session_factory()() as session:
        got = await by_job.section(session, OWNER, DAY, None, None)
    assert sum(f["seconds"] for f in got.door["functions"].values()) == sum(b["seconds"]["w"] for b in blocks.values())


async def test_a_day_with_no_cost_row_or_no_functions_says_nothing(js):
    async with db.session_factory()() as session:
        assert await by_job.section(session, OWNER, DAY, None, None) is None
    await _store(tunnel={"bytes": 1})
    async with db.session_factory()() as session:
        assert await by_job.section(session, OWNER, DAY, None, None) is None


async def test_the_final_flag_is_carried_once_the_row_is_the_days_last_word(js):
    await _store(functions={"mail": _block(w=3.0)}, final=True)
    async with db.session_factory()() as session:
        got = await by_job.section(session, OWNER, DAY, None, None)
    assert got.door["final"] is True
