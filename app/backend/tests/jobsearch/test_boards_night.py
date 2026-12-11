"""Reading the employers' boards before the search (docs/PRD.md 28.10, 28.11 and 30.1): a code-only mission that peak
hours never hold reads the boards and filters the new postings; the search's title pass checks every posting's title
against the role tabs and a reader reads what a tab said yes to; each read candidate becomes a role linked to its
posting, with the posting's text. Adapters are stand-ins; no network. Synthetic data only."""

import asyncio
import dataclasses
import time
import types
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from process_engine.errors import ActionError, NotWaiting
from process_engine.models import CANCELLED, COMPLETED, FAILED, WAITING, ProcInstance
from sqlalchemy import func, select, update

from app import db
from app.errors import Busy
from app.jobsearch import actions, adapters, process
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import signals
from app.jobsearch.fetch import groups, polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.missions import boards_night, busy, record
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Employer, JobPosting, Mission, MissionRun, Opportunity, RawPosting, StageMove
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.postings import index as postings
from app.jobsearch.profile import schema as profile_schema
from app.settings import settings
from app.sites import where
from tests.employer_builders import make_employer, make_role
from tests.jobsearch.text_layers import raw_text_of, role_text
from tests.night._clock import virtual
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, gate_says, load_profile, save_settings


@dataclass
class Listing:
    postings: list[dict]
    truncated: bool = False
    note: str | None = None


@dataclass
class Board:
    postings: list[dict] = field(default_factory=list)

    async def read(self, fetch, board):
        return Listing(self.postings)

    async def detail(self, fetch, board, posting):
        return {"text": _whole(posting["title"])}


#: The night's downloads line (docs/PRD.md 28.8c) the read's summary ends with when the fake board answered twice
#: (a robots.txt and the list); the fakes' answers have no wire to count, so their bytes are the decoded ones: none.
ASKED = "Downloaded tonight: 2 plain requests, 0 bytes (as sent over the wire, compressed)."


def _words(*args, **kwargs):
    """The night's account."""
    return boards_night.summary_words(*args, **kwargs)


def _posting(ext_id, title, **more):
    return {"ext_id": ext_id, "title": title, "location": "Remote", "work_mode": "remote", "comp": None,
            "comp_min": None, "comp_max": None, "posted": None, "url": f"https://jobs.example.test/{ext_id}",
            "apply_url": None, "text": None, "department": None, **more}


@pytest.fixture
def board(monkeypatch):
    monkeypatch.setattr(polite, "make", _fetch)  # every step reads through a mock: no network
    fake = Board([_posting("1", "Director, Data Governance"), _posting("2", "Payroll Specialist"),
                  _posting("3", "Data Governance Lead", location="Greater Gotham", work_mode="onsite")])
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: fake})
    return fake


def _fetch():
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def _setup():
    async with db.session_factory()() as session:
        await load_profile(session, OWNER,
                           criteria={**PROFILE["criteria"], **NO_SCREEN, "search_plan": ["manager"]})
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        fab.ats, fab.board = EXAMPLE_SYSTEM, {"slug": "fabrikam"}
        fab.board_url, fab.check_directly = "https://boards.example.test/fabrikam", True  # watched: its site is on
        await where.seed_employer_sites(session, OWNER)
        await session.commit()



FILLER = " The role leads the work, sets priorities, manages the team and reports to the executive team." * 4


def _whole(title: str) -> str:
    """A whole posting's text: long enough not to be taken for a list's snippet (`cleansed.MIN_TEXT`)."""
    return f"The whole posting for {title}." + FILLER


async def test_the_read_fills_the_index_filters_it_and_reads_the_candidates_text(js, board):
    await _setup()
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done" and len(counts["instances"]) == 1, "the read runs as its playbook"
    assert (counts["seen"], counts["new"], counts["candidates"], counts["details"]) == (3, 3, 2, 2)
    assert counts["filtered_out"] == {gate_says()["location"]: 1}
    assert counts["routes"] == {"roles": 2}, "every posting that passes the gates goes on to become a role"
    entry = MissionRun(started={"reading": False, **counts}, outcome="done")
    stopped = missions.run_view(entry, missions.READ)["stopped"]
    assert stopped is None, "the filter's counts are not the run's stop reason"
    assert summary == (
        "Read 1 employer board: 3 new postings.\n2 kept.\n"
        f"Stopped:\n1 {gate_says()['location']}\n{ASKED}")
    async with db.session_factory()() as session:
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        texts = {p.ext_id: await raw_text_of(session, p) for p in rows.values()}  # old: the column; new: the raw rows'
    assert texts["1"] == _whole("Director, Data Governance") and rows["1"].filtered_by is None
    assert rows["2"].route == "roles" and rows["3"].filtered_by == gate_says()["location"]




async def test_every_posting_the_read_lets_through_becomes_a_linked_role_with_the_postings_text(js, board):
    await _setup()
    await boards_night.read_boards(OWNER, details_per_night=10)
    async with db.session_factory()() as session:
        assert await role_from_posting.make_roles(session, OWNER) == 2
        await session.commit()
    async with db.session_factory()() as session:
        roles = {r.title: r for r in (await session.scalars(select(Opportunity))).all()}
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
    assert set(roles) == {"Director, Data Governance", "Payroll Specialist"}, "the stopped posting is no role"
    role = roles["Director, Data Governance"]
    assert rows["1"].opportunity_id == role.id, "the posting knows the role it became"
    # the made-up text is not a whole posting by `whole.why_not`, so its copy is partial: the role holds the text as its
    # own description, as it always did (a role names a posting only for a whole copy: docs/PRD.md 58)
    assert role.text_posting_id is None
    assert await role_text(role.id) == _whole("Director, Data Governance"), "the role has the posting's text"
    assert rows["3"].opportunity_id is None and rows["3"].filtered_by == gate_says()["location"]


async def test_peak_hours_never_hold_the_read_and_a_read_that_never_ends_is_closed(js, monkeypatch):
    started: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: started.append(a))
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        monkeypatch.setattr(missions.night, "in_peak", lambda *a, **k: True)
        monkeypatch.setattr(missions, "due", _due_only(read.id))
        await missions.schedule_pass(session, OWNER)
        await session.commit()  # the read starts once its run is saved
        entry = await session.scalar(select(MissionRun).where(MissionRun.mission_id == read.id))
        assert entry is not None and entry.outcome == "running" and len(started) == 1, "peak hours don't hold it"
        monkeypatch.setattr(boards_night, "read_ends", lambda s, at=None: at + timedelta(hours=6))
        entry.started_at = datetime.now(UTC) - timedelta(hours=6, minutes=1)
        await missions.refresh(session, entry)
        assert entry.outcome == "running", "past the night's end the read is given a while to end itself, cleanly"
        entry.started_at = datetime.now(UTC) - timedelta(
            hours=6, minutes=profile_schema.BOARD_READ_GRACE_MINUTES + 1)
        await missions.refresh(session, entry)
        assert entry.outcome == "failed" and "never finished" in entry.summary


def _due_only(mission_id):
    async def due(session, mission, now=None):
        return mission.id == mission_id
    return due


async def test_run_now_reads_the_boards_in_peak_hours(js, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.jobsearch.main import app
    from app.settings import settings

    monkeypatch.setattr(missions.night, "blackout", lambda *a, **k: "Claude's peak hours: no Claude work until 2 PM.")
    async with db.session_factory()() as session:
        await load_profile(session, settings.owner)
        await missions.ensure(session, settings.owner)
        mine = {m.key: m for m in (await session.scalars(select(Mission).where(Mission.owner == settings.owner))).all()}
        read, scout = mine[missions.READ], mine[missions.SCOUT]
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(f"/api/v1/missions/{read.id}/run")).status_code == 200, "no Claude: never held"
        assert (await client.post(f"/api/v1/missions/{scout.id}/run")).status_code == 409, "the scout is held"


# --- the read ends with the night (docs/PRD.md 28.17) ---------------------------------------------------------------


async def test_the_read_gives_every_fetcher_its_steps_make_one_deadline_and_takes_it_back(js, board, monkeypatch):
    made: list[Fetcher] = []
    monkeypatch.setattr(polite, "make", lambda: made.append(_fetch()) or made[-1])
    monkeypatch.setattr(boards_night, "read_ends", lambda s, at=None: at + timedelta(hours=3))  # the night's end
    await _setup()
    before = time.monotonic()
    await boards_night.read_boards(OWNER, details_per_night=10)
    after = time.monotonic()
    assert len(made) >= 3, "the steps that fetch each made one"
    limit = 3 * 3600
    assert all(before + limit <= f.deadline <= after + limit for f in made)
    assert polite.READ_BY.get() is None, "it is the read's alone: nothing made after it takes it"


async def test_a_read_whose_time_runs_out_ends_done_with_what_it_read_and_says_what_is_left(js, monkeypatch):
    class Clocked(Fetcher):
        """A fetcher whose time is the test's to run out, the same for every one the read makes."""

        out = False

        @property
        def deadline(self):
            return 0.0 if Clocked.out else None

        @deadline.setter
        def deadline(self, value):
            pass

    class RunsOut:
        """The first board is where the time runs out: it is cut short. The second is never begun."""

        async def read(self, fetch, board):
            if board["slug"] != "contoso":
                raise AssertionError("a board the read never began was asked")
            Clocked.out = True
            return Listing([_posting("c1", "Director, Data Governance"), _posting("c2", "Data Governance Lead")], True,
                           "stopped at 2 postings (the time allowed for the read ran out)")

        async def detail(self, fetch, board, posting):
            raise AssertionError("a description was read after the time ran out")

    monkeypatch.setattr(polite, "make", lambda: Clocked(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: RunsOut()})
    # The order of a job system's boards is drawn each night now (docs/PRD.md 28.18); this test is about the time
    # running out in the first board, so the order is pinned to the names' (old behaviour, same expectation).
    monkeypatch.setattr(groups.Night, "order", lambda self, group, items, *rest: list(items))
    await _setup()
    async with db.session_factory()() as session:
        contoso = await employers.find_or_make(session, OWNER, "Contoso")
        contoso.ats, contoso.board = EXAMPLE_SYSTEM, {"slug": "contoso"}
        contoso.board_url, contoso.check_directly = "https://boards.example.test/contoso", True
        await where.seed_employer_sites(session, OWNER)
        await session.commit()
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done", "running out of time is not a failure"
    assert (counts["employers"], counts["unread"], counts["cut"], counts["seen"], counts["new"]) == (2, 1, 1, 2, 2)
    assert (counts["candidates"], counts["details"], counts["details_left"]) == (2, 0, 2)
    assert summary == (
        "Read 1 of 2 employer boards: 2 new postings.\n2 kept.\n"
        "The night ended before the read did: 1 employer board not read, 1 read in part, 2 descriptions not read. "
        "They wait for the next read.")
    # No "Downloaded tonight" line: the step after the read no longer asks the layoff notices' feed (its robots.txt
    # and its file, the two requests this summary used to count) once the read's time is out (docs/PRD.md 28.17).
    async with db.session_factory()() as session:
        fab =await employers.find(session, OWNER, "Fabrikam")
        con = await employers.find(session, OWNER, "Contoso")
        assert fab.fetched_at is None, "the board never begun is as it was"
        assert con.fetch_note == "stopped at 2 postings (the time allowed for the read ran out)"
        rows = (await session.scalars(select(JobPosting))).all()
        assert sorted(p.ext_id for p in rows) == ["c1", "c2"]
        assert not any([await raw_text_of(session, p) for p in rows]), "their descriptions are left for the next read"


def test_the_summary_says_what_a_read_that_ran_out_of_time_left_and_nothing_when_it_left_nothing():
    read = {"employers": 63, "new": 5210, "unread": 22, "cut": 3}
    sifted = {"candidates": 1204, "routes": {"roles": 1100}, "stopped": {}}
    assert _words(read, sifted, {"filled": 40, "left": 1204}, kept=1204) == (
        "Read 41 of 63 employer boards: 5,210 new postings.\n"
        "1,204 kept.\n"
        "The night ended before the read did: 22 employer boards not read, 3 read in part, 1,204 descriptions not "
        "read. "
        "They wait for the next read.")
    only_one = _words({"employers": 2, "new": 1, "unread": 1}, {"candidates": 0}, {"left": 1})
    assert only_one.splitlines()[0] == "Read 1 of 2 employer boards: 1 new posting."
    assert only_one.splitlines()[-1] == (
        "The night ended before the read did: 1 employer board not read, 1 description not read. "
        "They wait for the next read.")
    whole = _words(
        {"employers": 63, "new": 5, "unread": 0, "cut": 0}, {"candidates": 3}, {"left": 0})
    assert "ran out of time" not in whole and whole.startswith("Read 63 employer boards: 5 new postings.")


def test_a_full_night_says_the_followed_boards_soft_limit_stop_as_the_board_only_line_does():
    """R-REF-16 (the owner, 2026-12-07): the stop is told in the full summary too."""
    read, sifted = {"employers": 3, "new": 9}, {"candidates": 0, "routes": {}, "stopped": {}}
    fed = {"new": 4, "stopped": "two soft-limit signs in a row"}
    assert "The search stopped: two soft-limit signs in a row." in _words(read, sifted, fed=fed).splitlines()
    assert boards_night.board_words(fed, sifted).splitlines()[-1] == (
        "The search stopped: two soft-limit signs in a row.")
    assert "The search stopped" not in _words(read, sifted, fed={"new": 4})


def test_the_summary_counts_the_kept_postings_not_the_filter_steps_own_count():
    """A read whose postings the work queue filtered first has an empty sift (candidates 0): found 2026-11-30, "0 passed
    the filter" beside 681 kept. The line is the number kept, and is left out when that is not known."""
    read, sifted = {"employers": 3, "new": 900}, {"candidates": 0, "routes": {}, "stopped": {}}
    assert _words(read, sifted, kept=681).splitlines()[1] == "681 kept."
    assert "kept" not in _words(read, sifted) and "passed" not in _words(read, sifted)
    assert boards_night.board_words({"new": 4}, sifted, 3).splitlines() == [
        "Read a followed board's job search: 4 new postings.", "3 kept."]


async def test_a_read_whose_postings_the_queue_sifted_first_reports_the_kept_count(js, board, monkeypatch):
    await _setup()
    real = boards_night._numbers_of

    def queue_sifted_first(data, instance_id, noted):
        data = {**data, "sifted": {"candidates": 0, "routes": {}, "stopped": {}}}  # the step found nothing left to sift
        return real(data, instance_id, noted)

    monkeypatch.setattr(boards_night, "_numbers_of", queue_sifted_first)
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done" and counts["candidates"] == 0
    assert summary.splitlines()[1] == "2 kept." and "passed the filter" not in summary


# --- each step is a transaction of its own ----------------------------------------------------------------------------
#
# The read ran its whole playbook in one session and committed once, after a long time. Its merge of
# duplicate employers had deleted records and nothing else could touch them until the commit.


async def _instances() -> list[ProcInstance]:
    async with db.session_factory()() as session:
        return list((await session.scalars(
            select(ProcInstance).where(ProcInstance.process_key == process.READ_BOARDS)
            .order_by(ProcInstance.created_at))).all())


async def test_another_session_can_change_an_employer_while_the_read_is_between_its_steps(js, monkeypatch):
    monkeypatch.setattr(polite, "make", _fetch)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        one = await make_employer(session, "Initech", website="https://www.example-corp.test")
        two = await make_employer(session, "Initech Labs", website="https://www.example-corp.test")
        session.add_all([make_role(one, "Lead A"), make_role(one, "Lead B"), make_role(two, "Lead C")])
        await session.commit()
    seen: dict = {}

    async def while_the_next_step_runs(session, owner, fetch, full=False):
        """The step after the merge: the merge is committed, and nothing of the read holds the records it changed (the
        update waits for the one writer turn for no more than the guard's few seconds, so a record the read held
        would fail it)."""
        await db.release_if_free(session)
        async with db.session_factory()() as other:
            seen["names"] = sorted((await other.scalars(select(Employer.name))).all())
            await other.execute(update(Employer).values(notes="the owner's own note"))
            await other.commit()
        return {}

    monkeypatch.setattr(signals, "load_warn", while_the_next_step_runs)
    outcome, _summary, counts = await boards_night.read_boards(OWNER, details_per_night=5)
    assert outcome == "done" and len(seen["names"]) == 1, "the merge was saved when its step ended"
    async with db.session_factory()() as session:
        (kept,) = (await session.scalars(select(Employer))).all()
        assert kept.notes == "the owner's own note", "the owner's change was not undone by the rest of the read"
        assert len((await session.scalars(select(Opportunity))).all()) == 3, "the merge lost no role"
    (instance,) = await _instances()
    assert instance.status == COMPLETED and counts["instances"] == [str(instance.id)]


async def test_a_read_that_fails_part_way_keeps_the_steps_before_it_and_the_next_read_does_the_rest(
        js, board, monkeypatch):
    await _setup()
    real = signals.load_warn

    async def breaks(session, owner, fetch, full=False):
        raise RuntimeError("the notices went away")

    monkeypatch.setattr(signals, "load_warn", breaks)
    with pytest.raises(RuntimeError, match="the notices went away"):
        await boards_night.read_boards(OWNER, details_per_night=10)
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(JobPosting))).all()
        assert sorted(p.ext_id for p in rows) == ["1", "2", "3"], "the boards the read had read are kept"
        assert all(p.filtered_at is None for p in rows), "and nothing after the step that failed"
        assert not any([await raw_text_of(session, p) for p in rows])
    (failed,) = await _instances()
    assert failed.status == FAILED and "the notices went away" in (failed.error or ""), "the process says where"
    monkeypatch.setattr(signals, "load_warn", real)
    outcome, _summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done" and (counts["seen"], counts["new"]) == (3, 0), "the boards are read again, adding nothing"
    assert (counts["candidates"], counts["details"]) == (2, 2), "and what the first read left is filtered and read"
    async with db.session_factory()() as session:
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        first = await raw_text_of(session, rows["1"])
    assert sorted(rows) == ["1", "2", "3"], "no posting twice"
    assert first == _whole("Director, Data Governance") and rows["2"].route == "roles"
    assert rows["3"].filtered_by == gate_says()["location"], "a posting a gate stopped keeps its reason"
    assert [i.status for i in await _instances()] == [FAILED, COMPLETED]


async def test_a_step_that_names_an_error_ends_the_read_failed_and_keeps_the_steps_before_it(js, board, monkeypatch):
    await _setup()

    async def refuses(session, instance, data):
        raise ActionError("notices_down", "the notices cannot be read")

    spec = process.registry.get("jobs.layoff_notices")
    monkeypatch.setitem(process.registry._actions, "jobs.layoff_notices", dataclasses.replace(spec, fn=refuses))
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "failed" and "the notices cannot be read" in summary
    assert counts["seen"] == 3, "what the steps before it read is in the answer"
    async with db.session_factory()() as session:
        assert len((await session.scalars(select(JobPosting))).all()) == 3
    assert [i.status for i in await _instances()] == [FAILED]


async def test_a_read_cut_short_leaves_its_process_open_and_the_next_read_and_the_start_up_close_it(
        js, board, monkeypatch):
    await _setup()
    real = signals.load_warn

    async def cut(session, owner, fetch, full=False):
        raise asyncio.CancelledError  # the task is cancelled (the app is shutting down): no step marks anything

    monkeypatch.setattr(signals, "load_warn", cut)
    with pytest.raises(asyncio.CancelledError):
        await boards_night.read_boards(OWNER, details_per_night=10)
    assert [i.status for i in await _instances()] == [WAITING], "left at the step it was at"
    async with db.session_factory()() as session:
        await missions.settle_after_restart(session, OWNER)  # what every start does
        await session.commit()
    assert [i.status for i in await _instances()] == [CANCELLED]
    with pytest.raises(asyncio.CancelledError):
        await boards_night.read_boards(OWNER, details_per_night=10)
    monkeypatch.setattr(signals, "load_warn", real)
    outcome, _summary, _counts = await boards_night.read_boards(OWNER, details_per_night=10)  # the next read
    assert outcome == "done"
    assert [i.status for i in await _instances()] == [CANCELLED, CANCELLED, COMPLETED], "none is left open"


async def test_the_boards_are_saved_one_at_a_time_as_they_are_read(js, monkeypatch):
    class EachItsOwn:
        async def read(self, fetch, board):
            return Listing([_posting(f"{board['slug']}-1", "Director, Data Governance")])

    monkeypatch.setattr(polite, "make", _fetch)
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: EachItsOwn()})
    await _setup()
    async with db.session_factory()() as session:
        contoso = await employers.find_or_make(session, OWNER, "Contoso")
        contoso.ats, contoso.board = EXAMPLE_SYSTEM, {"slug": "contoso"}
        contoso.board_url, contoso.check_directly = "https://boards.example.test/contoso", True
        await where.seed_employer_sites(session, OWNER)
        await session.commit()
    saved: list[int] = []
    real = postings.store

    async def store(session, owner, listing, **more):
        async with db.read_session_factory()() as other:  # as the owner's own request would see it
            saved.append(await other.scalar(select(func.count()).select_from(Employer).where(
                Employer.fetched_at.is_not(None))))
        return await real(session, owner, listing, **more)

    monkeypatch.setattr(postings, "store", store)
    outcome, _summary, counts = await boards_night.read_boards(OWNER, details_per_night=0)
    assert outcome == "done" and counts["employers"] == 2
    # Each board's own first write (its fetched_at) is let go before its slices (`refresh`), so it is counted too.
    assert saved == [1, 2], "when the second board is stored, the first is already saved: not held until the step ends"


async def test_the_descriptions_are_saved_slice_by_slice_not_when_the_whole_read_ends(js, board, monkeypatch):
    board.postings = [_posting(str(n), f"Data Governance Lead {n}") for n in range(1, 5)]
    monkeypatch.setattr(actions, "DETAILS_AT_A_TIME", 2)
    await _setup()
    texts: list[int] = []
    real = board.detail

    async def detail(fetch, board_, posting):
        async with db.session_factory()() as other:  # the texts saved: the raw rows that hold one
            texts.append(await other.scalar(select(func.count()).select_from(RawPosting).where(
                RawPosting.text.is_not(None))))
        return await real(fetch, board_, posting)

    monkeypatch.setattr(board, "detail", detail)
    await boards_night.read_boards(OWNER, details_per_night=10)
    assert texts == [0, 0, 2, 2], "the second slice is read once the first slice's two texts are saved"
    async with db.session_factory()() as session:
        assert await session.scalar(select(func.count()).select_from(RawPosting).where(
            RawPosting.text.is_not(None))) == 4


# --- the roles that went quiet, in the run's account ------------------------------------------------------------------
#
# The step "Move roles that went quiet" uses no Claude and fetches nothing, so it
# may have moved roles on a night whose read failed after it, or that found no site to read. The report names the
# Applied roles that heard nothing back, on a line of its own; the roles whose posting went are in their own history.

SILENT_TWO = "2 Applied roles moved to Gone Quiet: no word in 30 days."


def test_the_summary_says_how_many_applied_roles_heard_nothing_back_after_the_filter_lines_and_before_the_stops():
    read = {"employers": 63, "new": 5210, "unread": 22, "cut": 3}
    sifted = {"candidates": 1204, "routes": {"roles": 1100}, "stopped": {"the place": 7}}
    words = _words(read, sifted, {"filled": 40, "left": 1204}, {"went": 3, "silent": 2, "days": 30}, kept=1204)
    assert words == (
        "Read 41 of 63 employer boards: 5,210 new postings.\n"
        "1,204 kept.\n"
        "The night ended before the read did: 22 employer boards not read, 3 read in part, 1,204 descriptions not "
        "read. "
        "They wait for the next read.\n"
        f"{SILENT_TWO}\nStopped:\n7 the place")
    one = _words(
        {"employers": 1, "new": 0}, {"candidates": 0}, None, quiet={"silent": 1, "days": 1})
    assert one.splitlines()[-1] == "1 Applied role moved to Gone Quiet: no word in 1 day."


def test_with_nothing_to_say_of_it_the_summary_is_the_text_it_always_was():
    read = {"employers": 63, "new": 5210, "unread": 22, "cut": 3}
    sifted = {"candidates": 1204, "routes": {"roles": 1100}, "stopped": {"the place": 7}}
    details = {"filled": 40, "left": 1204}
    today = _words(read, sifted, details)
    assert "Gone Quiet" not in today
    assert _words(read, sifted, details, None) == today
    assert _words(read, sifted, details, quiet=None) == today
    for said in ({"went": 4, "silent": 0, "days": 30}, {"went": 0, "silent": 2, "days": None}, {"silent": 2}, {}):
        assert _words(read, sifted, details, said) == today, said


async def _quiet_roles(applied: int = 2, *, days: int | None = 30) -> None:
    """The owner's number set (or blank), and Applied roles that became Applied two months ago."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER,
                           criteria={**PROFILE["criteria"], **NO_SCREEN, "search_plan": ["manager"]},
                           settings={**PROFILE["settings"], "no_reply_days": days})
        for n in range(applied):
            role = Opportunity(
                owner=OWNER, slug=f"quiet-{n}", company=f"Quiet Co {n}", title=f"Analyst {n}", status="applied",
                match_key=f"quiet co {n}|analyst {n}", origin="scout", fit=3)
            session.add(role)
            await session.flush()
            await session.execute(update(StageMove).where(StageMove.role_id == role.id).values(
                at=datetime.now(UTC) - timedelta(days=60)))
        await session.commit()


async def _applied_roles() -> int:
    async with db.session_factory()() as session:
        return await session.scalar(select(func.count()).select_from(Opportunity).where(
            Opportunity.owner == OWNER, Opportunity.status == "applied")) or 0


def _fails_with(monkeypatch, action: str, message: str) -> None:
    async def refuses(session, instance, data):
        raise ActionError("step_down", message)

    spec = process.registry.get(action)
    monkeypatch.setitem(process.registry._actions, action, dataclasses.replace(spec, fn=refuses))


async def test_a_read_that_fails_after_the_step_still_says_how_many_applied_roles_went_quiet(js, board, monkeypatch):
    await _setup()
    await _quiet_roles()
    _fails_with(monkeypatch, "jobs.read_descriptions", "the descriptions cannot be read")
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "failed"
    lines = summary.split("\n")
    assert lines[0].startswith("The read failed:") and "the descriptions cannot be read" in lines[0]
    assert lines[1:] == [SILENT_TWO], "the failure first, then the one line"
    assert (counts["no_reply"], counts["no_reply_days"], counts["posting_went"]) == (2, 30, 0)
    assert await _applied_roles() == 0, "the roles moved, though the read did not finish"


async def test_the_failure_sentence_is_cut_at_500_characters_and_the_line_after_it_never_is(js, board, monkeypatch):
    await _setup()
    await _quiet_roles()
    _fails_with(monkeypatch, "jobs.read_descriptions", "the descriptions cannot be read " * 100)
    outcome, summary, _counts = await boards_night.read_boards(OWNER, details_per_night=10)
    first, second = summary.split("\n")
    assert outcome == "failed" and len(first) == 500 and first.startswith("The read failed:")
    assert second == SILENT_TWO


async def test_a_night_that_finds_no_site_to_read_still_says_how_many_applied_roles_went_quiet(js):
    await _quiet_roles()
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done"
    assert summary == (
        f"No switched-on site can be read yet: switch one on, or wait while its job system is found.\n{SILENT_TWO}")
    assert (counts["no_reply"], counts["no_reply_days"]) == (2, 30)
    assert await _applied_roles() == 0


async def test_a_read_that_fails_before_the_step_has_no_line_and_moved_nothing(js, board, monkeypatch):
    await _setup()
    await _quiet_roles()
    _fails_with(monkeypatch, "jobs.layoff_notices", "the notices cannot be read")
    outcome, summary, counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "failed" and "\n" not in summary and "Gone Quiet" not in summary
    assert (counts["posting_went"], counts["no_reply"], counts["no_reply_days"]) == (0, 0, None)
    assert await _applied_roles() == 2
    (instance,) = await _instances()
    assert "quiet" not in (instance.data or {}), "the step never ran"


async def test_the_run_keeps_what_went_quiet_in_its_started_counts_as_data_and_one_line_in_its_summary(js, board):
    await _setup()
    await _quiet_roles()
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        entry = MissionRun(owner=OWNER, mission_id=read.id, started_by="you", outcome="running",
                           started={"reading": True})
        session.add(entry)
        await session.commit()
        entry_id = entry.id
    await boards_night._finish(entry_id, OWNER, 10)
    async with db.session_factory()() as session:
        done = await session.get(MissionRun, entry_id)
    assert done is not None and done.outcome == "done" and done.started["reading"] is False
    assert (done.started["posting_went"], done.started["no_reply"], done.started["no_reply_days"]) == (0, 2, 30)
    assert SILENT_TWO in done.summary.split("\n")
    assert missions.run_view(done, missions.READ)["stopped"] is None, "these counts are not the run's stop reason"


# --- a read the app's restart cut short carries on (docs/PRD.md 28) ---------------------------------------------------


async def _running_read(session, ago: timedelta, **started) -> MissionRun:
    await missions.ensure(session, OWNER)
    read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
    entry = MissionRun(owner=OWNER, mission_id=read.id, started_by="schedule", outcome="running",
                       started_at=datetime(2026, 10, 20, 1, 0, tzinfo=UTC), summary="Reading the employers' boards.",
                       started={"reading": True, "details_per_night": 10, **started})
    session.add(entry)
    await session.flush()
    return entry


async def test_a_read_cut_short_by_a_restart_carries_on_instead_of_failing(js, monkeypatch):
    launched: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(hours=1))
        now = entry.started_at + timedelta(hours=1)
        await missions.settle_after_restart(session, OWNER, now=now)
        await session.commit()
        assert entry.outcome == "running" and entry.ended_at is None
        assert launched == [(entry.id, OWNER, 10, True)], "taken up again, as a resume"


async def test_a_held_start_does_not_carry_a_cut_read_on_and_leaves_it_for_the_next_start(js, monkeypatch):
    launched: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    monkeypatch.setattr(settings, "run_schedule", False)
    closed: list = []

    async def end_unfinished(*a):
        closed.append(a)
        return 0

    monkeypatch.setattr(boards_night, "end_unfinished", end_unfinished)
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(hours=1))
        now = entry.started_at + timedelta(hours=1)
        await missions.settle_after_restart(session, OWNER, now=now)
        await session.commit()
        assert launched == [] and closed == [], "a held start reads nothing and closes no open process"
        assert entry.outcome == "running" and "resumed" not in entry.started
        monkeypatch.setattr(settings, "run_schedule", True)
        await missions.settle_after_restart(session, OWNER, now=now)
        await session.commit()
        assert launched == [(entry.id, OWNER, 10, True)], "the next start that runs the schedule takes it up"


async def test_a_read_older_than_the_next_nights_is_failed_by_the_restart_not_carried_on(js, monkeypatch):
    launched: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        now = entry.started_at + timedelta(hours=profile_schema.BOARD_READ_RESUME_HOURS, minutes=1)
        await missions.settle_after_restart(session, OWNER, now=now)
        await session.commit()
        assert entry.outcome == "failed" and "cut short" in entry.summary and launched == []


async def test_a_cut_read_carries_on_for_the_owners_hours_and_a_changed_number_is_the_next_read(js, monkeypatch):
    launched: list = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: launched.append(a))
    await save_settings(OWNER, board_read_resume_hours=2)
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        await missions.settle_after_restart(session, OWNER, now=entry.started_at + timedelta(hours=1, minutes=59))
        await session.commit()
        assert entry.outcome == "running" and len(launched) == 1, "inside the owner's two hours"
        entry.outcome = "running"
        await missions.settle_after_restart(session, OWNER, now=entry.started_at + timedelta(hours=2, minutes=1))
        await session.commit()
        assert entry.outcome == "failed" and "cut short" in entry.summary and len(launched) == 1


async def test_a_read_is_taken_for_lost_after_the_end_of_its_night_and_the_grace(js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    # a read begun in a block of ticked hours that lasts a day (the block's end is pinned: with every hour ticked it is
    # the day's own end, which moves with the clock the test runs at)
    monkeypatch.setattr(boards_night, "read_ends", lambda s, at: at + timedelta(hours=24))
    await save_settings(OWNER, board_read_grace_minutes=5)
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        kind = missions.kind_of(missions.READ)
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=-4)
        await kind.settle(session, entry)
        assert entry.outcome == "running", "inside the block (a day long here) and the grace"
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=6)
        await kind.settle(session, entry)
        assert entry.outcome == "failed" and "never finished" in entry.summary


def test_the_account_of_a_read_the_night_cut_short_says_the_night_ended():
    read = {"employers": 10, "new": 1, "unread": 2}
    words = _words(read, {"candidates": 0})
    assert "The night ended before the read did: 2 employer boards not read." in words
    assert "minutes" not in words and "hours" not in words, "no limit of its own to name"


async def test_a_resumed_read_takes_up_its_process_at_the_step_it_was_at_and_reads_no_board_again(
        js, board, monkeypatch):
    await _setup()
    reads: list = []
    real_read = board.read

    async def counted(fetch, config):
        reads.append(config)
        return await real_read(fetch, config)

    monkeypatch.setattr(board, "read", counted)
    real = signals.load_warn

    async def cut(session, owner, fetch, full=False):
        raise asyncio.CancelledError

    monkeypatch.setattr(signals, "load_warn", cut)
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        entry_id = entry.id
        await session.commit()
    boards_night.read_progress.READ_RUN.set(entry_id)
    with pytest.raises(asyncio.CancelledError):
        await boards_night.read_boards(OWNER, details_per_night=10)
    monkeypatch.setattr(signals, "load_warn", real)
    outcome, _summary, _counts = await boards_night.read_boards(OWNER, details_per_night=10, resume=True)
    assert outcome == "done" and len(reads) == 1, "the board the cut read had read is not read again"
    assert [i.status for i in await _instances()] == [COMPLETED], "one process, taken up where it stopped"


async def test_a_read_skips_the_sites_its_run_says_are_done(js, monkeypatch):
    asked: list = []

    class Each:
        async def read(self, fetch, board):
            asked.append(board["slug"])
            return Listing([_posting(f"{board['slug']}-1", "Director, Data Governance")])

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Each()})
    await _setup()
    async with db.session_factory()() as session:
        contoso = await employers.find_or_make(session, OWNER, "Contoso")
        contoso.ats, contoso.board = EXAMPLE_SYSTEM, {"slug": "contoso"}
        contoso.board_url, contoso.check_directly = "https://boards.example.test/contoso", True
        await where.seed_employer_sites(session, OWNER)
        fabrikam = await employers.find(session, OWNER, "Fabrikam")
        entry = await _running_read(session, timedelta(0), sites_done=[str(fabrikam.id)])
        await session.commit()
        entry_id = entry.id
    boards_night.read_progress.READ_RUN.set(entry_id)
    async with db.session_factory()() as session:
        read = await postings.refresh(session, OWNER, _fetch())
        await session.commit()
    assert asked == ["contoso"], "the site its run has done is not read again"
    assert read["employers"] == 2, "it still counts among the sites of the read"
    async with db.session_factory()() as session:
        done = (await session.get(MissionRun, entry_id)).started["sites_done"]
    assert len(done) == 2, "and the site it read is noted as done"


async def test_the_running_run_shows_how_many_sites_and_job_texts_it_has_done(js, board):
    await _setup()
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        await session.commit()
        entry_id = entry.id
    boards_night.read_progress.READ_RUN.set(entry_id)
    await boards_night.read_boards(OWNER, details_per_night=10)
    async with db.session_factory()() as session:
        view = missions.run_view(await session.get(MissionRun, entry_id), missions.READ)
    assert view["progress"] == {"done": 1, "target": 1, "text": "Sites 1 of 1 · job texts 2 of 2"}


# --- one part failing never stops the rest (a failure in the boards never stops the job board's read) ---






def test_the_board_feed_is_the_first_read_of_the_night_before_the_links_and_the_boards():
    # Old: Resolve_links, Read_boards, then Read_board_feed (last, so a stalled or overlong board read starved it for a
    # week). New: the feed first (diagnosis F4, 2.40.0), so nothing before it can keep it from running.
    library = process.build_library().get(process.READ_BOARDS)
    step = library.elements["Read_board_feed"]
    assert (step.action, step.output) == ("jobs.read_board_feed", "board_feed")
    flows = {(f.source, f.target) for f in library.flows.values()}
    assert ("Keep_current", "Read_board_feed") in flows and ("Read_board_feed", "Gw_after_feed") in flows
    # 2.54.2 (PRD 28.5q): the boards follow the feed at once; the links' looks come after them.
    assert ("Gw_after_feed", "Read_boards") in flows
    assert ("Read_boards", "Resolve_links") in flows and ("Resolve_links", "Follow_postings") in flows
    assert ("Keep_current", "Resolve_links") not in flows and ("Read_boards", "Read_board_feed") not in flows
    assert ("Read_board_feed", "Follow_postings") not in flows


def test_the_boards_are_read_before_the_links_looks_so_no_board_waits_for_the_page_loads():
    # Old: Gw_after_feed, Resolve_links (about 20 serial careers-page loads at the natural pace, 12-25 minutes at 1 AM),
    # then Read_boards: no board read began until the looks ended. New: Read_boards first, Resolve_links after it, then
    # Follow_postings (docs/PRD.md 28.5q); the looks all still run, in the same step.
    library = process.build_library().get(process.READ_BOARDS)
    flows = {(f.source, f.target) for f in library.flows.values()}
    assert ("Gw_after_feed", "Read_boards") in flows
    assert ("Read_boards", "Resolve_links") in flows and ("Resolve_links", "Follow_postings") in flows
    assert ("Gw_after_feed", "Resolve_links") not in flows and ("Resolve_links", "Read_boards") not in flows
    assert ("Read_boards", "Follow_postings") not in flows
    assert library.elements["Resolve_links"].action == "jobs.resolve_links"


async def test_the_board_read_starts_without_waiting_for_the_looks_and_the_looks_still_all_run(js, monkeypatch):
    """Old: Resolve_links ran first, so Read_boards began only when the looks ended. New: Read_boards begins first, the
    looks run after it in the same night's read, and the read ends done (docs/PRD.md 28.5q)."""
    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    steps: list[str] = []
    original = boards_night._do_step

    async def spy(engine, instance_id, step, action, instance, data):
        steps.append(step)
        return await original(engine, instance_id, step, action, instance, data)

    monkeypatch.setattr(boards_night, "_do_step", spy)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
    outcome, _summary, _counts = await boards_night.read_boards(OWNER, details_per_night=0)
    assert outcome == "done"
    assert "Resolve_links" in steps and "Read_boards" in steps
    assert steps.index("Read_boards") < steps.index("Resolve_links") < steps.index("Follow_postings")


def test_the_board_only_read_goes_from_the_feed_to_following_and_never_reads_the_boards():
    # Found in review of 2.40.0: moving the feed first left no gateway after it, so the midday board-only read ran
    # Resolve_links and Read_boards. It must go feed -> Follow_postings, as it did before.
    library = process.build_library().get(process.READ_BOARDS)
    flows = {(f.source, f.target): f for f in library.flows.values()}
    assert ("Gw_scope", "Read_board_feed") in flows and ("Gw_after_feed", "Follow_postings") in flows
    assert "board_only" in str(flows[("Gw_after_feed", "Follow_postings")].condition)
    assert ("Read_board_feed", "Read_boards") not in flows and ("Read_board_feed", "Follow_postings") not in flows


async def test_the_read_says_whether_it_is_going_and_what_the_board_feed_did_in_it(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        assert await boards_night.being_read(session, OWNER) is False
        entry = MissionRun(owner=OWNER, mission_id=read.id, started_by="schedule", outcome="running",
                           started={"reading": True, "board_feed": {"requests": 4}}, summary="Reading.")
        session.add(entry)
        await session.flush()
        assert await boards_night.being_read(session, OWNER) is True
        assert record.board_feed_of(entry) == {"requests": 4}
        entry.outcome = "done"
        await session.flush()
        assert await boards_night.being_read(session, OWNER) is False
        assert record.board_feed_of(MissionRun(started={})) is None


def _flaky_notices(monkeypatch, fails):
    """`load_warn` that raises each error of `fails` in turn, then reads as it does; waits are recorded."""
    real, tried, waits = signals.load_warn, [], []

    async def load_warn(session, owner, fetch, full=False):
        tried.append(1)
        if len(tried) <= len(fails):
            raise fails[len(tried) - 1]
        return await real(session, owner, fetch, full)

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(signals, "load_warn", load_warn)
    monkeypatch.setattr(busy, "sleep", sleep)
    return tried, waits


async def test_a_step_that_finds_the_database_busy_is_tried_again_and_the_read_finishes(js, board, monkeypatch):
    await _setup()
    tried, waits = _flaky_notices(monkeypatch, [Busy("the turn did not come"), Busy("the turn did not come")])
    outcome, _summary, _counts = await boards_night.read_boards(OWNER, details_per_night=10)
    assert outcome == "done" and len(tried) == 3, "the step ran three times and the read went on"
    assert waits == [busy.BUSY_WAIT_SECONDS, 2 * busy.BUSY_WAIT_SECONDS], "a longer wait each time"
    assert [i.status for i in await _instances()] == [COMPLETED]


async def test_a_step_that_stays_busy_fails_the_read_after_its_tries(js, board, monkeypatch):
    await _setup()
    tried, waits = _flaky_notices(monkeypatch, [Busy("busy")] * 10)
    with pytest.raises(Busy):
        await boards_night.read_boards(OWNER, details_per_night=10)
    assert len(tried) == busy.BUSY_TRIES and len(waits) == busy.BUSY_TRIES - 1
    (failed,) = await _instances()
    assert failed.status == FAILED and "Busy" in (failed.error or "")


async def test_a_step_that_fails_for_another_reason_is_not_tried_again(js, board, monkeypatch):
    await _setup()
    tried, waits = _flaky_notices(monkeypatch, [RuntimeError("the notices went away")])
    with pytest.raises(RuntimeError, match="the notices went away"):
        await boards_night.read_boards(OWNER, details_per_night=10)
    assert len(tried) == 1 and waits == []
    (failed,) = await _instances()
    assert failed.status == FAILED


async def test_a_run_marked_lost_has_its_live_task_stopped(js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    await save_settings(OWNER, board_read_grace_minutes=5)
    task = asyncio.get_running_loop().create_task(asyncio.sleep(3600))
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=6)
        boards_night._tasks[entry.id] = task
        await missions.kind_of(missions.READ).settle(session, entry)
        assert entry.outcome == "failed"
    await asyncio.gather(task, return_exceptions=True)
    boards_night._tasks.clear()
    assert task.cancelled(), "the read the app marked lost no longer runs"


async def test_a_run_marked_lost_while_its_task_runs_says_it_ran_out_of_time_not_that_the_app_restarted(
        js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    await save_settings(OWNER, board_read_grace_minutes=5)
    task = asyncio.get_running_loop().create_task(asyncio.sleep(3600))
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=6)
        boards_night._tasks[entry.id] = task
        await missions.kind_of(missions.READ).settle(session, entry)
        assert entry.outcome == "failed"
        assert "restart" not in entry.summary, "the app did not restart: its task was still running"
        assert "ran out of time" in entry.summary and "5 minutes" in entry.summary
    await asyncio.gather(task, return_exceptions=True)
    boards_night._tasks.clear()


async def test_a_read_that_ends_up_lost_with_no_task_does_not_blame_a_restart(js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    await save_settings(OWNER, board_read_grace_minutes=5)
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=6)
        await missions.kind_of(missions.READ).settle(session, entry)
        assert entry.outcome == "failed" and "never finished" in entry.summary
        assert "restart" not in entry.summary, "a restart is closed at the start-up, with its own words"


async def test_a_read_that_runs_past_its_time_ends_itself_at_the_step_it_was_at_and_says_so(js, board, monkeypatch):
    await _setup()

    async def hangs(session, instance, data):
        await asyncio.sleep(3600)  # a step that waits on something that never comes

    async def current(session, instance, data):
        # The first step re-judges stored rows: slow on a loaded machine, and the deadline below counts from the read's
        # start, so it is left out here.
        return {"gates": None, "scores": None}

    spec = process.registry.get("jobs.layoff_notices")
    monkeypatch.setitem(process.registry._actions, "jobs.layoff_notices", dataclasses.replace(spec, fn=hangs))
    kept = process.registry.get("jobs.keep_current")
    monkeypatch.setitem(process.registry._actions, "jobs.keep_current", dataclasses.replace(kept, fn=current))
    monkeypatch.setattr(boards_night, "lost_after", lambda s, began: datetime.now(UTC) + timedelta(seconds=3))
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        entry = MissionRun(owner=OWNER, mission_id=read.id, started_by="schedule", outcome="running",
                           started={"reading": True})
        session.add(entry)
        await session.commit()
        entry_id = entry.id
    await asyncio.wait_for(boards_night._finish(entry_id, OWNER, 10), 30)
    async with db.session_factory()() as session:
        done = await session.get(MissionRun, entry_id)
    assert done is not None and done.outcome == "failed" and done.ended_at is not None
    assert done.started["reading"] is False
    assert "ran out of time" in done.summary and "Match state layoff notices" in done.summary, "the step it was at"
    assert "restart" not in done.summary
    assert done.started["seen"] == 3 and done.started["new"] == 3, "what the steps before it read is on the run"
    assert [i.status for i in await _instances()] == [CANCELLED], "its process is closed, not left open"


async def test_a_run_whose_task_is_alive_is_not_started_a_second_time(js, monkeypatch):
    started: list = []

    async def finish(*args):
        started.append(args)
        await asyncio.sleep(3600)

    monkeypatch.setattr(boards_night, "_finish", finish)
    run_id = uuid.uuid4()
    boards_night._launch((run_id, OWNER, 10, False))
    boards_night._launch((run_id, OWNER, 10, True))
    await asyncio.sleep(0)
    assert len(started) == 1
    assert boards_night.stop_run(run_id) is True
    await asyncio.gather(*list(boards_night._tasks.values()), return_exceptions=True)
    boards_night._tasks.clear()
    assert boards_night.stop_run(run_id) is False


async def test_a_read_whose_process_was_closed_ends_quietly_at_its_step(js, monkeypatch):
    class Closed:
        async def complete(self, *args, **kwargs):
            raise NotWaiting("the process is not waiting")

    async def action(session, instance, data):
        return {}

    assert await boards_night._do_step(Closed(), uuid.uuid4(), "step", types.SimpleNamespace(fn=action),
                                       None, {}) is False


async def test_a_read_taken_up_after_the_nights_end_is_given_the_runs_end_not_a_fresh_night(js, monkeypatch):
    """Found in a week of nights (diagnosis F1b): READ_BY was counted from the moment the read resumed, so a read taken
    up at 07:09 was given a whole new window (+6 h) and held the later steps up to the kill. New: it is counted from the
    run's start, so a read taken up past the night's end has no time left and the later steps run in the grace."""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 26, 7, 9, tzinfo=UTC)

    def ends(s, at=None):  # the owner's night: 1 to 7 AM; asked from outside it, a fresh window of six hours
        return at.replace(hour=7, minute=0, second=0, microsecond=0) if at.hour < 7 else at + timedelta(hours=6)

    seen: list[float] = []

    async def stops_after_noting_its_time(engine, instance_id):
        seen.append(polite.READ_BY.get() - time.monotonic())
        return False

    monkeypatch.setattr(boards_night, "datetime", Frozen)
    monkeypatch.setattr(boards_night, "read_ends", ends)
    monkeypatch.setattr(boards_night, "_run_step", stops_after_noting_its_time)
    began = datetime(2026, 11, 26, 1, 4, tzinfo=UTC)
    await boards_night.read_boards(OWNER, details_per_night=0, resume=True, began=began)
    await boards_night.read_boards(OWNER, details_per_night=0)  # no run's start: counted from now, as always
    assert seen[0] < 1, "the night ended at 07:00: nothing is left of it at 07:09"
    assert seen[1] > 5 * 3600, "a read with no run begins its own window"


@virtual
async def test_a_step_still_going_past_the_nights_end_is_logged_with_what_it_waits_on(caplog):
    caplog.set_level("WARNING")
    never = asyncio.Event()
    token = polite.READ_BY.set(time.monotonic() + 0.05)

    async def stalled_step():
        watch = boards_night._watch_the_end("Resolve_links")
        try:
            await never.wait()
        finally:
            watch.cancel()

    task = asyncio.get_running_loop().create_task(stalled_step())
    try:
        await asyncio.sleep(0.3)
    finally:
        polite.READ_BY.reset(token)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    lines = [r.getMessage() for r in caplog.records if "past the night's end" in r.getMessage()]
    assert len(lines) == 1 and "'Resolve_links'" in lines[0] and "waits on" in lines[0]
    assert ".py:" in lines[0], "it names the file and line the step is suspended at"


async def test_a_run_closed_with_no_task_closes_the_process_it_left_open_and_says_it_ran_past_the_end(js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    await save_settings(OWNER, board_read_grace_minutes=5)
    async with db.session_factory()() as session:
        await process.stepped_engine().start(session, process.READ_BOARDS, {"owner": OWNER, "details_per_night": 0},
                                             subject=boards_night._subject(OWNER))
        entry = await _running_read(session, timedelta(0))
        entry.started_at = datetime.now(UTC) - timedelta(hours=24, minutes=6)
        await missions.kind_of(missions.READ).settle(session, entry)
        await session.commit()
        assert entry.outcome == "failed" and "never finished" in entry.summary and "restart" not in entry.summary
        assert "past the night's end" in entry.summary
    assert [i.status for i in await _instances()] == [CANCELLED], "its process is not left open"


def _commits_busy(monkeypatch, times: int) -> list[int]:
    """Every session's commit answers `Busy` `times` times in all, then works."""
    real, tried = db.session_factory(), []

    class Flaky:
        def __init__(self):
            self.inner = real()

        async def __aenter__(self):
            session = await self.inner.__aenter__()
            commit = session.commit

            async def flaky():
                tried.append(1)
                if len(tried) <= times:
                    raise Busy()
                await commit()
            session.commit = flaky
            return session

        async def __aexit__(self, *exc):
            return await self.inner.__aexit__(*exc)

    monkeypatch.setattr(db, "session_factory", lambda: Flaky)
    return tried


async def _no_wait(monkeypatch) -> None:
    async def sleep(seconds):
        return None
    monkeypatch.setattr(busy, "sleep", sleep)


async def test_a_read_stopped_at_its_time_closes_its_process_though_the_database_stays_busy(js, monkeypatch):
    await _no_wait(monkeypatch)
    tried = _commits_busy(monkeypatch, busy.BUSY_TRIES + 1)
    settings = types.SimpleNamespace(board_read_grace_minutes=10)
    outcome, _summary, _counts = await boards_night._ran_out(OWNER, settings)
    assert outcome == "failed" and len(tried) > busy.BUSY_TRIES


async def test_a_resumed_read_whose_process_is_closed_begins_a_new_one_and_keeps_the_sites_its_run_has_done(
        js, board, monkeypatch):
    # Found in the 2026-12-01 code review (night-read-03): with no open process the read began afresh and reset the
    # run's sites_done, so a restart re-read every board.
    await _setup()
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0), sites_done=["done-before"])
        entry_id = entry.id
        await session.commit()
    boards_night.read_progress.READ_RUN.set(entry_id)
    outcome, _summary, _counts = await boards_night.read_boards(OWNER, details_per_night=10, resume=True)
    assert outcome == "done"
    async with db.session_factory()() as session:
        assert "done-before" in (await session.get(MissionRun, entry_id)).started["sites_done"]


def test_a_board_only_read_a_soft_limit_ended_says_why_the_search_stopped():
    """R-REF-16: the line of a board-only read names the reason the search ended early; with none, it is absent."""
    from app.jobsearch.fetch import soft_limits

    signs = soft_limits.Signs("board.example")
    signs.sign("no results")
    signs.sign("a blank page")
    sifted = {"candidates": 0, "routes": {}, "stopped": {}}
    said = boards_night.board_words({"new": 2, "stopped": signs.reason()}, sifted, 1)
    assert f"The search stopped: {signs.reason()}." in said.splitlines()
    assert "The search stopped" not in boards_night.board_words({"new": 2}, sifted, 1)


async def test_the_progress_total_is_the_texts_done_beside_the_boards_plus_those_the_step_owes(js):
    async with db.session_factory()() as session:
        entry = await _running_read(session, timedelta(0))
        await session.commit()
        entry_id = entry.id
    boards_night.read_progress.READ_RUN.set(entry_id)
    async with db.session_factory()() as step:
        await boards_night.read_progress.set_details_total(step, 5)  # the worker beside the boards
        await boards_night.read_progress.note_details(step, 8)  # it read 8: 3 came in during the night
        await boards_night.read_progress.set_details_total(step, 4)  # the step after the boards owes 4 more
    async with db.session_factory()() as session:
        started = (await session.get(MissionRun, entry_id)).started
    assert started["details_done"] == 8 and started["details_total"] == 12
