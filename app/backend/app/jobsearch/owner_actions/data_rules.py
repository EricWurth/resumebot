"""The live-data check (docs/PRD.md path 50.5, docs/qa.md "The live-data check"): the rules a release's data must keep,
read from the owner's own rows, report only. It changes nothing, takes no writer's turn, uses no Claude and no network.

The rules are pure functions over small rows (`Seated`, the sets and counts below), so the seeded tests of the board
(`tests/jobsearch/test_data_rules.py`) run the real queue and the real cap on a made-up world and then hold the same
functions to it: a release that breaks one fails `dev.py check`, and the live read answers the same question on the
live rows. `load` reads the rows (the one place that touches the database) and `check` applies every rule.

What is not a rule here, and why: the First Impression order (the owner has not said what its failure is: a waiting
challenger is fine, 2026-11-28), a stray smoke user (the app has one owner and its smoke test creates no row) and the
morning-only rules (random order, rests, stops and the grids make them red for good reasons)."""

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from pydantic import Field
from sqlalchemy import func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import stages
from app.jobsearch.fit import freshness, scoring
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import posting_terms
from app.jobsearch.models import (
    BrowserAttempt,
    BrowserItem,
    Employer,
    JobPosting,
    Opportunity,
    ProfileVersion,
    QueueDirty,
)
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.pipeline import board, deck, placement, stored_order
from app.jobsearch.postings import cleansed
from app.jobsearch.postings import text as posting_text
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Profile
from app.jobsearch.research import analysis
from app.jobsearch.states import BrowserState
from app.jobsearch.work import hand_outs
from app.timeutil import owner_today, utc_now

#: How far past its lease or its time box an item in flight may be before it is called stuck: the housekeeping sweep
#: runs every minute, so a quarter of an hour past is not a sweep waiting for its turn.
SLACK = timedelta(minutes=15)
#: The default for "handed over more than N times": the number of times the pool lets a session take an item and never
#: answer before the kind gives up on it (`hand_outs.MAX_CLAIMS`).
HANDED_OVER_DEFAULT = hand_outs.MAX_CLAIMS
#: The most ids a line names: a reply is small enough to read in a turn.
MOST_NAMED = 5

READY, SECOND = stages.READY_TO_LAUNCH, stages.SECOND_IMPRESSION
SEATED_LANES = (stages.FIRST_IMPRESSION, SECOND, READY)

#: The rules, in the order they are reported.
RULES = ("ready_cap", "ready_gates", "second_below_ready", "scored_have_text", "counts_held", "resume_unchanged",
         "nothing_stuck", "handed_over")


# --- the rows ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Seated:
    """A role of Second Impression or Ready to Launch, as the rules read it. `points` is the number the lanes are sorted
    by (`Opportunity.queue_points`). `held`: something keeps the role where it is (a star, a role Go opened, one the
    owner placed or Launch skipped, a read under way, an imported place), so the queue does not count it among the roles
    it chose. `seat`: it holds a Ready to Launch place of the owner's size (none for a role Go opened). `stop`: the
    first hard gate it fails, from the gates' own check (None: it passes). `unsettled`: its stored number may be out
    of date (a line waits in the queue's dirty list, or the number worked out now differs from the stored one)."""

    id: uuid.UUID
    status: str
    points: int
    held: bool
    seat: bool
    linked: bool
    graded: bool
    competes: bool
    stop: str | None = None
    unsettled: bool = False


@dataclass(frozen=True)
class Finding:
    """One rule's answer: whether it holds, and when it does not, one plain sentence. `detail` is numbers and ids, never
    text of the owner's."""

    name: str
    passed: bool
    line: str | None = None
    skipped: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def shown(self) -> dict[str, Any]:
        return {"pass": self.passed, "line": self.line, **({"skipped": True} if self.skipped else {}), **self.detail}


def _ok(name: str, **detail: Any) -> Finding:
    return Finding(name, True, None, detail=detail)


def _named(ids: Iterable[uuid.UUID]) -> list[str]:
    return [str(i) for i in sorted(ids, key=str)[:MOST_NAMED]]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# --- the rules, pure --------------------------------------------------------------------------------------------------


def ready_cap(rows: Iterable[Seated], size: int) -> Finding:
    """Ready to Launch holds no more roles the queue chose than the places the owner's size leaves open. The size is
    not a hard cap: a role the owner starred, placed or Launch skipped takes a place of its own
    (`deck.rebalance`: `ready_cap = max(size - held seats, 0)`), and those alone may exceed it. A role Launch opened
    holds no seat (the owner's go on the accuracy plan, 2026-12-12): it stays in Ready in a group of its own."""
    ready = [r for r in rows if r.status == READY]
    seats = sum(r.seat for r in ready)
    chosen = [r for r in ready if not r.held]
    open_places = max(size - seats, 0)
    detail = {"size": size, "in_ready": len(ready), "places_held_by_you": seats, "places_open": open_places,
              "chosen_by_the_queue": len(chosen)}
    if len(chosen) <= open_places:
        return _ok("ready_cap", **detail)
    return Finding("ready_cap", False, (
        f"Ready to Launch holds {len(chosen)} roles the queue chose but has {open_places} places open "
        f"(size {size}, {seats} taken by roles you starred, placed or skipped)."), detail=detail)


def ready_gates(rows: Iterable[Seated]) -> Finding:
    """Every role in Ready to Launch that the owner's hand does not hold passes the hard gates (the one gate check,
    pay floor included: `stop` is its answer). A held role that fails one is counted apart: the owner put it there."""
    ready = [r for r in rows if r.status == READY]
    failing = [r for r in ready if not r.held and r.stop is not None]
    held_failing = sum(1 for r in ready if r.held and r.stop is not None)
    detail = {"in_ready": len(ready), "failing": len(failing), "held_by_you_and_failing": held_failing,
              "examples": _named(r.id for r in failing)}
    if not failing:
        return _ok("ready_gates", **detail)
    by_gate = Counter(r.stop for r in failing)
    said = ", ".join(f"{gate} ({n})" for gate, n in sorted(by_gate.items(), key=lambda kv: (-kv[1], str(kv[0]))))
    return Finding("ready_gates", False, (
        f"{_plural(len(failing), 'role', 'roles')} in Ready to Launch fail a hard gate: {said}."), detail=detail)


def second_below_ready(rows: Iterable[Seated]) -> Finding:
    """No role on deck that could take a Ready place outranks the weakest role the queue put there. Left out as the
    outranking side: a role with no link, one whose read graded nothing, one something holds or a bar keeps off the
    deck. A role whose stored number may be stale is counted, never failed (the queue has not settled it yet)."""
    rows = list(rows)
    ready = [r for r in rows if r.status == READY and not r.held and r.linked]
    if not ready:
        return _ok("second_below_ready", weakest_in_ready=None, checked=0)
    floor = min(r.points for r in ready)
    able = [r for r in rows if r.status == SECOND and r.graded and r.linked and r.competes]
    settled = [r for r in able if not r.unsettled and not any(x.unsettled for x in ready if x.points == floor)]
    above = [r for r in settled if r.points > floor]
    detail = {"weakest_in_ready": floor, "on_deck_able": len(able), "not_settled": len(able) - len(settled),
              "outranking": len(above), "examples": _named(r.id for r in above)}
    if not above:
        return _ok("second_below_ready", **detail)
    best = max(r.points for r in above)
    return Finding("second_below_ready", False, (
        f"{_plural(len(above), 'role', 'roles')} on deck outrank the weakest role in Ready to Launch "
        f"(best on deck {best}, weakest in Ready {floor})."), detail=detail)


def scored_have_text(lacking: dict[uuid.UUID, str], exempt: Iterable[uuid.UUID] = ()) -> Finding:
    """Every role that has a score and a place in First Impression, Second Impression or Ready to Launch holds the text
    of its posting (`posting_text.role_holds_posting_text_sql`, PRD 24.24). `lacking` is each such role without it, by
    its stage; `exempt` the roles the owner placed in Ready with no read, which may have none (counted apart)."""
    skip = set(exempt)
    bad = {i: s for i, s in lacking.items() if i not in skip}
    detail = {"without_text": len(bad), "by_stage": dict(Counter(bad.values())), "placed_by_you_without_text": len(
        set(lacking) & skip), "examples": _named(bad)}
    if not bad:
        return _ok("scored_have_text", **detail)
    where = ", ".join(f"{n} in {s.replace('_', ' ')}" for s, n in sorted(Counter(bad.values()).items()))
    return Finding("scored_have_text", False, (
        f"{_plural(len(bad), 'scored role has', 'scored roles have')} no stored posting text ({where})."),
        detail=detail)


def counts_held(current: dict[str, int], previous: dict[str, Any] | None) -> Finding:
    """The role count did not fall since the earlier run. Every role is kept (a closed lane still counts), so a fall is
    lost rows, not a gate or an age-out. Employers and postings are not compared: an employer merge deletes an employer
    and folds twin postings on purpose, so their fall is no failure (PRD path 50, data.rules)."""
    if previous is None:
        return Finding("counts_held", True, skipped=True, detail={"reason": "no earlier run was given"})
    fell = {k: (int(previous[k]), n) for k, n in current.items() if k == "roles" and isinstance(previous.get(k), int)
            and not isinstance(previous.get(k), bool) and n < previous[k]}
    if not fell:
        return _ok("counts_held")
    said = ", ".join(f"{k} {was} to {now}" for k, (was, now) in sorted(fell.items()))
    return Finding("counts_held", False, f"Rows were lost since the last check: {said}.",
                   detail={"fell": {k: {"was": was, "now": now} for k, (was, now) in fell.items()}})


def resume_unchanged(fingerprint: str | None, version: int, saved_by: str | None, previous: dict[str, Any] | None
                     ) -> Finding:
    """The master resume is the one the earlier run saw (its hash, never its text). A change is reported with the
    version and who saved it: an edit of yours is expected, any other is not."""
    if previous is None:
        return Finding("resume_unchanged", True, skipped=True, detail={"reason": "no earlier run was given"})
    was = previous.get("resume_fingerprint")
    if was is None or was == fingerprint:
        return _ok("resume_unchanged")
    return Finding("resume_unchanged", False, (
        f"The master resume changed since the last check (now version {version}, saved by {saved_by or 'unknown'})."),
        detail={"version": version, "saved_by": saved_by})


def nothing_stuck(stuck: dict[uuid.UUID, str]) -> Finding:
    """No item is held by a session past its lease and its time box by more than the sweep's slack: what the sweep
    should already have taken back. `stuck` is each such item by its kind."""
    detail = {"stuck": len(stuck), "by_kind": dict(Counter(stuck.values())), "examples": _named(stuck)}
    if not stuck:
        return _ok("nothing_stuck", **detail)
    return Finding("nothing_stuck", False, (
        f"{_plural(len(stuck), 'browser item is', 'browser items are')} held by a session past its lease and time box "
        f"and the sweep has not taken {'it' if len(stuck) == 1 else 'them'} back."), detail=detail)


def handed_over(times: dict[str, int], limit: int) -> Finding:
    """No item has been handed over more than `limit` times without an answer. `times` is each such item's count, keyed
    by its kind and id; the pool gives an item up after `hand_outs.MAX_CLAIMS`, so an item past it means the give-up did
    not fire."""
    over = {k: n for k, n in times.items() if n > limit}
    detail = {"limit": limit, "over": len(over), "most": max(over.values(), default=0), "examples": sorted(over)[
        :MOST_NAMED]}
    if not over:
        return _ok("handed_over", **detail)
    return Finding("handed_over", False, (
        f"{_plural(len(over), 'item has', 'items have')} been handed over more than {limit} times without an answer "
        f"(the most: {max(over.values())})."), detail=detail)


def fingerprint_of(data: Any) -> str:
    """A hash of a document, nothing of its text."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()


# --- reading the rows -------------------------------------------------------------------------------------------------


@dataclass
class Rows:
    """Everything the rules read, once."""

    size: int
    seated: list[Seated]
    lacking_text: dict[uuid.UUID, str]
    exempt_without_read: set[uuid.UUID]
    numbers: dict[str, int]
    resume: tuple[str | None, int, str | None]
    stuck: dict[uuid.UUID, str]
    handed: dict[str, int]


async def _stale(session: AsyncSession, owner: str, seated: list[Seated], current: Profile, now: datetime
                 ) -> set[uuid.UUID]:
    """The roles `second_below_ready` compares whose stored number is not the one worked out now
    (`stored_order.work_out`, the functions the deck's rebalance scores by): the weakest free roles in Ready and the
    roles on deck stored above them. A release that changes a rule of the number leaves no dirty line, and the stored
    numbers stay stale until the start's `settle(everything=True)` rewrites them (found on 3.4.0, 2026-12-12). Reads
    only."""
    ready = [r for r in seated if r.status == READY and not r.held and r.linked]
    if not ready:
        return set()
    floor = min(r.points for r in ready)
    ids = [r.id for r in ready if r.points == floor] + [r.id for r in seated if r.status == SECOND and r.points > floor]
    worked = await stored_order.work_out(session, owner, ids, owner_today(now), now, scoring.bounds(current),
                                         deck.queue_rules_of(current.settings))
    return {i for i, was, fresh in worked if was.points != fresh.points}


async def _seated(session: AsyncSession, owner: str, current: Profile, now: datetime
                  ) -> tuple[list[Seated], set[uuid.UUID]]:
    """The roles of Second Impression and Ready to Launch as `Seated`, with where each stands for the queue
    (`placement`: the queue's own reading of the holds), the gates' answer for each in Ready, and the roles in Ready the
    owner placed with no read (returned apart). A role whose stored number may be stale is marked `unsettled`."""
    from app.jobsearch.browser import launch_link

    roles = list((await session.scalars(select(Opportunity).where(
        Opportunity.owner == owner, Opportunity.status.in_((READY, SECOND))))).all())
    if not roles:
        return [], set()
    inputs = await placement.gather(session, owner, roles, placement.Purpose.QUEUE)
    places = await placement.standing_async(inputs, roles, placement.Purpose.QUEUE)
    dirty = list((await session.scalars(select(QueueDirty.role_id).where(QueueDirty.owner == owner))).all())
    everything = any(i is None for i in dirty)
    waiting = {i for i in dirty if i is not None}
    ready = [r for r in roles if r.status == READY]
    stops: dict[uuid.UUID, str] = {}
    if ready:
        rules = await gating.rules(session, owner)
        copies = await cleansed.gate_copies_of(session, owner, [r.id for r in ready])
        posted = await freshness.posted_by_role(session, owner, ready)
        for r in ready:
            text = await posting_terms.text_of(session, r) if rules.profile.gates.searches_text() else None
            subject = gating.role_subject(r, rules.index.of(r.employer_id, r.company), copies.get(r.id),
                                          posted.get(r.id), text=text)
            stop = gating.check(subject, rules)
            if stop is not None:
                stops[r.id] = stop.gate.value
    seated = [Seated(
        id=r.id, status=r.status, points=int(r.queue_points or 0), held=places[r.id].held is not None,
        seat=places[r.id].seat == READY and places[r.id].held is not placement.Hold.OPENED,
        linked=r.go_opened_at is not None or launch_link.has_link(r),
        graded=places[r.id].graded, competes=places[r.id].competes, stop=stops.get(r.id),
        unsettled=everything or r.id in waiting) for r in roles]
    stale = await _stale(session, owner, seated, current, now)
    seated = [replace(r, unsettled=True) if r.id in stale else r for r in seated]
    placed_unread = {r.id for r in ready if places[r.id].held is not None and not places[r.id].read}
    return seated, placed_unread


async def _lacking_text(session: AsyncSession, owner: str) -> dict[uuid.UUID, str]:
    rows = (await session.execute(select(Opportunity.id, Opportunity.status).where(
        Opportunity.owner == owner, Opportunity.status.in_(SEATED_LANES), Opportunity.queue_points > 0,
        not_(posting_text.role_holds_posting_text_sql())))).all()
    return {i: s for i, s in rows}


async def _numbers(session: AsyncSession, owner: str) -> dict[str, int]:
    async def count(model: Any) -> int:
        return int(await session.scalar(select(func.count()).select_from(model).where(model.owner == owner)) or 0)

    return {"roles": await count(Opportunity), "employers": await count(Employer), "postings": await count(JobPosting)}


async def _resume(session: AsyncSession, owner: str) -> tuple[str | None, int, str | None]:
    row = await session.scalar(select(ProfileVersion).where(
        ProfileVersion.owner == owner, ProfileVersion.kind == "resume")
        .order_by(ProfileVersion.version.desc()).limit(1))
    return (fingerprint_of(row.data), row.version, row.saved_by) if row else (None, 0, None)


async def _stuck(session: AsyncSession, owner: str, now: datetime) -> dict[uuid.UUID, str]:
    late = now - SLACK
    rows = (await session.execute(select(BrowserItem.id, BrowserItem.kind).where(
        BrowserItem.owner == owner, BrowserItem.state == BrowserState.LEASED.value,
        (BrowserItem.lease_until < late) | (BrowserItem.due_by < late)))).all()
    return {i: k for i, k in rows}


async def _handed(session: AsyncSession, owner: str, limit: int) -> dict[str, int]:
    """How many times each item still waiting was handed out and never answered: the analyst's line (the claims on the
    role) and the browser queue (attempts that ended with no result)."""
    out: dict[str, int] = {}
    for role_id, work in (await session.execute(select(Opportunity.id, Opportunity.analysis).where(
            Opportunity.owner == owner, Opportunity.analysis_state == analysis.WAITING))).all():
        claims = int((work or {}).get("claims", 0) or 0)
        if claims > limit:
            out[f"analysis:{role_id}"] = claims
    for item_id, n in (await session.execute(
            select(BrowserAttempt.item_id, func.count()).join(BrowserItem, BrowserItem.id == BrowserAttempt.item_id)
            .where(BrowserAttempt.owner == owner, BrowserAttempt.outcome == "no_result",
                   BrowserItem.state.in_((BrowserState.WAITING.value, BrowserState.LEASED.value)))
            .group_by(BrowserAttempt.item_id).having(func.count() > limit))).all():
        out[f"browser:{item_id}"] = int(n)
    return out


async def load(session: AsyncSession, owner: str, *, limit: int = HANDED_OVER_DEFAULT,
               now: datetime | None = None) -> Rows:
    """Read every row the rules need. Reads only: nothing is flushed."""
    now = now or utc_now()
    current = await profile_store.current(session, owner)
    size = board.ready_size(current.settings)
    seated, placed_unread = await _seated(session, owner, current, now)
    return Rows(size, seated, await _lacking_text(session, owner), placed_unread, await _numbers(session, owner),
                await _resume(session, owner), await _stuck(session, owner, now), await _handed(session, owner, limit))


def check(rows: Rows, previous: dict[str, Any] | None = None, limit: int = HANDED_OVER_DEFAULT) -> list[Finding]:
    """Every rule over `rows`, in the order of `RULES`. `previous` is an earlier run's answer (`numbers` and
    `resume_fingerprint` of it)."""
    prior = previous.get("numbers") if previous is not None else None
    fingerprint, version, saved_by = rows.resume
    return [
        ready_cap(rows.seated, rows.size), ready_gates(rows.seated), second_below_ready(rows.seated),
        scored_have_text(rows.lacking_text, rows.exempt_without_read),
        counts_held(rows.numbers, prior),
        resume_unchanged(fingerprint, version, saved_by, previous), nothing_stuck(rows.stuck),
        handed_over(rows.handed, limit)]


def answer(rows: Rows, findings: list[Finding]) -> dict[str, Any]:
    """The reply: pass or fail by rule, one plain line for each that failed, and the numbers an ensuing run passes back
    as `previous` (the counts and the resume's hash, nothing of its text)."""
    failed = [f.line for f in findings if not f.passed and f.line]
    fingerprint, version, saved_by = rows.resume
    return {"all_pass": not failed, "failed": failed, "rules": {f.name: f.shown() for f in findings},
            "numbers": rows.numbers, "resume_fingerprint": fingerprint, "resume_version": version,
            "resume_saved_by": saved_by, "report_only": True}


# --- the action -------------------------------------------------------------------------------------------------------


class DataRulesArgs(Args):
    previous: dict[str, Any] | None = Field(
        default=None, description="An earlier run's whole answer: the counts must not have fallen and the master "
                                  "resume must be unchanged since it.")
    handed_over_limit: int = Field(
        default=HANDED_OVER_DEFAULT, ge=1, description="Report an item handed over more than this many times.")


@register("data.rules", "The live-data check, report only: pass or fail for each rule the data must keep (Ready to "
          "Launch within its size, every Ready to Launch role passing the hard gates, Second Impression below Ready to "
          "Launch, every scored role holding its posting text, no browser item stuck in flight, none handed over too "
          "often) and one plain line for each that failed. Pass the earlier run's answer as previous to also check "
          "the role, employer and posting counts did not fall and the master resume is unchanged (its hash only).",
          DataRulesArgs)
async def data_rules(ctx: Ctx, args: DataRulesArgs) -> Outcome:
    rows = await load(ctx.session, ctx.owner, limit=args.handed_over_limit)
    return Outcome(answer(rows, check(rows, args.previous, args.handed_over_limit)))
