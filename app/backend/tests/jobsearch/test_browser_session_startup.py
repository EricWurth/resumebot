"""A browser session's instructions come in its system prompt, not in its first `browser.next_item` reply (the owner,
2026-12-06: browser_items_per_session stays 1, so the start-up is the cost). A tool reply is written to Claude's prompt
cache fresh each session; the system prompt is the cached prefix. The session names the digest of what it holds
(`X-Context`); a session that holds nothing, or an older text, is sent them in the reply as before (PRD 30.8)."""

import uuid
from datetime import UTC, datetime

import pytest

from app import db
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import leases as bl
from app.jobsearch.browser import reader as br
from app.jobsearch.models import BrowserItem
from app.jobsearch.research import session_context
from app.jobsearch.work import instruction_files
from app.jobsearch.work.door import Caller, caller
from tests.builders import ONE, PATHFINDER, WORKER, browser_world, lease
from tests.jobsearch.example_world import example_world  # noqa: F401

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

OWNER = "owner"
NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)


async def first_offer(kind: str, sid: str, context: str | None) -> dict:
    """The first item of a session that names this owner-context digest (None: it names none)."""
    item_id = await lease(kind, ONE, sid, NOW)
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, uuid.UUID(item_id))
        entry = await bl.session_run(session, OWNER, sid, NOW)
        entry.started = {**entry.started, "instructed": False}
        token = caller.set(Caller(sid, context=context))
        try:
            return await bd._offer(session, OWNER, row, entry, NOW)
        finally:
            caller.reset(token)


async def held_text(kind: str) -> tuple[str, str]:
    async with db.session_factory()() as session:
        text = await session_context.text(session, OWNER, kind)
    return text, session_context.digest(text)


async def test_the_system_text_holds_the_workers_instructions_and_response_template(js):
    await browser_world()
    async with db.session_factory()() as session:
        reader = await instruction_files.read(session, OWNER, "instructions", br.INSTRUCTIONS)
        template = await instruction_files.read(session, OWNER, "templates", br.TEMPLATE)
        learner = await instruction_files.read(session, OWNER, "instructions", br.LEARNER)
        skill = await instruction_files.read(session, OWNER, "templates", br.SKILL_TEMPLATE)
    text, _ = await held_text(session_context.BROWSER_READER)
    assert reader in text and template in text and learner not in text
    path, _ = await held_text(session_context.PATHFINDER)
    assert learner in path and skill in path and reader not in path
    assert text == (await held_text(session_context.BROWSER_READER))[0], "the same prefix each time"


async def test_a_session_that_holds_its_instructions_is_not_sent_them_again(js):
    await browser_world()
    _, digest = await held_text(session_context.BROWSER_READER)
    got = await first_offer("scan", WORKER, digest)
    assert "instructions" not in got and "response_template" not in got
    assert "system prompt" in got["in_your_system_prompt"] and got["item"]["kind"] == "scan"


async def test_a_session_that_holds_nothing_or_an_older_text_is_sent_them(js):
    await browser_world()
    for named in (None, "not-the-digest"):
        got = await first_offer("scan", WORKER, named)
        assert "Easy Apply" in got["instructions"] and got["response_template"]
        assert "in_your_system_prompt" not in got


async def test_the_pathfinder_holds_its_own_text_and_is_still_sent_the_job_systems(js):
    await browser_world(learned=False, extra_sites=False, added_by="owner")
    _, reader_digest = await held_text(session_context.BROWSER_READER)
    _, digest = await held_text(session_context.PATHFINDER)
    wrong = await first_offer("map", PATHFINDER, reader_digest)
    assert "browser.skill" in wrong["instructions"], "the reader's text is not the Pathfinder's"
    got = await first_offer("map", PATHFINDER, digest)
    assert "instructions" not in got and "response_template" not in got and "job_systems" in got


async def test_an_owner_edit_to_the_instructions_reaches_the_next_session(js):
    await browser_world()
    _, before = await held_text(session_context.BROWSER_READER)
    async with db.session_factory()() as session:
        await instruction_files.save(
            session, OWNER, "instructions", br.INSTRUCTIONS, "Owner's own words. Easy Apply never.", "test")
        await session.commit()
    text, after = await held_text(session_context.BROWSER_READER)
    assert "Owner's own words" in text and after != before
    stale = await first_offer("scan", WORKER, before)
    assert "Owner's own words" in stale["instructions"], "a session started before the edit is sent the new text"
    assert "instructions" not in await first_offer("scan", WORKER_B, after)


WORKER_B = "browser_reader-bbbb2222"
