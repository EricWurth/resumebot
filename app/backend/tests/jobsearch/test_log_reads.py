"""The night log's lines for reading boards and texts (2.48.0, log-reads): `board.read`, `read.groups`, `texts.end`,
`board.visit`, `sift.run` and the passes' lines. They are written after a board is saved, from values in hand, with no
write turn, and a line that cannot be written never fails the save. Fakes only; no network. Everything is made up."""

import logging
import time
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
from sqlalchemy import select

from app import db
from app.jobsearch import actions, adapters, ats
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.gating import sift
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import board_log, list_text
from app.jobsearch.postings import index as postings
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work.queue import handlers
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, NO_SCREEN, OWNER, PROFILE, load_profile

NIGHT = datetime(2026, 11, 29, 5, 0, tzinfo=UTC)
SECRET = "token=hunter2"


def _lines(caplog, event: str | None = None) -> list[str]:
    out = [r.getMessage() for r in caplog.records if r.name.startswith("app.night")]
    return [x for x in out if event is None or x.split(" ")[0] == event]


def _fetch() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


def _listing(slug: str, n: int = 2, **more) -> Listing:
    rows = [_posting(raw={"id": i}, ext_id=f"{slug}-{i}", title=f"Programs Role {i}", location="Remote",
                     work_mode="remote", url=f"https://boards.example.test/{slug}/{i}",
                     text="<p>Lead the programs team and report to the board.</p>", posted="2026-11-28")
            for i in range(n)]
    return Listing(rows, **more)


class Fake:
    def __init__(self, answers: dict[str, object]):
        self.answers = answers

    async def read(self, fetch, board):
        got = self.answers[board["slug"]]
        if isinstance(got, Exception):
            raise got
        return got

    async def detail(self, fetch, board, posting):
        return {}


async def _boards(monkeypatch, answers: dict[str, object]) -> None:
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Fake(answers)})
    monkeypatch.setattr(ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}?{SECRET}")
    async with db.session_factory()() as session:
        for slug in answers:
            e = await employers.find_or_make(session, OWNER, f"Employer {slug}")
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": slug}
        await session.commit()


async def _refresh(fetch: Fetcher | None = None) -> dict:
    async with db.session_factory()() as session:
        result = await postings.refresh(session, OWNER, fetch or _fetch(), now=NIGHT)
        await session.commit()
    return result


async def test_board_read_logs_host_only_and_omits_the_employer_name_at_info(js, monkeypatch, caplog):
    await _boards(monkeypatch, {"alpha": _listing("alpha", 3)})
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh()
    (line,) = _lines(caplog, "board.read")
    assert "host=jobs.example.test" in line and "employer8=" in line and "result=ok" in line
    assert "listed=3" in line and "new=3" in line and f"job_system={EXAMPLE_SYSTEM}" in line
    assert "Employer alpha" not in line and "hunter2" not in line and "/alpha" not in line, line
    assert "turn_wait_s=" in line and "read_s=" in line and "total_s=" in line


async def test_only_notable_results_log_at_info_and_unchanged_are_counted_in_read_groups(js, monkeypatch, caplog):
    await _boards(monkeypatch, {"alpha": _listing("alpha", 2), "beta": _listing("beta", 0, unchanged=True),
                                "gamma": _listing("gamma", 0)})
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh()
    reads = _lines(caplog, "board.read")
    assert len(reads) == 1 and "new=2" in reads[0], "the board with something new; the others say nothing alone"
    (group,) = _lines(caplog, "read.groups")
    assert f"job_system=system:{EXAMPLE_SYSTEM}" in group and "boards=3" in group and "read=3" in group
    assert "unchanged=1" in group and "failed=0" in group and "new=2" in group and "ended_by=complete" in group


async def test_a_failed_board_logs_a_warning_with_the_employer_name_and_its_kind(js, monkeypatch, caplog):
    await _boards(monkeypatch, {"alpha": adapters.AdapterError("the board answered 500", 500)})
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh()
    (record,) = [r for r in caplog.records if r.name.startswith("app.night")
                 and r.getMessage().startswith("board.read")]
    assert record.levelno == logging.WARNING
    text = record.getMessage()
    assert 'employer="Employer alpha"' in text and "result=failed" in text and "hunter2" not in text
    (group,) = _lines(caplog, "read.groups")
    assert "failed=1" in group and "faults=" in group


async def test_read_groups_counts_the_boards_not_begun_by_reason(js, monkeypatch, caplog):
    await _boards(monkeypatch, {"alpha": _listing("alpha"), "beta": _listing("beta")})
    fetch = _fetch()
    fetch.deadline = time.monotonic() - 5  # the night's time is out: no board is begun
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh(fetch)
    assert _lines(caplog, "board.read") == []
    (group,) = _lines(caplog, "read.groups")
    assert "not_begun=timeup:2" in group and "read=0" in group and "ended_by=deadline" in group


async def test_a_rested_board_is_not_begun_for_rest_and_a_stopped_one_for_stop(js, monkeypatch, caplog):
    await _boards(monkeypatch, {"alpha": _listing("alpha"), "beta": _listing("beta")})
    why = {"alpha": f"jobs.example.test {polite.host_stops.REST_WORDS}", "beta": "robots.txt asks not to be read"}
    monkeypatch.setattr(postings, "held_off", lambda employer: why[employer.board["slug"]])
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh()
    (group,) = _lines(caplog, "read.groups")
    assert "not_begun=rest:1,stop:1" in group and "ended_by=rested" in group


async def test_a_line_that_cannot_be_written_does_not_fail_the_boards_save(js, monkeypatch):
    await _boards(monkeypatch, {"alpha": _listing("alpha", 2)})

    def broken(*a, **k):
        raise RuntimeError("the log is gone")

    monkeypatch.setattr(board_log.night_log, "line", broken)
    result = await _refresh()
    assert result["new"] == 2 and result["failed"] == 0
    async with db.session_factory()() as session:
        assert len((await session.scalars(select(JobPosting))).all()) == 2, "the board was saved"


def test_texts_end_splits_by_reader_and_reason(caplog):
    plan = SimpleNamespace(
        todo=[SimpleNamespace(ats=EXAMPLE_SYSTEM, employer_id=1), SimpleNamespace(ats=EXAMPLE_SYSTEM, employer_id=1),
              SimpleNamespace(ats=postings.ats.OWN_SITE, employer_id=2), SimpleNamespace(ats="x", employer_id=3),
              SimpleNamespace(ats="x", employer_id=3)], recipes={})
    pages = [{"text": "a"}, None, {"text": "b"}, postings.NOT_BEGUN, {}]
    told = postings.told_of(plan, pages, _fetch())
    assert told.by_reader == Counter({EXAMPLE_SYSTEM: 1, "own_page": 1})
    assert told.unfilled == Counter({"no_text": 2, "no_reader": 1})
    with caplog.at_level(logging.INFO, logger="app.night"):
        board_log.texts_end(owed=5, filled=2, by_reader=told.by_reader, unfilled=told.unfilled, left=3,
                            ended_by="deadline")
    (line,) = _lines(caplog, "texts.end")
    assert "owed=5" in line and "filled=2" in line and "left=3" in line and "ended_by=deadline" in line
    assert "by_reader=" in line and "own_page:1" in line and "unfilled=no_text:2,no_reader:1" in line


async def test_a_texts_read_logs_one_end_line_and_a_slice_line_only_when_it_filled(js, monkeypatch, caplog):
    class Reader:
        async def read(self, fetch, board):
            return Listing([])

        async def detail(self, fetch, board, posting):
            return {"text": f"The whole posting for {posting['title']}. " * 4}

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Reader()})
    # A stand-in for a job system whose list carries no texts: its owed texts are read one by one (one whose list
    # carries them waits for its board: `list_text`, PRD 28.8a).
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    monkeypatch.setattr(polite, "make", _fetch)
    board_log._last.clear()
    async with db.session_factory()() as session:
        acme = await employers.find_or_make(session, OWNER, "Acme")
        acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acme"}
        await session.flush()
        for n in range(2):
            session.add(holding(JobPosting(
                owner=OWNER, employer_id=acme.id, ext_id=f"p{n}", company="Acme", title=f"p{n}", ats=EXAMPLE_SYSTEM,
                match_key=match_key("Acme", f"p{n}"), first_seen=NIGHT, last_seen=NIGHT, links=[], filtered_at=NIGHT,
                route="titles", url=f"https://jobs.example.test/p{n}"), None))
        await enter_texts(session)
        with caplog.at_level(logging.INFO, logger="app.night"):
            done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
    assert done["filled"] == 2
    (end,) = _lines(caplog, "texts.end")
    assert "owed=2" in end and "filled=2" in end and f"by_reader={EXAMPLE_SYSTEM}:2" in end
    assert "ended_by=complete" in end
    assert len(_lines(caplog, "texts.slice")) == 1


def test_a_visit_line_names_employer8_and_host_and_logs_the_title_word_count_never_the_words(caplog):
    from app.jobsearch.browser.recipes import visit as visit_mod

    async def known(ids):
        return set()

    one = visit_mod.Visit(frozenset({"governance", "analytics", "delivery"}), known, employer8="abcd1234",
                          host="jobs.example.test", group="sys:example")
    before = dict(one.tally)
    one._count("listed", 9)
    one._count("survive", 4)
    one._count("tabs", 3)
    one._count("clicked", 3)
    one._count("texts", 2)
    with caplog.at_level(logging.INFO, logger="app.night"):
        one._say(before)
    (line,) = _lines(caplog, "board.visit")
    assert "employer8=abcd1234" in line and "host=jobs.example.test" in line and "group=sys:example" in line
    assert "title_words=3" in line and "listed=9" in line and "tabs=3" in line and "texts=2" in line
    assert "governance" not in line and "analytics" not in line and "delivery" not in line


async def test_the_sift_line_carries_the_gate_counts_and_the_rule_versions(js, caplog):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        profile = await profile_store.current(session, OWNER)
        fab = await employers.find_or_make(session, OWNER, "Fabrikam")
        initech = await employers.find_or_make(session, OWNER, "Initech")
        initech.gated = True
        for employer, ext in ((fab, "1"), (fab, "2"), (initech, "3")):
            session.add(holding(JobPosting(
                owner=OWNER, employer_id=employer.id, ats=EXAMPLE_SYSTEM, ext_id=ext, company=employer.name,
                title="Data Governance Lead", first_seen=NIGHT, last_seen=NIGHT, links=[], location="Remote",
                work_mode="remote"), None))
        await enter_texts(session)
        with caplog.at_level(logging.INFO, logger="app.night"):
            await sift.sift(session, OWNER, profile, now=NIGHT)
    (line,) = _lines(caplog, "sift.run")
    assert "looked_at=3" in line and "same_role=0" in line and "passed=2" in line and "places_read=0" in line
    assert "stopped_by_gate=" in line and ":1" in line.split("stopped_by_gate=")[1]
    assert "criteria_v=" in line and "hard_pass_v=" in line, "the versions of the rules the postings were judged by"
    assert not any("same role as one the owner has" in r.getMessage() for r in caplog.records), "the old line is gone"


async def test_a_sift_pass_logs_what_was_owed_before_and_after_and_its_cause(js, caplog):
    run = SimpleNamespace(owner=OWNER, group=SimpleNamespace(causes=frozenset({"probe"})))
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        acme = await employers.find_or_make(session, OWNER, "Acme")
        session.add(holding(JobPosting(
            owner=OWNER, employer_id=acme.id, ats=EXAMPLE_SYSTEM, ext_id="1", company="Acme", title="Data Lead",
            first_seen=NIGHT, last_seen=NIGHT, links=[], location="Remote", work_mode="remote"), None))
        await enter_texts(session)
        await session.commit()
    with caplog.at_level(logging.INFO, logger="app.night"):
        await handlers.posting_sift(run)
    (sifted,) = _lines(caplog, "sift.pass")
    assert "owed_before=1" in sifted and "owed_after=0" in sifted and "looked_at=1" in sifted
    assert "cause=probe" in sifted


async def test_a_roles_pass_logs_the_roles_made_and_what_is_still_owed(js, caplog):
    run = SimpleNamespace(owner=OWNER, group=SimpleNamespace(causes=frozenset({"probe"})))
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, criteria={**PROFILE["criteria"], **NO_SCREEN})
        acme = await employers.find_or_make(session, OWNER, "Fabrikam")
        session.add(holding(JobPosting(
            owner=OWNER, employer_id=acme.id, ats=EXAMPLE_SYSTEM, ext_id="1", company="Fabrikam", title="Data Lead",
            match_key=match_key("Fabrikam", "Data Lead"), first_seen=NIGHT, last_seen=NIGHT, links=[],
            location="Remote", work_mode="remote", filtered_at=NIGHT, route="roles"),
            "Lead the data team and report to the board. " * 5))
        await enter_texts(session)
        await session.commit()
    with caplog.at_level(logging.INFO, logger="app.night"):
        await handlers.posting_roles(run)
    (roles,) = _lines(caplog, "roles.pass")
    assert "owed_before=1" in roles and "owed_after=0" in roles and "made=1" in roles and "cause=probe" in roles


async def test_the_visit_a_board_read_builds_is_given_the_boards_employer8_host_and_group(monkeypatch):
    """2.48.0 (PRD 28.20, the night log): `_page_read` hands the visit the board's identity, so the page-level
    `board.visit` line names it (a bare `Visit()` would write empty fields)."""
    import uuid

    from app.jobsearch.browser.recipes import page_run
    from app.jobsearch.postings import site_reads
    from app.sites import skills

    source_id = uuid.uuid4()
    item = SimpleNamespace(skill=SimpleNamespace(recipe={}), site=SimpleNamespace(owner="o", url="https://jobs.example.test/x"),
                           source_id=source_id, group_key="sys:example")
    got = {}

    async def run(recipe, terms, **kw):
        got["visit"] = kw["visit"]

    monkeypatch.setattr(skills, "parse_page", lambda recipe: SimpleNamespace(text=True))
    monkeypatch.setattr(page_run, "run", run)
    await site_reads._page_read(item, ["x"])
    one = got["visit"]
    assert one.employer8 == board_log.employer8(source_id) and one.employer8
    assert one.host == "jobs.example.test" and one.group == "sys:example"


async def test_the_board_read_line_says_unchanged_and_debug_writes_the_quiet_boards(js, monkeypatch, caplog):
    """Performance round 1 (1A): `unchanged=` is a field of the line; in debug mode a board the host said had not
    changed and a board that found nothing new have their own lines, so the no-op share of the reads can be counted."""
    from app import settings

    monkeypatch.setattr(settings.settings, "debug", True)
    await _boards(monkeypatch, {"alpha": _listing("alpha", 2), "beta": _listing("beta", 0, unchanged=True),
                                "gamma": _listing("gamma", 0)})
    with caplog.at_level(logging.INFO, logger="app.night"):
        await _refresh()
    reads = _lines(caplog, "board.read")
    assert len(reads) == 3 and sorted("unchanged=yes" in x for x in reads) == [False, False, True], reads
    assert sum("result=unchanged" in x for x in reads) == 1
