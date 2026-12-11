"""Launch opens a role's link in the browser the owner chose, and a role with no link stays out of Ready to Launch (the
owner, 2026-11-21: "we launch based on the setting we set. firefox right?"; "The only reason it shouldn't open them is
if we don't have a link. If we don't have a link, it shouldn't be in ready to launch."; "either they are valid
psotings or they aren't"). The browser Launch opens is the owner's own, Chrome or Firefox, which loads any web
address, a board's too (made up here). Both values of `Settings.launch_browser` are covered. No browser is started."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks, launch_link
from app.jobsearch.missions import numbers as mission_numbers
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import board, favorites
from app.models.work import TrailEvent
from tests.builders import counted
from tests.jobsearch.test_apply_go_tabs import _go
from tests.jobsearch.test_apply_go_tabs import _world as _go_world
from tests.jobsearch.test_go_checks import _add, _packet, _prepare, pages, role  # noqa: F401  (pages: a fixture)
from tests.jobsearch.test_own_browser_board import EMPLOYER, OWN, own_browser_board  # noqa: F401  (a fixture)
from tests.jobsearch.test_pipeline_deck import _balance, _events, _fit, _role, _statuses, _world
from tests.support import OWNER, fake_open_links, save_settings

BOARD_ONLY = {"url": OWN, "apply_url": OWN, "source_url": None, "source_kind": "board"}
NO_ADDRESS = {"url": None, "apply_url": None, "source_url": "not a web address", "source_kind": "board"}


def _r(**kw) -> Opportunity:
    return Opportunity(owner=OWNER, slug="x", company="X", title="T", **kw)


# --- the link ---------------------------------------------------------------------------------------------------------


def test_a_role_whose_only_address_is_a_boards_has_that_link_whichever_browser_launch_opens(own_browser_board):  # noqa: F811
    only = _r(url=OWN, apply_url=OWN)
    assert launch_link.link_of(only) == OWN and launch_link.has_link(only)
    assert go_checks.link_of(only) == OWN


def test_the_employers_own_address_comes_first(own_browser_board):  # noqa: F811
    found = _r(url=OWN, apply_url=OWN, source_url=EMPLOYER, source_kind="employer")
    assert launch_link.link_of(found) == EMPLOYER


def test_no_address_at_all_is_no_link(own_browser_board):  # noqa: F811
    assert launch_link.link_of(_r(apply_url="not a web address")) is None
    assert launch_link.link_of(_r()) is None


# --- the posting check ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("browser", ["chrome", "firefox"])
async def test_go_checks_a_role_with_only_a_boards_address_and_keeps_it_when_code_cannot_tell(
        js, pages, monkeypatch, own_browser_board, browser):  # noqa: F811
    async def code_cannot_tell(fetch, found, link, today):
        return go_checks.UNREADABLE, "a job board's page"

    monkeypatch.setattr(go_checks, "_code_check", code_cannot_tell)
    await save_settings(OWNER, launch_browser=browser)
    await _add(role("a", fit=9, **BOARD_ONLY))
    out = await _prepare()
    assert [r.slug for r in out.ready] == ["a"] and out.skipped == []


# --- Ready to Launch: a role with no link has no place ------------------------------------------------------------


async def _links_world(browser: str, *roles: Opportunity, **settings) -> None:
    await _world(2, *roles, launch_browser=browser, **settings)


async def _pass() -> None:
    async with db.session_factory()() as session:
        await _balance(session)
        await session.commit()


@pytest.mark.parametrize("browser", ["chrome", "firefox"])
async def test_the_deck_gives_a_ready_place_to_a_role_whose_only_address_is_a_boards_in_either_browser(
        js, own_browser_board, browser):  # noqa: F811
    await _links_world(browser, _role("b", stages.SECOND_IMPRESSION, **BOARD_ONLY, **counted(), **_fit(90)),
                       _role("n", stages.SECOND_IMPRESSION, **NO_ADDRESS, **counted(), **_fit(95)),
                       ready_to_launch_size=1, second_impression_size=3)
    await _pass()
    assert await _statuses() == {"b": stages.READY_TO_LAUNCH, "n": stages.SECOND_IMPRESSION}, (
        "the better role has no address at all, so the place goes to the one the browser opens")


@pytest.mark.parametrize("browser", ["chrome", "firefox"])
async def test_a_role_with_no_address_in_ready_goes_back_to_second_impression_with_its_reason(
        js, own_browser_board, browser):  # noqa: F811
    await _links_world(browser, _role("n", stages.READY_TO_LAUNCH, **NO_ADDRESS, **counted(), **_fit(95)),
                       _role("ok", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, **counted(), **_fit(90)),
                       ready_to_launch_size=2)
    await _pass()
    assert await _statuses() == {"n": stages.SECOND_IMPRESSION, "ok": stages.READY_TO_LAUNCH}
    assert "no_link" in await _events("n")
    async with db.session_factory()() as session:
        said = await session.scalar(select(TrailEvent.sentence).where(TrailEvent.event == "no_link"))
    assert launch_link.LEFT_READY_WORDS in said


async def test_a_starred_or_hand_placed_role_with_no_link_goes_back_from_ready_and_one_opened_stays(
        js, own_browser_board):  # noqa: F811
    opened = datetime.now(UTC)
    await _links_world("chrome", _role("moved", stages.READY_TO_LAUNCH, **NO_ADDRESS, **counted(), **_fit(60)),
                       _role("opened", stages.READY_TO_LAUNCH, **NO_ADDRESS, go_opened_at=opened, **counted(),
                             **_fit(50)),
                       _role("starred", stages.READY_TO_LAUNCH, **NO_ADDRESS, favorited_at=opened, **counted(),
                             **_fit(40)),
                       ready_to_launch_size=3)
    await _pass()
    assert await _statuses() == {"moved": stages.SECOND_IMPRESSION, "opened": stages.READY_TO_LAUNCH,
                                 "starred": stages.SECOND_IMPRESSION}


async def test_a_move_to_ready_of_a_role_with_no_link_is_refused_in_words_and_the_role_stays(
        js, own_browser_board):  # noqa: F811
    await _links_world("chrome", _role("n", stages.SECOND_IMPRESSION, **NO_ADDRESS, **counted(), **_fit(60)))
    async with db.session_factory()() as session:
        role_id = await session.scalar(select(Opportunity.id))
        with pytest.raises(board.BoardError) as caught:
            await board.move(session, OWNER, role_id, stages.READY_TO_LAUNCH)
        assert "no link" in str(caught.value)
    assert await _statuses() == {"n": stages.SECOND_IMPRESSION}


async def test_a_star_on_a_read_role_with_no_link_does_not_move_it_and_says_why(js, own_browser_board):  # noqa: F811
    await _links_world("chrome", _role("n", stages.SECOND_IMPRESSION, **NO_ADDRESS, **counted(), **_fit(60)))
    async with db.session_factory()() as session:
        role_id = await session.scalar(select(Opportunity.id))
        _, done = await favorites.set_favorite(session, OWNER, role_id, True)
        await session.commit()
    assert done["moved"] is False and done["note"] == launch_link.NO_LINK_WORDS
    assert await _statuses() == {"n": stages.SECOND_IMPRESSION}


# --- every role in Ready holds a seat ---------------------------------------------------------------------------------


async def test_a_role_launch_skipped_counts_toward_the_size_so_the_column_holds_the_size_and_no_more(js):
    await _links_world(
        "chrome", _role("skipped", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, go_skip="Applied to Acme 3 days ago.",
                        **counted(), **_fit(10)),
        _role("a", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, **counted(), **_fit(95)),
        _role("b", stages.SECOND_IMPRESSION, apply_url=EMPLOYER, **counted(), **_fit(90)),
        ready_to_launch_size=2)
    await _pass()
    assert await _statuses() == {"skipped": stages.READY_TO_LAUNCH, "a": stages.READY_TO_LAUNCH,
                                 "b": stages.SECOND_IMPRESSION}


async def test_a_column_over_the_size_returns_the_lowest_free_roles_to_second_impression(js):
    await _links_world(
        "chrome", _role("high", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, **counted(), **_fit(95)),
        _role("mid", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, **counted(), **_fit(80)),
        _role("low", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, **counted(), **_fit(60)),
        _role("held", stages.READY_TO_LAUNCH, apply_url=EMPLOYER, go_skip="no", **counted(), **_fit(20)),
        ready_to_launch_size=2)
    await _pass()
    assert await _statuses() == {"high": stages.READY_TO_LAUNCH, "mid": stages.SECOND_IMPRESSION,
                                 "low": stages.SECOND_IMPRESSION, "held": stages.READY_TO_LAUNCH}


# --- Go opens it where the owner chose ----------------------------------------------------------------------------


@pytest.mark.parametrize("browser", ["chrome", "firefox"])
async def test_go_opens_a_role_whose_only_address_is_a_boards_in_the_browser_chosen(
        js, monkeypatch, own_browser_board, browser):  # noqa: F811
    in_chrome: list[str] = []
    launched: list[tuple] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(in_chrome, launched))
    await _go_world(role("a", fit=9, **BOARD_ONLY))
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"launch_browser": browser}, by="owner")
        await session.commit()
    await _packet("a", "ready")
    done = await _go()
    assert launched == [(browser, [OWN])]
    assert [o["title"] for o in done["opened"]] == ["Product Lead a"] and done["skipped"] == []
