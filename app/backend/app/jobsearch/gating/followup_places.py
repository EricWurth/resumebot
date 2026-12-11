"""The one-time place pass over Followup needed (the owner, 2026-12-02: "we are wasting time on jobs that are clearly
out of country"; basis docs/PRD.md 39.14, "If something is in follow up and fails a gate, it should be closed
accordingly.").

The place screen (`place_screen.py`) judges a place before a posting is read. A role already in Followup needed was
stored before it, and many hold no place of their own while their link's path names one (`check.link_place`), so they
wait for a read that would only gate them. This pass judges each such role's place by the work location gate's own
line and closes the ones it CLEARLY fails as Gated out with that gate's own reason, kept, never deleted, with a line in
its history; a closed role's place is written on it, so the reason reads true. The owner runs it through the owner door
(`followup.place_screen`); no screen and no setting. A later re-gate judges a role it closed by the same gate
(`check.role_subject`), so it is released if the owner's places change.

**The place:** the role's own location when it names one (judged with its way of working), else the place its link's
path names (judged with none, so only a place that fails remote, hybrid and in person alike counts). A count of places
("3 Locations"), several places where one passes, a place the parser cannot read, an unlisted town the way of working
would decide, no place at all: unclear, left exactly as found. A role whose way is remote, or whose place says
remote, is never closed.

**Who is never closed:** a role outside Followup needed; a starred role, one asked for first or one Go opened; one the
owner moved by hand (`placement.moved_by_hand`); the owner's own data (`models.OWN_ORIGINS`). With no work location
gate nothing is closed.

**Dry run** (`dry_run: true`): writes nothing and returns what a real run would do: counts (closed, kept, where the
place came from, no place, unclear), the closed places counted by country name (world data), and a sample: at least 60
closed roles spread across the range and the 40 kept roles that come nearest the line (a place that fails in the most
ways of working yet not in all). It never prints the owner's places or any header."""

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app import db
from app.jobsearch import as_read, models, stages
from app.jobsearch.gating import check
from app.jobsearch.gating.check import FAIL
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.measures.pay_place import says_no_place
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import placement
from app.jobsearch.profile import store as profile_store
from app.trail import service as trail

CLOSED_EVENT = "followup_place_closed"
#: How many roles one slice closes before it commits, and the size of each part of a dry run's sample.
SLICE = 50
SAMPLE_CLOSED = 60
SAMPLE_NEAR = 40
#: The ways of working a place is tried in to say how near a kept place is to the line.
_WAYS = ("remote", "hybrid", "in person")
FROM_ROLE, FROM_LINK = "place_from_role", "place_from_link"


@dataclass(frozen=True)
class Verdict:
    """What the pass found for one role: the place it judged (None for none), where it came from, whether the gate
    fails it, and the gate's line when it does."""

    place: str | None
    source: str | None
    line: check.Line | None = None
    unclear: bool = False


def _judge(screen: PlaceScreen, role: Any) -> Verdict:
    """The place of a role and the gate's answer for it (the closing rule above)."""
    held = (role.location or "").strip()
    way = (role.move_type or "").strip().lower()
    if held and not says_no_place(held):
        place, source, mode = held, FROM_ROLE, role.move_type
    else:
        place = check.link_place(held, (role.url, role.apply_url, role.board_url, role.source_url))
        if not place:
            return Verdict(None, None)
        source, mode = FROM_LINK, None
    if "remote" in way or "remote" in place.lower():
        return Verdict(place, source, unclear=True)
    subject = check.Subject(company=None, location=place, work_mode=mode, comp=None, comp_min=None, comp_max=None,
                            posted=None, found=None)
    line = next((x for x in check.location_lines(subject, screen.profile.gates, screen.gates) if x.result == FAIL),
                None)
    return Verdict(place, source, line, unclear=line is None)


def _left_alone() -> tuple:
    """What a role must hold to be one the pass may close, as a clause (re-asked on the locked row of each slice)."""
    return (Opportunity.status == stages.FOLLOWUP_NEEDED, Opportunity.favorited_at.is_(None),
            Opportunity.ready_asked_at.is_(None), Opportunity.go_opened_at.is_(None),
            Opportunity.origin.not_in(models.OWN_ORIGINS))


def _spread[T](items: list[T], n: int) -> list[T]:
    """`n` of the items, evenly spread over their order (all of them when there are no more than `n`)."""
    if len(items) <= n:
        return list(items)
    return [items[(i * len(items)) // n] for i in range(n)]


def _country(place: str) -> str:
    """The last part of a place as the posting or link gave it (world data), for counting closed places."""
    return place.replace(";", ",").split(",")[-1].strip() or place


def _nearness(screen: PlaceScreen, place: str) -> int:
    """How many ways of working fail this place: a kept place is nearer the line the more of them do."""
    return sum(screen.fails(place, way) for way in _WAYS)


def _shown(rows: Iterable[tuple[uuid.UUID, str, str, str, str]]) -> list[dict]:
    return [{"role": str(i), "title": title, "company": company, "place": place, "source": source}
            for i, title, company, place, source in rows]


async def run(session: AsyncSession, owner: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Close the Followup needed roles whose place the owner's place rule clearly rules out, or (dry run) say which
    would be closed and which kept. Returns the counts and the sample. A dry run reads only. A real run commits a
    slice at a time (`db.release_if_free`) and leaves a role that changed meanwhile as it is."""
    profile = await profile_store.current(session, owner)
    screen = PlaceScreen.of(profile)
    rows = (await session.scalars(
        select(Opportunity).where(Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED)
        .order_by(Opportunity.created_at, Opportunity.id).options(defer(Opportunity.description)))).all()
    by_hand = await placement.moved_by_hand(session, owner)
    skipped = {"starred_or_asked_first": 0, "moved_by_hand": 0, "own_origin": 0}
    closed: list[tuple[uuid.UUID, str, str, str, str]] = []
    kept: list[tuple[uuid.UUID, str, str, str, str]] = []
    sources = {FROM_ROLE: 0, FROM_LINK: 0}
    countries: Counter[str] = Counter()
    no_place = unclear = 0
    for role in rows:
        if role.favorited_at is not None or role.ready_asked_at is not None or role.go_opened_at is not None:
            skipped["starred_or_asked_first"] += 1
        elif role.id in by_hand:
            skipped["moved_by_hand"] += 1
        elif role.origin in models.OWN_ORIGINS:
            skipped["own_origin"] += 1
        elif screen is None:
            no_place += 1
        else:
            verdict = _judge(screen, role)
            if verdict.place is None:
                no_place += 1
            elif verdict.line is not None and verdict.source is not None:
                sources[verdict.source] += 1
                countries[_country(verdict.place)] += 1
                closed.append((role.id, role.title or "", role.company or "", verdict.place, verdict.source))
            else:
                unclear += 1
                if verdict.source == FROM_LINK:
                    kept.append((role.id, role.title or "", role.company or "", verdict.place, verdict.source))
    result: dict[str, Any] = {"followup_needed": len(rows), "keeps": len(rows) - len(closed) - sum(skipped.values()),
                              "skipped": skipped, "no_place": no_place, "unclear": unclear}
    if dry_run:
        by_place = sorted(closed, key=lambda r: (r[3].lower(), str(r[0])))
        near = sorted(kept, key=lambda r: (-_nearness(screen, r[3]) if screen else 0, r[3].lower(), str(r[0])))
        return {"would_close": len(closed), **result, "by_source": {FROM_ROLE: sources[FROM_ROLE],
                                                                   FROM_LINK: sources[FROM_LINK]},
                "by_country": dict(sorted(countries.items())),
                "sample_closed": _shown(_spread(by_place, SAMPLE_CLOSED)),
                "closest_kept": _shown(near[:SAMPLE_NEAR])}
    await db.release_if_free(session)
    done = await _close(session, owner, screen, [r[0] for r in closed])
    return {"closed": done, "left_as_found": len(closed) - done, **result}


async def _close(session: AsyncSession, owner: str, screen: PlaceScreen | None, ids: list[uuid.UUID]) -> int:
    """Close these roles in slices, each locked, judged again as the lock finds it, closed and committed."""
    if not ids or screen is None:
        return 0
    rules = await check.rules(session, owner)
    await db.release_if_free(session)
    done = 0
    for start in range(0, len(ids), SLICE):
        held = await as_read.lock(session, Opportunity, ids[start:start + SLICE],
                                  where=(Opportunity.owner == owner, *_left_alone()), defer=(Opportunity.description,))
        for role in held.rows.values():
            verdict = _judge(screen, role)  # its place changed since it was read: judged again
            if verdict.line is None or verdict.place is None:
                continue
            stop = replace(check.stop_of(verdict.line), place=verdict.place)
            check.stop_role(role, stop, rules)
            trail.add(session, owner, event=CLOSED_EVENT, actor="app", who=trail.APP_WHO,
                      sentence=f"Gated out: {stop.role_words}", link=("opportunity", role.id),
                      detail=f"{role.title} at {role.company} was in Followup needed and its place, "
                             f"\"{verdict.place}\" (as the {'posting' if verdict.source == FROM_ROLE else 'link'} "
                             f"gave it), is a clear mismatch with your work location rule, so the place gate closed "
                             f"it (the owner, 2026-12-02; docs/PRD.md 39.14). It is kept, with this reason.")
            done += 1
        await session.flush()
        await db.release_if_free(session)
    return done
