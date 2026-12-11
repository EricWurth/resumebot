"""The night log: one short, redacted line for each thing worth knowing about a night, in `logs/night.log`.

A line is `<local ISO time with offset> <event> key=value ...`. The values are kept safe by construction: a URL is
cut to its host (no path, no query), free text is cut to 120 characters, a number is kept only for a key in
`INT_KEYS`, and any other kind of value is dropped. Writing a line never raises: a field that cannot be shown is
left out and a failing log is silent. The app's own loggers `app.night.<area>` carry the lines (`emit`); the handler
that writes the file is `NightHandler` (`log_setup.configure_logging` puts it on `app.night`).
"""

import datetime as dt
import logging
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

#: Free text longer than this is cut.
TEXT_LIMIT = 120
#: The keys whose numbers are kept; any other number is dropped, so a stray id or amount never lands in the log.
INT_KEYS = frozenset(
    {
        "count",
        "n",
        "pid",
        "port",
        "seconds",
        "ms",
        "status",
        "rows",
        "dropped",
        "kept",
        "exit",
        "old_pid",
        "new_pid",
        "delay",
        "missed",
        "size",
        "hours",
        "ok",
        "failed",
        "total",
    }
)
#: The night file: set aside at 5 MB, 8 kept.
FILE_LIMIT = 5 * 1024 * 1024
FILE_KEEP = 8
FILE_NAME = "night.log"
LOGGER = "app.night"

_URL = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)


def host_only(url: str) -> str:
    """The host of a URL (with its port), never the path or the query; text that is no URL is returned as it is."""
    try:
        parts = urlsplit(url)
        return parts.netloc.rsplit("@", 1)[-1] if parts.scheme and parts.netloc else url
    except ValueError:
        return "?"


def scrub(text: str) -> str:
    """`text` with each URL in it cut to scheme and host: no path, no query string."""

    def cut(match: re.Match[str]) -> str:
        try:
            parts = urlsplit(match.group(0))
            return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"
        except ValueError:
            return "url"

    return _URL.sub(cut, text)


def _text(value: str) -> str:
    one = " ".join(scrub(value).split())
    return one if len(one) <= TEXT_LIMIT else one[: TEXT_LIMIT - 1] + "…"


def _shown(key: str, value: object) -> str | None:
    """One value as it may be written, or None when it must be left out."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return str(value) if key in INT_KEYS else None
    if isinstance(value, str):
        text = _text(value)
        return text if " " not in text and "=" not in text and text else '"' + text.replace('"', "'") + '"'
    return None


def line(event: str, **fields: object) -> str:
    """The text of one line, without its time. Never raises: a field that fails is left out."""
    parts = [_text(str(event)).replace(" ", "_") or "event"]
    for key, value in fields.items():
        try:
            shown = _shown(key, value)
        except Exception:
            shown = None
        if shown is not None:
            parts.append(f"{key}={shown}")
    return " ".join(parts)


def emit(area: str, event: str, **fields: object) -> None:
    """Write one night line, through the logger `app.night.<area>`. Never raises."""
    try:
        logging.getLogger(f"{LOGGER}.{area}").info(line(event, **fields))
    except Exception:  # a log that fails says nothing
        return


def debug_on() -> bool:
    """Debug mode (`settings.debug`, JOBSEARCH_DEBUG): a measuring line is written only when it is on."""
    from app import settings as app_settings

    return bool(app_settings.settings.debug)


def figure(value: float | int) -> str:
    """A measured number as the text a line carries (the allow-list keeps a bare number only for its own keys): at most
    three places."""
    if isinstance(value, int):
        return str(value)
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def emit_debug(area: str, event: str, **fields: object) -> None:
    """`emit` for a measuring line (the performance round's `handler.run`, `gate.late`, `route.window`, `hub.window`):
    written only in debug mode and never on a screen. A number is written as text through `figure`; callers pass
    counts, seconds and names only. Never raises."""
    try:
        if not debug_on():
            return
        shown = {k: (figure(v) if isinstance(v, int | float) and not isinstance(v, bool) else v)
                 for k, v in fields.items()}
        logging.getLogger(f"{LOGGER}.{area}").info(line(event, **shown))
    except Exception:  # a log that fails says nothing
        return


class Bounded(OrderedDict):
    """A dict that forgets its oldest keys past `limit`, for a record kept by key (a count, a time last said)."""

    def __init__(self, limit: int = 256) -> None:
        super().__init__()
        self.limit = limit

    def __setitem__(self, key: object, value: object) -> None:
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self.limit:
            self.popitem(last=False)


_said: Bounded = Bounded()
_said_lock = threading.Lock()


def once_per_hour(key: str, now: float | None = None) -> bool:
    """True the first time `key` is asked in an hour (and records it); False after, until the hour is over."""
    at = time.monotonic() if now is None else now
    with _said_lock:
        last = _said.get(key)
        if last is not None and at - last < 3600:
            return False
        _said[key] = at
        return True


def forget_said() -> None:
    """Clear `once_per_hour`'s memory (the tests'; a new process starts empty anyway)."""
    with _said_lock:
        _said.clear()


class NightFormatter(logging.Formatter):
    """`<local ISO time with offset> <message>`."""

    def format(self, record: logging.LogRecord) -> str:
        when = dt.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")
        return f"{when} {record.getMessage()}"


def _set_aside(path: Path, limit: int, keep: int) -> None:
    """`path` over `limit` becomes path.1, the one before it .2 and so on, the oldest of `keep` going. A file another
    program holds open on Windows cannot be moved: it is left whole for the next line to try again."""
    try:
        if path.stat().st_size <= limit:
            return
        for number in range(keep, 0, -1):
            older = path.with_name(f"{path.name}.{number}")
            newer = path.with_name(f"{path.name}.{number - 1}") if number > 1 else path
            if number == keep:
                older.unlink(missing_ok=True)
            if newer.exists():
                newer.replace(older)
    except OSError:
        return


class NightHandler(logging.Handler):
    """Appends each line to the night file, opening and closing it for each (a line an hour or so, from two programs),
    and sets it aside at `FILE_LIMIT`."""

    def __init__(self, path: Path, limit: int = FILE_LIMIT, keep: int = FILE_KEEP) -> None:
        super().__init__(logging.INFO)
        self.path, self.limit, self.keep = path, limit, keep
        self.setFormatter(NightFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _set_aside(self.path, self.limit, self.keep)
            with open(self.path, "a", encoding="utf-8", errors="replace") as out:
                out.write(self.format(record) + "\n")
        except Exception:
            return  # never raises, never prints
