"""Lane i-leftovers (app 2.58.5, the owner, 2026-12-08, the bug wave's leftovers). A page read cut by its board's own
share of the night that held no posting is a site not read, as a night-deadline cut with none is (docs/PRD.md 28.17,
29.x); one that held postings keeps them and skips the recipe's judgement. Made-up hosts."""

from datetime import UTC, datetime

import httpx
import pytest

from app import db
from app.jobsearch.adapters._common import Listing, _posting
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.browser.recipes import page_run
from app.jobsearch.fetch import polite
from app.jobsearch.postings import read_progress, site_reads
from app.sites import skills
from app.sites.models import Site, SiteRecipe
from tests.support import OWNER

NOW = datetime(2026, 12, 8, 5, 0, tzinfo=UTC)
HOST = "jobs.example.test"
RECIPE = {"kind": "request", "method": "GET", "url": f"https://{HOST}/api/jobs", "items": "data",
          "fields": {"title": "name", "url": "path", "ext_id": "id", "location": "loc"},
          "url_prefix": f"https://{HOST}"}


async def _live_site() -> None:
    async with db.session_factory()() as session:
        site = Site(owner=OWNER, url=f"https://{HOST}/remote", kind="job_board", read_by="app", list_name="search",
                    on=True, created_at=NOW)
        session.add(site)
        await session.flush()
        session.add(SiteRecipe(owner=OWNER, site_id=site.id, version=1, recipe=RECIPE, state="live", created_at=NOW,
                               health=[{"at": NOW.isoformat(), "rows": 5, "requests": 1, "details": 0, "fill": None}]))
        await session.commit()


async def _refresh(monkeypatch, rows: int) -> tuple[dict, list, list]:
    """Refresh the one live site whose read comes back cut at its share with `rows` postings; (counts, the sites noted
    read, the settle calls)."""
    cut = Listing(postings=[_posting(ext_id=str(n), title=f"Programs Role {n}", location="Remote",
                                     url=f"https://{HOST}/jobs/{n}") for n in range(rows)],
                  truncated=True, note=f"{page_run.SHARE_RAN_OUT}; {rows} postings")

    async def run(*_a, **_k):
        return cut

    noted: list = []
    settled: list = []

    async def note_sites(_session, ids):
        noted.extend(ids)
        ids.clear()

    async def settle(*args, **_k):
        settled.append(args)
        return "ok"

    monkeypatch.setattr(skills, "run_recipe", run)
    monkeypatch.setattr(read_progress, "note_sites", note_sites)
    monkeypatch.setattr(recipe_live, "settle", settle)
    await _live_site()
    async with db.session_factory()() as session:
        _built_in, reads = await site_reads.plan(session, OWNER, [])
        fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
                               per_host_seconds=0)
        counts = await site_reads.refresh(session, OWNER, fetch, reads, NOW)
    return counts, noted, settled


async def test_a_share_cut_read_with_postings_keeps_them_and_skips_the_recipes_judgement(js, monkeypatch):
    counts, noted, settled = await _refresh(monkeypatch, rows=3)
    assert settled == [] and len(noted) == 1 and counts["unread"] == 0 and counts["failed"] == 0


async def test_a_share_cut_read_with_no_postings_is_not_counted_read_and_goes_first_next_time(js, monkeypatch):
    """Old (2.58.5, lane g): it was noted read. New: it stays unread, as a night-deadline cut with none does."""
    counts, noted, settled = await _refresh(monkeypatch, rows=0)
    assert settled == [] and noted == [] and counts["unread"] == 1


# --- finding 12: nothing plain is sent to a host read only in the page browser, a redirect onto it included ---


def _page_only_world(monkeypatch, host: str) -> None:
    from types import SimpleNamespace

    from app import jobsearch
    from app.sites import registry

    monkeypatch.setattr(registry, "for_host", lambda h: SimpleNamespace(kind="job_system", key="pageonly")
                        if h.endswith(host) else None)
    monkeypatch.setattr(jobsearch.adapters, "ADAPTERS", {"pageonly": SimpleNamespace(page_only=True)})


def _fetcher(seen: list[str], redirect_to: str | None = None) -> polite.Fetcher:
    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if redirect_to and request.url.host == "careers.employer-one.test":
            return httpx.Response(302, headers={"location": redirect_to})
        return httpx.Response(200, text="ok")

    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)


async def test_a_plain_request_to_a_page_only_host_is_not_sent_and_is_no_refusal_rest_or_stop(js, monkeypatch):
    """Old: sent, robots.txt first (finding 12, 3 plain robots reads in 7 days). New: nothing is sent, and the
    turned-away request is the app's own, no answer of the host's (PRD 28.5j, the owner, 2026-11-30)."""
    from app.jobsearch.fetch import fault, host_stops

    _page_only_world(monkeypatch, "pageonly-system.test")
    seen: list[str] = []
    fetch = _fetcher(seen)
    url = "https://acme.pageonly-system.test/en/careers"
    with pytest.raises(polite.Refused) as raised:
        await fetch.get(url)
    assert seen == [] and fault.judge(raised.value).no_answer and not fault.judge(raised.value).counts_as_refusal
    assert host_stops.stopped_reason(url) is None


async def test_a_redirect_onto_a_page_only_host_stops_before_it_is_followed(js, monkeypatch):
    _page_only_world(monkeypatch, "pageonly-system.test")
    seen: list[str] = []
    fetch = _fetcher(seen, redirect_to="https://acme.pageonly-system.test/en/careers")
    with pytest.raises(polite.Refused):
        await fetch.get("https://careers.employer-one.test/jobs")
    assert [u for u in seen if "pageonly-system" in u] == []
    assert any("employer-one" in u for u in seen)  # the employer's own page was read: only the hop onto the host stops
