"""The check before the night (the owner, 2026-11-29; `work/pre_night.py`): a quarter hour before the off hours begin,
the engine looks that the browser, the tunnel, the queue and the runners will start, once for a night, reads only. Fakes
only: no browser opens, and nothing connects but to this computer."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db, egress
from app.jobsearch import facts
from app.jobsearch.browser import camoufox
from app.jobsearch.models import BrowserItem
from app.jobsearch.profile import schema
from app.jobsearch.profile.schema import default_run_hours, grid_of
from app.jobsearch.work import pre_night, schedule_gate
from app.jobsearch.work.pre_night import Result
from app.models.work import Notification, TrailEvent
from app.settings import settings
from app.sites.models import Site
from tests.support import EVERY_HOUR, NO_SCREEN, OWNER, load_profile, save_settings

#: 00:50 UTC: the default off hours (01:00 to 07:00, the owner's zone, UTC here) begin in ten minutes.
SOON = datetime(2026, 11, 22, 0, 50, tzinfo=UTC)
NIGHT = "2026-11-22T01:00:00+00:00"
OK = Result("x")


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(pre_night, "_running", None)
    monkeypatch.setattr(settings, "wake_url", "")
    monkeypatch.setattr(settings, "egress_proxy", "")
    monkeypatch.setattr(settings, "egress_wanted", False)


async def _site() -> None:
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://jobs.example.test/", kind="job_board", created_at=SOON))
        await session.commit()


async def _profile(**parts) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **parts)
        await session.commit()
    await save_settings(OWNER, run_hours=default_run_hours())  # the grids a new install starts with, not every hour


def _fakes(monkeypatch, browser=OK, runners=OK):
    async def b() -> Result:
        return browser

    async def r() -> Result:
        return runners

    monkeypatch.setattr(pre_night, "browser_check", b)
    monkeypatch.setattr(pre_night, "runner_check", r)


async def _notes() -> list[Notification]:
    async with db.read_session_factory()() as reader:
        return list((await reader.scalars(select(Notification))).all())


async def _trail() -> list[TrailEvent]:
    async with db.read_session_factory()() as reader:
        return list((await reader.scalars(select(TrailEvent).where(TrailEvent.event == pre_night.EVENT))).all())


# --- when ---------------------------------------------------------------------------------------------------------


def test_the_check_is_due_only_in_the_quarter_hour_before_the_days_first_ticked_hour():
    s = schema.Settings()  # the reading missions tick 1 to 6 AM every day
    assert pre_night.night_key(s, SOON) == NIGHT
    assert pre_night.night_key(s, SOON.replace(minute=45)) == NIGHT
    assert pre_night.night_key(s, SOON.replace(minute=44)) is None, "more than a quarter hour off"
    assert pre_night.night_key(s, SOON.replace(hour=1, minute=0)) is None, "the hour has begun"
    assert pre_night.night_key(s, SOON.replace(hour=3)) is None, "inside a ticked hour"
    every_hour = schema.Settings(**EVERY_HOUR)
    assert pre_night.night_key(every_hour, SOON) is None, "every hour ticked: the day has no beginning to check before"


def test_it_goes_by_the_first_ticked_hour_of_each_day_and_never_by_a_later_block():
    two_blocks = schema.Settings(run_hours={m: grid_of([9, 10, 14]) for m in pre_night.READING})
    nine = datetime(2026, 11, 22, 8, 50, tzinfo=UTC)
    assert pre_night.night_key(two_blocks, nine) == "2026-11-22T09:00:00+00:00"
    assert pre_night.night_key(two_blocks, nine.replace(hour=13, minute=50)) is None, "the 14:00 block is a later one"
    nothing = schema.Settings(run_hours={m: grid_of([]) for m in pre_night.READING})
    assert pre_night.night_key(nothing, SOON) is None, "nothing ticked: no check"
    after_midnight = schema.Settings(run_hours={m: grid_of([0, 1]) for m in pre_night.READING})
    before_midnight = datetime(2026, 11, 21, 23, 50, tzinfo=UTC)
    assert pre_night.night_key(after_midnight, before_midnight) == "2026-11-22T00:00:00+00:00"


def test_the_follow_up_grid_counts_among_the_grids_the_check_goes_by():
    """Follow up joined the searching grids in 2.52.0: it reads the network through the tunnel and the page browser."""
    only_follow_up = {m: grid_of([]) for m in schema.RUN_MISSIONS}
    only_follow_up["followup"] = grid_of([9])
    s = schema.Settings(run_hours=only_follow_up)
    nine = datetime(2026, 11, 22, 8, 50, tzinfo=UTC)
    assert pre_night.night_key(s, nine) == "2026-11-22T09:00:00+00:00"


async def test_it_is_not_made_while_search_activity_is_paused(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch)
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER)
        await session.commit()
    assert await pre_night.due(OWNER, SOON) is None
    async with db.session_factory()() as session:
        await schedule_gate.resume(session, OWNER)
        await session.commit()
    assert await pre_night.due(OWNER, SOON) == NIGHT


async def test_it_starts_once_for_a_night_and_not_again_after_it_was_made(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch)
    assert await pre_night.due(OWNER, SOON) == NIGHT
    assert await pre_night.due(OWNER, SOON - timedelta(minutes=30)) is None
    assert await pre_night.start_if_due(OWNER, SOON) is True
    await pre_night._running
    assert await pre_night.start_if_due(OWNER, SOON + timedelta(minutes=1)) is False
    async with db.read_session_factory()() as reader:
        assert await facts.get(reader, OWNER, pre_night.FACT) == NIGHT


# --- the pieces: each failing one is reported ---------------------------------------------------------------------


async def test_a_page_browser_that_will_not_start_is_reported(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch, browser=Result("the page browser", "it did not start: no build"))
    results = await pre_night.check(OWNER)
    assert [(r.piece, r.problem) for r in results if r.problem] == [
        ("the page browser", "it did not start: no build")]


async def test_a_vpn_that_is_set_with_no_tunnel_up_is_reported(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch)
    await _save_settings(search_from="IS")
    results = await pre_night.check(OWNER)
    assert [r.piece for r in results if r.problem] == ["the VPN tunnel"]


async def _save_settings(**change) -> None:
    from app.jobsearch.profile import store as profile_store

    async with db.session_factory()() as session:
        current = (await profile_store.current(session, OWNER)).settings.model_dump(mode="json")
        await profile_store.save(session, OWNER, "settings", {**current, **change}, by="test")
        await session.commit()


async def test_a_proxy_that_accepts_a_connection_on_this_computer_passes_and_one_that_does_not_is_reported(
        js, monkeypatch):
    await _profile()
    await _save_settings(search_from="IS")
    s = (await _settings())
    seen: list[tuple[str, int]] = []
    answer = {"up": True}

    class Writer:
        def close(self) -> None: ...

        async def wait_closed(self) -> None: ...

    async def connect(host, port):
        seen.append((host, port))
        if not answer["up"]:
            raise ConnectionRefusedError
        return object(), Writer()

    monkeypatch.setattr(asyncio, "open_connection", connect)
    monkeypatch.setattr(settings, "egress_proxy", "http://127.0.0.1:18080")
    assert (await pre_night.tunnel_piece(s)).problem is None
    answer["up"] = False
    assert "does not answer on port 18080" in (await pre_night.tunnel_piece(s)).problem
    monkeypatch.setattr(settings, "egress_proxy", "http://203.0.113.9:18080")
    assert "not one on this computer" in (await pre_night.tunnel_piece(s)).problem
    assert seen == [("127.0.0.1", 18080), ("127.0.0.1", 18080)], "nothing but this computer was asked"


async def _settings():
    from app.jobsearch.profile import store as profile_store

    async with db.read_session_factory()() as reader:
        return (await profile_store.current(reader, OWNER)).settings


async def test_with_no_vpn_set_the_tunnel_is_not_looked_at(js):
    await _profile()
    result = await pre_night.tunnel_piece(await _settings())
    assert (result.problem, result.skipped) == (None, "no VPN is set")
    assert egress.wanted(await _settings()) is False


async def test_a_night_with_no_site_and_no_item_and_a_night_with_no_search_words_are_reported(js, monkeypatch):
    await _profile()
    _fakes(monkeypatch)
    assert [r.problem for r in await pre_night.check(OWNER) if r.problem] == [
        "no site is switched on to read and no browser item is waiting"]
    await _site()
    await _profile(criteria=NO_SCREEN)
    assert [r.problem for r in await pre_night.check(OWNER) if r.problem] == ["no search words are set"]


async def test_a_waiting_browser_item_counts_as_work(js, monkeypatch):
    await _profile()
    _fakes(monkeypatch)
    async with db.session_factory()() as session:
        session.add(BrowserItem(owner=OWNER, kind="scan", target="jobs.example.test", domain="example.test",
                                state="waiting", next_at=SOON, order_at=SOON))
        await session.commit()
    assert [r for r in await pre_night.check(OWNER) if r.problem] == []


async def test_a_runner_that_does_not_answer_its_health_address_is_reported_and_only_this_computer_is_asked(
        js, monkeypatch):
    monkeypatch.setattr(settings, "wake_url", "http://127.0.0.1:8651/wake")
    asked: list[str] = []

    class Client:
        def __init__(self, *args, **kwargs) -> None: ...

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None: ...

        async def get(self, url: str):
            asked.append(url)
            if url.endswith(":8653/health"):
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(pre_night.httpx, "AsyncClient", Client)
    result = await pre_night.runner_piece()
    assert result.problem == "session-3 did not answer"
    assert asked == [f"http://127.0.0.1:{8650 + n}/health" for n in range(1, 6)]


async def test_with_no_runner_address_the_runners_are_not_looked_at(js):
    result = await pre_night.runner_piece()
    assert (result.problem, result.skipped) == (None, "no runner address is set")


async def test_a_read_that_already_holds_the_browser_skips_the_launch(js, monkeypatch):
    class Held:
        driver = object()
        users = 0

    monkeypatch.setattr(camoufox, "shared", lambda: Held())
    started: list[str] = []
    monkeypatch.setattr(camoufox, "PageDriver", lambda *a, **k: started.append("made"))
    result = await pre_night.browser_piece()
    assert (result.problem, result.skipped) == (None, "a read already has it open")
    assert started == []


def _fake_driver(monkeypatch, tmp_path, *, fails: Exception | None = None) -> list[str]:
    class Idle:
        driver = None
        users = 0

    steps: list[str] = []

    class Driver:
        def __init__(self, profile) -> None:
            steps.append(f"made on {profile.name}")

        async def start(self) -> None:
            steps.append("start")
            if fails is not None:
                raise fails

        async def stop(self, why: str = "") -> None:
            steps.append("stop")

    monkeypatch.setattr(camoufox, "shared", lambda: Idle())
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(camoufox, "profile_dir", lambda: tmp_path / camoufox.PROFILE_FOLDER)
    monkeypatch.setattr(camoufox, "PageDriver", Driver)
    return steps


async def test_the_browser_is_started_on_its_own_profile_and_closed_with_no_page_loaded(js, monkeypatch, tmp_path):
    steps = _fake_driver(monkeypatch, tmp_path)
    result = await pre_night.browser_piece()
    assert result.problem is None
    assert steps == ["made on page-profile", "start", "stop"]


async def test_a_browser_that_does_not_start_is_reported_and_a_profile_held_by_another_program_is_skipped(
        js, monkeypatch, tmp_path):
    _fake_driver(monkeypatch, tmp_path, fails=RuntimeError("no build"))
    assert (await pre_night.browser_piece()).problem == "it did not start: no build"
    _fake_driver(monkeypatch, tmp_path, fails=camoufox.ProfileHeld("held"))
    held = await pre_night.browser_piece()
    assert (held.problem, held.skipped) == (None, "another program has its profile open")
    monkeypatch.setattr(camoufox, "installed", lambda: False)
    assert "not installed" in (await pre_night.browser_piece()).problem


# --- the result ---------------------------------------------------------------------------------------------------


async def test_a_check_that_passes_is_logged_in_activity_and_sends_no_notification(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch)
    assert await pre_night.run(OWNER, NIGHT) is True
    assert await _notes() == []
    (line,) = await _trail()
    assert "every piece ready" in line.sentence
    assert line.mark == "neutral"


async def test_a_check_that_fails_tells_the_owner_once_in_plain_words_and_marks_the_night(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch, browser=Result("the page browser", "it did not start: no build"),
           runners=Result("the session runners", "session-2 did not answer"))
    assert await pre_night.run(OWNER, NIGHT) is False
    (note,) = await _notes()
    assert note.kind == "pre_night_failed" and note.level == "attention"
    assert note.title == "Tonight's read may not start: the page browser, the session runners"
    assert note.body == "the page browser: it did not start: no build; the session runners: session-2 did not answer"
    (line,) = await _trail()
    assert line.mark == "attention"
    assert await pre_night.run(OWNER, NIGHT) is False
    assert len(await _notes()) == 1, "told once for a night"
    async with db.read_session_factory()() as reader:
        assert await facts.get(reader, OWNER, pre_night.FACT) == NIGHT


async def test_a_piece_that_raises_is_a_failed_piece_and_the_check_goes_on(js, monkeypatch):
    await _profile()
    await _site()
    _fakes(monkeypatch)

    async def boom() -> Result:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(pre_night, "browser_check", boom)
    results = await pre_night.check(OWNER)
    assert [(r.piece, r.problem) for r in results if r.problem] == [
        ("the page browser", "the look at it failed: RuntimeError")]
    assert len(results) == 4
