"""Defects of deep review 2 in the employer look, board find and research (items 8, 10, 18 to 21, 84, 86 to 90),
with the owner's rulings of 2026-12-07 for item 8 (docs/PRD.md 32.3b). Made-up hosts and names; no network."""

import uuid
from types import SimpleNamespace

import httpx
import pytest

from app import db
from app.jobsearch import actions
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve, waiting
from app.jobsearch.fetch import engine_search, polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.fit import comp
from app.jobsearch.models import Employer, Opportunity
from app.jobsearch.postings import card_lookup
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.research import employer as research_employer
from app.jobsearch.research import keep_current, settle
from app.jobsearch.research.analysis import EmployerFacts, _research
from app.sites import read_probe, registry, where
from tests.jobsearch import test_card_lookup as cards
from tests.jobsearch import test_keep_current as keep
from tests.jobsearch import test_resolve as resolving
from tests.jobsearch import test_settle as settling
from tests.jobsearch.example_world import FEEDSYS, SLUGSYS, example_world  # noqa: F401
from tests.support import OWNER, load_profile, save_settings


async def _noop(*_a, **_k):
    return None


async def _employer(session, name: str) -> Employer:
    found = await resolving._employer(session, name)
    assert found is not None
    return found


# --- item 18: the night's limit is not spent on a host whose pace is not known


async def test_the_looks_limit_is_not_spent_on_hosts_whose_pace_is_not_known(js, monkeypatch):
    from app.jobsearch.browser import camoufox

    rows = [SimpleNamespace(id=i, careers_url=f"https://c{i}.example.test/jobs") for i in range(4)]

    async def wanting(*_a, **_k):
        return rows

    async def held(*_a, **_k):
        return {}

    seen = []

    def banned(url, employer):
        seen.append(employer.id)
        raise RuntimeError("stop here")

    def pace(host):
        if host.startswith(("c0.", "c1.")):
            raise registry.RunbookUnavailable("no pace")
        return 0.0

    monkeypatch.setattr(camoufox, "installed", lambda: True)
    monkeypatch.setattr(resolve, "_wanting_look", wanting)
    monkeypatch.setattr(resolve, "held_boards", held)
    monkeypatch.setattr(resolve, "_look_ban", banned)
    monkeypatch.setattr(polite, "pace_of", pace)
    monkeypatch.setattr(resolve.db, "release_if_free", _noop)
    with pytest.raises(RuntimeError):
        await resolve.look(SimpleNamespace(), OWNER, limit=2)  # pyright: ignore[reportArgumentType]
    assert seen == [2], "the two places go to the two employers whose hosts can be loaded"


# --- item 19: a failed page is not the first asked every night


def _failing_pages(asked: list[str]) -> Fetcher:
    """Every careers page answers 500; robots.txt is not there."""
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(request.url.host or "")
        return httpx.Response(500)
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


@pytest.mark.usefixtures("example_world")
async def test_a_careers_page_that_failed_is_not_picked_first_again_the_next_night(js):
    async with db.session_factory()() as session:
        for name in ("Aaa Co", "Bbb Co"):
            (await _employer(session, name)).careers_url = f"https://{name.split()[0].lower()}.example/careers"
        await session.commit()
    asked: list[str] = []
    for _night in range(2):
        async with db.session_factory()() as session:
            await resolve.from_pages(session, OWNER, _failing_pages(asked), limit=1)
            await session.commit()
    assert asked == ["aaa.example", "bbb.example"]


@pytest.mark.usefixtures("example_world")
async def test_a_board_that_could_not_be_completed_is_not_picked_first_again_the_next_night(js):
    async with db.session_factory()() as session:
        for name in ("Aaa Co", "Bbb Co"):
            e = await _employer(session, name)
            e.careers_url = f"https://{name.split()[0].lower()}.example/careers"
            resolve.take(e, FEEDSYS, {"partial": "x"}, "link")
        await session.commit()
    asked: list[str] = []
    for _night in range(2):
        async with db.session_factory()() as session:
            await resolve.complete_boards(session, OWNER, _failing_pages(asked), limit=1)
            await session.commit()
    assert asked == ["aaa.example", "bbb.example"]


# --- item 10: a switched-off job system's employers are not read for their job pages


@pytest.mark.usefixtures("example_world")
async def test_the_link_step_leaves_a_switched_off_systems_employers_out_of_its_page_reads(js, monkeypatch):
    await save_settings(OWNER, job_systems_off=[FEEDSYS])
    async with db.session_factory()() as session:
        off = await _employer(session, "Off Co")
        off.ats, off.board = FEEDSYS, {"partial": "x"}
        on = await _employer(session, "On Co")
        on.ats, on.board = SLUGSYS, {"partial": "y"}
        await session.commit()
        off_id, on_id = off.id, on.id
    given: dict = {}

    async def watched(session, owner):
        return [SimpleNamespace(id=off_id), SimpleNamespace(id=on_id)]

    async def empty(*_a, **_k):
        return set()

    async def pages(session, owner, fetch, limit=None, only=None):
        given["pages"] = set(only or ())
        return {"found": {}, "refused": {}}

    async def whole(session, owner, fetch, limit=20, only=None):
        given["whole"] = set(only or ())
        return {"completed": 0}

    async def looked(session, owner, limit=None, only=None, go_on=None):
        given["look"] = set(only or ())
        return {}

    async def carried():
        return False

    async def from_links(*_a, **_k):
        return {"found": 0}

    monkeypatch.setattr(where, "seed_employer_sites", _noop)
    monkeypatch.setattr(where, "watched_employers", watched)
    monkeypatch.setattr(waiting, "without_system", empty)
    monkeypatch.setattr(waiting, "of_held_roles", _held_none)
    monkeypatch.setattr(actions.read_progress, "carried", carried)
    monkeypatch.setattr(resolve, "from_links", from_links)
    monkeypatch.setattr(resolve, "from_pages", pages)
    monkeypatch.setattr(resolve, "complete_boards", whole)
    monkeypatch.setattr(resolve, "look", looked)
    for name in ("hand_refused", "hand_no_reader", "recheck_unreadable"):
        monkeypatch.setattr(read_probe, name, _noop)
    async with db.session_factory()() as session:
        await actions.resolve_links(session, None, {"owner": OWNER})
    assert given == {"pages": {on_id}, "whole": {on_id}, "look": {on_id}}


async def _held_none(*_a, **_k):
    return {}


# --- items 20 and 21: the card lookup keeps each employer as it goes, and takes a posting only of the role's job


async def test_the_card_lookup_keeps_an_employer_before_it_asks_for_the_next(engine, monkeypatch):
    await save_settings(OWNER, search_engine_url=cards.ENGINE)
    first = await cards._card("Alpha Works", slug="role-a")
    second = await cards._card("Zephyr Works", slug="role-z")
    engine.answers["Alpha Works careers"] = [("https://www.alphaworks.test/careers", "Alpha Works careers")]

    async def failing(address, query, **kw):
        if query.startswith("Zephyr"):
            raise RuntimeError("the engine fell over")
        return await engine(address, query, **kw)

    monkeypatch.setattr(engine_search, "search", failing)
    with pytest.raises(RuntimeError):
        await card_lookup.lookup_cards(OWNER)
    assert (await cards._employer(first)).careers_url == "https://www.alphaworks.test/careers"
    assert (await cards._employer(second)).careers_url is None


async def test_the_card_lookup_stops_between_employers_when_its_gate_closes(engine, monkeypatch):
    await save_settings(OWNER, search_engine_url=cards.ENGINE)
    first = await cards._card("Alpha Works", slug="role-a")
    second = await cards._card("Zephyr Works", slug="role-z")
    engine.answers["Alpha Works careers"] = [("https://www.alphaworks.test/careers", "Alpha Works careers")]
    engine.answers["Zephyr Works careers"] = [("https://www.zephyrworks.test/careers", "Zephyr Works careers")]

    async def closed(owner, now=None):
        return False

    monkeypatch.setattr(sourcing, "own_lookup_open", closed)
    await card_lookup.lookup_cards(OWNER)
    assert engine.asked == ["Alpha Works careers"], "the second employer is left for another day"
    assert (await cards._employer(first)).careers_url is not None
    assert "card_lookup" not in ((await cards._employer(second)).sources or {})


async def test_a_posting_titled_for_another_job_is_not_taken_as_the_roles_source(engine):
    await save_settings(OWNER, search_engine_url=cards.ENGINE)
    await cards._card()
    engine.answers[f"{cards.COMPANY} {cards.TITLE}"] = [
        ("https://www.zephyrworks.test/careers/positions/chef-77", "Chef - Zephyr Works")]
    await card_lookup.lookup_cards(OWNER)
    assert (await cards._role()).sourced_at is None


@pytest.fixture
def engine(js, monkeypatch):
    return _engine(monkeypatch)


def _engine(monkeypatch):
    asked: list[str] = []
    answers: dict[str, list] = {}

    async def search(address, query, **kw):
        asked.append(query)
        rows = answers.get(query, [])
        return None if rows is None else [{"url": u, "title": t} for u, t in rows]

    monkeypatch.setattr(engine_search, "search", search)
    search.asked, search.answers = asked, answers  # type: ignore[attr-defined]
    return search


# --- item 84: a report that was taken is left to the board step


async def test_sending_a_night_back_leaves_an_employer_whose_report_was_taken(js):
    async with db.session_factory()() as session:
        taken = await _employer(session, "Taken Co")
        taken.research_state, taken.research = research_employer.WAITING, {research_employer.TAKEN: True}
        open_ = await _employer(session, "Open Co")
        open_.research_state, open_.research = research_employer.WAITING, {}
        await session.commit()
        ids = [str(taken.id), str(open_.id)]
    async with db.session_factory()() as session:
        assert await research_employer.release(session, OWNER, ids, "the night ended") == 1
        await session.commit()
        kept, sent = [await session.get(Employer, uuid.UUID(i)) for i in ids]
        assert kept is not None and sent is not None
        assert (kept.research_state, sent.research_state) == (research_employer.WAITING, None)


# --- item 88: "unknown" never replaces a known fact


async def test_a_research_that_could_not_tell_the_work_style_leaves_the_one_the_record_holds(js):
    async with db.session_factory()() as session:
        e = await _employer(session, "Known Co")
        e.work_style, e.ownership = "hybrid", "private"
        done = _research(e, EmployerFacts(work_style="unknown", ownership="unknown"))
        assert (e.work_style, e.ownership, done) == ("hybrid", "private", [])
        again = _research(e, EmployerFacts(work_style="remote"))
        assert e.work_style == "remote" and again == ["work_style"]


# --- item 89: an employer is not left local when the owner has no on-site place


async def test_an_employer_flagged_local_is_cleared_when_the_owner_has_no_on_site_place(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"location": {"remote": {"on": True}}})  # no on-site place
        flagged = await _employer(session, "Flagged Co")
        flagged.local = True
        hand = await _employer(session, "Hand Co")
        hand.local, hand.owner_fields = True, ["local"]
        await session.commit()
        await employers.mark_local(session, OWNER)
        await session.commit()
        assert flagged.local is None and hand.local is True


# --- item 90: a careers address longer than 500 characters is refused, not cut


async def test_a_careers_address_over_500_characters_is_refused_not_stored_cut(js):
    async with db.session_factory()() as session:
        e = await _employer(session, "Long Co")
        link = "https://careers.long.example/jobs/" + "a" * 520
        assert employers.learn_careers_url(e, link, "the analyst") is False and e.careers_url is None


# --- item 86: the background re-gate halts between slices when the engine is told to stop


async def test_the_background_regate_ends_at_a_slice_when_the_engine_is_told_to_stop(js, monkeypatch):
    await keep._a_log_the_second_hard_pass_stops_all_of(monkeypatch, fails_in=99)
    async with db.session_factory()() as session:
        done = await keep_current.run(session, OWNER, stop=lambda: True)
        await session.commit()
    assert done == {"gates": None, "scores": None}
    assert await keep._stopped_postings() < 30, "the run ended between slices, the rest is left for the next start"


# --- item 87: a role no ask can be worked out of is not read again at every start


async def test_a_researched_role_with_no_ask_to_work_out_is_not_asked_again_at_every_start(js):
    role_id = (await settling._world("Fabrikam"))["Fabrikam"]
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        assert role is not None
        research = {k: v for k, v in role.analysis.items() if k != "ask"}
        role.analysis = {**research, "pay": {}}
        await session.commit()
    async with db.session_factory()() as session:
        await settle.old_asks(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        assert await settle.old_asks(session, OWNER) == 0
    assert comp.METHOD_VERSION


# --- item 8: a site's 403 on a careers page settles it until the host's pause ends; robots.txt for good


async def test_a_403_on_a_careers_page_is_tried_again_but_a_robots_refusal_is_for_good(js):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            if request.url.host == "rules.example":
                return httpx.Response(200, text="User-agent: *\nDisallow: /jobs\n")
            return httpx.Response(404)
        return httpx.Response(403) if request.url.host == "blocked.example" else httpx.Response(200, text="<p>x</p>")
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    async with db.session_factory()() as session:
        blocked = await _employer(session, "Blocked Co")
        blocked.careers_url = "https://blocked.example/careers"
        rules = await _employer(session, "Rules Co")
        rules.careers_url = "https://rules.example/jobs"
        out = await resolve.from_pages(session, OWNER, fetch)
        assert out["refused"] == {blocked.id: resolve.BY_THE_SITE, rules.id: resolve.BY_ROBOTS}
        assert rules.fetch_kind == "refused" and resolve.page_settled(rules)
        assert blocked.fetch_kind != "refused" and not resolve.page_settled(blocked)
        assert resolve._look_ban(blocked.careers_url or "", blocked) is None, "the look may try after the pause"
        assert resolve._look_ban(rules.careers_url or "", rules) is not None



@pytest.mark.usefixtures("example_world")
async def test_a_partial_board_is_completed_from_its_job_page_when_its_careers_host_is_stopped(js, monkeypatch):
    """Deep review 2, item 19 (narrowed): the stopped-host filter is for careers pages only; a board whose own job
    page is on the job system's host is still completed when the careers host is stopped (PRD 32.3r)."""
    async with db.session_factory()() as session:
        e = await _employer(session, "Aaa Co")
        e.careers_url = "https://aaa.example/careers"
        resolve.take(e, FEEDSYS, {"partial": "x"}, "link")
        session.add(Opportunity(owner=OWNER, slug="aaa-role", company="Aaa Co", title="Role", match_key="aaa-role",
                                employer_id=e.id, url="https://boards.feedsys.test/aaa/jobs/12"))
        await session.commit()
    monkeypatch.setattr(resolve.host_stops, "stopped_reason",
                        lambda url, now=None: "stopped" if "aaa.example" in url else None)
    asked: list[str] = []
    async with db.session_factory()() as session:
        await resolve.complete_boards(session, OWNER, _failing_pages(asked), limit=5)
        await session.commit()
    assert "boards.feedsys.test" in asked
