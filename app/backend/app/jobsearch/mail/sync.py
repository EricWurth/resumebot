"""Read the mail (docs/PRD.md path 14): the owner's mailbox read read-only, the job mail in it classed, matched to roles
and acted on, so the board stays honest without the owner logging every reply by hand.

It is the mission "Read the mail" (`record.READ_MAIL`) and runs as the process `playbooks/jobsearch/read_mail.bpmn`:

1. **Read the mailbox** (code, network): the mail since the last read that looks like job mail, asked of the server and
   not downloaded (`go_mail`'s reader, derived from another project's code: log in, list, examine, search and peek-only
   fetch, so no message is changed, moved or marked read), minus what was handled (a message is read once, by its id).
   Only the start of its text is read, and a calendar invite (`.ics`) is the one attachment that is opened.
2. **Settle by rules** (code, `mail_kinds.classify`): only a bare notice that an application was received (every
   sentence of it a fixed received or a fixed harmless one, naming no company or job) is classed with no model, as a
   confirmation. The rules make no
   rejection, offer or interview.
3. **The mail reader reads the rest** (a small Haiku session, `mail/haiku.py`): only the start of the text of what the
   rules did not settle, and each answer gives the sentence it comes from. Nothing else of the mailbox, and never its
   login.
4. **Match to roles** (code, `mail/match.py`): by employer name or alias and title, when the mail came from that
   employer's own address or a known job system; two roles that fit equally, and mail from anyone else that names an
   employer, are never guessed.
5. **Act** (code, `mail/act.py`): move a role, add one or ask, each with a line in the role's history.
6. **Tell the owner**: the run's report, what needs the owner first.

The reading and the moving are code and never held for peak hours; only the model's step waits for the window to end
(the owner's peak-hours setting holds every model session). No sending, no replies, no drafts, and nothing written to
the mailbox. The login is `mail_login.find` (the saved one, else the install's `.env`); it goes to the mail reader and
nowhere else: not to a model, a log, a run or a reply.

The window: every read looks back the owner's days (`email_lookback_days`, set on Notifications; the first read too) or
to the last good read, whichever is further. No other number limits it. A night the
reader did not answer
in time (`MODEL_WAIT`) drops what it had not read, to be read again, and the next window reaches back to it.

Services flush; the step or the schedule pass commits."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from process_engine.engine import Engine
from process_engine.errors import ActionError
from process_engine.models import COMPLETED, RUNNING, WAITING, ProcInstance
from process_engine.registry import actions as registry
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import off_turn, process
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import haiku as mail_haiku
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import login as mail_login
from app.jobsearch.mail import match as mail_match
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.missions import busy, record
from app.jobsearch.models import MailMessage, MissionRun, Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import checkpoint, engine_calls, stuck
from app.mailmine import imap, message
from app.mailmine.message import Seen
from app.timeutil import aware, owner_today, owner_zone

log = logging.getLogger(__name__)

#: How long the night's process waits for the mail reader before it goes on without it.
MODEL_WAIT = timedelta(hours=12)
#: The words the server is asked for, whole words: a provider's search (`X-GM-RAW`) matches whole words, so a stem
#: ("recruit") would miss its forms ("recruiter"); a server that matches part of a word finds them as well. They cover
#: the job words of `kinds._JOB_SUBJECT` that are one plain word (docs/PRD.md 14.3).
STEMS = (
    "applying", "applied", "application", "applications", "apply", "interview", "interviews", "candidate",
    "candidacy", "offer", "opportunity", "opportunities", "recruit", "recruiter", "recruiting", "position",
    "positions", "role", "roles", "hiring", "resume")
#: The most messages whose text is read in one run, and the longest the mailbox may take (seconds).
MOST_MESSAGES = 400
READ_SECONDS = 240.0
NO_MAILBOX = "No mailbox is connected: add one under Agent Settings, Your mailbox."

_tasks: set[asyncio.Task] = set()


def message_key(seen: Seen) -> str:
    """The key a message is read once by: its own id, else a digest of who, what and when."""
    if seen.message_id:
        return seen.message_id[:300]
    return "x:" + hashlib.sha256(f"{seen.address}|{seen.subject}|{seen.day}".encode()).hexdigest()[:40]


async def window_start(session: AsyncSession, owner: str, mission_id: uuid.UUID, today: date) -> date:
    """The first day the next read looks at (see the module's docstring)."""
    profile = await profile_store.current(session, owner)
    lookback = profile.settings.email_lookback_days
    last = (await session.scalars(select(MissionRun).where(
        MissionRun.mission_id == mission_id, MissionRun.outcome == "done").order_by(MissionRun.started_at.desc())
        .limit(1))).first()
    read = _day((last.started or {}).get("read_day")) if last is not None else None
    days = lookback if read is None else max(lookback, (today - read).days + 1)
    since = today - timedelta(days=days)
    retry = _day((last.started or {}).get("retry_from")) if last is not None else None
    return min(since, retry) if retry is not None else since


def _day(raw: object) -> date | None:
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        return None


# --- reading the mailbox (blocking) ---------------------------------------------------------------------------------


class Found(list[Seen]):
    """The messages a read of the mailbox brought, with the counters of the read: how many the server's search matched,
    how many headers came back and how many answers it gave that were not OK (`imap.Inbox`). A read that skipped an
    answer, or matched messages and fetched no header, is `partial`: not a clean look at the mailbox, even when it
    found nothing."""

    matched = headers = skipped = 0

    @property
    def partial(self) -> bool:
        return self.skipped > 0 or (self.matched > 0 and self.headers == 0)


def read_new(who: go_mail.Login, since: date, handled: set[str], employer_keys: list[str],
             leave_out: Sequence[str] = ()) -> Found:
    """The job mail in the mailbox since `since` that was not handled: the headers are searched and filtered, then the
    start of the text of what is worth reading is fetched. Blocking (run it in a thread); raises `imap.MailReadError` in
    plain words. Read-only: the reader sends only the commands its guard allows. `leave_out` is the owner's mail tabs
    to skip (`Settings.mail_leave_out_tabs`), asked of a server that files mail into tabs."""
    wanted: dict[str, list[int]] = {}
    keys: set[str] = set()
    count = 0

    def header(raw: bytes, ref: imap.Ref | None) -> None:
        nonlocal count
        seen = message.from_bytes(raw)
        if seen is None or ref is None or seen.day < since or count >= MOST_MESSAGES:
            return
        if _is_own(seen, who):  # the owner's own sent mail (an all-mail folder holds it) is never job mail
            return
        key = message_key(seen)
        if key in handled or key in keys or not mail_kinds.worth_reading(
                seen, employer_keys, invite=ref in getattr(inbox, "invites", ())):
            return
        keys.add(key)
        wanted.setdefault(ref[0], []).append(ref[1])
        count += 1

    out: dict[str, Seen] = {}

    def body(raw: bytes, _ref: imap.Ref | None) -> None:
        seen = message.from_bytes(raw)
        if seen is not None:
            out.setdefault(message_key(seen), seen)

    with go_mail.open_inbox(who) as inbox:
        asked = go_mail.search_of(who, STEMS, go_mail.sender_terms(employer_keys))
        inbox.read_headers(since, header, stems=STEMS, leave_out=leave_out, **asked)
        if wanted:
            inbox.read_bodies(wanted, body)
        found = Found(out.values())
        found.matched, found.headers = int(getattr(inbox, "matched", 0)), int(getattr(inbox, "headers", 0))
        found.skipped = int(getattr(inbox, "skipped", 0))
    return found


# --- the process's steps (playbooks/jobsearch/read_mail.bpmn) ---------------------------------------------------------


def _is_own(seen: Seen, who: go_mail.Login) -> bool:
    """Whether the message was sent from the mailbox's own login address (docs/PRD.md 14: the owner's own mail is no
    mail about a job)."""
    return bool(seen.address) and seen.address == who.username.strip().lower()


_REPLY = re.compile(r"^METHOD:\s*REPLY", re.IGNORECASE | re.MULTILINE)


def _row(owner: str, seen: Seen, who: go_mail.Login) -> MailMessage:
    # an invite's answer (METHOD:REPLY: someone accepting or declining) is no interview to add
    invite = mail_kinds.parse_invite(seen.calendar, owner_zone(), exclude=frozenset({who.username.lower()})) \
        if seen.calendar and not _REPLY.search(seen.calendar) else None
    return MailMessage(
        owner=owner, message_key=message_key(seen), sender=seen.sender_name[:200], sender_key=seen.sender_key[:320],
        subject=seen.subject[:mail_kinds.SUBJECT_CHARS], day=seen.day, state="read",
        opening=seen.text[:mail_kinds.OPENING_CHARS],
        details=mail_kinds.invite_view(invite) if invite is not None else None)


#: The plain words for how a poll failed, by kind, for the night log: no server text and no address (docs/PRD.md 14.3).
LOGIN_REFUSED, UNREACHABLE, DROPPED, TIMED_OUT, NO_LOGIN = (
    "login refused", "unreachable", "connection dropped", "timeout", "no mailbox")


def failure_kind(text: str) -> str:
    """Which way a mailbox read failed, from the plain sentence `imap.MailReadError` carries."""
    if text.startswith("The inbox didn't accept"):
        return LOGIN_REFUSED
    if text.startswith("Couldn't reach"):
        return UNREACHABLE
    return DROPPED


@dataclass
class Poll:
    """What one look at the mailbox brought, held in memory: nothing of it is written until it holds mail worth a row.
    `failure` is the owner's sentence when the mailbox could not be read (`kind` says how, for the log); `found` is the
    new job mail, `partial` whether the look was not a clean one (`Found.partial`)."""

    who: go_mail.Login | None = None
    found: list[Seen] = field(default_factory=list[Seen])
    partial: bool = False
    failure: str | None = None
    kind: str = ""


async def poll(owner: str, since: date, session: AsyncSession | None = None) -> Poll:
    """Look at the mailbox for new job mail and write nothing: the login, the handled keys and the roles in play are
    read on a reader, the mailbox is read with no transaction held, and what comes back (or why it didn't) is returned.
    A failure is returned as a sentence, not raised, and is not tried again here (docs/PRD.md 14.3). A caller that is
    inside a transaction of its own (`session`) has the reads made there where it holds a write."""
    async with (off_turn.reading(session) if session is not None else db.read_session_factory()()) as reader:
        who = await mail_login.find(reader, owner)
        if who is None:
            return Poll(failure=NO_MAILBOX, kind=NO_LOGIN)
        settings = (await profile_store.current(reader, owner)).settings
        handled = set((await reader.scalars(select(MailMessage.message_key).where(
            MailMessage.owner == owner))).all())
        keys = mail_match.all_keys(await mail_match.candidates_of(reader, owner))
    if session is not None:
        await db.release_if_free(session)  # the mailbox may take minutes: no transaction is held while it answers
    try:
        async with asyncio.timeout(READ_SECONDS):
            found = await asyncio.to_thread(read_new, who, since, handled, keys, settings.mail_leave_out_tabs)
    except imap.MailReadError as exc:
        return Poll(who, failure=str(exc), kind=failure_kind(str(exc)))
    except TimeoutError:
        return Poll(who, failure="The mailbox took too long to answer. It is read again next time.", kind=TIMED_OUT)
    return Poll(who, found, bool(getattr(found, "partial", False)))


async def action_read(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    """Keep one row for each new job message the poll found (its sender, subject, day and the start of its text, which
    is dropped once the message is acted on). A process that began with the poll already made (`polled`: the rows are
    in, `drive`) has nothing to read; one that began without it looks at the mailbox here."""
    if "polled" in data:
        return {"new": int(data["polled"])}
    owner = data["owner"]
    since = _day(data.get("since"))
    if since is None:
        async with off_turn.reading(session) as reader:
            lookback = (await profile_store.current(reader, owner)).settings.email_lookback_days
        since = owner_today() - timedelta(days=lookback)
    polled = await poll(owner, since, session)
    if polled.failure is not None:
        raise ActionError("no_mailbox" if polled.who is None else "mail_unreadable", polled.failure)
    assert polled.who is not None
    for seen in polled.found:
        session.add(_row(owner, seen, polled.who))
    await session.flush()
    return {"new": len(polled.found)}


async def settle_rows(session: AsyncSession, owner: str) -> tuple[int, int]:
    """Class the rows just read by rules (`mail_kinds.classify`); the rest wait for the mail reader. Returns (classed by
    rules, waiting for the reader), the waiting count including any a night before left."""
    rows = (await session.scalars(select(MailMessage).where(
        MailMessage.owner == owner, MailMessage.state == "read"))).all()
    classed = 0
    for row in rows:
        invite = mail_kinds.invite_of(row.details)
        seen = mail_act.seen_of(row)
        verdict = mail_kinds.classify(seen, invite)
        if verdict is None:
            row.state = "waiting"
            continue
        row.kind, row.line, row.decided_by, row.state = verdict.kind, verdict.line[:mail_kinds.LINE_CHARS], "rules", \
            "classed"
        classed += 1
    await session.flush()
    return classed, await mail_haiku.waiting_count(session, owner)


async def action_settle(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    classed, waiting = await settle_rows(session, data["owner"])
    return {"rules": classed, "waiting": waiting}


async def match_rows(session: AsyncSession, owner: str) -> dict:
    """Match each classed message to a role: the role when exactly one is meant (`row.role_id`), else the roles that fit
    equally (`row.details["candidates"]`), or the roles a message from neither their employer nor a job system names
    (the same, marked `row.details["unverified"]`): nothing moves and nobody is asked, the act step writes one line in
    Activity (docs/PRD.md 14.5). A confirmation or a rejection that
    names no job title is matched only to a role it may act on (`mail_match.can_take`). Returns the counts.

    The rows and every role are read on a reader and decided in memory, with no writer's turn; the turn is taken for the
    writes alone (docs/PRD.md 14)."""
    counts: Counter[str] = Counter()
    decided: list[tuple[uuid.UUID, uuid.UUID | None, list[str], bool]] = []
    async with off_turn.reading(session) as reader:
        rows = (await reader.scalars(select(MailMessage).where(
            MailMessage.owner == owner, MailMessage.state == "classed", MailMessage.outcome.is_(None)))).all()
        candidates = await mail_match.candidates_of(reader, owner)
        for count, row in enumerate(rows):
            if count % 25 == 24:
                await asyncio.sleep(0)  # each mail is matched against every role: the loop is given back between them
            if row.kind in (mail_kinds.OTHER, mail_kinds.OUTREACH):
                continue
            found = mail_match.match(mail_act.seen_of(row), candidates, row.kind, employer_said=row.employer_said,
                                     title_said=row.title_said)
            if found.role is not None:
                decided.append((row.id, found.role.id, [], False))
                counts["matched"] += 1
            elif found.candidates:
                decided.append((row.id, None, [str(r.id) for r in found.candidates], found.unverified))
                counts["asked"] += 1
            else:
                counts["unmatched"] += 1
        reopened = bool(await reader.scalar(select(func.count()).where(
            MailMessage.owner == owner, MailMessage.state == "acted", MailMessage.outcome == mail_act.ASKED)))
    by_id = {r.id: r for r in await _rows_by_id(session, [d[0] for d in decided])}
    for row_id, role_id, asked, unverified in decided:
        row = by_id.get(row_id)
        if row is None:
            continue
        if role_id is not None:
            row.role_id = role_id
        else:
            row.details = {**(row.details or {}), "candidates": asked, **({"unverified": True} if unverified else {})}
    if reopened:  # carrying a mail out changes its role, so the roles it works on are the writer's own
        counts["rematched"] = await rematch_asked(session, owner, candidates)
    await session.flush()
    return {k: v for k, v in counts.items() if v}


async def _rows_by_id(session: AsyncSession, ids: Sequence[uuid.UUID]) -> list[MailMessage]:
    """The messages with these ids, in the session, a slice of ids at a time."""
    out: list[MailMessage] = []
    for start in range(0, len(ids), off_turn.SLICE):
        out += (await session.scalars(select(MailMessage).where(
            MailMessage.id.in_(ids[start:start + off_turn.SLICE])))).all()
    return out


async def rematch_asked(session: AsyncSession, owner: str, candidates: list[mail_match.Candidate]) -> int:
    """Match again the mails whose Inbox decision is still open (docs/PRD.md 14.5), against the roles in play now: a
    role added since, or one that left play, changes what a mail may be about. When the roles that fit changed, the open
    decision's options and the row's candidates are replaced; when exactly one role is now meant (the match itself
    names it only for mail from that employer or a job system) it is carried out as a fresh match would be; from anyone
    else the owner still decides; when none is left the decision closes as "None of these" would, moving nothing. A
    decision the owner answered is never touched. Returns how many mails changed."""
    rows = (await session.scalars(select(MailMessage).where(
        MailMessage.owner == owner, MailMessage.state == "acted", MailMessage.outcome == mail_act.ASKED))).all()

    async def own(found: mail_match.Match) -> mail_match.Match:
        """The roles a match names, as this session's own (`candidates` may come from a reader, which the writes below
        must not touch): the one role, or the few that fit, never every role again."""
        async def mine(role: Opportunity) -> Opportunity:
            return await session.get(Opportunity, role.id) or role
        return mail_match.Match(await mine(found.role) if found.role is not None else None,
                                [await mine(r) for r in found.candidates], found.unverified)

    changed = 0
    for row in rows:
        if row.kind in (mail_kinds.OTHER, mail_kinds.OUTREACH, mail_kinds.AMBIGUOUS):
            continue
        task = await mail_act.open_decision(session, owner, row)
        if task is None:
            continue
        found = await own(mail_match.match(mail_act.seen_of(row), candidates, row.kind,
                                           employer_said=row.employer_said, title_said=row.title_said))
        if found.role is not None:
            await mail_act.carry_out(session, owner, row, task, found.role)
            changed += 1
        elif found.candidates:
            changed += await mail_act.reask(session, owner, row, task, found.candidates, unverified=found.unverified)
        elif row.employer_said or row.title_said:  # a mail with nothing of its text left cannot say it names no one
            mail_act.close_unanswered(row, task)
            changed += 1
    return changed


async def action_match(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    counts = await match_rows(session, data["owner"])
    return {"matched": counts.get("matched", 0), "asked": counts.get("asked", 0),
            "unmatched": counts.get("unmatched", 0)}


async def act_rows(session: AsyncSession, owner: str) -> dict:
    """Carry each classed, matched message out and drop what was kept of its text. Returns what the report says: the
    interview requests and offers (with the times), the roles moved or added, and the mail of an old decision still open
    (`asked`: this path no longer raises one)."""
    rows = (await session.scalars(select(MailMessage).where(
        MailMessage.owner == owner, MailMessage.state == "classed", MailMessage.outcome.is_(None))
        .order_by(MailMessage.day, MailMessage.read_at))).all()
    out: dict[str, list[str]] = {"needs_you": [], "moved": [], "added": [], "asked": []}
    outcomes: list[str] = []
    for row in rows:
        role_id = row.role_id
        outcome = await mail_act.act_on(session, owner, row)
        words = await _said(session, row, outcome, role_id)  # before what was kept of the message is dropped
        row.outcome, row.state, row.opening = outcome, "acted", None
        if outcome != mail_act.ASKED:
            row.details = None
        outcomes.append(outcome)
        await session.flush()
        if words is not None:
            out[words[0]].append(words[1])
        await checkpoint.reached()
    await mail_act.settle(session, owner, outcomes)
    return out


async def _said(session: AsyncSession, row: MailMessage, outcome: str,
                role_id: uuid.UUID | None) -> tuple[str, str] | None:
    """Which line of the report a message earns, and its words."""
    role = await session.get(Opportunity, row.role_id or role_id) if (row.role_id or role_id) else None
    named = f"{role.title} at {role.company}" if role is not None else row.subject
    if outcome == mail_act.ASKED:  # only a mail with a decision waiting in the Inbox is "waiting for your call"
        if await mail_act.open_decision(session, row.owner, row) is None:
            return None
        return "asked", f"{row.sender}: {row.subject}"
    made = outcome == mail_act.CREATED  # a role the mail made (docs/PRD.md path 57)
    if outcome == mail_act.ADDED or (made and row.kind not in (mail_kinds.INTERVIEW, mail_kinds.OFFER)):
        return "added", named
    if row.kind == mail_kinds.INTERVIEW and outcome in (mail_act.MOVED, mail_act.TOLD, mail_act.CREATED) and (
            role is not None):
        _, said = mail_act.when_of(row)
        when = f": {said}" if said else ""
        return "needs_you", f"Interview request from {role.company}{when} ({role.title})"
    if row.kind == mail_kinds.OFFER and role is not None:
        return "needs_you", f"An offer from {role.company} ({role.title})"
    if outcome == mail_act.MOVED and role is not None:
        verb = "Rejected" if row.kind == mail_kinds.REJECTION else "Applied"
        return "moved", f"{named}: {verb}"
    return None


async def action_act(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    return await act_rows(session, data["owner"])


def report_of(said: dict) -> str:
    """The run's report (docs/PRD.md 14.8): what needs the owner first (interview requests and offers, with dates), then
    the roles moved, the roles added and, for an old decision still open, the mail waiting for a call. No count of
    mail read; a run with nothing to say says so in one line."""
    lines: list[str] = list(said.get("needs_you") or [])
    for kind, words in (("moved", "Moved"), ("added", "Added")):
        lines += [f"{words}: {w}." for w in said.get(kind) or []]
    asked = said.get("asked") or []
    if asked:
        lines.append(f"{len(asked)} mail{' is' if len(asked) == 1 else 's are'} waiting for your call in the Inbox.")
    quiet_after = said.get("went_quiet")
    if quiet_after:
        lines.append(str(quiet_after))
    return "\n".join(lines) if lines else "No mail needed anything."


async def action_tell(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    """The report: assembled from what the steps before said."""
    acted = data.get("acted") or {}
    waited = data.get("settled") or {}
    report = report_of(acted)
    if data.get("found") and data["found"].get("submitted") is False:
        report += "\nSome mail was not read by the mail reader in time: it is read again next time."
    return {"report": report, "rules": int(waited.get("rules") or 0)}


def _register() -> None:
    source = "backend/app/jobsearch/mail/sync.py"
    registry.register(
        "mail.read", action_read, inputs=["owner", "since"], outputs=["new"],
        description="Reads the owner's mailbox read-only (the server is asked for job mail since the last read; "
                    "nothing is changed, moved or marked read) and keeps a row for each new job message: who sent it, "
                    "its subject and day, and the start of its text until it is acted on.", source=source)
    registry.register(
        "mail.settle", action_settle, inputs=["owner"], outputs=["rules", "waiting"],
        description="Classes only a bare received notice in code, as a confirmation; every other message waits "
                    "for the mail reader.", source=source)
    registry.register(
        "mail.match", action_match, inputs=["owner"], outputs=["matched", "asked", "unmatched"],
        description="Matches each classed message to a role by employer name or alias and title, only when it came "
                    "from that employer's own address or a known job system; two roles that fit equally, a "
                    "confirmation or rejection that names no job title and fits no single role it may act on, or mail "
                    "from anyone else that names the employer, are never guessed: nothing moves and Activity says "
                    "what the mail named. A mail about the owner's application that names the employer and one "
                    "role's whole title is that role, from any sender and in any stage.", source=source)
    registry.register(
        "mail.act", action_act, inputs=["owner"], outputs=["needs_you", "moved", "added", "asked"],
        description="Carries each message out: an application confirmation moves its role to Applied, a rejection to "
                    "Rejected, an interview request to Active Discussion (and adds the interview), an offer tells "
                    "the owner, a recruiter's posting link goes through the add-a-job path. Each move writes a line "
                    "to the role's history.", source=source)
    registry.register(
        "mail.tell", action_tell, inputs=["owner"], outputs=["report", "rules"],
        description="Writes the run's report: what needs the owner first, then the roles moved and added and the mail "
                    "waiting for a call.", source=source)


_register()


# --- running it (the driver; the mission starts it) -------------------------------------------------------------------


def _subject(owner: str) -> str:
    return mail_haiku.subject_of(owner)


async def end_unfinished(session: AsyncSession, owner: str, why: str) -> int:
    """Close the process of a read that never ended (the app restarted in it). Returns how many were closed."""
    open_ones = (await session.scalars(select(ProcInstance.id).where(
        ProcInstance.process_key == process.READ_MAIL, ProcInstance.subject == _subject(owner),
        ProcInstance.status.in_((RUNNING, WAITING))))).all()
    for instance_id in open_ones:
        await stuck.cancel_instance(session, instance_id, why, "the read of the mail")
    await session.flush()
    return len(open_ones)


async def _run_step(engine: Engine, instance_id: uuid.UUID) -> str:
    """Do the step the process waits at, in a session of its own, and commit it with the move to the next. `ran`;
    `waits` when it is at the mail reader's step (nobody here runs it); `ended` when the process is over."""
    seen: list[str] = []  # the step the process waits at, once known, for the failure's record

    async def attempt() -> str:
        async with db.session_factory()() as session:
            # the look at the process, and the instance the step is given, are read on a reader: the turn is taken for
            # what the step writes (a step that reads takes it for its own writes, `match_rows`)
            async with off_turn.reading(session) as reader:
                where = await engine.where_is(reader, instance_id)
                if where["status"] not in (RUNNING, WAITING):
                    return "ended"
                waits = [w for w in where["waiting_for"] if w["kind"] == "deferred"]
                if not waits:
                    return "waits"
                seen[:] = [waits[0]["step"]]
                step = seen[0]
                action = engine.registry.get(waits[0]["payload"]["action"])
                instance = await reader.get(ProcInstance, instance_id)
            if action is None or instance is None:
                raise RuntimeError(f"the mail read's step '{step}' has no action to run")
            try:
                async with checkpoint.saving_as_it_goes(session):
                    result = await action.fn(session, instance, copy.deepcopy(instance.data or {}))
            except ActionError as error:
                await session.rollback()
                await engine.complete(session, instance_id, step, error=error.code, error_message=error.message)
            else:
                await engine.complete(session, instance_id, step, result)
            await session.commit()
            return "ran"

    try:
        return await busy.retrying("the mail read's step", attempt)  # a busy database is waited out (PRD 28.17)
    except Exception as exc:
        if seen:
            try:
                async with db.session_factory()() as session:
                    await engine.complete(session, instance_id, seen[0], error="step_failed",
                                          error_message=f"{type(exc).__name__}: {exc}"[:300])
                    await session.commit()
            except Exception:
                log.exception("couldn't mark the mail read failed")
        raise


#: The owners whose last poll that failed was written on its run with its sentence, and so is not written as a first
#: failure again until a poll gets through (the engine's own memory: after a restart the first failure is written
#: again). Set only after that write succeeded, so a busy database leaves it to the next poll.
_failing: set[str] = set()
#: How many polls in a row were not clean (`Found.partial`), by owner.
_partial_streak: dict[str, int] = {}
PARTIAL_NOTE = "Part of the mailbox could not be read: it is read again next time."
#: A streak of this many polls that were not clean is said once in the log.
PARTIAL_LOGGED_AT = 3
NO_NEW_MAIL = "No mail needed anything."
#: The end of a run whose poll failed again after a failure that was already written (the first one says why).
STILL_FAILING = "The mail still couldn't be read: the last failed read says why."


async def _end_quiet(entry_id: uuid.UUID | None, outcome: str, summary: str, started: dict | None = None) -> bool:
    """End a poll's run with one small update, as well as it can: a database that is busy is logged and the run is left
    to the sweep of stuck runs, never raised (nothing was found that this write protects). True when it was written."""
    if entry_id is None:
        return True
    try:
        async with db.session_factory()() as session:
            entry = await session.get(MissionRun, entry_id)
            if entry is not None and entry.outcome == "running":
                if started:
                    entry.started = {**(entry.started or {}), **started}
                record.end(entry, outcome, summary)
                await session.commit()
        return True
    except Exception as exc:
        log.warning("the mail poll's end was not written (%s): the sweep of stuck runs closes it", type(exc).__name__)
        return False


def _note_clean(owner: str, polled: Poll) -> None:
    """The poll got through: a failure after it is a first failure again, and a streak of polls that were not clean is
    counted (one line in the log when it reaches `PARTIAL_LOGGED_AT`)."""
    _failing.discard(owner)
    if not polled.partial:
        _partial_streak.pop(owner, None)
        return
    _partial_streak[owner] = streak = _partial_streak.get(owner, 0) + 1
    if streak == PARTIAL_LOGGED_AT:
        log.warning("mail poll partial: %s polls in a row did not read all the mailbox", streak)


async def _left_over(owner: str) -> bool:
    """Whether rows of an earlier read are still to be carried out: a read whose step raised leaves its rows read, or
    classed with no outcome, and rows waiting for the mail reader when no read is open to take its answers. A poll that
    finds no new mail still starts the process for them (their mail is never read again: its keys are handled)."""
    async with db.read_session_factory()() as reader:
        carried = await reader.scalar(select(MailMessage.id).where(
            MailMessage.owner == owner,
            or_(MailMessage.state == "read",
                and_(MailMessage.state == "classed", MailMessage.outcome.is_(None)))).limit(1))
        if carried is not None:
            return True
        waiting = await reader.scalar(select(MailMessage.id).where(
            MailMessage.owner == owner, MailMessage.state == "waiting").limit(1))
        if waiting is None:
            return False
        open_one = await reader.scalar(select(ProcInstance.id).where(
            ProcInstance.process_key == process.READ_MAIL, ProcInstance.subject == _subject(owner),
            ProcInstance.status.in_((RUNNING, WAITING))).limit(1))
        return open_one is None


async def _login_refused(owner: str) -> None:
    """The provider refused the login: the mission pauses and the owner is told once (docs/PRD.md 14.8). A database that
    is busy is logged and left: the next refused poll tries again."""
    from app.jobsearch.missions.kinds import read_mail  # the kind imports this module

    try:
        async with db.session_factory()() as session:
            await read_mail.login_refused(session, owner)
            await session.commit()
    except Exception as exc:
        log.warning("the refused login was not written (%s): the next poll says it again", type(exc).__name__)


async def _login_works(owner: str) -> None:
    """A poll signed in: a refusal still standing (its notice, or the app's own pause for it) is cleared as a working
    check clears it. Asked on a reader first, so a normal run takes no writer's turn; a busy database is logged and left
    for the next poll."""
    from app.jobsearch.missions.kinds import read_mail  # the kind imports this module

    try:
        async with db.read_session_factory()() as reader:
            if not await read_mail.refusal_stands(reader, owner):
                return
        async with db.session_factory()() as session:
            await read_mail.login_works(session, owner)
            await session.commit()
    except Exception as exc:
        log.warning("the working login was not written (%s): the next poll says it again", type(exc).__name__)


async def drive(owner: str, since: date, entry_id: uuid.UUID | None = None) -> uuid.UUID | None:
    """One poll of the mailbox, and the process that handles what it brought. The mailbox is looked at first, in memory,
    with no transaction held (`poll`). Nothing new that is worth reading, or a mailbox that cannot be read, writes only
    the end of the run (its row was written when it began) and returns None: no process, no step rows. New mail is
    written in one short transaction, its rows and the process together, and the steps run until the process waits for
    the mail reader or ends. Returns the process's id (docs/PRD.md 14.3)."""
    polled = await poll(owner, since)
    if polled.failure is not None:
        log.warning("mail poll failed: %s", polled.kind)  # the kind alone: never the server's words or an address
        if polled.kind == LOGIN_REFUSED:
            await _login_refused(owner)
        if owner in _failing:  # a later failure of a streak: its line is logged, and the run only ends,
            await _end_quiet(entry_id, "failed", STILL_FAILING)  # as failed: a dead login must not look healthy
        elif await _end_quiet(entry_id, "failed", f"The mail couldn't be read: {polled.failure}"[:500]):
            _failing.add(owner)
        return None
    await _login_works(owner)
    _note_clean(owner, polled)
    retry = {"retry_from": since.isoformat()} if polled.partial else None
    if not polled.found and not await _left_over(owner):
        await _end_quiet(entry_id, "done", PARTIAL_NOTE if polled.partial else NO_NEW_MAIL, retry)
        return None
    engine = process.stepped_engine()
    async with db.session_factory()() as session:
        await end_unfinished(session, owner, "a later read of the mail began")
        for seen in polled.found:
            assert polled.who is not None
            session.add(_row(owner, seen, polled.who))
        instance = await engine.start(
            session, process.READ_MAIL,
            {"owner": owner, "since": since.isoformat(), "polled": len(polled.found), "partial": polled.partial},
            subject=_subject(owner))
        if entry_id is not None:
            run = await session.get(MissionRun, entry_id)
            if run is not None:
                run.started = {**(run.started or {}), "instance": str(instance.id), "instances": [str(instance.id)],
                               **(retry or {})}
        await session.commit()
        instance_id = instance.id
    while await _run_step(engine, instance_id) == "ran":
        pass
    return instance_id


def failure_words(error: str | None) -> str:
    """What a failed process says, in the owner's words: the step's own sentence, never the machinery around it."""
    found = re.search(r"raised \w+: (.*)$", error or "")
    return (found.group(1) if found else (error or "it stopped")).strip()[:400]


async def settle_run(session: AsyncSession, entry: MissionRun) -> bool:
    """End a mail run whose process is over (the mission's refresh calls it). True when ended."""
    started = dict(entry.started or {})
    if not started.get("instance"):
        return False
    instance = await session.get(ProcInstance, uuid.UUID(started["instance"]))
    if instance is None:
        record.end(entry, "failed", "The read of the mail was lost: its process is gone.")
        return True
    data = dict(instance.data or {})
    if instance.status == COMPLETED:
        report = str((data.get("told") or {}).get("report") or "No mail needed anything.")
        entry.started = {**started, "waiting": False,
                         **({"retry_from": started["retry_from"]} if started.get("retry_from") else {})}
        record.end(entry, "done", report)
        return True
    if instance.status not in (RUNNING, WAITING):
        record.end(entry, "failed", f"The mail couldn't be read: {failure_words(instance.error)}")
        return True
    return False


async def give_up_waiting(session: AsyncSession, entry: MissionRun, now: datetime, *, force: bool = False) -> bool:
    """The mail reader had `MODEL_WAIT` and did not finish: drop what it had not read (read again next time, the next
    window reaches back to it) and mark the run, so that `tend` lets the process go on with what is settled. Database
    work only (the schedule pass calls it inside a savepoint). True when it did. `force` gives up before `MODEL_WAIT`
    (`wind_down`: the run's block ended, or a restart cut it)."""
    began = aware(entry.started_at)
    started = dict(entry.started or {})
    if not started.get("instance") or started.get("gave_up") or began is None or (
            not force and now - began < MODEL_WAIT):
        return False
    oldest = await session.scalar(select(func.min(MailMessage.day)).where(
        MailMessage.owner == entry.owner, MailMessage.state == "waiting"))
    dropped = await mail_haiku.drop_waiting(session, entry.owner)
    earlier = _day(started.get("retry_from"))  # a partial read's own reach-back is kept when it is the earlier
    reach = min((d for d in (oldest if dropped else None, earlier) if d is not None), default=None)
    entry.started = {**started, "gave_up": True, **({"retry_from": reach.isoformat()} if reach is not None else {})}
    return True


#: How long a run whose block ended waits for an answer a reader is writing (a batch it took within `CLAIM_LEASE`)
#: before the run gives up on the rest.
ANSWER_GRACE = timedelta(minutes=20)


async def wind_down(session: AsyncSession, entry: MissionRun, now: datetime, *, restarted: bool = False) -> bool:
    """End a mail run that must not go on: its block of ticked hours is over, search activity is paused, or the app
    restarted and cut it (docs/PRD.md 14.10, found 2026-12-05). The messages the reader had not answered are dropped
    the way `give_up_waiting` drops them, with `retry_from` set, so the next read reaches back to the oldest of them
    and no mail is skipped; the process then goes on from its step with what is settled and the run closes as done
    (`_close`). A reader that holds a fresh batch is let answer for `ANSWER_GRACE` first (never after a restart: its
    session went with it). A run cut in a step of code is taken up again (`resume_if_cut`) and wound down at its
    reader's step. A run that never made its process is failed: nothing was read that a later window would skip.
    True when the run was dealt with (it may still be closing)."""
    if entry.outcome != "running":
        return False
    started = dict(entry.started or {})
    if not started.get("instance"):
        if _tasks and not restarted:
            return True
        await end_unfinished(session, entry.owner, "the read of the mail was wound down before it began its process")
        record.end(entry, "failed", "The read of the mail was cut short before it read anything; the next read "
                   "starts from the same day.")
        return True
    if not started.get("gave_up"):
        where = await process.stepped_engine().where_is(session, uuid.UUID(started["instance"]))
        if where["status"] not in (RUNNING, WAITING):
            return False  # over: the mission's refresh settles it
        if where.get("step") != process.MAIL_STEP:
            await resume_if_cut(session, entry)
            return True
        if not restarted:
            asked = _day_time(started.get("stop_asked"))
            if asked is None:
                asked = now
                entry.started = {**started, "stop_asked": now.isoformat()}
            if now - asked < ANSWER_GRACE and await mail_haiku.answering(session, entry.owner, now):
                return True
        await give_up_waiting(session, entry, now, force=True)
    if not _tasks:
        record.after_commit(session, lambda: start_close_in_background(entry.id, entry.owner))
    return True


def _day_time(raw: object) -> datetime | None:
    try:
        return aware(datetime.fromisoformat(str(raw))) if raw else None
    except ValueError:
        return None


async def tend(session: AsyncSession, entry: MissionRun) -> bool:
    """What a read still going needs from the schedule pass: the reader's step ended without it (`give_up_waiting`) goes
    on in the background; a run whose steps of code were cut short by a restart is taken up again. True when something
    was started."""
    started = entry.started or {}
    if _tasks or not started.get("instance"):
        return False
    if started.get("gave_up"):
        start_close_in_background(entry.id, entry.owner)
        return True
    return await resume_if_cut(session, entry)


@db.background_work
async def _close(entry_id: uuid.UUID, owner: str) -> None:
    """The background task after the reader's time ran out: the process goes on from its step with what is settled, then
    the run is closed if the process is over."""
    try:
        async with db.session_factory()() as session:
            await mail_haiku.end_step(session, owner, False)
            await session.commit()
    except Exception as exc:
        log.exception("going on without the mail reader failed")
        async with db.session_factory()() as session:
            entry = await session.get(MissionRun, entry_id)
            if entry is not None and entry.outcome == "running":
                record.end(entry, "failed", f"The mail couldn't be read: {exc}"[:500])
                await session.commit()
        return
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, entry_id)
        if entry is not None and entry.outcome == "running":
            await settle_run(session, entry)
            await session.commit()


def _spawn_close(key: tuple[uuid.UUID, str]) -> None:
    """What `engine_calls.start("mail_close", (entry_id, owner))` runs where the local door is installed: the task,
    kept in `_tasks`."""
    entry_id, owner = key
    task = asyncio.get_running_loop().create_task(_close(entry_id, owner))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


engine_calls.register("mail_close", _spawn_close)


def start_close_in_background(entry_id: uuid.UUID, owner: str) -> None:
    engine_calls.start("mail_close", (entry_id, owner))


async def resume_if_cut(session: AsyncSession, entry: MissionRun) -> bool:
    """A read whose steps of code were cut short (the app restarted): the process waits at one of them and nothing
    here is running it, so it is taken up again where it stopped. True when it was."""
    started = entry.started or {}
    if _tasks or not started.get("instance"):
        return False
    engine = process.stepped_engine()
    where = await engine.where_is(session, uuid.UUID(started["instance"]))
    if where["status"] not in (RUNNING, WAITING) or not any(w["kind"] == "deferred" for w in where["waiting_for"]):
        return False
    start_in_background(entry.id, entry.owner, _day(started.get("since")) or owner_today(), resume=True)
    return True


@db.background_work
async def _finish(entry_id: uuid.UUID, owner: str, since: date, resume: bool = False) -> None:
    """The background task: run the process as far as it goes, then close the run if it is over (else the mail reader's
    answer ends it, and the mission's refresh closes the run)."""
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, entry_id)
    if entry is None or entry.outcome != "running":
        return
    try:
        if resume:
            engine = process.stepped_engine()
            while await _run_step(engine, uuid.UUID((entry.started or {})["instance"])) == "ran":
                pass
        else:
            await drive(owner, since, entry_id)
    except Exception as exc:  # the run must end with a reason, whatever went wrong
        log.exception("reading the mail failed")
        async with db.session_factory()() as session:
            entry = await session.get(MissionRun, entry_id)
            if entry is not None and entry.outcome == "running":
                record.end(entry, "failed", f"The mail couldn't be read: {exc}"[:500])
                await session.commit()
        return
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, entry_id)
        if entry is not None and entry.outcome == "running":
            await settle_run(session, entry)
            await session.commit()


def _spawn_read(key: tuple[uuid.UUID, str, date, bool]) -> None:
    """What `engine_calls.start("mail_read", (entry_id, owner, since, resume))` runs where the local door is installed:
    the task, kept in `_tasks`."""
    entry_id, owner, since, resume = key
    task = asyncio.get_running_loop().create_task(_finish(entry_id, owner, since, resume))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


engine_calls.register("mail_read", _spawn_read)


def start_in_background(entry_id: uuid.UUID, owner: str, since: date, resume: bool = False) -> None:
    engine_calls.start("mail_read", (entry_id, owner, since, resume))


async def stop_all() -> None:
    """At shutdown: cancel the reads in flight (their runs are closed by the refresh after the restart)."""
    import contextlib

    for task in list(_tasks):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
