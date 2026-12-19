"""Which hosts sit behind Cloudflare (docs/PRD.md 30; the owner, 2026-11-24: "yes, record it", then
"ok. Then yes" to recording only, not to grouping reads by it).

A host behind Cloudflare says so in every answer: a `cf-ray` header, or `server: cloudflare`. The app already gets those
headers on its normal reads (the polite fetcher's replies and the page browser's main-document responses), so the mark
costs no request. A host marked is a row (`CloudflareHost`: the host and when it was last seen so); Where to look says
"Behind Cloudflare" on the site's row. Nothing here changes a pace, an order or a stop.

A mark is held in memory with the time it was seen and written with the others in one short transaction of its own, at
most once a minute in this process (the first at once); a host written is left alone for an hour. It does nothing until
the host stops are loaded and never breaks a read. A write that fails (the write turn busy) keeps its marks and is tried
again at the next minute, without an error in the log."""

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import CloudflareHost
from app.timeutil import utc_now

log = logging.getLogger(__name__)

#: How long a host's mark is left alone before an answer from it writes "seen" again.
REFRESH = timedelta(hours=1)
#: When each host was last written in this process: `{host: when}`.
_written: dict[str, datetime] = {}
#: How often marks are written: at most one write in this interval.
FLUSH_EVERY = timedelta(minutes=1)
#: Marks not yet written: `{host: when it was last seen}`.
_pending: dict[str, datetime] = {}
#: When a write was last tried in this process (a failed try counts).
_tried: datetime | None = None


def behind(headers: Mapping[str, str] | None) -> bool:
    """Whether an answer's headers say the host is behind Cloudflare: `cf-ray` is present, or `server` is `cloudflare`
    (any case). Headers of any mapping kind (httpx's, a dict from the browser); anything else is no."""
    try:
        got = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    except (TypeError, ValueError):
        return False
    return bool(got.get("cf-ray", "").strip()) or got.get("server", "").strip().lower() == "cloudflare"


def _host(host: str | None) -> str:
    return (host or "").strip().lower().rstrip(".").removeprefix("www.")[:300]


def reset() -> None:
    global _tried
    _written.clear()
    _pending.clear()
    _tried = None


async def mark_all(session: AsyncSession, owner: str, seen_at: Mapping[str, datetime]) -> None:
    """Every host in `seen_at` marked with its own time, in the caller's transaction (flushed, never committed)."""
    if not seen_at:
        return
    rows = await session.scalars(select(CloudflareHost).where(CloudflareHost.owner == owner,
                                                              CloudflareHost.host.in_(list(seen_at))))
    have = {row.host: row for row in rows}
    for host, at in seen_at.items():
        if (row := have.get(host)) is None:
            session.add(CloudflareHost(id=uuid.uuid4(), owner=owner, host=host, last_seen_at=at))
        elif at > row.last_seen_at:
            row.last_seen_at = at
    await session.flush()


async def _flush(now: datetime) -> None:
    """Write the marks held, once, if a minute has passed since the last try; a failure keeps them for the next try."""
    global _tried
    if not _pending or (_tried is not None and now - _tried < FLUSH_EVERY):
        return
    from app import db
    from app.errors import Busy
    from app.jobsearch.fetch import host_stops
    from app.settings import settings

    if not host_stops.loaded():
        return
    _tried = now
    batch = dict(_pending)
    try:
        async with db.session_factory()() as session:
            await mark_all(session, settings.owner, batch)
            await session.commit()
    except Busy:
        log.info("fetch: the write turn was busy, so %d Cloudflare marks wait for the next minute", len(batch))
        return
    except Exception:
        log.warning("fetch: could not record %d Cloudflare marks; will try again", len(batch), exc_info=True)
        return
    for host, at in batch.items():
        _written[host] = at
        if _pending.get(host) == at:
            del _pending[host]


async def record(host: str | None, headers: Mapping[str, str] | None, now: datetime | None = None) -> None:
    """Hold the host's mark when the answer's headers say it is behind Cloudflare, with the time it was seen, and write
    the marks held if a minute has passed; nothing otherwise. No request is made: the headers are those of an answer
    already read."""
    key = _host(host)
    if not key or not behind(headers):
        return
    at = now or utc_now()
    if (last := _written.get(key)) is None or at - last >= REFRESH:
        _pending[key] = at
    await _flush(at)


async def seen(session: AsyncSession, owner: str) -> dict[str, datetime]:
    """Every host marked, with when it was last seen behind Cloudflare: `{host: when}`."""
    rows = await session.execute(select(CloudflareHost.host, CloudflareHost.last_seen_at).where(
        CloudflareHost.owner == owner))
    return {host: at for host, at in rows.all()}
