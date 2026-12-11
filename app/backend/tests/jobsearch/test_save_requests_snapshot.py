"""The end-of-board checkpoint saves every group's request counts even when another board's read adds a group's pacer
while it waits on the database (found 2026-12-06: "dictionary changed size during iteration" left later groups'
stored counts stale). Made-up groups; no database, no network."""

from types import SimpleNamespace

from app.jobsearch.fetch import groups

OWNER = "owner"


class _Session:
    async def flush(self) -> None:
        pass


async def test_save_requests_survives_a_pacer_added_during_the_save(monkeypatch):
    night = groups.Night("k")
    for name, done in (("system:a", 5), ("system:b", 7), ("system:c", 9)):
        night.pacer(name).done = done
    rows: dict[str, SimpleNamespace] = {}
    first = True

    async def fake_group_row(session, owner, group):
        nonlocal first
        if first:
            first = False
            night.pacer("system:late")  # another board's read adds a group while this one awaits
        return rows.setdefault(group, SimpleNamespace(last_requests=0, last_boards=0))

    monkeypatch.setattr(groups, "group_row", fake_group_row)

    await night.save_requests(_Session(), OWNER)

    assert {g: r.last_requests for g, r in rows.items()} == {"system:a": 5, "system:b": 7, "system:c": 9}
