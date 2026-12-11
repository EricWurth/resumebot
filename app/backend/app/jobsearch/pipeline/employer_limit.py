"""At most N open applications per employer, N the owner's number (docs/PRD.md 34.2, the owner, 2026-10-26; the number
is a setting, 2026-11-18, two by default).

An employer's roles at Applied or Active Discussion are its open applications (`classifier.REACHED`). When it has N,
every other role there that is in the deck (First Impression, Second Impression, Ready to Launch) is held out of it:
Gated out, with the reason "<N> open applications at this employer: <titles>", kept and shown, never deleted. When an
application ends, or the owner turns the switch off, a held role returns to First Impression and is ranked again, its
history saying why. A role the owner moved by hand, and is still where they put it, is never held (`placement`,
`Purpose.LIMIT`).

The switch is `GateSet.employer_limit` (Hard pass, Company; on by default) and the number is
`GateSet.employer_limit_count` (at least 1; 2 by default). Deterministic code, no Claude. `settle` is
run when a role comes into or leaves an application (`board.move`), when Hard pass is saved (`regate.run`) and in the
pipeline's turn before the deck is filled (`pipeline._stages`). The re-gate leaves these stops alone (`is_hold`).

Services flush; the route that owns the request commits."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, load_only

from app.jobsearch import as_read, off_turn, stages
from app.jobsearch.employers import core as employers
from app.jobsearch.fit import classifier
from app.jobsearch.gating import check as gating
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import lifecycle, placement
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import StopGate, StopStep
from app.trail import service as trail

#: The line of Hard pass that holds a role (`Opportunity.screened_out_gate_id`).
GATE_ID = "employer_limit"
#: The roles in the deck: the ones a hold takes out of it.
DECK = (stages.FIRST_IMPRESSION, stages.SECOND_IMPRESSION, stages.READY_TO_LAUNCH)
#: The only columns `settle`'s reader reads of a role (`_key`, `is_hold`, `reason_for`, the hold's words, the order the
#: roles are looked at in, and `placement.load` for `Purpose.LIMIT`); its roles are detached when it closes, and the
#: writes go to the locked rows.
READ_COLUMNS = (Opportunity.id, Opportunity.created_at, Opportunity.status, Opportunity.employer_id,
                Opportunity.company, Opportunity.title, Opportunity.screened_out_by, Opportunity.screened_out_reason)
HELD_EVENT, RETURNED_EVENT = "limit_held", "limit_released"


@dataclass
class Settled:
    """What a settle did: roles held, and roles returned to First Impression."""

    held: int = 0
    returned: int = 0


def is_hold(role: Opportunity) -> bool:
    """Whether the role is Gated out by this limit (no re-run of the other gates moves it)."""
    return role.status == stages.GATED_OUT and role.screened_out_by == StopGate.LIMIT.value


def reason_for(titles: list[str]) -> str:
    """The sentence a held role carries: the open applications that fill the employer's places, with their number."""
    named = titles[0] if len(titles) == 1 else f"{', '.join(titles[:-1])} and {titles[-1]}"
    return f"{len(titles)} open application{'' if len(titles) == 1 else 's'} at this employer: {named}"


def _key_of(employer_id: object, company: str) -> str:
    return str(employer_id) if employer_id else "name:" + employers.key_of(company)


def _key(role: Opportunity) -> str:
    return _key_of(role.employer_id, role.company)


def _concerns(role: Opportunity) -> bool:
    """Whether the limit reads the role: an open application, a role in the deck, or one the limit holds."""
    return role.status in (*classifier.REACHED, *DECK) or is_hold(role)


def _holds():
    """The roles this limit holds."""
    return and_(Opportunity.status == stages.GATED_OUT, Opportunity.screened_out_by == StopGate.LIMIT.value)


async def _load(reader: AsyncSession, query, options) -> list[Opportunity]:
    return await off_turn.scalars_in_slices(
        reader, query.options(*options).order_by(Opportunity.created_at, Opportunity.id)
        .execution_options(populate_existing=True))


def _in_play():
    """The roles the limit reads: those at an application or in the deck, and those it holds."""
    return or_(Opportunity.status.in_((*classifier.REACHED, *DECK)), _holds())


@dataclass
class _Counts:
    """What the limit's roles come to at each employer (`_key_of`), from two grouped statements: how many are open
    applications, which employers have a deck role, and the (employer id, company) pairs behind each key."""

    reached: dict[str, int] = field(default_factory=dict)
    deck: set[str] = field(default_factory=set)
    pairs: dict[str, set[tuple[object, str]]] = field(default_factory=dict)

    def at_full_employers(self, on: bool, limit: int):
        """The condition on a role that says its employer's places are full (`_key`): its employer record, or with
        none its company name, is one whose open applications have reached the limit. None when no employer is."""
        full = [pair for key, n in self.reached.items() if on and n >= limit for pair in self.pairs[key]]
        ids = {employer_id for employer_id, _ in full if employer_id}
        names = {company for employer_id, company in full if not employer_id}
        parts: list[ColumnElement[bool]] = [Opportunity.employer_id.in_(ids)] if ids else []
        if names:
            parts.append(and_(Opportunity.employer_id.is_(None), Opportunity.company.in_(names)))
        return or_(*parts) if parts else None


async def _counted(reader: AsyncSession, owner: str) -> _Counts:
    """The roles at an application or in the deck, counted by employer in two statements (a few hundred rows of
    counts, not the thousands of roles): the limit reads a role only where an employer's places are full. A role with
    an employer record is counted from the index of (employer, status) alone; the few with none, by company name."""
    counts = _Counts()
    where = (Opportunity.owner == owner, Opportunity.status.in_((*classifier.REACHED, *DECK)))
    with_record = (await reader.execute(select(Opportunity.employer_id, Opportunity.status, func.count()).where(
        *where, Opportunity.employer_id.is_not(None)).group_by(Opportunity.employer_id, Opportunity.status))).all()
    by_name = (await reader.execute(select(Opportunity.company, Opportunity.status, func.count()).where(
        *where, Opportunity.employer_id.is_(None)).group_by(Opportunity.company, Opportunity.status))).all()
    for employer_id, company, status, n in ([(e, "", st, n) for e, st, n in with_record]
                                            + [(None, c, st, n) for c, st, n in by_name]):
        key = _key_of(employer_id, company)
        counts.pairs.setdefault(key, set()).add((employer_id, company))
        if status in classifier.REACHED:
            counts.reached[key] = counts.reached.get(key, 0) + n
        else:
            counts.deck.add(key)
    return counts


async def settle(session: AsyncSession, owner: str, *, planned: Sequence[Opportunity] | None = None) -> Settled:
    """Hold the deck roles at every employer that has the owner's number of open applications or more, and return the
    held roles at any that no longer has, or when the switch is off (or the Company part is). A role the owner placed by
    hand is never held.

    With `planned` (a dry run of the re-gate: the roles it changed, in memory only, none written) nothing is locked or
    written and no history line is made: the roles are read as the run would have left them, and what would be held
    and returned is counted."""
    async with off_turn.reading(session, apart=planned is None) as reader:
        profile = await profile_store.current(reader, owner)
        on = profile.gates.limits_employers()
        limit = profile.gates.employer_limit_count
        query = select(Opportunity).where(Opportunity.owner == owner)
        deferred = (defer(Opportunity.description), defer(Opportunity.analysis))
        if planned is None:
            counted = await _counted(reader, owner)
            if reader is not session:  # a reader's roles are detached: only the columns the limit reads of them
                options = (load_only(*READ_COLUMNS),)
            else:  # the caller's own keep every column it loaded
                options = (*deferred, *lifecycle.UNREAD)
            # Two reads, each of the roles that can matter: the roles this limit holds, and the roles at an application
            # or in the deck at an employer whose places are full. Every other role changes nothing (it is not held
            # and nothing is held back at its employer), so the thousands of deck roles are counted, not loaded.
            held_roles = await _load(reader, query.where(_holds()), options)
            at_full = counted.at_full_employers(on, limit)
            full_roles = [] if at_full is None else await _load(
                reader, query.where(Opportunity.status.in_((*classifier.REACHED, *DECK)), at_full), options)
            if not (counted.deck or held_roles):
                return Settled()  # no deck role and no hold: nothing to do
            rows = sorted((*held_roles, *full_roles), key=lambda r: (r.created_at, r.id))
        else:  # the session holds the planned roles as the run left them (read again they would be as stored)
            read = {r.id: r for r in (await reader.scalars(query.where(_in_play()).options(*deferred))).all()}
            read.update({r.id: r for r in planned})
            rows = sorted((r for r in read.values() if _concerns(r)), key=lambda r: (r.created_at, r.id))
        out = Settled()
        by_employer: dict[str, list[Opportunity]] = {}
        for role in rows:
            by_employer.setdefault(_key(role), []).append(role)
        if not any(is_hold(r) or r.status in DECK for r in rows):
            return out
        # Only a deck role at an employer with its places full is asked of the owner's moves (`placement`): the deck is
        # thousands of roles, and the answer is read for the few that could be held.
        fulls = {key: on and sum(r.status in classifier.REACHED for r in group) >= limit
                 for key, group in by_employer.items()}
        places = await placement.load(
            reader, owner, [r for key, group in by_employer.items() if fulls[key] for r in group if r.status in DECK],
            placement.Purpose.LIMIT)
        plan: list[tuple[Opportunity, str, str, str]] = []  # (role, what, reason, why)
        for key, group in by_employer.items():
            full = fulls[key]
            reason = reason_for(sorted(r.title for r in group if r.status in classifier.REACHED)) if full else ""
            for role in group:
                if full and role.status in DECK and not places[role.id].held:
                    plan.append((role, "hold", reason, ""))
                elif is_hold(role) and full:
                    if role.screened_out_reason != reason:  # a hold in force, with the words it carries, is left alone
                        plan.append((role, "keep", reason, ""))
                elif is_hold(role):
                    plan.append((role, "return", "", "the limit was turned off" if not on else
                                 "there is room at this employer again"))
        if planned is not None:
            return Settled(held=sum(what == "hold" for _, what, _, _ in plan),
                           returned=sum(what == "return" for _, what, _, _ in plan))
        if not plan:
            return out  # nothing to change: no row is locked and the turn holds no transaction id
        hard_pass = await profile_store.newest_version(reader, owner, "gates")
        criteria = await profile_store.newest_version(reader, owner, "criteria")
    # Only the roles that change are locked, in id order, and one another transaction holds is left for the next turn:
    # locking every deck row in this statement's own order deadlocked with writers that took theirs in another.
    held = await as_read.lock(session, Opportunity, [role for role, *_ in plan], stands=(Opportunity.status,),
                              defer=(Opportunity.description, Opportunity.analysis))
    for planned_role, what, reason, why in plan:
        role = held.rows.get(planned_role.id)
        if role is None:
            continue
        if what == "hold":
            was = stages.LABELS[role.status]
            role.status = stages.GATED_OUT
            role.screened_out_reason, role.screened_out_by = reason, StopGate.LIMIT.value
            role.screened_out_step, role.screened_out_gate_id = StopStep.GATE.value, GATE_ID
            role.screened_out_hard_pass, role.screened_out_criteria = hard_pass, criteria
            out.held += 1
            await trail.record(
                session, owner, event=HELD_EVENT, actor="app", who=trail.APP_WHO, link=("opportunity", role.id),
                sentence=f"Gated out: {reason}.", detail=f"It was in {was}. It is kept, and returns when an "
                                                         "application at this employer ends.")
        elif what == "keep":
            role.screened_out_reason = reason  # the applications changed; still held
        else:
            for column, value in gating.ROLE_CLEARED.items():
                setattr(role, column, value)
            role.status = stages.FIRST_IMPRESSION
            out.returned += 1
            await trail.record(
                session, owner, event=RETURNED_EVENT, actor="app", who=trail.APP_WHO,
                link=("opportunity", role.id), sentence=f"Back in First Impression: {why}.",
                detail="It is ranked again with the rest of the deck.")
    await session.flush()
    return out
