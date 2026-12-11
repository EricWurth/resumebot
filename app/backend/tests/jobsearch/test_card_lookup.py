"""A role with a title and a company but no link is looked up on the web for its employer's own site (docs/PRD.md
32.3, the owner 2026-12-03). The owner's search engine is a fake; no network. Every employer, host and title is made
up."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import engine_search
from app.jobsearch.models import ADDED_LINK, Employer, Opportunity
from app.jobsearch.postings import card_lookup
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.work import hours as night
from app.jobsearch.work import schedule_gate
from tests.support import OWNER, save_settings, ticked_except

NOW = datetime.now(UTC)
ENGINE = "http://engine.example.test/search"
COMPANY, TITLE = "Zephyr Works", "Programs Director"


@pytest.fixture
def engine(js, monkeypatch):
    """The engine's answers by query (a list of `(url, title)`); every query asked is kept."""
    asked: list[str] = []
    answers: dict[str, list] = {}

    async def search(address, query, **kw):
        asked.append(query)
        rows = answers.get(query, [])
        return None if rows is None else [{"url": u, "title": t} for u, t in rows]

    monkeypatch.setattr(engine_search, "search", search)
    search.asked, search.answers = asked, answers  # type: ignore[attr-defined]
    return search


async def _card(company=COMPANY, title=TITLE, *, link=None, apply_url=None, board_url=None, slug="role-1",
                named=None, **employer):
    async with db.session_factory()() as session:
        boss = await employers.find_or_make(session, OWNER, named or company)
        for key, value in employer.items():
            setattr(boss, key, value)
        session.add(Opportunity(
            owner=OWNER, slug=slug, company=company, title=title, match_key=f"{company}|{title}", origin="scout",
            status=stages.FOLLOWUP_NEEDED, found=date(2026, 11, 20), url=link, apply_url=apply_url,
            board_url=board_url, sourced_at=None, created_at=NOW, employer_id=boss.id))
        await session.commit()
        return boss.id


async def _employer(employer_id) -> Employer:
    async with db.read_session_factory()() as session:
        return await session.get(Employer, employer_id)


async def _role(slug="role-1") -> Opportunity:
    async with db.read_session_factory()() as session:
        return await session.scalar(select(Opportunity).where(Opportunity.slug == slug))


async def test_the_company_and_careers_finds_the_employers_careers_site(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = [("https://www.zephyrworks.test/careers", "Careers - Zephyr Works")]
    assert await card_lookup.lookup_cards(OWNER) == 1
    employer = await _employer(boss)
    assert employer.careers_url == "https://www.zephyrworks.test/careers"
    assert employer.sources["careers_url"]["source"] == "found by a search of the web"
    assert employer.sources["card_lookup"]["outcome"] == "found"
    assert engine.asked == [f"{COMPANY} careers"]


@pytest.mark.parametrize("host", ["www.jobhub-aggregator.test", "boards.example.test"])
async def test_a_job_board_or_an_avoided_host_is_not_learned(engine, host):
    from app.sites.models import Site
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://www.jobhub-aggregator.test/", kind="board", list_name="search",
                         created_at=NOW))
        session.add(Site(owner=OWNER, url="https://boards.example.test/", kind="board", list_name="avoid",
                         created_at=NOW))
        await session.commit()
    engine.answers[f"{COMPANY} careers"] = [(f"https://{host}/zephyr-works/jobs", "Zephyr Works jobs")]
    await card_lookup.lookup_cards(OWNER)
    assert (await _employer(boss)).careers_url is None
    assert (await _employer(boss)).sources["card_lookup"]["outcome"] == "none"


async def test_a_result_that_holds_no_part_of_the_companys_name_is_not_learned(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = [("https://www.unrelated-company.test/careers", "Careers")]
    await card_lookup.lookup_cards(OWNER)
    assert (await _employer(boss)).careers_url is None


async def test_two_different_sites_that_fit_equally_are_ambiguous_and_nothing_is_learned(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = [("https://www.zephyrworks.test/careers", "A"),
                                             ("https://www.zephyr-works.example/jobs", "B")]
    await card_lookup.lookup_cards(OWNER)
    employer = await _employer(boss)
    assert employer.careers_url is None
    assert employer.sources["card_lookup"]["outcome"] == "ambiguous"
    assert engine.asked == [f"{COMPANY} careers"], "no second query after an ambiguous answer"


async def test_the_same_domain_on_two_hosts_is_one_site(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = [("https://careers.zephyrworks.test/", "A"),
                                             ("https://www.zephyrworks.test/about", "B")]
    await card_lookup.lookup_cards(OWNER)
    assert (await _employer(boss)).careers_url == "https://careers.zephyrworks.test/"


async def test_a_careers_site_the_owner_set_is_never_touched(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card(careers_url="https://mine.example.test/jobs")
    engine.answers[f"{COMPANY} careers"] = [("https://www.zephyrworks.test/careers", "A")]
    assert await card_lookup.lookup_cards(OWNER) == 0
    assert (await _employer(boss)).careers_url == "https://mine.example.test/jobs"
    assert engine.asked == []


async def test_an_owner_cleared_careers_site_is_never_filled(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card(owner_fields=["careers_url"])
    engine.answers[f"{COMPANY} careers"] = [("https://www.zephyrworks.test/careers", "A")]
    await card_lookup.lookup_cards(OWNER)
    assert (await _employer(boss)).careers_url is None and engine.asked == []


async def test_the_second_query_runs_only_when_the_first_gives_nothing(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} {TITLE}"] = [("https://www.zephyrworks.test/careers/programs", "Zephyr Works")]
    await card_lookup.lookup_cards(OWNER)
    assert engine.asked == [f"{COMPANY} careers", f"{COMPANY} {TITLE}"]
    assert (await _employer(boss)).careers_url == "https://www.zephyrworks.test/careers/programs"


async def test_a_single_posting_on_the_employers_own_domain_sources_the_role(engine, monkeypatch):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    link = "https://www.zephyrworks.test/careers/positions/programs-director-4411"
    engine.answers[f"{COMPANY} {TITLE}"] = [(link, "Programs Director - Zephyr Works")]
    assert await card_lookup.lookup_cards(OWNER) >= 1
    role = await _role()
    assert role.source_url == link and role.source_kind == "employer" and role.sourced_at is not None
    assert (await _employer(boss)).sources["card_lookup"]["outcome"] == "found"


async def test_a_posting_that_is_another_jobs_is_not_taken_as_the_roles_source(engine, monkeypatch):
    await save_settings(OWNER, search_engine_url=ENGINE)
    await _card()
    link = "https://www.zephyrworks.test/careers/positions/chef-77"

    async def another(session, role, url, page, fetch):
        return "another job", {}

    monkeypatch.setattr(sourcing, "_another_job", another)
    engine.answers[f"{COMPANY} {TITLE}"] = [(link, "Chef - Zephyr Works")]
    await card_lookup.lookup_cards(OWNER)
    assert (await _role()).sourced_at is None


@pytest.mark.parametrize("held", [{"link": "https://x.example.test/p/1"}, {"apply_url": "https://x.example.test/a"},
                                  {"board_url": "https://x.example.test/b"}])
async def test_a_role_with_any_link_is_never_searched(engine, held):
    await save_settings(OWNER, search_engine_url=ENGINE)
    await _card(**held)
    await card_lookup.lookup_cards(OWNER)
    assert engine.asked == []


async def test_a_role_added_by_its_link_is_never_searched(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    await _card(company=ADDED_LINK, named=COMPANY)
    await card_lookup.lookup_cards(OWNER)
    assert engine.asked == []


async def test_an_employer_is_searched_once_a_day(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    await card_lookup.lookup_cards(OWNER)
    first = len(engine.asked)
    await card_lookup.lookup_cards(OWNER)
    assert len(engine.asked) == first
    async with db.session_factory()() as session:
        employer = await session.get(Employer, boss)
        mark = employer.sources["card_lookup"]
        employer.sources = {**employer.sources, "card_lookup": {**mark, "at": (NOW - timedelta(days=2)).isoformat()}}
        await session.commit()
    await card_lookup.lookup_cards(OWNER)
    assert len(engine.asked) == 2 * first


async def test_a_search_with_no_answer_writes_nothing_and_ends_the_pass(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = None
    assert await card_lookup.lookup_cards(OWNER) == 0
    assert "card_lookup" not in ((await _employer(boss)).sources or {})
    assert engine.asked == [f"{COMPANY} careers"]


async def test_a_second_search_with_no_answer_writes_nothing_and_the_employer_is_tried_again(engine):
    await save_settings(OWNER, search_engine_url=ENGINE)
    boss = await _card()
    engine.answers[f"{COMPANY} careers"] = []  # answered, nothing usable
    engine.answers[f"{COMPANY} {TITLE}"] = None  # the engine gave no answer
    assert await card_lookup.lookup_cards(OWNER) == 0
    assert "card_lookup" not in ((await _employer(boss)).sources or {}), "no answer is not a 'none' kept for a day"


async def test_a_blank_setting_makes_no_request_and_hands_the_employer_to_the_scout_once(engine):
    boss = await _card(sources={"board_asked": {"at": NOW.isoformat()}})
    assert await card_lookup.lookup_cards(OWNER) == 0
    employer = await _employer(boss)
    assert engine.asked == []
    assert "board_asked" not in employer.sources, "the scout is handed the employer again"
    assert employer.sources["card_lookup"]["outcome"] == "scout"
    async with db.session_factory()() as session:  # asked again once: a later pass leaves a new answer alone
        (await session.get(Employer, boss)).sources = {**employer.sources, "board_asked": {"at": NOW.isoformat()}}
        await session.commit()
    await card_lookup.lookup_cards(OWNER)
    assert "board_asked" in (await _employer(boss)).sources


# --- when it runs ---------------------------------------------------------------------------------------------------


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []

    async def boards(owner):
        return 0

    async def cards(owner):
        calls.append(owner)
        return 0

    monkeypatch.setattr(sourcing, "lookup_own_boards", boards)
    monkeypatch.setattr(card_lookup, "lookup_cards", cards)
    return calls


async def test_it_runs_in_a_ticked_hour_of_the_follow_up_grid(js, monkeypatch, started):
    monkeypatch.setattr(night, "in_ticked", ticked_except())
    await sourcing._own_board_lookup_safely(OWNER)
    assert started == [OWNER]


async def test_it_does_not_run_outside_the_follow_up_grid(js, monkeypatch, started):
    monkeypatch.setattr(night, "in_ticked", ticked_except("followup"))
    await sourcing._own_board_lookup_safely(OWNER)
    assert started == []


async def test_it_does_not_run_while_search_activity_is_paused(js, monkeypatch, started):
    monkeypatch.setattr(night, "in_ticked", ticked_except())
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER)
        await session.commit()
    await sourcing._own_board_lookup_safely(OWNER)
    assert started == []
