"""Recording a site's data requests in Camoufox (`recipes/record_camoufox.py`, `record.capture_page`). Both browsers are
scripted fakes of one made-up page: no network, no browser."""

import contextlib
import gzip
import json

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.recipes import interact as recipe_interact
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.browser.recipes import record_camoufox

HOST = "careers.example.test"
PAGE = f"https://{HOST}/search"
API = f"https://{HOST}/api/search"
LIST = json.dumps({"jobs": [{"jobId": f"J{i}", "title": f"Role {i}"} for i in range(3)]})
SEARCH_POST = '{"query":"","page":1}'
SEARCH_ANSWER = json.dumps({"jobs": [{"jobId": "J9", "title": "Role 9"}], "total": 1})
#: kind, method, url, status, mime, post data, body
TRAFFIC = [("document", "GET", PAGE, 200, "text/html", None, "<html></html>"),
           ("script", "GET", f"https://{HOST}/app.js", 200, "text/javascript", None, "x"),
           ("xhr", "GET", f"{API}?page=1", 200, "application/json", None, LIST),
           ("fetch", "POST", f"{API}/query", 200, "application/json; charset=utf-8", SEARCH_POST, SEARCH_ANSWER)]
CDP_KINDS = {"document": "Document", "script": "Script", "xhr": "XHR", "fetch": "Fetch"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", no_wait)
    monkeypatch.setattr(recipe_record, "SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(recipe_record, "SCROLL_SECONDS", 0.0)
    monkeypatch.setattr(recipe_record, "QUIET_POLLS", 0)
    monkeypatch.setattr(recipe_interact, "ACTION_SETTLE", 0.0)
    monkeypatch.setattr(recipe_interact, "FIND_WAIT", 0.0)
    yield


class FakeBrowser:
    """The DevTools side: the page's traffic as Network events."""

    def __init__(self, traffic=TRAFFIC) -> None:
        self.traffic, self.events, self.bodies, self.navigated = traffic, [], {}, []

    async def open(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def call(self, method, params=None, session_id=None):
        p = params or {}
        if method == "Target.createTarget":
            return {"targetId": "t"}
        if method == "Target.attachToTarget":
            return {"sessionId": "s"}
        if method == "Page.navigate":
            self.navigated.append(p["url"])
            for n, (kind, verb, url, status, mime, post, body) in enumerate(self.traffic):
                rid = f"r{n}"
                self.bodies[rid], self.post = body, post
                self.events += [
                    {"method": "Network.requestWillBeSent", "params": {
                        "requestId": rid, "type": CDP_KINDS[kind],
                        "request": {"method": verb, "url": url, "postData": post, "hasPostData": post is not None}}},
                    {"method": "Network.responseReceived", "params": {
                        "requestId": rid, "type": CDP_KINDS[kind],
                        "response": {"status": status, "mimeType": mime.split(";")[0]}}},
                    {"method": "Network.loadingFinished", "params": {"requestId": rid}}]
        elif method == "Network.getResponseBody":
            return {"body": self.bodies[p["requestId"]], "base64Encoded": False}
        elif method == "Network.getRequestPostData":
            return {"postData": self.post}
        elif method == "Runtime.evaluate" and p.get("expression") == "document.readyState":
            return {"result": {"value": "complete"}}
        return {}


class FakeRequest:
    def __init__(self, kind, method, url, post=None, came_from=None) -> None:
        self.resource_type, self.method, self.url, self.post_data = kind, method, url, post
        self.redirected_from = came_from


class FakeResponse:
    def __init__(self, request, status, mime, body) -> None:
        self.request, self.status, self.headers, self._body = request, status, {"content-type": mime}, body

    async def body(self) -> bytes:
        return self._body.encode()


class FakeTab:
    """The Playwright side: `goto` fires the page's request, response and finish events."""

    def __init__(self, traffic, check=None) -> None:
        self.traffic, self.handlers, self.check = traffic, {}, check
        self.url, self.evaluated = "about:blank", []

    def on(self, event, handler) -> None:
        self.handlers[event] = handler

    def fire(self, event, *args) -> None:
        self.handlers[event](*args)

    def play(self, traffic) -> None:
        for kind, verb, url, status, mime, post, body in traffic:
            request = FakeRequest(kind, verb, url, post)
            self.fire("request", request)
            self.fire("response", FakeResponse(request, status, mime, body))
            self.fire("requestfinished", request)
        self.url = traffic[0][2] if traffic else self.url


class FakeDriver:
    """`camoufox.PageDriver`'s public side: start, stop, tab, navigate, evaluate."""

    def __init__(self, traffic=TRAFFIC, check=None, redirect=None) -> None:
        self.traffic, self.check, self.redirect = traffic, check, redirect
        self.started = self.stopped = 0
        self.tab_ = FakeTab(traffic)
        self.navigated, self.closed = [], 0

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1

    @contextlib.asynccontextmanager
    async def tab(self):
        try:
            yield self.tab_
        finally:
            self.closed += 1

    async def navigate(self, tab, url, *, bodies=False):
        self.navigated.append(url)
        if self.redirect is not None:  # the first address answers a redirect to the final one
            first = FakeRequest("document", "GET", url)
            tab.fire("request", first)
            tab.fire("response", FakeResponse(first, 302, "text/html", ""))
            tab.fire("requestfinished", first)
            final = FakeRequest("document", "GET", self.redirect, came_from=first)
            tab.fire("request", final)
            kind, verb, _u, status, mime, post, body = self.traffic[0]
            tab.fire("response", FakeResponse(final, status, mime, body))
            tab.fire("requestfinished", final)
            tab.play(self.traffic[1:])
        else:
            tab.play(self.traffic)
        return cf.Navigated(200, tab.url, [], self.check, False)

    async def evaluate(self, tab, expression):
        tab.evaluated.append(expression)
        return "complete" if expression == "document.readyState" else None


async def test_the_same_page_gives_the_same_capture_records_in_camoufox_as_from_a_devtools_page():
    browser_raw, browser_stop = await recipe_record.capture_page(PAGE, FakeBrowser(), interact=False)
    camoufox_raw, camoufox_stop = await recipe_record.capture_page(
        PAGE, record_camoufox.CamoufoxTools(FakeDriver()), interact=False)
    assert browser_stop is None and camoufox_stop is None
    assert camoufox_raw == browser_raw
    assert [r["url"] for r in camoufox_raw] == [f"{API}?page=1", f"{API}/query"]


async def test_a_post_body_is_kept_with_the_request():
    raw, _ = await recipe_record.capture_page(PAGE, record_camoufox.CamoufoxTools(FakeDriver()), interact=False)
    posted = next(r for r in raw if r["method"] == "POST")
    assert posted["post_data"] == SEARCH_POST and posted["content_type"] == "application/json"
    assert json.loads(posted["body"])["total"] == 1


class BinaryBodyRequest(FakeRequest):
    @property
    def post_data(self):
        raise UnicodeDecodeError("utf-8", bytes([0x8b]), 0, 1, "invalid start byte")

    @post_data.setter
    def post_data(self, _value) -> None:
        pass


async def test_a_binary_request_body_is_read_as_no_body_and_the_recording_completes():
    tools = record_camoufox.CamoufoxTools(FakeDriver())
    tools._requests["c1"] = BinaryBodyRequest("fetch", "POST", f"{API}/query")
    got = await tools.call("Network.getRequestPostData", {"requestId": "c1"}, "s")
    assert got == {"postData": None}


async def test_a_binary_post_in_the_traffic_does_not_fail_the_capture(monkeypatch):
    monkeypatch.setattr(FakeTab, "play", _play_binary)
    raw, stop = await recipe_record.capture_page(PAGE, record_camoufox.CamoufoxTools(FakeDriver()), interact=False)
    assert stop is None and raw


def _play_binary(self, traffic) -> None:
    for kind, verb, url, status, mime, post, body in traffic:
        request = BinaryBodyRequest(kind, verb, url) if verb == "POST" else FakeRequest(kind, verb, url, post)
        self.fire("request", request)
        self.fire("response", FakeResponse(request, status, mime, body))
        self.fire("requestfinished", request)
    self.url = traffic[0][2] if traffic else self.url


async def test_a_page_is_recorded_in_the_page_browser_by_default(monkeypatch):
    made = []

    class Tools(record_camoufox.CamoufoxTools):
        def __init__(self, host: str = "") -> None:
            super().__init__(FakeDriver(), host)
            made.append(self)

    monkeypatch.setattr(record_camoufox, "CamoufoxTools", Tools)
    raw, stop = await recipe_record.capture_page(PAGE, interact=False)
    assert stop is None and len(made) == 1 and made[0].driver.navigated == [PAGE]
    assert made[0].driver.started == 1 and made[0].driver.stopped == 1 and made[0].driver.closed == 1
    assert len(raw) == 2


async def test_a_refusal_by_the_final_host_after_a_redirect_stops_the_recording():
    final = "https://board.example.test/jobs"
    traffic = [("document", "GET", final, 403, "text/html", None, "denied")]
    raw, stop = await recipe_record.capture_page(
        PAGE, record_camoufox.CamoufoxTools(FakeDriver(traffic, redirect=final)), interact=False)
    assert (raw, stop) == ([], 403)


async def test_a_bot_check_that_stays_is_a_refusal():
    raw, stop = await recipe_record.capture_page(
        PAGE, record_camoufox.CamoufoxTools(FakeDriver(check=cf.STAYS)), interact=False)
    assert (raw, stop) == ([], recipe_record.BOT_WALL_STATUS)


async def test_a_browser_that_cannot_start_is_unavailable_and_closes_nothing_else():
    class Broken(FakeDriver):
        async def start(self) -> None:
            raise browser_code.BrowserUnavailable("no browser")

    driver = Broken()
    with pytest.raises(browser_code.BrowserUnavailable):
        await recipe_record.capture_page(PAGE, record_camoufox.CamoufoxTools(driver), interact=False)
    assert driver.closed == 0 and driver.stopped == 1


def test_resource_types_are_named_as_devtools_names_them():
    assert [record_camoufox.kind_of(t) for t in ("document", "xhr", "fetch", "image")] == [
        "Document", "XHR", "Fetch", "Image"]


class GzipResponse(FakeResponse):
    async def body(self) -> bytes:
        return gzip.compress(b'{"jobs": []}')


def _play_gzip(self, traffic) -> None:
    for kind, verb, url, status, mime, post, body in traffic:
        request = FakeRequest(kind, verb, url, post)
        self.fire("request", request)
        self.fire("response", (GzipResponse if kind == "xhr" else FakeResponse)(request, status, mime, body))
        self.fire("requestfinished", request)
    self.url = traffic[0][2] if traffic else self.url


async def test_a_gzip_response_body_does_not_fail_the_capture_or_hide_the_other_answers(monkeypatch):
    monkeypatch.setattr(FakeTab, "play", _play_gzip)
    raw, stop = await recipe_record.capture_page(PAGE, record_camoufox.CamoufoxTools(FakeDriver()), interact=False)
    assert stop is None
    assert [r["url"] for r in raw if "body" in r and r["method"] == "POST"] == [f"{API}/query"]


async def test_a_body_that_is_not_text_is_skipped_by_the_harvest_not_failed(monkeypatch):
    page = FakeBrowser()
    plain = page.call

    async def call(method, params=None, session_id=None):
        if method == "Network.getResponseBody" and (params or {})["requestId"] == "r2":
            raise UnicodeDecodeError("utf-8", bytes([0x8b]), 0, 1, "invalid start byte")
        return await plain(method, params, session_id)

    page.call = call
    raw, stop = await recipe_record.capture_page(PAGE, page, interact=False)
    assert stop is None and [r["url"] for r in raw] == [f"{API}/query"]


async def test_a_decode_error_of_the_page_is_named_not_passed_on_as_a_codec_message():
    class Broken(FakeBrowser):
        async def call(self, method, params=None, session_id=None):
            if method == "Page.navigate":
                raise UnicodeDecodeError("utf-8", bytes([0x8b]), 0, 1, "invalid start byte")
            return await super().call(method, params, session_id)

    with pytest.raises(browser_code.BrowserUnavailable) as raised:
        await recipe_record.capture_page(PAGE, Broken(), interact=False)
    assert "not text" in str(raised.value) and "codec" not in str(raised.value)


async def test_an_answer_whose_text_is_binary_reads_as_no_text():
    class Binary:
        status = 200

        async def text(self):
            raise UnicodeDecodeError("utf-8", bytes([0x8b]), 0, 1, "invalid start byte")

    assert await cf.PageDriver._text(Binary()) is None
