"""A role from the board whose roles are followed to the employer's own site is looked for on the employer's own site
first (PRD 32.3, 2026-11-26): `sourced.source_held` matches it by employer and whole title (the place is not asked)
against the open postings the app already holds, and `sourced.lookup_own_boards` reads the employer's known job-system
board once when nothing held matches. Every name is made up and no test reaches the network."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.errors import Busy
from app.jobsearch import adapters, stages
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import follow as employer_posting
from app.jobsearch.fetch import host_stops, polite
from app.jobsearch.fetch.polite import Refused
from app.jobsearch.missions import busy as busy_wait
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.pipeline import deck
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import FetchKind
from app.sites import where
from app.sites.models import Site
from tests.builders import GATE_ZERO, counted, rank_roles
from tests.jobsearch.made_up_sites_b import example_system_address, made_up_boards  # noqa: F401 - a fixture
from tests.support import EXAMPLE_SYSTEM, OWNER, PROFILE, load_profile

NOW = datetime.now(UTC)
TITLE = "Programs Director"
BOARD_LINK = "https://www.boardone.test/jobs/view/1001"


def _link(job: str, slug: str = "initech") -> str:
    return example_system_address(slug, job)


#: The real function, taken at import: the autouse fixture below replaces the module's name in each test.
REAL_START = sourcing.start_own_board_lookup


@pytest.fixture(autouse=True)
def _fresh(js, monkeypatch):
    sourcing._own_site_tried.clear()
    sourcing._own_site_missed.clear()
    monkeypatch.setattr(sourcing, "start_own_board_lookup", lambda owner: started.append(owner))
    started.clear()
    yield
    sourcing._own_site_tried.clear()
    sourcing._own_site_missed.clear()


started: list = []


pytestmark = pytest.mark.usefixtures("made_up_boards")


async def _world(*, title: str = TITLE, address: bool = True, company: str = "Initech", watched: bool = True,
                 **role_more):
    """A role from the followed board (made up), and its employer, with or without a job-system address."""
    async with db.session_factory()() as session:
        employer = await employers.make(session, OWNER, company)
        if address:
            employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "initech"}
            if watched:  # the owner switched the employer's site on: the nightly reads its board (2.36.1)
                session.add(Site(owner=OWNER, url=f"https://careers.{company.lower()}.test/", kind="employer",
                                 employer_id=employer.id, created_at=NOW))
        role = Opportunity(**{
            "owner": OWNER, "slug": "role-1", "company": company, "title": title, "match_key": f"{company}|{title}",
            "origin": "scout", "status": stages.FOLLOWUP_NEEDED, "found": date(2026, 11, 20), "url": BOARD_LINK,
            "board_url": BOARD_LINK, "sourced_at": None, "created_at": NOW, "employer_id": employer.id,
            "location": "Northtown", **role_more})
        session.add(role)
        await session.commit()
        return role.id, employer.id


async def _hold(employer_id, job: str, title: str = TITLE, *, closed: bool = False, system: str = EXAMPLE_SYSTEM,
                url: str | None = None, **more) -> None:
    async with db.session_factory()() as session:
        session.add(JobPosting(
            owner=OWNER, employer_id=employer_id, ats=system, ext_id=job, company="Initech", title=title,
            match_key=f"initech|{title}|{job}", first_seen=NOW, last_seen=NOW, links=[],
            closed_at=NOW if closed else None, url=url or _link(job), **more))
        await session.commit()


async def _role(role_id) -> Opportunity:
    async with db.session_factory()() as session:
        return await session.get(Opportunity, role_id, populate_existing=True)


async def _source_held() -> int:
    async with db.session_factory()() as session:
        done = await sourcing.source_held(session, OWNER)
        await session.commit()
        return done


async def test_a_board_role_is_sourced_from_the_one_held_posting_with_its_title():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401")
    await _hold(employer_id, "402", "Finance Manager")
    assert await _source_held() == 1
    role = await _role(role_id)
    assert (role.sourced_at is not None, role.source_kind, role.source_url) == (True, "employer", _link("401"))
    assert (role.url, role.board_url) == (_link("401"), BOARD_LINK)


async def test_a_held_own_site_match_is_kept_without_the_page_checks(monkeypatch):
    """Only a source found on the job board page goes through `accept_source`'s checks; a match on the employer's own
    held postings is kept as before (the review of 2.37.3)."""
    async def refuse(*_a, **_k):
        raise AssertionError("accept_source is for a source found on the board page")

    monkeypatch.setattr(sourcing, "accept_source", refuse)
    role_id, employer_id = await _world()
    await _hold(employer_id, "401")
    assert await _source_held() == 1
    assert (await _role(role_id)).source_url == _link("401")


async def test_two_postings_with_the_title_change_nothing():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", location="Northtown")
    await _hold(employer_id, "402", location="Southtown")
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_no_posting_with_the_title_changes_nothing():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", "Finance Manager")
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_a_closed_posting_is_no_match():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", closed=True)
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_the_place_is_not_asked():
    role_id, employer_id = await _world(location="Northtown")
    await _hold(employer_id, "401", location="Farwest")
    assert await _source_held() == 1
    assert (await _role(role_id)).source_url == _link("401")


async def test_a_link_that_is_a_board_link_or_another_employers_board_is_no_match():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", url=BOARD_LINK)  # a job board's link is never the employer's
    await _hold(employer_id, "402", url=_link("402", slug="fabrikam"))  # another employer's board of the system
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_an_employer_with_no_website_has_no_match_on_a_custom_domain():
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", url="https://careers.initech.test/jobs/401")
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


@pytest.mark.parametrize("system", ["browser", "job_site", "scout", "import", "owner"])
async def test_a_posting_of_a_job_site_or_of_a_role_is_not_a_held_listing(system):
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", system=system)
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_the_match_is_made_again_under_the_turn(monkeypatch):
    role_id, employer_id = await _world()
    await _hold(employer_id, "401")
    real = sourcing._held_listings
    calls = []

    async def moved(session, owner, ids, hosts):
        calls.append(ids)
        if len(calls) == 2:  # the second read is the writer's: the posting has closed meanwhile
            return {employer_id: []}
        return await real(session, owner, ids, hosts)

    monkeypatch.setattr(sourcing, "_held_listings", moved)
    assert await _source_held() == 0
    assert len(calls) == 2
    assert (await _role(role_id)).sourced_at is None


async def test_a_role_with_a_stored_employer_link_is_sourced_as_before():
    role_id, _employer_id = await _world(url=_link("501"), board_url=None, apply_url=_link("501"))
    assert await _source_held() == 1
    assert (await _role(role_id)).source_url == _link("501")


async def test_a_role_not_from_the_followed_board_with_no_link_is_left_alone():
    role_id, employer_id = await _world(url="https://www.listings-other.test/jobs/1", board_url=None)
    await _hold(employer_id, "401")
    assert await _source_held() == 0
    assert (await _role(role_id)).sourced_at is None


async def test_two_roles_with_one_title_are_both_sourced_from_the_one_posting():
    first, employer_id = await _world()
    async with db.session_factory()() as session:
        session.add(Opportunity(owner=OWNER, slug="role-2", company="Initech", title=TITLE, match_key="initech|dup",
                                origin="scout", status=stages.FOLLOWUP_NEEDED, found=date(2026, 11, 21),
                                url=BOARD_LINK + "2", board_url=BOARD_LINK + "2", created_at=NOW,
                                employer_id=employer_id, sourced_at=None))
        await session.commit()
    await _hold(employer_id, "401")
    assert await _source_held() == 2
    assert (await _role(first)).source_url == _link("401")


# --- the one read ------------------------------------------------------------------------------------------------


class _Fetch:
    async def close(self):
        pass


class _Adapter:
    def __init__(self, postings=(), raises: Exception | None = None):
        self.postings, self.raises, self.reads = list(postings), raises, 0

    async def read(self, fetch, parts):
        self.reads += 1
        if self.raises:
            raise self.raises
        return SimpleNamespace(postings=self.postings)


@pytest.fixture
def board(monkeypatch):
    adapter = _Adapter([{"title": TITLE, "url": _link("401"), "apply_url": None}])
    monkeypatch.setitem(adapters.ADAPTERS, EXAMPLE_SYSTEM, adapter)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    return adapter


async def test_an_employer_with_no_held_match_and_a_complete_board_starts_one_read(board):
    await _world()
    assert await _source_held() == 0
    assert started == [OWNER]


async def test_the_board_is_read_once_and_the_role_is_sourced_on_exactly_one_match(board):
    role_id, employer_id = await _world()
    async with db.session_factory()() as session:
        session.add(Opportunity(owner=OWNER, slug="role-2", company="Initech", title=TITLE, match_key="initech|two",
                                origin="scout", status=stages.FOLLOWUP_NEEDED, found=date(2026, 11, 21),
                                url=BOARD_LINK + "2", board_url=BOARD_LINK + "2", created_at=NOW,
                                employer_id=employer_id, sourced_at=None))
        await session.commit()
    assert await sourcing.lookup_own_boards(OWNER) == 2
    assert board.reads == 1, "one read for an employer, whatever its roles"
    role = await _role(role_id)
    assert (role.source_kind, role.source_url, role.board_url) == ("employer", _link("401"), BOARD_LINK)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 1, "an employer tried within the day is not read again"


async def test_two_postings_with_the_title_on_the_board_change_nothing(board):
    board.postings.append({"title": TITLE, "url": _link("402"), "apply_url": None})
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (await _role(role_id)).sourced_at is None


async def test_a_refusal_leaves_the_role_as_it_was_and_the_board_is_not_read_again_at_once(monkeypatch, board):
    board.raises = Refused("robots.txt says no")
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (await _role(role_id)).sourced_at is None
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 1


async def test_a_read_that_got_no_turn_in_time_is_not_tried_today_and_fails_nothing(board):
    """Our own queue gave the board no turn (`TurnLate`): nothing was asked of it, so it takes no try and the next
    lookup reads it."""
    board.raises = polite.TurnLate("the turn of a site of system:x did not come in time")
    role_id, employer_id = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert employer_id not in sourcing._own_site_tried
    board.raises = None
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert board.reads == 2 and (await _role(role_id)).source_url == _link("401")


async def test_an_employer_with_no_address_reads_nothing_and_starts_nothing(board):
    role_id, _ = await _world(address=False)
    assert await _source_held() == 0
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (board.reads, started) == (0, [])
    role = await _role(role_id)
    assert role.sourced_at is None and role.status == stages.FOLLOWUP_NEEDED
    async with db.session_factory()() as session:  # the finder's path is as today: the queue still wants the role
        assert role_id in {r.id for r in (await sourcing._unsourced_wanted(session, OWNER)).values()}


async def test_a_fresh_read_of_the_employers_board_is_not_read_again(board):
    _role_id, employer_id = await _world()
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        employer.fetched_at, employer.fetch_ok = NOW - timedelta(hours=2), True
        await session.commit()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (board.reads, started) == (0, [])


async def test_a_stopped_or_own_browser_host_is_not_read(monkeypatch, board):
    await _world()
    monkeypatch.setattr(host_stops, "stopped_reason", lambda url: "stopped after a refusal")
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0


async def test_the_lookup_never_uses_the_boards_browser(monkeypatch, board):
    from app.jobsearch.browser import code

    for name in dir(code):
        if callable(getattr(code, name)) and not name.startswith("_"):
            monkeypatch.setattr(code, name, lambda *a, **k: pytest.fail("the board's browser was used"), raising=False)
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert (await _role(role_id)).sourced_at is not None


def test_a_lookup_is_started_by_asking_the_engine_door_by_name(fake_starts):
    REAL_START(OWNER)
    assert fake_starts.starts == [("own_board_lookup", OWNER)]


# --- a second look under the turn ---------------------------------------------------------------------------------


async def _source_held_changing(monkeypatch, change) -> int:
    """`source_held`, with `change(session, employer_id)` made by another session right after the reader's look at the
    held postings: what moved between the read and the writer's turn."""
    real = sourcing._held_listings
    calls = []

    async def moved(session, owner, ids, hosts):
        out = await real(session, owner, ids, hosts)
        calls.append(ids)
        if len(calls) == 1:
            async with db.session_factory()() as other:
                await change(other, ids[0])
                await other.commit()
        return out

    monkeypatch.setattr(sourcing, "_held_listings", moved)
    done = await _source_held()
    assert len(calls) == 2, "the match was made again under the turn"
    return done


async def test_a_second_matching_posting_that_appears_meanwhile_leaves_the_role_unsourced(monkeypatch):
    role_id, employer_id = await _world()
    await _hold(employer_id, "401")

    async def another(other, employer_id):
        other.add(JobPosting(owner=OWNER, employer_id=employer_id, ats=EXAMPLE_SYSTEM, ext_id="402", company="Initech",
                             title=TITLE, match_key="initech|dup|402", first_seen=NOW, last_seen=NOW, links=[],
                             url=_link("402")))

    assert await _source_held_changing(monkeypatch, another) == 0
    assert (await _role(role_id)).sourced_at is None


async def test_an_employer_record_that_no_longer_allows_the_link_leaves_the_role_unsourced(monkeypatch):
    role_id, employer_id = await _world()
    await _hold(employer_id, "401")

    async def moved_board(other, employer_id):
        employer = await other.get(Employer, employer_id)
        employer.board = {"slug": "fabrikam"}  # the posting is now another employer's board

    assert await _source_held_changing(monkeypatch, moved_board) == 0
    assert (await _role(role_id)).sourced_at is None


# --- what is never read --------------------------------------------------------------------------------------------


async def test_two_held_matches_start_no_read_and_the_board_cannot_source_the_role(board):
    """An ambiguous held match is not a reason to read the board the postings came from (PRD 32.3b)."""
    role_id, employer_id = await _world()
    await _hold(employer_id, "401", location="Northtown")
    await _hold(employer_id, "402", location="Southtown")
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0
    assert (await _role(role_id)).sourced_at is None


async def test_a_job_system_the_owner_switched_off_is_not_read(board):
    role_id, _ = await _world()
    async with db.session_factory()() as session:
        current = (await profile_store.current(session, OWNER)).settings
        await profile_store.save(session, OWNER, "settings",
                                 {**current.model_dump(mode="json"), "job_systems_off": [EXAMPLE_SYSTEM]},
                                 by="owner", why="switched it off")
        await session.commit()
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0
    assert (await _role(role_id)).sourced_at is None


async def test_a_gated_employer_is_not_read(board):
    _role_id, employer_id = await _world()
    async with db.session_factory()() as session:
        (await session.get(Employer, employer_id)).gated = True
        await session.commit()
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0


async def test_a_board_on_a_host_the_owner_avoids_is_not_read(board):
    await _world()
    host = sourcing.urlparse(_link("401")).hostname
    async with db.session_factory()() as session:
        await where.add(session, OWNER, f"https://{host}/", list_name="avoid")
        await session.commit()
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0


async def test_an_employer_whose_page_refused_the_plain_read_is_not_read(board):
    _role_id, employer_id = await _world()
    async with db.session_factory()() as session:
        (await session.get(Employer, employer_id)).fetch_kind = FetchKind.REFUSED
        await session.commit()
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0


async def test_an_employer_is_read_once_a_day_not_every_hour(monkeypatch, board):
    await _world(title="Another Title")  # no posting on the board has it: nothing is sourced, the try is kept
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 1
    real = sourcing.time.monotonic
    monkeypatch.setattr(sourcing.time, "monotonic", lambda: real() + 3 * 3600)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 1, "three hours on: still the same day"
    monkeypatch.setattr(sourcing.time, "monotonic", lambda: real() + 25 * 3600)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 2


@pytest.mark.parametrize("error", [Refused("the host refused"), polite.Rested("a rest")])
async def test_a_refusal_in_the_read_is_the_fetchers_to_record_and_this_code_records_none(monkeypatch, board, error):
    """The fetcher records a refusal or a soft limit before it raises (`Fetcher._refused`, `record_fetch_rest`); the
    lookup only ends the read: it counts nothing itself, and a host the fetcher then holds is not asked for again."""
    calls = []

    async def no_record(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(host_stops, "record_fetch_refusal", no_record)
    monkeypatch.setattr(host_stops, "record_fetch_rest", no_record)
    resting = []
    real_read = board.read

    async def read(fetch, parts):
        try:
            return await real_read(fetch, parts)
        finally:
            resting.append("held")  # what the fetcher did before it raised: the host is held from now on

    board.raises = error
    monkeypatch.setattr(board, "read", read)
    monkeypatch.setattr(host_stops, "stopped_reason", lambda url: "resting" if resting else None)
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert calls == [], "the lookup itself records no refusal and no empty read"
    assert (await _role(role_id)).sourced_at is None
    assert await _source_held() == 0
    assert started == [], "the host the fetcher held is not asked for again"


# --- 2.36.1: every board role above the bar, and the read the nightly could make (PRD 32.3b) -----------------------


async def _ranked_first_impression(fit: int, slug: str = "first", employer_id=None, **more):
    """An unsourced First Impression role from the followed board with a Haiku rank (no mark, no browser note)."""
    from tests.builders import rank_roles

    async with db.session_factory()() as session:
        role = Opportunity(**{
            "owner": OWNER, "slug": slug, "company": "Initech", "title": TITLE, "match_key": f"initech|{slug}",
            "origin": "scout", "status": stages.FIRST_IMPRESSION, "found": date(2026, 11, 20), "url": BOARD_LINK + slug,
            "board_url": BOARD_LINK + slug, "sourced_at": None, "created_at": NOW, "employer_id": employer_id,
            **more})
        session.add(role)
        await session.flush()
        await rank_roles(session, {role.id: fit})
        await session.commit()
        return role.id


async def test_an_unmarked_first_impression_board_role_is_sourced_from_a_held_posting():
    _role_id, employer_id = await _world(status=stages.FOLLOWUP_NEEDED, title="Finance Manager")
    await _hold(employer_id, "401")
    first = await _ranked_first_impression(80, employer_id=employer_id)
    assert await _source_held() == 1
    assert (await _role(first)).source_url == _link("401")


async def test_a_role_that_is_not_ranked_or_is_a_gate_zero_or_was_given_up_is_not_taken():
    from tests.builders import GATE_ZERO, rank_roles

    _role_id, employer_id = await _world(status=stages.FOLLOWUP_NEEDED, title="Finance Manager")
    await _hold(employer_id, "401")
    unranked = await _ranked_first_impression(80, "unranked", employer_id)
    zero = await _ranked_first_impression(80, "zero", employer_id)
    given_up = await _ranked_first_impression(80, "gaveup", employer_id, browser_note="Apply leads nowhere")
    taken = await _ranked_first_impression(80, "taken", employer_id)  # the control: this world does take this one
    async with db.session_factory()() as session:
        from sqlalchemy import delete

        from app.jobsearch.models import RoleRank
        await session.execute(delete(RoleRank).where(RoleRank.role_id.in_([unranked, zero])))
        await rank_roles(session, {zero: GATE_ZERO})
        await session.commit()
    assert await _source_held() == 1
    assert (await _role(taken)).sourced_at is not None
    for role_id in (unranked, zero, given_up):
        assert (await _role(role_id)).sourced_at is None


async def test_once_the_deck_is_full_only_a_role_that_beats_its_weakest_number_is_taken(monkeypatch):
    from app.jobsearch.pipeline import deck
    from tests.builders import rank_roles

    monkeypatch.setattr(deck, "stage_sizes", lambda session, owner: _sizes())
    _role_id, employer_id = await _world(status=stages.FOLLOWUP_NEEDED, title="Finance Manager")
    await _hold(employer_id, "401")
    async with db.session_factory()() as session:
        on_deck = Opportunity(owner=OWNER, slug="deck", company="Other", title="Other", match_key="other|deck",
                              origin="scout", status=stages.SECOND_IMPRESSION, found=date(2026, 11, 20),
                              sourced_at=NOW, created_at=NOW)
        session.add(on_deck)
        await session.flush()
        await rank_roles(session, {on_deck.id: 70})
        await session.commit()
    above = await _ranked_first_impression(80, "above", employer_id)
    below = await _ranked_first_impression(60, "below", employer_id)
    assert await _source_held() == 1
    assert (await _role(above)).sourced_at is not None and (await _role(below)).sourced_at is None


async def _sizes():
    return (1, 1)


async def test_the_browsers_queue_does_not_list_the_first_impression_roles_this_step_takes():
    from app.jobsearch.postings import chase

    _role_id, employer_id = await _world(status=stages.FOLLOWUP_NEEDED, title="Finance Manager")
    first = await _ranked_first_impression(80, employer_id=employer_id)
    async with db.session_factory()() as session:
        assert first not in {r.id for r in await chase.wanted(session, OWNER)}
        assert first in {r.id for r in (await sourcing._unsourced_wanted(session, OWNER)).values()}


async def test_an_employer_whose_site_is_off_is_not_read(board):
    await _world(watched=False)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (board.reads, started) == (0, [])
    assert await _source_held() == 0
    assert started == []


async def test_a_host_whose_terms_deny_automated_reading_does_not_stop_the_read_of_a_watched_site(monkeypatch, board):
    from app.sites import registry

    monkeypatch.setattr(type(registry.current()), "verdict", lambda self, host: "forbids")
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert (await _role(role_id)).sourced_at is not None


async def test_the_employer_of_an_unsourced_board_role_above_the_bar_with_no_job_system_is_researched(monkeypatch):
    from app.jobsearch.pipeline import deck as pipeline
    from app.jobsearch.research import employer as employer_research
    from tests.support import load_profile

    monkeypatch.setattr(employer_research, "DECK_RESEARCH", True)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    _role_id, with_system = await _world(company="Hasone")
    _none, no_system = await _world(company="Nosystem", address=False, slug="role-2")
    for employer_id, slug in ((with_system, "a"), (no_system, "b")):
        await _ranked_first_impression(80, slug, employer_id)
    async with db.session_factory()() as session:
        assert await pipeline.employers_for_deck(session, OWNER) == 1
        await session.commit()
    async with db.session_factory()() as session:
        assert (await session.get(Employer, no_system)).research_state == employer_research.WAITING
        assert (await session.get(Employer, with_system)).research_state is None


# --- a board that can be searched is asked for the role's title (PRD 39.5, the owner 2026-11-26) -----------------


class _Searchable(_Adapter):
    """A job system that can be searched (`filters`): what `read_asked` is asked is kept, and it answers a search with
    the postings whose title holds every word asked."""

    filters = True

    def __init__(self, postings=()):
        super().__init__(postings)
        self.asks: list = []

    async def read_asked(self, fetch, parts, ask):
        self.asks.append(ask)
        words = ask.words[0].casefold().split()
        return SimpleNamespace(postings=[p for p in self.postings if all(w in p["title"].casefold() for w in words)],
                               asked=adapters.Asked(searched=True))


@pytest.fixture
def searchable(monkeypatch):
    adapter = _Searchable([{"title": TITLE, "url": _link("401"), "apply_url": None},
                           {"title": "Finance Manager", "url": _link("402"), "apply_url": None}])
    monkeypatch.setitem(adapters.ADAPTERS, EXAMPLE_SYSTEM, adapter)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    return adapter


async def test_a_board_that_can_be_searched_gets_one_search_for_the_roles_whole_title(searchable):
    role_id, _ = await _world()
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert searchable.reads == 0, "the whole board was not paged through"
    assert [ask.words for ask in searchable.asks] == [(TITLE,)]
    role = await _role(role_id)
    assert (role.source_kind, role.source_url) == ("employer", _link("401"))


async def test_the_owners_places_ride_on_the_title_search(monkeypatch, searchable):
    from app.jobsearch.measures.pay_place import Gates

    monkeypatch.setattr(sourcing, "engine_gates", lambda profile: Gates(
        places_gated=True, remote_ok=False, hybrid_places=["northtown"], onsite_places=["northtown"]))
    await _world()
    await sourcing.lookup_own_boards(OWNER)
    [ask] = searchable.asks
    assert ask.wanted is not None and ask.wanted.gates.places_gated and ask.wanted.ways == ("hybrid", "onsite")


async def test_each_role_of_an_employer_is_its_own_search(searchable):
    _first, employer_id = await _world()
    searchable.postings.append({"title": "Finance Manager", "url": _link("403"), "apply_url": None})
    async with db.session_factory()() as session:
        session.add(Opportunity(owner=OWNER, slug="role-2", company="Initech", title="Finance Manager",
                                match_key="initech|two", origin="scout", status=stages.FOLLOWUP_NEEDED,
                                found=date(2026, 11, 21), url=BOARD_LINK + "2", board_url=BOARD_LINK + "2",
                                created_at=NOW, employer_id=employer_id, sourced_at=None))
        await session.commit()
    # the second role's title has two postings: ambiguous, so only the first role is sourced
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert sorted(ask.words for ask in searchable.asks) == [("Finance Manager",), (TITLE,)]


async def test_a_search_with_no_match_leaves_the_role_and_closes_no_posting(searchable):
    role_id, employer_id = await _world(title="Chief Cartographer")
    await _hold(employer_id, "402", "Finance Manager")  # open, and not what the search returns
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (await _role(role_id)).sourced_at is None
    async with db.session_factory()() as session:
        held = await session.scalar(select(JobPosting).where(JobPosting.ext_id == "402"))
        assert held.closed_at is None, "a search is partial: it closes nothing"



# --- 2.37.0: a careers page that names no job system is learned for a waiting role (PRD 32.3e) ------------------------

CAREERS = "https://careers.initech.test/jobs"
HTML_SKILL = {"kind": "html", "url": CAREERS, "links": 'a[href*="/job/"]', "row": "li.row", "next": "a.pager"}
BROWSER_SKILL = {
    "kind": "browser", "start_url": CAREERS,
    "search": {"how": "boxes", "phrase_box": "the Search jobs box", "place_box": "the City box"},
    "results": {"row": "a card with a bold title", "fields": {"title": "the bold line"}, "next": "the Next button"},
    "posting": {"description": "the long text under About the role"}}
PAGE_LINK = "https://careers.initech.test/jobs/job/401"


async def _waiting(*, company: str = "Initech", fit: int = 80, slug: str = "w1", site: dict | None = None,
                   skill: dict | None = None, looked: bool = True, **employer_more):
    """An employer with a careers page that names no job system, an off site of the app's (`site`: its columns beside
    the defaults; None: no site), a skill kept on it (`skill`) and one waiting role, ranked in First Impression.
    Returns (role id, employer id, site id)."""
    from app.jobsearch.employers import resolve
    from app.sites import skills

    async with db.session_factory()() as session:
        employer = await employers.make(session, OWNER, company)
        employer.careers_url = f"https://careers.{company.lower()}.test/jobs"
        for column, value in employer_more.items():
            setattr(employer, column, value)
        if looked:  # step 1 is behind it: the page was read and names no job system, and it was looked at
            if "fetch_kind" not in employer_more:
                employer.fetch_kind = FetchKind.CAREERS_PAGE
                employer.fetch_note = "careers page: names no job system"
            employer.sources = {resolve.LOOK: {"careers_url": employer.careers_url, "found": False}}
        site_id = None
        if site is not None:
            address = employer.careers_url or CAREERS
            row = Site(owner=OWNER, url=address, kind="employer", employer_id=employer.id, on=False,
                       created_at=NOW, **site)
            session.add(row)
            await session.flush()
            site_id = row.id
            if skill is not None:
                recipe = skill if skill["kind"] == "browser" else {**skill, "url": address}
                await skills.save_skill(session, OWNER, row.id, recipe, None, watch=False)
        await session.commit()
        employer_id = employer.id
    role_id = await _ranked_first_impression(fit, slug, employer_id, company=company)
    return role_id, employer_id, site_id


async def _projects(**kw):
    from app.sites import autostart

    async with db.session_factory()() as session:
        made = await autostart.ensure_projects(session, OWNER, waiting=True, **kw)
        await session.commit()
        return [(p.site_id, p.outcome) for p in made]


async def _site(site_id) -> Site:
    async with db.session_factory()() as session:
        return await session.get(Site, site_id, populate_existing=True)


async def test_a_project_is_started_for_the_employer_of_a_waiting_role_whose_site_stays_off():
    from app.sites import autostart

    _role, _employer, site_id = await _waiting(site={})
    assert await _projects() == [(site_id, autostart.WAITING_OUTCOME)]
    site = await _site(site_id)
    assert (site.on, site.turned_on_at, site.off_by) == (False, None, None)
    assert await _projects() == [], "a second night starts no second project while one is open"


async def test_waiting_employers_follow_the_switched_on_sites_by_their_best_number_within_one_cap():
    _a, _ea, low = await _waiting(company="Lowco", fit=70, slug="lo", site={})
    _b, _eb, high = await _waiting(company="Highco", fit=90, slug="hi", site={})
    _c, _ec, mid = await _waiting(company="Midco", fit=80, slug="mid", site={})
    async with db.session_factory()() as session:
        owned = Site(owner=OWNER, url="https://board-a.example.test/jobs", kind="job_board", on=True,
                     created_at=NOW, turned_on_at=NOW)
        session.add(owned)
        await session.commit()
        owned_id = owned.id
    made = [site for site, _ in await _projects(limit=3, by_switch=True)]
    assert made == [owned_id, high, mid], "the owner's site first; then the best number; the cap is the one cap"
    assert low not in made


@pytest.mark.parametrize("site", [
    {"off_by": "app"},                                                  # the app switched it off for a reason
    {"turned_on_at": NOW},                                              # it was on once: the owner's word
    {"list_name": "avoid"},                                             # a site to avoid
    {"read_by": "browser"},                                             # the owner's browser reads it
])
async def test_a_site_somebody_decided_about_gets_no_project(site):
    await _waiting(site=site)
    assert await _projects() == []


async def test_an_employer_whose_watch_someone_set_gets_no_project():
    from app.sites import watch_record

    _role, employer_id, _site_id = await _waiting(site={})
    async with db.session_factory()() as session:
        watch_record.note(await session.get(Employer, employer_id), watch_record.BY_OWNER)
        await session.commit()
    assert await _projects() == []


@pytest.mark.parametrize("more", [
    {"gated": True}, {"fetch_kind": FetchKind.REFUSED}, {"ats": EXAMPLE_SYSTEM, "board": {"slug": "initech"}},
    {"careers_url": None}, {"careers_url": "http://localhost/jobs"},
])
async def test_an_employer_blocked_known_on_a_system_or_with_no_public_address_gets_no_project(more):
    await _waiting(site={}, **more)
    assert await _projects() == []


@pytest.mark.parametrize("how", ["denies", "own_browser", "stopped", "avoided"])
async def test_a_denying_stopped_avoided_or_own_browser_host_gets_no_project(monkeypatch, how):
    from app.sites import registry

    await _waiting(site={})
    if how == "denies":
        monkeypatch.setattr(type(registry.current()), "verdict", lambda self, host: "forbids")
    if how == "own_browser":
        monkeypatch.setattr(type(registry.current()), "own_browser", lambda self, address: True)
    if how == "stopped":
        monkeypatch.setattr(host_stops, "stopped_reason", lambda url, now=None: "stopped")
    if how == "avoided":
        async with db.session_factory()() as session:
            await where.add(session, OWNER, "https://careers.initech.test/", list_name="avoid")
            await session.commit()
    assert await _projects() == []


async def test_an_employer_with_no_site_gets_no_project():
    await _waiting(site=None)
    assert await _projects() == []


async def test_the_employer_of_a_role_that_is_gated_out_gets_no_project():
    role_id, _employer, _site_id = await _waiting(site={})
    async with db.session_factory()() as session:
        (await session.get(Opportunity, role_id)).status = stages.GATED_OUT
        await session.commit()
    assert await _projects() == []


async def test_a_project_that_ended_is_never_started_again():
    from app.sites.models import Project

    _role, _employer, site_id = await _waiting(site={})
    await _projects()
    async with db.session_factory()() as session:
        project = await session.scalar(select(Project).where(Project.site_id == site_id))
        project.finished_at = NOW
        await session.commit()
    assert await _projects() == []


async def test_the_skill_a_waiting_project_keeps_switches_nothing_on():
    from app.sites import read_set, skills
    from app.sites.models import Project

    _role, employer_id, site_id = await _waiting(site={})
    await _projects()
    async with db.session_factory()() as session:
        project = await session.scalar(select(Project).where(Project.site_id == site_id))
        kept = await skills.keep_skill(session, project, {**HTML_SKILL, "url": CAREERS})
        await session.commit()
        assert kept.version == 1
    site = await _site(site_id)
    assert (site.on, site.turned_on_at) == (False, None)
    async with db.session_factory()() as session:
        assert (await session.get(Employer, employer_id)).check_directly is False
        assert employer_id not in {e.id for e in await read_set.employers(session, OWNER)}
        assert employer_id not in {e.id for e in await where.watched_employers(session, OWNER)}


async def test_the_skill_an_ordinary_project_keeps_still_switches_its_site_on():
    from app.sites import autostart, projects, skills

    async with db.session_factory()() as session:
        employer = await employers.make(session, OWNER, "Plainco")
        employer.careers_url = "https://careers.plainco.test/jobs"
        site = Site(owner=OWNER, url=employer.careers_url, kind="employer", employer_id=employer.id, on=False,
                    created_at=NOW)
        session.add(site)
        await session.flush()
        project = await projects.create_project(session, OWNER, site.id, "Read", autostart.OUTCOME, created_by="you")
        await skills.keep_skill(session, project, {**HTML_SKILL, "url": employer.careers_url})
        assert site.on is True


async def test_the_nights_look_is_widened_to_the_employers_of_waiting_roles_and_to_no_other(monkeypatch):
    from app.jobsearch import actions
    from app.jobsearch.employers import resolve

    _role, waiting_id, _site = await _waiting(company="Initech", site={})
    other_role, other_id, _site2 = await _waiting(company="Nowait", site={}, slug="nw")
    async with db.session_factory()() as session:  # the second one's role is not waiting: it was gated out
        (await session.get(Opportunity, other_role)).status = stages.GATED_OUT
        await session.commit()
    seen = {}

    async def pages(session, owner, fetch, limit=None, only=None):
        seen["pages"] = set(only)
        return {"read": 0, "found": {}, "refused": {}}

    async def looks(session, owner, limit=None, only=None, go_on=None):
        seen["looks"] = set(only)
        return {}

    async def whole(session, owner, fetch, limit=20, only=None):
        return {"completed": 0}

    monkeypatch.setattr(resolve, "from_pages", pages)
    monkeypatch.setattr(resolve, "look", looks)
    monkeypatch.setattr(resolve, "complete_boards", whole)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    async with db.session_factory()() as session:
        await actions.resolve_links(session, None, {"owner": OWNER})
        await session.commit()
    assert waiting_id in seen["pages"] and waiting_id in seen["looks"]
    assert other_id not in seen["pages"] and other_id not in seen["looks"]


async def test_a_job_system_found_for_a_waiting_employer_saves_its_reader_and_starts_no_watch():
    from app.sites import skills

    _role, employer_id, site_id = await _waiting(site={})
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "initech"}
        await where.seed_employer_sites(session, OWNER, keep_off={employer_id})
        await session.commit()
    site = await _site(site_id)
    assert (site.on, site.turned_on_at) == (False, None), "the reader is saved, the switch is the owner's"
    async with db.session_factory()() as session:
        assert (await skills.current_skill(session, site_id)) is not None


async def test_the_board_of_a_job_system_found_for_a_waiting_employer_is_read_though_its_site_is_off(board):
    role_id, employer_id, _site_id = await _waiting(site={})
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "initech"}
        await session.commit()
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert board.reads == 1
    assert (await _role(role_id)).source_url == _link("401")


async def test_the_board_of_a_waiting_employer_whose_site_somebody_decided_about_is_not_read(board):
    _role, employer_id, _site_id = await _waiting(site={"turned_on_at": NOW})
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "initech"}
        await session.commit()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert board.reads == 0


class _Page:
    """A learned careers page: what `skills.run_recipe` lists."""

    def __init__(self, postings=(), raises: Exception | None = None):
        self.postings, self.raises, self.runs = list(postings), raises, 0

    async def run(self, fetch, recipe, **more):
        self.runs += 1
        if self.raises:
            raise self.raises
        return SimpleNamespace(postings=self.postings)


@pytest.fixture
def page(monkeypatch):
    from app.sites import skills

    held = _Page([{"title": TITLE, "url": PAGE_LINK, "apply_url": None}])
    monkeypatch.setattr(skills, "run_recipe", held.run)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    return held


async def test_a_learned_careers_page_is_read_once_a_day_and_the_role_is_sourced_on_exactly_one_title(page):
    role_id, _employer, _site_id = await _waiting(site={}, skill=HTML_SKILL)
    assert await sourcing.lookup_own_boards(OWNER) == 1
    role = await _role(role_id)
    assert (role.source_kind, role.source_url) == ("employer", PAGE_LINK)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert page.runs == 1, "one read for an employer a day"


async def test_source_held_starts_the_one_read_for_a_learned_careers_page(page):
    await _waiting(site={}, skill=HTML_SKILL)
    assert await _source_held() == 0
    assert started == [OWNER]


async def test_two_postings_with_the_title_or_another_title_on_a_learned_page_source_nothing(page):
    page.postings.append({"title": TITLE, "url": PAGE_LINK + "2", "apply_url": None})
    role_id, *_ = await _waiting(site={}, skill=HTML_SKILL)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (await _role(role_id)).sourced_at is None
    sourcing._own_site_tried.clear()
    page.postings[:] = [{"title": "Finance Manager", "url": PAGE_LINK + "3", "apply_url": None}]
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert (await _role(role_id)).sourced_at is None


async def test_the_place_of_a_posting_on_a_learned_page_is_not_asked(page):
    page.postings[:] = [{"title": TITLE, "url": PAGE_LINK, "location": "Farwest", "apply_url": None}]
    role_id, *_ = await _waiting(site={}, skill=HTML_SKILL)
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert (await _role(role_id)).sourced_at is not None


async def test_a_browser_skill_is_never_run_by_the_lookup(page):
    await _waiting(site={}, skill=BROWSER_SKILL)
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert page.runs == 0


async def test_a_learned_page_that_robots_txt_refuses_is_not_read_again_at_once(page):
    page.raises = polite.RobotsRefused("robots.txt says no")
    role_id, *_ = await _waiting(site={}, skill=HTML_SKILL)
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert page.runs == 1 and (await _role(role_id)).sourced_at is None


@pytest.mark.parametrize("how", ["gated", "off_by", "decided", "avoided", "stopped", "denies", "own_browser",
                                 "public", "refused", "retired"])
async def test_the_never_list_stops_the_read_of_a_learned_careers_page(page, monkeypatch, how):
    from app.sites import registry, skills

    site = {"off_by": "app"} if how == "off_by" else {"turned_on_at": NOW} if how == "decided" else {}
    more = {"gated": True} if how == "gated" else {"fetch_kind": FetchKind.REFUSED} if how == "refused" else {}
    _role, _employer, site_id = await _waiting(site=site, skill=HTML_SKILL, **more)
    if how == "avoided":
        async with db.session_factory()() as session:
            await where.add(session, OWNER, "https://careers.initech.test/", list_name="avoid")
            await session.commit()
    if how == "stopped":
        monkeypatch.setattr(host_stops, "stopped_reason", lambda url, now=None: "stopped")
    if how == "denies":
        monkeypatch.setattr(type(registry.current()), "verdict", lambda self, host: "forbids")
    if how == "own_browser":
        monkeypatch.setattr(type(registry.current()), "own_browser", lambda self, address: True)
    if how == "public":
        monkeypatch.setattr(sourcing.waiting, "public_url", lambda url: False)
    if how == "retired":
        async with db.session_factory()() as session:
            await skills.retire_skill(session, await skills.current_skill(session, site_id))
            await session.commit()
    assert await _source_held() == 0
    assert started == []
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert page.runs == 0


async def test_the_read_of_a_learned_page_stores_nothing_in_the_posting_index_and_joins_no_nightly_set(page):
    from app.sites import read_set

    _role, employer_id, _site_id = await _waiting(site={}, skill=HTML_SKILL)
    await sourcing.lookup_own_boards(OWNER)
    async with db.session_factory()() as session:
        assert (await session.scalar(select(JobPosting.id).limit(1))) is None
        assert employer_id not in {e.id for e in await read_set.employers(session, OWNER)}


async def test_the_employer_of_a_role_gated_out_is_not_read(page):
    role_id, *_ = await _waiting(site={}, skill=HTML_SKILL)
    async with db.session_factory()() as session:
        (await session.get(Opportunity, role_id)).status = stages.GATED_OUT
        await session.commit()
    assert await sourcing.lookup_own_boards(OWNER) == 0
    assert page.runs == 0


async def test_an_employer_whose_page_was_not_read_or_not_looked_at_waits_for_the_nights_cheap_step(monkeypatch):
    from app.jobsearch.browser import camoufox

    _role, _employer, unread = await _waiting(company="Unread", site={}, looked=False)
    assert await _projects() == [], "the careers page was not read for a job system yet"
    _role2, employer_id, unlooked = await _waiting(company="Unlooked", site={}, slug="ul")
    async with db.session_factory()() as session:
        (await session.get(Employer, employer_id)).sources = {}
        await session.commit()
    monkeypatch.setattr(camoufox, "installed", lambda: True)
    assert await _projects() == [], "the page browser's look is still to come"
    monkeypatch.setattr(camoufox, "installed", lambda: False)
    assert [site for site, _ in await _projects()] == [unlooked], "no look can come: the page is learned now"
    assert unread not in [site for site, _ in await _projects()], "the unread employer still has no project"
    async with db.session_factory()() as session:
        from app.sites.models import Project
        assert await session.scalar(select(Project.id).where(Project.site_id == unread)) is None


async def test_the_scout_start_makes_a_project_for_a_waiting_employer():
    """`start_sites` passes `waiting=True`: without it no project is made for an employer a role waits for."""
    from app.jobsearch.missions.kinds import scout

    _role, _employer, site_id = await _waiting(site={})
    async with db.session_factory()() as session:
        made = await scout.start_sites(session, OWNER)
        await session.commit()
    assert len(made) == 1
    assert (await _site(site_id)).on is False


async def test_resolve_links_leaves_off_the_site_of_a_job_system_found_for_a_waiting_employer(monkeypatch):
    """`resolve_links` passes `keep_off` to the seed: a system found tonight for a waiting employer starts no watch."""
    from app.jobsearch import actions
    from app.jobsearch.employers import resolve
    from app.sites import skills

    _role, employer_id, site_id = await _waiting(site={})

    async def pages(session, owner, fetch, limit=None, only=None):
        employer = await session.get(Employer, employer_id)
        employer.ats, employer.board = EXAMPLE_SYSTEM, {"slug": "initech"}
        return {"read": 0, "found": {}, "refused": {}}

    async def looks(session, owner, limit=None, only=None, go_on=None):
        return {}

    async def whole(session, owner, fetch, limit=20, only=None):
        return {"completed": 0}

    monkeypatch.setattr(resolve, "from_pages", pages)
    monkeypatch.setattr(resolve, "look", looks)
    monkeypatch.setattr(resolve, "complete_boards", whole)
    monkeypatch.setattr(polite, "make", lambda: _Fetch())
    async with db.session_factory()() as session:
        await actions.resolve_links(session, None, {"owner": OWNER})
        await session.commit()
    site = await _site(site_id)
    assert (site.on, site.turned_on_at) == (False, None)
    async with db.session_factory()() as session:
        assert (await skills.current_skill(session, site_id)) is not None, "its reader is saved all the same"


async def test_a_waiting_project_that_ends_with_no_skill_shows_no_reason_and_the_site_stays_as_it_was():
    """PRD 32.3e (2): the site is off already, so nothing is switched off and no `off_by`/`off_note` is recorded (a
    reason there would make the monthly look switch the site on); the project's own ending is its record."""
    from app.sites import unreadable
    from app.sites.models import Project

    _role, _employer, site_id = await _waiting(site={})
    await _projects()
    async with db.session_factory()() as session:
        project = await session.scalar(select(Project).where(Project.site_id == site_id))
        assert await unreadable.site_cannot_be_read(session, project, "it asks to be left alone") is None
        await session.commit()
        assert project.finished_at is not None
    site = await _site(site_id)
    assert (site.on, site.off_by, site.off_note, site.turned_on_at) == (False, None, None, None)
    assert await _projects() == [], "an ended project is not started again"


# --- the job board page the app already read (PRD 32.3f) -----------------------------------------------------------

WHOLE = "Lead the programs team and keep the books in order. " * 12


def _said(**more) -> dict:
    return {"state": "open", "apply_url": None, "easy_apply": False, "text": None, **more}


async def _page_source(said, **role_more):
    role = Opportunity(owner=OWNER, board_url=BOARD_LINK, url=BOARD_LINK, **role_more)
    async with db.session_factory()() as session:
        hosts = await employer_posting.job_board_hosts(session, OWNER)
    return sourcing.held_page_source(role, said, Employer(owner=OWNER, key="initech", name="Initech"), hosts)


@pytest.mark.parametrize("said, expected", [
    (_said(apply_url=_link("77")), (_link("77"), "employer", None)),
    (_said(apply_url="https://careers.initech.test/jobs/77"), ("https://careers.initech.test/jobs/77", "employer",
                                                                  None)),
    (_said(easy_apply=True, text=WHOLE), (BOARD_LINK, "board", WHOLE.strip())),
])
async def test_a_page_that_names_where_apply_leads_or_is_an_easy_apply_with_whole_text_gives_a_source(said, expected):
    assert await _page_source(said) == expected


@pytest.mark.parametrize("said", [
    None,
    _said(state="removed", apply_url=_link("77")),
    _said(state="sign_in_wall", apply_url=_link("77")),
    _said(apply_url="https://tracker.initech.test/r?u=1"),  # a tracker's redirect: not one posting
    _said(apply_url="https://careers.initech.test/"),  # a careers home page
    _said(apply_url=BOARD_LINK),  # another job board's (or this one's) posting
    _said(apply_url="mailto:jobs@initech.test"),  # not http(s)
    _said(apply_url="javascript:alert(1)"),
    _said(easy_apply=True, text="Too short to be a whole posting."),
    _said(easy_apply=True, text=None),
    _said(text=WHOLE),  # whole text but no Easy Apply and no address
])
async def test_a_page_that_gives_no_acceptable_address_gives_no_source(said):
    assert await _page_source(said) is None


async def _deck_world(size: int, *roles: Opportunity, ranks: dict[str, object], **more) -> dict[str, object]:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, settings={**PROFILE["settings"], "second_impression_size": size, **more,
                                                     "golden_on": True, "golden_hours": 72, "golden_bonus": 20,
                                                     "stale_on": True, "stale_days": 30, "stale_penalty": 10})
        session.add_all(roles)
        await session.flush()
        by_slug = {r.slug: r.id for r in roles}
        await rank_roles(session, {by_slug[s]: fit for s, fit in ranks.items()})
        await session.commit()
        return by_slug


def _on_deck(slug: str, fit: int, day: date) -> Opportunity:
    return Opportunity(owner=OWNER, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}", origin="scout",
                       match_key=f"firm {slug}|lead {slug}", status=stages.SECOND_IMPRESSION, found=day, posted=day,
                       fit=fit, fit_breakdown={"math": 1, "percent": fit, "asks": []}, **counted())


def _unread(slug: str, day: date) -> Opportunity:
    return Opportunity(owner=OWNER, slug=slug, company=f"Firm {slug}", title=f"Lead {slug}", origin="scout",
                       match_key=f"firm {slug}|lead {slug}", status=stages.FIRST_IMPRESSION, found=day, posted=day,
                       url=BOARD_LINK, board_url=BOARD_LINK)


async def _beating(*slugs: str, ids: dict) -> set[str]:
    async with db.session_factory()() as session:
        roles = [await session.get(Opportunity, ids[s]) for s in slugs]
        got = await deck.beating(session, OWNER, roles)
    return {s for s in slugs if ids[s] in got}


async def test_a_role_the_first_hours_bonus_holds_on_deck_sets_the_bar_by_its_card_number():
    today = datetime.now(UTC).date()
    old = today - timedelta(days=20)
    ids = await _deck_world(
        2, _on_deck("held", 50, today), _on_deck("strong", 80, today),
        _unread("fresh", today), _unread("aged", old), _unread("gate", today), _unread("unranked", today),
        ranks={"fresh": 60, "aged": 60, "gate": GATE_ZERO})
    # held's card number is 50 + 20 (a new posting), the bar; aged (60) beats the read number 50 but not the card's 70
    assert await _beating("fresh", "aged", "gate", "unranked", ids=ids) == {"fresh"}


async def test_every_ranked_role_beats_a_deck_that_is_not_full_and_a_gate_zero_or_unranked_role_never_does():
    today = datetime.now(UTC).date()
    ids = await _deck_world(3, _on_deck("held", 50, today), _unread("low", today), _unread("gate", today),
                            _unread("unranked", today), ranks={"low": 5, "gate": GATE_ZERO})
    assert await _beating("low", "gate", "unranked", ids=ids) == {"low"}


async def test_with_open_seats_there_is_no_bar_and_only_as_many_of_the_best_as_there_are_seats_are_challengers():
    """Edited on purpose (docs/PRD.md 24.15b, 1; the owner, 2026-11-28): every ranked role beat a deck that was not
    full, however many; a new install does not read everything, so only as many of the best as there are open seats
    are challengers. Here two seats are open, and the best two of three ranked roles are."""
    today = datetime.now(UTC).date()
    ids = await _deck_world(3, _on_deck("held", 50, today), _unread("top", today), _unread("mid", today),
                            _unread("low", today), ranks={"top": 90, "mid": 80, "low": 5})
    assert await _beating("top", "mid", "low", ids=ids) == {"top", "mid"}
    async with db.session_factory()() as session:
        assert await deck.bar_for(session, OWNER) == deck.Bar(None, 2)


async def test_the_walk_and_the_sourcing_step_read_the_same_bar_for_a_role_the_bonus_lifts():
    """The sourcing step's bar was the raw read score (50 here) and the card's the lifted one (70). One function now
    (`deck.bar_of`, docs/PRD.md 24.15b, 2): the walk's bar (`deck.bar`, from a snapshot) and the sourcing step's
    (`deck.bar_for`) are the same number, 70."""
    today = datetime.now(UTC).date()
    await _deck_world(1, _on_deck("top", 90, today), _on_deck("held", 50, today), _unread("lifted", today),
                       ranks={"lifted": 60}, ready_to_launch_size=1)
    async with db.session_factory()() as session:
        snap = await deck._snapshot(session, OWNER)
        assert snap is not None
        assert deck.bar(snap) == await deck.bar_for(session, OWNER) == deck.Bar(70, 0)


async def _hand_place(*slugs: str, ids: dict) -> None:
    """The owner moved these roles by hand: a history line each, so the role is `Hold.PLACED` where it stands."""
    from app.jobsearch.pipeline import placement
    from app.trail import service as trail

    async with db.session_factory()() as session:
        for slug in slugs:
            trail.add(session, OWNER, event=placement.MOVED_EVENT, actor="person", who="Owner", sentence="moved",
                      link=("opportunity", ids[slug]))
        await session.commit()


async def test_a_hand_placed_weak_role_on_deck_sets_the_bar_in_the_walk_and_the_sourcing_step_alike():
    """The walk left a role the owner placed on deck out of its bar (60) while the card and the sourcing step counted
    it (30): one bar now (docs/PRD.md 24.15b, 2), the weakest number of every role on deck, placed or not."""
    today = datetime.now(UTC).date()
    ids = await _deck_world(2, _on_deck("weak", 30, today), _on_deck("a", 60, today), _on_deck("b", 70, today),
                            _unread("new", today), ranks={"new": 50}, ready_to_launch_size=1)
    await _hand_place("weak", ids=ids)
    async with db.session_factory()() as session:
        snap = await deck._snapshot(session, OWNER)
        assert snap is not None
        the_bar = await deck.bar_for(session, OWNER)
        assert deck.bar(snap) == the_bar
        assert the_bar.number is not None and the_bar.open == 0


async def test_a_deck_of_only_hand_placed_roles_has_a_bar_in_the_walk_as_on_the_card():
    today = datetime.now(UTC).date()
    ids = await _deck_world(2, _on_deck("one", 40, today), _on_deck("two", 70, today), ranks={}, ready_to_launch_size=1)
    await _hand_place("one", "two", ids=ids)
    async with db.session_factory()() as session:
        snap = await deck._snapshot(session, OWNER)
        assert snap is not None
        assert deck.bar(snap) == await deck.bar_for(session, OWNER)
        assert deck.bar(snap).number is not None


def _noting(waits):
    async def sleep(seconds):
        waits.append(seconds)

    return sleep


async def test_a_lookup_whose_write_finds_the_writer_busy_once_keeps_its_match(board, monkeypatch):
    role_id, _ = await _world()
    waits = []
    monkeypatch.setattr(busy_wait, "sleep", _noting(waits))
    real, calls = sourcing._claim_unsourced, []

    async def busy_once(session, rid):
        calls.append(rid)
        if len(calls) == 1:
            raise Busy("another call is writing and this one's turn did not come in time")
        return await real(session, rid)

    monkeypatch.setattr(sourcing, "_claim_unsourced", busy_once)
    assert await sourcing.lookup_own_boards(OWNER) == 1
    assert (await _role(role_id)).source_url == _link("401")
    assert board.reads == 1, "the board is not read again for the second try of the write"
    assert waits == [busy_wait.BUSY_WAIT_SECONDS], "the second try waits for the writer, as every night step does"


async def test_a_lookup_whose_write_is_busy_three_times_raises_and_the_employers_try_stays_taken(board, monkeypatch):
    role_id, employer_id = await _world()
    waits = []
    monkeypatch.setattr(busy_wait, "sleep", _noting(waits))

    async def busy(session, rid):
        raise Busy("another call is writing and this one's turn did not come in time")

    monkeypatch.setattr(sourcing, "_claim_unsourced", busy)
    with pytest.raises(Busy):
        await sourcing.lookup_own_boards(OWNER)
    assert waits == [busy_wait.BUSY_WAIT_SECONDS, 2 * busy_wait.BUSY_WAIT_SECONDS]
    assert employer_id in sourcing._own_site_tried
    assert (await _role(role_id)).sourced_at is None


# --- the look at one role (2.40.0, F9 and the owner's decision 2: "If its not found, its not real") -------------------


async def test_a_look_that_reads_the_board_and_finds_the_posting_answers_found_and_writes_nothing(board):
    role_id, _ = await _world()
    look = await sourcing.look_on_own_site(OWNER, role_id)
    assert (look.status, look.link) == (sourcing.OWN_FOUND, _link("401")) and board.reads == 1
    assert (await _role(role_id)).sourced_at is None, "the caller keeps the address, the look writes none"


async def test_a_look_that_read_the_board_and_found_no_posting_with_the_title_answers_missing(board):
    board.postings[:] = [{"title": "Finance Manager", "url": _link("402"), "apply_url": None}]
    role_id, _ = await _world()
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_MISSING
    assert (await _role(role_id)).sourced_at is None and board.reads == 1


async def test_a_miss_is_remembered_for_the_day_and_the_board_is_not_asked_again(board):
    board.postings[:] = [{"title": "Finance Manager", "url": _link("402"), "apply_url": None}]
    role_id, _ = await _world()
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_MISSING
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_MISSING
    assert board.reads == 1


async def test_a_board_read_fresh_by_the_night_that_holds_no_such_posting_answers_missing_without_a_read(board):
    role_id, employer_id = await _world()
    await _hold(employer_id, "402", "Finance Manager")
    async with db.session_factory()() as session:
        employer = await session.get(Employer, employer_id)
        employer.fetched_at, employer.fetch_ok = NOW - timedelta(hours=2), True
        await session.commit()
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_MISSING
    assert board.reads == 0


@pytest.mark.parametrize("error", [Refused("robots.txt says no"), polite.TurnLate("no turn"), RuntimeError("down")])
async def test_a_refused_rested_or_failed_read_concludes_nothing_and_is_not_asked_again(board, error):
    board.raises = error
    role_id, _ = await _world()
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_NOT_RUN
    if not isinstance(error, polite.TurnLate):  # a turn that did not come takes no try; the others are one a day
        assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_NOT_RUN
        assert board.reads == 1


async def test_a_stopped_host_or_an_employer_with_no_address_concludes_nothing(monkeypatch, board):
    role_id, _ = await _world()
    monkeypatch.setattr(host_stops, "stopped_reason", lambda url: "stopped after a refusal")
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_NOT_RUN
    bare, _ = await _world(address=False, company="Bare")
    assert (await sourcing.look_on_own_site(OWNER, bare)).status == sourcing.OWN_NOT_RUN
    assert board.reads == 0


async def test_two_postings_with_the_title_conclude_nothing(board):
    board.postings.append({"title": TITLE, "url": _link("402"), "apply_url": None})
    role_id, _ = await _world()
    assert (await sourcing.look_on_own_site(OWNER, role_id)).status == sourcing.OWN_NOT_RUN


async def _own_site_answer(monkeypatch, status):
    from uuid import uuid4

    from app.jobsearch.browser import code as browser_code
    from app.jobsearch.browser import pace as browser_pace

    job = browser_code.Job("i", browser_pace.SOURCE, _link("403"), "board.example", TITLE, False,
                           role_id=uuid4(), company="Initech")

    async def look(owner, role_id):
        return sourcing.OwnSite(status)

    monkeypatch.setattr(sourcing, "look_on_own_site", look)
    return job, await browser_code._on_its_own_site(job, OWNER)


async def test_a_source_item_whose_employer_board_has_no_such_posting_is_gone_with_the_not_found_note(monkeypatch):
    """R-ROL-02: a read board with no posting of the title ends the role, with the owner's words as the note."""
    from app.jobsearch.browser import pace as browser_pace

    job, got = await _own_site_answer(monkeypatch, sourcing.OWN_MISSING)
    assert got == {"result": browser_pace.GONE, "url": job.link, "note": "Not found on the employer's site"}


async def test_a_source_item_whose_own_site_look_did_not_run_concludes_nothing(monkeypatch):
    """R-ROL-02: a look that did not run is None, so the board's public page is read as before."""
    _, got = await _own_site_answer(monkeypatch, sourcing.OWN_NOT_RUN)
    assert got is None
