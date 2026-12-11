"""Migration 0190 brings back the adapter skills one pass retired together (docs/PRD.md 29.4; found 2026-11-24)."""

import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app import db
from tests.support import OWNER

_PATH = next(Path(__file__).resolve().parents[2].glob("migrations/versions/0190_*.py"))
_SPEC = importlib.util.spec_from_file_location("m0190", _PATH)
migration = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(migration)

AT = datetime(2026, 11, 23, 13, 32, 54, tzinfo=UTC)


async def _skill(session, ats, retired, version=1, site_id=None):
    from app.sites.models import Site, SiteSkill

    if site_id is None:
        site = Site(owner=OWNER, url=f"https://{uuid.uuid4().hex[:8]}.example.test/", kind="job_board",
                    list_name="search", on=True, created_at=AT)
        session.add(site)
        await session.flush()
        site_id = site.id
    skill = SiteSkill(owner=OWNER, site_id=site_id, version=version, created_at=AT - timedelta(days=3),
                      recipe={"kind": "adapter", "ats": ats, "board": {"slug": "x"}}, retired_at=retired)
    session.add(skill)
    await session.flush()
    return skill


async def test_a_job_systems_skills_retired_in_one_minute_come_back_once_and_lone_retirements_stay(js):
    async with db.session_factory()() as session:
        bulk = [await _skill(session, "sys_a", AT + timedelta(seconds=i % 5)) for i in range(12)]
        lone = [await _skill(session, "sys_b", AT) for _ in range(3)]
        replaced = bulk[0]
        await _skill(session, "sys_a", None, version=2, site_id=replaced.site_id)  # a newer version is in force
        await session.commit()
        for _ in range(2):  # run twice: the second finds nothing to do
            await session.run_sync(lambda s: migration.restore(s.connection()))
            await session.commit()
        await session.refresh(replaced)
        assert replaced.retired_at is not None, "a site with a newer version keeps what replaced the old one"
        for skill in bulk[1:]:
            await session.refresh(skill)
            assert skill.retired_at is None
        for skill in lone:
            await session.refresh(skill)
            assert skill.retired_at is not None, "three retired together is no bulk event"
