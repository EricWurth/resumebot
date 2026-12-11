"""Who used the shared page browser, and for how long (the owner, 2026-12-02: the 2.51.0 measures; docs/PRD.md
28.8c, 28.19). A tab opens in one place (`camoufox.SharedBrowser.tab`), but it is opened for one of a few callers, and
the owner wants the numbers by caller: how many careers pages the research looked at, how many would not load, how long
a look took, how long the browser was held for each. The caller is a context variable set where the work begins (`by`),
and what is counted goes into the day's tally (`work/day_tally.py`) under `pb:<caller>:<name>`. Nothing here ever raises
or touches the database, so a count that cannot be made says nothing and changes nothing."""

import contextlib
import contextvars
import logging
from collections.abc import Iterator

log = logging.getLogger(__name__)

#: The closed set of callers: the night's queue reads, the catch-up's lookups, the research, a board's one-visit read,
#: Launch, a Claude browser session, and anything else.
CALLERS = ("night_read", "catch_up", "research", "board_visit", "launch", "session", "other")
PREFIX = "pb:"

CALLER: contextvars.ContextVar[str] = contextvars.ContextVar("page_browser_caller", default="other")


@contextlib.contextmanager
def by(caller: str) -> Iterator[None]:
    """The page browser's tabs opened inside are `caller`'s. An unknown name is `other`."""
    token = CALLER.set(caller if caller in CALLERS else "other")
    try:
        yield
    finally:
        try:
            CALLER.reset(token)
        except ValueError:  # reset in another context than the one that set it: the value is left as it was
            pass


def note(name: str, amount: float = 1, caller: str | None = None) -> None:
    """Add `amount` to the day's `pb:<caller>:<name>` (the current caller unless one is named). Never raises."""
    try:
        from app.jobsearch.work import day_tally, hours  # late: `hours` reads the profile

        day_tally.add(hours.day_of(), f"{PREFIX}{caller or CALLER.get()}:{name}", amount)
    except Exception:
        log.debug("page browser use note failed", exc_info=True)
