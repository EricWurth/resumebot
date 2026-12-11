"""The guard against a service committing a session it was handed (the owner, 2026-12-07; R-ARC-08): the finder on small
made-up sources, and the scan of the app against its baseline, which only shrinks. Runs inside `backend: pytest`."""

import json
from pathlib import Path

from tests.core.handed_commits import find_handed_commits

APP = Path(__file__).resolve().parents[2] / "app"
BASELINE = Path(__file__).with_name("handed_commits_baseline.json")


def test_a_commit_on_a_handed_session_is_found():
    source = "async def save(db, rows):\n    db.add(rows)\n    await db.commit()\n"
    assert find_handed_commits(source) == {"save": 1}


def test_a_commit_on_a_session_the_function_opens_itself_is_not_found():
    source = "async def work():\n    async with Session() as db:\n        await db.commit()\n"
    assert not find_handed_commits(source)


def test_a_parameter_the_function_rebinds_is_not_handed():
    source = "def work(db=None):\n    db = make()\n    db.commit()\n"
    assert not find_handed_commits(source)


def test_a_flush_is_not_a_commit():
    assert not find_handed_commits("async def save(db):\n    await db.flush()\n")


def test_a_method_is_named_with_its_class_and_self_is_not_a_session():
    source = "class Repo:\n    def a(self, db):\n        db.commit()\n    def b(self):\n        self.commit()\n"
    assert find_handed_commits(source) == {"Repo.a": 1}


def test_a_closure_commits_the_session_its_outer_function_was_handed():
    source = "def outer(db):\n    def inner():\n        db.commit()\n    inner()\n"
    assert find_handed_commits(source) == {"outer.inner": 1}


def test_no_service_commits_a_handed_session_beyond_the_baseline():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    current: dict[str, int] = {}
    for path in sorted(APP.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if ".commit(" not in text:  # nothing to find; skips parsing most files (the scan's cost)
            continue
        for name, count in find_handed_commits(text).items():
            current[f"{path.relative_to(APP).as_posix()}::{name}"] = count
    new = {k: v for k, v in current.items() if v > baseline.get(k, 0)}
    assert not new, (
        "a function commits a session it was handed (services flush; the owner of the work commits). Flush instead, "
        f"or, for a place that truly owns the transaction, take the session itself: {new}"
    )
