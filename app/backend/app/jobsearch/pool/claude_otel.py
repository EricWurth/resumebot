"""What Claude Code's own telemetry says its sessions asked of the API (the owner, 2026-12-01, the bandwidth question:
meter Claude's own traffic per lane and kind).

Each session the runner starts exports its log records as OTLP/JSON to the engine's own door (`routes/otlp.py`, loopback
only). The runner tags the session's resource with `resumebot.lane` and `resumebot.kind`. `parse` keeps the
`api_request` records and, of each, only the hour, the lane, the kind, the model, the token and time figures and the
cost: never an account, organization, session or request identity, and never a prompt or an answer (the runner sets no
content flag, and none of those attributes is read here). `add` puts them into one row for each (owner, hour, lane,
kind, model). Services flush; the route commits."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import ClaudeApiRequests
from app.timeutil import utc_now

#: The names an API-request record goes by (the event's own, with and without the product's prefix).
EVENTS = frozenset({"api_request", "claude_code.api_request"})
_TEXT = 40
_MAX_LANE = 99


@dataclass(frozen=True)
class ApiRequest:
    """One API request of one session, reduced to what the night's cost data keeps."""

    hour: datetime
    lane: int
    kind: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float
    duration_ms: int


def _value(wrapped: Any) -> Any:
    """An OTLP/JSON attribute value (`{"stringValue": ...}`; `intValue` arrives as a string; `doubleValue`)."""
    if not isinstance(wrapped, dict):
        return None
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in wrapped:
            return wrapped[key]
    return None


def _attributes(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                out[item["key"]] = _value(item.get("value"))
    return out


def _number(value: Any) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if 0 < n < float("inf") else 0.0  # NaN, negative and infinite are none


def _text(value: Any) -> str:
    return str(value).strip()[:_TEXT] if value not in (None, "") else "unknown"


def _hour(nanos: Any, now: datetime) -> datetime:
    moment = now
    try:
        if nanos not in (None, "") and int(nanos) > 0:
            moment = datetime.fromtimestamp(int(nanos) / 1e9, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        moment = now
    return moment.replace(minute=0, second=0, microsecond=0)


def parse(body: Any, now: datetime | None = None) -> list[ApiRequest]:
    """The API requests an OTLP/JSON logs body holds. Anything else in it, and any attribute not named in the module's
    docstring, is left out."""
    now = now or utc_now()
    found: list[ApiRequest] = []
    if not isinstance(body, dict):
        return found
    for resource_logs in body.get("resourceLogs") or []:
        if not isinstance(resource_logs, dict):
            continue
        resource = _attributes((resource_logs.get("resource") or {}).get("attributes"))
        lane = min(int(_number(resource.get("resumebot.lane"))), _MAX_LANE)
        kind = _text(resource.get("resumebot.kind"))
        for scope in resource_logs.get("scopeLogs") or []:
            for record in (scope.get("logRecords") or []) if isinstance(scope, dict) else []:
                if not isinstance(record, dict):
                    continue
                attrs = _attributes(record.get("attributes"))
                name = attrs.get("event.name") or _value(record.get("body"))
                if name not in EVENTS:
                    continue
                found.append(ApiRequest(
                    hour=_hour(record.get("timeUnixNano"), now), lane=lane, kind=kind, model=_text(attrs.get("model")),
                    input_tokens=int(_number(attrs.get("input_tokens"))),
                    output_tokens=int(_number(attrs.get("output_tokens"))),
                    cache_read_tokens=int(_number(attrs.get("cache_read_tokens"))),
                    cache_creation_tokens=int(_number(attrs.get("cache_creation_tokens"))),
                    cost_usd=_number(attrs.get("cost_usd")), duration_ms=int(_number(attrs.get("duration_ms")))))
    return found


async def add(session: AsyncSession, owner: str, requests: list[ApiRequest]) -> None:
    """Add the requests into the rows of their (hour, lane, kind, model), making one when none is there. It flushes."""
    rows: dict[tuple, ClaudeApiRequests] = {}
    for r in requests:
        key = (r.hour, r.lane, r.kind, r.model)
        row = rows.get(key)
        if row is None:
            row = await session.scalar(select(ClaudeApiRequests).where(
                ClaudeApiRequests.owner == owner, ClaudeApiRequests.hour == r.hour, ClaudeApiRequests.lane == r.lane,
                ClaudeApiRequests.kind == r.kind, ClaudeApiRequests.model == r.model))
            if row is None:
                row = ClaudeApiRequests(owner=owner, hour=r.hour, lane=r.lane, kind=r.kind, model=r.model, requests=0,
                                        input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_creation_tokens=0,
                                        cost_usd=0.0, duration_ms=0)
                session.add(row)
            rows[key] = row
        row.requests += 1
        row.input_tokens += r.input_tokens
        row.output_tokens += r.output_tokens
        row.cache_read_tokens += r.cache_read_tokens
        row.cache_creation_tokens += r.cache_creation_tokens
        row.cost_usd += r.cost_usd
        row.duration_ms += r.duration_ms
    await session.flush()
