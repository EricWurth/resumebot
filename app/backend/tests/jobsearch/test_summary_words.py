"""The night's summary, its tally and the skill lines read one answer to "whose fault" (`fetch/fault.py`, docs/PRD.md
28.5 and 29.4). A read left unread by the site's rest is a rest; one left unread because the job system's turn did not
come, the scan came first or the app's own record of a rest turned the request away is the night ending before the
read did, and never a rest. Each sentence is pinned once; the tally is `fault_tally` in the run's numbers. Fakes only,
made-up hosts, no network, no sleeps."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import fault, polite
from app.jobsearch.fetch.fault import Whose
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.missions import boards_night
from app.jobsearch.models import MissionRun
from app.jobsearch.postings import index as postings
from app.sites import records, skills, where
from tests.builders import WORKER, browser_world, hand_back, next_item
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through the fixture name)
from tests.jobsearch.test_browser_work import NOW, _role
from tests.jobsearch.test_log_sites import boards  # noqa: F401 (a fixture)
from tests.sites.test_broken_skills import _watched
from tests.sites.test_site_tools import _recipe, _use, _world, mcp_server, plan, start
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 10, 8, 5, 0, tzinfo=UTC)


class Raises:
    """A job system's reader that fails with the exception it was made with."""

    def __init__(self, make):
        self.make = make

    async def read(self, fetch, board):
        raise self.make()


def _fetch():
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def _night(monkeypatch, make, count: int = 2) -> dict:
    """One read of `count` boards of a system whose reader raises `make()`; returns what the read counted."""
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Raises(make)})
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    async with db.session_factory()() as session:
        for n in range(count):
            e = await employers.find_or_make(session, OWNER, f"Board {n}")
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": f"b{n}"}
        await session.flush()
        return await postings.refresh(session, OWNER, _fetch(), now=NIGHT)


@pytest.fixture
def tally():
    return fault.begin_tally()


@pytest.mark.parametrize("make", [
    lambda: polite.TurnLate("the job system's turn did not come (the read's time ran out)"),
    lambda: polite.ScanFirst("the scan is reading example: learning waits"),
    lambda: polite.HeldRest("jobs.example.test is resting: rested for a day"),
], ids=["TurnLate", "ScanFirst", "HeldRest"])
async def test_a_read_the_app_turned_away_is_the_night_ending_before_the_read_not_a_rest(js, monkeypatch, tally, make):
    """Old: a late lease, a scan that came first and a held record of a rest were each counted as a rest and printed as
    "Rested until the next off hours" (the 2026-12-01 summary). New: they are left unread and print as the night
    ending before the read did; nothing is counted as a rest (PRD 28.5)."""
    done = await _night(monkeypatch, make)
    assert (done["unread"], done["rested"], done["failed"]) == (2, 0, 0) and done["rests"] == []
    words = boards_night.summary_words(done, {}, None, None, None)
    assert "The night ended before the read did: 2 employer boards not read." in words
    assert "Rested until" not in words
    assert fault.tally_of(tally) == {"our_busy": 2}


async def test_a_rest_the_site_asked_for_is_a_rest_and_is_said_with_its_reason(js, monkeypatch, tally):
    why = "jobs.example.test asked for a slow-down again: rested for a day"
    done = await _night(monkeypatch, lambda: polite.Rested(why))
    assert (done["unread"], done["rested"]) == (2, 2)
    words = boards_night.summary_words(done, {}, None, None, None)
    assert f"Rested until the next off hours ({why}): 2 employer boards not read." in words
    assert "The night ended before the read did" not in words
    assert fault.tally_of(tally) == {"site_limited": 2}


async def test_a_board_the_site_refused_is_a_failure_in_the_tally_and_told_whose(js, monkeypatch, tally):
    done = await _night(monkeypatch, lambda: polite.Refused("jobs.example.test refused the page"), count=1)
    assert done["failed"] == 1 and [f["whose"] for f in done["faults"]] == ["site_refused"]
    assert fault.tally_of(tally) == {"site_refused": 1}


def test_the_runs_numbers_carry_the_tally(tally):
    tally.update({"site_limited": 1, "our_busy": 3})
    counts = boards_night._numbers_of({}, uuid.uuid4(), None)[3]
    assert counts["fault_tally"] == {"our_busy": 3, "site_limited": 1}


def test_a_page_that_asked_for_a_slow_down_is_not_said_to_have_blocked_the_browser():
    asked = {"items": [{"kind": "read", "result": "blocked", "domain": "board.example.test", "whose": "site_limited",
                        "note": "HTTP 429 too many requests"}]}
    refused = {"items": [{"kind": "read", "result": "blocked", "domain": "board.example.test", "whose": "site_refused",
                          "note": "a CAPTCHA"}]}
    assert browser_leases.summary_words(asked) == (
        "board.example.test asked the browser to slow down (HTTP 429 too many requests); it rests a while.")
    assert browser_leases.summary_words(refused) == (
        "board.example.test blocked the browser (a CAPTCHA); it rests a while.")


def test_the_browser_runs_tally_adds_one_for_a_fault_and_none_for_no_fault():
    held = browser_leases.tally(None, None)
    held = browser_leases.tally(held, Whose.SITE_LIMITED)
    held = browser_leases.tally(held, Whose.SITE_LIMITED)
    assert browser_leases.tally(held, Whose.OUR_LINE) == {"site_limited": 2, "our_line": 1}
    assert held == {"site_limited": 2}


@pytest.mark.usefixtures("made_up_boards")
@pytest.mark.parametrize(("note", "whose", "sentence"), [
    ("HTTP 429 too many requests", "site_limited", "asked the browser to slow down"),
    ("a Cloudflare bot check", "site_refused", "blocked the browser"),
    ("HTTP 503 service unavailable", "site_down", None),
])
async def test_a_hand_back_tells_whose_fault_the_page_was_on_the_run(
        js, the_queue_is_made_before_a_hand_out, note, whose, sentence):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    async with db.session_factory()() as session:
        run = (await session.scalars(select(MissionRun))).one()
    assert run.started["items"][-1]["whose"] == whose and run.started["fault_tally"] == {whose: 1}
    assert (sentence in run.summary) if sentence else ("blocked the browser" not in run.summary)


# --- the skill lines say whose ---------------------------------------------------------------------------------------


@pytest.fixture
def said(monkeypatch):
    lines: list[dict] = []
    monkeypatch.setattr(records, "say", lambda event, **fields: lines.append({"event": event, **fields}))
    return lines


async def test_a_skill_that_broke_is_retired_with_the_reads_whose_beside_the_exception_class(said):
    class Session:
        async def flush(self):
            pass

        async def get(self, model, key):
            return SimpleNamespace(url="https://careers.example.test/jobs")

    skill = SimpleNamespace(retired_at=None, site_id="s", version=3, recipe={"kind": "list"})
    await skills.retire_skill(Session(), skill, reason="broke", cause="AdapterError", whose="site_refused")
    [one] = said
    assert (one["event"], one["cause"], one["whose"]) == ("skill.retire", "AdapterError", "site_refused")


@pytest.mark.parametrize(("exc", "whose"), [
    (polite.Refused("the site said no"), "site_refused"),
    (polite.ScanFirst("the scan is reading: learning waits"), "our_busy"),
    (skills.SkillError("the answer was a 500", 500), "site_down"),
    (httpx.ReadTimeout("slow"), "site_down"),
])
async def test_a_skill_try_line_carries_whose_beside_the_exception_class(js, door, monkeypatch, said, exc, whose):
    _use(monkeypatch, _world())

    async def fails(*args, **kwargs):
        raise exc

    monkeypatch.setattr(skills, "run_recipe", fails)
    pid = await start()
    await plan(door, pid)
    held = (await mcp_server.task_next(door, pid))["task"]
    await mcp_server.skill_try(door, held["task_id"], _recipe())
    [line] = [one for one in said if one["event"] == "skill.try"]
    assert (line["cause"], line["whose"]) == (type(exc).__name__, whose)


async def test_the_retire_pass_hands_a_faults_whose_to_the_skill_line(js, boards, said):  # noqa: F811
    async with db.session_factory()() as session:
        world = await _watched(session, "Bravo")
        fault_told = {"employer_id": str(world["Bravo"].id), "employer": "Bravo", "kind": "shape",
                      "whose": "site_refused"}
        assert await where.retire_broken(session, OWNER, [fault_told]) == ["Bravo"]
    [one] = [line for line in said if line["event"] == "skill.retire"]
    assert (one["reason"], one["cause"], one["whose"]) == ("broke", "shape", "site_refused")
