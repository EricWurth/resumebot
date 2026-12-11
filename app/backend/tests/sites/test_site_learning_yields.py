"""A site project's learning reads yield to the night's scan (docs/PRD.md 29.2; the owner, 2026-12-01): a skill's trial
and the check are turned away at once, as a busy app and not as the site refusing, and a project is not handed to a
session while the scan reads its site's group."""

from urllib.parse import urlsplit

import pytest

from app import db
from app.jobsearch.fetch import groups, polite
from app.sites import site_check
from app.sites import tools as site_tools
from app.sites.models import Site
from tests.jobsearch.test_one_site_at_a_time import Holder
from tests.sites.builders import first_round
from tests.sites.test_site_down_round import _check_reads
from tests.sites.test_site_tools import HOST, _recipe, _use, _world, mcp_server, plan, start
from tests.support import OWNER, load_profile

GROUP = groups.group_of_host(urlsplit(HOST).hostname)


@pytest.fixture(autouse=True)
def no_night(monkeypatch):
    monkeypatch.setattr(groups, "ACTIVE", None)


async def test_skill_try_while_the_scan_holds_the_sites_group_says_the_app_is_busy_not_that_the_site_refused(
        js, door, monkeypatch):
    made = _use(monkeypatch, _world())
    pid = await start()
    await plan(door, pid)
    held = (await mcp_server.task_next(door, pid))["task"]
    async with Holder(GROUP, "scan-site", groups.TURN):
        said = await mcp_server.skill_try(door, held["task_id"], _recipe())
    assert said["ok"] is False and "asks not to be read" not in said["reason"]
    assert "cannot_be_read" not in said["how_to_fix"] and "escalate" not in said["how_to_fix"]
    assert "later" in said["how_to_fix"]
    assert sum(f.requests for f in made) == 0, "nothing was asked of the site"


async def test_a_check_while_the_scan_holds_the_group_is_not_checked_and_the_site_is_not_said_to_refuse(
        js, monkeypatch):
    _use(monkeypatch, _world())
    async with Holder(GROUP, "scan-site", groups.TURN):
        listing, (_opened, not_opened) = await site_check._read_site(site_check.parse_recipe(_recipe()))
    assert isinstance(listing, polite.ScanFirst) and not_opened == []
    _check_reads(monkeypatch, listing)
    found = await site_check.site_check(None, None, {"item": {"status": "tried"}})
    assert found["not_checked"] is True and found["found"] == []


async def test_a_project_is_not_handed_out_while_the_scan_reads_its_sites_group_and_is_offered_again_after(
        js, check_says, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        project, _plan, _conn, _act = await first_round(
            session, check_says, differences={"a": "only 3 of 40 postings came back"})
        site = await session.get(Site, project.site_id)
        group = groups.group_of_host(urlsplit(site.url).hostname)
        assert [w["project"].id for w in await site_tools.waiting_projects(session, OWNER)] == [project.id]
        night = groups.Night("2026-12-01")
        night.add("s1", group, group)
        monkeypatch.setattr(groups, "ACTIVE", night)
        assert await site_tools.waiting_projects(session, OWNER) == []
        night.done("s1")
        assert [w["project"].id for w in await site_tools.waiting_projects(session, OWNER)] == [project.id]
