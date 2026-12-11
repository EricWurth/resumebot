"""The one search of the owner's own search engine (docs/PRD.md 28.14, 32.3). No network: every reply is a
`httpx.MockTransport`; the pace's clock and wait are replaced; every address is made up."""

import httpx
import pytest

from app import egress
from app.jobsearch.fetch import engine_search, host_stops, polite, refusal_log

ENGINE = "http://engine.example.test:8080/search"


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    now = [100.0]
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(engine_search, "_now", lambda: now[0])
    monkeypatch.setattr(engine_search, "_sleep", sleep)
    monkeypatch.setattr(engine_search, "_last", None)
    return slept


def _engine(handler):
    return httpx.MockTransport(handler)


def _answer(rows):
    return lambda request: httpx.Response(200, json={"results": rows})


async def test_the_results_are_the_urls_and_titles_of_the_engines_answer():
    rows = [{"url": "https://a.example.test/careers", "title": "Careers", "content": "x"}, {"title": "no url"}]
    found = await engine_search.search(ENGINE, "acme careers", transport=_engine(_answer(rows)))
    assert found == [{"url": "https://a.example.test/careers", "title": "Careers"}]


async def test_q_and_format_are_added_to_an_address_that_already_has_a_query_string():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, json={"results": []})

    await engine_search.search(ENGINE + "?lang=en", "acme careers", transport=_engine(handler))
    assert seen[0].params["q"] == "acme careers"
    assert seen[0].params["format"] == "json"
    assert seen[0].params["lang"] == "en"


async def test_an_honest_user_agent_is_sent():
    seen = []

    def handler(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, json={"results": []})

    await engine_search.search(ENGINE, "q", transport=_engine(handler))
    assert seen[0].startswith("resumebot/") and "search engine" in seen[0]


async def test_a_server_error_is_no_answer():
    assert await engine_search.search(ENGINE, "q", transport=_engine(lambda r: httpx.Response(500))) is None


async def test_a_body_that_is_not_json_is_no_answer():
    page = _engine(lambda r: httpx.Response(200, text="<html>"))
    assert await engine_search.search(ENGINE, "q", transport=page) is None


async def test_a_body_with_no_results_list_is_no_answer():
    assert await engine_search.search(ENGINE, "q", transport=_engine(lambda r: httpx.Response(200, json={}))) is None


async def test_a_timeout_is_no_answer():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert await engine_search.search(ENGINE, "q", transport=_engine(handler)) is None


async def test_it_works_with_the_tunnel_wanted_and_down_and_to_a_loopback_address(monkeypatch):
    monkeypatch.setattr(egress, "down", lambda: True)

    def never(*a, **k):
        raise AssertionError("the polite transport is not the engine's")

    monkeypatch.setattr(polite, "default_transport", never)
    rows = [{"url": "https://a.example.test/", "title": "A"}]
    found = await engine_search.search("http://127.0.0.1:8080/search", "q", transport=_engine(_answer(rows)))
    assert found == [{"url": "https://a.example.test/", "title": "A"}]


async def test_a_redirect_to_another_host_is_no_answer_and_nothing_is_sent_there():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://elsewhere.example.test/x"})

    assert await engine_search.search(ENGINE, "q", transport=_engine(handler)) is None
    assert hosts == ["engine.example.test"]


async def test_a_redirect_on_the_engines_own_host_is_followed():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/search":
            return httpx.Response(302, headers={"location": "/search/"})
        return httpx.Response(200, json={"results": [{"url": "https://a.example.test/", "title": "A"}]})

    assert await engine_search.search(ENGINE, "q", transport=_engine(handler)) is not None
    assert calls == ["/search", "/search/"]


async def test_two_searches_are_a_second_apart(_clock):
    transport = _engine(_answer([]))
    await engine_search.search(ENGINE, "one", transport=transport)
    await engine_search.search(ENGINE, "two", transport=transport)
    assert _clock == [1.0]


async def test_a_blank_address_makes_no_search():
    def handler(request):
        raise AssertionError("no request")

    assert await engine_search.search("", "q", transport=_engine(handler)) is None


async def test_with_the_proxy_set_the_search_is_one_direct_request_that_trusts_no_environment(monkeypatch):
    """R-NET-05: the owner's engine is the one read outside the tunnel: its client takes no proxy, no mounts and no
    proxy variable of the environment, and one search is one request, to the search path."""
    monkeypatch.setattr(egress.settings, "egress_proxy", "http://127.0.0.1:8630")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.test:3128")
    built = []
    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            built.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(engine_search.httpx, "AsyncClient", Spy)
    seen = []

    def handler(request):
        seen.append((request.url.host, request.url.path))
        return httpx.Response(200, json={"results": []})

    assert await engine_search.search(ENGINE, "acme careers", transport=_engine(handler)) == []
    [kwargs] = built
    assert kwargs.get("trust_env") is False
    assert not kwargs.get("proxy") and not kwargs.get("proxies") and not kwargs.get("mounts")
    assert seen == [("engine.example.test", "/search")]


@pytest.mark.parametrize("reply", [
    httpx.Response(403, text="forbidden"),
    httpx.Response(429, headers={"Retry-After": "60"}, text="slow down"),
    httpx.Response(200, text="<html><title>Just a moment...</title>Checking your browser</html>")],
    ids=["403", "429", "bot-check page"])
async def test_a_refusal_from_the_owners_engine_is_no_answer_and_stops_nothing(monkeypatch, reply):
    """R-NET-05: a failed search is never a refusal: no host stop or rest, and no refusal line."""
    lines = []
    monkeypatch.setattr(refusal_log, "refused", lambda *a, **k: lines.append((a, k)))
    assert await engine_search.search(ENGINE, "q", transport=_engine(lambda r: reply)) is None
    assert host_stops.stopped_reason("engine.example.test") is None
    assert lines == []


async def test_an_empty_answer_that_names_unresponsive_engines_is_no_answer_not_nothing_found():
    """Deep review 2, item 92 (docs/PRD.md 28.14, the owner, 2026-12-07): the engine's own sub-engines timed out or
    refused, so its empty list says nothing about the web; an empty list with no such note is a real "nothing found"."""
    body = {"results": [], "unresponsive_engines": [["engine-a", "timeout"]]}
    assert await engine_search.search(ENGINE, "acme careers",
                                      transport=_engine(lambda r: httpx.Response(200, json=body))) is None
    plain_empty = {"results": [], "unresponsive_engines": []}
    assert await engine_search.search(ENGINE, "acme careers",
                                      transport=_engine(lambda r: httpx.Response(200, json=plain_empty))) == []
    some = {"results": [{"url": "https://a.example.test/c", "title": "C"}], "unresponsive_engines": [["x", "timeout"]]}
    assert await engine_search.search(ENGINE, "acme careers",
                                      transport=_engine(lambda r: httpx.Response(200, json=some))) == [
        {"url": "https://a.example.test/c", "title": "C"}]
