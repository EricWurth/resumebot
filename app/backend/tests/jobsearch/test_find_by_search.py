"""An employer's job-system board is found with one search of the owner's own engine, not guessed by name (docs/PRD.md
32.3e; the owner, 2026-12-05: "Why guess? we have search engines"). The engine is a fake; no network, no sleeps. Every
employer, host and board is made up."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import engine_search, host_stops
from tests.jobsearch.example_world import SLUGSYS, example_world  # noqa: F401
from tests.support import OWNER, save_settings

ENGINE = "http://engine.example.test/search"
COMPANY = "Zephyr Works"
NOW = datetime.now(UTC)


@pytest.fixture
def engine(js, example_world, monkeypatch):  # noqa: F811
    """The engine's answers by query (a list of `(url, title)`, or None for no answer); every query asked is kept."""
    asked: list[str] = []
    answers: dict[str, list | None] = {}

    async def search(address, query, **kw):
        asked.append(query)
        rows = answers.get(query, [])
        return None if rows is None else [{"url": u, "title": t} for u, t in rows]

    monkeypatch.setattr(engine_search, "search", search)
    search.asked, search.answers = asked, answers  # type: ignore[attr-defined]
    return search


async def _employer(name=COMPANY, **fields):
    async with db.session_factory()() as session:
        boss = await employers.find_or_make(session, OWNER, name)
        for key, value in fields.items():
            setattr(boss, key, value)
        await session.commit()
        return boss.id


async def _find(ids=None, limit=None) -> dict:
    async with db.session_factory()() as session:
        out = await resolve.find_by_search(session, OWNER, limit=limit, only=set(ids) if ids else None)
        await session.commit()
    return out


async def _get(employer_id):
    async with db.read_session_factory()() as session:
        return await session.get(employers.Employer, employer_id)


async def test_a_chunk_makes_one_search_for_each_employer_and_no_guess_request(engine, monkeypatch):
    from app.jobsearch.fetch import polite

    def no_request(*a, **k):
        raise AssertionError("a guess by name is a request to a job system's feed")

    monkeypatch.setattr(polite, "make", no_request)
    await save_settings(OWNER, search_engine_url=ENGINE)
    ids = [await _employer(n) for n in ("Alpha Bank", "Bravo Mills", "Charlie Foods")]
    out = await _find(ids)
    assert engine.asked == ["Alpha Bank careers", "Bravo Mills careers", "Charlie Foods careers"]
    assert out["asked"] == 3 and out["skipped"] == []


async def test_a_result_on_a_job_system_that_names_the_company_records_its_board(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    engine.answers[f"{COMPANY} careers"] = [("https://jobs.slugsys.test/zephyrworks", "Jobs at Zephyr Works")]
    out = await _find([boss])
    employer = await _get(boss)
    assert (employer.ats, employer.ats_found_by, employer.board) == (SLUGSYS, "search", {"slug": "zephyrworks"})
    assert employer.board_url == "https://jobs.slugsys.test/zephyrworks"
    assert out["found"] == {SLUGSYS: 1}
    assert employer.sources["board_search"]["outcome"] == "found"


async def test_a_board_that_does_not_name_the_company_is_not_taken(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    engine.answers[f"{COMPANY} careers"] = [("https://jobs.slugsys.test/someone-else", "Zephyr Works careers")]
    await _find([boss])
    employer = await _get(boss)
    assert employer.ats is None and employer.sources["board_search"]["outcome"] == "none"


@pytest.mark.parametrize("host", ["www.jobhub-aggregator.test", "boards.example.test"])
async def test_a_job_board_or_an_avoided_host_is_never_taken(engine, host):
    from app.sites.models import Site

    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://www.jobhub-aggregator.test/", kind="board", list_name="search",
                         created_at=NOW))
        session.add(Site(owner=OWNER, url="https://boards.example.test/", kind="board", list_name="avoid",
                         created_at=NOW))
        await session.commit()
    engine.answers[f"{COMPANY} careers"] = [(f"https://{host}/zephyr-works/jobs", "Zephyr Works jobs")]
    await _find([boss])
    employer = await _get(boss)
    assert employer.ats is None and employer.careers_url is None


async def test_two_different_boards_that_fit_equally_are_ambiguous_and_nothing_is_learned(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    engine.answers[f"{COMPANY} careers"] = [("https://jobs.slugsys.test/zephyrworks", "A"),
                                             ("https://jobs.slugsys.test/zephyr-works", "B")]
    await _find([boss])
    employer = await _get(boss)
    assert employer.ats is None and employer.careers_url is None
    assert employer.sources["board_search"]["outcome"] == "ambiguous"


async def test_with_no_board_the_employers_own_careers_site_is_recorded(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    engine.answers[f"{COMPANY} careers"] = [("https://www.zephyrworks.test/careers", "Careers - Zephyr Works")]
    await _find([boss])
    employer = await _get(boss)
    assert employer.ats is None and employer.careers_url == "https://www.zephyrworks.test/careers"


async def test_a_board_the_owner_set_is_never_searched_for(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer(owner_fields=["ats"])
    await _find([boss])
    assert engine.asked == []


async def test_a_search_with_no_answer_writes_nothing_rests_nothing_and_ends_the_chunk(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    first, second = await _employer("Alpha Bank"), await _employer("Bravo Mills")
    engine.answers["Alpha Bank careers"] = None
    out = await _find([first, second])
    assert engine.asked == ["Alpha Bank careers"], "the chunk ends at the first search with no answer"
    assert set(out["skipped"]) == {first, second} and out["asked"] == 0
    for boss in (first, second):
        employer = await _get(boss)
        assert employer.ats is None and "board_search" not in (employer.sources or {})
    assert not host_stops.stopped_reason("http://engine.example.test/search"), "the engine's host is never stopped"


async def test_an_employer_searched_today_is_not_searched_again_today(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer()
    await _find([boss])
    await _find([boss])
    assert engine.asked == [f"{COMPANY} careers"]
    async with db.session_factory()() as session:
        employer = await session.get(employers.Employer, boss)
        past = (datetime.now(UTC) - timedelta(days=1, minutes=1)).isoformat()
        employer.sources = {**employer.sources, "board_search": {"at": past, "outcome": "none"}}
        await session.commit()
    await _find([boss])
    assert engine.asked == [f"{COMPANY} careers"] * 2, "a day later it is searched again"


async def test_with_no_engine_set_nothing_is_searched_or_guessed(engine, monkeypatch):
    from app.jobsearch.fetch import polite

    monkeypatch.setattr(polite, "make", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a request")))
    boss = await _employer()
    out = await _find([boss])
    employer = await _get(boss)
    assert engine.asked == [] and out["asked"] == 0 and out["skipped"] == []
    assert employer.ats is None and "board_search" not in (employer.sources or {})


async def test_a_board_let_go_is_never_taken_again_from_a_search(engine):
    """Moved from the test of the old guess (`test_postings`): a board the employer let go (`forget`) stays let go."""
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _employer(board={"gone": [{"ats": SLUGSYS, "board": {"slug": "zephyrworks"}}]})
    engine.answers[f"{COMPANY} careers"] = [("https://jobs.slugsys.test/zephyrworks", "Zephyr Works")]
    await _find([boss])
    assert (await _get(boss)).ats is None
