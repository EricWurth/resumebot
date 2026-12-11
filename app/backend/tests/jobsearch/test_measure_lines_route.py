"""`GET /api/v1/measures/{screen}`: the one read the owner's screens use for their measure lines (docs/PRD.md 50.5).
It is the page's route, answers on a reader, takes no writer's turn and writes nothing. Everything here is made up."""

from httpx import ASGITransport, AsyncClient

from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import OWNER


async def _get(path: str, monkeypatch):
    from app.jobsearch import page
    from app.settings import settings

    monkeypatch.setattr(settings, "owner", OWNER)
    async with AsyncClient(transport=ASGITransport(app=page.app), base_url="http://test") as client:
        return await client.get(path)


async def test_cost_on_an_install_with_no_figures_is_every_part_null(js, monkeypatch):
    got = await _get("/api/v1/measures/cost", monkeypatch)
    body = got.json()
    assert got.status_code == 200
    assert body["screen"] == "cost" and body["day"]
    assert {k: body[k] for k in ("jobs", "sessions", "yield")} == {"jobs": None, "sessions": None, "yield": None}


async def test_an_unknown_screen_is_404(js, monkeypatch):
    assert (await _get("/api/v1/measures/nowhere", monkeypatch)).status_code == 404


async def test_every_screen_answers_with_its_name_and_a_day(js, monkeypatch):
    from app.jobsearch.figures import lines

    for screen in lines.SCREENS:
        body = (await _get(f"/api/v1/measures/{screen}", monkeypatch)).json()
        assert body["screen"] == screen and body["day"]


async def test_the_read_takes_no_writer_turn(js, monkeypatch):
    with turns_recorded() as turns:
        got = await _get("/api/v1/measures/launch", monkeypatch)
    assert got.status_code == 200
    assert turns.waits == [] and turns.ends == []


def test_the_router_is_in_the_page_list_only():
    from app.jobsearch import engine, page

    spec = "app.jobsearch.routes.measure_lines:router"
    assert page.ROUTERS.count(spec) == 1 and spec not in engine.ROUTERS


async def test_a_part_null_today_falls_back_to_the_last_finished_night(js, monkeypatch):
    from datetime import date, timedelta

    from app.jobsearch.figures import lines
    from app.jobsearch.pool import cost_report
    from app.jobsearch.work import hours

    monkeypatch.setattr(cost_report, "last_finished_night", lambda s: hours.day_of() - timedelta(days=1))
    seen: list[date] = []

    async def builder(session, owner, day, start, end) -> dict:
        seen.append(day)
        return {"jobs": None if len(seen) == 1 else [{"key": "k"}]}

    monkeypatch.setitem(lines.SCREENS, "cost", builder)
    body = (await _get("/api/v1/measures/cost", monkeypatch)).json()
    assert len(seen) == 2 and seen[0] != seen[1]
    assert body["jobs"] == [{"key": "k"}]


async def test_no_screen_measure_carries_the_outside_programs_list(js):
    """R-ARC-14: the five largest programs outside the app are for the log and `night.summary` only; no screen's
    measure line may carry them, whatever the day's cost row holds."""
    import json

    from app import db
    from app.jobsearch.figures import lines
    from app.jobsearch.models import CostNight
    from app.jobsearch.pool import cost_report
    from app.jobsearch.work import hours

    marker = "outside-list-marker-7731"
    day = hours.day_of()
    functions = {"read": {"seconds": {"w": 600.0}, "usd": 1.5, "sessions": 1, "units": 3, "unit": "role",
                          "bandwidth": {"loads": 2, "kb_down": 10.0, "kb_up": 1.0}}}
    async with db.session_factory()() as session:
        session.add(CostNight(owner=OWNER, night=day, total_usd=1.5, sessions=1,
                              data={"functions": functions, "system": {"outside_top5": marker, "ram_peak_mb": 900.0},
                                    "final": True}))
        await session.commit()
        start, end = cost_report.window(day)
        for screen, build in lines.SCREENS.items():
            got = await build(session, OWNER, day, start, end)
            assert marker not in json.dumps(got, default=str), f"the {screen} screen's measure carries the list"
