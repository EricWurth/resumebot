"""An unread First Impression role above the bar (a challenger) says on its card the one reason the deck holds for it
and when that ends (docs/PRD.md 24.15b, 24.18): the card and the deck's walk read one ledger (`ledger_of_stored`,
`ledger`), and each reason has one wording (`row.CHALLENGE_WORDS`) that names no site. A role the browser gave up on
keeps its note, a role below the bar says nothing, and no challenger's card is left with an empty note. The board is
made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete

from app import db
from app.jobsearch import stages
from app.jobsearch.models import SOURCE_NEXT, BrowserDomain, Opportunity, StageMove
from app.jobsearch.pipeline import deck as pipeline
from app.jobsearch.pipeline import placement, row, stored_order
from app.sites import registry
from app.sites.registry import Registry
from app.sites.schema import Runbook
from app.timeutil import owner_zone
from tests.builders import counted, rank_roles
from tests.support import OWNER, POSTING_WORDS, PROFILE, load_profile

LINK = "https://www.followed.test/jobs/view/1"
GAP = placement.GAP_WORDS[0].upper() + placement.GAP_WORDS[1:]


@pytest.fixture
def made_up_board():
    doc = {"schema": 1, "key": "followed", "name": "Followed", "kind": "board", "hosts": ["followed.test"],
           "follow_to_employer": True, "reader": "madeup"}
    with registry.replaced(Registry([Runbook.model_validate(doc)], (), restricted_present=True, terms=())):
        yield


def _role(slug, marked=True, **extra):
    return Opportunity(owner=OWNER, slug=slug, company=f"Co {slug}", title=f"Role {slug}",
                       status=stages.FIRST_IMPRESSION, origin="tracker", match_key=f"co {slug}|role {slug}",
                       board_url=LINK, url=LINK, description=POSTING_WORDS,  # only a role with text is a challenger
                       analysis={SOURCE_NEXT: True} if marked else None, **{"sourced_at": None, **extra})


def _deck_role(fit: int) -> Opportunity:
    return Opportunity(
        owner=OWNER, slug="deck", company="Deck Co", title="Deck Role", status=stages.SECOND_IMPRESSION,
        origin="tracker", match_key="deck co|deck role", found=datetime.now(UTC).date(), fit=fit,
        fit_breakdown={"math": 1, "percent": fit, "asks": []}, **counted())


async def _stop(until):
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="followed.test", refusals=1, stopped_until=until,
                                  stopped_at=datetime.now(UTC) - timedelta(hours=1), stopped_for="refused with a 429"))
        await session.commit()


async def _settings(session, **extra):
    await load_profile(session, OWNER, settings={**PROFILE["settings"], "second_impression_size": 1,
                                                 "golden_on": False, "stale_on": False, **extra})


async def _cards(client) -> dict[str, str | None]:
    board = (await client.get("/api/v1/board", params={"column": stages.FIRST_IMPRESSION})).json()
    return {c["title"]: c["next"] for c in board["columns"][0]["cards"]}


async def _ranked_note(client, role, rank: int = 70, *, deck_fit: int | None = None):
    """The card's note of a ranked role; with `deck_fit`, one Second Impression role at that fit fills a deck of one."""
    async with db.session_factory()() as session:
        await _settings(session)
        session.add(role)
        if deck_fit is not None:
            session.add(_deck_role(deck_fit))
        await session.flush()
        await rank_roles(session, {role.id: rank})
        await stored_order.settle(session, OWNER)
        await session.commit()
    return (await _cards(client))[role.title]


def test_every_reason_has_its_own_wording_and_none_names_a_site():
    words = [row.CHALLENGE_WORDS[why] for why in pipeline.Why]
    assert len(set(words)) == len(words) and all(words)
    assert not any("followed" in w.lower() for w in words)


def test_a_reason_with_a_time_says_it_and_one_without_says_none():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    held = pipeline.Challenge(uuid.uuid4(), 70, pipeline.Why.BOARD_STOPPED, now + timedelta(days=1))
    assert row._challenge_words(held, now).startswith(row.CHALLENGE_WORDS[pipeline.Why.BOARD_STOPPED] + " until ")
    free = pipeline.Challenge(uuid.uuid4(), 70, pipeline.Why.LOOKUP_NEXT)
    assert row._challenge_words(free, now) == row.CHALLENGE_WORDS[pipeline.Why.LOOKUP_NEXT]


async def test_a_marked_role_whose_lookup_is_not_blocked_says_it_is_looked_up(client, made_up_board):
    assert await _ranked_note(client, _role("a")) == row.CHALLENGE_WORDS[pipeline.Why.LOOKUP_NEXT]


async def test_a_role_on_a_stopped_board_says_so_with_the_end_and_names_no_site(client, made_up_board):
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    note = await _ranked_note(client, _role("b"))
    assert note is not None
    assert note.startswith(row.CHALLENGE_WORDS[pipeline.Why.BOARD_STOPPED] + " until ")
    assert "Followed" not in note and "429" not in note


async def test_an_unmarked_role_above_the_bar_on_a_stopped_board_says_the_same(client, made_up_board):
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    note = await _ranked_note(client, _role("c", marked=False))
    assert note is not None
    assert note.startswith(row.CHALLENGE_WORDS[pipeline.Why.BOARD_STOPPED])


async def test_a_stop_that_has_ended_is_not_said(client, made_up_board):
    await _stop(datetime.now(UTC) - timedelta(minutes=1))
    assert await _ranked_note(client, _role("e")) == row.CHALLENGE_WORDS[pipeline.Why.LOOKUP_NEXT]


async def test_a_stop_with_no_end_says_no_time(client, made_up_board):
    await _stop(None)
    assert await _ranked_note(client, _role("i")) == row.CHALLENGE_WORDS[pipeline.Why.BOARD_STOPPED]


async def test_a_role_the_browser_gave_up_on_keeps_its_note(client, made_up_board):
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    note = await _ranked_note(client, _role("h", browser_note="the page showed nothing"))
    assert note == "The browser gave up after its tries: the page showed nothing"


async def test_a_role_below_the_bar_says_nothing(client, made_up_board):
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    assert await _ranked_note(client, _role("m", marked=False), 30, deck_fit=80) is None


async def test_a_role_above_a_full_decks_bar_has_a_note(client, made_up_board):
    assert await _ranked_note(client, _role("n"), 90, deck_fit=60) == row.CHALLENGE_WORDS[pipeline.Why.LOOKUP_NEXT]


async def test_with_open_seats_only_as_many_of_the_best_roles_as_seats_are_challengers(client, made_up_board):
    async with db.session_factory()() as session:
        await _settings(session)
        roles = [_role("o1", marked=False), _role("o2", marked=False)]
        session.add_all(roles)
        await session.flush()
        await rank_roles(session, {roles[0].id: 70, roles[1].id: 60})
        await stored_order.settle(session, OWNER)
        await session.commit()
    cards = await _cards(client)
    assert cards["Role o1"] == row.CHALLENGE_WORDS[pipeline.Why.LOOKUP_NEXT] and cards["Role o2"] is None


async def test_a_role_in_another_stage_says_nothing_of_the_lookup(client, made_up_board):
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    role = _role("k")
    role.status = stages.SECOND_IMPRESSION
    async with db.session_factory()() as session:
        session.add(role)
        await session.commit()
    board = (await client.get("/api/v1/board", params={"column": stages.SECOND_IMPRESSION})).json()
    cards = [c for col in board["columns"] for c in col["cards"] if c["title"] == role.title]
    assert [c["next"] for c in cards] == [None]


async def test_no_challenger_card_has_an_empty_note(client, made_up_board):
    """Whatever holds the roles above a full deck's bar (a stopped board, the gap), each card says why. A role with no
    text of its posting is no challenger (PRD 24.24, the owner, 2026-11-30): it has no number to be above the bar."""
    await _stop(datetime.now(UTC) + timedelta(hours=5))
    async with db.session_factory()() as session:
        await _settings(session, days_between_employer_applications=14)
        roles = [_role("p1"), _role("p2", marked=False),
                 Opportunity(owner=OWNER, slug="g", company="Gap Co", title="Role g", status=stages.FIRST_IMPRESSION,
                             origin="tracker", match_key="gap co|role g", description=POSTING_WORDS),
                 _deck_role(50),
                 _applied_at("Gap Co"), _applied_at("Gap Co", "applied2")]
        session.add_all(roles)
        await session.flush()
        await rank_roles(session, {r.id: 90 for r in roles[:3]})
        await stored_order.settle(session, OWNER)
        await session.commit()
    cards = {t: n for t, n in (await _cards(client)).items() if t.startswith("Role ")}
    assert set(cards) == {"Role p1", "Role p2", "Role g"}
    assert all(cards.values()), cards
    assert cards["Role g"].startswith(GAP)


def _gap_role(slug, company="Gap Co", **extra):
    return Opportunity(owner=OWNER, slug=slug, company=company, title=f"Role {slug}", status=stages.FIRST_IMPRESSION,
                       origin="tracker", match_key=f"{company.lower()}|role {slug}", description=POSTING_WORDS, **extra)


async def _gap_note(client, role, *, days: int | None = 14, applied: str = stages.APPLIED):
    """The card's note of `role` when "Gap Co" has a role at `applied` that became Applied 2 days ago (a role in
    Gone Quiet that never did has no such move)."""
    async with db.session_factory()() as session:
        await _settings(session, days_between_employer_applications=days)
        earlier = Opportunity(
            owner=OWNER, slug="applied", company="Gap Co", title="Applied Role", status=applied,
            origin="tracker", match_key="gap co|applied role", created_at=datetime.now(UTC) - timedelta(days=2))
        plain = _applied_at("Gap Co", slug="applied2", days=2)  # a second application, which makes the gap hold
        session.add_all([role, earlier, plain])
        await session.flush()
        # the moves a status change writes (at this moment) are replaced by the one that says when it became Applied
        await session.execute(delete(StageMove).where(StageMove.role_id.in_([earlier.id, plain.id])))
        for made in ((earlier, plain) if applied != stages.GONE_QUIET else (plain,)):
            session.add(StageMove(owner=OWNER, role_id=made.id, from_status=stages.READY_TO_LAUNCH,
                                  to_status=stages.APPLIED, at=datetime.now(UTC) - timedelta(days=2)))
        await session.flush()
        await rank_roles(session, {role.id: 70})
        await stored_order.settle(session, OWNER)
        await session.commit()
    return (await _cards(client))[role.title]


async def test_an_unread_role_at_an_employer_applied_to_within_the_gap_says_no_place_is_offered(client):
    """Owner 3 (2026-11-28, option a): the held card says the date the gap ends: applied 2 days ago, a gap of 14."""
    ends = datetime.now(UTC).astimezone(owner_zone()).date() + timedelta(days=12)
    assert await _gap_note(client, _gap_role("o")) == f"{GAP} until {ends.strftime('%b')} {ends.day}"


async def test_a_withdrawn_or_discussed_application_still_holds_the_gap_and_a_rejected_one_frees_a_spot(client):
    """The owner, 2026-11-30: two within the days hold the third; only an active rejection frees a spot."""
    ends = datetime.now(UTC).astimezone(owner_zone()).date() + timedelta(days=12)
    for status in (stages.WITHDREW, stages.ACTIVE_DISCUSSION):
        async with db.session_factory()() as session:
            await session.execute(delete(Opportunity))
            await session.execute(delete(StageMove))
            await session.commit()
        note = await _gap_note(client, _gap_role(f"s{status}"), applied=status)
        assert note == f"{GAP} until {ends.strftime('%b')} {ends.day}", status


async def test_a_rejected_application_leaves_one_and_the_gap_holds_nothing(client):
    assert await _gap_note(client, _gap_role("j"), applied=stages.REJECTED) == row.CHALLENGE_WORDS[
        pipeline.Why.READ_NEXT]


async def test_a_role_that_never_became_applied_does_not_hold_the_gap(client):
    assert await _gap_note(client, _gap_role("u"), applied=stages.GONE_QUIET) == row.CHALLENGE_WORDS[
        pipeline.Why.READ_NEXT]


async def test_a_role_at_another_employer_says_nothing_of_the_gap(client):
    assert await _gap_note(client, _gap_role("p", company="Other Co")) == row.CHALLENGE_WORDS[pipeline.Why.READ_NEXT]


async def test_a_blank_gap_says_nothing_of_it(client):
    assert await _gap_note(client, _gap_role("q"), days=None) == row.CHALLENGE_WORDS[pipeline.Why.READ_NEXT]


async def test_a_starred_role_at_an_employer_within_the_gap_says_nothing_of_it(client):
    assert await _gap_note(client, _gap_role("r", favorited_at=datetime.now(UTC))) is None


async def _parity(roles, extra=(), *, stops=(), settings=None):
    """Make these roles (ranked 90, with `extra` unranked or other rows beside them), and read their reasons twice: as
    the card does (`ledger_of_stored`) and as the deck's walk does (`ledger` of a snapshot). Returns the card's as codes
    by role."""
    async with db.session_factory()() as session:
        await _settings(session, **(settings or {}))
        session.add_all([*roles, *extra, *stops])
        await session.flush()
        ids = {r.id: r.slug for r in roles}
        await rank_roles(session, {i: 90 for i in ids})
        await stored_order.settle(session, OWNER)
        await session.commit()
        by_card = await pipeline.ledger_of_stored(session, OWNER, {i: 90 for i in ids})
        snap = await pipeline._snapshot(session, OWNER)
        assert snap is not None
        by_walk = {c.role_id: c for c in pipeline.ledger(snap)}
        await session.rollback()
    both = by_card.keys() & by_walk.keys()
    assert both, "the walk and the card must both have a challenger to compare"
    assert {i: by_card[i].code for i in both} == {i: by_walk[i].code for i in both}
    assert {i: by_card[i].until for i in both} == {i: by_walk[i].until for i in both}
    return {slug: by_card[i].code for i, slug in ids.items() if i in by_card}


def _stopped(domain, why, until):
    return BrowserDomain(owner=OWNER, domain=domain, refusals=1, stopped_until=until,
                         stopped_at=datetime.now(UTC) - timedelta(hours=1), stopped_for=why)


def _applied_at(company, slug="applied", days=2):
    return Opportunity(owner=OWNER, slug=slug, company=company, title=f"Applied {slug}", status=stages.APPLIED,
                       origin="tracker", match_key=f"{company.lower()}|applied {slug}",
                       created_at=datetime.now(UTC) - timedelta(days=days))


async def test_the_cards_reasons_are_the_decks_for_the_same_roles_whatever_the_reason(client, made_up_board):
    """The card reads the stored numbers and the deck's walk reads the roles' own: one `_why`, so the same code for
    every reason a full deck's challenger can have (Lane D of 2.39.0 covered two of them)."""
    later = datetime.now(UTC) + timedelta(hours=5)
    roles = [
        _role("stopped", marked=False),
        _gap_role("gap"),
        _gap_role("plain", company="Plain Co"),
        _gap_role("reading", company="Reading Co", analysis_state="waiting", analysis_claimed_at=datetime.now(UTC)),
        _gap_role("failed", company="Failed Co", analysis_state="failed"),
    ]
    codes = await _parity(
        roles, [_deck_role(50), _applied_at("Gap Co"), _applied_at("Gap Co", "applied2")],
        stops=[_stopped("followed.test", "refused with a 429", later)],
        settings={"days_between_employer_applications": 14})
    assert codes == {
        "stopped": pipeline.Why.BOARD_STOPPED, "gap": pipeline.Why.EMPLOYER_GAP, "plain": pipeline.Why.READ_NEXT,
        "reading": pipeline.Why.READING, "failed": pipeline.Why.GIVEN_UP}


async def test_the_analysis_summary_says_how_many_challengers_it_held_and_why(client, made_up_board):
    """The diagnosis's F7: one line, the count and the reasons, most common first."""
    from app.jobsearch.missions.kinds import analyse

    await _parity(
        [_gap_role("gap"), _gap_role("plain", company="Plain Co")],
        [_deck_role(50), _applied_at("Gap Co"), _applied_at("Gap Co", "applied2")],
        settings={"days_between_employer_applications": 14})
    async with db.session_factory()() as session:
        words = await analyse.held_words(session, OWNER)
    assert words == "Held 1 challenger: 1 its employer has two applications within the gap."


async def test_the_analysis_summary_says_when_no_challenger_was_held(client, made_up_board):
    from app.jobsearch.missions.kinds import analyse

    async with db.session_factory()() as session:
        await _settings(session)
        assert await analyse.held_words(session, OWNER) == "No challenger was held."


async def test_the_cards_reasons_are_the_decks_for_open_seats(client, made_up_board):
    """With open seats: a marked board role is looked up, an unmarked one waits for the ranking."""
    roles = [_role("look"), _role("rank", marked=False)]
    unranked = Opportunity(owner=OWNER, slug="cd", company="Cd Co", title="Cd Role", status=stages.CLEANSED_DATA,
                           origin="tracker", match_key="cd co|cd role")
    codes = await _parity(roles, [unranked])
    assert codes == {"look": pipeline.Why.LOOKUP_NEXT, "rank": pipeline.Why.WAITING_FOR_RANKING}


async def test_the_card_and_the_walk_both_wait_for_the_ranking_when_the_deck_is_held_by_roles_with_no_number(
        client, made_up_board):
    """The card said a role was looked up while the walk waited: it counted a deck role with no number as a seat, the
    walk does not (docs/PRD.md 24.15b: a role on deck with no number holds no seat). One definition now."""
    nameless = Opportunity(owner=OWNER, slug="nn", company="Nn Co", title="Nn Role", status=stages.SECOND_IMPRESSION,
                           origin="scout", match_key="nn co|nn role")
    unranked = Opportunity(owner=OWNER, slug="cd", company="Cd Co", title="Cd Role", status=stages.CLEANSED_DATA,
                           origin="tracker", match_key="cd co|cd role")
    codes = await _parity([_role("look", marked=False)], [nameless, unranked])
    assert codes == {"look": pipeline.Why.WAITING_FOR_RANKING}


async def test_the_card_and_the_walk_agree_with_a_hand_placed_role_on_deck(client, made_up_board):
    from app.jobsearch.pipeline import placement
    from app.trail import service as trail

    placed = _deck_role(40)
    unranked = Opportunity(owner=OWNER, slug="cd", company="Cd Co", title="Cd Role", status=stages.CLEANSED_DATA,
                           origin="tracker", match_key="cd co|cd role")
    async with db.session_factory()() as session:
        session.add(placed)
        await session.flush()
        trail.add(session, OWNER, event=placement.MOVED_EVENT, actor="person", who="Owner", sentence="moved",
                  link=("opportunity", placed.id))
        await session.commit()
    codes = await _parity([_role("look", marked=False)], [unranked], settings={"second_impression_size": 2})
    assert codes == {"look": pipeline.Why.WAITING_FOR_RANKING}


def test_the_parity_tests_name_every_reason_a_challenger_can_have():
    """The two parity tests above between them see every `Why` but the two they cannot make: `NO_ITEM` is a defect
    state nothing produces, and `WAITING_FOR_FACT` needs a Must with an unknown fact (`placement`, tested there)."""
    seen = {pipeline.Why.BOARD_STOPPED, pipeline.Why.EMPLOYER_GAP, pipeline.Why.READ_NEXT,
            pipeline.Why.GIVEN_UP, pipeline.Why.READING, pipeline.Why.LOOKUP_NEXT, pipeline.Why.WAITING_FOR_RANKING}
    assert set(pipeline.Why) - seen == {pipeline.Why.NO_ITEM, pipeline.Why.WAITING_FOR_FACT}


MUST_YEARS = {"id": "must-years", "kind": "job_fact", "section": "posting", "fact": "experience_years", "op": "<=",
              "value": 5}


async def test_a_card_is_made_when_a_dial_gate_is_set_and_the_page_loads_only_the_ledger_columns(client, made_up_board):
    """Found by the live update of 2.39.0: with a Must on a dial set, the card's one reason asked the role for its gate
    facts, a column the ledger had not loaded, and the page answered 500 (a lazy load in the page's own session)."""
    role = _role("dial")
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates={"location": {}, "other": [MUST_YEARS]},
                           settings={**PROFILE["settings"], "second_impression_size": 1, "golden_on": False,
                                     "stale_on": False})
        session.add_all([role, _deck_role(50)])
        await session.flush()
        await rank_roles(session, {role.id: 70})
        await stored_order.settle(session, OWNER)
        await session.commit()
    assert (await _cards(client))[role.title]


async def test_a_read_role_held_by_the_employer_gap_says_so_on_its_card(client):
    """Found by the 2.40.0 rehearsal: a read First Impression role above the bar that the gap keeps off the deck had an
    empty note (24.15b, 24.18). Applied 2 days ago, a gap of 14."""
    ends = datetime.now(UTC).astimezone(owner_zone()).date() + timedelta(days=12)
    note = await _gap_note(client, _gap_role("rd", **counted()))
    assert note == f"{GAP} until {ends.strftime('%b')} {ends.day}"
