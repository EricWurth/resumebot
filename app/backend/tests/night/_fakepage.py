"""The fake page browser of a night: the app's own `SharedBrowser` (its host lock, its gap between two page loads, the
turn it takes with the plain reads of the host: `fetch/host_clock.py`) over a driver that opens no browser. A tab's
`go(url)` is a page load: it takes `LOAD_SECONDS` of virtual time and writes one ledger row (`via` "page") with the
label the script gave it, the same script (`_fakenet.Rule`) that answers plain requests to the host."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

from app.jobsearch.browser import camoufox

from ._fakenet import FakeNet
from ._ledger import Ledger, Row

LOAD_SECONDS = 2.0


class FakeTab:
    """What a read is handed to load pages in: `go` is the only thing a night asks of it."""

    def __init__(self, pages: "FakePages", actor: str) -> None:
        self.pages, self.actor = pages, actor
        self.url = ""

    async def go(self, url: str, board: str | None = None) -> int:
        """Load `url`: a ledger row from the load's start, `LOAD_SECONDS` long. Returns the script's status."""
        host, path = urlsplit(url).hostname or "unknown", urlsplit(url).path
        answer = self.pages.net.answer_for(host, path, self.pages.clock.t)
        row = self.pages.ledger.begin(
            Row(self.pages.clock.t, host, "page", answer.label, self.actor, board, LOAD_SECONDS))
        self.url = url
        await asyncio.sleep(LOAD_SECONDS)
        self.pages.ledger.end(row, dur=LOAD_SECONDS)
        return answer.status


class FakeDriver:
    """The page browser's driver with no browser behind it: it starts, hands out tabs and stops."""

    crashed = False

    def __init__(self, pages: "FakePages") -> None:
        self.pages = pages
        self.last_memory = None

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    @contextlib.asynccontextmanager
    async def tab(self) -> AsyncIterator[FakeTab]:
        yield FakeTab(self.pages, f"page:{self.pages.opened}")
        self.pages.opened += 1


class FakePages:
    """The page edge: one `SharedBrowser` whose driver is `FakeDriver`. `browser()` is what `camoufox.shared` is while a
    night runs."""

    def __init__(self, ledger: Ledger, net: FakeNet, clock) -> None:
        self.ledger, self.net, self.clock = ledger, net, clock
        self.opened = 0
        self._browser: camoufox.SharedBrowser | None = None

    def browser(self) -> camoufox.SharedBrowser:
        if self._browser is None:
            self._browser = camoufox.SharedBrowser(make=lambda: FakeDriver(self))
            self._browser.clock = self.clock.monotonic  # the instance captures a clock when it is made
        return self._browser
