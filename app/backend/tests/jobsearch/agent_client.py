"""The one `client` fixture of the tests that call the agent routes (`GET /api/v1/agent/work`): the owner set, a profile
loaded, an ASGI client on the app. Import it by name (`# noqa: F401, F811`), as a fixture."""

import pytest
from httpx import ASGITransport, AsyncClient

from app import db
from app.jobsearch.main import app
from app.settings import settings
from tests.support import OWNER, load_profile


@pytest.fixture
async def client(js, monkeypatch, scout_token):
    monkeypatch.setattr(settings, "owner", OWNER)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
