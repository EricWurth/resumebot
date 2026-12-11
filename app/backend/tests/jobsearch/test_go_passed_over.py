"""Launch says why it passed over a Ready to Launch role, or did not reach it (`go_notes`, docs/PRD.md path 18; the
owner, 2026-11-29: "When Launch passes over a Ready to Launch role, record why"). The words are kept in `go_skip`,
with the
time, where the card already shows Launch's word on a role; a note holds nothing (it is no skip), and a role's real
skip reason is never replaced by one. Everything is made up; the window is a stand-in."""

from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch import go_notes, stages
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks, go_status
from app.jobsearch.models import GoRun, Opportunity
from app.jobsearch.pipeline import board, placement
from app.jobsearch.pipeline import row as role_row
from app.jobsearch.writing import packets
from tests.jobsearch.test_apply_go_tabs import _go, _world
from tests.jobsearch.test_go_checks import _packet, _roles, role
from tests.support import OWNER, fake_open_links


def _says(role_: Opportunity, kind: str, why: str) -> bool:
    text = role_.go_skip or ""
    return text.startswith(f"{kind} at ") and text.endswith(f": {why}.") and go_notes.is_note(text)


async def test_a_role_being_rechecked_says_why_launch_passed_it_over_with_the_time(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9), role("b", fit=8, analysis_state="waiting"))
    await _packet("a", "ready")
    await _go()
    roles = await _roles()
    assert _says(roles["b"], go_notes.PASSED, go_notes.RECHECKING)
    assert " at " in roles["b"].go_skip.split(":")[0]  # a time is named
    assert roles["a"].go_skip is None


async def test_a_role_no_read_graded_says_why_launch_passed_it_over(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    await _world(role("a", fit=9), role("u", fit=8, analysis_state=None, analysis={}))
    await _packet("a", "ready")
    await _go()
    assert _says((await _roles())["u"], go_notes.PASSED, go_notes.UNGRADED)


def test_the_card_reads_the_note_as_it_is_and_a_skip_with_launchs_words():
    note = go_notes.words(go_notes.PASSED, go_notes.RECHECKING, "1:05 AM")
    assert role_row._next(SimpleNamespace(status=stages.READY_TO_LAUNCH, go_opened_at=None, go_skip=note),
                          SimpleNamespace(floor=None)) == note
    skipped = SimpleNamespace(status=stages.READY_TO_LAUNCH, go_opened_at=None, go_skip="It has no apply link.")
    assert role_row._next(skipped, SimpleNamespace(floor=None)) == "Launch in Browser skips it: It has no apply link."


async def test_a_role_beyond_the_days_places_says_the_run_did_not_reach_it(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    monkeypatch.setattr(board, "ready_size", lambda settings: 1)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _go()
    roles = await _roles()
    assert _says(roles["b"], go_notes.NOT_REACHED, go_notes.PLACES_FILLED)
    assert roles["a"].go_skip is None and roles["a"].go_opened_at is not None


async def test_a_run_that_fails_says_on_the_roles_it_did_not_reach_why_it_ended(js, monkeypatch):
    """Was: a failure while opening the first role left the second not reached. Now the checks come first and the tabs
    open at the end (the owner, 2026-12-01; PRD 15.1.7), so the run fails in a check: the roles before it are prepared
    and open, the one after it was not reached and says why."""
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    real, turns = go_checks.Examiner.examine, []

    async def examine(self, session, role_):
        turns.append(1)
        if len(turns) == 2:
            raise ValueError("the check broke")
        return await real(self, session, role_)

    monkeypatch.setattr(go_checks.Examiner, "examine", examine)
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    for slug in ("a", "b", "c"):
        await _packet(slug, "ready")
    with pytest.raises(ValueError):
        await _go()
    roles = await _roles()
    assert _says(roles["c"], go_notes.NOT_REACHED, go_notes.FAILED_RUN.format(what="ValueError"))
    assert roles["a"].go_skip is None and roles["a"].go_opened_at is not None, "prepared: the failed run opens it"
    assert len(opened) == 1


async def test_a_browser_that_cannot_start_says_so_on_each_role_it_could_not_open(js, monkeypatch):
    async def cannot(links, **kw):
        raise OSError("no browser")

    monkeypatch.setattr(apply_go, "go_launch", cannot)
    await _world(role("a", fit=9), role("b", fit=8))
    await _packet("a", "ready")
    await _packet("b", "ready")
    await _go()
    roles = await _roles()
    assert _says(roles["a"], go_notes.PASSED, go_notes.NO_BROWSER)
    assert _says(roles["b"], go_notes.PASSED, go_notes.NO_BROWSER)
    assert roles["a"].go_opened_at is None


async def test_an_app_that_stops_mid_run_says_on_the_waiting_roles_that_they_were_not_reached(js):
    await _world(role("a", fit=9), role("b", fit=8), role("c", fit=7))
    ids = {r.slug: r.id for r in (await _roles()).values()}
    async with db.session_factory()() as session:
        session.add(GoRun(owner=OWNER, state={**go_status.fresh(), "phase": "checking", "done": False,
                                              "waiting": [str(ids["b"])],
                                              "current": {"id": str(ids["a"]), "title": "t", "company": "c"}}))
        await session.commit()
    async with db.session_factory()() as session:
        await apply_go.settle_runs(session, OWNER)
        await session.commit()
    roles = await _roles()
    assert _says(roles["a"], go_notes.NOT_REACHED, go_notes.APP_STOPPED)
    assert _says(roles["b"], go_notes.NOT_REACHED, go_notes.APP_STOPPED)
    assert roles["c"].go_skip is None
    async with db.session_factory()() as session:
        assert "waiting" not in (await session.get(GoRun, OWNER)).state


async def test_a_note_never_replaces_a_real_skip_and_a_new_run_clears_the_old_notes(js, monkeypatch):
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links([]))
    monkeypatch.setattr(board, "ready_size", lambda settings: 1)
    old = go_notes.words(go_notes.NOT_REACHED, go_notes.APP_STOPPED, "1:00 AM")
    await _world(role("a", fit=9), role("b", fit=8, go_skip="It has no apply link."),
                 role("c", fit=7, go_skip=old))
    await _packet("a", "ready")
    await _go()
    roles = await _roles()
    assert roles["b"].go_skip == "It has no apply link."
    assert _says(roles["c"], go_notes.NOT_REACHED, go_notes.PLACES_FILLED)  # the old note was cleared, a new one said


async def test_a_note_holds_nothing_and_goes_when_the_research_is_back(js):
    note = go_notes.words(go_notes.PASSED, go_notes.RECHECKING, "1:05 AM")
    found = SimpleNamespace(go_skip=note)
    assert placement._applies(placement.Hold.SKIPPED, found, True, True, {}, "waiting") is False
    found.go_skip = "It has no apply link."
    assert placement._applies(placement.Hold.SKIPPED, found, True, True, {}, "waiting") is True
    await _world(role("r", fit=9, go_skip=note, analysis_state="done"), role("w", fit=8, go_skip=note,
                                                                           analysis_state="waiting"))
    async with db.session_factory()() as session:
        left, fixed = await packets.stale_go_skips(session, OWNER)
    assert [r.slug for r in fixed] == ["r"] and left == []


def test_the_words_name_the_time_and_fit_the_field():
    text = go_notes.words(go_notes.PASSED, "x" * 400, "1:05 AM")
    assert len(text) == 300 and text.startswith("Launch passed it over at 1:05 AM: ")
