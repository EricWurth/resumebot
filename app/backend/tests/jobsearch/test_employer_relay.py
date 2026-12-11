"""A job board that relays another company's role is gated out (the owner, 2026-11-26: "do 2 as well, skip [that
board's] roles"; PRD 32.3d): an employer whose address is a job board's front page names no company the role can be
found at, so a role of it is stopped with a plain reason, moved by the re-gate and taking no place. Everything here is
made up; no board is named (`.test` hosts)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from app import db
from app.jobsearch import stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import regate, relay, sift
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.pipeline import deck
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import employer as employer_research
from app.sites.models import Site
from app.trail import service as trail
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401  (the fixture)
from tests.jobsearch.test_gating import rules_for, who
from tests.jobsearch.test_regate import TODAY, gates, posting, role
from tests.support import OWNER, load_profile

pytestmark = pytest.mark.usefixtures("the_clock_says_noon", "made_up_boards")

BOARD_LINK = "https://boardone.test/view/123"
OWN_LINK = "https://careers.acme.test/jobs/7"


def employer(**more) -> Employer:
    return Employer(id=uuid.uuid4(), owner=OWNER, key="acme", name="Acme", **more)


def rules_of(emp: Employer) -> gating.Rules:
    return rules_for(rows=[emp])


def lines_of(emp: Employer, links=(BOARD_LINK, None)) -> list[gating.Line]:
    subject = who(company="Acme", employer=emp, links=links)
    return [line for line in gating.results(subject, rules_of(emp)) if line.id == relay.LINE]


def test_a_role_of_an_employer_whose_website_is_a_board_front_page_is_stopped_with_a_plain_reason():
    emp = employer(website="https://boardone.test/")
    stop = gating.check(who(company="Acme", employer=emp, links=(BOARD_LINK, None)), rules_of(emp))
    assert stop is not None and stop.gate_id == relay.LINE
    assert stop.says == "The employer is a job board that does not name the hiring company."
    assert stop.role_words == "The employer is a job board that does not name the hiring company (Acme)."


def test_a_website_written_without_a_scheme_or_with_www_counts_as_the_board_front_page():
    assert lines_of(employer(website="boardone.test")) and lines_of(employer(website="www.boardone.test/"))


def test_a_careers_address_that_is_a_board_front_page_counts_only_when_the_website_is_missing_or_the_boards():
    assert lines_of(employer(careers_url="https://boardone.test/"))
    assert lines_of(employer(website="https://boardone.test", careers_url="https://boardone.test/"))
    assert not lines_of(employer(website="https://acme.test", careers_url="https://boardone.test/"))


def test_a_board_page_that_is_not_its_front_page_is_no_relay():
    assert not lines_of(employer(website="https://boardone.test/company/acme"))
    assert not lines_of(employer(careers_url="https://boardone.test/jobs"))


def test_a_real_employer_is_not_a_relay():
    assert not lines_of(employer(website="https://acme.test", careers_url="https://acme.test/careers"))
    assert not lines_of(employer())


def test_an_employers_own_careers_page_on_a_registry_boards_host_is_no_relay():
    emp = employer(website="https://boardfour.test/careers/acme")
    subject = who(company="Acme", employer=emp, links=("https://boardfour.test/careers/acme/1", None))
    assert not [line for line in gating.results(subject, rules_for(rows=[emp])) if line.id == relay.LINE]


def test_a_role_with_a_link_off_the_boards_is_findable_and_never_stopped_as_a_relay():
    emp = employer(website="https://boardone.test/")
    assert lines_of(emp, links=(BOARD_LINK, None))
    assert not lines_of(emp, links=(OWN_LINK, BOARD_LINK))


async def test_an_owners_job_site_is_no_board_for_the_relay_test(js):
    """The owner lists a company's own careers page as a job site; its host must not make that company a relay."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(50_000))
        session.add_all([
            Employer(owner=OWNER, key="viaowner", name="Viaowner", website="https://owned-board.test/"),
            Site(owner=OWNER, url="https://owned-board.test/careers", kind="job_board", list_name="search",
                 created_at=datetime.now(UTC))])
        await session.commit()
    async with db.session_factory()() as session:
        rules = await gating.rules(session, OWNER)
    found = rules.index.find("Viaowner")
    assert found is not None and not relay.is_relay(found.website, found.careers_url)


async def test_the_kept_rules_rebuild_when_a_website_changes_and_not_for_an_unrelated_column(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(50_000))
        session.add(Employer(owner=OWNER, key="acme", name="Acme", website="https://acme.test/"))
        await session.commit()
    async with db.session_factory()() as session:
        first = await gating.rules(session, OWNER)
        assert (await gating.rules(session, OWNER)).index is first.index
        await session.execute(update(Employer).where(Employer.key == "acme").values(notes="no gate reads this"))
        await session.commit()
        assert (await gating.rules(session, OWNER)).index is first.index
        await session.execute(update(Employer).where(Employer.key == "acme").values(
            website="https://boardone.test/"))
        await session.commit()
        again = await gating.rules(session, OWNER)
    assert again.index is not first.index
    found = again.index.find("Acme")
    assert found is not None and relay.is_relay(found.website, None)


async def _relay_world(session) -> dict[str, Opportunity]:
    await load_profile(session, OWNER, gates=gates(50_000))
    emp = Employer(owner=OWNER, key="fabrikam", name="Fabrikam", website="https://boardone.test/")
    other = Employer(owner=OWNER, key="initech", name="Initech", website="https://initech.test/")
    session.add_all([emp, other])
    await session.flush()
    made = {
        "first": role("first", stages.FIRST_IMPRESSION, 100_000),
        "second": role("second", stages.SECOND_IMPRESSION, 100_000),
        "ready": role("ready", stages.READY_TO_LAUNCH, 100_000),
        "applied": role("applied", stages.APPLIED, 100_000),
        "moved": role("moved", stages.SECOND_IMPRESSION, 100_000),
        "other": role("other", stages.FIRST_IMPRESSION, 100_000, company="Initech", match_key="initech|lead other"),
    }
    for row in made.values():
        row.url = row.board_url = f"https://boardone.test/view/{row.slug}"
        row.employer_id = other.id if row.slug == "other" else emp.id
    session.add_all(made.values())
    await session.flush()
    await trail.record(session, OWNER, event="role_moved", sentence="You moved it.", actor="person",
                       link=("opportunity", made["moved"].id))
    return made


async def test_the_regate_moves_a_relays_roles_before_applied_and_leaves_held_and_other_roles(js):
    async with db.session_factory()() as session:
        await _relay_world(session)
        await session.commit()
    async with db.session_factory()() as session:
        report = await regate.run(session, OWNER, cause="a test", today=TODAY)
        await session.commit()
        rows = {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}
    assert report.roles_stopped == 3
    for slug in ("first", "second", "ready"):
        assert rows[slug].status == "gated_out" and rows[slug].screened_out_gate_id == relay.LINE, slug
        assert rows[slug].screened_out_reason == relay.SAYS.rstrip(".") + " (Fabrikam)."
    async with db.session_factory()() as session:
        left = {r.slug for r in await deck.own_site_candidates(session, OWNER)}
        researched = await employer_research.deck_research_ids(session, OWNER, 30)
    assert not left & {"first", "second", "ready"}, "a gated relay role takes no lookup"
    assert rows["first"].employer_id not in researched, "and its employer is not queued for the deck's research"
    assert rows["applied"].status == stages.APPLIED, "Applied is never moved"
    assert rows["moved"].status == stages.SECOND_IMPRESSION, "a role the owner moved by hand is held"
    assert rows["other"].status == stages.FIRST_IMPRESSION, "an unrelated employer's role is unchanged"


async def test_a_posting_of_the_relay_is_stopped_and_makes_no_role(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(50_000))
        fab = Employer(owner=OWNER, key="fabrikam", name="Fabrikam", website="https://boardone.test/")
        session.add(fab)
        await session.flush()
        session.add(posting(fab, "one", 100_000, url="https://boardone.test/view/one"))
        await session.flush()
        await sift.sift(session, OWNER, await profile_store.current(session, OWNER), now=datetime.now(UTC))
        await session.commit()
        got = (await session.scalars(select(JobPosting))).one()
        roles = (await session.scalars(select(Opportunity))).all()
    assert got.stop_gate_id == relay.LINE and not roles


async def test_correcting_the_employers_website_releases_the_stop(js):
    async with db.session_factory()() as session:
        await _relay_world(session)
        await session.commit()
    async with db.session_factory()() as session:
        await regate.run(session, OWNER, cause="a test", today=TODAY)
        await session.execute(update(Employer).where(Employer.key == "fabrikam").values(
            website="https://fabrikam.test/"))
        await session.commit()
    async with db.session_factory()() as session:
        await regate.run(session, OWNER, cause="the website was corrected", today=TODAY)
        await session.commit()
        rows = {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}
    assert rows["first"].status != "gated_out" and rows["second"].status != "gated_out"


# --- an employer that says it is a job board (2.37.1, PRD 32.3d) ---------------------------------------------------

RELAY_LINK = "https://fabrikam.test/go/9"
OWN_JOB = "https://jobs.fabrikam.test/open/4"
SAYS_BOARD = "Online job search and career services"


def board_employer(**more) -> Employer:
    return employer(website="https://acme.test", board_url="https://jobs.acme.test/", **more)


def test_an_employer_whose_industry_says_job_search_is_a_relay_when_no_link_is_on_its_own_system():
    emp = board_employer(industry=SAYS_BOARD)
    assert lines_of(emp, links=("https://acme.test/go/9", None))


def test_an_employer_whose_sector_says_job_listings_is_a_relay():
    assert lines_of(board_employer(industry="Software", sectors=["Recruiting", "Job listings"]),
                    links=("https://acme.test/go/9", None))


def test_an_industry_that_says_job_matching_is_a_relay_with_a_hyphen_or_a_space():
    for words in ("Online remote-job matching platform", "Recruitment and job-matching platform", "Job matching"):
        assert lines_of(board_employer(industry=words), links=("https://acme.test/go/9", None)), words


def test_a_staffing_or_recruiting_employer_is_no_relay():
    for words in ("Staffing and recruiting", "Recruiting software"):
        assert not lines_of(board_employer(industry=words, sectors=["Recruiting", "Staffing"]),
                            links=("https://acme.test/go/9", None)), words


def test_an_industry_that_only_mentions_jobs_in_another_sense_is_no_relay():
    assert not lines_of(board_employer(industry="Manufacturing that creates jobs in the region"),
                        links=("https://acme.test/go/9", None))


def test_the_relays_own_corporate_job_on_its_job_system_is_never_stopped():
    emp = board_employer(industry=SAYS_BOARD)
    assert not lines_of(emp, links=("https://jobs.acme.test/open/4", None))
    assert not lines_of(emp, links=("https://acme.test/go/9", "https://jobs.acme.test/open/4"))


def test_a_subject_with_no_link_at_all_is_left_alone_by_the_words_test():
    assert not lines_of(board_employer(industry=SAYS_BOARD), links=(None, None))


def test_a_path_on_a_shared_job_system_host_must_start_with_the_employers_own_board_path():
    mine, other = "https://ats.test/acme/jobs/3", "https://ats.test/other/jobs/3"
    board = "https://ats.test/acme"
    assert relay.on_own_system(board, mine)
    assert not relay.on_own_system(board, other)


async def test_the_kept_rules_rebuild_when_a_board_address_changes(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(50_000))
        session.add(Employer(owner=OWNER, key="acme", name="Acme", industry=SAYS_BOARD, board_url="https://a.test/x"))
        await session.commit()
    async with db.session_factory()() as session:
        first = await gating.rules(session, OWNER)
        await session.execute(update(Employer).where(Employer.key == "acme").values(board_url="https://b.test/x"))
        await session.commit()
        assert (await gating.rules(session, OWNER)).index is not first.index


async def test_the_regate_moves_a_job_search_employers_relayed_roles_and_keeps_its_own_jobs(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates(50_000))
        emp = Employer(owner=OWNER, key="fabrikam", name="Fabrikam", website="https://fabrikam.test/",
                       industry=SAYS_BOARD, sectors=["Job search"], board_url="https://jobs.fabrikam.test/")
        session.add(emp)
        await session.flush()
        made = {
            "first": role("first", stages.FIRST_IMPRESSION, 100_000),
            "second": role("second", stages.SECOND_IMPRESSION, 100_000),
            "ready": role("ready", stages.READY_TO_LAUNCH, 100_000),
            "applied": role("applied", stages.APPLIED, 100_000),
            "moved": role("moved", stages.SECOND_IMPRESSION, 100_000),
            "own": role("own", stages.FIRST_IMPRESSION, 100_000),
        }
        for row in made.values():
            row.employer_id = emp.id
            row.url = row.apply_url = f"{OWN_JOB}" if row.slug == "own" else f"{RELAY_LINK}{row.slug}"
        session.add_all(made.values())
        await session.flush()
        await trail.record(session, OWNER, event="role_moved", sentence="You moved it.", actor="person",
                           link=("opportunity", made["moved"].id))
        await session.commit()
    async with db.session_factory()() as session:
        report = await regate.run(session, OWNER, cause="a test", today=TODAY)
        await session.commit()
        rows = {r.slug: r for r in (await session.scalars(select(Opportunity))).all()}
    assert report.roles_stopped == 3
    for slug in ("first", "second", "ready"):
        assert rows[slug].status == "gated_out" and rows[slug].screened_out_gate_id == relay.LINE, slug
    assert rows["applied"].status == stages.APPLIED and rows["moved"].status == stages.SECOND_IMPRESSION
    assert rows["own"].status == stages.FIRST_IMPRESSION, "the board company's own corporate job stays"
