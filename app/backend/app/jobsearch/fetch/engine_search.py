"""One search of the owner's own search engine (docs/PRD.md 28.14, 32.3; the owner, 2026-12-03: "should we make the
search engine an optional search setting? point to a url?"). The address is `Settings.search_engine_url`, an engine the
owner runs (SearXNG style: it answers JSON for `?q=...&format=json`).

It is the one read that leaves outside the VPN (the owner accepted it, 2026-12-03): it is the owner's own engine, not a
site being read, so it has its own plain client, never `polite.default_transport()`, and it works with the tunnel wanted
and down and to a private or loopback address. It reaches only the setting's own address (a redirect to another host is
no answer) and nothing else in the app gains a direct route. No robots.txt. A search that fails is NO ANSWER (None):
never a refusal, rest, pause or stop, and it never touches `host_stops`."""

import asyncio
import logging
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app import db
from app.settings import APP_NAME, VERSION

log = logging.getLogger(__name__)

USER_AGENT = f"{APP_NAME}/{VERSION} (a personal job-search assistant; asks its owner's own search engine)"
TIMEOUT_SECONDS = 20.0
#: At most one request a second.
MIN_GAP_SECONDS = 1.0
#: Redirects followed on the engine's own host (an http to https hop, a trailing slash); never another host.
MAX_SAME_HOST_HOPS = 3

#: The clock and the wait of the one-a-second pace, replaceable by a test.
_now = time.monotonic
_sleep = asyncio.sleep
_last: float | None = None
_pace = asyncio.Lock()


def _address_for(address: str, query: str) -> str:
    """The address with `q` and `format=json` added; an existing query string is kept."""
    parts = urlsplit(address.strip())
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("q", "format")]
    pairs += [("q", query), ("format", "json")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))


async def _wait_a_second() -> None:
    global _last
    async with _pace:
        if _last is not None and (gap := MIN_GAP_SECONDS - (_now() - _last)) > 0:
            await _sleep(gap)
        _last = _now()


async def search(address: str, query: str, *, transport: httpx.AsyncBaseTransport | None = None) -> list[dict] | None:
    """The results of one search, `[{url, title}]` in the engine's order, or None when there is no answer (a failure,
    a status other than 200, a body that is not the engine's JSON, a redirect to another host, an empty list from an
    engine that names unresponsive engines: the sites it could not ask may hold the answer)."""
    if not address or not address.strip() or not query.strip():
        return None
    db.outside_transaction(f"a search of the owner's engine ({urlsplit(address.strip()).hostname})")
    target = _address_for(address, query)
    host = urlsplit(target).hostname
    try:
        await _wait_a_second()
        async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                                     timeout=TIMEOUT_SECONDS,
                                     headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as client:
            for _ in range(MAX_SAME_HOST_HOPS + 1):
                reply = await client.get(target)
                if reply.is_redirect and (where := reply.headers.get("location")):
                    nxt = str(reply.url.join(where))
                    if urlsplit(nxt).hostname != host:
                        return None
                    target = nxt
                    continue
                break
            else:
                return None
            if reply.status_code != 200:
                return None
            body = reply.json()
    except Exception:  # a failed search is no answer, whatever the cause
        log.info("a search of the owner's engine gave no answer", exc_info=True)
        return None
    rows = body.get("results") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return None
    if not rows and isinstance(body, dict) and body.get("unresponsive_engines"):
        return None  # its own sub-engines did not answer: an empty list says nothing about the web (item 92)
    return [{"url": r["url"].strip(), "title": str(r.get("title") or "")} for r in rows
            if isinstance(r, dict) and isinstance(r.get("url"), str) and r["url"].strip()]
