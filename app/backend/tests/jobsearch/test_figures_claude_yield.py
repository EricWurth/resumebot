"""Figure `claude_yield` (docs/PRD.md path 50.5, G12): what each kind of Claude session cost per unit it handed on, and
the parser's jobs by mode. Door only. Fakes only: the test database, made-up rows."""

from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch import figures
from app.jobsearch.figures import claude_yield
from app.jobsearch.models import CostNight, ParseJob
from app.jobsearch.work import hours
from tests.support import OWNER

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
DAY = hours.day_of(NOW)
START, END = hours.day_start(DAY), hours.day_end(DAY)
INSIDE = START + timedelta(hours=3)


async def _store(**data) -> None:
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=DAY, total_usd=1.0, sessions=1, data=data))
        await session.commit()


async def _figure():
    async with db.session_factory()() as session:
        return await claude_yield.section(session, OWNER, DAY, START, END)


def _job(kind: str, state: str, at: datetime = INSIDE) -> ParseJob:
    return ParseJob(owner=OWNER, kind=kind, state=state, text="", created_at=at, finished_at=at)


async def test_a_day_with_no_cost_row_and_no_parse_job_says_nothing(js):
    assert await _figure() is None


async def test_each_kind_with_a_unit_shows_its_dollars_per_unit(js):
    await _store(kinds={
        "rank": {"usd": 0.6, "units": 30, "unit": "role ranked", "per_unit_usd": 0.02},
        "mail": {"usd": 0.3, "units": 0, "unit": "message read", "per_unit_usd": None},
        "other": {"usd": 0.1},
    })
    got = await _figure()
    by = got.door["by_kind"]
    assert by["rank"] == {"usd": 0.6, "units": 30, "unit": "role ranked", "usd_per_unit": 0.02}
    assert by["mail"]["usd_per_unit"] is None and by["mail"]["units"] == 0  # dollars with no unit: no invented figure
    assert by["other"] == {"usd": 0.1, "units": None, "unit": None, "usd_per_unit": None}


async def test_the_parsers_jobs_are_counted_by_mode_inside_the_day(js):
    async with db.session_factory()() as session:
        session.add_all([
            _job("rank", "done"), _job("rank", "done"), _job("rank", "failed"), _job("resume", "done"),
            _job("rank", "done", START - timedelta(days=1)),  # yesterday's
        ])
        await session.commit()
    got = await _figure()
    assert got.door["parser_modes"] == {"rank": {"jobs": 3, "done": 2, "failed": 1},
                                        "resume": {"jobs": 1, "done": 1, "failed": 0}}
    assert "by_kind" not in got.door or got.door["by_kind"] == {}


async def test_the_figure_is_registered_and_has_no_screen_part(js):
    await _store(kinds={"coach": {"usd": 0.5, "units": 2, "unit": "gap coached", "per_unit_usd": 0.25}})
    async with db.session_factory()() as session:
        door = await figures.door(session, OWNER, DAY, START, END)
    assert door["claude_yield"]["by_kind"]["coach"]["usd_per_unit"] == 0.25
