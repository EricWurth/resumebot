"""The engine's door for Claude Code's own telemetry (`routes/otlp.py`, `pool/claude_otel.py`; the owner,
2026-12-01, the bandwidth question): API-request records kept by hour, lane, kind and model, loopback only, nothing
else kept. Every name and figure is made up."""

import gzip
import json
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import db
from app.jobsearch import engine, page
from app.jobsearch.factory import build_app
from app.jobsearch.models import ClaudeApiRequests
from app.jobsearch.pool import claude_otel
from app.settings import settings

NANOS = str(int(datetime(2026, 11, 22, 3, 20, tzinfo=UTC).timestamp() * 1e9))
HOUR = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)


def _attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}  # OTLP/JSON sends an int as a string
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": value}}


def _record(event="claude_code.api_request", **extra):
    attrs = {"event.name": event, "model": "model-a", "input_tokens": 100, "output_tokens": 20,
             "cache_read_tokens": 300, "cache_creation_tokens": 40, "cost_usd": 0.25, "duration_ms": 1500, **extra}
    return {"timeUnixNano": NANOS, "attributes": [_attr(k, v) for k, v in attrs.items()]}


def _body(*records, lane=3, kind="analyst"):
    return {"resourceLogs": [{
        "resource": {"attributes": [_attr("resumebot.lane", str(lane)), _attr("resumebot.kind", kind),
                                    _attr("service.name", "claude-code")]},
        "scopeLogs": [{"logRecords": list(records)}]}]}


def _client(host="127.0.0.1"):
    transport = ASGITransport(app=build_app("engine"), client=(host, 5000))
    return AsyncClient(transport=transport, base_url="http://localhost:8530")


async def _rows() -> list[ClaudeApiRequests]:
    async with db.read_session_factory()() as session:
        return list((await session.scalars(select(ClaudeApiRequests))).all())


async def test_two_api_requests_and_another_event_make_one_hourly_row_with_the_lane_and_kind(js):
    body = _body(_record(), _record(input_tokens=50, cost_usd=0.5), _record(event="claude_code.tool_result"))
    async with _client() as client:
        res = await client.post("/otlp/v1/logs", json=body)
    assert res.status_code == 200 and res.json() == {}
    [row] = await _rows()
    assert (row.owner, row.hour, row.lane, row.kind, row.model) == (settings.owner, HOUR, 3, "analyst", "model-a")
    assert (row.requests, row.input_tokens, row.output_tokens) == (2, 150, 40)
    assert (row.cache_read_tokens, row.cache_creation_tokens, row.duration_ms) == (600, 80, 3000)
    assert row.cost_usd == pytest.approx(0.75)


async def test_a_second_post_adds_into_the_same_row(js):
    async with _client() as client:
        await client.post("/otlp/v1/logs", json=_body(_record()))
        await client.post("/otlp/v1/logs", json=_body(_record()))
    [row] = await _rows()
    assert row.requests == 2 and row.input_tokens == 200


async def test_no_identity_or_prompt_reaches_a_column(js):
    private = {"user.email": "someone@example.test", "user.account_uuid": "acct-1", "user.id": "u-1",
               "organization.id": "org-1",
               "session.id": "sess-1", "request_id": "req-1", "query_source": "main", "prompt": "write me a poem"}
    async with _client() as client:
        await client.post("/otlp/v1/logs", json=_body(_record(**private)))
    assert {c.name for c in ClaudeApiRequests.__table__.columns} == {
        "id", "owner", "hour", "lane", "kind", "model", "requests", "input_tokens", "output_tokens",
        "cache_read_tokens",
        "cache_creation_tokens", "cost_usd", "duration_ms"}
    [row] = await _rows()
    held = " ".join(str(getattr(row, c.name)) for c in ClaudeApiRequests.__table__.columns)
    for secret in ("someone@example.test", "acct-1", "u-1", "org-1", "sess-1", "req-1", "poem", "main"):
        assert secret not in held.replace("model-a", "")
    for parsed in claude_otel.parse(_body(_record(**private))):
        shown = repr(parsed)
        assert not any(secret in shown for secret in ("someone@example.test", "acct-1", "org-1", "sess-1", "poem"))


async def test_a_caller_that_is_not_on_this_machine_gets_403_and_stores_nothing(js):
    async with _client("192.168.1.9") as client:
        res = await client.post("/otlp/v1/logs", json=_body(_record()))
    assert res.status_code == 403
    assert await _rows() == []


async def test_a_body_that_is_bad_empty_oversize_or_of_the_wrong_type_answers_200_keeps_nothing_and_takes_no_turn(js):
    asked: list[float] = []
    db.turn_watchers.append(asked.append)
    try:
        async with _client() as client:
            answers = [
                await client.post("/otlp/v1/logs", content=b"{not json", headers={"content-type": "application/json"}),
                await client.post("/otlp/v1/logs", content=json.dumps(_body(_record())),
                                  headers={"content-type": "text/plain"}),
                await client.post("/otlp/v1/logs", content=b"", headers={"content-type": "application/json"}),
                await client.post("/otlp/v1/logs", content=b" " * (2 * 1024 * 1024 + 1),
                                  headers={"content-type": "application/json"}),
                await client.post("/otlp/v1/logs", content=gzip.compress(b" " * (3 * 1024 * 1024)),
                                  headers={"content-type": "application/json", "content-encoding": "gzip"}),
                await client.post("/otlp/v1/logs", json=_body(_record(event="claude_code.tool_result"))),
                await client.post("/otlp/v1/logs", json=[1, 2]),
            ]
    finally:
        db.turn_watchers.remove(asked.append)
    assert [a.status_code for a in answers] == [200] * 7 and all(a.json() == {} for a in answers)
    assert await _rows() == []
    assert asked == [], "nothing kept, so no writer's turn"


async def test_a_gzip_body_is_read(js):
    raw = gzip.compress(json.dumps(_body(_record())).encode())
    async with _client() as client:
        res = await client.post("/otlp/v1/logs", content=raw,
                                headers={"content-type": "application/json", "content-encoding": "gzip"})
    assert res.status_code == 200
    [row] = await _rows()
    assert row.requests == 1


def test_the_door_is_the_engines_and_not_the_pages():
    assert "app.jobsearch.routes.otlp:router" in engine.ROUTERS
    assert "app.jobsearch.routes.otlp:router" not in page.ROUTERS


def test_parse_reads_int_values_sent_as_strings_and_clamps_what_is_odd():
    body = _body(_record(input_tokens=-5, output_tokens=7, model="m" * 90), kind="k" * 90, lane=500)
    body["resourceLogs"][0]["scopeLogs"][0]["logRecords"].append({
        "body": {"stringValue": "api_request"}, "attributes": [{"key": "input_tokens", "value": {"intValue": "12"}}]})
    first, second = claude_otel.parse(body)
    assert first.input_tokens == 0 and first.output_tokens == 7
    assert (first.lane, len(first.kind), len(first.model)) == (99, 40, 40)
    assert second.input_tokens == 12 and second.model == "unknown", "an event named in the body is kept too"
    assert first.hour == HOUR

