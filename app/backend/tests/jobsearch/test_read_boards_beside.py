"""The night's read of the employers' boards runs its two parts beside each other (the week of nights to 2026-11-28:
the built-in part was paced to fill the whole night and the employers read through their own pages never began). Each
part has its own session and its own counts; the night's division of time stays each site's share of what is left.
Fakes only."""

import asyncio

from app import db
from app.jobsearch import actions
from app.jobsearch.fetch import groups
from tests.support import OWNER


async def test_the_two_parts_of_the_read_run_beside_each_other_with_their_own_sessions(js, monkeypatch):
    """Old behaviour: the built-in part ran to its end, then the skilled part, in one shared session. New: both are
    begun at once, each in a session of its own, and the counts of both reach the run (diagnosis F3)."""
    begun = {"built_in": asyncio.Event(), "skilled": asyncio.Event()}
    sessions: dict[str, object] = {}

    def counted(**c):
        return {"employers": 0, "failed": 0, "seen": 0, "new": 0, "closed": 0, "reopened": 0, "unread": 0, "cut": 0,
                "rested": 0, **c}

    async def plan(*_a, **_k):
        return [], []

    async def employers(*_a, **_k):
        return []

    async def built_in(session, owner, fetch, only=None, into=None, **_k):
        sessions["built_in"] = session
        begun["built_in"].set()
        await asyncio.wait_for(begun["skilled"].wait(), 1)  # in series this waits for a part that never begins
        into["counts"] = counted(employers=3, seen=30, new=7)
        return counted(employers=3, seen=30, new=7)

    async def skilled(session, owner, fetch, reads, into=None, **_k):
        sessions["skilled"] = session
        begun["skilled"].set()
        await asyncio.wait_for(begun["built_in"].wait(), 1)
        into["counts"] = counted(employers=2, seen=20, new=5)
        return counted(employers=2, seen=20, new=5)

    monkeypatch.setattr(actions.site_reads, "plan", plan)
    monkeypatch.setattr(actions.read_set, "employers", employers)
    monkeypatch.setattr(actions.postings, "refresh", built_in)
    monkeypatch.setattr(actions.site_reads, "refresh", skilled)
    async with db.session_factory()() as session:
        done = await actions.read_boards(session, None, {"owner": OWNER})
    assert sessions["built_in"] is not sessions["skilled"]
    assert (done["employers"], done["seen"], done["new"]) == (5, 50, 12), "both parts' counts are the run's"
    assert done["faults"] == []


async def test_a_site_read_by_its_page_has_time_while_the_built_in_group_runs_to_the_window_end(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    night = groups.Night("n", window_seconds=21600)
    night.add("employer-board", "built-in-group", "built-in-group")
    night.add("employer-page", "page", "page")
    night.pacer("built-in-group").left = 500  # planned to fill the window
    assert night.seconds_for("employer-page") == 21600  # its lane's only site: all the time left
    clock[0] += 21000  # the built-in group is still reading, the window nearly spent
    assert 0 < night.seconds_for("employer-page") <= 600
    assert night.seconds_for("employer-board") > 0
