"""Every route of the runner's router answers 401 to a call with no agent token, whatever else is wrong with the call
(a missing body or query is no 422 first). Synthetic data only."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.jobsearch.main import app
from app.jobsearch.routes import runner

ROUTES = sorted((path, method) for r in runner.router.routes for path in [r.path] for method in r.methods)


def test_the_runner_router_has_routes():
    assert len(ROUTES) >= 10


@pytest.mark.parametrize(("path", "method"), ROUTES)
async def test_a_call_with_no_token_is_refused_401(js, path, method):
    url = path.replace("{run_id}", "x")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.request(method, url)
    assert reply.status_code == 401
