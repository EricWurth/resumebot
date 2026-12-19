"""The resolution pass takes its `only` list into the query, and a malformed bracketed address is no host (not a crash).
Synthetic data only."""

import httpx
from sqlalchemy import event, select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import resolve
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import Employer
from tests.support import OWNER


def _quiet_fetcher() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def test_from_pages_with_only_loads_no_employer_outside_it(js):
    async with db.session_factory()() as session:
        for name in ("Acme", "Globex"):
            (await employers.find_or_make(session, OWNER, name)).careers_url = f"https://{name.lower()}.example/jobs"
        await session.commit()
    async with db.session_factory()() as session:
        wanted = await session.scalar(select(Employer.id).where(Employer.name == "Acme"))
        loaded: set[str] = set()

        def record(target, _context):
            loaded.add(target.name)

        event.listen(Employer, "load", record)
        try:
            await resolve.from_pages(session, OWNER, _quiet_fetcher(), only={wanted})
        finally:
            event.remove(Employer, "load", record)
        assert loaded == {"Acme"}, "the query itself is limited to `only`, not filtered after loading every employer"


async def test_a_malformed_bracketed_address_has_no_host_and_never_raises():
    assert resolve._site_domain("http://[::1/x") == ""
    assert resolve._site_domain(None) == ""
    assert resolve._site_domain("https://www.Acme.example./jobs") == "acme.example"
