"""A host's robots.txt is read once and kept (the owner, 2026-11-27: "we read it ONCE when we draw up the runbook for
the site. not every time."; docs/PRD.md 28.5).

The file is read where the host is first learned, and kept here with the date (`RobotsCopy`): for a site being learned
(an added site or one the app found), in the learning step with its terms, before its recording (`terms_read.ask`); for
a job system's board, once when the board is found or added, each board's host having a robots.txt of its own
(`learn`, called by employer research and the site test). The night then never asks. A host with no kept copy when its
first page is read is still asked once at that moment (`polite._allowed`, the fallback), and the fetcher goes by the
kept copy from then on, every night, in every process: it never asks again. The file is read again only when the site's
runbook is drawn up again (`forget`, called by `sites/skills.save_skill`). The learning read goes through the app's
fetcher like any other (its tunnel, its pace, its turn), and a scheduled one runs in its ticked hours (the caller's
window, `engine_asks.schedule_open`) while one the owner started goes at once.

Only a file (200) or the word that there is none (any 4xx but 429: a 404 or 410, and a 401 or 403 too, since RFC 9309
2.3.1.3 reads every 4xx as "no rules available") is kept. Any other answer (a 429, a 5xx, a page in place of the file,
a timeout) is a robots.txt that cannot be read: it is never kept, and for the rest of the night everything on the host
is allowed and the file is not asked again (the owner, 2026-11-28: "If we can't read it, assume we can still read their
site."; `polite._ROBOTS_UNREAD`). The next night asks again. The day's mark that it could not be read is kept in the
data too (`mark_unread`, `RobotsCopy.unread_at`), so a restart does not ask again; it ends with the search day or after
`polite.UNREAD_SECONDS`, and a later answer that is kept replaces it.

Nothing here is read or written until the host stops are loaded (a process that has no database does neither), and a
database that fails never breaks a read: the answer is held in memory for the run and asked of the site again at the
next start."""

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.fetch import traffic
from app.jobsearch.models import RobotsCopy
from app.timeutil import utc_now

log = logging.getLogger(__name__)

#: How often a save is tried when the write turn does not come in time, and the seconds waited before each next.
SAVE_TRIES = 3
SAVE_WAIT = 2.0
_pause = asyncio.sleep  # a test replaces it


def _key(host: str) -> str:
    return (host or "").strip().lower()[:300]


def left_unread(host: str, at: datetime | None = None) -> None:
    """A plain read was refused because a robots.txt that was read asks not to read the path: the day's tally (the
    `refusals` figure) adds one to `robots:left_unread` and `refuse:plain:robots`. Only the polite fetcher calls it; a
    read in the page browser never consults robots.txt, so it never lands here. Counts only, never raises."""
    try:
        from app.jobsearch.work import day_tally, hours

        day = hours.day_of(at)
        day_tally.add(day, "robots:left_unread")
        day_tally.add(day, "refuse:plain:robots")
    except Exception:
        log.debug("robots tally failed", exc_info=True)


def _on() -> bool:
    from app.jobsearch.fetch import host_stops

    return host_stops.loaded()


class _Unread:
    """What `load` answers for a host whose robots.txt could not be read today: asked once, everything allowed."""

    def __repr__(self) -> str:
        return "UNREAD"


UNREAD = _Unread()
#: When the last new search day began in this process (`new_day`): a mark made before it is over.
_FLOOR: datetime | None = None


def new_day() -> None:
    """A new search day began: the marks made before now are over (`polite.forget_down`)."""
    global _FLOOR
    _FLOOR = utc_now()


def reset() -> None:
    """Forget this process's own notes (a test's start; nothing in the app calls it)."""
    global _FLOOR
    _FLOOR = None


def _fresh_mark(at: datetime) -> bool:
    """Whether a mark made at `at` still holds: on today's search day, inside `polite.UNREAD_SECONDS`, and not made
    before the day this process was told began."""
    from app.jobsearch.fetch import polite
    from app.jobsearch.work import hours

    now = utc_now()
    if _FLOOR is not None and at < _FLOOR:
        return False
    return (now - at).total_seconds() < polite.UNREAD_SECONDS and hours.day_of(at) == hours.day_of(now)


async def load(host: str) -> "tuple[str | None, datetime] | _Unread | None":
    """The kept copy of this host's robots.txt, as (the file or None for "the site has none", when it was read);
    `UNREAD` when the file could not be read today (asked once, everything allowed); None when none is kept (or the
    data is not there to ask), and so the host is to be asked."""
    if not _on() or not (key := _key(host)):
        return None
    from app import db
    from app.settings import settings

    try:
        async with db.read_session_factory()() as session:
            row = (await session.execute(select(RobotsCopy.body, RobotsCopy.read_at, RobotsCopy.unread_at).where(
                RobotsCopy.owner == settings.owner, RobotsCopy.host == key))).first()
    except Exception:
        log.warning("fetch: could not look up the kept robots.txt of %s", key, exc_info=True)
        return None
    if row is None:
        return None
    body, read_at, unread_at = row
    if unread_at is not None:  # a mark, not a copy: it holds for the day, then the host is asked again
        return UNREAD if _fresh_mark(unread_at) else None
    return (body, read_at)


async def mark_unread(host: str, at: datetime | None = None) -> None:
    """Keep the day's mark that this host's robots.txt could not be read, in a short transaction of its own (a restart
    then does not ask again). A host that has a kept copy keeps it. A write that fails costs one more ask."""
    if not _on() or not (key := _key(host)):
        return
    from app import db
    from app.settings import settings

    when = at or utc_now()
    for attempt in range(SAVE_TRIES):
        try:
            async with db.session_factory()() as session:
                row = await session.scalar(select(RobotsCopy).where(
                    RobotsCopy.owner == settings.owner, RobotsCopy.host == key))
                if row is None:
                    session.add(RobotsCopy(id=uuid.uuid4(), owner=settings.owner, host=key, body=None, read_at=when,
                                           unread_at=when))
                elif row.unread_at is not None:
                    row.read_at, row.unread_at = when, when
                await session.commit()
            return
        except Exception as error:
            if attempt + 1 < SAVE_TRIES:
                await _pause(SAVE_WAIT * (attempt + 1))
                continue
            log.warning("fetch: could not keep the unread mark of the robots.txt of %s; it is asked again", key,
                        exc_info=error)


async def save(host: str, body: str | None, at: datetime | None = None) -> None:
    """Keep this host's robots.txt (`body` None: the site has none) with the date, in a short transaction of its own."""
    if not _on() or not (key := _key(host)):
        return
    from app import db
    from app.settings import settings

    for attempt in range(SAVE_TRIES):
        try:
            async with db.session_factory()() as session:
                row = await session.scalar(select(RobotsCopy).where(
                    RobotsCopy.owner == settings.owner, RobotsCopy.host == key))
                if row is None:
                    session.add(RobotsCopy(id=uuid.uuid4(), owner=settings.owner, host=key, body=body,
                                           read_at=at or utc_now()))
                else:
                    row.body, row.read_at, row.unread_at = body, at or utc_now(), None
                await session.commit()
            return
        except Exception as error:
            if attempt + 1 < SAVE_TRIES:  # most likely the write turn was busy: a short wait, then the same save
                await _pause(SAVE_WAIT * (attempt + 1))
                continue
            log.warning("fetch: could not keep the robots.txt of %s; it is asked again at the next start", key,
                        exc_info=error)


async def forget(session: AsyncSession, owner: str, host: str) -> None:
    """Drop the kept copy of this host's robots.txt, in the caller's transaction (flushed, never committed): its runbook
    is drawn up again, so the file is read afresh the next time the host is read. This process's own memory of it goes
    too."""
    from app.jobsearch.fetch import polite

    if not (key := _key(host)):
        return
    polite.forget_host(key)
    rows = await session.scalars(select(RobotsCopy).where(RobotsCopy.owner == owner, RobotsCopy.host == key))
    for row in rows.all():
        await session.delete(row)
    await session.flush()


def page_only(host: str) -> bool:
    """Whether this host's job system is read only in the page browser (its reader's `page_only` attribute): nothing
    plain is sent to it, so its robots.txt is not read either (the owner, 2026-11-30: "I only want robots.txt to be read
    if we are using the API.")."""
    from app.jobsearch import adapters
    from app.sites import registry

    runbook = registry.for_host(host)
    if runbook is None or runbook.kind != "job_system":
        return False
    return bool(getattr(adapters.ADAPTERS.get(runbook.key), "page_only", False))


def _host_of(address: str) -> str:
    from urllib.parse import urlsplit

    text = (address or "").strip()
    try:
        return _key(urlsplit(text if "//" in text else f"//{text}").hostname or "")
    except ValueError:
        return ""


async def learn(addresses: "list[str | None]", fetch: object = None) -> int:
    """Read and keep the robots.txt of each host these addresses are on, once, where the host is first learned (a site
    being learned, a board just found or added). A host already kept is never asked. The read is the fetcher's own
    (`Fetcher.allows`: its tunnel, pace and turn rules), and a file that cannot be read is kept for nothing (everything
    is allowed tonight, as in `polite._allowed`). Never raises: a read that fails leaves the host to the fallback at its
    first page. A host whose job system is read only in the page browser (`page_only`) is never asked: no plain request
    goes to it, and a page browser read consults no robots.txt (the owner, 2026-11-30: "I only want robots.txt to be
    read if we are using the API. IF we are using the browser we are just automating a user driven workflow ... We are
    job hunting."). Returns how many hosts were asked. The caller holds no transaction (`db.release_if_free`)."""
    from app.jobsearch.fetch import polite

    hosts = {h: a for a in addresses if a and (h := _host_of(a))}
    todo = [h for h in hosts if not page_only(h) and await load(h) is None]
    if not todo:
        return 0
    own = fetch is None
    reader: Any = fetch or polite.make()
    asked = 0
    try:
        for host in todo:
            try:
                await reader.allows(f"https://{host}/")
                asked += 1
            except Exception as exc:
                traffic.say("robots", host=host, result="learn_failed", why=type(exc).__name__)
    finally:
        if own:
            await reader.close()
    traffic.say("robots.learn", asked=asked, hosts=len(todo))
    return asked
