"""What each kind of mail does (docs/PRD.md 14.6), carried out once a message is classed and matched. Read-only on the
mailbox: nothing here sends, replies, drafts or touches mail; it moves roles, adds a role, writes history and tells the
owner.

- **Application received**: the role moves to Applied when it is earlier than that, or Gone Quiet or Gated out (the
  owner may have applied outside the app); one further along stays where it is.
- **Rejection**: the role ends Rejected, with the reason "they said no". A role already ended is left.
- **Interview request**: the role moves to Active Discussion (a Gone Quiet or Gated out one too), and, when the mail
  gives a time (a calendar invite read in code, or the model's reading of the text), an interview is added to the role
  (`interviews.add_from_mail`). The owner is told, with the time.
- **Offer**: the owner is told at once. No move: an offer is part of Active Discussion.
- **Recruiter outreach**: a posting link in the mail goes through the app's own add-a-job path (`add_link.add`) and
  becomes a role found in the usual way, with the mail also recorded as a source of it; with no link and an employer and
  a job title named, the mail makes the role (below); with neither, one note in the Inbox says a recruiter wrote. A role
  the owner already has is not made again.
- **A role the app does not have** (docs/PRD.md path 57, `create.py`): an interview invitation, a confirmation, an offer
  or outreach that names an employer and a job title, and no role of the owner's at that employer in any stage has that
  title, makes the role (`ORIGIN_EMAIL`, its board "Email") and then does what it does for a matched one: an invitation
  puts it in Active Discussion with its interview, a confirmation in Applied, an offer in Active Discussion with the
  owner told, outreach at the start. A rejection, an alert, a digest, a mail that names no employer and one that names
  no title make none.
- **Other**: only the record is kept.

A message that fits several roles equally is never guessed, and neither is one that names an employer's role but came
neither from that employer's own address nor from a known job system (a newsletter, a job alert, a forward:
`match.py`), nor one that names no job title when it is a confirmation or a rejection and no single role could be what
it moves or ends (`match.can_take`). Nothing moves or ends, no decision is raised (the owner, 2026-11-26: he does not
want these notifications), and one line in Activity says what the mail named (`_unplaced`). The decision (`TASK_KIND`)
is no longer made; one raised before is still read, matched again and answered by `apply_answer`. A message that fits
no role of an employer changes nothing and is kept as read.

Every move writes a line to the role's history with the message's day, sender and subject (the sender and subject
scrubbed of addresses and numbers) and the line that decided it. Services flush; the caller commits."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, time
from functools import wraps
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import DomainError
from app.inbox import service as inbox
from app.jobsearch import address, ats, stages
from app.jobsearch.interviews import core as interviews
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.models import ORIGIN_EMAIL, STAGE_MOVES_AT, MailMessage, Opportunity
from app.jobsearch.pipeline import quiet
from app.mailmine.message import Seen, scrub_quote
from app.models.work import TASK_DONE, TASK_OPEN, Task
from app.timeutil import owner_today, owner_zone
from app.trail import service as trail

log = logging.getLogger(__name__)

TASK_KIND = "mail_match"
NONE_OF_THEM = "none"
#: What the decision says of a mail that names an employer but came from someone else (`match.py`).
FROM_ELSEWHERE = ("It names the employer, but it came from neither the employer's own address nor a job site's mail "
                  "about your application")
#: What the decision says of a mail that names no job title and fits no single role it could act on (`match.py`).
NO_TITLE = "It names no job title, and it is not clear which of your roles it is about"
#: What came of a message (`MailMessage.outcome`).
MOVED, KEPT, NOTED, ASKED, ADDED, KNOWN, UNMATCHED, TOLD, NOTHING, CREATED = (
    "moved", "kept", "noted", "asked", "added", "known", "unmatched", "told", "nothing", "created")
#: The history lines a role a mail made carries: that it was made from the mail, and (for a role found by a link in a
#: mail) that the mail is also a source of it.
CREATED_EVENT, SOURCE_EVENT = "mail_role_made", "mail_source"
APPLIED_EVENT, REJECTED_EVENT, INTERVIEW_EVENT, OFFER_EVENT, UNSURE_EVENT = (
    "mail_applied", "mail_rejected", "mail_interview", "mail_offer", "mail_unsure")
#: The stages a confirmation moves to Applied from, a rejection and an interview move from, and where an interview
#: request leaves a role alone.
BEFORE_APPLIED = (*stages.PRE_APPLY, stages.GONE_QUIET, stages.GATED_OUT)
STILL_ON = (*stages.OPEN, stages.GONE_QUIET, stages.GATED_OUT)
UNPLACED_EVENT = "mail_unplaced"
#: The lines Activity gets for a mail it could not tell the meaning of and for a recruiter's mail that made no role.
UNCLEAR_EVENT, OUTREACH_EVENT = "mail_unclear", "mail_outreach"


def seen_of(row: MailMessage) -> Seen:
    """The message as the matcher reads it: its header facts, and the opening with what the model named."""
    text = " ".join(p for p in (row.opening, row.employer_said, row.title_said) if p)
    return Seen(sender_key=row.sender_key, sender_name=row.sender, subject=row.subject, day=row.day, text=text,
                bulk=False)


def words_of(row: MailMessage) -> str:
    """The history detail every action carries: the message's day, sender and subject, and the line that decided it."""
    return (f'The mail of {row.day:%d %b %Y} from {scrub_quote(row.sender, 80)}: "{scrub_quote(row.subject, 160)}". '
            f"{row.line or ''}").strip()


def _of(role: Opportunity) -> str:
    return f"{role.title} at {role.company}"


def when_of(row: MailMessage) -> tuple[datetime | None, str]:
    """The interview time a row carries (the invite's, or the model's reading), and it in words."""
    invite = row.details or {}
    try:
        when = datetime.fromisoformat(invite["start"]) if invite.get("start") else None
    except (TypeError, ValueError):
        when = None
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=owner_zone())
    day = None
    if when is None and invite.get("day"):
        try:
            day = datetime.fromisoformat(invite["day"]).date()
        except (TypeError, ValueError):
            day = None
    return when, mail_kinds.when_words(when, day, owner_zone())


async def _note(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage, event: str, sentence: str, *,
                tier: str = "routine") -> None:
    line = await trail.record(session, owner, event=event, sentence=sentence, tier=tier,
                              link=("opportunity", role.id), detail=words_of(row))
    row.trail_event_id = line.id


@contextmanager
def dated(session: AsyncSession, row: MailMessage) -> Iterator[None]:
    """The stage moves flushed inside are stamped with the mail's own day (the owner's noon, docs/PRD.md 14.6, 14.7),
    not the clock at the read: a confirmation read late is Applied from the day it was sent, so the quiet clock and the
    gap count from it. A mail of today is left to the clock. The caller flushes inside the block."""
    info = session.sync_session.info
    if row.day is None or row.day >= owner_today() or STAGE_MOVES_AT in info:
        yield
        return
    info[STAGE_MOVES_AT] = datetime.combine(row.day, time(12), owner_zone()).astimezone(UTC)
    try:
        yield
    finally:
        info.pop(STAGE_MOVES_AT, None)


def _on_its_day(effect):
    """An effect whose moves carry the mail's day: its changes are flushed before the day is let go."""
    @wraps(effect)
    async def run(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage) -> str:
        with dated(session, row):
            outcome = await effect(session, owner, role, row)
            await session.flush()
        return outcome
    return run


@_on_its_day
async def applied(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage) -> str:
    if role.status not in BEFORE_APPLIED:
        return KEPT
    role.status = stages.APPLIED
    await _note(session, owner, role, row, APPLIED_EVENT,
                f"Applied: your mail says {role.company} received your application for {role.title}.", tier="result")
    return MOVED


@_on_its_day
async def rejected(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage) -> str:
    if role.status not in STILL_ON:
        return KEPT
    line = await quiet.end_role(
        session, owner, role, reason=stages.THEY_SAID_NO, event=REJECTED_EVENT, to=stages.REJECTED,
        sentence=f"Rejected: {role.company} said no by mail for {role.title}.", detail=words_of(row))
    row.trail_event_id = line.id
    return MOVED


@_on_its_day
async def interview(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage) -> str:
    invite: dict[str, Any] = row.details or {}
    if invite.get("cancelled"):  # a cancelled invite is no interview: nothing added, moved or told (PRD 14.6)
        await _note(session, owner, role, row, INTERVIEW_EVENT,
                    f"{role.company} cancelled an interview in a mail: nothing was added or moved.")
        return KEPT
    if role.status not in STILL_ON:  # the role has ended: the owner is told, nothing moves (as for an offer)
        await _note(session, owner, role, row, INTERVIEW_EVENT,
                    f"{role.company} wrote about an interview, but {role.title} has ended: it was not moved.",
                    tier="needs_you")
        await inbox.notify(
            session, owner, key=f"mail:{row.id}:interview", kind="mail_interview", level="attention",
            title=f"Interview mail from {role.company} about an ended role",
            body=f"{_of(role)} has ended and was not moved. {words_of(row)}", link=("opportunity", role.id))
        return TOLD
    when, said = when_of(row)
    moved = role.status != stages.ACTIVE_DISCUSSION
    if moved:
        role.status = stages.ACTIVE_DISCUSSION
    slot = (await interviews.at_that_time(session, owner, role.id, when)
            if when is not None and not moved else None)  # the slot a mail before this one already added
    await _note(session, owner, role, row, INTERVIEW_EVENT,
                f"{'Active Discussion: ' if moved else ''}{role.company} wrote about an interview"
                f"{f' ({said})' if said else ''}.", tier="needs_you")
    if slot is None:
        await inbox.notify(
            session, owner, key=f"mail:{row.id}:interview", kind="mail_interview", level="attention",
            title=f"Interview request from {role.company}" + (f": {said}" if said else ""),
            body=f"{_of(role)}. {words_of(row)}", link=("opportunity", role.id))
    if when is not None:
        try:
            await interviews.add_from_mail(
                session, owner, role.id, when=when, round_kind=invite.get("round") or "other",
                people=list(invite.get("people") or []), place=invite.get("place") or "", link=invite.get("link") or "",
                source="mail")
        except DomainError as exc:  # a refusal leaves the move and the note as they are
            log.info("an interview from a mail was not added: %s", exc)
    return MOVED if moved else TOLD


async def offered(session: AsyncSession, owner: str, role: Opportunity, row: MailMessage) -> str:
    await _note(session, owner, role, row, OFFER_EVENT, f"{role.company} made an offer in a mail.", tier="needs_you")
    await inbox.notify(session, owner, key=f"mail:{row.id}:offer", kind="mail_offer", level="attention",
                       title=f"An offer from {role.company}", body=f"{_of(role)}. {words_of(row)}",
                       link=("opportunity", role.id))
    return TOLD


EFFECTS = {mail_kinds.CONFIRMATION: applied, mail_kinds.REJECTION: rejected, mail_kinds.INTERVIEW: interview,
           mail_kinds.OFFER: offered}


def _decision_words(row: MailMessage, roles: list[Opportunity]) -> dict[str, Any]:
    """What the decision about a mail says: its title, detail, options and link, for the roles that fit."""
    unverified = bool((row.details or {}).get("unverified"))
    roles = sorted(roles, key=lambda r: (r.company.lower(), r.title.lower()))
    return {
        "title": "Is this mail about your role?" if unverified else "Which role is this mail about?",
        "detail": f"{words_of(row)}{f' {FROM_ELSEWHERE}.' if unverified else ''}"
                  f"{f' {NO_TITLE}.' if len(roles) == 1 and not unverified else ''} Choose the role and it is carried "
                  "out: nothing moves until you do.",
        "options": [{"id": str(r.id), "label": _of(r)[:120]} for r in roles] + [
            {"id": NONE_OF_THEM, "label": "None of these"}],
        "link": ("opportunity", roles[0].id)}


async def _note_unsure(session: AsyncSession, owner: str, row: MailMessage, roles: list[Opportunity],
                       fits: int) -> None:
    """A note on each of `roles`' history that the mail may be about it (nothing moved); `fits`: how many fit. Only a
    decision raised before 2.35.1 and rematched (`reask`) reaches this: no new decision is raised, so "you choose" is
    said only of an old one that is still open."""
    unverified = bool((row.details or {}).get("unverified"))
    for role in roles:
        await trail.record(
            session, owner, event=UNSURE_EVENT, link=("opportunity", role.id),
            sentence=f"A mail from {scrub_quote(row.sender, 60)} may be about this role: nothing moved.",
            detail=words_of(row) + (f" {FROM_ELSEWHERE}, so you choose." if unverified else
                                    " It fits more than one of your roles, so you choose." if fits > 1 else
                                    f" {NO_TITLE}, so you choose."))


async def _unplaced(session: AsyncSession, owner: str, row: MailMessage, roles: list[Opportunity]) -> None:
    """Several roles fit, or the mail names one but came from neither its employer nor a job system (`match.py`): one
    line in Activity saying what it named. Nothing moves and nobody is asked."""
    named = "; ".join(_of(r)[:70] for r in sorted(roles, key=lambda r: (r.company.lower(), r.title.lower()))[:3])
    unverified = bool((row.details or {}).get("unverified"))
    why = FROM_ELSEWHERE if unverified else NO_TITLE if len(roles) == 1 else "It fits more than one of your roles"
    await trail.record(
        session, owner, event=UNPLACED_EVENT,
        sentence=f"A mail from {scrub_quote(row.sender, 40)} could not be placed on a role: nothing moved.",
        detail=f"{words_of(row)} It named: {named}. {why}, so nothing moved.")


async def open_decision(session: AsyncSession, owner: str, row: MailMessage) -> Task | None:
    """The mail's Inbox decision while the owner has not answered it, else None (an answered one is never touched)."""
    task = await inbox.get_task_by_key(session, owner, f"mail:{row.id}")
    return task if task is not None and task.kind == TASK_KIND and task.state == TASK_OPEN else None


def _close(task: Task, answer: str) -> None:
    """Close a decision the app settled itself (no word from the owner): it is done with the answer given."""
    task.state, task.answer, task.done_at = TASK_DONE, answer, datetime.now(UTC)


async def reask(session: AsyncSession, owner: str, row: MailMessage, task: Task, roles: list[Opportunity], *,
                unverified: bool) -> bool:
    """A role in play changed what the mail may be about (docs/PRD.md 14.5): the open decision and the row's candidates
    are replaced by `roles` when they differ. Returns whether they did."""
    before = {str(i) for i in (row.details or {}).get("candidates") or []}
    if before == {str(r.id) for r in roles} and bool((row.details or {}).get("unverified")) == unverified:
        return False
    details = {**(row.details or {}), "candidates": [str(r.id) for r in roles]}
    details.pop("unverified", None)
    row.details = {**details, **({"unverified": True} if unverified else {})}
    await _note_unsure(session, owner, row, [r for r in roles if str(r.id) not in before], len(roles))
    words = _decision_words(row, roles)
    task.title, task.detail, task.options = words["title"][:300], words["detail"], words["options"]
    task.link_kind, task.link_id = words["link"]
    return True


async def carry_out(session: AsyncSession, owner: str, row: MailMessage, task: Task, role: Opportunity) -> None:
    """The open decision's mail is now about exactly one role: carried out as a fresh match would be, and the decision
    closed."""
    effect = EFFECTS.get(row.kind or "")
    if effect is None:
        return
    row.role_id = role.id
    row.outcome = await effect(session, owner, role, row)
    row.details = None
    _close(task, str(role.id))
    await settle(session, owner, [row.outcome or ""])


def close_unanswered(row: MailMessage, task: Task) -> None:
    """No role is left that the mail could be about: the decision closes as "None of these" would close it, and
    nothing moves."""
    row.outcome, row.details = NOTHING, None
    _close(task, NONE_OF_THEM)


async def apply_answer(session: AsyncSession, owner: str, task: Task, option: str) -> None:
    """The owner chose a role for a mail (the Inbox decision): carry the mail's kind out for it. "None of these" leaves
    everything as it is. The caller commits."""
    row = await session.scalar(select(MailMessage).where(
        MailMessage.owner == owner, MailMessage.id == _uuid(str(task.key).removeprefix("mail:"))))
    if row is None:
        return
    if option != NONE_OF_THEM:
        role = await session.get(Opportunity, _uuid(option))
        effect = EFFECTS.get(row.kind or "")
        if role is not None and role.owner == owner and effect is not None:
            row.role_id = role.id
            row.outcome = await effect(session, owner, role, row)
            await settle(session, owner, [row.outcome or ""])
    else:
        row.outcome = NOTHING
    row.details = None


def _uuid(raw: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return uuid.UUID(int=0)


async def settle(session: AsyncSession, owner: str, outcomes: list[str]) -> None:
    """What follows a role's move: the employer's limit and its watch follow an application beginning or ending (as the
    board's own move does)."""
    if MOVED not in outcomes and CREATED not in outcomes:
        return
    from app.jobsearch.pipeline import employer_limit
    from app.sites import where

    await employer_limit.settle(session, owner)
    await where.settle_watch(session, owner)


# --- recruiter outreach -------------------------------------------------------------------------------------------


def posting_link(row: MailMessage) -> str | None:
    """The link the model named, kept only when it is in the message's own words (never one the model made up) and
    names a posting on a job system or a followed board. Nothing else is ever opened."""
    link = str((row.details or {}).get("link") or "").strip().rstrip(".,;")
    if not link or link not in (row.opening or ""):
        return None
    if not ((found := ats.parse(link)) and found.read) and not address.followed_board_posting(link):
        return None
    return link


async def _source_note(session: AsyncSession, owner: str, role_id: uuid.UUID, row: MailMessage) -> None:
    """The mail is also a source of a role its posting link found (`add_link.add`): one line in the role's history."""
    line = await trail.record(
        session, owner, event=SOURCE_EVENT, link=("opportunity", role_id), detail=words_of(row),
        sentence=f"A mail from {scrub_quote(row.sender, 60)} also wrote about this role: the email is a source of it.")
    row.trail_event_id = line.id


async def outreach(session: AsyncSession, owner: str, row: MailMessage) -> str:
    """A recruiter wrote about a role: the role the owner has already (once), else one role from its link, else one made
    from the mail when it names the employer and the job (`create.make`), else one note for the owner."""
    from app.jobsearch.mail import create

    company, title = await create.employer_of(session, owner, row), " ".join((row.title_said or "").split())
    if company and title:
        known = await create.the_role(session, owner, company, title)
        if known is not None:
            row.role_id = known
            return KNOWN
    link = posting_link(row)
    if link is not None:
        from app.jobsearch.browser import add_link

        try:
            answer = await add_link.add(session, owner, link)
        except Exception as exc:  # a link the app cannot use or read: the mail itself is read instead
            log.info("a recruiter's link was not added: %s", type(exc).__name__)
        else:
            row.role_id = _uuid(answer.get("role")) if answer.get("role") else None
            if (made := row.role_id) is not None:
                await _source_note(session, owner, made, row)
            return KNOWN if answer.get("already") else ADDED
    if await create.make(session, owner, row) is not None:
        return CREATED
    what = f"{title} at {company}" if company and title else (title or company or "a role")
    await trail.record(
        session, owner, event=OUTREACH_EVENT, sentence=f"A recruiter wrote about {what}: no role was made.",
        detail=f"{words_of(row)} It had no posting link to add the job from.")
    # A notice, not a decision: the owner sees it in the Inbox, nothing waits on an answer (docs/PRD.md 14.3, 57.4).
    await inbox.notify(
        session, owner, key=f"mail:{row.id}:outreach", kind=OUTREACH_EVENT, level="info",
        title=f"A recruiter wrote about {what}",
        body=f"{words_of(row)} It had no posting link to add the job from.")
    return ASKED


#: How the Activity line names the kinds that start a role (docs/PRD.md 14.5, 57.4).
_START_WORDS = {mail_kinds.INTERVIEW: "an interview", mail_kinds.CONFIRMATION: "an application confirmation",
                mail_kinds.OFFER: "an offer"}


async def _unplaced_start(session: AsyncSession, owner: str, row: MailMessage, company: str, title: str) -> None:
    """An interview, confirmation or offer that names no employer or no job title makes no role (docs/PRD.md 57.4): one
    line in Activity says what it named (14.5), with the day and time of an invite, read here before the row's details
    are cleared. No role link, no move, no Inbox item. A mail already given its line is not given a second."""
    if row.trail_event_id is not None:
        return
    named = (f"named {company} and no job title" if company else "named a job title and no employer" if title
             else "named no employer and no job title")
    when = when_of(row)[1]
    line = await trail.record(
        session, owner, event=UNPLACED_EVENT, tier="needs_you" if row.kind == mail_kinds.INTERVIEW else "routine",
        sentence=(f"A mail from {scrub_quote(row.sender, 60)} about {_START_WORDS[row.kind or '']} {named}: "
                  "no role was made."),
        detail=f"{words_of(row)} It {named}, so no role was made." + (f" It gave {when}." if when else ""))
    row.trail_event_id = line.id


async def make_from(session: AsyncSession, owner: str, row: MailMessage) -> str:
    """No role in play fits the mail (docs/PRD.md path 57): an interview invitation, a confirmation or an offer that
    names an employer and a job title the owner has no role for makes the role, and does to it what it does to a
    matched one. A role the owner has already is left as it is (UNMATCHED, as before), except one a mail made: it is
    the same role and this mail acts on it."""
    from app.jobsearch.mail import create

    if (row.kind or "") not in create.STARTS:
        return UNMATCHED
    company, title = await create.employer_of(session, owner, row), " ".join((row.title_said or "").split())
    if not company or not title:
        when = when_of(row)[1]  # read before the line below, which may be the last to see the row's details
        await _unplaced_start(session, owner, row, company, title)
        if company and not title and row.kind == mail_kinds.INTERVIEW:
            # An employer found and no job title: no role exists to link, so the owner is told in the Inbox. The key
            # makes a second pass add nothing (docs/PRD.md 14.5, 57.4; the owner, 2026-12-01).
            await inbox.notify(
                session, owner, key=f"mail:{row.id}:interview_unplaced", kind="mail_interview", level="attention",
                title=f"Interview mail from {company}: no job title named",
                body=f"{words_of(row)} {when or 'No time read.'} No role of yours matched and none was made: "
                     "add the role to track it.")
        return UNMATCHED
    known = await create.the_role(session, owner, company, title)
    if known is not None:
        role = await session.get(Opportunity, known)
        if role is None or role.origin != ORIGIN_EMAIL or role.status not in STILL_ON:
            return UNMATCHED
        row.role_id = role.id
        return await EFFECTS[row.kind or ""](session, owner, role, row)
    role = await create.make(session, owner, row)
    if role is None:
        return UNMATCHED
    await EFFECTS[row.kind or ""](session, owner, role, row)
    return CREATED


# --- one message ----------------------------------------------------------------------------------------------------


async def act_on(session: AsyncSession, owner: str, row: MailMessage) -> str:
    """Carry out a classed message, matched (`mail_sync.match_rows` set its role or the roles that fit equally). Returns
    what came of it, and the caller sets it on the row."""
    kind = row.kind or mail_kinds.OTHER
    if kind == mail_kinds.OTHER:
        return NOTHING
    if kind == mail_kinds.OUTREACH:
        return await outreach(session, owner, row)
    fits = [_uuid(i) for i in (row.details or {}).get("candidates") or []]
    roles = list((await session.scalars(select(Opportunity).where(
        Opportunity.owner == owner, Opportunity.id.in_([row.role_id] if row.role_id else fits)))).all())
    if kind == mail_kinds.AMBIGUOUS:
        if roles:
            await trail.record(
                session, owner, event=UNCLEAR_EVENT, link=("opportunity", roles[0].id),
                sentence=f"A mail from {scrub_quote(row.sender, 60)} could not be told apart: nothing changed.",
                detail=f"{words_of(row)} It could not be told what it says, so nothing changed.")
        return ASKED if roles else NOTHING
    if row.role_id is not None and roles:
        return await EFFECTS[kind](session, owner, roles[0], row)
    if roles:
        await _unplaced(session, owner, row, roles)
        return NOTED
    return await make_from(session, owner, row)
