"""The first words of the sections a ranker named are kept with the posting's cleansed copy, and the analyst's line
split cuts a text its normal cut finds no line in at them (the owner's go on the accuracy plan, 2026-12-12; plan F1
layer c). Synthetic data only."""

from sqlalchemy import select

from app import db
from app.jobsearch.doors import scout as mcp_server
from app.jobsearch.models import CleansedPosting, Opportunity
from app.jobsearch.research import analysis
from tests.jobsearch import test_rank_accuracy as accuracy
from tests.jobsearch.test_rank import _answer, _profile, _queue, _role
from tests.jobsearch.test_rank_accuracy import HEADED, PROSE

agent, door = accuracy.agent, accuracy.door  # the fixtures of the rank accuracy tests
STARTS = [{"part": "required", "starts": "You have ten years"}, {"part": "preferred", "starts": "A master's degree"},
          {"part": "duties", "starts": "Our team is friendly"}]


async def _lines(role_id) -> dict:
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        return await analysis._requirement_lines(session, role)


async def _set_sections(sections) -> None:
    async with db.session_factory()() as session:
        for copy in (await session.scalars(select(CleansedPosting))).all():
            copy.sections = sections
        await session.commit()


async def _rank_with_sections(door_) -> None:
    await _queue()
    taken = await mcp_server.jobs_parse_next(door_)
    answer = _answer(taken, {n: 60 for n in range(1, len(taken["postings"]) + 1)} if "postings" in taken else {1: 60})
    for item in answer["ranks"]:
        item["sections"] = STARTS
    await mcp_server.jobs_parse_report(door_, taken["id"], answer)


async def test_the_sections_a_ranker_named_are_kept_with_the_copy_and_give_the_analyst_numbered_lines(agent, door):
    await _profile()
    role_id = await _role("a", text=PROSE)
    assert await _lines(role_id) == {}, "the normal cut finds no line in a text with no heading"
    await _rank_with_sections(door)
    async with db.session_factory()() as session:
        (copy,) = (await session.scalars(select(CleansedPosting))).all()
    assert copy.sections == [
        ["required", "You have ten years"], ["preferred", "A master's degree"], ["duties", "Our team is friendly"]]
    found = (await _lines(role_id))["requirement_lines"]
    assert [x["line"] for x in found["required"]] == [1]
    assert found["required"][0]["text"].startswith("You have ten years")
    assert [x["text"] for x in found["preferred"]] == ["A master's degree and grant writing are preferred."]


async def test_a_stored_start_not_found_verbatim_is_ignored(agent):
    await _profile()
    role_id = await _role("a", text=PROSE)
    await _set_sections([["required", "you have ten years"], ["preferred", "A doctorate and more"]])
    assert await _lines(role_id) == {}


async def test_a_posting_the_normal_cut_already_splits_is_unchanged_by_stored_sections(agent):
    await _profile()
    role_id = await _role("b", text=HEADED)
    before = await _lines(role_id)
    assert before["requirement_lines"]["required"], "the headed text has required lines of its own"
    await _set_sections([["preferred", "Ten years of experience in operations"]])
    assert await _lines(role_id) == before


async def test_a_second_rank_of_the_same_copy_leaves_the_starts_already_stored(agent, door):
    """Old: `rank.keep` rewrote the copy's sections with the new ranker's starts, so the numbered lines changed between
    the analyst's hand-out and its submit. New: starts already stored for the copy stand (the accuracy plan go,
    2026-12-12)."""
    from app.jobsearch.models import RoleRank

    await _profile()
    await _role("a", text=PROSE)
    await _rank_with_sections(door)
    stored = [["required", "You have ten years"]]
    await _set_sections(stored)
    async with db.session_factory()() as session:  # the same copy is ranked again, with starts of its own
        for rank in (await session.scalars(select(RoleRank))).all():
            await session.delete(rank)
        await session.commit()
    await _rank_with_sections(door)
    async with db.session_factory()() as session:
        (copy,) = (await session.scalars(select(CleansedPosting))).all()
    assert copy.sections == stored
