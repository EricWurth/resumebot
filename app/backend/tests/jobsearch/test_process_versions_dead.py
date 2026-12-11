"""Every process's in-force version loads (found 2026-12-03, night study: 28 stored versions of four processes no
longer loaded, so each reload wrote 28 warnings). A stored version a release broke is archived, never deleted, and a
release can no longer silently leave a process on one that does not load. Made-up owner."""

import uuid

import pytest
from process_engine import versions
from process_engine.models import ProcVersion
from sqlalchemy import select

from app import db

OWNER_ID = uuid.UUID("00000000-0000-4000-8000-0000000000a1")


async def _store(session, key: str, number: int, xml: str) -> None:
    session.add(ProcVersion(entity_id=OWNER_ID, process_key=key, number=number, file_hash=versions.file_hash_of(xml),
                            xml=xml, kind="shipped"))


@pytest.fixture
async def stored(client):
    """Each shipped process saved as version 2, under a deliberately broken version 1 (a file cut short)."""
    versions.ensure_registered()
    async with db.session_factory()() as session:
        for key in versions.process_keys():
            await _store(session, key, 1, versions.shipped_xml(key)[:200])
            await _store(session, key, 2, versions.shipped_xml(key))
        await session.commit()
    return client


async def test_each_process_in_force_version_loads_and_passes_the_apps_checks(stored):
    async with db.session_factory()() as session:
        await versions.refresh(session, OWNER_ID)
        for key in versions.process_keys():
            run = await versions.running(session, OWNER_ID, key)
            assert run.number == 2, f"{key} runs on a stored version that loads"
            versions._check_calls(versions.definition(run.xml, key), OWNER_ID)


async def test_the_broken_older_versions_are_archived_once_and_stay_in_the_history(stored):
    async with db.session_factory()() as session:
        keys = versions.process_keys()
        assert await versions.archive_dead(session, OWNER_ID) == len(keys)
        await session.commit()
        assert await versions.archive_dead(session, OWNER_ID) == 0
        rows = (await session.scalars(select(ProcVersion).where(ProcVersion.entity_id == OWNER_ID))).all()
        assert len(rows) == 2 * len(keys), "no row is deleted"
        assert {(r.number, r.archived_at is not None) for r in rows} == {(1, True), (2, False)}
        listed = await versions.list_versions(session, OWNER_ID, keys[0])
        assert [v["number"] for v in listed] == [2, 1, 0]
