"""Go opens the employer's own posting when it is known (`go_checks.link_of`), and skips a role at an employer the owner
applied to within the owner's number of days (`Settings.days_between_employer_applications`, blank = off): Go's checks,
its refill and the 6:30 tabs, all one path. Synthetic roles and employers only."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import case, event, func, or_, select

from app import db
from app.jobsearch.browser import go as apply_go
from app.jobsearch.browser import go_checks
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import numbers as mission_numbers
from app.jobsearch.models import Opportunity, StageMove
from app.jobsearch.pipeline import row as role_row
from app.timeutil import owner_today, owner_zone
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_go_checks import _add, _packet, _prepare, _roles, pages, role  # noqa: F401
from tests.support import OWNER, fake_open_links, save_settings

pytestmark = pytest.mark.usefixtures("example_world")


def _opens(older_days_ago: int, days: int) -> str:
    """The day a spot is expected: the older counted application plus the days, as the note words it."""
    day = (datetime.now(UTC) - timedelta(days=older_days_ago)).astimezone(owner_zone()).date() + timedelta(days=days)
    return f"{day:%b} {day.day}"


#: Acme with applications 3 and 9 days ago and the gap at 14 days (and at 7 for the Go test: 3 and 2 days ago).
ACME_NOTE = f"Two applications to Acme in the last 14 days; a place is expected on {_opens(9, 14)}."

EMPLOYER_POSTING = "https://jobs.acme.example.test/careers/product-lead-4471"


def _r(**kw) -> Opportunity:
    return Opportunity(owner=OWNER, slug="x", company="X", title="T", **kw)


def test_the_employers_own_posting_is_opened_over_the_board_link():
    r = _r(url="https://www.board.test/jobs/view/123456/", apply_url="https://www.board.test/jobs/view/123456/",
           source_url=EMPLOYER_POSTING, source_kind="employer")
    assert go_checks.link_of(r) == EMPLOYER_POSTING


def test_a_source_that_is_not_the_employers_is_not_preferred():
    r = _r(url="https://www.board.test/jobs/view/123456/", source_url=EMPLOYER_POSTING, source_kind="board")
    assert go_checks.link_of(r) == "https://www.board.test/jobs/view/123456/"
    r = _r(url="https://www.board.test/jobs/view/123456/", source_url="not a link", source_kind="employer")
    assert go_checks.link_of(r) == "https://www.board.test/jobs/view/123456/"


def test_a_bare_careers_home_is_not_preferred_over_a_known_posting_link():
    home = "https://careers.acme.example.test/"
    r = _r(apply_url=home, url=EMPLOYER_POSTING)
    assert go_checks.link_of(r) == EMPLOYER_POSTING
    r = _r(url=EMPLOYER_POSTING, source_url=home, source_kind="employer")
    assert go_checks.link_of(r) == EMPLOYER_POSTING
    assert go_checks.link_of(_r(apply_url=home)) == home, "a home page is still better than nothing"


def _at(slug: str, company: str, fit: int) -> Opportunity:
    made = role(slug, fit=fit)
    made.company, made.match_key = company, f"{company.lower()}|product lead {slug}"
    return made


async def _applied(company: str, days_ago: int, status: str = "applied", reason: str | None = None) -> None:
    async with db.session_factory()() as session:
        done = Opportunity(owner=OWNER, slug=f"done-{company}-{days_ago}-{status}", company=company,
                           title="Other Role", status="applied", origin="scout",
                           match_key=f"{company.lower()}|other role-{days_ago}-{status}")
        session.add(done)
        await session.flush()
        if status != "applied":  # it became Applied, then ended or moved on
            done.status = status
            done.ended_reason = reason or done.ended_reason
        then = datetime.now(UTC) - timedelta(days=days_ago)
        moves = (await session.scalars(select(StageMove).where(StageMove.role_id == done.id))).all()
        for move in moves:  # the app writes its own move for the new role; this one is the day it became Applied
            move.at = then
        if not moves:
            session.add(StageMove(owner=OWNER, role_id=done.id, from_status=None, to_status="applied", at=then))
        await session.commit()


async def _days(n):
    async with db.session_factory()() as session:
        await mission_numbers.save(session, OWNER, {"days_between_employer_applications": n}, by="owner")
        await session.commit()


async def test_a_role_at_an_employer_applied_to_within_the_days_is_skipped_with_its_reason_and_stays_ready(
        js, pages, monkeypatch):  # noqa: F811
    await save_settings(OWNER, ready_to_launch_size=2)
    await _days(14)
    await _applied("Acme", 3)
    await _applied("Acme", 9)
    await _add(_at("a", "Acme", 9), role("b", fit=8), role("c", fit=7))
    out = await _prepare()
    assert [r.slug for r in out.ready] == ["b", "c"], "the batch is refilled from the next role"
    [skipped] = out.skipped
    assert skipped["title"] == "Product Lead a" and skipped["why"] == ACME_NOTE
    assert (await _roles())["a"].status == "ready_to_launch", "nothing is dropped"


async def test_an_application_under_the_other_spelling_of_the_employers_name_counts_for_the_gap(
        js, pages, monkeypatch):  # noqa: F811
    """Found when a role at "X Insurance Companies" was offered three days after an application to "X Insurance
    Group, Inc.": the two names had two keys, so the gap never saw the earlier application."""
    await save_settings(OWNER, ready_to_launch_size=2)
    await _days(14)
    await _applied("Northwind Insurance Group, Inc.", 3)
    await _applied("Northwind Insurance Group", 5)
    await _add(_at("a", "Northwind Insurance Companies", 9), role("b", fit=8))
    out = await _prepare()
    assert [r.slug for r in out.ready] == ["b"]
    [skipped] = out.skipped
    assert skipped["why"] == ("Two applications to Northwind Insurance Companies in the last 14 days; "
                              f"a place is expected on {_opens(5, 14)}.")
    assert (await _roles())["a"].status == "ready_to_launch", "nothing is dropped"


async def test_the_gap_is_off_by_default_and_an_older_application_does_not_count(js, pages, monkeypatch):  # noqa: F811
    await save_settings(OWNER, ready_to_launch_size=3)
    await _applied("Acme", 3)
    await _applied("Acme", 4)
    await _add(_at("a", "Acme", 9))
    assert [r.slug for r in (await _prepare()).ready] == ["a"], "blank: off"
    await _days(14)
    await _applied("Beta", 20)
    await _applied("Beta", 21)
    await _add(_at("b", "Beta", 8))
    out = await _prepare()
    assert "b" in [r.slug for r in out.ready] and [s["title"] for s in out.skipped] == ["Product Lead a"]


async def test_go_skips_the_employer_and_opens_the_roles_after_it(js, monkeypatch, pages):  # noqa: F811
    await save_settings(OWNER, ready_to_launch_size=1)
    opened: list[str] = []
    monkeypatch.setattr(apply_go, "go_launch", fake_open_links(opened))
    await _days(7)
    await _applied("Acme", 2, status="withdrew")  # not open, so the open-application limit stays out of it
    await _applied("Acme", 3, status="withdrew")
    await _add(_at("a", "Acme", 9), role("b", fit=8))
    await _packet("a")
    await _packet("b")
    body = await apply_go.go(OWNER, poll=0, wait=0)
    assert [o["title"] for o in body["opened"]] == ["Product Lead b"] and opened == [
        "https://careers.example.test/open/b"]
    # Replaced behaviour (the best-of queue): a role at an employer applied to within the gap takes no Ready place, so
    # the queue moves it out before Go walks it, and Go no longer skips it with a reason.
    assert (await _roles())["a"].status == "first_impression", "it holds no Ready place until the gap has passed"


async def test_the_setting_is_a_blank_by_default_number_on_the_go_mission():
    assert "days_between_employer_applications" in [n.name for n in mission_numbers.NUMBERS[missions.GO]]
    from app.jobsearch.profile.schema import Settings
    assert Settings().days_between_employer_applications is None


async def test_a_skipped_role_carries_its_reason_on_its_card_and_clears_when_it_passes(js, pages, monkeypatch):  # noqa: F811
    await save_settings(OWNER, ready_to_launch_size=2)
    await _days(14)
    await _applied("Acme", 3)
    await _applied("Acme", 9)
    await _add(_at("a", "Acme", 9), role("b", fit=8), role("c", fit=7), role("d", fit=6))
    await _prepare()
    assert (await _roles())["a"].go_skip == ACME_NOTE
    async with db.session_factory()() as session:
        cols = {c["key"]: c for c in await role_row.columns(session, OWNER)}
    a = next(c for c in cols["ready_to_launch"]["cards"] if c["title"] == "Product Lead a")
    assert ACME_NOTE in a["next"], "the card says why Go passed it by"
    await _days(None)  # the gap ends; Go walks the role again and it passes
    await _prepare()
    assert (await _roles())["a"].go_skip is None


async def _held(company: str, today=None):
    async with db.session_factory()() as session:
        day = today or owner_today()
        return (await go_checks.gapped_employers(session, OWNER, day), await go_checks.gap_ends(session, OWNER, day))


async def test_one_application_in_the_days_holds_nothing(js):
    await _days(60)
    await _applied("Acme", 3)
    assert await _held("Acme") == (set(), {})


async def test_two_applications_hold_the_third_and_say_the_day_a_spot_opens(js):
    await _days(60)
    await _applied("Acme", 10)
    await _applied("Acme", 3)
    held, ends = await _held("Acme")
    [key] = held
    assert ends[key] == (datetime.now(UTC) - timedelta(days=10)).astimezone(owner_zone()).date() + timedelta(days=60)


async def test_three_applications_open_a_spot_when_the_second_oldest_passes_the_days(js):
    await _days(60)
    for ago in (50, 20, 3):
        await _applied("Acme", ago)
    _, ends = await _held("Acme")
    [end] = ends.values()
    assert end == (datetime.now(UTC) - timedelta(days=20)).astimezone(owner_zone()).date() + timedelta(days=60)


@pytest.mark.parametrize("status", [
    pytest.param("rejected", id="a_rejection_of_one_of_the_two_frees_the_spot_at_once"),
    pytest.param("gone_quiet", id="a_role_closed_with_the_rejection_reason_frees_a_spot_whatever_its_stage"),
])
async def test_a_role_rejected_or_closed_with_the_rejection_reason_frees_a_spot_whatever_its_stage(js, status):
    await _days(60)
    await _applied("Acme", 10)
    await _applied("Acme", 3, status=status, reason="they_said_no")
    assert await _held("Acme") == (set(), {})


async def test_a_withdrawn_or_gone_quiet_application_still_counts(js):
    await _days(60)
    await _applied("Acme", 10, status="withdrew")
    await _applied("Acme", 3, status="gone_quiet")
    held, _ = await _held("Acme")
    assert len(held) == 1


async def test_an_application_older_than_the_days_does_not_count(js):
    await _days(60)
    await _applied("Acme", 61)
    await _applied("Acme", 3)
    assert await _held("Acme") == (set(), {})


async def test_an_application_made_while_launch_runs_holds_the_next_role_at_its_employer(js, pages):  # noqa: F811
    """Found in the 2.49 audit: the gap was read once per run, so an application the mail or the owner's hand made
    mid-run was not seen by the roles examined after it (PRD 24.18)."""
    await _days(60)
    await _applied("Acme", 10)
    await _add(_at("a", "Acme", 9), _at("b", "Acme", 8))
    roles = await _roles()
    examiner = go_checks.Examiner(OWNER, within=timedelta(0))
    async with db.session_factory()() as session:
        await examiner.open(session)
        first = await examiner.examine(session, await session.get(Opportunity, roles["a"].id))
        assert first.active is True
        await session.commit()
    await _applied("Acme", 1)  # the second application, made while the run goes on
    async with db.session_factory()() as session:
        second = await examiner.examine(session, await session.get(Opportunity, roles["b"].id))
        await session.commit()
    await examiner.close()
    assert second.active is False
    assert any("Two applications to Acme" in why["why"] for why in second.skipped)


# --- what counts as an application, and whose (PRD 24.18) ---------------------------------------


async def _made(slug: str, company: str, status: str, created_days_ago: int, *moves: tuple[str, int],
                employer_id=None) -> None:
    """A role made `created_days_ago` days back, straight in `status`, with only the stage moves given (`(to, days
    ago)`; the one the models hook writes for its first status is dropped)."""
    async with db.session_factory()() as session:
        made = Opportunity(owner=OWNER, slug=slug, company=company, title=f"T {slug}", status=status, origin="tracker",
                           match_key=f"{company.lower()}|{slug}", employer_id=employer_id)
        session.add(made)
        await session.flush()
        for old in (await session.scalars(select(StageMove).where(StageMove.role_id == made.id))).all():
            await session.delete(old)
        made.created_at = datetime.now(UTC) - timedelta(days=created_days_ago)
        for to, ago in moves:
            session.add(StageMove(owner=OWNER, role_id=made.id, from_status=None, to_status=to,
                                  at=datetime.now(UTC) - timedelta(days=ago)))
        await session.commit()


async def test_a_role_moved_to_active_discussion_by_mail_counts_from_that_move(js):
    await _days(60)
    await _applied("Acme", 3)
    await _made("mailed", "Acme", "active_discussion", 40, ("active_discussion", 12))
    held, ends = await _held("Acme")
    assert len(held) == 1
    assert [*ends.values()] == [(datetime.now(UTC) - timedelta(days=12)).astimezone(owner_zone()).date()
                                + timedelta(days=60)], "the mail's move counts, not the creation day"


async def test_a_role_applied_then_discussed_still_counts_from_its_applied_move(js):
    await _days(60)
    await _applied("Acme", 3)
    await _made("both", "Acme", "active_discussion", 40, ("applied", 20), ("active_discussion", 5))
    _, ends = await _held("Acme")
    assert [*ends.values()] == [(datetime.now(UTC) - timedelta(days=20)).astimezone(owner_zone()).date()
                                + timedelta(days=60)]


async def test_a_tracker_role_with_no_move_counts_from_its_creation_but_gone_quiet_does_not(js):
    await _days(60)
    await _made("old", "Acme", "applied", 30)
    await _made("quiet", "Acme", "gone_quiet", 3)
    assert await _held("Acme") == (set(), {}), "one counted application holds nothing"
    await _made("new", "Acme", "rejected", 2)  # rejected frees a spot, so it is not counted either
    assert await _held("Acme") == (set(), {})
    await _made("more", "Acme", "applied", 4)
    held, _ = await _held("Acme")
    assert len(held) == 1


async def test_two_withdrawn_roles_that_were_never_applied_to_hold_nothing(js):
    await _days(60)
    await _made("w1", "Acme", "withdrew", 10)
    await _made("w2", "Acme", "withdrew", 3)
    assert await _held("Acme") == (set(), {})
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, company="Acme", title="T")
        assert await go_checks.employer_gap(session, OWNER, role, go_checks.Outcome(), owner_today()) is None


async def test_a_withdrawn_role_that_was_applied_to_still_counts(js):
    await _days(60)
    await _made("w1", "Acme", "withdrew", 10, ("applied", 9))
    await _made("w2", "Acme", "withdrew", 3, ("applied", 2))
    held, _ = await _held("Acme")
    assert len(held) == 1


async def test_two_roles_of_one_employer_record_under_different_names_share_one_gap(js):
    from tests.employer_builders import make_employer
    await _days(60)
    async with db.session_factory()() as session:
        record = await make_employer(session, "Northwind")
        await session.commit()
    await _made("a", "Northwind Holdings", "applied", 10, ("applied", 9), employer_id=record.id)
    await _made("b", "Zeta Subsidiary Ltd", "applied", 3, ("applied", 2), employer_id=record.id)
    held, ends = await _held("Northwind")
    assert held == set(ends) == {go_checks.gap_key(Opportunity(owner=OWNER, company="x", employer_id=record.id))}
    async with db.session_factory()() as session:
        third = Opportunity(owner=OWNER, company="Third Name", title="T", employer_id=record.id)
        assert await go_checks.employer_gap(session, OWNER, third, go_checks.Outcome(), owner_today()) is not None
        unrelated = Opportunity(owner=OWNER, company="Northwind Holdings", title="T")
        assert await go_checks.employer_gap(session, OWNER, unrelated, go_checks.Outcome(), owner_today()) is None, \
            "a role with no employer record is keyed by its name, as before"


async def _moved_to_discussion(company: str, days_ago: int, *, origin: str = "scout", applied_move: bool = False,
                               opened: bool = False) -> None:
    """A role that sits in Active Discussion because a move into it is on record (a mail's), with the origin it came in
    by, optionally an Applied move before it or a Launch that opened it."""
    async with db.session_factory()() as session:
        then = datetime.now(UTC) - timedelta(days=days_ago)
        made = Opportunity(owner=OWNER, slug=f"talk-{origin}-{days_ago}-{applied_move}-{opened}", company=company,
                           title="Mail Role", status="active_discussion", origin=origin, created_at=then,
                           go_opened_at=then if opened else None,
                           match_key=f"{company.lower()}|mail-{origin}-{days_ago}")
        session.add(made)
        await session.flush()
        for move in (await session.scalars(select(StageMove).where(StageMove.role_id == made.id))).all():
            await session.delete(move)
        if applied_move:
            session.add(StageMove(owner=OWNER, role_id=made.id, from_status=None, to_status="applied", at=then))
        session.add(StageMove(owner=OWNER, role_id=made.id, from_status="landing_zone", to_status="active_discussion",
                              at=then))
        await session.commit()


@pytest.mark.parametrize("kind", [{"origin": "tracker"}, {"origin": "email"}, {"origin": "scout", "applied_move": True},
                                  {"origin": "scout", "opened": True}, {"origin": "owner", "applied_move": True},
                                  {"origin": "owner", "opened": True}])
async def test_a_move_into_active_discussion_counts_for_a_role_the_owner_applied_to(js, pages, kind):  # noqa: F811
    await save_settings(OWNER, ready_to_launch_size=2)
    await _days(14)
    await _moved_to_discussion("Acme", 3, **kind)
    await _applied("Acme", 9)
    await _add(_at("a", "Acme", 9), role("b", fit=8))
    out = await _prepare()
    assert [r.slug for r in out.ready] == ["b"], "the two applications hold the employer"


@pytest.mark.parametrize("origin", ["scout", "owner"])
async def test_a_move_into_active_discussion_by_a_mail_alone_is_no_application_for_a_role_not_from_tracker_or_mail(
        js, pages, origin):  # noqa: F811
    """Found 2026-12-07: a mail moved a role the owner never applied to; it must not hold its employer (2.58.2: an
    owner-origin role too)."""
    await save_settings(OWNER, ready_to_launch_size=2)
    await _days(14)
    await _moved_to_discussion("Acme", 3, origin=origin)
    await _applied("Acme", 9)
    await _add(_at("a", "Acme", 9), role("b", fit=8))
    out = await _prepare()
    assert [r.slug for r in out.ready] == ["a", "b"] and not out.skipped


async def test_the_gap_counts_a_role_by_its_stage_or_by_its_application_move_once_and_reads_no_table_with_an_or(js):
    """2A: the one statement that said "in an applied stage, or has an application move" had an OR between a column and
    a subquery, which read every role of the owner (0.4 s at 77,000 roles for the 1,600 that count). Two statements,
    each through its own index, give the same employers: a role in an applied stage, one that left it but has an
    Applied move, and one with both, counted once each."""
    await _days(60)
    await _applied("Acme", 10)  # an applied stage and its move
    await _applied("Acme", 3, status="gone_quiet")  # no longer in an applied stage: its move counts
    await _applied("Beta", 12, status="withdrew")  # a stage and a move
    await _applied("Beta", 1, status="first_impression")  # back in the deck, with its move
    await _applied("Gamma", 5)
    seen: list[str] = []

    def noted(_conn, _cursor, statement, _parameters, _context, _many) -> None:
        seen.append(" ".join(statement.split()))

    engine = db.engine().sync_engine
    event.listen(engine, "before_cursor_execute", noted)
    try:
        held, ends = await _held("Acme")
    finally:
        event.remove(engine, "before_cursor_execute", noted)
    assert len(held) == 2 and len(ends) == 2, (held, ends)  # Acme and Beta; Gamma has one
    reads = [s for s in seen if "FROM js_opportunities" in s and "js_stage_moves" in s]
    assert reads and not [s for s in reads if " OR " in s], reads


async def test_the_two_gap_statements_read_the_same_rows_as_the_one_statement_with_an_or(js):
    """2A: equality against the old path. The statements the gap really runs (captured with their parameters) return,
    together, the very rows the old single statement with the OR returned, no role twice."""
    from app.jobsearch.browser.go_checks import APPLIED_STAGES
    from app.jobsearch.stages import ACTIVE_DISCUSSION, APPLIED

    await _days(60)
    for company, ago, status in (("Acme", 10, "applied"), ("Acme", 3, "gone_quiet"), ("Beta", 12, "withdrew"),
                                 ("Beta", 1, "first_impression"), ("Gamma", 5, "applied")):
        await _applied(company, ago, status=status)
    async with db.session_factory()() as session:
        session.add(Opportunity(owner=OWNER, slug="never", company="Delta", title="T", status="first_impression",
                                origin="scout", match_key="delta|t"))  # no stage, no move: in neither
        await session.commit()
    moved_to = (APPLIED, ACTIVE_DISCUSSION)
    old = (select(Opportunity.company, Opportunity.employer_id, Opportunity.created_at, Opportunity.status,
                  Opportunity.ended_reason, Opportunity.origin, Opportunity.go_opened_at,
                  func.max(case((StageMove.to_status == APPLIED, StageMove.at))),
                  func.max(case((StageMove.to_status == ACTIVE_DISCUSSION, StageMove.at))))
           .outerjoin(StageMove, (StageMove.role_id == Opportunity.id) & StageMove.to_status.in_(moved_to))
           .where(Opportunity.owner == OWNER, or_(Opportunity.status.in_(APPLIED_STAGES), Opportunity.id.in_(
               select(StageMove.role_id).where(StageMove.to_status.in_(moved_to)))))
           .group_by(Opportunity.id))
    captured: list[tuple[str, tuple]] = []

    def noted(_conn, _cursor, statement, parameters, _context, _many) -> None:
        if "FROM js_opportunities" in statement and "js_stage_moves" in statement:
            captured.append((statement, tuple(parameters)))

    engine = db.engine().sync_engine
    event.listen(engine, "before_cursor_execute", noted)
    try:
        async with db.session_factory()() as session:
            await go_checks.gap_ends(session, OWNER, owner_today())
    finally:
        event.remove(engine, "before_cursor_execute", noted)
    assert len(captured) == 2, captured
    async with db.session_factory()() as session:
        event.listen(engine, "before_cursor_execute", noted)
        try:
            await session.execute(old)  # captured as the third: its text and parameters, to read raw like the others
        finally:
            event.remove(engine, "before_cursor_execute", noted)
        conn = await session.connection()
        read = [(await conn.exec_driver_sql(statement, parameters)).all() for statement, parameters in captured]
    new_rows, old_rows = [*read[0], *read[1]], read[2]
    key = lambda r: repr(tuple(r))  # noqa: E731
    assert sorted(map(key, new_rows)) == sorted(map(key, old_rows)) and len(old_rows) == 5, (new_rows, old_rows)
