"""One rule that ends idle roles (docs/PRD.md 14.7, 15.1.8), and the one way a posting that is gone ends a role.

**No word came back.** An Applied role with no word for the owner's number of days (`Settings.no_reply_days`) moves to
Gone Quiet, "No word came back" (`_rule_two`, code with no Claude and no fetching).

**The posting went is no rule of the night any more** (the owner, 2026-11-24: "We don't care if a posting is 'seen'
until we go to apply. No reason to log that or recheck if its active if we aren't applying ot it."). The night's read
no longer closes a posting a read did not list (`postings.store`), so nothing here moves a role because its board
stopped listing it. A role ends for its posting going only where something looked at the posting for the role: its
text read, a browser read of its page, or the check when it goes to apply (`end_gone`).

**One way to end a role by rule: `end_role`.** It sets the status and the reason on the role, writes the history line
and flushes, so the stage move, the classifier's history and the Pipeline's last-day changes all come from the
before-flush listener on the role (`models._record_stage_moves`), never from a bulk update. The same-employer limit
(34.2) hooks it.

**A rule never moves a role the owner moved by hand since the evidence it acts on** (`hand_since`): the owner's
`role_moved` (`placement.MOVED_EVENT`) and `packet_asked` lines, later than the evidence. A role the owner pulled back
stays back for that closing. Rule 2 has no hand line of its own: it
counts from the day the role became Applied, so a hand move into Applied starts the count again. A rule never moves a
role back out of Gone Quiet either: the owner does that by hand.

One run at a time for an owner (a named lock, `db.transaction_lock`, taken by `run`). **No role row is waited for.** A
rule reads the roles in its stages with nothing locked, decides in memory, and locks only the roles it will move
(`as_read.lock`: id order,
`FOR UPDATE SKIP LOCKED`, each still in the stage it was read in). A role another transaction holds is left for the next
run. (Locking every role in play and waiting, to the end of the step's transaction, is half of a deadlock with the
browser queue's refresh, whose items hold a role `FOR KEY SHARE` in the order they are listed, and it keeps every other
write to those roles waiting.) Days are the owner's days. Services flush; the route (or the night's step) commits."""

import logging
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, night_log, program
from app.jobsearch import as_read, off_turn, stages
from app.jobsearch.models import POSTING_NOT_FOUND, Opportunity, StageMove, posting_not_found
from app.jobsearch.pipeline import placement
from app.jobsearch.postings import unbuilt
from app.jobsearch.profile import store as profile_store
from app.models.work import TrailEvent
from app.timeutil import owner_today, owner_zone
from app.trail import service as trail

log = logging.getLogger(__name__)

#: The owner's lines that stop a rule moving a role on older evidence: a move on the board and an ask for a
#: packet. (Only the move exempts a role from a re-gate and holds it in place: `placement.MOVED_EVENT`.)
HAND_LINES = (placement.MOVED_EVENT, "packet_asked")
#: The history events a rule writes (none is `placement.MOVED_EVENT`, so a rule's own move is never a hand move).
POSTING_WENT_EVENT, NO_REPLY_EVENT = "posting_went", "no_reply"
#: The history line a posting taken down by the employer leaves, when the role's own source said so (`end_gone`).
REMOVED_EVENT = "posting_removed"
#: What a note says of a role that stays where it is because Hard pass closes none whose posting went.
_NOT_CLOSED = "and Hard pass is set not to close a role when its posting goes, so the role is not moved"
#: The stages rule 1 acts on (Active Discussion and every Ended stage are left alone), and the one rule 2 acts on.
RULE_ONE_STAGES = (*stages.PRE_APPLY, stages.APPLIED)
RULE_TWO_STAGE = stages.APPLIED
#: How many ids are asked of the database at once.
CHUNK = 2000


#: The closure lines one pass writes before it says "and N more" (`closure.more`).
CLOSURE_LINES = 20
#: A closure outside a pass (a posting read, a mail) counts in a window this long, then starts a new one.
CLOSURE_WINDOW_SECONDS = 3600.0
#: The kinds of closure a night line names (`path`): what ended the role, not the free words of its history.
PATHS = ("no_reply", "posting_gone", "noise", "mail", "other")
#: The path a role's end reason belongs to.
_PATH_OF = {stages.NO_REPLY: "no_reply", stages.POSTING_GONE: "posting_gone", stages.NOISE: "noise",
            stages.THEY_SAID_NO: "mail"}
_window = {"lines": 0, "over": 0, "since": 0.0, "pass": False}


def _closure_said(event_name: str, **fields: object) -> None:
    """One night line `closure.*`, INFO, through `app.night.closure`. Never raises."""
    try:
        logging.getLogger(f"{night_log.LOGGER}.closure").info(night_log.line(event_name, **fields))
    except Exception:  # a log that fails says nothing
        return


def begin_pass() -> None:
    """A pass that may close many roles begins: its first `CLOSURE_LINES` closures are lines, the rest are counted."""
    end_pass()
    _window.update(lines=0, over=0, since=time.monotonic(), **{"pass": True})


def end_pass() -> None:
    """The pass is over: say how many closures went unsaid, once, and start a clean count."""
    if _window["over"]:
        _closure_said("closure.more", n=_window["over"])
    _window.update(lines=0, over=0, since=time.monotonic(), **{"pass": False})


def _closure(role: Opportunity, was: str, path: str | None, evidence: dict[str, object] | None,
             who: str | None) -> None:
    """The night line for one role ended by code: from and to stage, the path, the end reason and what the code saw
    (`evidence`: short words and a host, never a URL's path or the role's title). Past `CLOSURE_LINES` in a pass (or in
    an hour outside one) it is only counted."""
    try:
        now = time.monotonic()
        if not _window["pass"] and now - _window["since"] > CLOSURE_WINDOW_SECONDS:
            end_pass()
        if _window["lines"] >= CLOSURE_LINES:
            _window["over"] += 1
            return
        _window["lines"] += 1
        reason = role.ended_reason or ""
        kind = path or _PATH_OF.get(reason, "other")
        _closure_said(
            "closure", role=str(role.id)[:8], employer8=str(role.employer_id or "")[:8], was=was, to=role.status,
            path=kind, reason=reason, by=who or "app", **(evidence or {}))
    except Exception:  # a log that fails says nothing
        return


@dataclass
class Result:
    """The step's output, as the playbook's `quiet` (its `went` is no longer asked of this module: nothing moves a role
    because a read stopped listing its posting, so the action answers 0 for it)."""

    #: Applied roles moved because no word came back.
    silent: int = 0
    #: The no-reply number in force; None when blank.
    days: int | None = None


def days_of(raw: int | None) -> int | None:
    """The owner's number of days as the rules read it: None for blank, zero or negative (never). The stored value is
    not bounded by the model (older versions must still load); the bounds are the Missions screen's."""
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else None


def _days(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


def report_lines(data: dict | None) -> list[str]:
    """The run-report lines for the step's output (`{"silent", "days"}`): rule 2's line only, and nothing when
    its count is zero or the number is blank. The wording is written here and nowhere else."""
    if not data:
        return []
    silent, days = data.get("silent") or 0, days_of(data.get("days"))
    if silent <= 0 or days is None:
        return []
    return [f"{silent} Applied role{'' if silent == 1 else 's'} moved to Gone Quiet: no word in {_days(days)}."]


# --- the pieces every rule uses ---------------------------------------------------------------------------------------


def _utc(moment: datetime) -> datetime:
    """A time with its zone: a naive one (a test database hands them back without) is taken as UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _day(moment: datetime) -> date:
    """The owner's day a time falls on (G10)."""
    return _utc(moment).astimezone(owner_zone()).date()


def _said(day: date) -> str:
    return f"{day:%b} {day.day}"


def _chunks[T](items: Sequence[T]) -> Iterable[Sequence[T]]:
    for start in range(0, len(items), CHUNK):
        yield items[start:start + CHUNK]


async def _lock(session: AsyncSession, owner: str) -> None:
    """One run at a time for an owner (G7): a second waits for the first's save (up to the lock wait, then it is told
    busy), then reads what it left. Held to the end of the transaction (`db.transaction_lock`), and a session that
    already holds it takes it again without waiting."""
    await db.transaction_lock_or_busy(session, f"quiet:{owner}", "a quiet run for you is going; nothing was changed")


async def _settle(session: AsyncSession, owner: str) -> None:
    """A role left play, so its employer's watch follows (G9). The sites import much of the job search."""
    from app.sites import where

    await where.settle_watch(session, owner)


async def end_role(
        session: AsyncSession, owner: str, role: Opportunity, *, reason: str, event: str, sentence: str,
        detail: str | None, to: str = stages.GONE_QUIET, who: str | None = None, path: str | None = None,
        evidence: dict[str, object] | None = None) -> TrailEvent:
    """The only way a rule ends a role (G2): the status and the reason on the role (the reason before the flush, so the
    listener keeps it), then the history line, which flushes. `to` is an Ended stage: Gone Quiet for a rule, Rejected
    for the mail reader's rejection (reason `they_said_no`). Returns the line it wrote, with the id the mail record
    keeps. The line is the app's, a result, linked to the role (with `who`, the named agent's: the code checker's).
    Nothing here checks that the role may move: the caller has. The night log gets one `closure` line for the role
    (`_closure`): `path` says which road closed it (default: the end reason's), `evidence` what the code saw."""
    if to not in stages.ENDED:
        raise ValueError(f"a role ends in {', '.join(stages.ENDED)}, not {to}")
    if reason not in stages.END_REASONS:
        raise ValueError(f"no end reason called {reason}")
    was = role.status
    role.ended_reason = reason
    role.status = to
    written = await trail.record(
        session, owner, event=event, sentence=sentence, actor="agent" if who else "app", who=who,
        agent_slug="scout" if who else None, tier="result", link=("opportunity", role.id), detail=detail)
    _closure(role, was, path, evidence, who)
    return written


async def closes_when_gone(session: AsyncSession, owner: str) -> bool:
    """Whether a role is closed when the employer takes its posting down (Hard pass: Close a role when the employer
    takes the posting down; on unless the owner turned it off)."""
    return (await profile_store.current(session, owner)).gates.close_when_posting_gone


async def _stay_gone(session: AsyncSession, role: Opportunity, link: str, said: str, who: str | None, *,
                     why: str) -> None:
    """A role that stays where it is though its posting is gone: the app gives up on the posting
    (`models.POSTING_NOT_FOUND`, so no reader asks for it again) and the history says so, once."""
    if posting_not_found(role):
        return
    role.analysis = {**(role.analysis or {}), POSTING_NOT_FOUND: True}
    label = stages.LABELS.get(role.status, role.status)
    await trail.record(
        session, role.owner, event=REMOVED_EVENT,
        sentence=f"The employer took the posting down; the role stays in {label}.",
        actor="agent" if who else "app", who=who, agent_slug="scout" if who else None, tier="result",
        link=("opportunity", role.id),
        detail=f"The role's source, {link}, says the posting is gone: {(said or '').strip()[:500]} You are in "
               f"{label}, {why}, and the app looks for its posting no more.")
    await session.flush()


async def end_gone(session: AsyncSession, role: Opportunity, link: str, said: str, who: str | None = None) -> bool:
    """End a role because its source said the posting is gone: Gone Quiet with the reason `posting_gone` ("The posting
    went"), and a history line (`REMOVED_EVENT`) that keeps the link and what the page or the answer said. Only a role
    before the application is ended (`stages.PRE_APPLY`); any other is left as it is. A role the owner applied to or is
    in talks about stays where the owner put it (2026-11-05): the app gives up on its posting instead
    (`models.POSTING_NOT_FOUND`), so no reader asks for it again, and the history line says so. Returns whether it
    ended. Only the role's own source says so: a read of it that answered 404 or 410 (`polite.gone`), or the owner's
    browser reporting a page that plainly says so; a block, a wall or a rate limit never does. Services flush; the
    caller commits."""
    from app.jobsearch.research import line  # analysis reads this module; imported here, never at the top

    if role.status in unbuilt.STAGES:
        await _stay_gone(session, role, link, said, who, why="so the role is not moved")
        return False
    if role.status not in RULE_ONE_STAGES:
        return False
    if not await closes_when_gone(session, role.owner):  # Hard pass: the owner closes none of them
        await _stay_gone(session, role, link, said, who, why=_NOT_CLOSED)
        return False
    await line.leave(session, role, line.ROLE_CLOSED)  # research that was done stays done; one in line leaves the line
    await end_role(
        session, role.owner, role, reason=stages.POSTING_GONE, event=REMOVED_EVENT,
        sentence="Gone Quiet: the employer took the posting down.",
        detail=f"The role's source, {link}, says the posting is gone: {(said or '').strip()[:500]}", who=who,
        path="posting_gone", evidence={"host": night_log.host_only(link or ""), "said": (said or "").strip()[:80]})
    return True


async def hand_since(session: AsyncSession, owner: str, role_ids: Iterable[uuid.UUID], *,
                     undo_is_hand: bool = True) -> dict[uuid.UUID, datetime]:
    """The time of each role's latest owner hand line (`HAND_LINES`); absent when
    it has none. A rule leaves a role alone when this is later than its evidence (G4). `placement`'s "ever" (the gates'
    `Hold.MOVED`) is not used: it would exempt every role the owner marked Applied by hand. `undo_is_hand` False leaves
    out the lines of a move back from Closed (`placement.MOVED_BACK_NOTE`), an undo and no choice (noise closing)."""
    found: dict[uuid.UUID, datetime] = {}
    for ids in _chunks(list(dict.fromkeys(role_ids))):
        where = [TrailEvent.owner == owner, TrailEvent.actor == "person", TrailEvent.event.in_(HAND_LINES),
                 TrailEvent.link_kind == "opportunity", TrailEvent.link_id.in_(ids)]
        if not undo_is_hand:
            where.append(func.coalesce(TrailEvent.detail, "") != placement.MOVED_BACK_NOTE)
        rows = await session.execute(
            select(TrailEvent.link_id, func.max(TrailEvent.at)).where(*where).group_by(TrailEvent.link_id))
        found.update({role_id: _utc(at) for role_id, at in rows if role_id is not None and at is not None})
    return found


async def last_matched_mail(
        session: AsyncSession, owner: str, role_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, date]:
    """Each role's latest matched mail, by the mail's own received day, not by when the app read or classed it: the day
    the mail came is what 14.7 counts from, and a mail read late must not shorten the quiet count (R2.3). The mail
    sync keeps each matched message (`MailMessage`, 14.9) with its day and the role it was matched to; mail of no
    kind that matters (`other`) does not count. The day is the owner's day the mail was filed on, and is returned as it
    is: made a moment at noon UTC and read back in the owner's zone it was the next day from UTC+12 on."""
    from app.jobsearch.mail import kinds as mail_kinds
    from app.jobsearch.models import MailMessage

    found: dict[uuid.UUID, date] = {}
    for ids in _chunks(list(dict.fromkeys(role_ids))):
        rows = await session.execute(
            select(MailMessage.role_id, func.max(MailMessage.day)).where(
                MailMessage.owner == owner, MailMessage.role_id.in_(ids), MailMessage.kind != mail_kinds.OTHER)
            .group_by(MailMessage.role_id))
        found.update({role_id: day for role_id, day in rows if role_id is not None})
    return found


async def _roles(session: AsyncSession, owner: str, stage_list: Sequence[str]) -> list[Opportunity]:
    """The owner's roles in these stages as they stand, the oldest first, with nothing locked: a rule decides from this
    and locks only the roles it moves (`_lock_movers`). Anything pending is written first, so the reload cannot drop
    it."""
    await session.flush()
    return await off_turn.scalars_in_slices(
        session, select(Opportunity).where(Opportunity.owner == owner, Opportunity.status.in_(stage_list))
        .order_by(Opportunity.created_at, Opportunity.id).execution_options(populate_existing=True))


async def _lock_movers(
        session: AsyncSession, movers: Sequence[Opportunity], stage_list: Sequence[str]) -> as_read.Held[Opportunity]:
    """Lock the roles a rule will move, in id order and waiting for none (`as_read.lock`). The ones in `Held` are
    current, still in a stage the rule acts on, and the only ones it may write; the rest (another transaction holds
    them, or they moved since the read) are left for the next run."""
    return await as_read.lock(
        session, Opportunity, movers, stands=(Opportunity.status,), where=(Opportunity.status.in_(stage_list),))


# --- rule 2: no word came back ----------------------------------------------------------------------------------------


async def _became_applied(
        session: AsyncSession, owner: str, role_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, datetime]:
    """The time each role last moved into Applied (R2.2): a hand move, a mail, or a move back out of Gone Quiet starts
    a new count. A role with no such move (the tracker import writes none) is absent."""
    found: dict[uuid.UUID, datetime] = {}
    for ids in _chunks(role_ids):
        rows = await session.execute(
            select(StageMove.role_id, func.max(StageMove.at)).where(
                StageMove.owner == owner, StageMove.to_status == stages.APPLIED, StageMove.role_id.in_(ids))
            .group_by(StageMove.role_id))
        found.update({role_id: _utc(at) for role_id, at in rows if at is not None})
    return found


def _due(
        roles: Iterable[Opportunity], applied: dict[uuid.UUID, datetime], mail: dict[uuid.UUID, date], today: date,
        days: int) -> list[tuple[Opportunity, date, date | None]]:
    """The roles with no word for `days` days, with the day each became Applied and the day of its last matched mail."""
    due: list[tuple[Opportunity, date, date | None]] = []
    for role in roles:
        became = _day(applied.get(role.id) or role.created_at)
        heard = mail.get(role.id)
        last = max(became, heard) if heard else became
        if (today - last).days >= days:
            due.append((role, became, heard))
    return due


async def _rule_two(
        session: AsyncSession, owner: str, today: date | None, *, apart: bool = False) -> tuple[int, int | None]:
    """Move the Applied roles that have heard nothing for the owner's number of days: (how many, the number in force).
    The days count from the later of the day the role became Applied (else the day the app first held it) and the day
    of the last mail matched to it, as the mail itself came (R2.1 to R2.3). Only the roles that are due are
    locked (`_lock_movers`).

    With `apart` the read half is made in a reader's session and the write half takes the turn for the moves only; the
    roles' Applied days and matched mail are read again under the turn, and only a role still due is written (a mail
    matched since the read keeps the role)."""
    today = today or owner_today()
    async with off_turn.reading(session, apart=apart) as reader:
        settings = (await profile_store.current(reader, owner)).settings
        days = days_of(settings.no_reply_days)
        if days is None:
            return 0, None
        roles = [role for role in await _roles(reader, owner, (RULE_TWO_STAGE,))]
        if not roles:
            return 0, days
        ids = [role.id for role in roles]
        applied = await _became_applied(reader, owner, ids)
        mail = await last_matched_mail(reader, owner, ids)
    due = _due(roles, applied, mail, today, days)
    held = await _lock_movers(session, [role for role, _, _ in due], (RULE_TWO_STAGE,))
    mine = [held.rows[role.id] for role, _, _ in due if role in held]
    if reader is not session:  # the read was made before the turn: look at the evidence again under it
        mine_ids = [role.id for role in mine]
        due = _due(mine, await _became_applied(session, owner, mine_ids),
                   await last_matched_mail(session, owner, mine_ids), today, days)
    else:
        due = [(held.rows[role.id], became, heard) for role, became, heard in due if role in held]
    moved = 0
    for role, became, heard in due:
        words = (f"It became Applied on {_said(became)}. "
                 + (f"The last mail matched to it came on {_said(heard)}." if heard
                    else "No mail has been matched to it.")
                 + f" Your number is {_days(days)} (Missions, Read the employers' boards).")
        await end_role(
            session, owner, role, reason=stages.NO_REPLY, event=NO_REPLY_EVENT,
            sentence=f"Gone Quiet: no word came back in {_days(days)}.", detail=words)
        moved += 1
    return moved, days


async def run(session: AsyncSession, owner: str, *, today: date | None = None) -> Result:
    """`_run` as one pass for the night log: its first closures are lines, the rest are counted (`begin_pass`)."""
    begin_pass()
    try:
        return await _run(session, owner, today=today)
    finally:
        end_pass()


async def _run(session: AsyncSession, owner: str, *, today: date | None = None) -> Result:
    """Rule 2 under the lock (G7, G12), and the watch settled once at the end (G9). Returns what moved, as the
    playbook's `quiet`.

    Where the transaction may be ended (`db.can_release`) the run holds no transaction while it reads: it takes the
    owner's named lock for the block (a second run is told busy after the lock wait), reads in a reader's session, and
    takes the writer's turn for the moves alone. Anywhere else (a savepoint, a process step) the caller's transaction
    is the whole and the lock lasts to its end."""
    program.require("engine")
    if not db.can_release(session):
        await _lock(session, owner)
        silent, days = await _rule_two(session, owner, today)
        if silent:
            await _settle(session, owner)
        return Result(silent=silent, days=days)
    async with db.named_lock(
            f"quiet:{owner}", wait=db.lock_wait_seconds(), why="a quiet run for you is going; nothing was changed"):
        await db.release(session)
        try:
            silent, days = await _rule_two(session, owner, today, apart=True)
        except Exception:
            log.exception("moving the Applied roles that heard nothing failed")
            await session.rollback()
            silent, days = 0, None
        await db.release(session)
        if silent:
            await _settle(session, owner)
        return Result(silent=silent, days=days)
