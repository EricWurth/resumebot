"""Read the mail: the owner's mailbox read read-only for the mail a job search produces (docs/PRD.md path 14,
`mail/sync.py`). The reading and the moving are code, so peak hours never hold it; only its small model's step waits for
the window. Paused until a mailbox is connected, then daily; no mailbox gives a skipped run, not a failed one.

The read runs in the background as its playbook and writes its own outcome on the run when it ends, or when the mail
reader has answered (`settle`). A reader that had its time (`tend`) is given up on and the process goes on without it; a
run whose steps of code a restart cut short is taken up again."""

from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.inbox import service as inbox
from app.jobsearch import process
from app.jobsearch.actors import BY_APP
from app.jobsearch.mail import login as mail_login
from app.jobsearch.mail import sync as mail_sync
from app.jobsearch.missions import core
from app.jobsearch.missions.kinds.base import Kind, Seed, Start
from app.jobsearch.missions.record import READ_MAIL, Woken
from app.jobsearch.models import Mission, MissionChange, MissionRun
from app.jobsearch.work.session_kinds import RESEARCHER
from app.models.work import Notification
from app.timeutil import owner_today, utc_now


class ReadMail(Kind):
    key = READ_MAIL
    name = "Read the mail"
    activity = "mail-reading"
    agent = "analyst"
    group = RESEARCHER

    def first(self, last_search: datetime | None) -> Seed:
        # Paused until a mailbox is connected (`mailbox_connected`), then daily, early enough that an interview request
        # is read before the morning.
        return Seed(playbook=process.READ_MAIL, schedule={"kind": "daily", "at": "05:30"}, settings={}, state="paused")

    def done_when(self, settings: dict) -> str | None:
        return "your mailbox, read-only · the mail since the last read"

    async def start(self, session: AsyncSession, owner: str, mission: Mission, by: str) -> Start:
        """Nothing without a mailbox."""
        if await mail_login.find(session, owner) is None:
            return Start("skipped", mail_sync.NO_MAILBOX, {})
        today = owner_today()
        since = await mail_sync.window_start(session, owner, mission.id, today)
        return Start("running", "Reading the mail.",
                     {"mail": True, "since": since.isoformat(), "read_day": today.isoformat()},
                     launch=lambda run_id: mail_sync.start_in_background(run_id, owner, since))

    async def settle(self, session: AsyncSession, entry: MissionRun) -> None:
        """The read of the mail is over when its process is (`mail_sync.settle_run`)."""
        await mail_sync.settle_run(session, entry)

    async def tend(self, session: AsyncSession, owner: str, mission: Mission, entry: MissionRun, peak: bool,
                   now: datetime) -> Woken:
        """The mail reader had its time: go on without it (`mail_sync.give_up_waiting`); else the reader's step ended,
        or a restart cut the steps of code short (`mail_sync.tend`)."""
        if not await mail_sync.give_up_waiting(session, entry, now):
            await mail_sync.tend(session, entry)
        return []

    async def stop(self, session: AsyncSession, entry: MissionRun, stop: Literal["finish", "usage"],
                   note: str = "") -> bool:
        """The run's block ended, or search activity was paused: the run ends by itself (`mail_sync.wind_down`), what
        was not read is read by the next run. Mail needs no Claude, so a usage limit stops nothing."""
        if stop != "finish":
            return False
        return await mail_sync.wind_down(session, entry, utc_now())

    async def recover(self, session: AsyncSession, owner: str, now: datetime) -> int:
        """At the start: a read the restart cut short is wound down at once (`mail_sync.wind_down`), so the next
        scheduled read can start. Returns how many runs it was."""
        rows = (await session.scalars(
            select(MissionRun).join(Mission, Mission.id == MissionRun.mission_id)
            .where(MissionRun.owner == owner, Mission.key == READ_MAIL, MissionRun.outcome == "running"))).all()
        for entry in rows:
            await mail_sync.wind_down(session, entry, now, restarted=True)
        await session.flush()
        return len(rows)


#: Why the app pauses Read the mail when there is no mailbox; `mailbox_connected` resumes only a pause with this reason.
NO_MAILBOX_WHY = "the mailbox was disconnected"


async def mailbox_connected(session: AsyncSession, owner: str) -> None:
    """A mailbox was connected: Read the mail goes on when its newest change is the app's own pause for "no mailbox"
    (the mission made paused on a fresh install, or `mailbox_removed`'s pause); a mission the owner paused stays paused
    (docs/spec/backlog/p14-mail-reader.md, rule 13). It counts from now, so it does not run at once."""
    await login_works(session, owner)
    mission = await session.scalar(select(Mission).where(Mission.owner == owner, Mission.key == READ_MAIL))
    if mission is None or mission.state == "on" or mission.paused_until is not None:
        return
    newest = (await session.execute(
        select(MissionChange.by, MissionChange.what, MissionChange.why)
        .where(MissionChange.mission_id == mission.id).order_by(MissionChange.at.desc()).limit(1))).first()
    if newest is None or newest.by != BY_APP:
        return
    if newest.why in (NO_MAILBOX_WHY, REFUSED_WHY) or newest.what.startswith("Made it, paused"):
        await core.resume(session, mission, by=BY_APP, why="a mailbox was connected")


#: Why the app pauses Read the mail when the provider refuses the login (docs/PRD.md 14.8); a working login resumes only
#: a pause with this reason, so a mission the owner paused stays paused.
REFUSED_WHY = "the mailbox refused the login"
REFUSED_KIND = "mail_login_refused"


async def login_refused(session: AsyncSession, owner: str) -> None:
    """The provider refused the login (not an unreachable, dropped or timed-out read): pause Read the mail with that
    reason and tell the owner once, in the Inbox, where to fix it. A mission already paused, by the owner or by an
    earlier refusal, is left as it is and tells nothing more: one notice per outage, closed by `login_works`. A run the
    owner starts by hand still tries. Nothing of the login is in the words."""
    mission = await session.scalar(select(Mission).where(Mission.owner == owner, Mission.key == READ_MAIL))
    if mission is None or mission.state != "on":
        return
    await core.pause(session, mission, by=BY_APP, why=REFUSED_WHY)
    await inbox.notify(
        session, owner, key=f"{REFUSED_KIND}:{utc_now().isoformat()}", kind=REFUSED_KIND, level="attention",
        title="Your mailbox refused the login",
        body="The mail provider didn't accept the saved login, so reading the mail is paused. Check the address and "
             "the app password under Agent Settings, Your mailbox; it starts again once the login works.")


async def _paused_for_the_refusal(session: AsyncSession, owner: str) -> Mission | None:
    """Read the mail, when its newest change is the app's own pause for a refused login."""
    mission = await session.scalar(select(Mission).where(Mission.owner == owner, Mission.key == READ_MAIL))
    if mission is None or mission.state == "on" or mission.paused_until is not None:
        return None
    newest = (await session.execute(
        select(MissionChange.by, MissionChange.why).where(MissionChange.mission_id == mission.id)
        .order_by(MissionChange.at.desc()).limit(1))).first()
    return mission if newest is not None and newest.by == BY_APP and newest.why == REFUSED_WHY else None


async def refusal_stands(session: AsyncSession, owner: str) -> bool:
    """A refused login has something left to clear (its notice, or the pause), asked on a reader: a check of a login
    that was never refused writes nothing and takes no writer's turn."""
    note = await session.scalar(select(Notification.id).where(
        Notification.owner == owner, Notification.kind == REFUSED_KIND, Notification.read_at.is_(None)).limit(1))
    return note is not None or await _paused_for_the_refusal(session, owner) is not None


async def login_works(session: AsyncSession, owner: str) -> None:
    """A login that works (checked again or connected again): the notice about the refusal is closed (read), and Read
    the mail goes on when its newest change is the app's own pause for the refusal."""
    now = utc_now()
    for note in (await session.scalars(select(Notification).where(
            Notification.owner == owner, Notification.kind == REFUSED_KIND, Notification.read_at.is_(None)))).all():
        note.read_at = now
    mission = await _paused_for_the_refusal(session, owner)
    if mission is not None:
        await core.resume(session, mission, by=BY_APP, why="the mailbox login works again")
    await session.flush()


async def mailbox_removed(session: AsyncSession, owner: str) -> None:
    """The mailbox was disconnected: with nothing to read, Read the mail is paused."""
    mission = await session.scalar(select(Mission).where(Mission.owner == owner, Mission.key == READ_MAIL))
    if mission is not None and mission.state == "on":
        await core.pause(session, mission, by=BY_APP, why=NO_MAILBOX_WHY)


KIND = ReadMail()
