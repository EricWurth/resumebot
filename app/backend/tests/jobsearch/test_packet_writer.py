"""The packet writer (build_packet.bpmn, `packet_writer.py`, `seats.py`): a packet put together from the story library
by its seats, the code steps between them, the gate, the fix and the arbitrator, and filing it. Every seat's answer is
scripted; everything is made up."""

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from process_engine.models import ProcHistory, ProcInstance, ProcWait
from sqlalchemy import select

from app import db
from app.agents import roster
from app.jobsearch.loops.startup import run_startup_fixups
from app.jobsearch.models import Opportunity, Packet, SeatRun
from app.jobsearch.profile import agent_models
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import session_lifecycle
from app.jobsearch.writing import library as story_library
from app.jobsearch.writing import packet_writer, packets, seats
from app.models.work import Task
from tests.builders import (
    FACTS_CLEAN,
    LIBRARY,
    RESEARCH,
    compose_reply,
    library_built,
    packet_setup,
    plan_reply,
    run_seats,
    write_packet,
)
from tests.support import OWNER


async def _start(role_id, feedback="") -> str:
    async with db.session_factory()() as session:
        packet = await packets.start(session, OWNER, role_id, feedback)
        await session.commit()
        return str(packet.id)


async def _packet(packet_id: str) -> Packet:
    async with db.session_factory()() as session:
        return await session.get(Packet, uuid.UUID(packet_id))


async def _path(packet_id: str) -> list[str]:
    async with db.session_factory()() as session:
        packet = await session.get(Packet, uuid.UUID(packet_id))
        rows = (await session.scalars(select(ProcHistory).where(ProcHistory.instance_id == packet.instance_id)
                                      .order_by(ProcHistory.seq))).all()
        return [r.to_element for r in rows if r.to_element]


async def test_a_clean_packet_goes_compose_once_over_gate_and_is_filed_ready_from_the_library(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    done = await write_packet()
    assert done == ["Plan", "Compose", "Facts_1"]
    packet = await _packet(packet_id)
    assert packet.status == "ready" and all(c["ok"] for c in packet.checks if c["blocking"])
    bullets = packet.resume["roles"][0]["bullets"]
    # the library line is printed as approved, and cites the master line it rests on, not the library's id
    assert bullets == [{"text": "Led the risk working group across client engagements.", "from": ["b-risk"]}]
    assert packet.resume["summary_from"] == ["b-risk"] and packet.letter["from"] == ["b-risk"]
    assert packet.resume["roles"][0]["employer"] == "Northwind Labs"  # code prints what the master holds
    printed = packet.resume["roles"][0]
    assert (printed["title"], printed["start"]) == ("Senior Manager", "2022")
    assert packet.resume["name"] == "Pat Example" and packet.resume["education"][0]["degree"] == "MS in Leadership"
    # the app prints the contact line itself (the writer was never handed it)
    assert packet.resume["contact"] == ["Oakfield, ST", "555-010-0199", "pat@example.test"]
    assert packet.comp["ask"] > 0  # worked out from the role's research
    assert packet.reasoning["problem"] == "They need programs that run."
    assert any(c["check"] == "The facts gate" and c["ok"] and not c["blocking"] for c in packet.checks)
    assert packet.written_at is not None
    path = await _path(packet_id)
    assert path.index("Compose") < path.index("Check_1") < path.index("Facts_1")
    assert "Fix" not in path and "Mark_ready" in path
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        tasks = (await session.scalars(select(Task).where(Task.kind == "read_packet"))).all()
        assert role.status == "second_impression" and role.packet_complete is True, "a packet moves no role: Go does"
        assert tasks == [], "no read-the-packet task: a packet that passes is ready (path 23.2)"


async def test_a_fractional_hourly_roles_packet_carries_no_yearly_ask(js):
    role_id = await packet_setup()
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, role_id)
        role.title, role.comp = f"Fractional {role.title}", "$190-$630 an hour"
        await session.commit()
    packet_id = await _start(role_id)
    await write_packet()
    packet = await _packet(packet_id)
    assert "ask" not in packet.comp and "range" not in packet.comp


async def test_every_seat_is_one_turn_with_its_model_and_the_cost_is_kept(js):
    role_id = await packet_setup()
    await _start(role_id)
    async with db.session_factory()() as session:
        taken = (await seats.take(session, OWNER, "s-1"))["seat"]
        await session.commit()
    # the owner's text is the system prompt, the role's the prompt (old: all in the system prompt; 2026-12-01)
    assert taken["model"] == "claude-opus-5-5" and taken["prompt"].startswith(seats.PROMPT_SPLIT)
    assert "THE POSTING" in taken["prompt"] and "THE POSTING" not in taken["system"]
    # the seat's text is its instructions, its reply shape and its inputs: the library, never the whole master
    assert "# You plan a cover letter before it is written" in taken["system"]
    assert "## Your reply" in taken["system"] and "THE RESUME LIBRARY" in taken["system"]
    assert "L001" in taken["system"] and "Led the risk working group" in taken["system"]
    assert "THE RESUME LIBRARY" not in taken["prompt"], "the large owner blocks are in the cached part only"
    async with db.session_factory()() as session:
        # a second session is handed nothing while the first holds the seat
        assert (await seats.take(session, OWNER, "s-2"))["seat"] is None
        await seats.answer(session, OWNER, taken["id"], {"text": json.dumps(plan_reply()),
                                                         "spend": {"cost_usd": 0.42, "input_tokens": 9,
                                                                   "output_tokens": 3}})
        await session.commit()
    async with db.session_factory()() as session:
        run = await session.get(SeatRun, uuid.UUID(taken["id"]))
        assert run.ok is True and run.cost_usd == 0.42 and run.element == "Plan"
        plan_done = (await seats.take(session, OWNER, "s-3"))["seat"]
        assert plan_done["model"] == "claude-opus-5-5"
        assert "# You compose a job application packet" in plan_done["system"]
        assert "THE PLAN (" in plan_done["prompt"] and "THE PLAN (" not in plan_done["system"]
        await seats.answer(session, OWNER, plan_done["id"], {"text": json.dumps(compose_reply())})
        nxt = (await seats.take(session, OWNER, "s-4"))["seat"]
        assert nxt["model"] == "claude-sonnet-5-5" and "# You are the facts gate" in nxt["system"]


async def test_assembly_resolves_ids_drops_a_second_line_of_the_same_claim_and_names_what_does_not_fit():
    data = copy.deepcopy(LIBRARY)
    data["lines"].append({"id": "L009", "kind": "bullet", "role": "northwind-lead", "entry": "b-risk", "work": "risk",
                          "side": "client", "text": "Ran risk reviews for every client engagement", "from": ["b-risk"]})
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    problems: list[str] = []
    reply = compose_reply(roles=[{"role": "northwind-lead", "intro": "S-northwind-lead",
                                  "lines": ["L001", "L009", "L404"]}],
                          competencies=[{"area": "X", "items": [{"term": "Knowledge", "backed_by": "L002"}]}])
    draft = packet_writer.assemble(reply, data, docs, problems)
    role = draft["resume"]["roles"][0]
    assert [b["lib"] for b in role["bullets"]] == ["L001"]
    assert role["intro"].startswith("Ran the practice") and role["intro_from"] == ["b-risk"]
    assert any("a second line of one claim" in p for p in problems)
    assert any("'L404'" in p for p in problems)


async def test_an_achievement_that_tells_a_printed_lines_claim_is_dropped():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    # written for its own entry, but it rests on the entry L001 was written for: the same accomplishment
    data["lines"].append({"id": "L010", "kind": "achievement", "role": None, "entry": "a-other", "claim": "risk-led",
                          "text": "Led the risk working group for the practice", "from": ["b-risk"]})
    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    problems: list[str] = []
    draft = packet_writer.assemble(compose_reply(achievements=["L003", "L010"]), data, docs, problems)
    assert [a["lib"] for a in draft["resume"]["achievements"]] == ["L003"]
    assert any("L010" in p and "claim" in p for p in problems)


async def test_a_scope_line_the_rules_always_print_falls_back_to_the_masters_own_words_when_the_library_holds_none():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    resume = copy.deepcopy(RESUME)
    resume["roles"][0]["intro"] = "Ran the practice's client risk work."
    data = copy.deepcopy(LIBRARY)
    data["lines"] = [ln for ln in data["lines"] if ln["kind"] != "scope"]  # held out when the library was built
    data["rules"]["roles"] = {"northwind-lead": {"min": None, "max": None, "firm_first": False, "scope": True}}
    docs = Documents.model_validate({"resume": resume, "about": ABOUT})
    draft = packet_writer.assemble(compose_reply(), data, docs, [])
    role = draft["resume"]["roles"][0]
    assert role["intro"] == "Ran the practice's client risk work." and role["intro_from"] == ["northwind-lead"]
    # the employer prints just above it: the master's words lose its name
    assert packet_writer.without_employer("Sole leader of Northwind's risk practice, reporting to its COO.",
                                          "Northwind Labs") == "Sole leader of the risk practice, reporting to its COO."
    assert packet_writer.without_employer("Northwind Labs: ran the risk practice", "Northwind Labs") == (
        "Ran the risk practice")
    assert packet_writer.without_employer("At Northwind, ran the risk practice for clients", "Northwind Labs") == (
        "Ran the risk practice for clients")
    assert packet_writer.without_employer("Ran the risk practice at Northwind", "Northwind Labs") == (
        "Ran the risk practice")
    hard, _flags = packet_writer.code_findings(draft, data, docs, None)
    assert not any("prints no scope line" in h for h in hard)


async def test_the_owners_rule_puts_a_roles_firm_side_lines_first_and_its_scope_line_always_prints():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    data["rules"]["roles"] = {"northwind-lead": {"min": 1, "max": 3, "firm_first": True, "scope": True}}
    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    draft = packet_writer.assemble(compose_reply(roles=[{"role": "northwind-lead", "intro": "",
                                                         "lines": ["L001", "L002"]}]), data, docs, [])
    role = draft["resume"]["roles"][0]
    assert [b["lib"] for b in role["bullets"]] == ["L002", "L001"]  # firm before client
    assert role["intro"]  # the rule prints it though the composer chose none


async def test_a_name_the_client_rule_keeps_out_and_a_count_outside_the_owners_fails_the_code_checks():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    data["rules"] = {"protected": ["Initech"], "approved": [],
                     "roles": {"northwind-lead": {"min": 2, "max": 3, "firm_first": False, "scope": False}}}
    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    draft = packet_writer.assemble(compose_reply(summary="Built programs for Initech.", summary_from=["L001"]),
                                   data, docs, [])
    hard, _flags = packet_writer.code_findings(draft, data, docs, None)
    assert any("'Initech'" in h and "client rule" in h for h in hard)
    assert any("has 1 bullets" in h for h in hard)


async def test_an_uncited_letter_paragraph_and_a_universal_word_are_flags_for_the_facts_read_not_refusals():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    letter = {"paragraphs": [{"text": "Dear team,", "from": []},
                             {"text": "Every client I served came back for more work, and the board relied on it.",
                              "from": ["L001"]},
                             {"text": "I would bring the same calm to your programs and your board meetings.",
                              "from": []}]}
    draft = packet_writer.assemble(compose_reply(letter=letter), LIBRARY, docs, [])
    hard, flags = packet_writer.code_findings(draft, LIBRARY, docs, None)
    assert not any("cites no master line" in h for h in hard)
    assert any("paragraph 2 says 'every'" in f for f in flags)
    assert any("paragraph 3" in f and "cites no master line" in f for f in flags)


async def test_a_failed_gate_gets_one_fix_and_a_check_still_failing_goes_to_the_arbitrator(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    failing = {"claims": [], "failures": [{"doc": "resume", "check": "trace", "line": "Builds programs",
                                           "reason": "says more than the master"}], "dismissed": []}
    fixed = {"resume": {"summary": "Builds programs that people use."},
             "letter": {"paragraphs": [{"text": "Dear hiring team,", "from": []},
                                       {"text": "I would like to help you run programs.", "from": ["b-risk"]}]}}
    ruling = {"rulings": [{"id": "F1", "real": True, "status": "open", "why": "wider", "fix": "narrow it"},
                          {"id": "F2", "real": False, "status": "cleared", "why": "rewording"}],
              "fix_list": [{"doc": "resume", "line": "Builds programs", "change": "Builds programs."}]}
    done = await write_packet(Facts_1=failing, Fix=fixed, Facts_2=failing, Arbitrate=ruling, Final_fix=fixed)
    assert done == ["Plan", "Compose", "Facts_1", "Fix", "Facts_2", "Arbitrate", "Final_fix"]
    packet = await _packet(packet_id)
    assert packet.status == "ready" and packet.resume["summary"] == "Builds programs that people use."
    gate = next(c for c in packet.checks if c["check"] == "The facts gate")
    assert "read 2 times" in gate["detail"] and "ruled 1 of 2 findings real" in gate["detail"]
    assert len(packet.brief["gates"]) == 2 and packet.brief["arbitrator"]["fix_list"]


async def test_a_fix_that_clears_the_gate_never_reaches_the_arbitrator(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    failing = {"claims": [], "failures": [{"doc": "letter", "check": "trace", "line": "I would", "reason": "x"}]}
    fixed = {"letter": {"paragraphs": [{"text": "Dear hiring team,", "from": []},
                                       {"text": "I would like to help you run programs.", "from": ["b-risk"]}]}}
    done = await write_packet(Facts_1=failing, Fix=fixed, Facts_2=FACTS_CLEAN)
    assert done == ["Plan", "Compose", "Facts_1", "Fix", "Facts_2"]
    assert (await _packet(packet_id)).status == "ready"


async def test_a_final_packet_with_a_failed_check_is_held_for_the_owner(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    banned = compose_reply(headline="Spearheaded programs")
    failing = {"claims": [], "failures": []}
    ruling = {"rulings": [{"id": "F1", "real": True, "status": "open"}], "fix_list": []}
    done = await write_packet(Compose=banned, Facts_1=failing, Fix={"resume": {}},
                              Facts_2=failing, Arbitrate=ruling)
    assert done[-1] == "Arbitrate"  # no fixes: filed as it is
    packet = await _packet(packet_id)
    assert packet.status == "held"
    assert any(c["check"] == "Nothing you ban appears" and not c["ok"] for c in packet.checks)


async def test_a_reply_that_is_not_json_is_a_failed_try_and_three_close_the_packet_as_failed(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    done = await run_seats({"Compose": "I could not do this."})
    assert done == ["Plan"] + ["Compose"] * seats.MAX_TRIES
    packet = await _packet(packet_id)
    assert packet.status == "failed"
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun).where(SeatRun.element == "Compose"))).all()
        assert len(runs) == seats.MAX_TRIES and all(r.ok is False for r in runs)


async def test_a_session_that_ends_without_answering_frees_its_seat_at_once(js):
    role_id = await packet_setup()
    await _start(role_id)
    async with db.session_factory()() as session:
        taken = (await seats.take(session, OWNER, "s-dead"))["seat"]
        await session.commit()
    async with db.session_factory()() as session:
        assert await seats.release(session, OWNER, "s-dead") == 1
        await session.commit()
    async with db.session_factory()() as session:
        again = (await seats.take(session, OWNER, "s-next"))["seat"]
        assert again is not None and again["id"] != taken["id"]


async def test_compose_waits_while_the_library_is_being_built_for_a_newer_master(js):
    role_id = await packet_setup()
    async with db.session_factory()() as session:
        docs = await profile_store.owner_documents(session, OWNER)
        resume = docs.resume.model_dump(mode="json")
        resume["roles"][0]["bullets"][1]["text"] = "Built and ran the practice knowledge base"
        await profile_store.save(session, OWNER, "resume", resume, by="test")  # starts a build
        await session.commit()
    await _start(role_id)
    async with db.session_factory()() as session:
        o = await _next_seat(session)
        assert o is not None and o.instance.process_key == "jobsearch_library_part"  # a library part, not compose
        assert await story_library.usable(session, OWNER) is None
        await library_built(session)
        await session.commit()
    async with db.session_factory()() as session:
        o = await _next_seat(session)
        assert o is not None and o.wait.element_id == "Plan"


async def _next_seat(session):
    """The seat the next session would be handed (its wait and its process), or None."""
    ids = await seats.free(session, OWNER)
    if not ids:
        return None
    wait = await session.get(ProcWait, ids[0])
    return SimpleNamespace(wait=wait, instance=await session.get(ProcInstance, wait.instance_id))


async def test_the_page_limit_is_the_owners_field_not_their_wording_and_code_cuts_to_it():
    from app.jobsearch.profile.documents import Documents

    docs = Documents.model_validate({"writing": {"limits": {"resume_pages_most": 2}, "resume_global": [
        {"id": "len", "says": "The resume must be at most three pages."}]}})
    assert packet_writer.resume_page_limit(docs) == 2
    assert packet_writer.resume_page_limit(Documents()) is None, "a sentence that names a number sets none"
    assert packet_writer.resume_page_limit(Documents.model_validate({"writing": {"resume_global": [
        {"id": "len", "says": "The resume must be at most two pages."}]}})) is None


async def test_progress_follows_the_step_the_packet_is_at(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    assert packets.progress(await _packet(packet_id))["step"] == "asked"
    await run_seats({"Compose": compose_reply()}, most=2)
    assert packets.progress(await _packet(packet_id))["label"] == "Its facts being checked"


async def test_code_keeps_each_role_within_the_owners_most_and_prints_only_terms_a_printed_line_carries():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    data["rules"]["roles"] = {"northwind-lead": {"min": None, "max": 1, "firm_first": False, "scope": False}}
    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    reply = compose_reply(roles=[{"role": "northwind-lead", "intro": "", "lines": ["L001", "L002"]}],
                          competencies=[{"area": "Work", "items": [
                              {"term": "Risk Working Groups", "backed_by": "L001"},
                              {"term": "Business Development", "backed_by": "L001"},
                              {"term": "Risk Opportunities", "backed_by": "L001"},
                              {"term": "Knowledge Base", "backed_by": "L002"}]}])
    draft = packet_writer.assemble(reply, data, docs, [])
    cut = packet_writer.settle(draft, data, docs)
    role = draft["resume"]["roles"][0]
    assert [b["lib"] for b in role["bullets"]] == ["L001"]  # the owner's most is one: the last goes
    terms = [x["term"] for c in draft["resume"]["competencies"] for x in c["items"]]
    # "Business Development" names a printed line that does not carry it, "Risk Opportunities" only half of it; L002
    # is no longer printed
    assert terms == ["Risk Working Groups"]
    assert any("Business Development" in c for c in cut) and any("Knowledge Base" in c for c in cut)


async def test_competencies_print_only_the_skills_the_library_lists_for_printed_lines():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    for ln in data["lines"]:
        if ln["id"] == "L001":
            ln["skills"] = ["Risk Management", "Governance & Compliance"]
        if ln["id"] == "L002":
            ln["skills"] = ["Knowledge Management"]
    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    reply = compose_reply(competencies=[{"area": "Work", "items": [
        {"term": "risk management", "backed_by": "L001"},
        {"term": "Governance and Compliance", "backed_by": "L001"},
        {"term": "Risk Working Group", "backed_by": "L001"},  # the line carries the words, but it is no listed skill
        {"term": "Knowledge Management", "backed_by": "L002"}]}])  # L002 does not print
    draft = packet_writer.assemble(reply, data, docs, [])
    cut = packet_writer.settle(draft, data, docs)
    terms = [x["term"] for c in draft["resume"]["competencies"] for x in c["items"]]
    assert terms == ["risk management", "Governance and Compliance"]
    assert any("Risk Working Group" in c for c in cut) and any("Knowledge Management" in c for c in cut)


def test_the_composer_reads_each_lines_claim_and_skills():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    data = copy.deepcopy(LIBRARY)
    data["lines"].append({"id": "L009", "kind": "bullet", "role": "northwind-lead", "entry": "b-risk", "claim": "x",
                          "skills": ["Risk Management"], "text": "Ran risk reviews for client engagements",
                          "from": ["b-risk"]})
    view = packet_writer.library_for_compose(data, Documents.model_validate({"resume": RESUME, "about": ABOUT}))
    lines = {ln["id"]: ln for ln in view["roles"][0]["lines"]}
    assert lines["L001"]["claim"] == lines["L009"]["claim"] == "risk"  # one entry: one claim, whatever the label
    assert lines["L009"]["skills"] == ["Risk Management"] and lines["L002"]["skills"] == []


def test_a_figure_the_master_gives_as_an_estimate_keeps_its_hedge():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    resume = copy.deepcopy(RESUME)
    resume["roles"][0]["bullets"][1]["text"] = ("Built the practice knowledge base; by my estimate it saved two hours "
                                                "a week")
    docs = Documents.model_validate({"resume": resume, "about": ABOUT})
    assert packet_writer.dropped_hedges("x", "Built the knowledge base, saving two hours a week", ["b-kb"], docs)
    assert not packet_writer.dropped_hedges("x", "Built the knowledge base, saving an estimated two hours a week",
                                            ["b-kb"], docs)
    assert not packet_writer.dropped_hedges("x", "Built the practice knowledge base", ["b-kb"], docs)


def test_a_reply_that_corrects_itself_is_read_from_its_last_object():
    text = ('```json\n{"entries": [1]}\n```\n\nWait, that cited an invented id. Corrected full reply below.\n\n'
            '```json\n{"entries": [1, 2, 3]}\n```')
    assert seats.parse_reply(text) == {"entries": [1, 2, 3]}
    # a last block that does not read leaves the one that does
    assert seats.parse_reply('```json\n{"a": 1}\n```\nand then ```json\n{"a": \n```') == {"a": 1}
    assert seats.parse_reply('Here it is: {"a": 2}') == {"a": 2}



# --- a stop of the app (docs/PRD.md 43.6): it ends the lanes' sessions with no word of the end ---------------------

LANE = "session-5"
T0 = datetime(2030, 1, 7, 9, 0, tzinfo=UTC)


async def _heard(state: str, sid: str | None = None, *, runner: str = LANE, owner: str = OWNER) -> None:
    """A heartbeat of a runner, as the app notes it."""
    async with db.session_factory()() as session:
        await roster.note_runner(session, owner, {"runner": runner, "state": state, "session_id": sid})
        await session.commit()


async def _take(sid: str, now: datetime = T0) -> dict | None:
    async with db.session_factory()() as session:
        taken = (await seats.take(session, OWNER, sid, now))["seat"]
        await session.commit()
        return taken


async def _the_app_starts() -> int:
    async with db.session_factory()() as session:
        noted = await seats.note_restart(session, OWNER)
        await session.commit()
        return noted


async def _run(run_id: str) -> SeatRun:
    async with db.session_factory()() as session:
        return await session.get(SeatRun, uuid.UUID(run_id))


async def test_a_seat_whose_session_a_stop_ended_is_free_when_its_runner_is_heard_again_and_no_try_is_counted(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-dead")
    taken = await _take("s-dead")
    # the app and the lanes are stopped (no word of the session's end) and started; the lane says it is up
    assert await _the_app_starts() == 1
    await _heard("idle")
    async with db.session_factory()() as session:
        assert len(await seats.free(session, OWNER, T0)) == 1
        assert await seats.running(session, OWNER, T0) == []
    again = await _take("s-next", T0 + timedelta(minutes=1))
    assert again is not None and again["id"] != taken["id"]
    cut = await _run(taken["id"])
    assert (cut.ended_at, cut.ok, cut.error) == (T0 + timedelta(minutes=1), None, seats.STOPPED)


async def test_the_apps_own_start_notes_the_open_seat_runs(js, caplog):
    """The step is in the start's own list (`startup.run_startup_fixups`): without it nothing notes a run, and the seat
    waits out its lease."""
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-dead")
    taken = await _take("s-dead")
    async with db.session_factory()() as session:
        await run_startup_fixups(session, OWNER)
        await session.commit()
    assert "seat runs a stop left open failed" not in caplog.text
    await _heard("idle")
    again = await _take("s-next", T0 + timedelta(minutes=1))
    assert again is not None and again["id"] != taken["id"]
    assert (await _run(taken["id"])).error == seats.STOPPED


async def test_a_session_that_lived_through_a_restart_of_the_app_alone_keeps_its_seat_and_answers_it(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-live")
    taken = await _take("s-live")
    assert await _the_app_starts() == 1
    await _heard("alive", "s-live")  # the lanes were never stopped: its runner still names it
    assert await _take("s-next", T0 + timedelta(minutes=1)) is None
    async with db.session_factory()() as session:
        reply = await seats.answer(session, OWNER, taken["id"], {"text": json.dumps(plan_reply())})
        await session.commit()
    assert reply == {"ok": True, "taken": True}


async def test_three_stops_in_a_row_at_one_seat_do_not_close_the_packet(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    for n in range(seats.MAX_TRIES):
        await _heard("started", f"s-{n}")
        assert await _take(f"s-{n}", T0 + timedelta(minutes=n)) is not None
        assert await _the_app_starts() == 1
        await _heard("idle")
    assert await _take("s-next", T0 + timedelta(minutes=seats.MAX_TRIES)) is not None
    assert (await _packet(packet_id)).status != "failed"
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun).where(SeatRun.element == "Plan"))).all()
    assert len(runs) == seats.MAX_TRIES + 1 and not any(r.ok is False for r in runs)


async def test_a_run_a_stop_left_open_past_its_lease_is_closed_as_cut_short_not_as_a_failed_try(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-dead")
    taken = await _take("s-dead")
    assert await _the_app_starts() == 1
    await _heard("idle")  # its lane is up again, and no session takes a seat until the lease is out
    later = T0 + seats.LEASE + timedelta(minutes=1)
    assert await _take("s-next", later) is not None
    cut = await _run(taken["id"])
    assert (cut.ended_at, cut.ok, cut.error) == (later, None, seats.STOPPED)


async def test_a_noted_run_whose_runner_still_names_its_session_past_its_lease_is_a_failed_try_and_counts(js):
    """The session lived through a restart of the app alone and then gave no answer: the stop did not end it, so the
    lease does, as a failed try like any other."""
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    step = seats.LEASE + timedelta(minutes=1)
    for n in range(seats.MAX_TRIES):
        await _heard("started", f"s-{n}", runner=f"session-{n}")
        assert await _take(f"s-{n}", T0 + n * step) is not None
        assert await _the_app_starts() == 1
        # the lanes were never stopped: its runner still names it, now and when the lease is out
        await _heard("alive", f"s-{n}", runner=f"session-{n}")
    assert await _take("s-next", T0 + seats.MAX_TRIES * step) is None
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun).where(SeatRun.element == "Plan"))).all()
    assert [(r.ok, r.error) for r in runs] == [(False, "no answer within the lease")] * seats.MAX_TRIES
    assert (await _packet(packet_id)).status == "failed"


async def test_the_start_leaves_a_run_that_ended_and_another_owners_runs_as_they_are(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-ended")
    taken = await _take("s-ended")
    async with db.session_factory()() as session:
        assert await seats.release(session, OWNER, "s-ended", T0) == 1
        mine = await session.get(SeatRun, uuid.UUID(taken["id"]))
        theirs = SeatRun(owner="someone-else", wait_id=uuid.uuid4(), instance_id=uuid.uuid4(),
                         process_key=mine.process_key, element=mine.element, model=mine.model, session_id="s-theirs",
                         started_at=T0)
        session.add(theirs)
        await session.commit()
        theirs_id = str(theirs.id)
    await _heard("started", "s-theirs", owner="someone-else")
    assert await _the_app_starts() == 0
    await _heard("idle")
    await _heard("idle", owner="someone-else")
    assert await _take("s-next", T0 + timedelta(minutes=1)) is not None
    ended = await _run(taken["id"])
    assert (ended.ended_at, ended.ok, ended.error) == (T0, False, "the session ended without an answer")
    assert (await _run(theirs_id)).ended_at is None


async def _says(state: str, sid: str | None = None) -> None:
    """A heartbeat of the lane's runner, through the app's own door for it."""
    async with db.session_factory()() as session:
        await session_lifecycle.settle(session, OWNER, {"runner": LANE, "lane": "writer", "state": state,
                                                    "session_id": sid})
        await session.commit()


async def _the_app_starts_anew() -> int:
    """A start of the app in a new process: what the start before it noted is gone with that process."""
    seats._CUT.clear()
    return await _the_app_starts()


async def test_a_seat_a_stop_freed_stays_free_when_the_app_starts_again_before_any_seat_is_taken(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-dead")
    taken = await _take("s-dead")
    assert await _the_app_starts_anew() == 1
    await _says("idle")  # the lane is up again: the run is closed as cut short there and then, not at the next take
    cut = await _run(taken["id"])
    assert cut.ended_at is not None and (cut.ok, cut.error) == (None, seats.STOPPED)
    assert await _the_app_starts_anew() == 0  # the app alone starts again, and no session has taken a seat since
    async with db.session_factory()() as session:
        assert len(await seats.free(session, OWNER, T0 + timedelta(minutes=2))) == 1
        assert await seats.running(session, OWNER, T0 + timedelta(minutes=2)) == []
    assert await _take("s-next", T0 + seats.LEASE + timedelta(minutes=1)) is not None
    assert (await _run(taken["id"])).error == seats.STOPPED


async def test_three_stops_each_followed_by_a_second_start_with_no_seat_taken_do_not_close_the_packet(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    step = seats.LEASE + timedelta(minutes=1)
    for n in range(seats.MAX_TRIES):
        await _heard("started", f"s-{n}")
        assert await _take(f"s-{n}", T0 + n * step) is not None
        assert await _the_app_starts_anew() == 1
        await _says("idle")
        assert await _the_app_starts_anew() == 0
    assert await _take("s-next", T0 + seats.MAX_TRIES * step) is not None
    assert (await _packet(packet_id)).status != "failed"
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun).where(SeatRun.element == "Plan"))).all()
    assert len(runs) == seats.MAX_TRIES + 1 and not any(r.ok is False for r in runs)


async def test_a_run_a_stop_cut_is_closed_when_its_runner_is_heard_in_another_session(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "s-dead")
    taken = await _take("s-dead")
    assert await _the_app_starts_anew() == 1
    await _says("started", "writer-next")
    cut = await _run(taken["id"])
    assert cut.ended_at is not None and (cut.ok, cut.error) == (None, seats.STOPPED)


async def test_a_session_that_lived_through_a_restart_and_ends_without_an_answer_is_still_a_failed_try(js):
    role_id = await packet_setup()
    await _start(role_id)
    await _heard("started", "writer-live")
    taken = await _take("writer-live")
    assert await _the_app_starts_anew() == 1
    await _says("alive", "writer-live")
    assert (await _run(taken["id"])).ended_at is None
    await _says("ended", "writer-live")
    ended = await _run(taken["id"])
    assert (ended.ok, ended.error) == (False, "the session ended without an answer")


def test_the_fix_seats_answer_on_sonnet_and_the_composer_and_arbitrator_stay_on_opus():
    pw = packet_writer
    elements = (pw.COMPOSE, pw.FIX, pw.FINAL_FIX, pw.ARBITRATE)
    models = {e: agent_models.BY_KEY[agent_models.seat_key(pw.process.PACKET, e)].model for e in elements}
    assert models == {pw.COMPOSE: agent_models.OPUS, pw.FIX: agent_models.SONNET, pw.FINAL_FIX: agent_models.SONNET,
                      pw.ARBITRATE: agent_models.OPUS}


async def _another_role(slug: str) -> uuid.UUID:
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug=slug, company=f"Co {slug}", title="Programs Lead", fit=5, origin="scout",
                           match_key=f"{slug}|programs lead", status="second_impression", found=T0.date(),
                           url=f"https://jobs.example.test/{slug}", description=f"Posting of {slug}. " * 4,
                           analysis=copy.deepcopy(RESEARCH))
        session.add(role)
        await session.commit()
        return role.id


async def test_the_composers_stable_part_is_the_same_for_every_packet_of_one_owner_and_the_role_is_the_prompt(js):
    first = await packet_setup()
    second = await _another_role("initech")
    await _start(first)
    await _start(second)
    async with db.session_factory()() as session:
        one = (await seats.take(session, OWNER, "s-1"))["seat"]
        two = (await seats.take(session, OWNER, "s-2"))["seat"]
        await session.commit()
    assert one["system"] == two["system"], "byte for byte, so Claude's cache serves the second from the first"
    assert one["prompt"] != two["prompt"]
    assert "Posting of initech." in one["prompt"] + two["prompt"]
    assert "Posting of initech." not in one["system"]
    assert "THE OWNER'S RULES" in one["prompt"], "the rules differ by the role's target, so they are the role's part"


async def test_launch_packets_asked_together_start_their_compose_seats_one_after_the_first_by_the_stagger(js):
    ids = [await packet_setup(), await _another_role("initech"), await _another_role("hooli")]
    async with db.session_factory()() as session:
        for role_id in ids:
            packets.mark_launched(await packets.start(session, OWNER, role_id))
        await session.commit()
    async with db.session_factory()() as session:
        assert len(await seats.free(session, OWNER, T0)) == 1, "only the first compose is free at once"
        first = (await seats.take(session, OWNER, "s-1", T0))["seat"]
        await session.commit()
    assert first is not None
    for later in (timedelta(seconds=1), seats.LAUNCH_STAGGER - timedelta(seconds=1)):
        async with db.session_factory()() as session:
            assert (await seats.take(session, OWNER, "s-2", T0 + later))["seat"] is None, "the others wait"
            await session.rollback()
    async with db.session_factory()() as session:
        assert len(await seats.free(session, OWNER, T0 + seats.LAUNCH_STAGGER)) == 2
        second = (await seats.take(session, OWNER, "s-2", T0 + seats.LAUNCH_STAGGER))["seat"]
        third = (await seats.take(session, OWNER, "s-3", T0 + seats.LAUNCH_STAGGER))["seat"]
        await session.commit()
    assert second is not None and third is not None
    assert first["system"] == second["system"] == third["system"]


async def test_a_packet_the_owner_asked_for_is_not_held_by_the_launch_stagger(js):
    ids = [await packet_setup(), await _another_role("initech")]
    async with db.session_factory()() as session:
        for role_id in ids:
            await packets.start(session, OWNER, role_id)
        await session.commit()
    async with db.session_factory()() as session:
        assert len(await seats.free(session, OWNER, T0)) == 2

def test_without_employer_keeps_a_stop_word_first_word():
    """The employer-name rule is the library's (`employer_names`): a first word like "The" is no name, so the master's
    own words are not cut where they begin with it."""
    assert packet_writer.without_employer("The risk practice ran on time", "The Acme Group") == (
        "The risk practice ran on time")
    assert packet_writer.without_employer("Ran the risk practice at Acme Group", "The Acme Group") == (
        "Ran the risk practice at Acme Group")


# --- filing and the post-compose steps keep the owner's rules (hunt-b, PRD path 43) ----------------------------------


async def _ready_packet_with_protected(name: str = "Initech") -> tuple[uuid.UUID, str]:
    """A filed packet whose library now keeps `name` out of writing; returns the role's id and the packet's id."""
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    await write_packet()
    async with db.session_factory()() as session:
        row = await story_library.newest(session, OWNER)
        row.data = {**row.data, "rules": {**row.data["rules"], "protected": [name]}}
        await session.commit()
    return role_id, packet_id


async def _name_in_summary(packet_id: str, name: str) -> None:
    async with db.session_factory()() as session:
        packet = await session.get(Packet, uuid.UUID(packet_id))
        brief = json.loads(json.dumps(packet.brief))
        brief["draft"]["resume"]["summary"] = f"Built programs for {name}."
        packet.brief = brief
        await session.commit()


async def _file(packet_id: str) -> list[dict]:
    async with db.session_factory()() as session:
        await packet_writer.action_file(session, None, {"owner": OWNER, "packet": packet_id})
        await session.commit()
    return (await _packet(packet_id)).checks


async def test_filing_reruns_the_owners_code_rules_so_a_protected_name_a_fix_missed_holds_the_packet(js):
    _role_id, packet_id = await _ready_packet_with_protected()
    await _name_in_summary(packet_id, "Initech")
    checks = await _file(packet_id)
    row = next(c for c in checks if c["check"] == "Owner's code rules")
    assert row["blocking"] and not row["ok"] and "Initech" in row["detail"]
    assert packets.failures(checks)


async def test_filing_adds_no_failed_code_rules_row_to_a_clean_draft(js):
    _role_id, packet_id = await _ready_packet_with_protected()
    checks = await _file(packet_id)
    assert not any(c["check"] == "Owner's code rules" and not c["ok"] for c in checks)
    assert not packets.failures(checks)


async def test_the_post_compose_steps_keep_the_owners_rules_while_a_library_build_is_running(js, monkeypatch):
    _role_id, packet_id = await _ready_packet_with_protected()
    await _name_in_summary(packet_id, "Initech")

    async def building(session, owner):
        return None

    monkeypatch.setattr(story_library, "usable", building)
    async with db.session_factory()() as session:
        await packet_writer.action_checks(session, None, {"owner": OWNER, "packet": packet_id})
        await session.commit()
    gate = (await _packet(packet_id)).brief["gates"][-1]
    assert any("'Initech'" in h for h in gate["code_hard"])
    checks = await _file(packet_id)
    assert any(c["check"] == "Owner's code rules" and not c["ok"] for c in checks)


async def test_a_post_compose_step_with_no_library_at_all_holds_instead_of_checking_against_nothing(js):
    from sqlalchemy import delete

    from app.jobsearch.models import StoryLibrary

    role_id = await packet_setup()
    packet_id = await _start(role_id)
    await write_packet()
    async with db.session_factory()() as session:
        await session.execute(delete(StoryLibrary))
        await session.commit()
    async with db.session_factory()() as session:
        with pytest.raises(seats.SeatError):
            await packet_writer.action_checks(session, None, {"owner": OWNER, "packet": packet_id})
        with pytest.raises(seats.SeatError):
            await packet_writer.action_file(session, None, {"owner": OWNER, "packet": packet_id})


async def test_the_version_they_asked_to_change_is_never_a_failed_one(js):
    role_id = await packet_setup()
    async with db.session_factory()() as session:
        for version, status, headline in ((1, "replaced", "ONE"), (2, "ready", "TWO"), (3, "failed", ""),
                                          (4, "writing", "")):
            session.add(Packet(owner=OWNER, role_id=role_id, version=version, status=status,
                               feedback="change it" if version == 4 else "", brief={}, letter={}, comp={},
                               reasoning={}, checks=[], resume={"headline": headline, "roles": []}))
        await library_built(session)
        await session.commit()
    async with db.session_factory()() as session:
        packet = await session.scalar(select(Packet).where(Packet.role_id == role_id, Packet.version == 4))
        role = await session.get(Opportunity, role_id)
        library = await story_library.usable(session, OWNER)
        _stable, variable = await packet_writer._common(session, OWNER, packet, role, library)
    assert "TWO" in variable and "ONE" not in variable


async def test_a_resume_still_over_the_owners_page_limit_after_trimming_is_held(js, monkeypatch):
    monkeypatch.setattr(packet_writer, "resume_page_limit", lambda docs: 1)
    monkeypatch.setattr(packet_writer, "pages_of", lambda printed, docs: 3)
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    await write_packet()
    packet = await _packet(packet_id)
    row = next(c for c in packet.checks if c["check"] == "Resume within your page limit")
    assert row["blocking"] and not row["ok"] and packet.status == "held"


async def test_a_resume_within_the_page_limit_adds_no_failed_row(js, monkeypatch):
    monkeypatch.setattr(packet_writer, "resume_page_limit", lambda docs: 1)
    monkeypatch.setattr(packet_writer, "pages_of", lambda printed, docs: 1)
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    await write_packet()
    packet = await _packet(packet_id)
    assert packet.status == "ready"
    assert not any(c["check"] == "Resume within your page limit" and not c["ok"] for c in packet.checks)


def test_a_competency_backed_by_a_list_of_ids_is_read_not_a_crash():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    docs = Documents.model_validate({"resume": RESUME, "about": ABOUT})
    reply = compose_reply(competencies=[{"area": "X", "items": [{"term": "Risk", "backed_by": ["L001", "L003"]},
                                                                 {"term": "Other", "backed_by": ["L002", ["x"]]}]}])
    draft = packet_writer.assemble(reply, LIBRARY, docs, [])
    items = draft["resume"]["competencies"][0]["items"]
    assert set(items[0]["backed_by"]) == {"b-risk", "a-statewide"}
    assert items[1]["backed_by"] == ["b-kb"]


async def test_a_reply_with_a_role_key_that_is_not_a_string_is_a_counted_try_not_a_crash(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    bad = compose_reply(roles=[{"role": ["northwind-lead"], "intro": "", "lines": ["L001"]}])
    done = await run_seats({"Compose": bad})
    assert done == ["Plan"] + ["Compose"] * seats.MAX_TRIES
    assert (await _packet(packet_id)).status == "failed"


async def test_an_assembly_that_raises_a_type_error_is_a_reply_error(js, monkeypatch):
    role_id = await packet_setup()
    packet_id = await _start(role_id)

    def boom(*a, **k):
        raise TypeError("unhashable")

    monkeypatch.setattr(packet_writer, "assemble", boom)
    async with db.session_factory()() as session:
        instance = await session.get(ProcInstance, (await session.get(Packet, uuid.UUID(packet_id))).instance_id)
        with pytest.raises(seats.ReplyError):
            await packet_writer.answer_compose(session, OWNER, instance, compose_reply())


async def test_the_trim_runs_off_the_event_loop(js, monkeypatch):
    import asyncio

    seen = []
    real = asyncio.to_thread

    async def spy(func, /, *args, **kwargs):
        seen.append(func)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy)
    role_id = await packet_setup()
    await _start(role_id)
    await write_packet()
    assert packet_writer.trim in seen


def _fix_docs():
    from app.jobsearch.profile.documents import Documents
    from tests.builders import ABOUT, RESUME

    return Documents.model_validate({"resume": RESUME, "about": ABOUT})


def _a_draft() -> dict:
    return packet_writer.assemble(compose_reply(), LIBRARY, _fix_docs(), [])


def test_a_fix_reply_with_malformed_parts_keeps_what_is_readable_and_never_crashes_later():
    docs = _fix_docs()
    draft = _a_draft()
    reply = {"resume": {"achievements": ["L003", {"id": "L003"}, {"text": "Led a statewide program", "from": "a-x"}],
                        "summary_from": "b-risk", "headline": ["Programs", "Leader"], "summary": 7}}
    fixed = packet_writer._fixed_draft(draft, reply, docs)
    res = fixed["resume"]
    assert res["achievements"] == [{"text": "Led a statewide program", "from": ["a-x"]}]
    assert res["summary_from"] == ["b-risk"]
    assert res["headline"] == draft["resume"]["headline"] and res["summary"] == draft["resume"]["summary"]
    assert packet_writer.cut_of(fixed).achievements[0].text == "Led a statewide program"
    packet_writer.settle(fixed, LIBRARY, docs)


def test_a_fix_reply_with_nothing_readable_is_a_reply_error_at_once():
    reply = {"resume": {"achievements": ["L003"], "headline": ["x"], "summary_from": {"a": 1}}}
    with pytest.raises(seats.ReplyError):
        packet_writer._fixed_draft(_a_draft(), reply, _fix_docs())
    with pytest.raises(seats.ReplyError):
        packet_writer._fixed_draft(_a_draft(), {"resume": {"roles": [{"role": ["x"]}]}}, _fix_docs())


# --- the plan seat (arm P3; PRD path 43) ------------------------------------------------------------------------------


async def _seat_texts(role_id) -> dict:
    """The system and prompt text each seat of one packet is handed, by element, with a clean reply for each."""
    texts: dict = {}

    def keep(element, reply):
        def take(text):
            texts[element] = text
            return reply
        return take

    await _start(role_id)
    await run_seats({"Plan": keep("Plan", plan_reply()), "Compose": keep("Compose", compose_reply()),
                     "Facts_1": keep("Facts_1", FACTS_CLEAN)})
    return texts


async def test_a_packet_runs_gather_plan_compose_and_the_plan_seat_is_registered_like_compose(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    done = await write_packet()
    assert done == ["Plan", "Compose", "Facts_1"]
    path = await _path(packet_id)
    assert path.index("Gather") < path.index("Plan") < path.index("Compose") < path.index("Check_1")
    plan, compose = (seats.SEATS[(seats.process.PACKET, e)] for e in ("Plan", "Compose"))
    assert plan.ready is compose.ready and plan.owners is compose.owners and plan.launched is compose.launched
    assert plan.staggered and compose.staggered
    assert (await _packet(packet_id)).status == "ready"


async def test_the_plans_stable_text_is_byte_identical_to_composes_and_its_variable_text_equals_composes(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    async with db.session_factory()() as session:
        packet = await _packet_row(session, packet_id)
        instance = await session.get(ProcInstance, packet.instance_id)
        planned = await packet_writer.build_plan(session, OWNER, instance)
        composed = await packet_writer.build_compose(session, OWNER, instance)
    assert planned[0] == composed[0], "so Claude's cache, written by the plan turn, serves compose"
    assert planned[1] == composed[1] and "THE PLAN" not in planned[1]


async def test_compose_adds_the_plan_to_its_variable_part_only_and_its_stable_part_is_unchanged(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    async with db.session_factory()() as session:
        packet = await _packet_row(session, packet_id)
        instance = await session.get(ProcInstance, packet.instance_id)
        before = await packet_writer.build_compose(session, OWNER, instance)
        instance.data = {**(instance.data or {}), "planned": plan_reply(key_duty="Keep the clinics' schedule running.")}
        after = await packet_writer.build_compose(session, OWNER, instance)
    assert after[0] == before[0]
    assert "THE PLAN" not in before[1]
    assert after[1].startswith(before[1]) and "THE PLAN (" in after[1]
    assert "Keep the clinics' schedule running." in after[1]


async def test_the_facts_fix_and_arbitrator_seats_never_carry_the_plan(js):
    role_id = await packet_setup()
    texts = await _seat_texts(role_id)
    assert "THE PLAN" in texts["Compose"] and "THE PLAN" not in texts["Plan"]
    assert "THE PLAN" not in texts["Facts_1"]
    packet_id = await _start(await packet_setup_again())
    async with db.session_factory()() as session:
        packet = await _packet_row(session, packet_id)
        instance = await session.get(ProcInstance, packet.instance_id)
        instance.data = {**(instance.data or {}), "planned": plan_reply(key_duty="THE-PLAN-MARKER")}
        for build in (packet_writer.build_facts, packet_writer.build_fix, packet_writer.build_arbitrate):
            assert "THE-PLAN-MARKER" not in "".join(await build(session, OWNER, instance))


async def packet_setup_again():
    return await _another_role("hooli")


async def _packet_row(session, packet_id):
    return await session.get(Packet, uuid.UUID(packet_id))


async def test_a_plan_answer_is_kept_as_the_instances_planned_data(js):
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    await run_seats({"Plan": plan_reply(key_duty="Run the intake desk.")}, most=1)
    async with db.session_factory()() as session:
        packet = await _packet_row(session, packet_id)
        instance = await session.get(ProcInstance, packet.instance_id)
    assert instance.data["planned"]["key_duty"] == "Run the intake desk."
    assert instance.data["planned"]["paragraphs"][0]["block"] == "risk-a"


@pytest.mark.parametrize("missing", ["key_duty", "claim", "paragraphs"])
async def test_a_plan_reply_without_its_key_duty_claim_or_paragraphs_is_a_failed_try(js, missing):
    role_id = await packet_setup()
    await _start(role_id)
    bad = {k: v for k, v in plan_reply().items() if k != missing}
    done = await run_seats({"Plan": bad})
    assert done == ["Plan"] * seats.MAX_TRIES
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(SeatRun).where(SeatRun.element == "Plan"))).all()
    assert [r.ok for r in runs] == [False] * seats.MAX_TRIES


async def test_the_planner_file_renders_the_owners_block_counts_and_both_planner_files_are_the_writers(js):
    from app.jobsearch.work.session_kinds import AGENT_KINDS, WRITER

    role_id = await packet_setup()
    texts = await _seat_texts(role_id)
    plan = texts["Plan"]
    assert "You plan a cover letter before it is written" in plan
    assert "{{" not in plan, "both placeholders are rendered"
    names = set(next(a for a in AGENT_KINDS if a.key == WRITER).files)
    assert {("instructions", "jobsearch.planner"), ("templates", "jobsearch.plan")} <= names


# --- the employer's stated mission and values (docs/PRD.md 43.10) -------------------------------------------------

STATED = {"mission": "Make clinics run on time.", "values": [{"name": "Own the outcome", "definition": "We finish."}]}
STATED_HEAD = "THE EMPLOYER'S STATED MISSION AND VALUES"


async def _composed_for(values, employer: bool = True) -> str:
    """The composer's variable text for a role whose employer holds `values` (no employer when `employer` is false)."""
    from app.jobsearch.models import Employer
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    async with db.session_factory()() as session:
        if employer:
            held = Employer(owner=OWNER, key="globex", name="Globex", aliases=[], offices=[], sectors=[], events=[],
                            sources={}, owner_fields=[], values=values)
            session.add(held)
            await session.flush()
            (await session.get(Opportunity, role_id)).employer_id = held.id
        packet = await _packet_row(session, packet_id)
        instance = await session.get(ProcInstance, packet.instance_id)
        return (await packet_writer.build_compose(session, OWNER, instance))[1]


async def test_the_composer_is_given_the_employers_stated_mission_and_values_when_research_found_them(js):
    text = await _composed_for(STATED)
    assert STATED_HEAD in text and "Make clinics run on time." in text and "Own the outcome" in text


@pytest.mark.parametrize("values", [None, {}, {"values": []}])
async def test_a_blank_mission_and_values_add_no_section_so_the_letter_is_written_as_before(js, values):
    assert STATED_HEAD not in await _composed_for(values)


async def test_a_role_with_no_employer_record_adds_no_stated_values_section(js):
    assert STATED_HEAD not in await _composed_for(None, employer=False)


@pytest.mark.parametrize("values,present", [(STATED, True), (None, False)])
async def test_the_facts_fix_and_arbitrate_seats_carry_the_stated_values_section_only_when_held(js, values, present):
    from app.jobsearch.models import Employer
    role_id = await packet_setup()
    packet_id = await _start(role_id)
    async with db.session_factory()() as session:
        held = Employer(owner=OWNER, key="globex", name="Globex", aliases=[], offices=[], sectors=[], events=[],
                        sources={}, owner_fields=[], values=values)
        session.add(held)
        await session.flush()
        (await session.get(Opportunity, role_id)).employer_id = held.id
        instance = await session.get(ProcInstance, (await _packet_row(session, packet_id)).instance_id)
        for build in (packet_writer.build_facts, packet_writer.build_fix, packet_writer.build_arbitrate):
            assert (STATED_HEAD in (await build(session, OWNER, instance))[1]) is present, build.__name__
