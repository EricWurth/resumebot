"""A first refusal is forgotten once its pause ended more than 14 days ago (the owner, 2026-12-09, "Go with your
recommendations"; PRD path 28): a refusal after that is a first refusal again (a pause), not the second that
stops a host for good. Made-up host under `example.test`; no network."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import host_stops
from tests.support import DEFAULT_OWNER as OWNER

HOST = "careers.forget.example.test"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


async def _stop_after_first(ended_days_ago: int):
    """A host holding a first refusal whose pause ended `ended_days_ago` days before NOW, then one refusal at NOW."""
    ended = NOW - timedelta(days=ended_days_ago)
    async with db.session_factory()() as session:
        row = await bp._pace(session, OWNER, HOST)  # pyright: ignore[reportPrivateUsage]
        row.stopped_at, row.stopped_for = ended - timedelta(days=1), "refused: 403"
        row.stopped_until, row.refusals = ended, 1
        await session.flush()
        row = await host_stops.stop(session, OWNER, HOST, NOW, "refused: 403")
        return row.stopped_until, row.refusals


@pytest.mark.parametrize("days", [20, 15])
async def test_a_first_refusal_forgotten_after_the_window_pauses_again(js, days):
    until, refusals = await _stop_after_first(days)
    assert (refusals, until is not None) == (1, True)


async def test_a_first_refusal_within_the_window_stops_for_good(js):
    until, refusals = await _stop_after_first(10)
    assert (refusals, until) == (2, None)


def test_the_window_is_one_named_constant():
    assert host_stops.FIRST_REFUSAL_FORGOTTEN_AFTER == timedelta(days=14)
