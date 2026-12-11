"""A job system whose read route robots.txt refuses (the owner, 2026-11-19: "A job system whose own read route
robots.txt refuses is not shown or used as readable, the Where to look row says what really happened, and a live
posting is never closed as noise because the reader's own route was refused").

A read of a board through a job system's reader that robots.txt refuses (`polite.RobotsRefused`, the page's answer for
the host: "robots.txt on <host> asks not to read <path>") is the site saying no to the route the reader uses, and the
same for every board on that system, so it is kept on the host's record (`BrowserDomain.page_read` = `robots`, with
when) and the system is not read by that route: it is not assigned new boards, the night does not read its boards,
and Where
to look says why (`WHY`). A system whose runbook says so from the start (`flags.posting_only` with its `why_not`) is the
same thing, known before any read.

The record holds for `HOLDS`, then the system is tried again once (a robots.txt may change; the first board read after
it either reads, which clears the record, or is refused, which records it again). Nothing here names a system: the
system of a host is the runbook's, by the host of the address it reads (`read`)."""

import re
from datetime import datetime, timedelta
from functools import partial
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import BrowserDomain
from app.sites import feed_read, registry
from app.timeutil import aware, utc_now

#: What `BrowserDomain.page_read` holds for a host whose robots.txt refused the route a reader reads.
ROBOTS = "robots"
#: How long a recorded refusal stands before the system is tried again.
HOLDS = timedelta(days=30)
#: What Where to look says of a system that robots.txt keeps the app from reading.
WHY = "robots.txt on its read address asks automated readers not to"

_NOTE = re.compile(r"robots\.txt on (\S+) asks not to read ")


def host_of(note: str | None) -> str | None:
    """The host a read's refusal names ("robots.txt on <host> asks not to read <path>"), or None for any other note."""
    found = _NOTE.search(note or "")
    return found.group(1).lower() if found else None


def _read_host(runbook) -> re.Pattern[str] | None:
    """The hosts a job system's list is read at, from the runbook's read address: a `{...}` in the host stands for any
    one name. None for a runbook with no plain feed to read."""
    read = feed_read.of(runbook)
    host = urlsplit(read.url).hostname if read is not None else None
    if not host:
        return None
    parts = re.split(r"\{[^}]*\}", host)
    return re.compile(r"[^.]+".join(re.escape(p) for p in parts) + r"\Z", re.I)


def per_tenant(key: str) -> bool:
    """Whether this job system is read on each board's own host (its read address names a `{...}` in the host): a
    robots.txt refusal at one such host says nothing of the others (the owner, 2026-12-07)."""
    for runbook in registry.current().runbooks:
        if runbook.key == key and runbook.kind == "job_system":
            read = feed_read.of(runbook)
            return read is not None and "{" in (urlsplit(read.url).hostname or "")
    return False


def _part(parts: dict, found: re.Match[str]) -> str:
    return parts[found.group(1)]


def read_host(key: str, board: dict | None) -> str | None:
    """The host a per-tenant job system's list is read at for one board (the runbook's read host with the board's own
    parts put in), or None when the system has no such host or the board lacks a part it names."""
    for runbook in registry.current().runbooks:
        if runbook.key == key and runbook.kind == "job_system":
            read = feed_read.of(runbook)
            host = urlsplit(read.url).hostname if read is not None else None
            if not host or "{" not in host:
                return None
            parts = board or {}
            if any(not isinstance(parts.get(n), str) or not parts[n] for n in re.findall(r"\{([^}]*)\}", host)):
                return None
            return re.sub(r"\{([^}]*)\}", partial(_part, parts), host).lower()
    return None


def system_of(host: str) -> str | None:
    """The job system whose list is read at this host, or None."""
    for runbook in registry.current().runbooks:
        if runbook.kind == "job_system" and (pattern := _read_host(runbook)) is not None and pattern.match(host):
            return runbook.key
    return None


async def record(session: AsyncSession, owner: str, note: str | None, now: datetime) -> str | None:
    """Keep the refusal a failed read's note says, on its host's record; returns the host. Nothing for any other note.
    The caller commits."""
    from app.jobsearch.browser import pace

    host = host_of(note)
    if host is not None and system_of(host) is not None:
        await pace.note_page_read(session, owner, host, ROBOTS, now)
        return host
    return None


async def _rows(session: AsyncSession, owner: str) -> list[BrowserDomain]:
    return list((await session.scalars(select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.page_read == ROBOTS))).all())


def flagged() -> set[str]:
    """The job systems whose runbook says from the start that robots.txt refuses their read route (`flags.posting_only`
    on a plain feed): known before any read. A runbook with `flags.feed_then_page` is not one: its list is not asked
    (`posting_only`) but its feed is read for its postings, and nothing says robots.txt refuses it."""
    return {r.key for r in registry.current().runbooks
            if r.kind == "job_system" and r.flags.posting_only and not r.flags.feed_then_page
            and feed_read.of(r) is not None}


async def held(session: AsyncSession, owner: str, now: datetime | None = None) -> set[str]:
    """Every job system whose own read route robots.txt refuses: the runbooks' (`flagged`) and the recorded
    (`systems`)."""
    return flagged() | await systems(session, owner, now)


async def systems(session: AsyncSession, owner: str, now: datetime | None = None) -> set[str]:
    """The job systems whose read route robots.txt is recorded as refusing, within `HOLDS`."""
    now = now or utc_now()
    held = set()
    for row in await _rows(session, owner):
        seen = aware(row.page_read_at) if row.page_read_at else None
        key = system_of(row.domain)
        if seen is not None and now - seen < HOLDS and key is not None and not per_tenant(key):
            held.add(key)
    return held


async def hosts(session: AsyncSession, owner: str, now: datetime | None = None) -> set[str]:
    """The board hosts of per-tenant job systems whose robots.txt is recorded as refusing the read route, within
    `HOLDS`: each holds that host alone, never its system (the owner, 2026-12-07)."""
    now = now or utc_now()
    return {row.domain for row in await _rows(session, owner)
            if (seen := aware(row.page_read_at) if row.page_read_at else None) is not None and now - seen < HOLDS
            and (key := system_of(row.domain)) is not None and per_tenant(key)}


__all__ = ["HOLDS", "ROBOTS", "WHY", "flagged", "held", "host_of", "hosts", "per_tenant", "read_host", "record",
           "system_of", "systems"]
