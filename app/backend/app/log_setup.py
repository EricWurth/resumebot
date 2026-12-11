"""The app's log set-up, shared by the programs: the page and the engine each call it as they start.

One line format for the app's own lines and uvicorn's: ISO time with its UTC offset, program, pid, level, logger and
message."""

import asyncio
import datetime as dt
import logging
import random
import sys
import time
import traceback
import types
from typing import TYPE_CHECKING

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import night_log, program

if TYPE_CHECKING:
    from app.jobsearch.work import windows

#: The one line format. `program` and the offset time are put on each record by `LogFormatter`.
FORMAT = "%(asctime)s %(program)s %(process)d %(levelname)s %(name)s: %(message)s"


class LogFormatter(logging.Formatter):
    """`FORMAT` with the time as ISO 8601 with its UTC offset and the program that wrote the line."""

    def __init__(self, fmt: str | None = None, datefmt: str | None = None, *args: object, **kwargs: object) -> None:
        super().__init__(fmt or FORMAT, datefmt)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return dt.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")

    def format(self, record: logging.LogRecord) -> str:
        record.program = getattr(program, "PROGRAM", None) or "-"
        return super().format(record)


class DropQuery(logging.Filter):
    """uvicorn's access line without the query string, which may hold a key or the owner's own words."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = (args[0], args[1], args[2].split("?", 1)[0], *args[3:])
        return True


#: Paths the pages and the lanes ask all day: their answered 2xx and 3xx are not logged one by one.
QUIET_PREFIXES = ("/health", "/mcp", "/api/v1/agent/")
#: How often the dropped access lines are summed up in the night log: seconds.
SUMMARY_EVERY = 3600.0
#: How long an identical traceback is written in full only once: seconds.
REPEAT_WINDOW = 600.0


class QuietAccess(logging.Filter):
    """Drops uvicorn's access lines for the paths asked all day (`QUIET_PREFIXES`) when they were answered 2xx or 3xx,
    and keeps every 4xx and 5xx. What was dropped is counted and said in one night-log line (`access_summary`) at the
    first access line after `SUMMARY_EVERY`, and by `flush`."""

    def __init__(self) -> None:
        super().__init__()
        self.dropped = 0
        self.since = time.monotonic()

    def flush(self, now: float | None = None) -> None:
        """Say the count (when it is above 0) and start again."""
        at = time.monotonic() if now is None else now
        if self.dropped:
            night_log.emit("access", "access_summary", dropped=self.dropped, seconds=int(at - self.since))
        self.dropped = 0
        self.since = at

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        keep = True
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str) and isinstance(args[4], int):
            path = args[2].split("?", 1)[0]
            if path.startswith(QUIET_PREFIXES) and 200 <= args[4] < 400:
                self.dropped += 1
                keep = False
        now = time.monotonic()
        if now - self.since >= SUMMARY_EVERY:
            self.flush(now)
        return keep


def _harmless(exc: BaseException) -> bool:
    """A restart's cancel, or a client that gave up on its connection: nothing the app did wrong."""
    return isinstance(exc, asyncio.CancelledError) or (isinstance(exc, OSError) and _belongs_to_one_connection(exc))


class TracebackFilter(logging.Filter):
    """What a log line's traceback is worth. A `Busy` (the app asked to try again; nothing was changed) is one line,
    with no traceback. A traceback seen before within `REPEAT_WINDOW` (the same exception type from the same last
    frame) is one line too, saying how many were left out. A line that says a process file "doesn't load" is written
    once for each program start, with its traceback, and not again."""

    def __init__(self) -> None:
        super().__init__()
        self.seen = night_log.Bounded(128)  # signature -> [time of the full one, the ones left out since]
        self.once = night_log.Bounded(32)

    @staticmethod
    def _signature(exc: BaseException) -> str:
        frames = traceback.extract_tb(exc.__traceback__)
        where = f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "?"
        return f"{type(exc).__name__}@{where}"

    @staticmethod
    def _busy(exc: BaseException) -> bool:
        from app import db  # asked late: db is a heavier module than this one

        try:
            return db.is_busy(exc)
        except Exception:
            return False

    def filter(self, record: logging.LogRecord) -> bool:
        info = record.exc_info
        if info and info[1] is not None and _harmless(info[1]):
            record.levelno, record.levelname = logging.DEBUG, "DEBUG"  # written only in debug mode
            from app import settings as app_settings

            return bool(app_settings.settings.debug)
        if isinstance(record.msg, str) and record.msg.endswith("doesn't load as a process"):
            key = (record.msg, record.args if isinstance(record.args, tuple) else None)
            if key in self.once:
                return False
            self.once[key] = True
        info = record.exc_info
        if not info or info[1] is None:
            return True
        exc = info[1]
        if self._busy(exc):
            record.msg = f"{record.getMessage()}: Busy: the database was busy; nothing was changed"
            record.args = None
            record.exc_info = record.exc_text = None
            return True
        signature = self._signature(exc)
        now = time.monotonic()
        entry = self.seen.get(signature)
        if entry is not None and now - entry[0] < REPEAT_WINDOW:
            entry[1] += 1
            record.msg = (f"{record.getMessage()}: {type(exc).__name__} "
                          f"(seen {entry[1] + 1} times; the traceback was written once)")
            record.args = None
            record.exc_info = record.exc_text = None
            return True
        self.seen[signature] = [now, 0]
        return True


def loop_exception_handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """The event loop's answer to an exception no one asked for (a task that failed and was never awaited): one line
    that names the task, the exception's type and where it was raised, and nothing of the exception's message."""
    try:
        exc = context.get("exception")
        task = context.get("task") or context.get("future")
        name = "?"
        if task is not None:
            getter = getattr(task, "get_name", None)
            name = getter() if callable(getter) else type(task).__name__
            coro = getattr(task, "get_coro", lambda: None)()
            qual = getattr(coro, "__qualname__", None)
            if qual:
                name = f"{name} ({qual})"
        where = "?"
        if isinstance(exc, BaseException):
            frames = traceback.extract_tb(exc.__traceback__)
            if frames:
                where = f"{frames[-1].filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{frames[-1].lineno}"
        what = type(exc).__name__ if exc is not None else "no exception"
        codes = ""
        if isinstance(exc, OSError):
            codes = f" (winerror {getattr(exc, 'winerror', None)}, errno {exc.errno})"
        harmless = isinstance(exc, BaseException) and _harmless(exc)
        logging.getLogger(__name__).log(logging.DEBUG if harmless else logging.ERROR,
                                        "event loop: task %s ended with %s%s at %s", name, what, codes, where)
    except Exception:
        return


def install_loop_handler() -> None:
    """Put `loop_exception_handler` on the running loop."""
    asyncio.get_running_loop().set_exception_handler(loop_exception_handler)
    install_accept_guard()


#: Windows errors that belong to one connection: ERROR_NETNAME_DELETED and ERROR_CONNECTION_ABORTED.
_ONE_CONNECTION_WINERRORS = (64, 1236)


#: Seconds to wait (low, high) before accepting again after an error that is not one connection's.
_ACCEPT_BACKOFF = (0.2, 1.0)


def _belongs_to_one_connection(exc: OSError) -> bool:
    return (isinstance(exc, ConnectionResetError | ConnectionAbortedError)
            or getattr(exc, "winerror", None) in _ONE_CONNECTION_WINERRORS)


def install_accept_guard() -> None:
    """On Windows, keep a Proactor server listening when accepting one connection fails.

    CPython 3.12's `_start_serving` closes the listening socket on any OSError from accept, so one client that gave up
    (WinError 64) leaves the program deaf until it is restarted. This copy of its loop accepts again, saying it in one
    warning line: at once for an error that belongs to one connection (`_belongs_to_one_connection`), after a short
    back-off (`_ACCEPT_BACKOFF`) for any other OSError, while the listening socket is open. A closed socket ends it.
    Call it on the running loop before the server listens."""
    loop = asyncio.get_running_loop()
    if sys.platform != "win32" or not isinstance(loop, asyncio.ProactorEventLoop):
        return
    from asyncio import exceptions

    def _start_serving(self, protocol_factory, sock, sslcontext=None, server=None, backlog=100,
                       ssl_handshake_timeout=None, ssl_shutdown_timeout=None):
        def loop(f=None):
            try:
                if f is not None:
                    conn, addr = f.result()
                    protocol = protocol_factory()
                    if sslcontext is not None:
                        self._make_ssl_transport(
                            conn, protocol, sslcontext, server_side=True, extra={"peername": addr}, server=server,
                            ssl_handshake_timeout=ssl_handshake_timeout, ssl_shutdown_timeout=ssl_shutdown_timeout)
                    else:
                        self._make_socket_transport(conn, protocol, extra={"peername": addr}, server=server)
                if self.is_closed():
                    return
                f = self._proactor.accept(sock)
            except OSError as exc:
                if sock.fileno() == -1:
                    return
                if _belongs_to_one_connection(exc):
                    logging.getLogger(__name__).warning("accept failed for one connection, accepting again: %s", exc)
                    self.call_soon(loop)
                    return
                delay = random.uniform(*_ACCEPT_BACKOFF)
                logging.getLogger(__name__).warning(
                    "accept failed (winerror %s, errno %s), accepting again in %.1f s: %s",
                    getattr(exc, "winerror", None), exc.errno, delay, exc)
                self.call_later(delay, loop)
            except exceptions.CancelledError:
                sock.close()
            else:
                self._accept_futures[sock.fileno()] = f
                f.add_done_callback(loop)

        self.call_soon(loop)

    loop._start_serving = types.MethodType(_start_serving, loop)  # pyright: ignore[reportAttributeAccessIssue]


def night_file_handler() -> logging.Handler | None:
    """The handler that writes `logs/night.log` in the data folder, or None when no data folder is named."""
    from app.settings import data_dir

    folder = data_dir()
    return night_log.NightHandler(folder / "logs" / night_log.FILE_NAME) if folder else None


def uvicorn_log_config() -> dict:
    """uvicorn's own log config with its error and access lines in the app's format and no query string."""
    handler = {"formatter": "app", "class": "logging.StreamHandler", "stream": "ext://sys.stderr"}
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"app": {"()": "app.log_setup.LogFormatter"}},
        "filters": {"no_query": {"()": "app.log_setup.DropQuery"}, "quiet": {"()": "app.log_setup.QuietAccess"},
                    "tracebacks": {"()": "app.log_setup.TracebackFilter"}},
        "handlers": {
            "default": {**handler, "filters": ["tracebacks"]},
            "access": {**handler, "filters": ["no_query", "quiet"]},
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
        },
    }


def _is_foreign_console_handler(handler: logging.Handler) -> bool:
    """A console handler some library put on the root logger with a format of its own: a plain `StreamHandler` with no
    `LogFormatter`, or a rich one. (The MCP library does it with `logging.basicConfig(format="%(message)s")` when its
    server object is built, so the start-up line had no time, program or pid.) The test runner's capture handlers and
    file handlers are other classes and stay."""
    if isinstance(handler.formatter, LogFormatter):
        return False
    return type(handler) is logging.StreamHandler or type(handler).__module__.startswith("rich.")


def configure_logging() -> None:
    """The app's own log lines (a refused call at INFO, a failed pass or cancel with its traceback) go to stderr, which
    the app's log keeps; uvicorn sets up only its own loggers. A console handler a library already put on the root
    logger is replaced by ours, so every line has the one format; any other handler is left alone."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if _is_foreign_console_handler(h)]:
        root.removeHandler(handler)
    if not any(isinstance(h.formatter, LogFormatter) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(LogFormatter())
        handler.addFilter(TracebackFilter())
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    from app import settings as app_settings

    # Debug mode (JOBSEARCH_DEBUG): the app's own loggers speak at DEBUG; libraries stay at INFO. Off: as before.
    logging.getLogger("app").setLevel(logging.DEBUG if app_settings.settings.debug else logging.NOTSET)
    access = logging.getLogger("uvicorn.access")  # also when uvicorn was started without the config above
    if not any(isinstance(f, DropQuery) for f in access.filters):
        access.addFilter(DropQuery())
    if not any(isinstance(f, QuietAccess) for f in access.filters):
        access.addFilter(QuietAccess())
    night = logging.getLogger(night_log.LOGGER)  # the night log takes the `app.night` lines only
    if not any(isinstance(h, night_log.NightHandler) for h in night.handlers):
        file = night_file_handler()
        if file is not None:
            night.addHandler(file)
    for noisy in ("httpx", "httpcore"):  # one INFO line per request, a second apart, is not worth keeping
        logging.getLogger(noisy).setLevel(logging.WARNING)


# --- the page's per-route timing (performance round 1, debug mode only) ---------------------------------------------

#: A route the live stream serves: its seconds are a connection's life, not a handler's work.
_NOT_TIMED = ("/api/v1/live",)
#: The routes a window writes, the slowest in total first; the rest are summed as `other`.
ROUTE_LINES = 25
_routes: dict[str, "windows.Tally"] = {}


def _route_name(scope: Scope) -> str:
    """The route's template (`GET /roles/{id}`), never the path asked: no id, query or key reaches a line. A path no
    route matched is `unmatched`; a file the page serves is `static`."""
    template = getattr(scope.get("route"), "path", None)
    if isinstance(template, str):
        return f"{scope.get('method', '?')} {template}"
    return "static" if str(scope.get("path", "")).startswith("/assets/") else "unmatched"


def flush_routes() -> None:
    """One `route.window` line for each of the busiest routes of the window (`windows.flush_all`), then start again."""
    seen = dict(_routes)
    _routes.clear()
    ranked = sorted(seen.items(), key=lambda kv: -kv[1].total)
    for name, tally in ranked[:ROUTE_LINES]:
        night_log.emit_debug("page", "route.window", route=name, **tally.fields(), errors=tally.errors)
    rest = [t for _, t in ranked[ROUTE_LINES:]]
    if rest:
        night_log.emit_debug("page", "route.window", route="other", n=sum(t.n for t in rest),
                             sum_s=sum(t.total for t in rest), routes=len(rest))


class RouteTiming:
    """ASGI middleware: how long each route of the page took to answer, summed in the page's windows and written by
    `flush_routes` as `route.window` lines (route template, count, sum, max, p50 and p95 seconds, 5xx count). Debug
    mode only: with it off a request passes with one flag read. The seconds run to the end of the answer; the live
    stream's own life is not timed. Never raises into a request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not night_log.debug_on() or str(scope.get("path", "")).startswith(_NOT_TIMED):
            await self.app(scope, receive, send)
            return
        began = time.perf_counter()
        status = [0]

        async def watch(message: Message) -> None:
            if message["type"] == "http.response.start":
                status[0] = int(message.get("status", 0))
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            self._note(scope, time.perf_counter() - began, status[0])

    @staticmethod
    def _note(scope: Scope, seconds: float, status: int) -> None:
        try:
            from app.jobsearch.work import windows

            windows.register(flush_routes)
            tally = _routes.setdefault(_route_name(scope), windows.Tally())
            tally.add(seconds)
            if status >= 500:
                tally.errors += 1
        except Exception:
            return
