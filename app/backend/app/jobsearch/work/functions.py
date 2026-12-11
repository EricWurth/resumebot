"""The one function tag (the owner, 2026-12-01: "we need a layer deeper. Identify target functions and have specific
breakdowns for each major action ... Building recipes, Reading sites, reading role pages, etc..."): what the task that
is running is doing, so the night's bandwidth, time, write turns and Claude cost can each be split by function
(`work/resources.py`, `work/clock.py`). A `ContextVar` holds the frame; `doing(function, item)` sets a new frame for the
block and never changes the parent's, so two tasks started inside one block each keep their own.

Three layers decide a request's function, the first that matches wins:
1. an explicit inner tag (`doing(..., explicit=True)`: a learn check, research, a posting's own page);
2. a value derived from the request's kind (`derived`: a feed, search or board session is `reading_sites`; a
   description, a guest page or a posting's own page is `reading_role_pages`);
3. the run default: the function the run was started for (a mission, a queue topic, a session's tool, a browser item).
Untagged work is `other`, and counted as such, never dropped. Never decided by a Fetcher attribute: fetchers are shared.

An item (a board, a posting) may be given an `Accumulator`: the bytes, loads and requests made for it, closed where the
outcome is known (`close`), so the item's log line can say what it cost. Memory only; nothing here is stored."""

import contextlib
import contextvars
import functools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

FINDING_BOARDS = "finding_boards"
LEARNING_SITES = "learning_sites"
READING_SITES = "reading_sites"
READING_ROLE_PAGES = "reading_role_pages"
SCREENING_TITLES = "screening_titles"
PARSING = "parsing"
ANALYSING = "analysing"
RESEARCHING = "researching"
PACKETS = "packets"
MAIL = "mail"
QUEUE_WORK = "queue_work"
CAREERS_LOOKS = "careers_looks"
PROBING = "probing_boards"
COACHING = "coaching"
OTHER = "other"

#: Every function, in the order a night lists them.
FUNCTIONS = (FINDING_BOARDS, LEARNING_SITES, READING_SITES, READING_ROLE_PAGES, SCREENING_TITLES, PARSING, ANALYSING,
             RESEARCHING, PACKETS, MAIL, QUEUE_WORK, CAREERS_LOOKS, PROBING, COACHING, OTHER)

#: The unit each function hands on, for its per-unit figures.
UNITS = {
    FINDING_BOARDS: "board found", LEARNING_SITES: "site learned", READING_SITES: "site read",
    READING_ROLE_PAGES: "role page read", SCREENING_TITLES: "role screened", PARSING: "posting parsed",
    ANALYSING: "role analysed", RESEARCHING: "employer researched", PACKETS: "packet", MAIL: "mail read",
    CAREERS_LOOKS: "careers page looked at", PROBING: "employer probed",
}

#: The outcomes that are dead bytes: what was downloaded and gave nothing (blocked, refused, timed out, unreadable).
FAILED = frozenset({"blocked", "refused", "timeout", "unreadable", "failed", "held", "crash"})
#: An outcome that is required work and no waste: the site had nothing new.
NO_NEWS = "no_news"

# A request's kind (`refusal_log.KIND`: the words the fetcher's callers use) to the function it is for.
_BY_KIND = {
    "feed": READING_SITES, "search": READING_SITES, "board session": READING_SITES,
    "description": READING_ROLE_PAGES, "guest page": READING_ROLE_PAGES, "posting": READING_ROLE_PAGES,
}

#: A door tool's name (its prefix) to the function of the session that calls it.
_BY_TOOL = (
    ("jobs.analysis", ANALYSING), ("jobs.packet", PACKETS), ("jobs.seat", PACKETS), ("jobs.coach", COACHING),
    ("jobs.employer", RESEARCHING), ("jobs.titles", SCREENING_TITLES), ("jobs.parse", PARSING),
    ("jobs.report", FINDING_BOARDS), ("jobs.board", FINDING_BOARDS), ("jobs.read", READING_SITES),
    ("jobs.mail", MAIL), ("site.", LEARNING_SITES), ("browser", READING_SITES),
)

#: A queue topic to the function of the handler that works it.
_BY_TOPIC = {
    "posting.sift": SCREENING_TITLES, "posting.roles": PARSING, "role.details": READING_ROLE_PAGES,
    "role.settle": ANALYSING,
}

#: A mission's key to its function.
_BY_MISSION = {
    "read_boards": READING_SITES, "read_mail": MAIL, "research_employers": RESEARCHING, "read_browser": READING_SITES,
    "followup": READING_ROLE_PAGES, "scout_boards": FINDING_BOARDS, "analyse_finds": ANALYSING,
}

#: A browser item's kind to its function (`BrowserItem.kind`).
_BY_ITEM = {"map": LEARNING_SITES, "source": READING_SITES, "scan": READING_SITES, "read": READING_ROLE_PAGES,
            "listing": READING_ROLE_PAGES, "record": READING_SITES}


class Accumulator:
    """What one item (a board, a posting) cost: kilobytes down, page loads, requests, and how it ended."""

    def __init__(self, function: str, item: str | None) -> None:
        self.function, self.item = function, item
        self.bytes_down = 0
        self.loads = 0
        self.reqs = 0
        self.outcome: str | None = None

    def add(self, *, bytes_down: int = 0, loads: int = 0, reqs: int = 0) -> None:
        self.bytes_down += max(int(bytes_down or 0), 0)
        self.loads += loads
        self.reqs += reqs

    @property
    def kb(self) -> int:
        return round(self.bytes_down / 1000)

    def close(self, outcome: str) -> dict[str, Any]:
        """Say how the item ended: `{kb, loads, reqs, outcome}` for its log line. The bytes of an item that failed are
        dead (`failed`), those of one with nothing new are `no_news`; both are added to the function's ledger. Closing
        twice keeps the first outcome."""
        if self.outcome is None:
            self.outcome = outcome
            from app.jobsearch.work import resources

            resources.dead(self.function, self.bytes_down, "failed" if outcome in FAILED else
                           "no_news" if outcome == NO_NEWS else None)
        return {"kb": self.kb, "loads": self.loads, "reqs": self.reqs, "outcome": self.outcome}


@dataclass(frozen=True)
class Frame:
    function: str
    explicit: bool = False
    acc: Accumulator | None = field(default=None, compare=False)


FRAME: contextvars.ContextVar[Frame | None] = contextvars.ContextVar("work_function", default=None)


@contextlib.contextmanager
def doing(function: str, item: str | None = None, *, explicit: bool = False) -> Iterator[Accumulator | None]:
    """Inside the block the work is `function`. A new frame is set for the block and put back after it: the parent's is
    never changed. With an `item` the block gets an `Accumulator`; without one it uses the enclosing item's, so the
bytes
    of a nested step still count to the item. `explicit` makes the tag win over the request kind (layer 1)."""
    parent = FRAME.get()
    acc = Accumulator(function, item) if item is not None else (parent.acc if parent is not None else None)
    token = FRAME.set(Frame(function if function in FUNCTIONS else OTHER, explicit, acc))
    try:
        yield acc
    finally:
        FRAME.reset(token)


def derived(kind: str | None) -> str | None:
    """The function a request kind is for (layer 2), or None for a kind that says nothing (robots, page)."""
    return _BY_KIND.get((kind or "").lower())


def current(kind: str | None = None) -> str:
    """The function of the work being done now: an explicit tag, else what the request's `kind` is for, else the run's
    default, else `other`."""
    frame = FRAME.get()
    if frame is not None and frame.explicit:
        return frame.function
    if (by_kind := derived(kind)) is not None:
        return by_kind
    return frame.function if frame is not None else OTHER


def accumulator() -> Accumulator | None:
    """The item accumulator in force, or None."""
    frame = FRAME.get()
    return frame.acc if frame is not None else None


def of_topic(topic: str) -> str:
    """The function of a queue topic's handler: the four tagged ones, else `queue_work` for any other topic a writer can
    post or an ask can raise (the pipeline's turn, the browser's queue, the runner dispatcher), and `other` only for the
    clock's two housekeeping ticks and a name the queue does not know."""
    if (tagged_ := _BY_TOPIC.get(topic)) is not None:
        return tagged_
    from app.jobsearch.work.queue import topics  # lazily: the queue package imports this module

    if topic in topics.CLOCK:
        return OTHER
    return QUEUE_WORK if topic in (*topics.WRITE_DRIVEN, topics.ENGINE_ASK) else OTHER


def of_mission(key: str) -> str:
    return _BY_MISSION.get(key, OTHER)


def of_item(kind: str | None) -> str:
    return _BY_ITEM.get(kind or "", READING_SITES)


def of_tool(name: str) -> str:
    for prefix, function in _BY_TOOL:
        if name.startswith(prefix):
            return function
    return OTHER


def board_outcome(result: Any, not_begun: object) -> str:
    """How a board's or site's read ended, from the result tuple `(owner of the read, listing, error, reason)`: `held`
    (not begun), `failed` (an error), `no_news` (the board had not changed: required work, not waste) or `ok`."""
    try:
        _, listing, _error, _reason = result
    except (TypeError, ValueError):
        return "ok"
    if listing is not_begun:
        return "held"
    if listing is None:
        return "failed"
    return NO_NEWS if getattr(listing, "unchanged", False) else "ok"


def tagged(function: str, *, explicit: bool = False) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """A decorator: the async function it wraps runs as `function` (`doing`). The wrapper keeps the function's name,
    annotations and signature."""
    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def run(*args: Any, **kwargs: Any) -> Any:
            with doing(function, explicit=explicit):
                return await fn(*args, **kwargs)

        run.__function_tag__ = function  # type: ignore[attr-defined]  # for the tests that name the tag points
        return run

    return decorate


def carrying(fn: Callable[..., Any], *args: Any) -> Callable[[], Any]:
    """`fn(*args)` as a callable that runs with a copy of the context of the task that made it, for `run_in_executor`
    (which does not copy the context by itself; `asyncio.to_thread` does): `run_in_executor(None, carrying(fn, x))`."""
    ctx = contextvars.copy_context()
    return functools.partial(ctx.run, fn, *args)
