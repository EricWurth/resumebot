"""The record of bot checks (docs/PRD.md 28.x; the owner, 2026-11-20: "We should track how often that is happening on
sites, as part of failure tracking.").

A bot check is a challenge, CAPTCHA or Cloudflare-style page a host showed the app in place of its page. Every one is a
row (`BotCheck`): the host, when, and which way the app was reading: `CODE` (the app's code reading a page), `RECIPE`
(a recipe replayed or recorded), `SESSION` (an agent's browser session) or `BOARD` (the board's own browser). The rows
change nothing about how a check is handled: it is still a refusal, with the two-refusal rule (`host_stops`). Where to
look counts a site's hosts' rows of the last `WINDOW_DAYS` (`counts`).

A write is made in the transaction of the stop it goes with (`add`), or, where nothing holds a session (the fetcher, a
recipe's run), in a short one of its own (`record`), which does nothing until the stops are loaded and never breaks a
read."""

import logging
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import BotCheck
from app.timeutil import utc_now

log = logging.getLogger(__name__)

CODE, RECIPE, SESSION, BOARD = "code", "recipe", "session", "board_browser"
VIA = (CODE, RECIPE, SESSION, BOARD)
#: Names a caller may use for the way it read, mapped to the kind stored. The page browser (Camoufox) is the app's
#: code reading a page, so a check it sees is a `CODE` one (found when a bot check seen there raised and was never
#: recorded, 2026-11-29).
ALIASES = {"camoufox": CODE, "page_browser": CODE}
#: How far back Where to look counts.
WINDOW_DAYS = 14

#: What a note says when the page was a bot check: a plainer list than `host_stops.REAL_STOP` (which stops on any
#: refusal), so a 403 or a sign-in page is not counted as one.
_WORDS = re.compile(
    r"captcha|\bbot[- ](?:check|detection|protection|management|wall)\b|\brobot\b|are you a (?:human|robot)|"
    r"verif(?:y|ying) (?:that )?you(?:'re| are)? (?:a )?(?:human|not a robot)|security (?:check|verification)|"
    r"unusual (?:activity|traffic)|just a moment|checking your browser|attention required|press (?:and|&)? ?hold|"
    r"pardon our interruption|one more step|cloudflare|hcaptcha|turnstile|challenge page|a challenge\b", re.I)


def looks_like(note: str | None) -> bool:
    """Whether a note (a stop's reason, a session's words) says the page was a bot check."""
    return bool(_WORDS.search(note or ""))


def shows_check(text: str | None, headers=None) -> bool:
    """Whether an answer shows a bot check, by the checks the app already uses: the host's own header saying it
    challenged the visitor (`cf-mitigated`), a short page the recipes' wall words (`record.looks_walled`), a challenge
    word of the refusal table (`refusals.challenged`) or the page browser's check (`code.page_state`). A bare 403 is
    none of them (the owner, 2026-11-23: a 403 counts against a site only for a bot check or from a listing)."""
    if headers is not None and (headers.get("cf-mitigated") or "").strip():
        return True
    text = text or ""
    if not text.strip():
        return False
    # Imported here: these modules import the fetcher, which imports this one.
    from app.jobsearch.browser import code
    from app.jobsearch.browser.recipes import record
    from app.sites import refusals

    return (record.looks_walled(text) or refusals.challenged(text)
            or code.page_state(text) == code.STATE_CHECK)


def _host(host: str | None) -> str:
    return (host or "").strip().lower().rstrip(".").removeprefix("www.")[:300]


async def add(session: AsyncSession, owner: str, host: str | None, via: str, now: datetime | None = None) -> None:
    """One bot check in the caller's transaction (flushed, never committed). Nothing for a host that is not known."""
    via = ALIASES.get(via, via)
    if via not in VIA:
        raise ValueError(f"a bot check is seen by one of {', '.join(VIA)}, not {via!r}")
    if key := _host(host):
        log.info("bot check at %s (seen by %s)", key, via)
        session.add(BotCheck(id=uuid.uuid4(), owner=owner, host=key, at=now or utc_now(), via=via))
        await session.flush()


async def record(host: str | None, via: str, now: datetime | None = None) -> None:
    """One bot check, in a short transaction of its own. Does nothing until the host stops are loaded (a test with no
    database), and never breaks the read that met the check."""
    from app import db
    from app.jobsearch.fetch import host_stops
    from app.settings import settings

    if not host_stops.loaded():
        return
    try:
        async with db.session_factory()() as session:
            await add(session, settings.owner, host, via, now)
            await session.commit()
    except Exception:
        log.exception("browser: could not record the bot check at %s", host)


async def counts(session: AsyncSession, owner: str, now: datetime | None = None) -> dict[str, int]:
    """The bot checks of the last `WINDOW_DAYS` for each host that showed one: `{host: how many}`."""
    since = (now or utc_now()) - timedelta(days=WINDOW_DAYS)
    rows = await session.execute(select(BotCheck.host, func.count()).where(
        BotCheck.owner == owner, BotCheck.at >= since).group_by(BotCheck.host))
    return {host: n for host, n in rows.all()}
