"""The ranker's accuracy lane (owner's go on the accuracy plan, 2026-12-12; plan F10 and F1 layer c): no rank kept on an
empty or short copy, the ranker's own copy of the instructions is gone, a wording-only change of the profile ranks
nothing again, and the rank names the first words of each section of a posting the requirement cut finds no line in.
Synthetic data only."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.doors import scout as mcp_server
from app.jobsearch.models import CleansedPosting, ParseJob
from app.jobsearch.profile import schema
from app.jobsearch.research import rank, requirement_lines
from app.settings import settings
from tests.builders import MINUTE, parse_runner
from tests.jobsearch.test_rank import TEXT, _answer, _jobs, _profile, _queue, _ranks, _role
from tests.support import OWNER, TOKEN


@pytest.fixture
async def agent(js, monkeypatch, scout_token):
    monkeypatch.setattr(settings, "owner", OWNER)
    await parse_runner(seen=MINUTE)


@pytest.fixture
def door():
    return SimpleNamespace(headers={"authorization": f"Bearer {TOKEN}"})


#: One paragraph with no heading and no bullet: the requirement cut finds no line in it.
PROSE = (
    "We are a small programs office and we want a lead for it, and the whole office lives in one old building. You "
    "will run the quarterly review cycle and own the "
    "yearly budget. You have ten years in operations or programs and a bachelor's degree. A master's degree and grant "
    "writing are preferred. Our team is friendly and works from one floor of the building.")
HEADED = TEXT + "\nQualifications\n- Ten years of experience in operations\n- A bachelor's degree"
INSTRUCTIONS = Path(__file__).parents[2].parent / "instructions" / "jobsearch.parser.rank.instructions.md"


async def _shorten_copies() -> None:
    async with db.session_factory()() as session:
        for copy in (await session.scalars(select(CleansedPosting))).all():
            copy.text_clean = ""
        await session.commit()


async def test_a_rank_reported_for_an_empty_copy_is_not_kept(agent, door):
    await _profile()
    await _role("a")
    await _queue()
    await _shorten_copies()
    taken = await mcp_server.jobs_parse_next(door)
    await mcp_server.jobs_parse_report(door, taken["id"], _answer(taken, {1: 80}))
    assert await _ranks() == []


def test_the_ranker_is_told_the_scale_only_and_the_instruction_file_is_the_one_copy_of_the_rules():
    told = rank.how(schema.Settings().ranking_bands)
    assert "below 40" not in told and "Gate" not in told and "Pay note" not in told
    written = INSTRUCTIONS.read_text(encoding="utf-8")
    assert "below 40" not in written and "Pay note" in written


async def test_a_change_of_the_profile_text_alone_ranks_no_role_again(agent, door, monkeypatch):
    await _profile()
    await _role("a")
    await _queue()
    taken = await mcp_server.jobs_parse_next(door)
    await mcp_server.jobs_parse_report(door, taken["id"], _answer(taken, {1: 50}))
    monkeypatch.setattr(rank, "GATE_MARK", "No-go:")  # only the wording of the profile changes
    async with db.session_factory()() as session:
        assert (await rank.ensure_profile(session, OWNER)).version == 2
        await session.commit()
    assert await _queue() == {"version": 2, "roles": 0, "jobs": 0}


# --- the first words of each section ------------------------------------------------------------------------------


def test_prose_with_no_heading_has_no_requirement_line():
    assert requirement_lines.split(PROSE) == []


def test_a_text_is_cut_at_the_given_verbatim_starts_into_lines_of_their_part():
    lines = requirement_lines.cut_at(PROSE, [("required", "You have ten years"), ("preferred", "A master's degree"),
                                             ("duties", "Our team is")])
    assert [(x.n, x.part) for x in lines] == [(1, "required"), (2, "preferred")]
    assert lines[0].text.startswith("You have ten years") and lines[1].text == (
        "A master's degree and grant writing are preferred.")


def test_a_start_not_found_verbatim_or_found_twice_is_ignored():
    text = "Intro here.\nYou need a degree. You need a degree.\nBonus: a second language."
    assert requirement_lines.cut_at(text, [("required", "you need a degree"), ("required", "You need a degree")]) == []
    assert [x.text for x in requirement_lines.cut_at(text, [("preferred", "Bonus: a second")])] == [
        "Bonus: a second language."]


def test_the_answer_may_name_the_first_words_of_the_sections_and_a_bad_one_is_dropped():
    ok, problems = rank.check({"ranks": [{"n": 1, "fit": 40, "why": ["a", "b"], "sections": [
        {"part": "required", "starts": "You have ten years"}, {"part": "nonsense", "starts": "x y z"}, "junk"]}]}, 1)
    assert problems == [] and ok[1] == (40, "a\nb")
    assert getattr(ok[1], "starts", ()) == (("required", "You have ten years"),)


async def test_a_posting_the_cut_finds_no_line_in_asks_for_sections_and_the_located_sections_are_kept(agent, door):
    await _profile()
    await _role("a", text=PROSE)
    await _role("b", text=HEADED)
    await _queue()
    (job,) = await _jobs()
    assert job.text.count("Sections wanted") == 1
    taken = await mcp_server.jobs_parse_next(door)
    answer = _answer(taken, {1: 60, 2: 60})
    for item in answer["ranks"]:
        item["sections"] = [{"part": "required", "starts": "You have ten years"},
                            {"part": "preferred", "starts": "A master's degree"},
                            {"part": "duties", "starts": "Our team is friendly"}]
    await mcp_server.jobs_parse_report(door, taken["id"], answer)
    async with db.session_factory()() as session:
        done = (await session.scalars(select(ParseJob).where(ParseJob.kind == "rank"))).one()
        kept = done.fields["sections"]
    assert len(kept) == 1, "only the role whose text had no line is cut"
    ((_, lines),) = kept.items()
    assert [x["part"] for x in lines] == ["required", "preferred"]
