"""The site loop's night lines (2.48.0): a skill's retirement (host, version, reason code, the fault's class, and the
pass's summary, a WARNING at five or more), a project's start (reason and the cap in force), a round's cost (charged or
free, and its cause), `skill.try` told for a host's first three successes in an hour, `task.escalate`, and a reader
switch (reason cut, no URL). A line holds a host, a code or a count: never an address with a path or a query. Fakes
only: made-up sites and rows, no network."""

import logging
import re
from types import SimpleNamespace

import httpx
import pytest

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.work import heartbeat
from app.sites import autostart, plan_check, records, skills, tools, where
from tests.sites.test_broken_skills import _site, _watched
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = "app.night.hb"


@pytest.fixture
def boards(monkeypatch):
    """A job system whose reader is a stand-in, so the sites made here hold a skill and no read goes out."""
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: object()})
    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))


@pytest.fixture(autouse=True)
def quiet(caplog):
    caplog.set_level(logging.INFO)
    heartbeat.forget()
    records._try_said.clear()
    yield
    heartbeat.forget()
    records._try_said.clear()


def lines(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records
            if r.name == NIGHT and (r.getMessage() == event or r.getMessage().startswith(event + " "))]


def field(text: str, name: str) -> str:
    found = re.search(rf"(?:^| ){name}=(\"[^\"]*\"|\S+)", text)
    assert found, f"{name} is not in {text}"
    return found.group(1).strip('"')


async def test_a_retirement_says_the_host_the_version_the_reason_and_the_faults_class(js, boards, caplog):
    async with db.session_factory()() as session:
        world = await _watched(session, "Bravo")
        fault = {"employer_id": str(world["Bravo"].id), "employer": "Bravo", "kind": "shape", "exc": "AdapterError"}
        assert await where.retire_broken(session, OWNER, [fault]) == ["Bravo"]
    [one] = lines(caplog, "skill.retire")
    text = one.getMessage()
    assert field(text, "host") == "bravo.example.test" and field(text, "version") == "1"
    assert field(text, "reason") == "broke" and field(text, "cause") == "AdapterError"
    assert "http" not in text and "/jobs" not in text


async def test_a_pass_that_retires_five_or_more_is_a_warning_and_fewer_is_not(js, boards, monkeypatch, caplog):
    async def none_spared(session, owner, breaking):
        return set()

    monkeypatch.setattr(where, "_whole_systems", none_spared)
    names = ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf")
    async with db.session_factory()() as session:
        world = await _watched(session, *names)
        faults = [{"employer_id": str(world[n].id), "employer": n, "kind": "empty"} for n in names]
        await where.retire_broken(session, OWNER, faults[:2])
        await where.retire_broken(session, OWNER, faults[2:])
    small, big = lines(caplog, "skill.retire_pass")
    assert small.levelno == logging.INFO and field(small.getMessage(), "retired") == "2"
    assert big.levelno == logging.WARNING and field(big.getMessage(), "retired") == "5"


async def test_the_pass_summary_reports_what_the_guard_spared_and_the_own_connection_pauses_seen(js, boards, caplog):
    async with db.session_factory()() as session:
        world = await _watched(session, "Alpha", "Bravo")  # both of the one job system: the guard spares the pair
        faults = [{"employer_id": str(e.id), "employer": e.name, "kind": "shape"} for e in world.values()]
        faults.append({"employer": "Charlie", "kind": "network", "why": "no read", "exc": "OwnConnectionDown"})
        assert await where.retire_broken(session, OWNER, faults) == []
    [summary] = lines(caplog, "skill.retire_pass")
    text = summary.getMessage()
    assert field(text, "spared") == "2" and field(text, "retired") == "0"
    assert field(text, "own_connection") == "1" and field(text, "faults") == "3"


async def test_a_project_start_says_why_and_the_cap_in_force(js, boards, caplog):
    async with db.session_factory()() as session:
        world = await _watched(session, "Alpha")
        site = await _site(session, world["Alpha"])
        await skills.retire_skill(session, await skills.current_skill(session, site.id), reason="broke")
        made = await autostart.ensure_projects(session, OWNER, limit=3, by_switch=True)
        assert len(made) == 1
    [one] = lines(caplog, "project.start")
    text = one.getMessage()
    assert field(text, "reason") == "broke" and field(text, "host") == "alpha.example.test"
    assert int(field(text, "cap")) >= 1 and field(text, "limit") == "3"


@pytest.mark.parametrize(("down", "cause", "cost"), [(True, "site_down", "free"), (False, "no_postings", "charged")])
async def test_the_round_line_says_charged_or_free_and_the_cause(monkeypatch, caplog, down, cause, cost):
    def check(verdict, why):
        return SimpleNamespace(status=plan_check.PlanTaskStatus.done, title="item", data={"title": "item"},
                               findings=[{"verdict": verdict, "cause": why, "note": "differs"}])

    async def checks(*args):
        return [check("issue", cause), check("ok", None)]

    async def no_report(*args):
        return None

    async def zero(*args):
        return 0

    async def was_down(*args):
        return down

    class Session:
        def add(self, row):
            pass

        async def flush(self):
            pass

    monkeypatch.setattr(plan_check, "_plan_checks", checks)
    monkeypatch.setattr(plan_check, "site_was_down", was_down)
    monkeypatch.setattr(plan_check, "report_for_version", no_report)
    monkeypatch.setattr(plan_check, "_investigate_count", zero)
    monkeypatch.setattr(plan_check, "_record_activity", lambda *a, **k: None)
    await plan_check.write_check_report(
        Session(), SimpleNamespace(owner="o", id="p", title="Read a site"), SimpleNamespace(id="q", version=2))
    [one] = lines(caplog, "project.round")
    text = one.getMessage()
    assert field(text, "cost") == cost and field(text, "cause") == cause
    assert field(text, "round") == "2" and field(text, "off_plan") == "1" and field(text, "on_plan") == "1"


def test_a_good_skill_try_is_told_for_the_first_three_of_a_host_in_an_hour():
    told = [records.try_said("a.example.test", now=100.0 + i) for i in range(5)]
    assert told == [True, True, True, False, False]
    assert records.try_said("b.example.test", now=110.0), "another host has its own three"
    assert records.try_said("a.example.test", now=100.0 + 3600), "the next hour starts again"


async def test_a_reader_switch_says_its_reason_cut_and_no_address(js, boards, caplog):
    long = "it only loads at https://alpha.example.test/search/jobs?token=abc123 in a browser " + "and more " * 40
    async with db.session_factory()() as session:
        site = await _site(session, (await _watched(session, "Alpha"))["Alpha"])
        await where.turn_off_unreadable(session, site, long)
    [one] = lines(caplog, "site.switch_off")
    text = one.getMessage()
    assert field(text, "host") == "alpha.example.test"
    assert "token=" not in text and "/search" not in text and "abc123" not in text
    assert len(records.reason_text(long)) <= records.REASON_MAX


async def test_an_escalation_says_the_host_the_reason_code_and_where_it_went(caplog):
    class Session:
        async def get(self, model, key):
            return SimpleNamespace(url="https://careers.example.test/jobs?team=9")

    await tools._say_escalate(Session(), SimpleNamespace(site_id="s"), "only_you_know", "app_answers")
    [one] = lines(caplog, "task.escalate")
    text = one.getMessage()
    assert field(text, "host") == "careers.example.test" and field(text, "reason") == "only_you_know"
    assert field(text, "route") == "app_answers" and "team=9" not in text
