"""One light check after a failed page read (the owner, 2026-11-24: "Can we like. i dunno. test if a site will load
lightly. ping it or something if it fails?"; docs/PRD.md 28.5e).

A page read that failed (a timeout, a load error, a wall that stays, a 401 or 403) says little about why: the site may
be down, or our own connection may be gone. A ping tells them apart (the owner, 2026-11-29: "I want our requests to be
normal ass traffic for loading a website. nothing shady. no extra probing. no extra side requests to confirm
anything."; "change the 403 from reading the robots.txt to something mundane. can we ping the site instead"): the
fetcher opens one connection to the host's web port, through the same road the read used (the tunnel's proxy when one
is up, else straight), and closes it at once. Nothing is sent to the site: no TLS handshake, no request, no user
agent. (An ICMP ping cannot go through the tunnel, which carries only TCP connections, and many large sites drop it.)
It is no request: it adds to no request count and to no refusal log. What it found:

- `UP`: the connection opened. The failure is judged as before: a 403 is a refusal as it always was.
- `DOWN`: the connection did not open, or not in time. A site that is down is no refusal and no rest
  (`host_stops.is_site_down`): the item goes back on its normal tries.
- `OWN`: three different platforms (`polite.platform_of`: three tenants of one job system are one) in a row, within
  ten minutes, did not answer their pings, with no answer from any host between (`answered`: any page that came back,
  a refusal too), so it is our own connection that is down (`paused`). Reading stops: no item is settled as a failure
  and no host gets a refusal, the exit country is asked again (`egress.verify`, by the browser's hand-out), and a ping
  that connects (`resume`: the host that answered last, else one that failed) lets reading go on. A pause has a
  ceiling (`PAUSE_CEILING`): after it the pause clears and the next failure starts a fresh count.

One ping is made for each failed read of a host, never more, and it keeps the host's pace (`Fetcher.ping`). A host that
answered (a 403 too, or a 429) is not pinged: the answer is the answer, a refusal is recorded as it always was, and a
ping never overrides it (found in the 2026-12-01 code review). Never run in a database transaction
(`db.outside_transaction`)."""

import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app import egress
from app.jobsearch.fetch import traffic

log = logging.getLogger(__name__)

UP, DOWN, OWN = "up", "down", "own"

#: How long a ping waits for the connection, the window the three hosts must fall in, how many different
#: hosts in a row make it our own connection, and how often a paused reader looks again: seconds, except the count.
LIGHT_SECONDS = 10.0
WINDOW_SECONDS = 600.0
HOSTS_DOWN = 3
RESUME_EVERY = 60.0
#: The longest a pause lasts without a ping that connects, so hosts that stay dead never hold reading forever.
PAUSE_CEILING = RESUME_EVERY * 10

#: What the owner is told, and what a hand-out says, while reading is paused.
PAUSED_WORDS = ("Light checks of three different sites in a row failed, so this app's own connection looks down and "
                "nothing is read until one passes.")

#: Whether light checks are made. Always on in the app; the tests' default turns it off (`tests/conftest.py`).
on = True
#: The clock the window and the look-again gap are told by (tests replace it).
clock = time.monotonic

#: The hosts whose light check failed in a row (host -> when), with no answer from any host between.
_run: dict[str, float] = {}
#: When reading was paused (None: it is not), the hosts that failed, and when a paused reader last looked again.
_paused_at: float | None = None
_retry: list[str] = []
_looked: float = 0.0
#: The host that answered last (any page that came back): the pause's canary, which is never one of the failed hosts.
_good: str | None = None


@dataclass(frozen=True)
class Verdict:
    kind: str


def reset() -> None:
    """Forget everything (a test's start)."""
    global _paused_at, _looked, _good
    _run.clear()
    _retry.clear()
    _paused_at, _looked, _good = None, 0.0, None


def paused() -> bool:
    """Whether reading is paused because our own connection is down."""
    return on and _paused_at is not None


def _key(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _platform(host: str) -> str:
    from app.jobsearch.fetch.polite import platform_of  # polite imports this module

    return platform_of(host)


def answered(url_or_host: str) -> None:
    """A page came back from a host (any 2xx, 3xx or 4xx answer, or a page the browser loaded): the connection works,
    so the run of failed pings is over, a pause ends, and the host is kept as the canary of a later pause."""
    global _paused_at, _good
    host = _key(url_or_host) if "/" in url_or_host else url_or_host.lower().removeprefix("www.")
    if not on or not host:
        return
    _good = host
    _run.clear()
    _retry.clear()
    if _paused_at is not None:
        _resumed(host, "answered")
        _paused_at = None
        _retry.clear()


def _resumed(host: str, how: str) -> None:
    """Reading goes on after a pause (night log): the host that ended it, how, and for how long it was paused."""
    traffic.say("light.resume", host=host, how=how,
                paused_for_s=round(clock() - _paused_at) if _paused_at is not None else 0,
                proxy_port=egress.proxy_port_state())


def heartbeat() -> None:
    """While reading is paused, one line every 30 minutes (night log): the hosts that failed, how long, the proxy's
    local port. Called with the meter's flush; says nothing when reading is not paused."""
    if _paused_at is not None and traffic.allow(("light_heartbeat",), 1, 1800.0):
        traffic.say("light.paused", warn=True, hosts=",".join(_run) or "none", paused_for_s=round(clock() - _paused_at),
                    proxy_port=egress.proxy_port_state())


async def after(fetcher, url: str) -> Verdict:
    """The one ping of the host `url` names, made by `fetcher` (`Fetcher.ping`), and what it says. `UP` when checks are
    off or the address is not one that can be asked."""
    global _paused_at, _looked
    host = _key(url)
    if not on or not host:
        return Verdict(UP)
    try:
        connected = await fetcher.ping(url)
    except (OSError, TimeoutError):
        connected = False
    if connected is None:
        return Verdict(UP)  # not a public address: nothing was asked
    if connected:
        _run.clear()  # the connection works: the run of failures is over
        _retry.clear()
        if _paused_at is not None:
            _resumed(host, "connected")
            _paused_at = None
            _retry.clear()
        return Verdict(UP)
    now = clock()
    for gone in [h for h, at in _run.items() if now - at > WINDOW_SECONDS]:
        del _run[gone]
    _run[_platform(host)] = now
    if host not in _retry:
        _retry.append(host)
    if len(_run) >= HOSTS_DOWN:
        if _paused_at is None:
            traffic.say("light.pause", warn=True, hosts=",".join(_run), window_s=int(WINDOW_SECONDS),
                        count=len(_run), proxy_port=egress.proxy_port_state())
            _paused_at = _looked = now
        return Verdict(OWN)
    if traffic.allow(("light_verdict", host), 1, 3600.0):  # a verdict said once an hour for each host
        traffic.say("light.verdict", host=host, verdict="down" if _paused_at is None else "own",
                    hosts_failed=len(_run))
    return Verdict(DOWN) if _paused_at is None else Verdict(OWN)


async def resume(fetcher) -> bool:
    """While paused, at most once in `RESUME_EVERY` seconds one ping: of the host that answered last when there is one
    (never one of the failed hosts, which may be gone for good), else of a host that failed. A connection ends the
    pause, and so does `PAUSE_CEILING` passing with none: the count then starts afresh. True when reading is still
    paused."""
    global _paused_at, _looked
    if not paused():
        return False
    now = clock()
    if _paused_at is not None and now - _paused_at >= PAUSE_CEILING:
        traffic.say("light.resume", warn=True, host="none", how="ceiling", paused_for_s=round(PAUSE_CEILING),
                    proxy_port=egress.proxy_port_state())
        _paused_at = None
        _run.clear()
        _retry.clear()
        return False
    if now - _looked < RESUME_EVERY or not (_good or _retry):
        return True
    _looked = now
    if _good is not None:
        try:
            connected = await fetcher.ping(f"https://{_good}/")
        except (OSError, TimeoutError):
            connected = False
        if connected:
            _resumed(_good, "connected")
            _paused_at = None
            _run.clear()
            _retry.clear()
        return paused()
    host = _retry.pop(0)
    _retry.append(host)
    await after(fetcher, f"https://{host}/")
    return paused()
