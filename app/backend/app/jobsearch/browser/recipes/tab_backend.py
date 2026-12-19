"""The tab a page recipe is replayed in (the owner, 2026-11-20): one tab of Camoufox, the page browser.
`page_run.Tab` drives a recipe through the small interface here:

- `tools`, `sid`: what `recipe_interact` and `dwell` speak
  (`call("Runtime.evaluate", ...)`, `Input.dispatchMouseEvent`); Camoufox's page is seen as the same call (`PageTools`);
- `load(url)`: the page opened and drawn; `settle(seconds)`; `scroll(sleep)`: the natural dwell (`dwell.scroll`);
- `answer_consent()`: a cookie banner accepted once (the owner, 2026-11-24);
- `requests()`: what the tab asked for and was answered, as `recipe_record.assemble` lists a page's requests
  (`{request_id, url, status, kind, ...}`), so a refusal and a bot check are read the same."""

import asyncio
import itertools
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.jobsearch.browser import camoufox, dwell
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.sites import registry

#: What a bot check that stays answers as, when the document's own status is none of the refusals.
CHECK_STATUS = 202
CLEARED_DROPS = camoufox.CLEARED_DROPS
#: The most seconds one call to the page (a script, a wheel turn) gets before it is given up: the same bound a scroll's
#: own steps have (`camoufox.SCROLL_STEP_SECONDS`). A call that never answered held a board visit, its job system's
#: lease and the browser's hourly restart for 3 h 34 min on 2026-12-16.
STEP_SECONDS = camoufox.SCROLL_STEP_SECONDS


class StepTimeout(bc.BrowserUnavailable):
    """A call to the page did not answer within its bound. Not a refusal, a rest or a try: the read that made it ends,
    keeping what it has (`recipes/person.py`)."""


class TabBackend(Protocol):
    tools: Any
    sid: str

    async def load(self, url: str) -> None: ...
    async def arrive(self) -> None: ...
    async def settle(self, seconds: float) -> None: ...
    async def answer_consent(self) -> bool: ...
    async def scroll(self, sleep: Any) -> int: ...
    def requests(self) -> list[dict]: ...


class PageTools:
    """A Camoufox page seen as the DevTools calls the recipe code makes: a script is evaluated, a wheel notch turns the
    mouse wheel. Anything else is not asked of a page."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.events: list[dict] = []

    async def call(self, method: str, params: dict | None = None, session_id: str | None = None) -> dict:
        params = params or {}
        try:
            if method == "Runtime.evaluate":
                return {"result": {"value": await asyncio.wait_for(
                    self.page.evaluate(params["expression"]), STEP_SECONDS)}}
            if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseWheel":
                await asyncio.wait_for(self.page.mouse.wheel(float(params.get("deltaX") or 0),
                                                             float(params.get("deltaY") or 0)), STEP_SECONDS)
                return {}
        except TimeoutError as exc:
            raise StepTimeout(f"the page did not answer {method} within {STEP_SECONDS:g} seconds") from exc
        except Exception as exc:
            raise bc.BrowserUnavailable(f"the page could not be asked: {exc}") from exc
        return {}


class CamoufoxBackend:
    """One tab of Camoufox (`camoufox.PageDriver`), with the page's responses noted from the tab's own listener."""

    def __init__(self, driver: Any, page: Any) -> None:
        self.driver, self.page = driver, page
        self.tools, self.sid = PageTools(page), ""
        self._seen: list[dict] = []
        self._ids = itertools.count(1)
        self._consented = False
        page.on("response", self._note)

    def _note(self, response: Any) -> None:
        status = int(getattr(response, "status", 0) or 0)
        if 300 <= status < 400:  # a redirect is not an answer: the page it leads to is
            return
        kind = str(getattr(getattr(response, "request", None), "resource_type", "") or "")
        frame, main = getattr(response, "frame", None), getattr(self.page, "main_frame", None)
        if kind == "document" and frame is not None and main is not None and frame is not main:
            kind = "Subdocument"  # an embedded frame's answer is not the page's: no refusal, no status
        self._seen.append(self._entry(status, str(response.url), "Document" if kind == "document" else kind))

    def _entry(self, status: int, url: str, kind: str) -> dict:
        return {"request_id": f"c{next(self._ids)}", "method": "GET", "url": url, "post_data": None, "has_post": False,
                "kind": kind, "status": status, "content_type": None, "finished": True}

    def close(self) -> None:
        try:
            self.page.remove_listener("response", self._note)
        except Exception:  # the page is closed already
            pass

    async def load(self, url: str) -> None:
        start = len(self._seen)
        self._record(await self.driver.navigate(self.page, url), start, url)

    async def loaded(self) -> None:
        """The load of a tab that a control-click opened is waited for, and nothing else is done."""
        await self.driver.loaded(self.page)

    async def arrive(self) -> None:
        """The look at a tab that a control-click opened in the background (`PageDriver.background`): its load is
        waited for, not started."""
        start = len(self._seen)
        self._record(await self.driver.arrive(self.page), start, str(getattr(self.page, "url", "") or ""))

    def _record(self, got: Any, start: int, url: str) -> None:
        self._consented = bool(got.consent)
        if got.check == camoufox.CLEARED:  # a wall that cleared is no refusal: the settled page is the answer
            self._seen[start:] = [r for r in self._seen[start:] if not (
                r["kind"] == "Document" and r["status"] in CLEARED_DROPS)]
            self._seen.append(self._entry(200, got.url or url, "Document"))
        if not any(r["kind"] == "Document" for r in self._seen[start:]):  # the page's own answer, when none was heard
            self._seen.append(self._entry(got.status, got.url or url, "Document"))
        if got.check == camoufox.STAYS:  # a bot check that stayed after its wait, or asks for input: a stop
            status = got.status if got.status in recipe_interact.BLOCKED_STATUSES else CHECK_STATUS
            entry = self._entry(status, got.url or url, "Document")
            if status == CHECK_STATUS and got.status != CHECK_STATUS:
                entry["assumed"] = True  # the stand-in: the site said no such thing (`person._refuse` names no number)
            self._seen.append(entry)

    async def settle(self, seconds: float) -> None:
        await bc.sleep(seconds)

    async def answer_consent(self) -> bool:
        """Camoufox accepts a banner as it loads a page (`PageDriver.navigate`): said here, not clicked twice."""
        done, self._consented = self._consented, False
        return done

    async def scroll(self, sleep: Any) -> int:
        host = urlsplit(str(getattr(self.page, "url", "") or "")).hostname
        return await dwell.scroll(self.tools, self.sid, sleep=sleep, profile=registry.natural_for(host))

    def requests(self) -> list[dict]:
        return list(self._seen)
