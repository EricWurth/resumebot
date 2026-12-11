"""A recipe on a job system read only in the page browser is neither tried nor checked by a plain request (docs/PRD.md
29.2; the owner, 2026-11-30: "move them all to browser based reads tonight."). Hosts are made up and the page-only
answer is monkeypatched; polite.make raises when it is reached, so any plain request fails the test."""

import types

from app.jobsearch import adapters
from app.jobsearch.fetch import polite, robots_kept
from app.sites import site_check, skills
from app.sites.models import SiteSkill
from app.sites.skills import parse_recipe
from tests.sites.builders import SYSTEM_A
from tests.sites.test_site_skills import _check, _request, _site_with, _use, _world
from tests.sites.test_site_tools import _recipe, mcp_server, plan, rows, start

PAGE_ONLY_HOST = "jobs.example.com"


def _only(host: str):
    return lambda h: h == host


def _no_plain(monkeypatch) -> None:
    def make():
        raise AssertionError("a plain request was made to a page-only host")

    monkeypatch.setattr(polite, "make", make)
    monkeypatch.setattr(polite, "learning_fetcher", lambda *a, **k: make())


def test_recipe_page_only_is_true_for_each_recipe_kind_on_a_page_only_host(monkeypatch):
    monkeypatch.setattr(robots_kept, "page_only", _only(PAGE_ONLY_HOST))
    monkeypatch.setitem(adapters.ADAPTERS, SYSTEM_A, types.SimpleNamespace(page_only=True))
    adapter = types.SimpleNamespace(kind="adapter", ats=SYSTEM_A)
    assert skills.recipe_page_only(adapter)
    request = parse_recipe(_request(url=f"https://{PAGE_ONLY_HOST}/api/jobs", url_prefix=f"https://{PAGE_ONLY_HOST}"))
    assert skills.recipe_page_only(request)
    assert skills.recipe_page_only(types.SimpleNamespace(kind="html", url="https://other.example.com/x",
                                                         search_url=f"https://{PAGE_ONLY_HOST}/s?q={{phrase}}"))
    assert skills.recipe_page_only(types.SimpleNamespace(kind="html", url=f"https://{PAGE_ONLY_HOST}/x"))
    assert skills.recipe_page_only(types.SimpleNamespace(kind="page", url=f"https://{PAGE_ONLY_HOST}/x"))


def test_recipe_page_only_is_false_for_an_ordinary_host_and_for_a_browser_recipe(monkeypatch):
    monkeypatch.setattr(robots_kept, "page_only", _only(PAGE_ONLY_HOST))
    assert not skills.recipe_page_only(parse_recipe(_request()))
    assert not skills.recipe_page_only(types.SimpleNamespace(kind="browser", url=f"https://{PAGE_ONLY_HOST}/x"))
    assert not skills.recipe_page_only(types.SimpleNamespace(kind="adapter", ats="no-such-system"))


async def test_skill_try_makes_no_request_to_a_page_only_host(js, door, monkeypatch):
    monkeypatch.setattr(robots_kept, "page_only", lambda h: True)
    _no_plain(monkeypatch)
    pid = await start()
    await plan(door, pid)
    held = (await mcp_server.task_next(door, pid))["task"]
    said = await mcp_server.skill_try(door, held["task_id"], _recipe())
    assert said["ok"] is False and "page browser" in said["reason"] and "off_plan" in said["how_to_fix"], said
    assert await rows(SiteSkill) == []


async def test_site_check_reads_nothing_plain_from_a_page_only_host_and_says_not_checked(js, monkeypatch):
    data = await _site_with(_request())
    monkeypatch.setattr(robots_kept, "page_only", lambda h: True)
    _no_plain(monkeypatch)
    found = await _check(data)
    assert found["not_checked"] is True and found["found"] == [] and found["count"] == 0


async def test_read_ahead_makes_no_request_to_a_page_only_host(js, monkeypatch):
    import uuid

    from app import db
    from app.sites.models import Project

    data = await _site_with(_request(), project=True)
    monkeypatch.setattr(robots_kept, "page_only", lambda h: True)
    _no_plain(monkeypatch)
    async with db.session_factory()() as session:
        project = await session.get(Project, uuid.UUID(data["project"]))
        ahead = await site_check.read_ahead(session, project)
        await session.commit()
    (listing, (opened, not_opened)), = ahead.values()
    assert isinstance(listing, polite.TurnLate) and opened == [] and not_opened == []


async def test_an_ordinary_host_is_still_checked(js, monkeypatch):
    monkeypatch.setattr(robots_kept, "page_only", lambda h: False)
    data = await _site_with(_request())
    _, seen = _use(monkeypatch, _world())
    found = await _check(data)
    assert found["on_plan"] is True and found["count"] == 4 and seen
