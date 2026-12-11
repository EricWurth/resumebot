"""Fixtures for the site tests."""

import pytest

from app.sites import site_check


@pytest.fixture
def check_says(monkeypatch):
    """The stand-in for `site.check`: each item key is on plan unless the test names a difference for it. A difference
    given as `(text, cause)` carries the cause the real check names (`SITE_DOWN`: the site did not answer)."""
    differences: dict[str, str] = {}

    async def fake(session, instance, data):
        key = data["item"]["key"]
        if key in differences:
            said = differences[key]
            text, cause = said if isinstance(said, tuple) else (said, None)
            return {"on_plan": False, "difference": text, **({"cause": cause} if cause else {})}
        return {"on_plan": True, "difference": ""}

    monkeypatch.setattr(site_check, "site_check", fake)
    return differences
