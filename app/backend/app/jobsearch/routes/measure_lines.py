"""`GET /api/v1/measures/{screen}`: the measure lines one of the owner's screens shows (docs/PRD.md path 50.5). It is
the page's route: it reads on a reader, takes no writer's turn, calls no engine and writes nothing."""

from fastapi import APIRouter, HTTPException

from app.db import ReadSession
from app.jobsearch.figures import lines
from app.settings import settings

router = APIRouter(prefix="/api/v1")


@router.get("/measures/{screen}")
async def measure_lines(screen: str, session: ReadSession) -> dict:
    """`{screen, day, ...parts}`: each part an object or null (the day recorded nothing: the line is left out)."""
    got = await lines.read(session, settings.owner, screen)
    if got is None:
        raise HTTPException(404, "No such screen.")
    return got
