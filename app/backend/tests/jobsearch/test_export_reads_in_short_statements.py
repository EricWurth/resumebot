"""The tracker export reads the roles in short statements. One statement over the whole table runs as long as a cold
read of every role takes, and a statement past its limit (db.STATEMENT_TIMEOUT_MS) is answered 503: the smoke's export
check met that on its first run after an update, while the engine's start-up work kept the disk busy. Each slice here
is a statement of its own, so none runs near the limit however many roles there are. Everything is made up."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import event

from app import db
from app.jobsearch import stages
from app.jobsearch.imports import tracker
from app.jobsearch.models import Opportunity


def _role(n: int, status: str) -> Opportunity:
    return Opportunity(
        owner="tester", slug=f"r{n}", company=f"Co{n}", title=f"Title {n}", status=status, origin="scout",
        match_key=f"co{n}|title {n}", url=f"https://x.test/{n}",
        screened_out_reason="no" if status == stages.GATED_OUT else None,
        created_at=datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=-n))  # the higher the number, the older


async def test_the_export_reads_each_sheet_in_slices_and_keeps_the_order(js, monkeypatch):
    monkeypatch.setattr(tracker, "EXPORT_SLICE", 3)
    async with db.session_factory()() as session:
        session.add_all([_role(n, stages.GATED_OUT if n % 3 == 0 else "second_impression") for n in range(10)])
        await session.commit()
    seen: list[str] = []
    sync_engine = db.engine().sync_engine

    @event.listens_for(sync_engine, "before_cursor_execute")
    def note(_conn, _cursor, statement, *_):
        if "FROM js_opportunities" in statement:
            seen.append(statement)

    try:
        async with db.read_session_factory()() as session:
            kept, dropped = await tracker.export_rows(session, "tester")
    finally:
        event.remove(sync_engine, "before_cursor_execute", note)

    id_at = tracker.COLUMNS.index("id")
    assert [row[id_at] for row in kept] == ["r8", "r7", "r5", "r4", "r2", "r1"]  # oldest first
    assert [row[0] for row in dropped] == ["Co9", "Co6", "Co3", "Co0"]
    assert len(seen) > 2 and all("LIMIT" in s.upper() for s in seen)
