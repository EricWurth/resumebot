"""The live-data check's rules (`owner_actions/data_rules.py`, docs/qa.md "The live-data check"), held two ways.

The board rules (Ready to Launch within its size, no gated role in it, Second Impression below it, every scored
role with its posting text) run here against the real queue (`pipeline.rebalance`) and the real stored order on a
made-up world, so a release that breaks one fails `dev.py check` before it is released; the same functions answer on
the live rows through the owner's door. Each rule is shown red on a world broken the way a release would break it, and
green on the world the queue itself leaves. The rest (counts, the resume's hash, items stuck or handed over too
often) are shown on small worlds. Every name, link and number here is made up."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app import db
from app.jobsearch import stages
from app.jobsearch.models import BrowserAttempt, BrowserItem, Opportunity, ProfileVersion, QueueDirty
from app.jobsearch.owner_actions import data_rules as rules
from app.jobsearch.owner_actions import reading
from app.jobsearch.pipeline import deck as pipeline
from app.jobsearch.pipeline import stored_order
from app.jobsearch.research import analysis
from app.settings import settings
from app.timeutil import owner_today
from tests.builders import counted
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import OWNER, POSTING_WORDS, PROFILE, load_profile

pytestmark = pytest.mark.usefixtures("made_up_boards")

TODAY = owner_today()
READY, SECOND, FIRST = stages.READY_TO_LAUNCH, stages.SECOND_IMPRESSION, stages.FIRST_IMPRESSION
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BOARD_RULES = ("ready_cap", "ready_gates", "second_below_ready", "scored_have_text")


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


def _fit(percent: int) -> dict:
    return {"fit": percent, "fit_breakdown": {"math": 1, "percent": percent, "asks": []}}


def _role(slug: str, status: str, percent: int, **more) -> Opportunity:
    link = f"https://careers.example.test/jobs/{slug}"
    return Opportunity(**{
        "owner": OWNER, "slug": slug, "company": f"Firm {slug}", "title": f"Programs Lead {slug}", "origin": "scout",
        "match_key": f"firm {slug}|programs lead {slug}", "status": status, "found": TODAY, "posted": TODAY,
        "url": link, "description": POSTING_WORDS, **counted(), **_fit(percent), **more})


async def _world(deck: int, ready: int, *roles: Opportunity) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, settings={**PROFILE["settings"], "second_impression_size": deck,
                                                     "ready_to_launch_size": ready})
        session.add_all(roles)
        await session.commit()


async def _settle() -> None:
    async with db.session_factory()() as session:
        await stored_order.settle(session, OWNER, everything=True)
        await session.commit()


async def _queue_settled() -> None:
    """The queue's own run, then the stored numbers the lanes sort by."""
    async with db.session_factory()() as session:
        await pipeline.rebalance(session, OWNER)
        await session.commit()
    await _settle()


async def _change(slug: str, **values) -> None:
    async with db.session_factory()() as session:
        await session.execute(update(Opportunity).where(Opportunity.slug == slug).values(**values))
        await session.commit()
    await _settle()


async def _found(previous: dict | None = None, **args) -> dict[str, rules.Finding]:
    async with db.session_factory()() as session:
        limit = args.get("limit", rules.HANDED_OVER_DEFAULT)
        got = await rules.load(session, OWNER, limit=limit, now=NOW)
        return {f.name: f for f in rules.check(got, previous, limit)}


def _board_world() -> list[Opportunity]:
    """Eight read roles in First Impression, with the text of their postings, each a point worse than the last."""
    return [_role(f"s{n}", FIRST, 95 - n) for n in range(8)]


# --- the rules on a world the queue leaves --------------------------------------------------------


async def test_the_world_the_queue_leaves_passes_every_board_rule_and_the_cap_is_the_size(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    found = await _found()
    assert {n: f.line for n, f in found.items() if n in BOARD_RULES and not f.passed} == {}
    assert found["ready_cap"].detail["in_ready"] == 2 and found["ready_cap"].detail["size"] == 2
    assert found["second_below_ready"].detail["on_deck_able"] == 3, "the rule looked at the three on deck"


async def test_roles_launch_opened_take_no_seat_so_a_full_queue_beside_them_passes_the_cap_rule(js):
    """A role Launch opened leaves the seats (the owner's go on the accuracy plan, 2026-12-12): two opened roles
    beside a queue that fills the size are not counted as seats, so the cap rule still passes."""
    opened = [_role(f"o{n}", READY, 70 - n, go_opened_at=NOW) for n in range(2)]
    await _world(3, 2, *_board_world(), *opened)
    await _queue_settled()
    found = await _found()
    cap = found["ready_cap"]
    assert cap.passed, cap.line
    assert cap.detail["in_ready"] == 4 and cap.detail["places_held_by_you"] == 0
    assert cap.detail["chosen_by_the_queue"] == 2


async def test_a_release_that_leaves_more_roles_in_ready_than_its_size_fails_the_cap_rule(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    await _change("s2", status=READY)
    found = await _found()
    assert not found["ready_cap"].passed
    assert found["ready_cap"].line == (
        "Ready to Launch holds 3 roles the queue chose but has 2 places open "
        "(size 2, 0 taken by roles you starred, placed or skipped).")


async def test_a_gated_role_that_reaches_ready_fails_the_gate_rule_and_one_that_passes_does_not(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    assert (await _found())["ready_gates"].passed
    await _change("s0", company="Globex")  # an employer the made-up gates exclude
    found = await _found()
    assert not found["ready_gates"].passed and found["ready_gates"].detail["failing"] == 1
    assert found["ready_gates"].line.startswith("1 role in Ready to Launch fail a hard gate")


async def test_a_role_on_deck_that_outranks_the_weakest_in_ready_fails_the_order_rule(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    await _change("s0", status=SECOND)  # the best role goes down to deck ...
    await _change("s4", status=READY)  # ... and a weaker one takes its place in Ready
    found = await _found()
    assert not found["second_below_ready"].passed
    assert found["second_below_ready"].detail["outranking"] == 3, "0, 2 and 3 all beat the 4 in Ready"
    assert "outrank the weakest role in Ready to Launch" in found["second_below_ready"].line


async def test_a_number_the_queue_has_not_settled_is_counted_and_never_failed(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    await _change("s0", status=SECOND)
    await _change("s4", status=READY)
    async with db.session_factory()() as session:
        session.add(QueueDirty(owner=OWNER, role_id=None))  # a saved profile: every number is stale
        await session.commit()
    found = await _found()
    assert found["second_below_ready"].passed and found["second_below_ready"].detail["not_settled"] == 3


async def _stale_number(slug: str, points: int) -> None:
    """Store a number the rules of the number no longer give, with no line in the queue's dirty list: a release that
    changed scoring, before the start's `settle(everything=True)` has rewritten it."""
    async with db.session_factory()() as session:
        await session.execute(update(Opportunity).where(Opportunity.slug == slug).values(queue_points=points))
        await session.execute(QueueDirty.__table__.delete())
        await session.commit()


async def test_a_stored_number_stale_against_a_fresh_one_is_counted_and_never_failed(js):
    """Found on 3.4.0 (2026-12-12): right after a release that changed the first-hours bonus, roles on deck still
    carried their old, higher numbers and no dirty line named them, so the rule failed until the start's settle ran."""
    await _world(3, 2, *_board_world())
    await _queue_settled()
    floor = (await _found())["second_below_ready"].detail["weakest_in_ready"]
    await _stale_number("s2", floor + 10)  # its fresh number is under the floor: the queue left it on deck
    found = (await _found())["second_below_ready"]
    assert found.passed, found.line
    assert found.detail["not_settled"] == 1 and found.detail["outranking"] == 0


async def test_a_stored_number_that_matches_the_fresh_one_and_outranks_ready_still_fails(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    await _change("s0", status=SECOND)
    await _change("s4", status=READY)
    found = (await _found())["second_below_ready"]
    assert not found.passed and found.detail["not_settled"] == 0 and found.detail["outranking"] == 3


async def test_a_scored_role_with_no_stored_posting_text_fails_the_text_rule(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    assert (await _found())["scored_have_text"].passed
    await _change("s3", description=None)  # on deck
    await _change("s7", description=None)  # in First Impression
    found = await _found()
    assert not found["scored_have_text"].passed
    assert found["scored_have_text"].detail["by_stage"] == {FIRST: 1, SECOND: 1}
    assert found["scored_have_text"].line == (
        "2 scored roles have no stored posting text (1 in first impression, 1 in second impression).")


# --- the rules as pure functions ------------------------------------------------------------------


def _seated(status=READY, points=80, **more) -> rules.Seated:
    return rules.Seated(**{"id": uuid.uuid4(), "status": status, "points": points, "held": False, "seat": False,
                           "linked": True, "graded": True, "competes": True, **more})


def test_roles_the_owner_holds_take_their_own_places_and_alone_may_exceed_the_size():
    held = [_seated(held=True, seat=True) for _ in range(3)]
    assert rules.ready_cap(held, 2).passed, "starred, opened or placed roles take places of their own"
    assert rules.ready_cap([*held, _seated()], 4).passed, "one place is left of four"
    assert not rules.ready_cap([*held, _seated(), _seated()], 4).passed
    assert rules.ready_cap([], 2).passed


def test_a_held_role_that_fails_a_gate_is_counted_apart_and_a_free_one_fails():
    held = _seated(held=True, seat=True, stop="location")
    assert rules.ready_gates([held, _seated()]).detail["held_by_you_and_failing"] == 1
    assert rules.ready_gates([held, _seated()]).passed
    red = rules.ready_gates([_seated(stop="pay"), _seated(stop="pay"), _seated(stop="employer")])
    assert not red.passed and red.line == "3 roles in Ready to Launch fail a hard gate: pay (2), employer (1)."


def test_only_a_role_that_could_take_a_ready_place_can_outrank_one():
    ready = _seated(points=70)
    for out in (_seated(SECOND, 90, linked=False), _seated(SECOND, 90, graded=False),
                _seated(SECOND, 90, competes=False), _seated(SECOND, 90, unsettled=True), _seated(SECOND, 70),
                _seated(SECOND, 60)):
        assert rules.second_below_ready([ready, out]).passed, out
    red = rules.second_below_ready([ready, _seated(SECOND, 71)])
    assert not red.passed and "best on deck 71, weakest in Ready 70" in red.line
    assert rules.second_below_ready([_seated(SECOND, 99)]).passed, "nothing the queue chose is in Ready to outrank"
    assert rules.second_below_ready([_seated(held=True), _seated(SECOND, 99)]).passed, "a held role is not the floor"


def test_a_role_the_owner_placed_in_ready_with_no_read_may_lack_text():
    placed, other = uuid.uuid4(), uuid.uuid4()
    lacking = {placed: READY, other: SECOND}
    red = rules.scored_have_text(lacking, {placed})
    assert not red.passed and red.detail["placed_by_you_without_text"] == 1 and red.detail["without_text"] == 1
    assert rules.scored_have_text({placed: READY}, {placed}).passed
    assert rules.scored_have_text({}).passed


def test_the_counts_rule_compares_each_number_to_the_earlier_run_and_skips_without_one():
    now = {"roles": 10, "employers": 5, "postings": 20}
    assert rules.counts_held(now, None).skipped
    assert rules.counts_held(now, {"roles": 10, "employers": 5, "postings": 20}).passed
    assert rules.counts_held(now, {"roles": 9, "employers": 1, "postings": 2}).passed, "more is not a fall"
    merged = rules.counts_held(now, {"roles": 10, "employers": 9, "postings": 25})
    assert merged.passed, "an employer merge lowers employers and postings; only roles are never deleted"
    red = rules.counts_held(now, {"roles": 12, "employers": 5, "postings": 25})
    assert not red.passed and red.line == "Rows were lost since the last check: roles 12 to 10."


def test_the_resume_rule_compares_hashes_and_never_carries_text():
    same = rules.fingerprint_of({"lines": ["a made-up line"]})
    assert rules.resume_unchanged(same, 2, "owner", None).skipped
    assert rules.resume_unchanged(same, 2, "owner", {"resume_fingerprint": same}).passed
    red = rules.resume_unchanged(rules.fingerprint_of({"lines": ["b"]}), 3, "agent", {"resume_fingerprint": same})
    assert not red.passed and red.line == (
        "The master resume changed since the last check (now version 3, saved by agent).")
    assert "made-up" not in repr(red) and len(same) == 64


def test_stuck_and_handed_over_items_fail_and_nothing_fails_the_empty_world():
    assert rules.nothing_stuck({}).passed and rules.handed_over({}, 3).passed
    assert rules.nothing_stuck({uuid.uuid4(): "read"}).line.startswith("1 browser item is held by a session")
    red = rules.handed_over({"browser:a": 204, "analysis:b": 3, "browser:c": 4}, 3)
    assert not red.passed and red.detail["over"] == 2 and red.detail["most"] == 204
    assert rules.handed_over({"browser:a": 204}, 300).passed, "N is the caller's"


# --- the rows the rest are read from --------------------------------------------------------------


def _item(domain: str, **more) -> BrowserItem:
    return BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="read", target=str(uuid.uuid4()), domain=domain,
                       next_at=NOW, **more)


async def test_an_item_held_past_its_lease_and_slack_is_stuck_and_one_inside_them_is_not(js):
    await _world(3, 2)
    late, fresh = NOW - rules.SLACK - timedelta(minutes=1), NOW - timedelta(minutes=5)
    items = [_item("a.example.test", state="leased", lease_until=late, due_by=None),
             _item("b.example.test", state="leased", lease_until=fresh, due_by=late),
             _item("c.example.test", state="leased", lease_until=fresh, due_by=fresh),
             _item("d.example.test", state="waiting")]
    async with db.session_factory()() as session:
        session.add_all(items)
        await session.commit()
    found = await _found()
    assert not found["nothing_stuck"].passed and found["nothing_stuck"].detail["stuck"] == 2


async def test_an_item_handed_over_more_than_n_times_is_reported_whatever_n_is(js):
    await _world(3, 2, _role("w", FIRST, 50, analysis_state=analysis.WAITING, analysis={"claims": 5}))
    waiting, finished = _item("a.example.test", state="waiting"), _item("b.example.test", state="done")
    async with db.session_factory()() as session:
        session.add_all([waiting, finished])
        await session.flush()
        for item in (waiting, finished):
            session.add_all(BrowserAttempt(owner=OWNER, item_id=item.id, kind="read", at=NOW, outcome="no_result")
                            for _ in range(6))
        await session.commit()
    red = (await _found())["handed_over"]
    assert not red.passed and red.detail["over"] == 2, "the role's five claims and a waiting item's six"
    assert (await _found(limit=5))["handed_over"].detail["over"] == 1
    assert (await _found(limit=6))["handed_over"].passed


# --- the action -----------------------------------------------------------------------------------


async def _run(args: dict | None = None) -> dict:
    async with db.session_factory()() as session:
        got = await reading.read(session, OWNER, "data.rules", args)
        await session.commit()
    assert got["ok"] is True and got["action"] == "data.rules"
    return got["result"]


async def test_the_action_answers_pass_or_fail_by_rule_and_one_line_for_each_failure(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    green = await _run()
    assert green["all_pass"] is True and green["failed"] == [] and green["report_only"] is True
    assert list(green["rules"]) == list(rules.RULES)
    assert green["rules"]["ready_cap"]["pass"] is True and green["rules"]["counts_held"]["skipped"] is True
    await _change("s2", status=READY)
    await _change("s6", description=None)
    red = await _run()
    assert red["all_pass"] is False and len(red["failed"]) == 2
    assert red["rules"]["ready_cap"]["pass"] is False and red["rules"]["scored_have_text"]["pass"] is False
    assert red["failed"] == [red["rules"]["ready_cap"]["line"], red["rules"]["scored_have_text"]["line"]]


async def test_the_action_compares_counts_and_the_resume_hash_with_an_earlier_run_and_reports_no_resume_text(js):
    await _world(3, 2, *_board_world())
    async with db.session_factory()() as session:
        session.add(ProfileVersion(owner=OWNER, kind="resume", version=1, saved_by="owner",
                                   data={"summary": "A made-up master line."}))
        await session.commit()
    first = await _run()
    assert first["numbers"]["roles"] == 8 and len(first["resume_fingerprint"]) == 64 and first["resume_version"] == 1
    assert "master line" not in repr(first)
    again = await _run({"previous": first})
    assert again["rules"]["counts_held"] == {"pass": True, "line": None} and again["rules"]["resume_unchanged"][
        "pass"] is True
    async with db.session_factory()() as session:
        session.add(ProfileVersion(owner=OWNER, kind="resume", version=2, saved_by="agent",
                                   data={"summary": "A reworded made-up line."}))
        await session.commit()
    await _change("s7", status=stages.GATED_OUT)  # kept, not lost: a closed role still counts
    changed = await _run({"previous": first})
    assert changed["rules"]["counts_held"]["pass"] is True
    assert changed["rules"]["resume_unchanged"]["pass"] is False
    assert changed["failed"] == ["The master resume changed since the last check (now version 2, saved by agent)."]
    lost = await _run({"previous": {**first, "numbers": {**first["numbers"], "roles": 9}}})
    assert lost["rules"]["counts_held"]["line"] == "Rows were lost since the last check: roles 9 to 8."


async def test_the_action_changes_nothing_on_the_rows_it_reads(js):
    await _world(3, 2, *_board_world())
    await _queue_settled()
    async with db.session_factory()() as session:
        before = sorted((r.slug, r.status, r.queue_points) for r in await session.scalars(select(Opportunity)))
    await _run()
    async with db.session_factory()() as session:
        after = sorted((r.slug, r.status, r.queue_points) for r in await session.scalars(select(Opportunity)))
    assert before == after
