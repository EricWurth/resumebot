"""What the live-stream tests share: a synthetic role, a way to add rows, a subscriber that is listening, and a drain of
what it was sent. Synthetic names only."""

import asyncio
import uuid
from datetime import date

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.models import Opportunity
from app.jobsearch.pipeline import live, live_sink
from tests.support import OWNER


def role(slug, status=stages.FIRST_IMPRESSION, **extra) -> Opportunity:
    extra.setdefault("found", date.today())
    return Opportunity(
        owner=OWNER,
        slug=slug,
        company=f"Co {slug}",
        title=f"Role {slug}",
        status=status,
        origin="scout",
        match_key=f"co {slug}|role {slug}",
        **extra,
    )


async def add(*rows) -> list[uuid.UUID]:
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()
        return [r.id for r in rows]


async def drain(sub: live.Subscriber, kind: str | None = None, *, counts: bool = False):
    """What is queued now (the queue is emptied): `(kind, data)` pairs, or just the data of one `kind` when it is given.
    The owner's counts are left out unless `counts` is set; the ones asked for are waited for."""
    await live_sink.settle()
    while (counts or kind == "counts") and live.broker._tasks:  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait(list(live.broker._tasks))  # pyright: ignore[reportPrivateUsage]
    out = []
    while not sub.queue.empty():
        _, got, data = sub.queue.get_nowait()
        if kind is not None:
            if got == kind:
                out.append(data)
        elif got != "counts" or counts:
            out.append((got, data))
    return out


@pytest.fixture
def listening(js):
    sub = live.broker.subscribe(OWNER)
    yield sub
    live.broker.unsubscribe(sub)
