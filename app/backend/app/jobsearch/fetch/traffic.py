"""What the app downloads in a night, counted (the owner, 2026-11-27: "yes count plain reads too"). Two tallies: the
page browser's page loads with the bytes of every answer its tabs received, and the plain HTTP reads' requests with the
bytes received. A plain read's bytes are the body as it came over the wire (compressed, before it is decoded; the
headers are not counted); a 304 is a request with its few bytes, and is counted as one that came back unchanged. The
page browser's bytes are what Playwright says the answer's body and headers took on the wire (`request.sizes()`), else
the answer's own Content-Length, and an answer that says neither counts nothing, so they are a floor. Memory only, for
one process, never reset (2.48.0, `work/resources.py`: a restart is a new process, and the night log's windows add up
across them): `refusal_log.new_night` (called by `groups.begin`) only notes where the night began, so the night's figure
is a difference (`figures`, `line`). Reads nothing, sends nothing, changes no stop, pace or rule; `line()` is the
words the night's summary carries (docs/PRD.md 28.8c)."""

import asyncio
import contextlib
import logging
import os
import time
from collections import Counter
from datetime import UTC, datetime

from app import night_log

STARTED = datetime.now(UTC)  # when this process began counting: a restart loses what the counters held

_plain = [0, 0]  # requests, bytes
_unchanged = [0]  # plain requests answered 304
_pages = [0, 0]  # page loads, bytes
_sites: dict[str, set[str]] = {"plain": set(), "browser": set()}  # the hosts reached, by way of reading
_memory = [0]  # the page browser's largest size seen tonight, in bytes (a peak, not a counter)
_base = {"plain": [0, 0], "unchanged": 0, "pages": [0, 0]}  # the counters' values when tonight began


def new_night() -> None:
    """A new search day: the counters go on (they are never reset); tonight's figures are their change from here."""
    _base["plain"] = list(_plain)
    _base["unchanged"] = _unchanged[0]
    _base["pages"] = list(_pages)
    _memory[0] = 0
    for hosts in _sites.values():
        hosts.clear()


def plain_request(host: str | None = None, purpose: str | None = None) -> None:
    """A plain HTTP request was sent (to `host`, when the caller says; `purpose`: what the read is for, for the
    meter)."""
    _plain[0] += 1
    if host:
        _sites["plain"].add(host.lower())
        meter.request(host, PLAIN, purpose)


def plain_unchanged() -> None:
    """A plain request was answered 304: nothing had changed."""
    _unchanged[0] += 1


def plain_bytes(n: int, host: str | None = None) -> None:
    """`n` bytes of a plain request's answer were received, as sent over the wire."""
    _plain[1] += max(int(n or 0), 0)
    if host:
        meter.entry(host, PLAIN).bytes_in += max(int(n or 0), 0)


def page_load(host: str | None = None) -> None:
    """The page browser began to load a page (of `host`, when the caller says)."""
    _pages[0] += 1
    try:
        from app.jobsearch.work import resources

        resources.page_load()  # to the function of the task that began the load
    except Exception:
        pass
    if host:
        _sites["browser"].add(host.lower())
        meter.request(host, PAGE, "page")


def memory(n: int | None) -> None:
    """The page browser held `n` bytes when it was last looked at (every 30 seconds): the night keeps the largest."""
    _memory[0] = max(_memory[0], int(n or 0))


def figures() -> dict:
    """The night's downloads and the browser's peak size as numbers, for the night's scorecard
    (`work/scorecard.py`)."""
    return {"plain_requests": _plain[0] - _base["plain"][0], "plain_bytes": _plain[1] - _base["plain"][1],
            "plain_unchanged": _unchanged[0] - _base["unchanged"],
            "page_loads": _pages[0] - _base["pages"][0], "page_bytes": _pages[1] - _base["pages"][1],
            "browser_peak_bytes": _memory[0],
            "plain_hosts": len(_sites["plain"]), "browser_hosts": len(_sites["browser"]),
            "started": STARTED}


def page_bytes(n: int) -> None:
    """`n` bytes of one answer a page browser tab received."""
    _pages[1] += max(int(n or 0), 0)


def _size(n: int) -> str:
    for unit, step in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= step:
            return f"{n / step:,.1f} {unit}"
    return f"{n:,} bytes"


def line(day: dict | None = None) -> str | None:
    """The night's downloads in one plain sentence, or None when nothing was downloaded. From `day` (`plain_requests`,
    `plain_bytes`, `plain_unchanged`, `page_loads`, `page_bytes`) when it is given; else this process's change since
    the night began plus what earlier processes of the same day had stored (`day_counts.carried`: an engine restarted
    in the night does not lose what the first one downloaded; the owner, 2026-12-08)."""
    if day is None:
        from app.jobsearch.fetch import day_counts  # (it imports this module)

        carried = day_counts.carried()
        day = {"plain_requests": _plain[0] - _base["plain"][0], "plain_bytes": _plain[1] - _base["plain"][1],
               "plain_unchanged": _unchanged[0] - _base["unchanged"],
               "page_loads": _pages[0] - _base["pages"][0], "page_bytes": _pages[1] - _base["pages"][1]}
        day = {name: int(value + carried.get(name, 0)) for name, value in day.items()}
    requests, plain = int(day.get("plain_requests") or 0), int(day.get("plain_bytes") or 0)
    loads, pages = int(day.get("page_loads") or 0), int(day.get("page_bytes") or 0)
    if not requests and not loads:
        return None
    parts = []
    if requests:
        said = f"{requests:,} plain {'request' if requests == 1 else 'requests'}, {_size(plain)} "
        said += "(as sent over the wire, compressed)"
        if unchanged := int(day.get("plain_unchanged") or 0):
            said += f", {unchanged:,} came back unchanged"
        parts.append(said)
    if loads:
        parts.append(f"{loads:,} page {'load' if loads == 1 else 'loads'} in the page browser, {_size(pages)} "
                     "(at least, as the browser counted it)")
    return "Downloaded tonight: " + "; ".join(parts) + "."


# --- the 15-minute meter (the night log, `night.log`) -----------------------------------------------------------------
# One `meter` line per host and way of reading (plain or page) for each 15 minutes, with the process id and the window,
# so the lines of two programs, or of a restart, add up to the night's real traffic. Hosts only: never a path, a query
# or a header. Log only: it counts what the fetcher and the page browser already do and changes nothing of them.

PLAIN, PAGE = "plain", "page"
#: The seconds one meter window lasts, and how many hosts have a row of their own (the rest are one "others" row).
WINDOW_SECONDS = 900.0
#: The window's wait, kept here: a test that makes `asyncio.sleep` return at once must not spin the meter's loop.
_SLEEP = asyncio.sleep
TOP_HOSTS = 12
MS_KEPT = 2000
#: A test replaces them: the monotonic clock and the wall clock (local, with its offset).
CLOCK = time.monotonic
WALL = lambda: datetime.now().astimezone()  # noqa: E731
_log = logging.getLogger("app.night.fetch")


def n(value: float | int) -> str:
    """A number as the text a night line carries (`night_log` keeps a bare number only for its allow-listed keys)."""
    return str(round(value, 1)) if isinstance(value, float) else str(value)


def local(when: datetime | None = None) -> str:
    """A moment as local ISO time with its offset, to the second."""
    return (when or WALL()).astimezone().isoformat(timespec="seconds")


def say(event: str, *, warn: bool = False, **fields: object) -> None:
    """One night line from the fetch layer (WARNING when `warn`). Numbers are written as text. Never raises."""
    try:
        shown = {k: (n(v) if isinstance(v, int | float) and not isinstance(v, bool) else v) for k, v in fields.items()}
        text = night_log.line(event, **shown)
        (_log.warning if warn else _log.info)(text)
    except Exception:  # a log that fails says nothing
        return


class _Limit:
    """How many times a key was let through in the current period (`allow`)."""

    def __init__(self, start: float) -> None:
        self.start, self.count = start, 0


_limits = night_log.Bounded(2048)


def allow(key: object, limit: int = 1, period: float = 3600.0) -> bool:
    """True for the first `limit` askings of `key` in each `period` seconds (and counts them); False after."""
    at = CLOCK()
    found = _limits.get(key)
    if found is None or at - found.start >= period:
        found = _Limit(at)
        _limits[key] = found
    found.count += 1
    return found.count <= limit


class _Row:
    """One host's way of reading in one window."""

    def __init__(self) -> None:
        self.req = 0
        self.status: Counter[str] = Counter()
        self.bytes_in = 0
        self.ms: list[int] = []
        self.purposes: Counter[str] = Counter()
        self.last: float | None = None
        self.gap_min: float | None = None
        self.over_pace = 0
        self.errors = 0
        self.inflight = 0
        self.inflight_max = 0
        self.pace_sleep = 0.0
        self.held_back = 0


def _bucket(status: int) -> str:
    if status in (304, 401, 403, 404, 410, 429):
        return str(status)
    return f"{status // 100}xx" if 100 <= status < 600 else "other"


def _percent(values: list[int], share: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * share), len(ordered) - 1)]


class Meter:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], _Row] = {}
        self.began = WALL()
        self.task: asyncio.Task | None = None
        self.final = False
        self.started_said = False

    def reset(self) -> None:
        """Forget everything (a test's start)."""
        self.rows.clear()
        self.began = WALL()
        self.task, self.final, self.started_said = None, False, False
        _limits.clear()

    def entry(self, host: str, via: str) -> _Row:
        key = (host.lower(), via)
        row = self.rows.get(key)
        if row is None:
            row = self.rows[key] = _Row()
        return row

    def request(self, host: str, via: str, purpose: str | None = None) -> None:
        """A request began (a plain one sent, a page begun to load)."""
        row = self.entry(host, via)
        at = CLOCK()
        row.req += 1
        row.purposes[purpose or "page"] += 1
        if row.last is not None:
            gap = at - row.last
            row.gap_min = gap if row.gap_min is None else min(row.gap_min, gap)
        row.last = at
        row.inflight += 1
        row.inflight_max = max(row.inflight_max, row.inflight)
        self.ensure_started()

    def done(self, host: str, via: str) -> None:
        """The request's answer (or failure) is in."""
        row = self.entry(host, via)
        row.inflight = max(row.inflight - 1, 0)

    def answer(self, host: str, via: str, status: int, ms: float) -> None:
        row = self.entry(host, via)
        row.status[_bucket(int(status))] += 1
        if len(row.ms) < MS_KEPT:
            row.ms.append(int(ms))

    def ensure_started(self) -> None:
        if self.final or (self.task is not None and not self.task.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop: the lines are written by `flush` when someone asks
        if not self.started_said:
            self.started_said = True
            say("meter.start", pid=os.getpid(), window=int(WINDOW_SECONDS), at=local())
        self.task = loop.create_task(self._run())

    async def _run(self) -> None:
        try:
            while True:
                # a window ends at a quarter of the hour (UTC), so the lines of two programs, or of a restart, share
                # their windows (`work/resources.py`)
                await _SLEEP(WINDOW_SECONDS - time.time() % WINDOW_SECONDS)
                self.flush()
        except asyncio.CancelledError:
            self.flush(final=True)  # before the loop closes: the last window is written at the stop
            raise

    def flush(self, final: bool = False) -> None:
        """Write the window's lines (the top `TOP_HOSTS` hosts, one row for the rest, one total) and begin the next."""
        if final and self.final:
            return
        self.final = self.final or final
        ended, began = WALL(), self.began
        self.began = ended
        rows, self.rows = self.rows, {}
        window = f"{local(began)}/{local(ended)}"
        ranked = sorted(rows.items(), key=lambda item: item[1].req, reverse=True)
        others = _Row()
        total = {PLAIN: [0, 0], PAGE: [0, 0]}
        over = 0
        for rank, ((host, via), row) in enumerate(ranked):
            total[via][0] += row.req
            total[via][1] += row.bytes_in
            over += row.over_pace
            if rank < TOP_HOSTS:
                self._line(host, via, row, window)
            else:
                others.req += row.req
                others.bytes_in += row.bytes_in
                others.over_pace += row.over_pace
                others.errors += row.errors
                others.status.update(row.status)
                others.purposes.update(row.purposes)
                others.ms.extend(row.ms)
        if others.req:
            self._line("others", "mixed", others, window)
        if rows or final:
            say("meter.total", pid=os.getpid(), window=window, plain_req=total[PLAIN][0], plain_bytes=total[PLAIN][1],
                page_loads=total[PAGE][0], page_bytes_floor=_pages[1], over_pace=over, hosts=len(rows), final=final)
        _resources(final, began, ended)
        if final:
            say("meter.stop", pid=os.getpid(), at=local(ended))
        else:
            from app import egress
            from app.jobsearch.fetch import light_check

            egress.heartbeat()
            light_check.heartbeat()

    @staticmethod
    def _line(host: str, via: str, row: _Row, window: str) -> None:
        say("meter", host=host, via=via, pid=os.getpid(), window=window, req=row.req,
            status=",".join(f"{k}:{v}" for k, v in row.status.most_common(6)) or "none",
            wire_bytes_in=row.bytes_in, ms_p50=_percent(row.ms, 0.5), ms_p95=_percent(row.ms, 0.95),
            purposes=",".join(f"{k}:{v}" for k, v in row.purposes.most_common(5)) or "none",
            gap_min=round(row.gap_min, 1) if row.gap_min is not None else "none", over_pace=row.over_pace,
            in_flight_max=row.inflight_max, pace_sleep=round(row.pace_sleep, 1), errors=row.errors,
            held_back=row.held_back)

    async def stop(self, timeout: float = 5.0) -> None:
        """The program is stopping: end the window's task and write the last lines, whatever a drain of the task does
        (a task that does not finish in `timeout` seconds is left, and the lines are written here)."""
        task = self.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError, Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout)
        self.flush(final=True)


def _resources(final: bool, began: datetime, ended: datetime) -> None:
    """The same window's resource lines (`work/resources.py`): one flush, the meter's, writes both."""
    try:
        from app.jobsearch.work import resources

        resources.flush(final, began=began, ended=ended)
    except Exception:  # a log that fails says nothing
        return


meter = Meter()


async def stop_meter(timeout: float = 5.0) -> None:
    """Write the meter's last lines. Called by a program's stop path before its loop closes."""
    await meter.stop(timeout)


def request_answered(host: str, status: int, ms: float, via: str = PLAIN) -> None:
    """A request to `host` was answered `status` in `ms` milliseconds (the meter's status mix and times)."""
    meter.answer(host, via, status, ms)
    meter.done(host, via)


def request_failed(host: str, via: str = PLAIN) -> None:
    """A request to `host` got no answer (a transport error, a timeout): counted in the meter."""
    meter.entry(host, via).errors += 1
    meter.done(host, via)


def over_pace(host: str) -> None:
    meter.entry(host, PLAIN).over_pace += 1


def held_back(host: str) -> None:
    meter.entry(host, PLAIN).held_back += 1


def paced(host: str, seconds: float) -> None:
    """`seconds` were slept for the pace of `host`."""
    meter.entry(host, PLAIN).pace_sleep += max(seconds, 0.0)
