"""More employers' job systems are looked for (the owner, 2026-12-03: "yes" to looking up more employers' job systems so
the code-only title match can read more; docs/PRD.md 32.3e, 32.6): the employers of the roles in Followup needed that
are still worth chasing are widened into the night's careers-page reads and looks, most roles first, under the same
caps and the same never-list; a board the owner marked for page-browser reads is never asked by a plain request.
Made-up names and hosts only; nothing is sent or opened."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import resolve, waiting
from app.jobsearch.fetch import engine_search, host_stops, polite
from app.jobsearch.models import Employer, Opportunity
from app.jobsearch.postings import person_read
from app.jobsearch.states import FetchKind
from app.sites import registry, where
from app.sites.models import Site
from app.timeutil import owner_today
from tests.jobsearch import test_look_for_system as look_tests
from tests.jobsearch.example_world import example_world  # noqa: F401
from tests.support import OWNER, PROFILE, load_profile, save_settings

browser = look_tests.browser  # the page-browser fake of the look tests
pytestmark = pytest.mark.usefixtures("example_world")
NOW = datetime.now(UTC)
FRESH_PASS = {"id": "must-freshness", "kind": "job_fact", "section": "posting", "fact": "posted_days", "op": "<=",
              "value": 15}


def _careers(name: str) -> str:
    return f"https://careers.{name.lower()}.example/jobs"


async def _world(session) -> None:
    gates = {**PROFILE["gates"], "other": [*PROFILE["gates"]["other"], FRESH_PASS]}
    await load_profile(session, OWNER, gates=gates)


async def _employer(session, name: str, roles: int = 1, *, age: int = 2, site: bool = True, **fields) -> Employer:
    """An employer with a careers page (and the app's off site there), holding `roles` roles in Followup needed."""
    fields = {"aliases": [], "offices": [], "sectors": [], "events": [], "sources": {}, "owner_fields": [],
              "careers_url": _careers(name), **fields}
    employer = Employer(owner=OWNER, key=name.lower(), name=name, **fields)
    session.add(employer)
    await session.flush()
    if site and employer.careers_url:
        session.add(Site(owner=OWNER, url=employer.careers_url, kind="employer", employer_id=employer.id, on=False,
                         created_at=NOW))
    for n in range(roles):
        title = f"Director of Programs {n}"
        session.add(Opportunity(
            owner=OWNER, slug=f"{name}-{n}".lower(), company=name, title=title, fit=3, origin="scout",
            match_key=f"{name}|{title}".lower(), status=stages.FOLLOWUP_NEEDED, employer_id=employer.id,
            posted=owner_today() - timedelta(days=age), found=owner_today()))
    await session.flush()
    return employer


async def _held(session) -> dict:
    return await waiting.of_held_roles(session, OWNER)


async def test_employers_of_chaseable_followup_roles_come_largest_first(js):
    async with db.session_factory()() as session:
        await _world(session)
        few = await _employer(session, "Acme", roles=1)
        many = await _employer(session, "Zenith", roles=2)
        await session.commit()
        assert list(await _held(session)) == [many.id, few.id]
        assert (await _held(session))[many.id] == 2


async def test_an_employer_of_an_old_role_is_not_wanted(js):
    async with db.session_factory()() as session:
        await _world(session)
        await _employer(session, "Oldco", age=40)
        fresh = await _employer(session, "Freshco")
        await session.commit()
        assert list(await _held(session)) == [fresh.id]


async def test_an_employer_whose_job_system_is_known_is_not_wanted(js):
    async with db.session_factory()() as session:
        await _world(session)
        await _employer(session, "Knownco", ats="feedsys", board={"slug": "knownco"})
        await session.commit()
        assert await _held(session) == {}


async def test_an_employer_with_no_followup_role_is_not_wanted(js):
    async with db.session_factory()() as session:
        await _world(session)
        employer = await _employer(session, "Movedco")
        await session.execute(update(Opportunity).where(Opportunity.employer_id == employer.id).values(
            status=stages.SECOND_IMPRESSION))
        await session.commit()
        assert await _held(session) == {}


@pytest.mark.parametrize("how", ["gated", "refused", "no_site", "no_address", "avoided", "stopped", "own_browser",
                                 "forbids", "off_by", "decided"])
async def test_the_never_list_keeps_an_employer_out(js, monkeypatch, how):
    more = {"gated": True} if how == "gated" else {"fetch_kind": FetchKind.REFUSED} if how == "refused" else {}
    more |= {"careers_url": None} if how == "no_address" else {}
    async with db.session_factory()() as session:
        await _world(session)
        employer = await _employer(session, "Blockedco", site=how != "no_site", **more)
        if how in ("off_by", "decided"):
            row = await session.get(Site, (await session.scalars(
                Site.__table__.select().with_only_columns(Site.id).where(Site.employer_id == employer.id))).first())
            row.off_by, row.turned_on_at = ("app", None) if how == "off_by" else (None, NOW)
        if how == "avoided":
            await where.add(session, OWNER, employer.careers_url, list_name="avoid")
        await session.commit()
        if how == "stopped":
            monkeypatch.setattr(host_stops, "stopped_reason", lambda url, now=None: "stopped")
        if how == "own_browser":
            monkeypatch.setattr(type(registry.current()), "own_browser", lambda self, address: True)
        if how == "forbids":
            monkeypatch.setattr(type(registry.current()), "verdict", lambda self, host: "forbids")
        assert await _held(session) == {}


async def test_a_count_says_how_many_employers_of_held_roles_have_no_system(js):
    async with db.session_factory()() as session:
        await _world(session)
        await _employer(session, "Anyco")
        await _employer(session, "Otherco", roles=3, careers_url=None)  # no address: counted, though never looked at
        await _employer(session, "Knownco", ats="feedsys", board={"slug": "k"})
        await session.commit()
        assert await waiting.count_without_system(session, OWNER) == 2


async def test_resolve_links_widens_the_careers_reads_and_looks_to_those_employers_largest_first(js, monkeypatch):
    from app.jobsearch import actions

    async with db.session_factory()() as session:
        await _world(session)
        few = await _employer(session, "Acme", roles=1)
        many = await _employer(session, "Zenith", roles=2)
        await session.commit()
        ids = (few.id, many.id)
    seen: dict = {}

    async def pages(session, owner, fetch, limit=None, only=None):
        seen["pages"] = (limit, set(only))
        return {"read": 0, "found": {}, "refused": {}}

    async def whole(session, owner, fetch, limit=20, only=None):
        seen["whole"] = set(only)
        return {"completed": 0}

    async def looks(session, owner, limit=None, only=None, go_on=None):
        seen["look"] = (limit, set(only), list(only))
        return {}

    class Fetch:
        async def close(self):
            pass

    monkeypatch.setattr(resolve, "from_pages", pages)
    monkeypatch.setattr(resolve, "complete_boards", whole)
    monkeypatch.setattr(resolve, "look", looks)
    monkeypatch.setattr(polite, "make", lambda: Fetch())
    async with db.session_factory()() as session:
        await actions.resolve_links(session, None, {"owner": OWNER})
        await session.commit()
    assert seen["pages"] == (actions.CAREERS_PAGES_A_NIGHT, set(ids))
    assert seen["whole"] == set(ids)
    assert seen["look"] == (actions.LOOKS_A_NIGHT, set(ids), [many.id, few.id])
    assert (actions.CAREERS_PAGES_A_NIGHT, actions.LOOKS_A_NIGHT) == (40, 20)


async def test_a_look_goes_to_the_employer_with_more_waiting_roles_before_a_earlier_named_one(js, browser):
    async with db.session_factory()() as session:
        few = await _employer(session, "Acme", roles=1)
        many = await _employer(session, "Zenith", roles=2)
        await session.flush()
        out = await resolve.look(session, OWNER, limit=1, only={many.id: 0, few.id: 1})
        assert out["looked"] == 1
        assert browser.opened == [_careers("Zenith")]
        assert resolve.LOOK in many.sources and resolve.LOOK not in (few.sources or {})


async def test_a_look_without_an_order_goes_by_name_as_before(js, browser):
    async with db.session_factory()() as session:
        await _employer(session, "Acme", roles=1)
        await _employer(session, "Zenith", roles=2)
        await session.flush()
        await resolve.look(session, OWNER, limit=1)
        assert browser.opened == [_careers("Acme")]


async def test_no_plain_request_goes_to_a_board_the_owner_marked_for_page_browser_reads(js, monkeypatch):
    await save_settings(OWNER, search_engine_url="http://engine.example.test/search")
    """`complete_boards` and `find_by_search` never ask the careers page or the feeds of a marked board's employer; an
    employer that is not marked is still asked (the control)."""
    asked: list[str] = []

    class Fetch:
        requests = 0
        refused_hosts: set = set()

        async def get(self, url, *a, **k):
            asked.append(url)
            raise polite.Refused("no")

        async def close(self):
            pass

    async def search(address, query, **kw):
        asked.append(query)
        return []

    monkeypatch.setattr(resolve.ats, "complete", lambda *a, **k: False)  # every known board is partial
    monkeypatch.setattr(engine_search, "search", search)
    monkeypatch.setattr(resolve, "awaiting_look", lambda employer: False)
    async with db.session_factory()() as session:
        marked = await _employer(session, "Markedco", ats="feedsys", board={"slug": "markedco"})
        person_read.set_mark(marked, True)
        plain = await _employer(session, "Plainco", ats="feedsys", board={"slug": "plainco"})
        unknown_marked = await _employer(session, "Unknownmarked")
        person_read.set_mark(unknown_marked, True)
        await _employer(session, "Unknownplain")
        await session.flush()
        monkeypatch.setattr(resolve.adapters, "ADAPTERS", {"feedsys": object()})
        out = await resolve.complete_boards(session, OWNER, Fetch())
        assert out["partial"] == 1, "only the employer that is not marked"
        await resolve.find_by_search(session, OWNER)
    assert asked == [_careers("Plainco"), "Unknownplain careers"]
    del plain
