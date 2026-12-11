"""One log line for each refusal (a 429, a 403, a bot check), with what came before it, so the log can say whether
refusals come from the app's pace or from the exit's address (the owner, 2026-11-24): a refusal on request 2 is not
about pace, one on request 300 may be. The line is written for the polite fetcher's refusals and for the page browser's
page loads. Log only: it changes no stop, pace or rule, and nothing here is stored. The counts are in memory for one
night and begin again when a new search day starts (`groups.begin` calls `new_night`)."""

import contextlib
import contextvars
import logging
import statistics
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from app import egress
from app.jobsearch.fetch import groups, traffic

log = logging.getLogger(__name__)

#: A test replaces it.
CLOCK: Callable[[], float] = time.monotonic
#: The wall clock the night's line names times by. A test replaces it.
WALL: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731

BOT_CHECK = "bot check"

#: The kinds of request a refusal's record names (`reading`): what the read was for.
BOARD_SESSION, FEED, DESCRIPTION, ROBOTS, GUEST_PAGE, SEARCH, PAGE = (
    "board session", "feed", "description", "robots", "guest page", "search", "page")
#: What a caller says its requests are for (`reading`); None: the fetcher says by what it knows of the request.
KIND: contextvars.ContextVar[str | None] = contextvars.ContextVar("refusal_kind", default=None)
#: Headers whose value is never logged, only its length: a cookie, a credential or a token. Names only are kept.
_SECRET_NAMES = ("cookie", "authorization", "token", "csrf", "api-key", "apikey", "secret")


@contextlib.contextmanager
def reading(kind: str) -> Iterator[None]:
    """Inside the block the requests are for `kind`: a refusal's record says so, and so does the night's resource
    ledger, which takes the function a request is for from its kind when no explicit tag says otherwise
    (`work/functions.py`, layer 2: a feed, search or board session is `reading_sites`; a description, guest page or
    posting's own page is `reading_role_pages`). It changes no stop, pace or rule."""
    token = KIND.set(kind)
    try:
        yield
    finally:
        KIND.reset(token)


@dataclass(frozen=True)
class Facts:
    """What a refused request looked like, to compare with a normal browser's: the headers as sent, the protocol, the
    TLS/ALPN note where it is known, and the kind of request. `headers` are (name, value) pairs."""
    headers: Iterable[tuple[str, str]]
    protocol: str | None = None
    tls: str | None = None
    kind: str | None = None


def redacted(headers: Iterable[tuple[str, str]]) -> tuple[str, int]:
    """(the headers as one text with each secret's value replaced by its length, how many cookies the request held).
    A cookie, an authorization or a token header never shows a value."""
    parts: list[str] = []
    cookies = 0
    for name, value in headers:
        value = str(value)
        low = str(name).lower()
        if low == "cookie":
            cookies += sum(1 for piece in value.split(";") if piece.strip())
        if any(word in low for word in _SECRET_NAMES):
            value = f"<{len(value)} chars>"
        parts.append(f"{name}: {value}")
    return "; ".join(parts), cookies

_night: str | None = None
_hosts: dict[str, list[float]] = {}  # host or group -> [requests, the clock at the first]
#: Per host, tonight: when the last request went and which fetcher sent it, how many answers came back unrefused, the
#: gap the refused request followed, and the hosts whose request headers the night log already carries.
_last_sent: dict[str, tuple[float, int | None]] = {}
_ok: dict[str, int] = {}
_gap_prev: dict[str, float] = {}
_headers_said: set[str] = set()
#: Postings answered with a bare 403 tonight, per host: the posting was taken down, no refusal (`gone`).
_gone: dict[str, int] = {}
#: The module paths a request's caller is not (the fetcher's own frames), for the pace-breach line.
_OWN = ("app.jobsearch.fetch.", "asyncio", "contextlib", "httpx", "httpcore", "anyio")


class _Tally:
    """One job system's night: what was asked and how it was answered (`night_line`)."""

    def __init__(self) -> None:
        self.requests = 0
        self.answered = 0
        self.refused = 0  # answered 429
        self.other = 0
        self.first: datetime | None = None
        self.last: datetime | None = None
        self.last_sent: float | None = None
        self.shortest: float | None = None
        self.rested: datetime | None = None
        self.gone = 0  # postings answered with a bare 403 (taken down)
        self.gaps: list[float] = []  # the seconds between its requests tonight (bounded)


_systems: dict[str, _Tally] = {}  # job-system group key -> its night


def new_night(night: str) -> None:
    """A new search day: the counts begin again. The same day again leaves them."""
    global _night
    if night != _night:
        began_before = _night is not None  # a process's first night is a start, not a new day
        _night = night
        _hosts.clear()
        _systems.clear()
        _last_sent.clear()
        _ok.clear()
        _gap_prev.clear()
        _headers_said.clear()
        _gone.clear()
        traffic.new_night()
        from app.jobsearch.fetch import polite  # (it imports this module)
        polite.forget_down(kept_too=began_before)  # a host whose robots.txt could not be had is asked again


def _caller() -> str:
    """`module:function` of the code that asked for the request: the first frame outside the fetcher's own."""
    try:
        frame = sys._getframe(2)
        while frame is not None:
            module = frame.f_globals.get("__name__", "")
            if not module.startswith(_OWN):
                return f"{module.removeprefix('app.jobsearch.')}:{frame.f_code.co_name}"
            frame = frame.f_back
    except Exception:
        return "unknown"
    return "unknown"


def _tag(fetcher: int | None) -> str:
    return "none" if fetcher is None else f"{fetcher & 0xFFFF:04x}"


def sent(host: str, asked: float | None = None, fetcher: int | None = None) -> None:
    """One request was sent to `host` (counted for its job-system group too, where it has one). `asked` (seconds): the
    gap the fetcher keeps at this host; a request that follows the last one by under half of it breaches the pace, and
    is said in the night log (the first 3 of each host in an hour; the rest are counted in the meter). `fetcher`: who
    sent it (an id), so the line can name both senders."""
    host = (host or "").lower()
    if not host:
        return
    keys = [host]
    group = groups.group_of_host(host)
    if groups.is_system(group):
        keys.append(group)
        tally = _systems.setdefault(group, _Tally())
        tally.requests += 1
        tally.first = tally.first or WALL()
        tally.last = WALL()
        if tally.last_sent is not None:
            between = CLOCK() - tally.last_sent
            if tally.shortest is None or between < tally.shortest:
                tally.shortest = between
            if len(tally.gaps) < 5000:
                tally.gaps.append(between)
        tally.last_sent = CLOCK()
    at = CLOCK()
    before = _last_sent.get(host)
    _last_sent[host] = (at, fetcher)
    if before is not None:
        _gap_prev[host] = at - before[0]
        if asked and fetcher is not None and at - before[0] < asked * 0.5:
            traffic.over_pace(host)
            if traffic.allow(("breach", host), 3, 3600.0):
                traffic.say("pace.breach", warn=True, host=host, gap=round(at - before[0], 2), asked=round(asked, 2),
                            fetcher=_tag(fetcher), prev_fetcher=_tag(before[1]), purpose=KIND.get() or PAGE,
                            caller=_caller())
    for key in keys:
        entry = _hosts.setdefault(key, [0, at])
        entry[0] += 1


def refused(host: str, status: int | str, retry_after: str | None = None,
            session: tuple[str, int] | None = None, answer: str | None = None, facts: Facts | None = None,
            seen: str | None = None, action: str | None = None) -> None:
    """Log one refusal as ONE night line: the host, the status (or `BOT_CHECK`), the requests sent to the host and to
    its job-system group since the night's read began, the seconds since the first of them, the wait asked for, the
    exit's name, how many answers came back unrefused before it (`ok_before`), the gap the refused request followed
    (`gap_prev`), the action taken (`action`), and what the request looked like (kind, protocol, TLS, the number of
    cookies it held and, for the first refusal of each host in a night only, the names of its headers in the order
    sent, never a value). For a request of the polite fetcher it adds whether the request rode a session (`warm`) or
    not (`cold`). `answer` says who answered (the `Server` header and the body's first words); `seen` what the fetcher
    saw of the reply. It replaces the three lines a refusal wrote before (2.48.0)."""
    host = (host or "").lower()
    entry = _hosts.get(host)
    group = groups.group_of_host(host)
    in_group = _hosts.get(group) if groups.is_system(group) else None
    first = min((e[1] for e in (entry, in_group) if e), default=CLOCK())
    fields: dict[str, object] = {
        "host": host, "status": str(status), "requests_host": int(entry[0]) if entry else 0,
        "requests_system": int(in_group[0]) if in_group else "none", "since_first_s": round(CLOCK() - first),
        "retry_after": retry_after or "none", "exit": egress.exit_name(), "ok_before": _ok.get(host, 0),
        "gap_prev": round(_gap_prev[host], 1) if host in _gap_prev else "none", "action": action or "recorded"}
    if session is not None:
        fields["session"], fields["session_cookies"] = session[0], session[1]
    if answer is not None:
        fields["answer"] = answer
    if seen is not None:
        fields["seen"] = seen
    if facts is not None:
        facts_headers = list(facts.headers)
        _, cookies = redacted(facts_headers)
        fields.update(kind=facts.kind or KIND.get() or PAGE, protocol=facts.protocol or "unknown",
                      tls=facts.tls or "unknown", vpn=bool(egress.proxy_url()), cookies=cookies,
                      has_retry_after=bool(retry_after))
        if host not in _headers_said:
            _headers_said.add(host)
            # the names in the order sent, never a value (a normal browser's order is what it is compared with)
            fields["header_names"] = ",".join(str(name) for name, _ in facts_headers)
    traffic.say("refusal", warn=True, **fields)


def answered(host: str, status: int) -> None:
    """The answer to a request sent to `host`: counted for its job system (a 2xx-3xx answered, a 429, any other)."""
    if status < 400:
        _ok[(host or "").lower()] = _ok.get((host or "").lower(), 0) + 1
    group = groups.group_of_host((host or "").lower())
    tally = _systems.get(group) if groups.is_system(group) else None
    if tally is None:
        return
    if status == 429:
        tally.refused += 1
    elif status < 400:
        tally.answered += 1
    else:
        tally.other += 1


def gone(host: str) -> None:
    """A posting's page answered a bare 403: the posting is gone. It is no refusal and counts toward no stop or pause;
    it is counted here for the night's line, and the first one of each host in a night is said in the log."""
    host = (host or "").lower()
    if not host:
        return
    _gone[host] = _gone.get(host, 0) + 1
    group = groups.group_of_host(host)
    if groups.is_system(group):
        _systems.setdefault(group, _Tally()).gone += 1
    if _gone[host] == 1:
        traffic.say("posting_gone", host=host, status=403, why="a bare 403 on a posting's page: taken down, no refusal")


def gone_count(host: str) -> int:
    """How many postings of this host answered a bare 403 tonight."""
    return _gone.get((host or "").lower(), 0)


def rested(group: str) -> None:
    """The job system's group was rested (the line says when)."""
    tally = _systems.get(group)
    if tally is not None and tally.rested is None:
        tally.rested = WALL()


def _clock(when: datetime) -> str:
    """A moment in the owner's local time with its offset (the night's lines are all local)."""
    return when.astimezone().strftime("%H:%M%z")


def night_line(group: str) -> str | None:
    """One line for a job system's night, or None for a group that is no job system's or made no request. Times are
    local, with the offset; it ends with the gaps actually kept (median and longest)."""
    tally = _systems.get(group)
    if tally is None or not tally.requests or tally.first is None or tally.last is None:
        return None
    gap = "none" if tally.shortest is None else f"{tally.shortest:.0f} s"
    spread = ("none" if not tally.gaps else
              f"median {statistics.median(tally.gaps):.0f} s, longest {max(tally.gaps):.0f} s")
    return (f"job system {group.split(':', 1)[-1]} tonight: {tally.requests} requests "
            f"{_clock(tally.first)} to {_clock(tally.last)}; {tally.answered} answered, {tally.refused} answered 429, "
            f"{tally.other} other; shortest gap {gap}; gaps {spread}; "
            + (f"rested {_clock(tally.rested)}" if tally.rested else "not rested")
            + (f", {tally.gone} postings gone" if tally.gone else ""))


def write_night_line(group: str) -> None:
    """Write the job system's night as one night line, in local time with its offset (nothing for a group that made no
    request)."""
    tally = _systems.get(group)
    if tally is None or not tally.requests or tally.first is None or tally.last is None:
        return
    traffic.say(
        "job_system.night", system=group.split(":", 1)[-1], requests=tally.requests,
        first=traffic.local(tally.first), last=traffic.local(tally.last), answered=tally.answered,
        answered_429=tally.refused, other=tally.other,
        shortest_gap_s=round(tally.shortest) if tally.shortest is not None else "none",
        median_gap_s=round(statistics.median(tally.gaps)) if tally.gaps else "none",
        longest_gap_s=round(max(tally.gaps)) if tally.gaps else "none",
        rested=traffic.local(tally.rested) if tally.rested else "no")
