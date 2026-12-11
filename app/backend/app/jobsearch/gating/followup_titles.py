"""The one-time title pass over Followup needed (the owner, 2026-11-30, "yes to both"; basis docs/PRD.md 39.14, the
owner, 2026-11-19: "If something is in follow up and fails a gate, it should be closed accordingly.").

The title screen (`title_screen.py`, PRD 30.3a) judges a board's listing rows at intake. A role already stored in
Followup needed never met it, and most of them are never opened at a natural pace, so they stand in the column for
good. This pass applies the same screen, with the same words (the owner's target titles less the generic list; no word
rule of its own), to every role in Followup needed and closes each whose title fails it as Gated out with the screen's
own reason, kept, never deleted, with a line in its history. The owner runs it through the owner door
(`followup.title_screen`); no screen and no setting. A later re-gate judges a role it closed by the same screen
(`check.role_subject`), so it is released if the owner's words change.

**Who is never closed:** a role outside Followup needed (not read at all); a starred role, one asked for first
(`models.read_first`) or one Go opened; one the owner moved by hand (`placement.moved_by_hand`); the owner's own data
(`models.OWN_ORIGINS`). With no usable title words (no target titles, or only generic words) nothing is closed, as at
intake.

**Dry run** (`dry_run: true`): writes nothing and returns what a real run would do, with a sample to check for wrong
closures: at least 60 titles it would close, spread across the range, the 40 closest misses it keeps and the 40
closed titles that come closest to a word of the screen. "Closest" is read from the title and the words only (the
screen has no scores): a kept title is nearer the line the fewer of the screen's words it holds, and a closed one
nearer the longer the stem it shares with one of the words."""

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import as_read, models, stages
from app.jobsearch.gating import check as gating
from app.jobsearch.gating import title_screen
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import placement
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import StopGate
from app.trail import service as trail

CLOSED_EVENT = "followup_title_closed"
#: How many roles one slice closes before it commits, and the size of each part of a dry run's sample.
SLICE = 50
SAMPLE_CLOSED = 60
SAMPLE_NEAR = 40
#: A word of a closed title that shares at least this many leading letters with a word of the screen is a near miss.
STEM = 5


def _line(title: str) -> gating.Line:
    """The title screen's own line for a title it stops (`check`, the line at the screen's place in the gate check)."""
    return gating.Line(gating.TITLE_SCREEN, "title_screen", gating.TITLE_SCREEN_SAYS, gating.FAIL, title or "", "app",
                       StopGate.KIND, short=gating.TITLE_SCREEN_SHORT, stage="found")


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


def _near_stem(title: str, words: frozenset[str]) -> int:
    """The longest leading run a word of the title shares with a word of the screen, when it is at least `STEM`
    letters (0 when none): a closed title that nearly met the screen."""
    best = 0
    for word in title_screen.words_of(title):
        for want in words:
            run = 0
            for a, b in zip(word, want, strict=False):
                if a != b:
                    break
                run += 1
            if run >= STEM:
                best = max(best, run)
    return best


def _sample(closed: list[tuple[uuid.UUID, str, str]], kept: list[tuple[uuid.UUID, str, str]],
            words: frozenset[str]) -> dict[str, Any]:
    def shown(rows: Iterable[tuple[uuid.UUID, str, str]]) -> list[dict]:
        return [{"role": str(role_id), "title": title, "company": company} for role_id, title, company in rows]

    by_title = sorted(closed, key=lambda r: (r[1].lower(), str(r[0])))
    held = {r[0]: len({w for w in title_screen.words_of(r[1]) if w in words}) for r in kept}
    nearest_kept = sorted(kept, key=lambda r: (held[r[0]], r[1].lower(), str(r[0])))[:SAMPLE_NEAR]
    stems = {r[0]: _near_stem(r[1], words) for r in closed}
    nearest_closed = sorted((r for r in closed if stems[r[0]]), key=lambda r: (-stems[r[0]], r[1].lower(),
                                                                                  str(r[0])))[:SAMPLE_NEAR]
    return {"sample_closed": shown(_spread(by_title, SAMPLE_CLOSED)),
            "closest_kept": shown(nearest_kept), "closest_closed": shown(nearest_closed)}


async def run(session: AsyncSession, owner: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Close the Followup needed roles whose titles fail the title screen, or (dry run) say which would be closed and
    which kept. Returns the counts and the sample. A dry run reads only. A real run commits a slice at a time
    (`db.release_if_free`) and leaves a role that changed meanwhile as it is."""
    profile = await profile_store.current(session, owner)
    words = title_screen.for_criteria(profile.criteria)
    rows = (await session.execute(
        select(Opportunity.id, Opportunity.title, Opportunity.company, Opportunity.favorited_at,
               Opportunity.ready_asked_at, Opportunity.go_opened_at, Opportunity.origin)
        .where(Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED)
        .order_by(Opportunity.created_at, Opportunity.id))).all()
    by_hand = await placement.moved_by_hand(session, owner)
    skipped = {"starred_or_asked_first": 0, "moved_by_hand": 0, "own_origin": 0}
    closed: list[tuple[uuid.UUID, str, str]] = []
    kept: list[tuple[uuid.UUID, str, str]] = []
    for role_id, title, company, favorited, asked, opened, origin in rows:
        if favorited is not None or asked is not None or opened is not None:
            skipped["starred_or_asked_first"] += 1
        elif role_id in by_hand:
            skipped["moved_by_hand"] += 1
        elif origin in models.OWN_ORIGINS:
            skipped["own_origin"] += 1
        elif title_screen.passes(title, words):
            kept.append((role_id, title or "", company or ""))
        else:
            closed.append((role_id, title or "", company or ""))
    result: dict[str, Any] = {"followup_needed": len(rows), "keeps": len(kept), "skipped": skipped,
                              "title_words": len(words)}
    if dry_run:
        return {"would_close": len(closed), **result, **_sample(closed, kept, words)}
    await db.release_if_free(session)
    done = await _close(session, owner, [r[0] for r in closed], words)
    return {"closed": done, "left_as_found": len(closed) - done, **result}


async def _close(session: AsyncSession, owner: str, ids: list[uuid.UUID], words: frozenset[str]) -> int:
    """Close these roles in slices, each locked, looked at again as the lock finds it, closed and committed."""
    if not ids:
        return 0
    rules = await gating.rules(session, owner)
    await db.release_if_free(session)
    done = 0
    for start in range(0, len(ids), SLICE):
        held = await as_read.lock(session, Opportunity, ids[start:start + SLICE],
                                  where=(Opportunity.owner == owner, *_left_alone()), defer=(Opportunity.description,))
        for role in held.rows.values():
            if title_screen.passes(role.title, words):  # its title changed since it was read
                continue
            stop = gating.stop_of(_line(role.title or ""))
            gating.stop_role(role, stop, rules)
            trail.add(session, owner, event=CLOSED_EVENT, actor="app", who=trail.APP_WHO,
                      sentence=f"Gated out: {stop.role_words}", link=("opportunity", role.id),
                      detail=f"{role.title} at {role.company} was in Followup needed and its title has none of the "
                             f"words of your target titles, so the title screen closed it (the owner, 2026-11-30; "
                             f"docs/PRD.md 39.14). It is kept, with this reason.")
            done += 1
        await session.flush()
        await db.release_if_free(session)
    return done
