"""A listing row's title is the title, and a job system's brand is not an employer (docs/PRD.md 28.9, 32.3l, 49.2).
Made-up data only."""

import re
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import ats
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.browser.recipes import html_run as html_recipe
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.judged import ROLES
from app.jobsearch.models import JobPosting, Opportunity, RoleRank
from app.jobsearch.pipeline import from_posting as role_from_posting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import raw_copies
from app.jobsearch.research import rank
from app.sites import registry, skills
from tests.sites.builders import SYSTEM_A, SYSTEM_B, board_link, posting_link
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

NOW = datetime(2026, 10, 20, 5, 0, tzinfo=UTC)
HOST = "careers.example.test"
PAGE = f"https://{HOST}/openings"


async def _by_html(html: str) -> Listing:
    """The page read by a recorded html recipe, as the night reads it."""
    return await html_recipe.run(_fetcher(html), skills.HtmlRecipe(kind="html", url=PAGE, links="a.job", row="li"))


async def _by_list_page(html: str) -> Listing:
    """The same page read by a learned list page, as the night reads it."""
    return await skills.run_recipe(_fetcher(html), {"kind": "list_page", "url": PAGE, "link_pattern": "/job/"})


def _fetcher(html: str) -> Fetcher:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(200, text=html)

    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0)


def _page(inside: str, path: str = "/job/springdale/programs-director/4123") -> str:
    return f'<ul><li><a class="job" href="{path}">{inside}</a></li></ul>'


READERS = pytest.mark.parametrize("read", [_by_html, _by_list_page])


@READERS
@pytest.mark.parametrize("inside", [
    "<span>Programs Director</span><span>Springdale</span><span>Full-time</span>",
    "<div><span>Programs Director</span><span>Springdale</span></div><span>Full-time</span>",
    "Programs Director <span>Springdale</span><span>Full-time</span>",
])
async def test_a_link_that_opens_with_the_title_in_its_address_is_cut_to_that_part(read, inside):
    (posting,) = (await read(_page(inside))).postings
    assert posting["title"] == "Programs Director"


@READERS
async def test_a_heading_inside_the_link_is_the_title_wherever_it_stands(read):
    html = _page("<span>New</span><h3>Programs Director</h3><span>Springdale</span>", "/job/1")
    (posting,) = (await read(html)).postings
    assert posting["title"] == "Programs Director"


@READERS
@pytest.mark.parametrize("heading", ["Acme Corp", "Executive Office", "Developer Relations",
                                     "Teacher Retirement System"])
async def test_a_part_that_says_the_addresss_title_exactly_wins_over_a_heading_that_does_not(read, heading):
    (posting,) = (await read(_page(f"<h4>{heading}</h4><p>Data Lead</p>", "/job/data-lead/1"))).postings
    assert posting["title"] == "Data Lead"


@pytest.mark.parametrize(("part", "path"), [
    ("Head of Sales", "/job/head-of-sales/1"), ("Scrum Master", "/job/scrum-master/1"),
    ("Product Owner", "/job/product-owner/1"), ("Head of Sales, Springdale", "/job/head-of-sales/1")])
async def test_an_employer_as_the_heading_is_no_title_when_the_address_says_another_part(part, path):
    (posting,) = (await _by_list_page(_page(f"<h4>Acme Corp</h4> <p>{part}</p>", path))).postings
    assert posting["title"] == f"Acme Corp {part}"


@READERS
@pytest.mark.parametrize("path", ["/job/head-of-sales/1", "/job/1"])
async def test_a_heading_the_address_says_or_does_not_speak_against_is_the_title(read, path):
    (posting,) = (await read(_page("<h3>Head of Sales</h3><p>Springdale</p>", path))).postings
    assert posting["title"] == "Head of Sales"


@READERS
@pytest.mark.parametrize(("inside", "path"), [
    ("<h3>Programs Director</h3><p>New York</p>", "/job/new-york/123"),
    ("<h3>Programs Director</h3><h4>New York</h4>", "/job/new-york/123"),
    ("<h3>Programs Director</h3><p>Human Resources</p>", "/job/human-resources/123"),
])
async def test_a_place_or_a_team_in_the_address_never_wins_over_the_heading(read, inside, path):
    (posting,) = (await read(_page(inside, path))).postings
    assert posting["title"] == "Programs Director"


@READERS
@pytest.mark.parametrize(("inside", "path"), [
    ("<span>Programs Director</span> <span>New York</span>", "/job/new-york/123"),
    ("<span>New York</span> <span>Programs Director</span>", "/job/new-york/123"),
    ("<span>Recruiter</span> <span>Human Resources</span>", "/job/human-resources/4123"),
    ("<span>Human Resources</span> <span>Recruiter</span>", "/job/human-resources/4123"),
    ("<span>Engineering</span> <span>Programs Director</span>", "/job/engineering/4123"),
    ("<span>Developer Relations</span> <span>Programs Director</span>", "/job/developer-relations/4123"),
])
async def test_a_place_or_a_team_in_the_address_never_becomes_the_title(read, inside, path):
    (posting,) = (await read(_page(inside, path))).postings
    assert posting["title"] == re.sub("<[^>]+>", "", inside)


async def test_a_team_printed_as_the_heading_above_the_title_does_not_become_the_title():
    (posting,) = (await _by_list_page(_page("<h4>Human Resources</h4> <p>Recruiter</p>",
                                            "/job/human-resources/4123"))).postings
    assert posting["title"] == "Human Resources Recruiter"


@READERS
@pytest.mark.parametrize(("inside", "path"), [
    ("Programs Director", "/job/programs-director-4123"),
    ('<span class="sr-only">Job Title</span> <span>Programs Director</span>', "/job/programs-director/4123"),
    ("<span>Springdale</span> <span>Programs Director</span> <span>Full-time</span>", "/job/programs-director/4123"),
    ("<b>Senior</b> Programs Director <i>West</i>", "/job/senior-programs-director-west"),
    ("<b>Senior</b> Programs Director <i>West</i>", "/job/programs-director"),  # an address that leaves words out
    ("<span>Job Title</span> <span>Programs Director</span>", "/job/1"),  # an address that says no title
])
async def test_a_link_with_no_part_that_is_surely_the_title_keeps_its_whole_words(read, inside, path):
    (posting,) = (await read(_page(inside, path))).postings
    assert posting["title"] == re.sub("<[^>]+>", "", inside)


def _unchanged(held: str, read: str, *, title_cut: bool = True) -> bool:
    """Whether a posting held with one title (and a copy made from it) and read with another is no change of it."""
    row = raw_copies.Held(uuid.uuid4(), raw_copies.ITEM, "x",
                          raw_copies.snapshot({"title": held, "url": PAGE}, "Initech"))
    return raw_copies.unchanged([row], raw_copies.snapshot({"title": read, "url": PAGE}, "Initech"), {row.id},
                                title_cut=title_cut)


@pytest.mark.parametrize("held", [
    "Programs Director Springdale", "Programs Director Posted 2 days ago", "Programs Director - Full-time",
    "Programs DirectorSpringdaleFull-time",  # what a page whose parts have no space between them was read as
    "Programs Director", "programs director Springdale"])
def test_a_title_that_opens_the_held_one_with_more_after_it_is_a_cut(held):
    assert _unchanged(held, "Programs Director")


@pytest.mark.parametrize(("held", "read"), [
    ("Engineer II", "Engineer I"), ("Engineer II", "Engineer"), ("Engineer 2", "Engineer"),
    ("Engineer III Springdale", "Engineer II"), ("Engineering Lead", "Engineer"),
    ("Data Engineer Manager", "Data Engineer"),
    ("Senior Programs Director", "Programs Director"), ("Assistant Manager Full-time", "Manager"),
    ("Programs Director", "Programs Director Springdale")])
def test_a_title_the_site_changed_is_a_change_though_its_letters_are_in_the_held_one(held, read):
    assert not _unchanged(held, read)


def _item(url: str, name: str):
    listing = SimpleNamespace(postings=[{"ext_id": "1", "title": "Lead", "url": url}])
    (item,) = postings._listed(listing, company=name, company_from_postings=True)
    return item


def _system_name() -> str:
    return next(r.name for r in registry.current().runbooks if r.key == SYSTEM_A)


async def test_a_company_that_is_only_a_job_systems_brand_is_named_by_the_link_instead(js):
    async with db.session_factory()() as session:
        for brand in (_system_name(), _system_name().upper()):
            item = _item(board_link(SYSTEM_A, "acme-labs"), brand)
            await postings._named_by_link(session, OWNER, [item], True)
            assert item.name == "Acme Labs"


@pytest.mark.parametrize("link", ["https://remoteboard.test/job/lead", "https://jobs.acme.test/openings/1"])
async def test_an_employer_that_is_a_job_systems_vendor_keeps_its_name_on_any_other_host(js, link):
    async with db.session_factory()() as session:
        item = _item(link, _system_name())
        await postings._named_by_link(session, OWNER, [item], True)
        assert item.name == _system_name()


async def test_a_vendors_name_on_another_job_systems_host_stands(js):
    async with db.session_factory()() as session:
        item = _item(board_link(SYSTEM_B, "acme-labs"), _system_name())
        await postings._named_by_link(session, OWNER, [item], True)
        assert item.name == _system_name()


async def test_a_job_systems_own_careers_board_keeps_the_brand_as_its_company(js):
    brand = _system_name()
    async with db.session_factory()() as session:
        item = _item(board_link(SYSTEM_A, re.sub(r"[^a-z0-9]", "", brand.lower())), brand)
        await postings._named_by_link(session, OWNER, [item], True)
        assert item.name == brand


async def test_a_brand_named_posting_whose_link_names_no_customer_keeps_its_name(js):
    root = "https://" + ats.SYSTEMS[SYSTEM_A].domains[0] + "/help"
    async with db.session_factory()() as session:
        item = _item(root, _system_name())
        await postings._named_by_link(session, OWNER, [item], True)
        assert item.name == _system_name()


async def test_a_company_the_posting_names_that_is_not_a_brand_is_left_alone(js):
    async with db.session_factory()() as session:
        item = _item(board_link(SYSTEM_A, "acme-labs"), "Initech")
        await postings._named_by_link(session, OWNER, [item], True)
        assert item.name == "Initech"


def _listing(title: str):
    row = {"ext_id": "9", "title": title, "location": "Remote", "work_mode": "remote", "comp": None, "comp_min": None,
           "comp_max": None, "posted": "2026-10-01", "url": posting_link(SYSTEM_A, "globex", 9), "apply_url": None,
           "text": "About the role.", "department": None}
    return type("L", (), {"postings": [row], "truncated": False, "note": None, "asked": None})()


async def test_a_reread_of_the_same_link_with_a_shorter_title_keeps_the_posting_and_its_role(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        site = await employers.find_or_make(session, OWNER, "Initech")
        for title in ("Programs Director Springdale Full-time", "Programs Director"):
            counts = dict.fromkeys(("seen", "new", "closed", "reopened"), 0)
            await postings.store(session, OWNER, _listing(title), source_id=site.id, ats_name=EXAMPLE_SYSTEM,
                                 company="Initech", now=NOW, counts=counts, company_from_postings=True)
            if title.endswith("Full-time"):
                assert counts["new"] == 1
                (made,) = (await session.scalars(select(JobPosting))).all()
                made.filtered_at, made.route = NOW, ROLES  # the filter judged it: a role is made from it
                await session.flush()
                await role_from_posting.make_roles(session, OWNER)
                (role,) = (await session.scalars(select(Opportunity))).all()
                held = (role.id, role.title, role.match_key)
            else:
                assert counts["new"] == 0, "a shorter title is no new posting"
        (posting,) = (await session.scalars(select(JobPosting))).all()
        assert posting.title == "Programs Director"
        (role,) = (await session.scalars(select(Opportunity))).all()
        assert (role.id, role.title, role.match_key) == held and posting.opportunity_id == role.id


WORDS = "Lead the programs team, run the weekly review and own its budget. " * 20


async def _store(session, listing, site, *, company: str, reader: str) -> None:
    await postings.store(session, OWNER, listing, source_id=site.id, ats_name=ats.JOB_SITE, company=company, now=NOW,
                         counts=dict.fromkeys(("seen", "new", "closed", "reopened"), 0), company_from_postings=True,
                         reader=reader)


async def _ranked(session) -> tuple[JobPosting, int]:
    """The one posting read so far is given its whole text and a role in First Impression that is ranked."""
    (posting,) = (await session.scalars(select(JobPosting))).all()
    posting.filtered_at, posting.route = NOW, ROLES
    await session.flush()
    await raw_copies.keep_text(session, posting, WORDS)
    await role_from_posting.make_roles(session, OWNER)
    (role,) = (await session.scalars(select(Opportunity))).all()
    role.status = "first_impression"
    version = (await rank.ensure_profile(session, OWNER)).version
    await session.flush()
    assert len(await rank.unranked(session, OWNER, version)) == 1, "a role of this kind is the ranker's to rank"
    session.add(RoleRank(owner=OWNER, role_id=role.id, cleansed_id=posting.current_cleansed_id, profile_version=version,
                         fit=70, why="x"))
    await session.flush()
    return posting, version


@READERS
async def test_a_title_cut_out_of_the_one_held_makes_no_new_copy_and_no_new_rank(js, read):
    """The posting was read before its title was cut to the title alone: the index takes the title, and the copy the
    rank was made from stays."""
    now_read = await read(_page("<span>Programs Director</span> <span>Springdale</span> <span>Posted today</span>"))
    (after,) = now_read.postings
    glued = {**after, "title": "Programs Director Springdale Posted 2 days ago"}
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        site = await employers.find_or_make(session, OWNER, "Initech")
        await _store(session, Listing([_posting(raw={**after.raw, "title": glued["title"]}, **glued)]), site,
                     company="Initech", reader="recipe")
        posting, version = await _ranked(session)
        copy = posting.current_cleansed_id
        await _store(session, now_read, site, company="Initech", reader="recipe")
        await session.refresh(posting)
        assert posting.title == "Programs Director" and posting.current_cleansed_id == copy
        assert await rank.unranked(session, OWNER, version) == []


async def test_a_title_the_site_changed_itself_still_makes_a_new_copy(js):
    before, after = [await _by_list_page(_page(t)) for t in ("Senior Programs Director", "Programs Director")]
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        site = await employers.find_or_make(session, OWNER, "Initech")
        await _store(session, before, site, company="Initech", reader="recipe")
        _posting_read, version = await _ranked(session)
        await _store(session, after, site, company="Initech", reader="recipe")
        assert len(await rank.unranked(session, OWNER, version)) == 1


#: A job system that gives each customer a host of its own, one name before its domain (the runbooks' own word).
BY_HOST = next(s for s in ats.SYSTEMS.values() if s.customer_host and (found := ats.parse(
    f"https://careers-acme.{s.domains[0]}/jobs/1/lead/job")) and found.board and set(found.board.parts) == {"host"})


@pytest.mark.parametrize(("host", "name"), [
    ("acme", "Acme"), ("careers-acme", "Acme"),
    ("careers", None),  # the vendor's own
    ("west-acme", None),  # a part of a customer's: which word is the customer cannot be told
    ("acme.fa.us2", None),  # a code under a region of the system's
    ("ac009", None),  # a code
])
def test_a_customers_own_host_under_a_job_system_names_the_customer(host, name):
    assert ats.customer_name(f"https://{host}.{BY_HOST.domains[0]}/jobs/1/lead/job") == name


async def test_a_brand_named_posting_on_a_customers_host_is_named_by_the_host(js):
    item = _item(f"https://careers-acme.{BY_HOST.domains[0]}/jobs/1/lead/job", BY_HOST.name)
    async with db.session_factory()() as session:
        await postings._named_by_link(session, OWNER, [item], True)
    assert item.name == "Acme"


async def test_a_posting_kept_under_the_brand_makes_no_new_copy_and_no_new_rank_when_the_link_names_it(js):
    def listing(applicants: int) -> Listing:
        fields = {"ext_id": "1", "title": "Programs Director",
                  "url": f"https://careers-acme.{BY_HOST.domains[0]}/jobs/1/lead/job"}
        return Listing([_posting(raw={**fields, "applicants": applicants}, **fields)])

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        site = await employers.find_or_make(session, OWNER, "Initech")
        # As it was kept before the link named it: under the brand.
        await postings.store(session, OWNER, listing(1), source_id=site.id, ats_name=ats.JOB_SITE, company=BY_HOST.name,
                             now=NOW, counts=dict.fromkeys(("seen", "new", "closed", "reopened"), 0), reader="recipe")
        posting, version = await _ranked(session)
        copy = posting.current_cleansed_id
        await _store(session, listing(2), site, company=BY_HOST.name, reader="recipe")
        await session.refresh(posting)
        assert posting.company == BY_HOST.name and posting.current_cleansed_id == copy
        assert await rank.unranked(session, OWNER, version) == []
