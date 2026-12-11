"""Migration 0189 brings the links already stored to the form new ones are stored in: a posting's link keeps only what
names the posting (docs/PRD.md 32.7; the owner, 2026-11-24: "We should make sure we strip all of the optional parameters
off posting urls, the "?" stuff."). A posting whose id is its link takes the stripped link as its id, unless another
posting already holds that id; the owner's tracker links are left as written; a second run changes nothing. Every host
and id here is made up."""

import importlib.util
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app import db
from app.jobsearch.models import ORIGIN_SCOUT, ORIGIN_TRACKER, JobPosting, Opportunity, RawPosting

OWNER = "tester"
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
SOURCE = uuid.uuid5(uuid.NAMESPACE_URL, "posting-links-test")

_path = db.BACKEND_DIR / "migrations" / "versions" / "0189_posting_links_keep_only_what_names_the_posting.py"
_spec = importlib.util.spec_from_file_location("migration_0189", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _posting(ext_id: str, url: str, **more) -> JobPosting:
    return JobPosting(owner=OWNER, employer_id=SOURCE, ats="own_site", ext_id=ext_id, company="Acme", title="Analyst",
                      url=url, apply_url=url, links=[url], first_seen=NOW, last_seen=NOW, **more)


def _raw(ext_id: str) -> RawPosting:
    return RawPosting(owner=OWNER, source_id=SOURCE, reader="recipe:page", kind="item", ext_id=ext_id, fetched_at=NOW,
                      body=b"", body_sha256=uuid.uuid4().hex, body_bytes=0, parsed={})


async def _run(session) -> dict:
    done = await session.run_sync(lambda s: m.strip_links(s.connection()))
    session.expire_all()
    return done


async def test_a_stored_link_loses_its_tracking_and_fragment_and_keeps_what_names_the_posting(js):
    first = "https://emp.example.test/job/4821?utm_source=a&lang=en#apply"
    second = "https://emp.example.test/careers/open?jobId=1001&gh_src=z"
    async with db.session_factory()() as session:
        session.add_all([_posting("4821", first), _posting("1001", second)])
        await session.flush()
        done = await _run(session)
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
        assert done["postings"] == 2
        assert rows["4821"].url == "https://emp.example.test/job/4821"
        assert rows["4821"].links == ["https://emp.example.test/job/4821"]
        assert rows["1001"].url == "https://emp.example.test/careers/open?jobId=1001"
        assert await _run(session) == {"postings": 0, "ids": 0, "roles": 0}, "a second run changes nothing"


async def test_a_posting_whose_id_is_its_link_takes_the_stripped_link_and_its_raw_copies_follow(js):
    link = "https://emp.example.test/job/4821?utm_source=a"
    async with db.session_factory()() as session:
        session.add_all([_posting(link, link), _raw(link)])
        await session.flush()
        done = await _run(session)
        (posting,) = (await session.scalars(select(JobPosting))).all()
        (raw,) = (await session.scalars(select(RawPosting))).all()
    assert done["ids"] == 1
    assert posting.ext_id == raw.ext_id == "https://emp.example.test/job/4821"


async def test_two_postings_are_never_merged_a_link_whose_stripped_id_is_held_keeps_its_own(js):
    plain = "https://emp.example.test/job/4821"
    tracked = plain + "?utm_source=a"
    async with db.session_factory()() as session:
        session.add_all([_posting(plain, plain), _posting(tracked, tracked)])
        await session.flush()
        await _run(session)
        rows = {p.ext_id: p for p in (await session.scalars(select(JobPosting))).all()}
    assert set(rows) == {plain, tracked}, "two postings stay two"
    assert rows[tracked].url == plain, "its link is stripped all the same"


async def test_a_role_the_scout_found_is_stripped_and_one_from_the_owners_tracker_is_left_as_written(js):
    tracked = "https://emp.example.test/job/4821?utm_source=a"
    async with db.session_factory()() as session:
        for origin, slug in ((ORIGIN_SCOUT, "a"), (ORIGIN_TRACKER, "b")):
            session.add(Opportunity(id=uuid.uuid4(), owner=OWNER, slug=slug, company=f"Acme {slug}", title="Analyst",
                                    match_key=f"acme {slug}|analyst", status="landing_zone", origin=origin,
                                    url=tracked, apply_url=tracked, found=NOW.date()))
        await session.flush()
        done = await _run(session)
        roles = {r.origin: r for r in (await session.scalars(select(Opportunity))).all()}
    assert done["roles"] == 1
    assert roles[ORIGIN_SCOUT].url == roles[ORIGIN_SCOUT].apply_url == "https://emp.example.test/job/4821"
    assert roles[ORIGIN_TRACKER].url == tracked
