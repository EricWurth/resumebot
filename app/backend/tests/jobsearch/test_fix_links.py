"""`employers.fix_links` (2.54.4, docs/PRD.md 50.5): the owner's clean-up of employer links and sites. Everything is
made up; no network."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer
from app.jobsearch.owner_actions import runner
from app.settings import settings
from app.sites.models import Site
from tests.support import OWNER

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def acts_for_the_tester(monkeypatch):
    monkeypatch.setattr(settings, "owner", OWNER)


async def _world() -> dict[str, str]:
    async with db.session_factory()() as session:
        a = await employers.make(session, OWNER, "Fabrikam")
        b = await employers.make(session, OWNER, "Initech")
        c = await employers.make(session, OWNER, "Hooli")
        a.careers_url = "https://wiki.example.test/Fabrikam"
        a.ats, a.board_url, a.board = "sysone", "https://boards.example.test/other", {"token": "other"}
        a.fetch_ok = True
        b.careers_url = "https://careers.initech.example.test/jobs"
        b.owner_fields = ["careers_url"]
        site = Site(owner=OWNER, url="https://careers.example.test/jobs", kind="employer", read_by="app",
                    created_at=datetime(2026, 12, 5, tzinfo=UTC), on=True)
        session.add(site)
        await session.flush()
        ids = {"a": str(a.id), "b": str(b.id), "c": str(c.id), "site": str(site.id)}
        await session.commit()
    return ids


async def _get(name: str) -> Employer:
    async with db.session_factory()() as session:
        return await employers.find(session, OWNER, name)


async def _do(edits: list[dict], dry: bool = False) -> dict:
    return await runner.do(OWNER, "employers.fix_links", {"edits": edits}, dry)


async def test_a_dry_run_reports_current_and_new_and_changes_nothing(js):
    await _world()
    answer = await _do([{"op": "clear", "employer": "Fabrikam", "clear_careers_url": True, "clear_board": True,
                         "why": "a wiki page"}], dry=True)
    plan = answer["result"]["edits"][0]
    assert plan["now"]["careers_url"] == "https://wiki.example.test/Fabrikam" and plan["to"]["careers_url"] is None
    assert plan["now"]["ats"] == "sysone" and plan["changes"] is True
    fab = await _get("Fabrikam")
    assert fab.careers_url and fab.ats == "sysone" and fab.board_url


async def test_a_missing_target_refuses_the_call_and_changes_nothing(js):
    await _world()
    got = await _do([{"op": "clear", "employer": "Fabrikam", "clear_board": True, "why": "x"},
                     {"op": "rename", "employer": "No Such Co", "to": "Other", "why": "x"}])
    assert got["ok"] is False and "No Such Co" in got["reason"]
    assert (await _get("Fabrikam")).ats == "sysone"


async def test_a_real_run_clears_sets_renames_merges_and_switches_a_site(js):
    ids = await _world()
    answer = await _do([
        {"op": "clear", "employer": "Fabrikam", "clear_careers_url": True, "clear_board": True, "why": "wrong page"},
        {"op": "set", "employer": "Hooli", "careers_url": "https://careers.hooli.example.test/jobs",
         "ats": "systwo", "board_url": "https://jobs.example.test/hooli", "board": {"slug": "hooli"}, "why": "its own"},
        {"op": "rename", "employer": "Initech", "to": "Initech Corp", "why": "the legal name"},
        {"op": "merge", "employer": "Hooli", "to": "Initech Corp", "why": "the same company"},
        {"op": "site", "site": ids["site"], "on": False, "why": "a broker's page"},
    ])
    assert answer["ok"] is True
    fab = await _get("Fabrikam")
    assert fab.careers_url is None and fab.ats is None and fab.board_url is None and fab.board == {}
    assert fab.fetch_ok is None and "owner's clean-up: wrong page" in fab.sources["board"]["source"]
    assert "careers_url" not in (fab.owner_fields or []), "a clean-up is not a hand edit"
    assert await _get("Hooli") is not None  # found by its name on the renamed, merged record (an alias)
    kept = await _get("Initech Corp")
    assert kept is not None and kept.ats == "systwo" and kept.board_url == "https://jobs.example.test/hooli"
    async with db.session_factory()() as session:
        assert (await session.scalars(
            select(Employer).where(Employer.owner == OWNER, Employer.name == "Hooli"))).first() is None
        site = await session.get(Site, uuid.UUID(ids["site"]))
        assert site.on is False and "a broker's page" in site.off_note
    assert (await _do([{"op": "site", "site": ids["site"], "on": True, "why": "back"}]))["ok"] is True
    async with db.session_factory()() as session:
        assert (await session.get(Site, uuid.UUID(ids["site"]))).on is True


async def test_an_owner_set_fact_is_left_unless_owner_ok(js):
    await _world()
    edit = {"op": "clear", "employer": "Initech", "clear_careers_url": True, "why": "x"}
    answer = await _do([edit])
    assert (await _get("Initech")).careers_url == "https://careers.initech.example.test/jobs"
    assert answer["result"]["left_alone"] == 1
    await _do([{**edit, "owner_ok": True}])
    assert (await _get("Initech")).careers_url is None


async def test_a_merge_leaves_the_regate_and_rescore_to_the_engine_after_the_commit(js, monkeypatch):
    from app.jobsearch.research import employer as employer_research
    from app.jobsearch.work import engine_calls

    ids = await _world()
    worked_out: list = []
    asked: list = []

    async def in_the_turn(*args, **kwargs):
        worked_out.append(args)

    async def ask_apart(session, owner, name, args):
        asked.append((name, args))

    monkeypatch.setattr(employer_research, "after_a_change", in_the_turn)
    monkeypatch.setattr(engine_calls, "ask_apart", ask_apart)
    answer = await _do([{"op": "merge", "employer": "Hooli", "to": "Initech", "why": "the same company"}])
    assert answer["ok"] is True
    assert worked_out == [], "the gates and scores are not worked out inside the turn that merged"
    assert [name for name, _ in asked] == ["employer.refresh"]
    assert asked[0][1]["employer_ids"] == [ids["b"]] and "merged" in asked[0][1]["cause"]
    asked.clear()
    assert (await _do([{"op": "merge", "employer": "Initech", "to": "Fabrikam", "why": "x"}], dry=True))["ok"] is True
    assert asked == [], "a dry run asks for nothing"


async def test_each_merge_is_saved_in_a_turn_of_its_own_and_the_plans_are_read_off_turn(js, monkeypatch):
    """The owner, 2026-12-05/06: a batch of merges held the write turn for the call's whole 120 s. The plans are read
    on a reader (no turn), and each merge is committed before the next begins (PRD 50.5, 24.18a)."""
    from app.jobsearch.employers import records
    from app.jobsearch.owner_actions import fix_links as module

    async with db.session_factory()() as session:
        keep = await employers.make(session, OWNER, "Fabrikam")
        for name in ("Initech", "Hooli", "Umbrella"):
            await employers.make(session, OWNER, name)
        await session.commit()
        keep_id = keep.id
    plan_sessions: list = []
    seen_before_each: list[int] = []
    writer_sessions: list = []
    real_plan, real_merge = module._plan, records.merge

    async def plan(ctx, edit):
        plan_sessions.append(ctx.session)
        return await real_plan(ctx, edit)

    async def merge(session, *args, **kwargs):
        writer_sessions.append(session)
        async with db.read_session_factory()() as reader:  # what another program sees at this moment
            seen_before_each.append(len((await reader.scalars(select(Employer).where(Employer.owner == OWNER))).all()))
        return await real_merge(session, *args, **kwargs)

    monkeypatch.setattr(module, "_plan", plan)
    monkeypatch.setattr(records, "merge", merge)
    answer = await _do([{"op": "merge", "employer": name, "to": str(keep_id), "why": "the same company"}
                        for name in ("Initech", "Hooli", "Umbrella")])
    assert answer["ok"] is True
    assert seen_before_each == [4, 3, 2], "a merge is committed before the next one begins"
    assert len(plan_sessions) == 3 and all(s is not writer_sessions[0] for s in plan_sessions), "plans read apart"


async def test_a_batch_that_fails_midway_still_asks_the_refresh_of_the_merges_it_committed(js, monkeypatch):
    """The owner, 2026-12-06: each merge commits in its own turn, so a later edit that raises leaves the first merge
    kept; its re-gate and rescore ask must not be lost with the unreturned outcome (PRD 50.5, 24.18a)."""
    from app.jobsearch.owner_actions import fix_links as module
    from app.jobsearch.work import engine_calls

    ids = await _world()
    asked: list = []

    async def ask_apart(session, owner, name, args):
        asked.append((name, args))

    real_apply = module._apply
    calls = 0

    async def apply(ctx, edit, plan):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("the second edit fails")
        return await real_apply(ctx, edit, plan)

    monkeypatch.setattr(engine_calls, "ask_apart", ask_apart)
    monkeypatch.setattr(module, "_apply", apply)
    await _do([{"op": "merge", "employer": "Hooli", "to": "Initech", "why": "the same company"},
               {"op": "rename", "employer": "Fabrikam", "to": "Contoso", "why": "x"}])
    assert (await _get("Hooli")) is None or (await _get("Hooli")).name == "Initech"
    assert [name for name, _ in asked] == ["employer.refresh"]
    assert asked[0][1]["employer_ids"] == [ids["b"]]


async def test_the_plan_refuses_an_edit_on_an_employer_an_earlier_merge_removes(js):
    await _world()
    got = await _do([{"op": "merge", "employer": "Hooli", "to": "Initech", "why": "the same company"},
                     {"op": "set", "employer": "Hooli", "careers_url": "https://careers.hooli.example.test/jobs",
                      "why": "its own"}], dry=True)
    assert "Hooli" in got["result"]["would_be_refused"] and got["result"]["changed"] is False
    got = await _do([{"op": "merge", "employer": "Hooli", "to": "Initech", "why": "the same company"},
                     {"op": "set", "employer": "Hooli", "careers_url": "https://careers.hooli.example.test/jobs",
                      "why": "its own"}])
    assert got["ok"] is False
    assert await _get("Hooli") is not None
    async with db.session_factory()() as session:
        assert (await session.scalars(
            select(Employer).where(Employer.owner == OWNER, Employer.name == "Hooli"))).first() is not None


async def test_the_plan_refuses_two_renames_to_one_name(js):
    await _world()
    got = await _do([{"op": "rename", "employer": "Fabrikam", "to": "Acme", "why": "x"},
                     {"op": "rename", "employer": "Hooli", "to": "Acme", "why": "x"}], dry=True)
    assert "Acme" in got["result"]["would_be_refused"] and got["result"]["changed"] is False
    got = await _do([{"op": "rename", "employer": "Fabrikam", "to": "Acme", "why": "x"},
                     {"op": "rename", "employer": "Hooli", "to": "Acme", "why": "x"}])
    assert got["ok"] is False
    assert (await _get("Fabrikam")).name == "Fabrikam"
