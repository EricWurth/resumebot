"""The night's scorecard carries what Claude Code's own telemetry measured (`work/scorecard.py`, `claude_api`; the
owner, 2026-12-01, the bandwidth question). Everything is made up."""

from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.fetch import traffic
from app.jobsearch.models import ClaudeApiRequests
from app.jobsearch.work import scorecard
from tests.jobsearch.test_night_backup import WINDOW_PROFILE
from tests.support import OWNER, load_profile

DAY = date(2026, 11, 22)
INSIDE = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_meter():
    traffic.new_night()
    yield
    traffic.new_night()


def _row(hour, lane, kind, model="model-a", **figures) -> ClaudeApiRequests:
    base = dict(requests=1, input_tokens=100, output_tokens=25, cache_read_tokens=300, cache_creation_tokens=100,
                cost_usd=0.5, duration_ms=1000)
    return ClaudeApiRequests(owner=OWNER, hour=hour, lane=lane, kind=kind, model=model, **{**base, **figures})


async def test_the_card_carries_the_days_claude_api_totals_by_kind_and_lane_and_leaves_other_days_out(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        session.add_all([
            _row(INSIDE, 1, "scout", requests=2), _row(INSIDE, 2, "analyst"), _row(INSIDE, 1, "scout", model="model-b"),
            _row(datetime(2026, 11, 21, 3, 0, tzinfo=UTC), 1, "scout", requests=9),  # the day before
            _row(datetime(2026, 11, 23, 12, 0, tzinfo=UTC), 1, "scout", requests=9),  # the day after
        ])
        await session.commit()
    async with db.session_factory()() as session:
        card = await scorecard.measure(session, OWNER, DAY, counters={})
    api = card["claude_api"]
    assert api["requests"] == 4
    assert (api["input_tokens"], api["output_tokens"], api["cache_read_tokens"], api["cache_creation_tokens"]) == (
        300, 75, 900, 300)
    assert api["cost_usd"] == pytest.approx(1.5)
    assert api["by_kind"]["scout"]["requests"] == 3 and api["by_kind"]["analyst"]["requests"] == 1
    assert api["by_kind"]["scout"]["input_tokens"] == 200
    assert api["by_lane"] == {"1": 3, "2": 1}, "string keys: the card is stored as JSON"
    assert api["estimate"] is True


async def test_the_estimate_follows_the_rule_four_bytes_a_token_up_for_input_and_cache_down_for_output(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        session.add(_row(INSIDE, 1, "scout"))
        await session.commit()
    async with db.session_factory()() as session:
        api = (await scorecard.measure(session, OWNER, DAY, counters={}))["claude_api"]
    assert scorecard.estimate_bytes(input_tokens=100, cache_read_tokens=300, cache_creation_tokens=100,
                                    output_tokens=25) == (2000, 100)
    assert (api["est_upload_bytes"], api["est_download_bytes"]) == (2000, 100)


async def test_a_day_with_no_telemetry_has_a_card_of_zeros(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    async with db.session_factory()() as session:
        api = (await scorecard.measure(session, OWNER, DAY, counters={}))["claude_api"]
    assert api["requests"] == 0 and api["by_kind"] == {} and api["by_lane"] == {} and api["est_upload_bytes"] == 0
