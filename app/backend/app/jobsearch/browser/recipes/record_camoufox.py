"""Recording a site's data requests in Camoufox (the owner, 2026-11-20; since 2026-11-24 the only browser the app reads
pages in). `CamoufoxTools` speaks the few DevTools calls `record.capture_page`
makes, over `camoufox.PageDriver`, and turns Playwright's request, response and finish events of the tab into the
Network events `record.assemble` reads, so the capture records, the listing call found in them and the recipe built
from them are the ones a DevTools page gives. A redirect keeps its request id (as DevTools does), so the document the
tab ended on is the one that counts: a refusal by the final host stops the recording. A bot check that stays is a
refusal (status `WALL_STATUS`). Raises `browser_code.BrowserUnavailable`; no site is named here."""

import contextlib
from typing import Any

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc

#: Playwright's resource types where DevTools' differ from the capitalised word.
_KINDS = {"xhr": "XHR", "fetch": "Fetch", "eventsource": "EventSource", "websocket": "WebSocket"}
WALL_STATUS = 403
CLEARED_DROPS = (401, 403, 429, 202)


def kind_of(resource_type: str) -> str:
    return _KINDS.get(resource_type, resource_type.capitalize())


class CamoufoxTools:
    """A `_DevTools` stand-in over one tab of the Camoufox page driver. `events` is read by the caller each time."""

    def __init__(self, driver: Any = None, host: str = "") -> None:
        # No driver given: the tab is one of the shared page browser (`cf.shared()`), never a launch of its own.
        self.driver = driver
        self.host = host
        self.events: list[dict] | None = None
        self._tab: Any = None
        self._shared = driver is None
        self._stack: contextlib.AsyncExitStack | None = None
        self._ids: dict[Any, str] = {}
        self._requests: dict[str, Any] = {}
        self._responses: dict[str, Any] = {}
        self._document: str | None = None

    async def open(self) -> None:
        if self.driver is not None:
            await self.driver.start()

    async def close(self) -> None:
        stack, self._stack, self._tab = self._stack, None, None
        try:
            if stack is not None:
                await stack.aclose()
        finally:
            if self.driver is not None and not self._shared:
                await self.driver.stop()

    def _add(self, name: str, params: dict) -> None:
        if self.events is not None:
            self.events.append({"method": name, "params": params})

    def _id(self, request: Any) -> str:
        """A request's id: a redirect carries the id of the request it came from, as in DevTools."""
        if request in self._ids:
            return self._ids[request]
        came = getattr(request, "redirected_from", None)
        rid = self._id(came) if came is not None else f"c{len(self._ids) + 1}"
        self._ids[request] = rid
        return rid

    def _on_request(self, request: Any) -> None:
        rid = self._id(request)
        try:
            post = request.post_data
        except Exception:  # a body that is not text
            post = None
        kind = kind_of(str(request.resource_type))
        self._requests[rid] = request
        if kind == "Document":
            self._document = rid
        self._add("Network.requestWillBeSent", {
            "requestId": rid, "type": kind,
            "request": {"method": request.method, "url": request.url, "postData": post,
                        "hasPostData": post is not None}})

    def _on_response(self, response: Any) -> None:
        rid = self._id(response.request)
        self._responses[rid] = response
        mime = str((response.headers or {}).get("content-type") or "").split(";")[0].strip().lower()
        self._add("Network.responseReceived", {
            "requestId": rid, "type": kind_of(str(response.request.resource_type)),
            "response": {"status": response.status, "mimeType": mime}})

    def _on_finished(self, request: Any) -> None:
        self._add("Network.loadingFinished", {"requestId": self._id(request)})

    def _on_failed(self, request: Any) -> None:
        self._add("Network.loadingFailed", {"requestId": self._id(request)})

    async def call(self, method: str, params: dict | None = None, session_id: str | None = None) -> dict:
        p = params or {}
        if method == "Target.createTarget":
            self._stack = contextlib.AsyncExitStack()
            if self._shared:
                self.driver, self._tab = await self._stack.enter_async_context(cf.shared().tab(self.host))
            else:
                self._tab = await self._stack.enter_async_context(self.driver.tab())
            for event, handler in (("request", self._on_request), ("response", self._on_response),
                                   ("requestfinished", self._on_finished), ("requestfailed", self._on_failed)):
                self._tab.on(event, handler)
            return {"targetId": "camoufox"}
        if method == "Target.attachToTarget":
            return {"sessionId": "camoufox"}
        if method == "Target.closeTarget":
            stack, self._stack, self._tab = self._stack, None, None
            if stack is not None:
                await stack.aclose()
            return {}
        if method == "Page.navigate":
            went = await self.driver.navigate(self._tab, p["url"])
            if went.check == cf.STAYS and self._document is not None:  # a bot check that stays is a refusal
                self._add("Network.responseReceived", {"requestId": self._document, "type": "Document",
                                                       "response": {"status": WALL_STATUS, "mimeType": "text/html"}})
            if went.check == cf.CLEARED:  # a wall that cleared is no refusal: the challenge's own answers are dropped
                for event in self.events or []:
                    got = event["params"].get("response")
                    if (event["method"] == "Network.responseReceived" and event["params"].get("type") == "Document"
                            and got and got.get("status") in CLEARED_DROPS):
                        got["status"] = 200
            return {}
        if method == "Runtime.evaluate":
            return {"result": {"value": await self.driver.evaluate(self._tab, p["expression"])}}
        if method == "Network.getResponseBody":
            response = self._responses.get(p["requestId"])
            if response is None:
                raise bc.BrowserUnavailable("the answer is no longer held")
            try:
                return {"body": (await response.body()).decode("utf-8", "replace"), "base64Encoded": False}
            except Exception as exc:  # an answer the browser no longer holds
                raise bc.BrowserUnavailable(f"the answer could not be read: {exc}") from exc
        if method == "Network.getRequestPostData":
            request = self._requests.get(p["requestId"])
            try:
                post = getattr(request, "post_data", None) if request is not None else None
            except Exception:  # a gzip or binary body is not text (Playwright decodes it as UTF-8)
                post = None
            return {"postData": post}
        return {}
