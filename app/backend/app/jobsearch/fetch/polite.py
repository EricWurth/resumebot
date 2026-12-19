"""Reading other sites the way docs/PRD.md 28.5 says: robots.txt honoured (its wildcards and its Crawl-delay), about one
request a second to each host, an honest user agent, a wait when a site says "too many requests", and a refusal (a 403
from a listing or a bot check; not a bare 403 on one posting's page, which is the posting gone) taken as a pause of that
host for a day (the first ticked hour at or after the refusal plus 24 hours), and a second refusal after the pause as
a stop for good (a site the user added: a pause of 48 hours, never for good), never retried from somewhere else.

Two exceptions to robots.txt, of different kinds.

The owner's own (2026-10-26, docs/PRD.md path 48): a fetcher told `read_exempt` does not ask a host's robots.txt about
path prefixes its runbook names. Only the reader of a runbook that carries `robots` does (restricted folder only), for
that board's public signed-out job feed and posting pages, at the pace the runbook gives it
(`registry.pace_for_host`, never under 30 seconds: a permission, not a restriction). `read_exempt` is the one door to
it, and it holds four guards. It and its setting
(`read_robots_exempt`, `PUT /sites/robots-exempt`) stay the owner's alone: no added site uses or opens them.

A site the user added (the owner, 2026-11-17, docs/PRD.md 55.12: "Don't add switches. If they add the site. Show the
warning. Run it anyway."): `read_added` says a host is one (`sites/added.py`), and for it a robots.txt Disallow does not
stop the read, and neither does a terms clause against automated access. robots.txt is still read, for its Crawl-delay,
which is a pace and never a refusal. The pace (`_every`) is the strictest of our default, the Crawl-delay and what the
site's terms ask (read once), held to one cap of 600 seconds with no 30-second floor, and nothing learned lowers it. A
refusal of any kind stops that host for 48 hours (then to the next ticked hour of the grid), not for good. Every
other host is held to robots.txt as before.

This is the one place the app's own code fetches a URL, and it is guarded:

- only a public address is ever read: the address is checked as written (`public_url`), its host name is resolved and
  refused unless every address it gives is global, and the connection goes to an address that was checked, so a name
  that answers differently the second time cannot reach a private one;
- a redirect is never followed by the client: each hop (at most `MAX_HOPS`) is checked, paced and read against
  robots.txt like a first request, and a redirect from https to http is refused. A robots.txt's own redirects are
  followed as RFC 9309 says (2.3.1.2): up to `MAX_HOPS`, across hosts and from https to http (a site that sends its
  robots.txt to plain http is read); the rules found are the rules of the host asked about, and a chain longer than
  that is a robots.txt that cannot be read, which allows everything (below);
- an answer is read to at most `MAX_BYTES` once decoded, and a request takes at most `REQUEST_SECONDS` in all;
- no request is sent from inside an open database transaction (`db.outside_transaction`: logged once for each place
  that does it, raised in every test). Code reads, ends its transaction (`db.release`), fetches, then writes in a new
  one; a process step that cannot end its transaction takes what was read before it began (`read_ahead`).

How many at once and how fast (docs/PRD.md 28.17), whoever asks and however many boards, pages or postings are read
side by side: a host is asked by one request at a time, a pace apart, and a platform (the domain its hosts share:
`platform_of`) by at most `PLATFORM_AT_ONCE` requests begun in any one pace and open at once. A host is the host name of
the address, so the tenants of a job system that gives each its own (`acme.wd5.jobs.example.test`,
`beta.wd5.jobs.example.test`) are hosts of their own, each paced on its own and each with its own robots.txt and its own
stop, and the platform is what keeps the job system as a whole from being asked faster than the read asked it before it
went wide: four boards at once, up to four of its tenants, each at a request a pace, so four a pace and no more.
A host's pace (its lock, its one open request and when its last request began) is shared by every `Fetcher` of an
event loop (`_HostPace`); the platform's places and rate (`PLATFORM_AT_ONCE`) are each `Fetcher`'s own, and are not
shared between fetchers.

One `Fetcher` per run; tests hand it an httpx client with a mock transport.

A read that goes on without a page cap (docs/PRD.md 25.12) is bounded by time instead. A `Fetcher` may carry a
`deadline`, and a loop over boards, pages or postings asks `timeup(fetch)` between its requests and stops cleanly there,
keeping what it has read: the night's read gives every fetcher it makes the same one (`READ_BY`), and a scout's quick
try of a recipe gives its own."""

import asyncio
import collections
import contextlib
import contextvars
import functools
import ipaddress
import logging
import math
import random
import re
import socket
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app import db, egress
from app.jobsearch.fetch import (
    bot_checks,
    cloudflare,
    groups,
    host_clock,
    host_stops,
    light_check,
    natural,
    refusal_log,
    robots_kept,
    time_box,
    traffic,
)
from app.jobsearch.fetch.fault import NOT_NOW as NOT_NOW
from app.jobsearch.fetch.fault import Whose
from app.jobsearch.work import clock, functions, resources
from app.settings import APP_NAME, VERSION
from app.sites import added, registry
from app.sites.schema import ROBOTS_MIN_PACE_SECONDS, Runbook

log = logging.getLogger(__name__)

USER_AGENT = f"{APP_NAME}/{VERSION} (a personal job-search assistant; reads public job listings only)"
#: The name robots.txt files know this app by (the user agent's product token).
PRODUCT_TOKEN = APP_NAME.lower()
#: The longest a "too many requests" wait is honoured before the request is given up.
MAX_RETRY_AFTER = 60.0
#: A 429 that asks for no wait is asked again after the longest wait the fetcher takes on a site's word: a real
#: back-off, not the few seconds that were under a job system's ordinary gap (PRD 28.5a).
UNASKED_WAIT = MAX_RETRY_AFTER


def retry_after(value: str | None, default: float, now: datetime | None = None) -> float:
    """The seconds a `Retry-After` header asks for: a number of seconds, or an HTTP date (RFC 9110: the moment to try
    again, counted from `now`). A missing or unreadable value is `default`; a date already past is 0."""
    text = (value or "").strip()
    if not text:
        return default
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return default
        seconds = (when.replace(tzinfo=UTC) if when.tzinfo is None else when).timestamp() - (
            now or datetime.now(UTC)).timestamp()
    return max(seconds, 0.0) if math.isfinite(seconds) else default
#: The longest a site's Crawl-delay is honoured; a site asking for more is left alone.
MAX_CRAWL_DELAY = 30.0
#: How long an item whose path robots.txt refuses is left alone. The file is read once and kept (`robots_kept`, the
#: owner, 2026-11-27), so asking again costs nothing and changes nothing until the site's runbook is drawn up again.
ROBOTS_CACHE = timedelta(hours=24)
#: Redirects followed for one request.
MAX_HOPS = 5
#: The most one answer may hold once decoded, and the most a robots.txt may. A job feed is not small: a list that
#: holds every description in one answer (a `?content=true` parameter) is several MB. 25 MB leaves room.
MAX_BYTES = 25_000_000
MAX_ROBOTS_BYTES = 500_000
#: The most seconds one request may take in all, however slowly the site sends it.
REQUEST_SECONDS = 60.0
#: The most requests the hosts of one platform are asked in one pace (the seconds between two requests to a host,
#: `Fetcher.per_host_seconds` or its slower own), and the most open at once. Four is what the read could send a job
#: system before it read wide: it read four boards at once, so up to four tenants of one system, each at a request a
#: pace. The limit is on how fast as well as how many are open (`Fetcher._begin`): a place freed by a quick answer is
#: not taken again until a pace has passed since the fourth-last request of the platform began. It is kept whatever the
#: read's width (`postings.index.READ_AT_ONCE`), so no job system is asked faster than it was.
PLATFORM_AT_ONCE = 4


#: Where the random wait around a host's pace is drawn from (`Fetcher._factor`); a test seeds or replaces it.
RNG = random.Random()
#: The seconds a host is held to that a test sets so no wait is made (`HOST_SECONDS[host] = 0.0`). The app sets none: a
#: host's pace is its runbook's, which `pace_of` asks the registry.
HOST_SECONDS: dict[str, float] = {}


def _seen(reply: httpx.Response) -> str:
    """What a refusal's note and log line carry beyond its status: the `Retry-After` as received (or none) and where
    the read left from (`egress.exit_name`), so a night's refusals can be told apart by exit."""
    return f"Retry-After: {reply.headers.get('Retry-After') or 'none'}; exit: {egress.exit_name()}"


_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _title_of(reply: httpx.Response) -> str | None:
    """The answering page's own title (the words of its `<title>`), None when it shows none."""
    found = _TITLE.search((reply.text or "")[:20000])
    return " ".join(found.group(1).split())[:120] or None if found else None


def _is_page(reply: httpx.Response) -> bool:
    """Whether an answer is a web page (a maintenance page, a bot check, a sign-in wall) and not a robots.txt file."""
    body = (reply.text or "")[:20000].lower()
    return "<html" in body or "<title" in body  # a real file may be served as text/html: its words decide


def _answer_of(reply: httpx.Response) -> str:
    """Who answered a refusal, for its log line: the `Server` header, the answering page's title and the first 80
    characters of the body."""
    body = " ".join((reply.text or "")[:80].split())
    return (f"Server: {reply.headers.get('Server') or 'none'}; title: {_title_of(reply) or 'none'}; "
            f"body: {body or 'none'}")


def _tls_note(sent: httpx.Response) -> str | None:
    """The TLS version and the protocol the connection agreed on (ALPN), for a refusal's record; None when the stream
    says nothing (a mock transport, a proxy that hides it). Never raises."""
    try:
        stream = sent.extensions.get("network_stream")
        ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
        if ssl_object is None:
            return None
        return f"{ssl_object.version()} alpn={ssl_object.selected_alpn_protocol() or 'none'}"
    except Exception:
        return None


def _facts(reply: httpx.Response, robots: bool = False) -> refusal_log.Facts:
    """What the refused request looked like (`refusal_log.Facts`): the headers as it was sent, the protocol and the TLS
    note the connection reported, and what the read was for (what the caller said, else what the request itself shows:
    a robots.txt, a POST, a posting's page, any other page)."""
    request = reply.request
    kind = refusal_log.KIND.get()
    if kind is None:
        if robots:
            kind = refusal_log.ROBOTS
        elif request.method == "POST":
            kind = refusal_log.SEARCH
        elif _POSTING.get():
            kind = refusal_log.DESCRIPTION
        else:
            kind = refusal_log.PAGE
    return refusal_log.Facts(list(request.headers.items()), reply.extensions.get("http_version"),
                             reply.extensions.get("tls_note"), kind)


def pace_of(host: str, default: float = registry.DEFAULT_PACE_SECONDS) -> float:
    """The seconds between two requests to this host: what a test set (`HOST_SECONDS`), else its runbook's pace, else
    `default`. A host whose runbook did not load raises `registry.RunbookUnavailable`, never answers with a default
    (design 2.4a)."""
    if host in HOST_SECONDS:
        return HOST_SECONDS[host]
    return registry.pace_for_host(host, default)

#: When the night's read must stop reading, in `time.monotonic()` seconds: `boards_night.read_boards` sets it for the
#: task that runs the read (docs/PRD.md 28.17), and each `Fetcher` made there takes it as its `deadline`. None: no
#: time limit.
READ_BY: contextvars.ContextVar[float | None] = contextvars.ContextVar("read_by", default=None)
#: Set for a read that ends with its block (the night's read of the boards, every step of it: `boards_night`; the
#: description read, which lets 24 postings through its own gate at once): a request of its that has waited its turn at
#: the host and finds the read's time out is not sent (`TurnLate`), though its own waits were none. Opt-in: a fetcher
#: of any other caller (a recipe's trial, an owner's ask) still sends a request whose turn comes after its deadline,
#: and its loop looks at the clock between requests.
NOTHING_NEW_AFTER_END: contextvars.ContextVar[bool] = contextvars.ContextVar("nothing_new_after_end", default=False)
#: A read's stop cell (a one-item list): the schedule sets `[0]` when the owner pauses search activity, and every
#: fetcher the read made reads out of time at once, so the read ends after its current request as it does at its
#: block's end (docs/PRD.md 25.10; the audit of 2.44.0). None for a read nothing can stop from outside.
READ_STOP: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar("read_stop", default=None)
#: Where the answers a read gets are kept for the raw copy (`raw_copies.py`): set
#: by `tapping` for the task that reads, so reads running side by side never mix their answers.
_TAP: contextvars.ContextVar[list | None] = contextvars.ContextVar("fetch_tap", default=None)
#: Whether the requests the task makes are one posting's own page or detail call (`posting_page`): a bare 403 there is
#: the posting taken down, not the host refusing (the owner, 2026-11-23; docs/PRD.md 28).
_POSTING: contextvars.ContextVar[bool] = contextvars.ContextVar("fetch_posting", default=False)


class Refused(Exception):
    """The site said no: robots.txt disallows the path, or the host refused us earlier in this run. Every class here
    says whose fault it is in `whose` (`fault.judge` reads it); every subclass names its
    own (a test fails on one that does not)."""

    whose = Whose.SITE_REFUSED


class ExemptRefused(Exception):
    """`Fetcher.read_exempt` was asked for a runbook, a fetcher or a setting that fails one of its four guards: the
    robots.txt of no host is left unasked."""


class RobotsRefused(Refused):
    """A robots.txt that was read asks not to read the path (or sets a Crawl-delay longer than this app waits). A
    robots.txt that cannot be read is never this: it allows everything (the owner, 2026-11-28)."""

    whose = Whose.SITE_REFUSED


class Rested(Refused):
    """The host, or the job system it belongs to, is resting for a day (24 hours, then to the next ticked hour; a soft
    limit, docs/PRD.md 28.5a: a 429 that came again after the wait it asked for): the read ends, but the site refused
    nothing. A `Refused` so every reader that ends a read on one ends it on this, and told apart so none of them counts
    it as a refusal (a fault of kind `refused`, a skill retired, a careers page marked refused, a stop for good): the
    read is left unread and the next ticked day begins with it."""

    whose = Whose.SITE_LIMITED


class HeldRest(Rested):
    """The app's own record has the host, or the job system it belongs to, resting (`host_stops`): this request is not
    sent. The rest is already counted where it began; this is the app turning the request away, so no reader counts it
    as one more rest of the site. A `Rested`, so every reader that ends a read on one ends it on this."""

    whose = Whose.OUR_BUSY


class TurnLate(Rested):
    """The job system's lease (`groups.site_turn`) did not come to this request before the read's time ran out: nothing
    was asked, so no host is resting, refusing or unreachable; the read ends and the next night begins with it."""

    whose = Whose.OUR_BUSY


class ScanFirst(TurnLate):
    """The night's scan is reading this group (it holds its lease, waits for it or has it planned), so learning waits:
    nothing was asked, so it is no refusal, rest or stop, and the project's read is tried again later."""

    whose = Whose.OUR_BUSY


class OwnConnectionDown(Refused):
    """Three pings of different sites in a row failed (`light_check`): this app's own connection is down. Nothing
    was read and no host refused, so it is no stop and no rest; the caller treats it as a read that did not happen."""

    whose = Whose.OUR_LINE


class EarlierRefusal(Refused):
    """The host or board refused an earlier request in this run, so this request is not sent. The refusal was another
    page's, not an answer to this one: no page, employer or skill is marked refused for it (docs/PRD.md 28.5, 29.4)."""

    whose = Whose.OUR_BUSY


class RunbookMissing(Refused):
    """The host's runbook did not load, so the app's own registry cannot say how to read it: nothing was asked, and the
    fault is the app's, never the site's (docs/PRD.md 29.4: no skill is retired for it)."""

    whose = Whose.OUR_CODE


class Stopped(Refused):
    """The app's own record had stopped the host before this read asked it anything (`host_stops`): no refusal came
    back now, so it is no answer of the site's. A `Refused`, so every reader that ends a read on one ends it on this,
    and told apart so none takes it for a refusal that retires a skill that works (docs/PRD.md 29.4)."""

    whose = Whose.OUR_BUSY


class PageOnlyHost(Refused):
    """The address is on a job system read only in the page browser (its reader's `page_only`): nothing plain is sent to
    it, no feed, search, robots.txt or page, not even by a redirect from an employer's own careers page (the owner,
    2026-11-30; 2.58.5). Nothing was asked, so it is no refusal, rest or stop and no try is used: the page browser's own
    look reads it."""

    whose = Whose.OUR_BUSY


class NotPublic(Refused):
    """The address is not one on the public internet (a private, local or reserved address, or a name that points at
    one), so it is never read."""

    whose = Whose.OUR_CODE
    reads_as_refused = True  # a bad address in a recipe: the check's round is charged and the skill is fixed (`fault`)


class TooLarge(httpx.TransportError):
    """The answer was bigger than the fetcher reads once decoded."""


# --- addresses -------------------------------------------------------------------------------------------------------

_PRIVATE_NAMES = ("localhost", ".localhost", ".local", ".internal", ".lan", ".home", ".corp", ".intranet")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.ip_network("::/96")


def public_address(text: str) -> bool:
    """Whether `text` is an IP address that is global: not private, loopback, link-local, shared (100.64/10) or
    reserved, and not an IPv6 address that carries one of those inside (mapped, 6to4, Teredo, NAT64)."""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inside = [ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())]
        if ip in _NAT64 or ip in _V4_COMPATIBLE:
            inside.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if any(v4 is not None and not v4.is_global for v4 in inside):
            return False
    return ip.is_global and not ip.is_multicast


def public_host(host: str) -> bool:
    """Whether a host written in an address is one to read: a global IP address, or a name with a dot, of plain letters,
    digits and hyphens, whose last part begins with a letter (so 127.1, 0x7f.1 and 2130706433, which a resolver reads
    as numbers, are not names), and that does not end in a private suffix (.local, .internal ...)."""
    host = host.lower()
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        return public_address(host)
    labels = host.split(".")
    return (len(labels) > 1 and all(re.fullmatch(r"[\w-]+", label) for label in labels) and labels[-1][0].isalpha()
            and not any(host == n.lstrip(".") or host.endswith(n) for n in _PRIVATE_NAMES))


def public_url(url: object) -> bool:
    """Whether `url` is a plain http(s) address on the public internet: no sign-in in the address, no local, private
    or reserved host. A skill, or a careers page, is only ever allowed to read these. (A name that points at a private
    address is caught when it is connected to: `GuardedBackend`.) An address has no limit on its length: a site the
    owner adds under Where to look is read at whatever address they gave."""
    if not isinstance(url, str) or not url:
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return False
    return public_host(host)


#: The second-level names under a country's two-letter domain that are not a name of their own (`example.co.uk`).
_GENERIC_SECOND_LEVELS = frozenset({"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"})


def platform_of(host: str) -> str:
    """The platform a host belongs to: the domain it shares with the other hosts of its job system or site, which is
    its last two names (three under a country's `co.uk`, `com.au`). `acme.wd5.jobs.example.test` and
    `beta.wd1.jobs.example.test` are two hosts of `jobs.example.test`; an address given as numbers is its own."""
    host = (host or "").lower().rstrip(".")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    keep = 3 if len(labels[-1]) == 2 and labels[-2] in _GENERIC_SECOND_LEVELS else 2
    return ".".join(labels[-keep:])


Resolver = Callable[[str, int], Awaitable[list[str]]]


async def resolve(host: str, port: int) -> list[str]:
    """Every address a host name gives, as the system resolver answers."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _open(host: str, port: int):
    """One TCP connection (a test replaces this)."""
    return await asyncio.open_connection(host, port)


async def _close(writer) -> None:
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def _connect_direct(host: str, port: int) -> bool | None:
    """A connection to `host`:`port`, opened and closed with nothing sent. The name is resolved and refused unless every
    address is public, and the connection is made to one that was checked. None: not a public address."""
    addresses = await resolve(host, port)
    if not addresses or not all(public_address(a) for a in addresses):
        return None
    failure: OSError | None = None
    for address in addresses:
        try:
            _, writer = await _open(address, port)
        except OSError as exc:
            failure = exc
            continue
        await _close(writer)
        return True
    raise failure or ConnectionError(f"{host} gave no address")


async def _connect_through(proxy_host: str, proxy_port: int, host: str, port: int) -> bool:
    """A connection to `host`:`port` asked of the tunnel's proxy: the one line `CONNECT host:port` and its headers go to
    the proxy, never to the site, and the proxy's status line says whether its far end connected (2xx). Only the status
    line and the headers are read, and the connection is closed at once."""
    reader, writer = await _open(proxy_host, proxy_port)
    try:
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("ascii", "ignore"))
        await writer.drain()
        status = await reader.readline()
        while await reader.readline() not in (b"\r\n", b"\n", b""):
            pass
        words = status.split()
        return len(words) >= 2 and words[1].startswith(b"2")
    finally:
        await _close(writer)


class GuardedBackend(httpcore.AnyIOBackend):
    """Opens connections only to public addresses: the host name is resolved here, refused unless every address it
    gives is global, and the connection is made to one of the addresses that was checked (never resolved again), so a
    name cannot answer a public address to the check and a private one to the connection."""

    def __init__(self, resolver: Resolver | None = None) -> None:
        super().__init__()
        self._resolve = resolver or resolve

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = await self._resolve(host, port)
        except OSError as exc:
            raise httpcore.ConnectError(f"{host} could not be looked up") from exc
        if not addresses or not all(public_address(a) for a in addresses):
            raise NotPublic(f"{host} is not on the public internet")
        failure: Exception | None = None
        for address in addresses:
            try:
                return await super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc
        raise failure  # type: ignore[misc]  # addresses is not empty


@functools.cache
def _ssl_context():
    """The TLS context, built once per process: reading the CA bundle costs tens of milliseconds of loop time."""
    return httpx.create_ssl_context()


#: How long an idle connection is kept, direct or through the tunnel's proxy. Some servers close one at 5 seconds, and
#: reusing it near that limit fails with "Server disconnected without sending a response", so it is dropped well before.
KEEP_IDLE_SECONDS = 3.0


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx's transport, with its connections opened by `GuardedBackend`."""

    def __init__(self, resolver: Resolver | None = None) -> None:
        super().__init__(verify=_ssl_context())
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=_ssl_context(), max_connections=100, max_keepalive_connections=20,
            keepalive_expiry=KEEP_IDLE_SECONDS, network_backend=GuardedBackend(resolver))


# --- robots.txt ------------------------------------------------------------------------------------------------------


def _matches(pattern: str, text: str) -> bool:
    """Whether a robots.txt path pattern (`*` for any run of characters, a final `$` for the end) matches the start of
    `text`."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    first, *rest = pattern.split("*")
    if not text.startswith(first):
        return False
    pos = len(first)
    if not rest:
        return not anchored or len(text) == pos
    for part in rest[:-1]:
        found = text.find(part, pos)
        if found < 0:
            return False
        pos = found + len(part)
    last = rest[-1]
    if anchored:
        return len(text) - len(last) >= pos and text.endswith(last)
    return text.find(last, pos) >= 0


class Robots:
    """One host's robots.txt, read the way RFC 9309 says: the group naming this app wins over the `*` group, the longest
    matching rule wins (Allow on a tie), `*` and `$` work in a path, and a Crawl-delay is kept. `disallow_all`: the
    Crawl-delay is longer than this app waits, so nothing is read. A file that cannot be read has no `Robots` at all."""

    def __init__(self, text: str = "", disallow_all: bool = False) -> None:
        self.disallow_all = disallow_all
        self.rules: list[tuple[bool, str]] = []
        self.delay: float | None = None
        groups: list[dict] = []
        current: dict | None = None
        naming = False
        for raw in text.splitlines():
            field, colon, value = raw.split("#", 1)[0].strip().partition(":")
            if not colon:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if current is None or not naming:
                    current = {"agents": [], "rules": [], "delay": None}
                    groups.append(current)
                naming = True
                current["agents"].append(value.split("/")[0].strip().lower())
            elif field in ("allow", "disallow", "crawl-delay") and current is not None:
                naming = False
                if field == "crawl-delay":
                    try:
                        delay = float(value)
                    except ValueError:
                        continue
                    if math.isfinite(delay) and delay >= 0 and current["delay"] is None:
                        current["delay"] = delay
                elif value:  # an empty Disallow allows everything
                    current["rules"].append((field == "allow", value))
        use = [g for g in groups if PRODUCT_TOKEN in g["agents"]] or [g for g in groups if "*" in g["agents"]]
        for group in use:
            self.rules += group["rules"]
            if self.delay is None:
                self.delay = group["delay"]

    def allows(self, url: str) -> bool:
        if self.disallow_all:
            return False
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules:
            if _matches(pattern, path) and (best is None or (len(pattern), allow) > best):
                best = (len(pattern), allow)
        return best is None or best[1]


# --- the fetcher -----------------------------------------------------------------------------------------------------

_REDIRECTS = (301, 302, 303, 307, 308)
_BODY_KEYS = ("json", "content", "data", "files")


#: True inside `direct_ok()`: a fetcher made there reads directly when the VPN is wanted and not up.
_DIRECT_OK: contextvars.ContextVar[bool] = contextvars.ContextVar("direct_ok", default=False)


@contextlib.contextmanager
def direct_ok():
    """The one opt-out of the VPN rule (the owner, 2026-11-21: "i mean searching for jobs. Go/launch is applying.
    Mail is keeping statuses up to date."): the Go/Launch checks make their fetcher here, so a tunnel wanted and
    down does not stop them. With the tunnel up they still go through it. The searching is never made here."""
    token = _DIRECT_OK.set(True)
    try:
        yield
    finally:
        _DIRECT_OK.reset(token)


def default_transport() -> httpx.AsyncBaseTransport:
    """What a fetcher's connections go through: the address check of `GuardedTransport`, or, when the launcher runs the
    tunnel (`egress.proxy_url`, docs/PRD.md 28.14), the tunnel's local proxy, which opens the connection at its far end.
    The page's own address check (`public_url`) still holds for every address a read is asked for; the check of what a
    name resolves to is the tunnel's far end's."""
    if not _DIRECT_OK.get():  # VPN wanted and not up: a job search has no direct fallback (the owner, 2026-11-21)
        egress.require_up()
    proxy = egress.proxy_url()
    if proxy:
        return httpx.AsyncHTTPTransport(proxy=httpx.Proxy(proxy), verify=_ssl_context(), limits=httpx.Limits(
            max_connections=100, max_keepalive_connections=20, keepalive_expiry=KEEP_IDLE_SECONDS))
    return GuardedTransport()


#: The clock a kept answer is dated by (seconds); a test swaps it.
CLOCK: Callable[[], float] = time.monotonic


class _KeptRobots:
    """One host's robots.txt answer, as this process holds it: the rules (None: the site has none), whether its
    Crawl-delay is longer than this app waits. The copy that lasts is the database's
    (`robots_kept`, read once, never again: the owner, 2026-11-27); this is its mirror, which never ages."""

    __slots__ = ("rules", "too_slow")

    def __init__(self, rules: "Robots | None", too_slow: bool) -> None:
        self.rules, self.too_slow = rules, too_slow


#: Every host's robots.txt answer, shared by all fetchers: only a read that got an answer (a file, or the word that
#: there is none) is kept; a read that failed stays with the fetcher that made it (`Fetcher._robots_failed`), so a
#: site that was down once is not held off for good. One load at a time per host (and per event loop, which a lock
#: belongs to).
_ROBOTS: dict[str, _KeptRobots] = {}
_ROBOTS_LOADING: dict[tuple[str, int], asyncio.Lock] = {}


#: Hosts whose robots.txt could not be read today (any answer but a file or "there is none": a 429, a 5xx, a
#: maintenance or bot-check page, a timeout), shared by every fetcher of the process: host -> when. Such a host has
#: every path allowed for the rest of the owner's day and is not asked again that day (the owner, 2026-11-28: "If we
#: can't read it, assume we can still read their site."). Nothing is kept in the database for it, so the next day asks
#: again. `refusal_log.new_night` clears it; an entry also ends after `UNREAD_SECONDS`, so a process that is never told
#: of a day does not go on without asking.
_ROBOTS_UNREAD: dict[str, float] = {}
#: The owner's calendar day each unread mark was made on: the owner's day ends a mark, not only `UNREAD_SECONDS`.
_ROBOTS_UNREAD_DAY: dict[str, Any] = {}
UNREAD_SECONDS = 12 * 3600.0


def forget_down(kept_too: bool = True) -> None:
    """A new search day: every host whose robots.txt could not be read is asked again (the mark kept in the data ends
    too, `robots_kept.new_day`; not for a process's first night, which is a restart's, not a new day)."""
    _SENT_TONIGHT.clear()
    _ANSWERED_AT.clear()
    _ROBOTS_UNREAD.clear()
    _ROBOTS_UNREAD_DAY.clear()
    if kept_too:
        robots_kept.new_day()


def _unread_tonight(host: str) -> bool:
    """Whether this host's robots.txt could not be read on the owner's calendar day now under way (so everything is
    allowed and it is not asked again); an entry older than `UNREAD_SECONDS` is dropped."""
    at = _ROBOTS_UNREAD.get(host)
    if at is not None and (CLOCK() - at >= UNREAD_SECONDS or _ROBOTS_UNREAD_DAY.get(host) != _today()):
        _ROBOTS_UNREAD.pop(host, None)
        _ROBOTS_UNREAD_DAY.pop(host, None)
        return False
    return at is not None


def _today():
    """The owner's calendar day now (the day an unread mark is made on and ends with)."""
    from app.jobsearch.work import hours

    return hours.day_of(robots_kept.utc_now())


def _mark_unread(host: str) -> None:
    _ROBOTS_UNREAD[host] = CLOCK()
    _ROBOTS_UNREAD_DAY[host] = _today()


def forget_robots() -> None:
    """Drop every robots.txt answer this process holds (a test's start; nothing in the app calls it)."""
    _ROBOTS.clear()
    _ROBOTS_UNREAD.clear()
    _ROBOTS_UNREAD_DAY.clear()
    _ROBOTS_LOADING.clear()
    robots_kept.reset()


def forget_host(host: str) -> None:
    """Drop this process's answer for one host: its runbook is drawn up again (`robots_kept.forget`), so the file is
    asked for afresh the next time the host is read."""
    _ROBOTS.pop(host, None)
    _ROBOTS_UNREAD.pop(host, None)
    _ROBOTS_UNREAD_DAY.pop(host, None)


def _held_back(host: str, scope: str, reason: str) -> None:
    """A request was held back before it was sent (an earlier refusal, a stop or rest, our own connection down): counted
    in the meter, and said once an hour for each host and reason (the night log)."""
    traffic.held_back(host)
    if traffic.allow(("held", host, reason), 1, 3600.0):
        traffic.say("fetch.held", host=host, scope=scope, reason=reason)


# For the fetch.error line only (2.58.9, logging only): requests sent to each host this night, and when each last
# answered. They add no request and change no decision.
_SENT_TONIGHT: dict[str, int] = {}
_ANSWERED_AT: dict[str, float] = {}


def _error_line(host: str, kind: str) -> None:
    """A transport error or a 5xx answer: the first three of each host in a meter window are said, the rest are
    counted in the meter (`errors`). The line also says which request of the night this was for the host, the seconds
    since the host last answered ("none" before its first answer) and whether the connection was new or reused
    ("unknown": httpx shows that only for a request that was answered)."""
    if traffic.allow(("error", host), 3, traffic.WINDOW_SECONDS):
        answered = _ANSWERED_AT.get(host)
        traffic.say("fetch.error", warn=True, host=host, kind=kind, exit=egress.exit_name(),
                    request_no=_SENT_TONIGHT.get(host, 0),
                    since_answer_s=round(CLOCK() - answered, 1) if answered is not None else "none",
                    connection="unknown")


class _HostPace:
    """What one host's pace is kept with, shared by every `Fetcher` of an event loop (found 2026-12-01: one host was
    asked 1.3 to 2.6 requests a second, with overlapping requests, because each of ~35 fetchers paced alone): the
    lock of
    its wait, the lock of its one open request, and when its last request began. A fetcher still waits its own gap
    (`_every`) after that moment, so a host read more slowly keeps its slower pace."""

    def __init__(self) -> None:
        self.locks: dict[str, asyncio.Lock] = {}
        self.open: dict[str, asyncio.Lock] = {}
        self.last: dict[str, float] = {}


# asyncio locks belong to their loop, so the shared pace is kept per loop and goes with it.
_HOST_PACE: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _HostPace] = weakref.WeakKeyDictionary()


def _sent_body(request: httpx.Request) -> int:
    """The bytes of a request's own body (body only: no header estimate)."""
    try:
        return len(request.content or b"")
    except Exception:  # a streamed body that was not read: no size to say
        return 0


def _host_pace() -> _HostPace:
    return _HOST_PACE.setdefault(asyncio.get_running_loop(), _HostPace())


@contextlib.asynccontextmanager
async def _held(lock: Any, kind: str = "lease") -> AsyncIterator[None]:
    """A lock or semaphore taken, the wait for it timed as `kind` in the time ledger (`work/clock.py`)."""
    with clock.wait(kind):
        await lock.acquire()
    try:
        yield
    finally:
        lock.release()


class Fetcher:

    @property
    def deadline(self) -> float | None:
        """When this fetcher's read must stop (`time.monotonic()` seconds); 0.0, long past, once its read was stopped
        from outside (`READ_STOP`)."""
        return 0.0 if self._stop and self._stop[0] else self._deadline

    @deadline.setter
    def deadline(self, value: float | None) -> None:
        self._deadline = value

    def __init__(self, client: httpx.AsyncClient | None = None, per_host_seconds: float = 1.0) -> None:
        self.client = client or httpx.AsyncClient(transport=default_transport(), timeout=20.0, follow_redirects=False)
        self.per_host_seconds = per_host_seconds
        #: Hosts whose robots.txt this fetcher could not read: None, no rules, everything allowed. Not kept.
        self._robots_failed: dict[str, Robots | None] = {}
        #: The request a host has open (one at a time) and the places a platform has (`PLATFORM_AT_ONCE`): `_turn`.
        #: A host's lock, open request and last begin are shared by every fetcher of the event loop (`_HostPace`).
        self._places: dict[str, asyncio.Semaphore] = {}
        #: When the last `PLATFORM_AT_ONCE` requests of each platform began, and the lock for its rate (`_begin`).
        self._started: dict[str, collections.deque[float]] = {}
        self._rates: dict[str, asyncio.Lock] = {}
        #: Hosts this fetcher was asked to go slower with, and the seconds between requests it keeps (`slow_host`).
        self._slowed: dict[str, float] = {}
        self.refused_hosts: set[str] = set()  # the scope keys (`host_stops.scope_key`) that refused in this run
        self.requests = 0
        #: Hosts whose robots.txt is not asked, and the path prefixes of each that may be read (`read_exempt`).
        self._exempt: dict[str, tuple[str, ...]] = {}
        #: When this fetcher's read must stop (`time.monotonic()` seconds); None for no time limit (see `timeup`).
        self._deadline: float | None = READ_BY.get()
        self._stop: list[bool] | None = READ_STOP.get()
        #: A read's own time limit does not count the app's own queue (2.37.1): `on_queue(True)` is called as a request
        #: starts to wait for its job system's lease (`groups.site_turn`) and `on_queue(False)` when the wait ends,
        #: however it ends. `turn_limit` (seconds): how long one request waits for the lease before it is given up as
        #: a `TurnLate` (nothing asked); None waits as long as the read's `deadline` allows. Both are the caller's.
        self.on_queue: Callable[[bool], None] | None = None
        self.turn_limit: float | None = None
        #: A site project's learning read (`learning_fetcher`): it yields to the night's scan and paces on its own.
        self.learning = False
        #: Whether this fetcher was made inside `direct_ok()`: its ping stays direct wherever it is called.
        self._direct = _DIRECT_OK.get()

    async def close(self) -> None:
        await self.client.aclose()

    @property
    def _locks(self) -> dict[str, asyncio.Lock]:
        return _host_pace().locks

    @property
    def _open(self) -> dict[str, asyncio.Lock]:
        return _host_pace().open

    @property
    def _last(self) -> dict[str, float]:
        return _host_pace().last

    @property
    def _too_slow(self) -> set[str]:
        return {h for h, k in _ROBOTS.items() if k.too_slow}

    def _rules(self, host: str) -> Robots | None:
        kept = _ROBOTS.get(host)
        return kept.rules if kept else self._robots_failed.get(host)

    def slow_host(self, host: str, factor: float, most: float) -> float:
        """Space this fetcher's requests to `host` `factor` times further apart for the rest of its run, to at most
        `most` seconds; returns the new gap."""
        now = max(self._own_pace(host), self._slowed.get(host, 0.0))
        self._slowed[host] = min(now * factor, max(most, now))
        return self._slowed[host]

    def _own_pace(self, host: str) -> float:
        """The host's runbook's pace, else this fetcher's. A host whose runbook did not load is refused, never read at
        the generic pace (design 2.4a)."""
        try:
            return pace_of(host, self.per_host_seconds)
        except registry.RunbookUnavailable as exc:
            raise RunbookMissing(str(exc)) from exc

    def _every(self, host: str) -> float:
        """The seconds between two requests to `host`: the fetcher's pace, or the host's own when it is read more slowly
        (its runbook's, `slow_host`, a robots.txt Crawl-delay)."""
        rules = self._rules(host)
        gap = max(self._own_pace(host), self._slowed.get(host, 0.0), (rules.delay or 0.0) if rules else 0.0)
        if self.read_added(host):
            # An added site's own asks only slow the read: the strictest of our default, its Crawl-delay and what its
            # terms ask (`added.pace`); nothing it says, and nothing learned of it, can lower the gap. One cap.
            gap = min(max(gap, added.pace(host)), added.MAX_PACE_SECONDS)
        return gap

    def _factor(self, host: str) -> float:
        """What a wait at `host`'s pace is multiplied by, drawn at random so no host sees a fixed rhythm (the owner,
        2026-11-20; `natural.wait_factor`), never shorter than the pace. A site's own ask (a Crawl-delay, a
        slow-down this run, an added site's pace, the owner's exception) stands as it is."""
        rules = self._rules(host)
        held = (self.read_added(host) or host in self._slowed or host.lower() in self._exempt
                or bool(rules and rules.delay))
        return natural.wait_factor(RNG, runbook=registry.pace_for_host(host, -1.0) >= 0 and host not in HOST_SECONDS,
                                   held=held)

    @staticmethod
    def _paced_as(host: str) -> str:
        """What a host is paced as: itself, or the whole family of hosts of a calm job system (`groups.is_calm`), which
        is paced as one site: one request after another, with the random gap between any two."""
        group = groups.group_of_host(host)
        return group if groups.is_calm(group) else host

    async def _wait_turn(self, host: str) -> None:
        site = self._paced_as(host)
        lock = self._locks.setdefault(site, asyncio.Lock())
        async with _held(lock):
            gap = self._every(host) * self._factor(host) - (time.monotonic() - self._last.get(site, 0.0))
            if gap > 0:
                traffic.paced(host, gap)
                async with time_box.waiting(f"the pace of {host}", "pace"):
                    await asyncio.sleep(gap)
            if host not in HOST_SECONDS:  # a test that zeroes a host's pace waits for no group either
                rules = self._rules(host)
                held = (self.read_added(host) or host in self._slowed or host.lower() in self._exempt
                        or bool(rules and rules.delay))
                await groups.pace_wait(host, self._every(host), held=held, deadline=self.deadline,
                                       learning=self.learning)
            self._last[site] = time.monotonic()

    def _turn_deadline(self) -> float | None:
        """When this fetcher's turn gives up: the read's `deadline` or the fetcher's `turn_limit` from now, whichever
        comes first (None: no limit)."""
        deadline = self.deadline
        if self.turn_limit is not None:
            by = groups.now() + self.turn_limit
            deadline = by if deadline is None else min(deadline, by)
        return deadline

    async def _queue_for(self, lease: contextlib.AsyncExitStack, group: str, host: str) -> None:
        """Take the job system's lease for one request into `lease`, telling `on_queue` while it waits, and giving it up
        as a `TurnTimeUp` when the read's `deadline` or the fetcher's `turn_limit` comes first."""
        deadline = self._turn_deadline()
        if self.on_queue is not None:
            self.on_queue(True)
        try:
            kind = groups.LEARN if self.learning else groups.SINGLE
            await lease.enter_async_context(groups.site_turn(group, host, kind, deadline=deadline))
        finally:
            if self.on_queue is not None:
                self.on_queue(False)

    @contextlib.asynccontextmanager
    async def _turn(self, host: str) -> AsyncIterator[None]:
        """One request's turn, from its wait for the host to its answer being in. A host has one request open at a time,
        however slowly it answers, a pace apart, and the platform it is on (`platform_of`) has `PLATFORM_AT_ONCE` places
        and is asked at most that many requests in one pace (`_begin`). The host is waited for first, with no place
        held, so the requests that wait for one host hold none of the platform's places. A place is given up when the
        request ends, however it ends. A host of a job system that no lease covers (`groups.site_turn`) takes the
        group's lease for the request: no two sites of a job system are asked at once, whichever path asks and
        whichever fetcher it asks with (the owner, 2026-11-24)."""
        group = groups.group_of_host(host)
        try:
            async with contextlib.AsyncExitStack() as lease:
                opened = self._open.setdefault(self._paced_as(host), asyncio.Lock())
                if self.learning:
                    # Learning ranks last and never makes the scan wait for its pace: it waits its own pace first,
                    # with no lease held, then takes the lease (any group's, a plain host's too, since the night's
                    # scan leases those) and looks again, so the scan waits for at most the one request in flight.
                    if groups.scan_reading(group):
                        raise ScanFirst(f"the scan is reading {group}: learning waits")
                    await lease.enter_async_context(_held(opened))
                    await self._wait_turn(host)
                    await self._queue_for(lease, group, host)
                    if groups.is_calm(group):
                        await lease.enter_async_context(groups.in_flight(group))
                    if groups.scan_reading(group):  # the scan came while this waited: nothing is sent
                        raise ScanFirst(f"the scan came for {group} while learning waited")
                    await lease.enter_async_context(host_clock.turn(host, "plain", deadline=self._turn_deadline()))
                else:
                    if groups.is_system(group):
                        await self._queue_for(lease, group, host)
                    if groups.is_calm(group):  # one request in flight across every host of the job system
                        await lease.enter_async_context(groups.in_flight(group))
                    await lease.enter_async_context(_held(opened))
                    await self._wait_turn(host)
                    await lease.enter_async_context(host_clock.turn(host, "plain", deadline=self._turn_deadline()))
                if NOTHING_NEW_AFTER_END.get() and timeup(self):
                    # The read's time ran out while this request waited behind others at the host's pace, with no wait
                    # of its own cut by the deadline (a posting that passed the gate before the block's end): the
                    # request in flight finishes and nothing new begins (the owner, 2026-11-28; PRD 28.17).
                    raise groups.TurnTimeUp("the read's time ran out before this request began")
                platform = platform_of(host)
                async with _held(self._places.setdefault(platform, asyncio.Semaphore(PLATFORM_AT_ONCE))):
                    await self._begin(host, platform)
                    yield
        except groups.ScanHasIt as first:
            raise ScanFirst(f"{first} (nothing was asked)") from None
        except groups.TurnTimeUp as late:
            raise TurnLate(f"{late} (the read's time ran out)") from None

    async def _begin(self, host: str, platform: str) -> None:
        """The platform's rate: no more than `PLATFORM_AT_ONCE` requests of one platform begin in one pace, so a place
        freed by a quick answer is not taken again at once by a host whose own pace is long met (docs/PRD.md 28.17).
        Waits until the fourth-last request of the platform began a pace ago, then notes this one as begun, for the
        host's own pace too (`_last`): a request is paced from the moment it begins, not from the moment it asked.
        The pace is the fetcher's own (`per_host_seconds`), not the arriving host's: a host that is read more slowly
        (`slow_host`, its runbook's, a Crawl-delay) has kept its pace in `_wait_turn` before it got here, and waiting
        for it again here would hold the platform's rate lock and a place for that long, with every other host of the
        platform queued behind it."""
        starts = self._started.setdefault(platform, collections.deque(maxlen=PLATFORM_AT_ONCE))
        async with _held(self._rates.setdefault(platform, asyncio.Lock())):
            if len(starts) == PLATFORM_AT_ONCE:
                gap = starts[0] + self.per_host_seconds - time.monotonic()
                if gap > 0:
                    async with time_box.waiting(f"the rate of {platform}", "pace"):
                        await asyncio.sleep(gap)
            self._last[self._paced_as(host)] = time.monotonic()
            starts.append(self._last[self._paced_as(host)])

    async def _sent(self, host: str, method: str, url: str, headers: dict, kwargs: dict, cap: int) -> httpx.Response:
        """One request, in its turn (`_turn`: the host's pace and the platform's), counted, and its answer read."""
        async with self._turn(host):
            self.requests += 1
            _SENT_TONIGHT[host] = _SENT_TONIGHT.get(host, 0) + 1
            refusal_log.sent(host, asked=self._every(host), fetcher=id(self))
            began = time.monotonic()
            reply = await self._exchange(method, url, headers, kwargs, cap)
            _ANSWERED_AT[host] = CLOCK()
            refusal_log.answered(host, reply.status_code)
            traffic.request_answered(host, reply.status_code, (time.monotonic() - began) * 1000)
        # The mark is written once the turn is given up: a slow write must not hold the host's lock, the platform's
        # place or the job system's lease (found in the 2026-12-01 code review, fetch-pacing-06).
        await cloudflare.record(host, reply.headers)  # from the headers already here: no request
        return reply

    async def ping(self, url: str) -> bool | None:
        """The ping of a host (`light_check`): one connection opened to its web port (443 for https, 80 for http, or the
        address's own port) by the road the reads use, and closed at once, in the host's turn (its pace) and at most
        `light_check.LIGHT_SECONDS`. Nothing is sent to the site: no TLS handshake, no request, no user agent. Through
        the tunnel's proxy the connection is asked of the proxy (`CONNECT`, whose answer line says whether the far end
        connected); with no tunnel it is opened straight, to an address checked as public. A ping is no request: it
        counts in no request count and no refusal log. True when it connected, False when it did not; a failure to
        connect or no answer in time raises (`OSError`, `TimeoutError`); None when the address is not a public one or
        the proxy is of a kind that cannot be asked (nothing was asked)."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not public_url(f"{parts.scheme}://{parts.netloc}/"):
            return None
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not (self._direct or _DIRECT_OK.get()):  # VPN wanted and not up: a job search has no direct fallback
            egress.require_up()
        proxy = egress.proxy_url()
        via = urlsplit(proxy) if proxy else None
        if via is not None and (via.scheme not in ("http", "https") or not via.hostname):
            return None
        try:
            async with self._turn(host):
                db.outside_transaction(f"ping {host}")
                async with asyncio.timeout(light_check.LIGHT_SECONDS):
                    if via is not None:
                        return await _connect_through(via.hostname or "", via.port or 80, host, port)
                    return await _connect_direct(host, port)
        except TurnLate:
            return None  # no turn before the block's end: nothing was asked, and the failure it follows is kept

    async def _exchange(self, method: str, url: str, headers: dict, kwargs: dict, cap: int) -> httpx.Response:
        """One request, no redirect followed: the answer read (decoded) to at most `cap` bytes, in at most
        `REQUEST_SECONDS`. Never inside an open database transaction (`db.outside_transaction`): a page that takes
        a minute would hold the transaction's row locks and its pooled connection that long."""
        db.outside_transaction(f"{method} {url}")
        if not any(name.lower() == "accept-encoding" for name in headers):
            # Ask only for what is read whole: httpx's zstd decoder fails on a reply of several frames ("cannot use a
            # decompressobj multiple times"), and a server picks from what is offered.
            headers = {**headers, "Accept-Encoding": "gzip, deflate"}
        kwargs = dict(kwargs)
        client = self.client
        request = client.build_request(method, url, headers=headers, **kwargs)
        too_large = f"{request.url.host} sent more than {cap // 1000} KB"
        wire_host = request.url.host
        traffic.plain_request(wire_host, refusal_log.KIND.get() or refusal_log.PAGE)
        kind = refusal_log.KIND.get() or refusal_log.PAGE
        function = functions.current(kind)  # taken here, with the task's own tag: a fetcher is shared by every function
        sent: httpx.Response | None = None
        size = 0
        try:
            with clock.wait("net"):
                async with asyncio.timeout(REQUEST_SECONDS):
                    sent = await client.send(request, stream=True, follow_redirects=False)
                    # before the stream closes
                    tls_note = _tls_note(sent) if sent.status_code in (401, 403, 429) else None
                    if sent.status_code == 304:
                        traffic.plain_unchanged()
                    try:
                        chunks: list[bytes] = []
                        async for chunk in sent.aiter_bytes():
                            size += len(chunk)
                            if size > cap:
                                raise TooLarge(too_large, request=request)
                            chunks.append(chunk)
                    finally:
                        await sent.aclose()
                        # the wire's bytes, before they were decoded; the decoded ones when the client counts none
                        traffic.plain_bytes(sent.num_bytes_downloaded or size, wire_host)
        except TimeoutError:
            traffic.request_failed(wire_host)
            resources.plain(wire_host, kind, None, 0, 0, 0, failed=True, function=function)
            raise httpx.ReadTimeout(f"{request.url.host} took longer than {REQUEST_SECONDS:g} s",
                                    request=request) from None
        except BaseException:
            traffic.request_failed(wire_host)
            resources.plain(wire_host, kind, None, 0, 0, 0, failed=True, function=function)
            raise
        resources.plain(wire_host, kind, sent.status_code, sent.num_bytes_downloaded or size, _sent_body(request), size,
                        unchanged=sent.status_code == 304, function=function)
        kept = httpx.Headers(sent.headers)
        for name in ("content-encoding", "content-length", "transfer-encoding"):
            kept.pop(name, None)  # the body below is already decoded
        keep = ("http_version", "reason_phrase")
        extensions = {k: v for k, v in sent.extensions.items() if k in keep}
        if tls_note:
            extensions["tls_note"] = tls_note  # only a refusal's record reads it
        reply = httpx.Response(sent.status_code, headers=kept, content=b"".join(chunks), request=request,
                               extensions=extensions)
        return reply

    def _from_file(self, host: str, body: str | None) -> tuple[Robots | None, bool]:
        """(the rules, whether the Crawl-delay is too long) of a robots.txt file, or of "the site has none" (None)."""
        if body is None:
            return None, False
        rules = Robots(body)
        if rules.delay and rules.delay > MAX_CRAWL_DELAY and not self.read_added(host):
            rules.disallow_all = True
            return rules, True
        return rules, False

    async def _load_robots(self, url: str) -> tuple[Robots | None, bool, bool, str | None]:
        """(the rules, whether the Crawl-delay is too long, whether the read got an answer to keep, and the file as
        the site gave it, None for "no file"). A 200 file and any 4xx but 429 (no rules: RFC 9309 2.3.1.3) are an
        answer to keep. Any other answer (a 429, a 5xx, a page in place of the file, a timeout, a closed connection, a
        chain of redirects too long) is a robots.txt that cannot be read: no rules, everything allowed, nothing kept
        (the owner, 2026-11-28: "I don't care if a site refuses your lookup of robots.txt. If we can't read it, assume
        we can still read their site."). It is no refusal, no soft-limit sign, no rest, no pause and no stop."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        try:
            # RFC 9309 (2.3.1.2): a robots.txt may redirect, even across hosts and to plain http; the file reached
            # within five redirects is the one to follow, as the host asked about has it.
            reply = await self._follow("GET", f"{parts.scheme}://{parts.netloc}/robots.txt",
                                       {"User-Agent": USER_AGENT}, {}, patient=False, page=False, cap=MAX_ROBOTS_BYTES,
                                       downgrade=True)
        except (NotPublic, TurnLate):  # nothing was asked: no word about the host's robots.txt
            raise
        except (Refused, httpx.HTTPError):
            traffic.say("robots", host=host, result="unread", why="no_answer")
            return None, False, False, None
        if reply.status_code == 200 and not _is_page(reply):
            rules, too_slow = self._from_file(host, reply.text)
            traffic.say("robots", host=host, result="kept", status=200, crawl_delay=(rules.delay if rules else 0),
                        too_slow=too_slow)
            return rules, too_slow, True, reply.text
        if reply.status_code in (401, 403, 429):  # logged only: robots.txt's own rules about these are unchanged
            refusal_log.refused(host, reply.status_code, reply.headers.get("Retry-After"), answer=_answer_of(reply),
                                facts=_facts(reply, robots=True))
        if 400 <= reply.status_code < 500 and reply.status_code != 429:
            # RFC 9309 (2.3.1.3): any 4xx answer but 429 (a 401 or 403 as much as a 404 or 410) means no rules are
            # available: there is no robots.txt for this host, and everything may be read.
            traffic.say("robots", host=host, result="none", status=reply.status_code)
            return None, False, True, None
        traffic.say("robots", host=host, result="unread", status=reply.status_code, why=_answer_of(reply))
        return None, False, False, None

    async def allows(self, url: str) -> bool:
        """Whether robots.txt allows an address, for a PLAIN read (a feed, an API, a page fetched by httpx): read
        once per host, like a request's own check, and never asked of a stopped or rested host (it raises `Stopped` or
        `Rested` and sends nothing). A read in the page browser never calls it (the owner,
        2026-11-30: "I only want robots.txt to be read if we are using the API. IF we are using the browser we are just
        automating a user driven workflow and driving on behalf of the user; we are not crawling their site or
        scraping it. We are job hunting.")."""
        return await self._allowed(url)

    def read_exempt(self, runbook: Runbook, settings: object) -> None:
        """Do not ask the robots.txt of the one host and path prefix a runbook's `robots` names, for this fetcher only:
        the owner's own exception (the project rules, 2026-10-26: one board's public signed-out job search), which a
        site the user added neither uses nor opens (`read_added` is their door). The one door to the exception
        (`_exempt_robots` has no other caller), and it holds four guards, each refused with
        `ExemptRefused`: the runbook is the registry's own and carries `robots`; its pace is at least
        `ROBOTS_MIN_PACE_SECONDS` seconds; a refusal stops the host for a day (the stop's key
        ends with the night); the read is a guest's, signed out (the runbook has no signed-in session and this fetcher
        carries no cookie, login or authorization); and the owner's setting (`Settings.read_robots_exempt`, off by
        default) is on. Every other path of the host, and every other host, is still held to robots.txt, and the host's
        own pace (its runbook's) still applies."""
        found = registry.current()
        if runbook.robots is None or found.get(runbook.key) is not runbook:
            raise ExemptRefused("only a runbook of the registry that carries robots is read this way")
        host = runbook.robots.host
        if (runbook.pace_seconds is None or runbook.pace_seconds < ROBOTS_MIN_PACE_SECONDS
                or found.pace_for_host(host) < ROBOTS_MIN_PACE_SECONDS):
            raise ExemptRefused(
                f"a read though robots.txt asks not to is paced at {ROBOTS_MIN_PACE_SECONDS:g} seconds or more")
        if runbook.stop != "until_next_off_hours" or not found.ends_with_the_night(host):
            raise ExemptRefused("a read though robots.txt asks not to stops for the night at any refusal")
        client = self.client
        if (runbook.signed_in or len(client.cookies.jar) or client.auth is not None
                or any(name.lower() in ("cookie", "authorization") for name in client.headers)):
            raise ExemptRefused("a read though robots.txt asks not to is a signed-out guest's, with no login")
        if getattr(settings, registry.ROBOTS_EXEMPT_SETTING, False) is not True:
            raise ExemptRefused("the owner has not switched this read on")
        self._exempt_robots(host, runbook.robots.path_prefix, *runbook.robots.more_prefixes)

    def read_added(self, host: str) -> bool:
        """Whether robots.txt's Disallow does not stop the read of this host: it is a site the user added (the overlay,
        `sites/added.py`: owner-added, on the search list, switched on, no runbook of the registry's own covering it).
        The one door for that, and the only place `_allowed` ignores Disallow; `read_exempt` and its four guards are the
        owner's other exception and are not touched, and an added host never goes through them. An added host's
        robots.txt is still read, for its Crawl-delay, which is a pace (`_every`) and never a refusal, however long."""
        return added.has(host)

    def _exempt_robots(self, host: str, *prefixes: str) -> None:
        """The primitive behind `read_exempt`, which is its only caller (a test holds that): `host`'s robots.txt is
        not asked about paths under any of `prefixes`."""
        self._exempt[host.lower()] = prefixes

    def _fresh(self, host: str) -> bool:
        """Whether this fetcher has the host's rules to go by: the answer held (it never ages: robots.txt is read once),
        or its own unread one."""
        return host in _ROBOTS or host in self._robots_failed

    async def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if host.lower() in self._exempt and parts.path.startswith(self._exempt[host.lower()]):
            return True
        if not self._fresh(host):
            # One request reads it for the whole app; the others at the host wait here, and find it read (a wide read
            # begins many requests to a host not yet asked together: each would read robots.txt for itself).
            lock = _ROBOTS_LOADING.setdefault((host, id(asyncio.get_running_loop())), asyncio.Lock())
            async with lock:
                if not self._fresh(host):
                    if _unread_tonight(host):  # it could not be read tonight: everything allowed, not asked again
                        self._robots_failed[host] = None
                    elif (copy := await robots_kept.load(host)) is robots_kept.UNREAD:  # not read today: not asked
                        self._robots_failed[host] = None
                        _mark_unread(host)
                    elif isinstance(copy, tuple):  # read before: never asked again
                        rules, too_slow = self._from_file(host, copy[0])
                        _ROBOTS[host] = _KeptRobots(rules, too_slow)
                        self._robots_failed.pop(host, None)
                    else:
                        if why := host_stops.stopped_reason(url):  # a stopped or rested host is sent nothing
                            raise (HeldRest if host_stops.is_rest(why) else Stopped)(
                                f"{host_stops.scope_key(url)} is stopped: {why}")
                        rules, too_slow, keep, body = await self._load_robots(url)
                        if keep:
                            _ROBOTS[host] = _KeptRobots(rules, too_slow)
                            self._robots_failed.pop(host, None)
                            await robots_kept.save(host, body)
                        else:
                            self._robots_failed[host] = None
                            _mark_unread(host)
                            await robots_kept.mark_unread(host)  # a restart does not ask again today
        rules = self._rules(host)
        return rules is None or self.read_added(host) or rules.allows(url)

    async def _page(self, method: str, url: str, headers: dict, kwargs: dict, patient: bool,
                    posting: bool = False) -> httpx.Response:
        """One address of a request: not refused earlier, allowed by robots.txt, paced; a 403 is a refusal (the host's
        first pauses it, its second stops it for good), except a bare 403 on one posting's page (`posting`): that is
        the posting taken down, comes back as it is, and counts toward no stop or pause (the owner, 2026-11-23: "only
        the first two. Two postings being removed isn't a sign the site is blocking us."). A 403 that shows a bot check
        is a refusal on a posting's page too."""
        host = urlsplit(url).hostname or ""
        scope = host_stops.scope_key(url)  # the host, or its employer's board on a host shared by employers
        await self._may_read(url, scope)
        if not await self._allowed(url):
            robots_kept.left_unread(host)  # the day's tally: a board left unread because robots.txt says so
            if host in self._too_slow:
                raise RobotsRefused(f"robots.txt on {host} asks for more time between requests than this app waits")
            raise RobotsRefused(f"robots.txt on {host} asks not to read {urlsplit(url).path}")
        for attempt in range(2):
            if attempt:  # the retry after a wait: a sibling read may have refused, stopped or paused the host meanwhile
                await self._may_read(url, scope)
            try:
                reply = await self._sent(host, method, url, headers, kwargs, MAX_BYTES)
            except TooLarge:
                raise
            except httpx.TransportError as exc:  # no answer in time, or a load error: one ping says why
                _error_line(host, type(exc).__name__)
                verdict = await light_check.after(self, url)
                if verdict.kind == light_check.OWN:
                    raise OwnConnectionDown(light_check.PAUSED_WORDS) from exc
                raise
            if reply.status_code >= 500:
                _error_line(host, f"http {reply.status_code}")
            if reply.status_code < 500:
                light_check.answered(host)  # a page came back, a refusal too: the connection works
            if reply.status_code == 403:
                check = bot_checks.shows_check(_body(reply), reply.headers)
                if posting and not check:
                    refusal_log.gone(host)  # counted for the night's line only: no refusal, pause or stop
                    return reply  # a removed posting's page: no refusal, the caller settles it as gone
                # An answer is an answer: the refusal is recorded first and no ping can turn it into "down" (found in
                # the 2026-12-01 code review, fetch-pacing-03; PRD 28.5e). A ping tells only a read that got no answer.
                seen = _seen(reply)
                refusal_log.refused(host, refusal_log.BOT_CHECK if check else 403, reply.headers.get("Retry-After"),
                                    facts=_facts(reply), seen=seen, action="stop_recorded")
                why = f"{host} showed a bot check ({seen})" if check else f"{scope} answered 403 ({seen})"
                await self._refused(url, host, scope, 403, why, check=check)
            if reply.status_code == 401:  # logged only: a 401 changes no stop, pace or rule here
                refusal_log.refused(host, 401, reply.headers.get("Retry-After"),
                                    answer=_answer_of(reply), facts=_facts(reply))
            if reply.status_code == 429:
                refusal_log.refused(host, 429, reply.headers.get("Retry-After"),
                                    answer=_answer_of(reply), facts=_facts(reply), seen=_seen(reply),
                                    action="floor_doubled")
                groups.slow_down(host, 2.0, MAX_RETRY_AFTER)  # a job system's gap doubles for the night
            if reply.status_code == 429 and groups.is_calm(groups.group_of_host(host)):
                # a calm job system is asked once (the owner, 2026-11-29: "make the improvements to the API process you
                # think will help"): a 429 ends the board for the night, no wait and no second try of the address, and
                # counts as any refusal does (`_refused`: the first pauses the board, the second stops it)
                await self._refused(url, host, scope, 429, f"{scope} answered 429 ({_seen(reply)})")
            if reply.status_code == 429 and attempt == 0 and patient:
                wait = retry_after(reply.headers.get("Retry-After"), UNASKED_WAIT)
                if wait > MAX_RETRY_AFTER:
                    # a wait longer than this read will take: the same rest as a second 429 (the owner, 2026-11-24)
                    why = (f"{host_stops.rest_subject(host)} answered 429 asking for a wait of {wait:.0f} seconds "
                           f"({_seen(reply)}), so it is {host_stops.REST_WORDS}")
                    await host_stops.record_fetch_rest(host, why)
                    raise Rested(why)
                async with time_box.waiting(f"the Retry-After of {host}", "backoff"):
                    await asyncio.sleep(wait)
                continue
            if reply.status_code == 429 and attempt == 1 and patient:
                # the wait was allowed and the answer is still "too many requests": a soft limit (PRD 28.5a), a rest
                # of the host and its job-system group for a day, never a stop for good
                asked = reply.headers.get("Retry-After")  # no header: no wait was asked (the default wait was ours)
                again = ("again after the wait it asked for" if asked else "again")
                seen = _seen(reply) if asked else f"no wait asked; exit: {egress.exit_name()}"
                why = f"{host_stops.rest_subject(host)} answered 429 {again} ({seen}), so it is {host_stops.REST_WORDS}"
                await host_stops.record_fetch_rest(host, why)
                raise Rested(why)
            if 200 <= reply.status_code < 300 or reply.status_code == 304:
                # a page was read, or answered "not modified": a first refusal on record here is forgotten
                await host_stops.record_fetch_success(url, reply.status_code)
                groups.calm_read(groups.group_of_host(host))
            return reply
        return reply

    async def _may_read(self, url: str, scope: str) -> None:
        """The checks before an address is sent: our own connection is not down, the board has not refused in this run,
        and no stop or rest holds it. Made at each attempt, not once, so a pause or stop recorded during a
        Retry-After wait ends the retry (found in the 2026-12-01 code review, fetch-pacing-09)."""
        host = urlsplit(url).hostname or ""
        if light_check.paused() and await light_check.resume(self):  # our own connection is down: nothing is read
            _held_back(host, scope, "own_connection")
            raise OwnConnectionDown(light_check.PAUSED_WORDS)
        if scope in self.refused_hosts:
            _held_back(host, scope, "refused_earlier")
            raise EarlierRefusal(f"{scope} refused an earlier request in this run")
        if why := host_stops.stopped_reason(url):  # a refusal or bot check stopped it (host_stops.py)
            _held_back(host, scope, "rested" if host_stops.is_rest(why) else "stopped")
            raise (HeldRest if host_stops.is_rest(why) else Stopped)(f"{scope} is stopped: {why}")

    async def _refused(self, url: str, host: str, scope: str, status: int, why: str, *, check: bool = False) -> None:
        """Record a refusal (`host_stops.record_fetch_refusal`) and raise `Refused`."""
        self.refused_hosts.add(scope)
        await host_stops.record_fetch_refusal(url, status, why, bot_checks.CODE if check else None, path="plain")
        group = groups.group_of_host(host)
        if groups.is_calm(group) and groups.calm_refused(group, scope):
            # three different boards of a calm job system refused in a row: the whole system rests for a day (24
            # hours, then to the next ticked hour; the owner's "improvements you think will help", in place of a 429
            # answered again after its wait, for this job system only)
            rest = (f"{host_stops.rest_subject(host)}: {groups.CALM_BOARDS_TO_REST} different boards refused in a row "
                    f"(the last answered {status}), so it is {host_stops.REST_WORDS}")
            await host_stops.record_fetch_rest(host, rest)
            raise Rested(rest)
        raise Refused(f"{scope} refused the request ({status})")

    async def _follow(self, method: str, url: str, headers: dict, kwargs: dict, *, patient: bool, page: bool,
                      cap: int, downgrade: bool = False, redirects: bool = True,
                      posting: bool = False) -> httpx.Response:
        """The request, and the redirects it meets, one hop at a time: each address is checked as public and (for a
        page) allowed, paced and counted like a first request. `page` False is a robots.txt, which is not itself held
        to robots.txt. A redirect from https to http is refused unless `downgrade` (a robots.txt's own redirects)."""
        history: list[httpx.Response] = []
        for _ in range(MAX_HOPS + 1):
            if not public_url(url):
                raise NotPublic(f"{urlsplit(url).hostname or 'that address'} is not on the public internet")
            if robots_kept.page_only(urlsplit(url).hostname or ""):  # read like a person, never plain (2.58.5)
                _held_back(urlsplit(url).hostname or "", "", "page_only")
                raise PageOnlyHost(f"{urlsplit(url).hostname} is read only in the page browser: nothing plain is sent")
            if page:
                reply = await self._page(method, url, headers, kwargs, patient, posting)
            else:
                reply = await self._sent(urlsplit(url).hostname or "", method, url, headers, kwargs, cap)
            where = reply.headers.get("location")
            if reply.status_code not in _REDIRECTS or not where or not redirects:
                reply.history = history
                return reply
            try:
                target = urljoin(url, where)
                there = urlsplit(target)
            except ValueError:  # a malformed address (an unclosed bracket): a redirect that cannot be followed
                raise NotPublic("a redirect to an address that is not valid") from None
            if not public_url(target):
                raise NotPublic(f"{there.hostname or 'that address'} is not on the public internet")
            here = urlsplit(url)
            if here.scheme == "https" and there.scheme != "https" and not downgrade:
                raise Refused(f"{here.hostname} redirected from https to {there.scheme or 'a bare address'}")
            history.append(reply)
            status = reply.status_code
            if (status == 303 and method != "HEAD") or (status in (301, 302) and method == "POST"):
                method = "GET"
                kwargs = {k: v for k, v in kwargs.items() if k not in _BODY_KEYS}
            kwargs = {k: v for k, v in kwargs.items() if k != "params"}
            if (there.hostname or "") != (here.hostname or ""):  # no sign-in or session goes on to another host
                headers = {k: v for k, v in headers.items()
                           if k.lower() not in ("authorization", "cookie", "x-calypso-csrf-token", "referer", "origin")}
                kwargs = {k: v for k, v in kwargs.items() if k not in ("auth", "cookies")}
            url = target
        raise httpx.TooManyRedirects(f"more than {MAX_HOPS} redirects", request=reply.request)

    async def request(self, method: str, url: str, *, patient: bool = True, **kwargs) -> httpx.Response:
        """One polite request. Raises Refused when the site says no (or the address is not a public one); returns any
        other answer as it came, redirects followed. `patient`: wait out a "too many requests" once (the night's reads);
        off, that answer comes back at once (a quick test of a site). `redirects` False: a redirect comes back as it
        is, not followed (a site whose redirect is itself an answer)."""
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9", **kwargs.pop("headers", {})}
        redirects = kwargs.pop("redirects", True)
        posting = bool(kwargs.pop("posting", False)) or _POSTING.get()  # one posting's own page (`posting_page`)
        reply = await self._follow(method, url, headers, kwargs, patient=patient, page=True, cap=MAX_BYTES,
                                   redirects=redirects, posting=posting)
        if (tap := _TAP.get()) is not None:
            tap.append(reply)
        return reply

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("POST", url, **kwargs)


@contextlib.contextmanager
def tapping() -> Iterator[list[httpx.Response]]:
    """Inside the block, every answer `Fetcher.request` returns to this task is also put in the list given, as it came
    (the bytes of the last hop's reply, not changed). The raw copy of a read is made from it."""
    answers: list[httpx.Response] = []
    token = _TAP.set(answers)
    try:
        yield answers
    finally:
        _TAP.reset(token)


#: What was read ahead of the transaction the task is in now, by the reader's own key (`read_ahead`).
_AHEAD: contextvars.ContextVar[dict | None] = contextvars.ContextVar("polite_ahead", default=None)


@contextlib.contextmanager
def read_ahead(answers: dict | None) -> Iterator[None]:
    """Inside the block, `ahead(key)` hands back what was read for `key` before the transaction began. For work that
    must read the network inside a transaction it cannot end: a process step, which runs inside the engine's own
    transaction (a savepoint, often). The code that starts the step reads first, with no transaction open
    (`db.release`), and the step takes what was read instead of reading itself. A key the read did not reach is read
    by the step as before (and `db.outside_transaction` says so)."""
    merged = {**(_AHEAD.get() or {}), **(answers or {})}
    token = _AHEAD.set(merged)
    try:
        yield
    finally:
        _AHEAD.reset(token)


#: What `ahead` answers for a key nothing was read for.
NOT_AHEAD = object()


def ahead(key: object) -> object:
    """What was read for `key` ahead of the transaction (`read_ahead`), else `NOT_AHEAD`."""
    return (_AHEAD.get() or {}).get(key, NOT_AHEAD)


def make() -> Fetcher:
    """The fetcher every read of the app's own code goes through: the polite one, which honours robots.txt, keeps to
    about a request a second to a host, says what it is and reads only public addresses. Tests replace this one
    attribute to answer without the network; a caller always calls it as `polite.make()`, never imports the name."""
    return Fetcher()


#: The HTTP statuses that say a page or a job system's posting no longer exists. Nothing else does.
_GONE_STATUSES = (404, 410)


@contextlib.contextmanager
def posting_page() -> Iterator[None]:
    """Inside the block, every request this task makes is one posting's own page or detail call, not a listing or a
    search: a bare 403 on it (no bot check) is the posting taken down, never a refusal of the host (`Fetcher._page`).
    A job system's `detail` call is wrapped in it by its caller; a request for a list stays outside it."""
    token = _POSTING.set(True)
    try:
        with functions.doing(functions.READING_ROLE_PAGES, explicit=True):  # a posting's own page: layer 1 of the tag
            yield
    finally:
        _POSTING.reset(token)


def _body(reply: httpx.Response) -> str:
    try:
        return reply.text
    except Exception:  # an answer that cannot be decoded shows no words
        return ""


def gone(link: str, status: int | None) -> str | None:
    """What the evidence of a source that answered 404 or 410 says, for the role's history, or None for any other
    status (a block, a rate limit, a 5xx or no answer is never "gone"). The one place the rule is written."""
    if status not in _GONE_STATUSES:
        return None
    return f"{link} answered HTTP {status}, which means the page or the posting does not exist."


def posting_gone(link: str, status: int | None, html: str | None = None, headers=None) -> str | None:
    """What the evidence of one posting's page says when the posting is gone: `gone` (a 404 or 410), or a 403 that shows
    no bot check (the owner, 2026-11-23: a 403 counts against a site only when it shows a bot check or comes from a
    listing or search page; "Two postings being removed isn't a sign the site is blocking us."). A 403 with a bot check
    (`html`, `headers`: what the answer showed) is not gone. None for any other status. The one place the rule is
    written; every read of a posting's own page asks this, never `gone` alone."""
    if said := gone(link, status):
        return said
    if status == 403 and not bot_checks.shows_check(html, headers):
        return (f"{link} answered HTTP 403 with no bot check, which for one posting's page means the posting was "
                "taken down.")
    return None


def timeup(fetch: object) -> bool:
    """Whether the read `fetch` belongs to has run out of its time. A loop over boards, pages or postings asks this
    between its requests and stops there, keeping what it has read and marking what it read as not the whole. A
    stand-in without a deadline never runs out."""
    deadline = getattr(fetch, "deadline", None)
    return deadline is not None and time.monotonic() >= deadline


def learning_fetcher(seconds: float) -> Fetcher:
    """A fetcher for a site project's learning reads (a skill's trial, the check): `seconds` to finish, ranked after
    the night's scan, turned away while the scan reads its group (`ScanFirst`), paced on its own pacer."""
    fetch = give_time(make(), seconds)
    fetch.learning = True
    return fetch


def give_time(fetch: Fetcher, seconds: float) -> Fetcher:
    """Give `fetch` `seconds` from now to finish its read (`timeup` then says so); hands it back."""
    fetch.deadline = time.monotonic() + seconds
    return fetch
