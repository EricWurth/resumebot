"""The polite fetcher keeps no cookies between requests and sends no credential-bearing header to another host after a
redirect; a refusal line says who answered. No network: a mock transport answers. Synthetic data only."""

import logging

import httpx

from app.jobsearch.fetch.polite import Fetcher

PAGE = "https://jobs.example.test/board"
API = "https://jobs.example.test/api/list"


async def test_a_redirect_to_another_host_leaves_the_credential_headers_behind():
    seen: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(request)
        if request.url.host == "jobs.example.test":
            return httpx.Response(302, headers={"location": "https://other.example.test/landing"})
        return httpx.Response(200, json={})

    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0)
    await fetch.get(API, headers={"Cookie": "TOKEN=secret-one", "X-CALYPSO-CSRF-TOKEN": "t", "Referer": PAGE,
                                  "Origin": "https://jobs.example.test"})
    first, second = seen[0], seen[-1]
    assert first.headers["cookie"] == "TOKEN=secret-one" and first.headers["x-calypso-csrf-token"] == "t"
    assert second.url.host == "other.example.test"
    assert not {"cookie", "x-calypso-csrf-token", "referer", "origin"} & set(second.headers)


async def test_a_refusal_line_says_who_answered(caplog):
    caplog.set_level(logging.WARNING)

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429, headers={"Server": "edge-a"}, text="Too\nmany   requests " + "x" * 200)

    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0)
    await fetch.get(PAGE, patient=False)
    line = next(r.getMessage() for r in caplog.records
                if r.name == "app.night.fetch" and r.getMessage().startswith("refusal "))
    assert "Server: edge-a; title: none; body: Too many requests xxx" in line
