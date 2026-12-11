"""The progress GET of a job (Check my roles, and Fill from a posting with Import your resume) only reads (the owner,
2026-11-10: the page program runs no work, and reading must not lock everything): `GET /profile/check/{id}` and
`GET /profile/parse/{id}` ask for no writer's turn and change no row, and a job that took too long is still told failed
at once, in the words the engine's pass fails it with. Made-up jobs, one pinned clock, each test run for both kinds."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app import db
from app.jobsearch.jobs import check as role_check
from app.jobsearch.jobs import parse as role_parse
from app.jobsearch.main import app
from app.jobsearch.models import CheckJob, ParseJob
from app.settings import settings
from tests.support import OWNER, clock_at

NOW = datetime(2026, 11, 3, 15, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class Kind:
    module: object
    model: type
    url: str
    working: str  # the state a taken job is in
    done_row: dict  # what a finished job of the kind holds
    # (age, taken_ago, touched_ago) of the rows the too-long test makes: a young one that still waits, one taken in
    # time, one never taken for six minutes, and one taken but too slow (a check: silent too long since its last answer)
    young: tuple
    quick: tuple
    untaken: tuple
    slow: tuple

    def make(self, state="waiting", *, age=timedelta(0), taken_ago=None, touched_ago=None, **more):
        taken_at = None if taken_ago is None else NOW - taken_ago
        if self.model is CheckJob:
            touched_at = None if touched_ago is None else NOW - touched_ago
            return CheckJob(owner=OWNER, scope="pursued", state=state, created_at=NOW - age, taken_at=taken_at,
                            touched_at=touched_at,
                            items=[{"ref": "r1", "title": "Title 1", "company": "Fabrikam"}], answers={},
                            meta={"total": 1}, **more)
        return ParseJob(owner=OWNER, text="The posting, as it was pasted. " * 4, state=state, created_at=NOW - age,
                        taken_at=taken_at, **more)

    def failed(self, job_id: str, error: str) -> dict:
        if self.model is CheckJob:
            return {"id": job_id, "scope": "pursued", "state": "failed", "step": "Stopped", "error": error}
        return {"id": job_id, "state": "failed", "step": "Stopped", "role_id": None, "error": error}


CHECK = Kind(role_check, CheckJob, "/api/v1/profile/check", "working", {"result": {"scope": "pursued", "checked": 0}},
             young=(4 * MINUTE, None, None), quick=(20 * MINUTE, 9 * MINUTE, 4 * MINUTE),
             untaken=(6 * MINUTE, None, None), slow=(20 * MINUTE, 9 * MINUTE, 6 * MINUTE))
PARSE = Kind(role_parse, ParseJob, "/api/v1/profile/parse", "reading", {"fields": {"name": "Operations manager"}},
             young=(4 * MINUTE, None, None), quick=(10 * MINUTE, 2 * MINUTE, None),
             untaken=(6 * MINUTE, None, None), slow=(10 * MINUTE, 4 * MINUTE, None))


@pytest.fixture(params=[CHECK, PARSE], ids=["check", "parse"])
def kind(request):
    return request.param


@pytest.fixture
async def client(js, monkeypatch, kind):
    monkeypatch.setattr(settings, "owner", OWNER)
    monkeypatch.setattr(kind.module, "datetime", clock_at(NOW))  # the read's clock: the rows below are made by it
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def turns():
    """The writer's turns asked for while a test runs (the seconds each waited)."""
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    yield asked
    db.turn_watchers.remove(asked.append)


async def _job(spec: Kind, state="waiting", *, age=timedelta(0), **more) -> str:
    job = spec.make(state, age=age, **more)
    async with db.session_factory()() as session:
        session.add(job)
        await session.commit()
    return str(job.id)


async def _state(kind: Kind, job_id: str):
    async with db.session_factory()() as session:
        row = await session.get(kind.model, uuid.UUID(job_id))
        return None if row is None else (row.state, row.error, row.finished_at)


async def test_reading_a_job_asks_for_no_turn_and_changes_no_row(client, turns, kind):
    late = await _job(kind, age=6 * MINUTE)
    old = await _job(kind, "done", age=25 * HOUR, **kind.done_row)
    turns.clear()
    answers = [await client.get(f"{kind.url}/{key}") for key in (late, old, "not-an-id")]
    assert turns == [], "the read is on a reader: it waits for no save"
    assert [a.status_code for a in answers] == [200, 404, 404]
    assert await _state(kind, late) == ("waiting", None, None), "told failed by the read, saved by the engine's pass"
    assert await _state(kind, old) == ("done", None, None), "gone for the page, dropped by the engine's hour"


async def test_a_job_that_took_too_long_is_told_failed_in_the_words_the_engine_fails_it_with(client, kind):
    def row(spec, state="waiting"):
        age, taken_ago, touched_ago = spec
        return _job(kind, state, age=age, taken_ago=taken_ago, touched_ago=touched_ago)

    young = await row(kind.young)
    quick = await row(kind.quick, kind.working)
    untaken = await row(kind.untaken)
    slow = await row(kind.slow, kind.working)
    told = {key: (await client.get(f"{kind.url}/{key}")).json() for key in (young, quick, untaken, slow)}
    assert told[young]["state"] == "waiting" and told[quick]["state"] == kind.working
    assert told[untaken] == kind.failed(untaken, kind.module.NOT_TAKEN)
    assert told[slow] == kind.failed(slow, kind.module.NOT_FINISHED)
    async with db.session_factory()() as session:  # the engine's minute tick, at the same moment
        await kind.module.expire(session, OWNER, NOW, drop_old=False)
        await session.commit()
    assert (await _state(kind, untaken))[:2] == ("failed", kind.module.NOT_TAKEN)
    after = {key: (await client.get(f"{kind.url}/{key}")).json() for key in told}
    assert after == told, "the page saw no change when the engine's pass saved what the read had told"


@pytest.mark.parametrize("kind", [PARSE], indirect=True, ids=["parse"])
async def test_a_background_job_waits_however_long_and_a_recipe_has_its_fifteen_minutes(client, kind):
    patient = await _job(kind, age=3 * HOUR, kind="profile")
    fixing = await _job(kind, "reading", age=20 * MINUTE, taken_ago=14 * MINUTE, kind="recipe")
    given_up = await _job(kind, "reading", age=20 * MINUTE, taken_ago=16 * MINUTE, kind="recipe")
    told = {key: (await client.get(f"{kind.url}/{key}")).json() for key in (patient, fixing, given_up)}
    assert told[patient]["state"] == "waiting", "nobody is at the screen for it: it is never told failed for waiting"
    assert told[fixing]["state"] == "reading"
    assert told[given_up] == kind.failed(given_up, kind.module.NOT_FINISHED)
