"""A board read like a person keeps the posting day the page it opens already shows (docs/PRD.md 28.9): the
`datePosted` of its embedded job posting, else the date words of the head of the page, else the words of its text. A
date is never invented. A fake tab stands in for the page browser; every host, title and number is made up."""

import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as postings
from tests.jobsearch import test_person_read as base
from tests.jobsearch.test_person_read import BODY, Adapter, FakeDriver, _fetch, _marked, _target
from tests.support import EXAMPLE_SYSTEM, OWNER, pin_clock

world = base.world


def _ld(**more) -> str:
    block = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Programs Lead 1", **more}
    return f'<script type="application/ld+json">{json.dumps(block)}</script>'


def _page_shows(monkeypatch, *, ld: list[str] | None = None, head: str = "") -> None:
    async def evaluate(self, tab, expression):
        return {"ld": ld or [], "head": head}

    monkeypatch.setattr(FakeDriver, "evaluate", evaluate, raising=False)


async def _posted(monkeypatch, world) -> dict[str, date | None]:
    adapter = Adapter()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: adapter})
    await _target("Director of Programs")
    async with db.session_factory()() as session:
        await _marked(session, adapter)
        await postings.refresh(session, OWNER, _fetch(), now=base.NIGHT)
        await session.commit()
    async with db.session_factory()() as session:
        return {p.ext_id: p.posted for p in (await session.scalars(select(JobPosting))).all()}


async def test_a_postings_date_posted_in_its_embedded_job_posting_is_kept(js, monkeypatch, world):
    _page_shows(monkeypatch, ld=[_ld(datePosted="2026-11-20")])
    got = await _posted(monkeypatch, world)
    assert got["R1"] == date(2026, 11, 20) and got["R2"] == date(2026, 11, 20)


async def test_with_no_date_in_the_block_the_date_words_of_the_head_of_the_page_count_from_the_read(
        js, monkeypatch, world):
    pin_clock(monkeypatch, datetime(2026, 11, 30, 12, 0, tzinfo=UTC))
    _page_shows(monkeypatch, ld=[_ld()], head="Programs Lead 1\nOakfield\nPosted 3 Days Ago\nR1")
    got = await _posted(monkeypatch, world)
    assert got["R1"] == date(2026, 11, 27)


async def test_a_page_with_no_block_still_gives_the_date_words_of_its_head(js, monkeypatch, world):
    pin_clock(monkeypatch, datetime(2026, 11, 30, 12, 0, tzinfo=UTC))
    _page_shows(monkeypatch, head="Programs Lead 1\nPosted 2 Days Ago")
    assert (await _posted(monkeypatch, world))["R1"] == date(2026, 11, 28)


async def test_with_no_date_in_the_block_or_the_head_the_words_of_the_text_give_the_day(js, monkeypatch, world):
    _page_shows(monkeypatch, ld=[_ld()], head="Programs Lead 1")
    world.body = BODY + "\nThis position was posted on 11/20/2026.\n"
    assert (await _posted(monkeypatch, world))["R1"] == date(2026, 11, 20)


async def test_a_page_with_no_date_anywhere_leaves_the_posted_day_empty(js, monkeypatch, world):
    _page_shows(monkeypatch, ld=[_ld()], head="Programs Lead 1\nOakfield")
    got = await _posted(monkeypatch, world)
    assert got["R1"] is None and got["R2"] is None


@pytest.mark.parametrize("answer", [RuntimeError("tab gone"), "not data", None])
async def test_a_page_that_cannot_be_asked_leaves_the_posted_day_empty_and_the_read_goes_on(
        js, monkeypatch, world, answer):
    async def evaluate(self, tab, expression):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(FakeDriver, "evaluate", evaluate, raising=False)
    got = await _posted(monkeypatch, world)
    assert got["R1"] is None and "scroll" in world.events
