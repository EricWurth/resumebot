"""Where the app's reads leave from (docs/PRD.md 28.14): a WireGuard tunnel the launcher runs for the app alone (no
change to the PC's network), a local HTTP proxy at its mouth, and a check that the reads really come out of the country
the owner chose before a run reads anything.

The owner's two settings (`Settings.wireguard_config`, `Settings.search_from`) are the switch: both blank, nothing here
does anything. When one is set, the launcher (`stack.py`) starts the tunnel and hands the proxy's address to the
programs it starts (`Settings.egress_proxy`); the app's own fetcher and Camoufox, the page browser and the board's own
browser, go through it. Claude's own traffic never does.

The guard is two steps because a run starts inside a database transaction, where no network call may be made
(`db.outside_transaction`): `verify` asks the exit country through the proxy, with none open, and keeps the answer;
`blocked` is then a plain look at that answer. A run whose exit is not the chosen country, whose tunnel is down, or
whose country was never asked, reads nothing."""

import logging
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.settings import settings

log = logging.getLogger(__name__)

#: The page whose `loc=` line names the country a request comes from.
TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
#: How long one check holds for the runs that follow it, and how long one waits for the answer: seconds.
FRESH_SECONDS = 600.0
ASK_SECONDS = 20.0


@dataclass(frozen=True)
class Verdict:
    """What the last check found, for the country it was made against: `reason` is None when the reads may go on."""

    at: float
    config: str
    country: str
    reason: str | None


#: The last check. Replaced by `verify`; a test sets or clears it.
_verdict: Verdict | None = None
#: The clock `verify` and `blocked` age a check by (tests replace it).
clock = time.monotonic


def wanted(profile_settings) -> bool:
    """Whether the owner turned the feature on: a config path or a country is set."""
    return bool(profile_settings.wireguard_config or profile_settings.search_from)


def proxy_url() -> str:
    """The proxy the tunnel's mouth listens on, or blank when no tunnel was started for this program."""
    return (settings.egress_proxy or "").strip()


def exit_name() -> str:
    """Where a read leaves from, in words for a log line or a stop's note: the country the owner chose, `tunnel` when a
    tunnel is up with no country chosen, `direct` when none is. Never a key, an address or the config."""
    if not proxy_url():
        return "direct"
    last = _verdict
    return (last.country if last is not None else "") or "tunnel"


WHY_DOWN = "the VPN is wanted and not up, so nothing is read"


class EgressDown(RuntimeError):
    """The owner wants every job-search read through the VPN (2026-11-21) and no tunnel is up for this program."""


def down() -> bool:
    """True when the launcher was told a VPN is wanted (`Settings.egress_wanted`) and no proxy is up: a job search then
    has no direct route. False when no VPN is wanted (an install without one reads directly) or the proxy is up."""
    return bool(settings.egress_wanted) and not proxy_url()


def require_up() -> None:
    """Raises `EgressDown` when `down()`; the one place the words are."""
    if down():
        raise EgressDown(WHY_DOWN)


def parse_country(trace: str) -> str | None:
    """The two-letter country in a trace page (`loc=XX`), upper case; None when it says none."""
    found = re.search(r"^loc=([A-Za-z]{2})\s*$", trace, re.MULTILINE)
    return found.group(1).upper() if found else None


async def exit_country(proxy: str) -> str | None:
    """The country a request through `proxy` leaves from. Raises when the tunnel does not answer."""
    async with httpx.AsyncClient(proxy=proxy, timeout=ASK_SECONDS, follow_redirects=False) as client:
        reply = await client.get(TRACE_URL)
        reply.raise_for_status()
    return parse_country(reply.text)


def proxy_port_state() -> str:
    """Whether the tunnel's local proxy port accepts a connection now: `open`, `closed`, or `none` when no proxy is set
    for this program. A connection to the loopback address only (nothing leaves this PC), closed at once; for the night
    log."""
    proxy = proxy_url()
    if not proxy:
        return "none"
    try:
        parts = urlsplit(proxy)
        with socket.create_connection((parts.hostname or "127.0.0.1", parts.port or 80), timeout=0.5):
            return "open"
    except (OSError, ValueError):
        return "closed"


def heartbeat() -> None:
    """One tunnel line every 30 minutes while a tunnel is wanted (night log): the proxy port's state, the verdict and
    where reads leave from. Called with the meter's flush."""
    from app.jobsearch.fetch import traffic

    if (wanted_here := bool(settings.egress_wanted) or bool(proxy_url())) and traffic.allow(("tunnel_hb",), 1, 1800.0):
        last = _verdict
        traffic.say("tunnel.hb", wanted=wanted_here, proxy_port=proxy_port_state(), exit=exit_name(),
                    verdict="none" if last is None else ("ok" if last.reason is None else "blocked"))


async def _decide(profile_settings) -> str | None:
    """Why the reads may not go on (the words the run is skipped with), or None."""
    proxy = proxy_url()
    if not profile_settings.wireguard_config:
        return "No WireGuard config is set, so the reads cannot leave through a tunnel."
    if not proxy:
        return ("The tunnel is not running: it starts with the app, so start the app again after setting the "
                "WireGuard config.")
    try:
        found = await exit_country(proxy)
    except Exception as exc:
        from app.jobsearch.fetch import traffic

        if traffic.allow(("tunnel_fail",), 1, traffic.WINDOW_SECONDS):  # the first failure of each meter window
            traffic.say("tunnel.fail", warn=True, kind=type(exc).__name__, proxy_port=proxy_port_state())
        return "The tunnel does not answer, so nothing was read."
    want = profile_settings.search_from
    if want and found != want:
        return (f"The reads leave from {found or 'an unknown country'}, not {want}, so nothing was read.")
    return None


async def verify(profile_settings, *, max_age: float = 0.0) -> None:
    """Ask the exit country and keep the verdict, unless one made for these settings is younger than `max_age` seconds.
    Does nothing when the feature is off. Call it with no database transaction open."""
    global _verdict
    if not wanted(profile_settings):
        _verdict = None
        return
    now = clock()
    last = _verdict
    if (last is not None and last.config == profile_settings.wireguard_config
            and last.country == profile_settings.search_from and now - last.at < max_age):
        return
    reason = await _decide(profile_settings)
    before = _verdict
    _verdict = Verdict(clock(), profile_settings.wireguard_config, profile_settings.search_from, reason)
    if before is None or before.reason != reason:  # a change of verdict is said (not each check)
        from app.jobsearch.fetch import traffic

        traffic.say("tunnel.verdict", warn=reason is not None, ok=reason is None,
                    want=profile_settings.search_from or "any",
                    why=reason or "none", proxy_port=proxy_port_state())


def blocked(profile_settings) -> str | None:
    """Why the reads of a run may not start, or None: the feature is off, or the last check (`verify`) found the exit
    in the chosen country. A check that was not made, or is older than `FRESH_SECONDS`, blocks: nothing is read on a
    guess."""
    if not wanted(profile_settings):
        return None
    last = _verdict
    if (last is None or last.config != profile_settings.wireguard_config
            or last.country != profile_settings.search_from or clock() - last.at > FRESH_SECONDS):
        return "The country the reads leave from was not checked, so nothing was read."
    return last.reason
