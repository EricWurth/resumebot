"""The door Claude Code's own telemetry is sent to (the engine's; the runner points each session's OpenTelemetry here,
`app/scout/scout.mjs` `otelEnv`). Loopback only: Claude Code cannot carry the agent token (the runner sets no exporter
headers), so the address is the check. Whatever arrives, a caller on this machine is answered 200 with `{}`: a session
must never retry or fail on it. What is kept is `pool/claude_otel.py`'s alone."""

import gzip
import io
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db import Session
from app.jobsearch.browser import go_status
from app.jobsearch.pool import claude_otel
from app.settings import settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/otlp")

#: The most a body may be, inflated: 2 MB.
MAX_BODY = 2 * 1024 * 1024


def _inflate(raw: bytes, encoding: str) -> bytes | None:
    """The body as sent, or None when it is over the cap (inflated, for a gzip one) or is not valid gzip."""
    if len(raw) > MAX_BODY:
        return None
    if "gzip" not in encoding.lower():
        return raw
    try:
        out = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_BODY + 1)  # one byte past the cap shows an over-size body
    except (OSError, EOFError, ValueError):
        return None
    return out if len(out) <= MAX_BODY else None


@router.post("/v1/logs")
async def logs(request: Request, session: Session) -> JSONResponse:
    """Keep the API-request records of an OTLP/JSON logs body, summed by hour, lane, kind and model."""
    if not go_status.from_this_machine(request.client.host if request.client else None):
        return JSONResponse({"detail": "this door is for this computer"}, status_code=403)
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        return JSONResponse({})
    body = _inflate(await request.body(), request.headers.get("content-encoding", ""))
    if not body:
        return JSONResponse({})
    try:
        kept = claude_otel.parse(json.loads(body))
    except (ValueError, RecursionError):
        return JSONResponse({})
    if kept:  # the writer's turn is taken only when something is kept
        try:
            await claude_otel.add(session, settings.owner, kept)
            await session.commit()
        except Exception:  # a session never fails on what the app could not keep
            log.warning("claude telemetry: could not keep %d request(s)", len(kept), exc_info=True)
    return JSONResponse({})
