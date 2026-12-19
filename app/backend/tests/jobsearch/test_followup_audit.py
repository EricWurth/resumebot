"""The read-only count of the roles in Followup needed (the owner, 2026-12-03: "yes to the count"; docs/PRD.md 32.6):
`followup.count` says how many are still chaseable, share a posting, have an employer with no known job system, and
how many the title screen would close, with up to five role ids each. It writes nothing. Made-up names and links."""

import uuid
from datetime import UTC, datetime, timedelta

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.models import BrowserItem, Employer, Opportunity
from app.jobsearch.owner_actions.registry import REGISTRY, Ctx
from app.jobsearch.postings import followup_audit
from app.timeutil import owner_today
from tests.jobsearch.test_owner_actions import _snapshot
from tests.split.test_page_reads_take_no_write_lock import turns_recorded
from tests.support import OWNER, PROFILE, load_profile

FRESH_PASS = {"id": "must-freshness", "kind": "job_fact", "section": "posting", "fact": "posted_days", "op": "<=",
              "value": 15}
SHARED = "https://jobs.example.test/posting/1001"


def _role(slug: str, title: str = "Director of Programs", *, age: int = 2, employer: uuid.UUID | None = None, **more):
    return Opportunity(**{"owner": OWNER, "slug": slug, "company": f"Co {slug}", "title": title, "fit": 3,
                          "origin": "scout", "status": stages.FOLLOWUP_NEEDED, "match_key": f"co {slug}|{title}",
                          "posted": owner_today() - timedelta(days=age), "found": owner_today(),
                          "employer_id": employer,
                          "source_url": f"https://careers.example.test/jobs/{slug}", **more})


async def _seed(session) -> dict[str, Opportunity]:
    gates = {**PROFILE["gates"], "other": [*PROFILE["gates"]["other"], FRESH_PASS]}
    await load_profile(session, OWNER, gates=gates)
    known = Employer(owner=OWNER, key="known", name="Known Co", ats="feedsys")
    unknown = Employer(owner=OWNER, key="unknown", name="Unknown Co")
    session.add_all([known, unknown])
    await session.flush()
    roles = [
        _role("fresh", employer=known.id), _role("old", age=40, employer=known.id),
        _role("twin_a", employer=known.id, source_url=SHARED + "?utm_source=x"),
        _role("twin_b", employer=known.id, source_url=SHARED + "/"),
        _role("no_system", employer=unknown.id), _role("no_employer"),
        _role("off_title", "Timekeeper - Temporary", employer=known.id),
        _role("own", origin="tracker", employer=known.id),
        _role("second", status=stages.SECOND_IMPRESSION, employer=known.id),  # not in Followup needed
    ]
    session.add_all(roles)
    await session.commit()
    return {r.slug: r for r in roles}


async def test_the_nine_roles_give_the_expected_counts_and_ids_never_titles(js):
    async with db.session_factory()() as session:
        by = await _seed(session)
        got = await followup_audit.count(session, OWNER)
    assert got["writes"] == "nothing" and got["total"] == 8
    assert got["still_chaseable"]["roles"] == 7, "only the 40-day-old role is over the freshness pass plus margin"
    assert str(by["old"].id) not in got["still_chaseable"]["ids"]
    assert got["will_age_out_before_reached"] == {"roles": 0, "ids": []}, "no history of settled items: no guess"
    assert got["share_a_posting"]["roles"] == 2 and got["share_a_posting"]["groups"] == 1
    assert set(got["share_a_posting"]["ids"]) == {str(by["twin_a"].id), str(by["twin_b"].id)}
    assert got["employer_without_known_job_system"]["roles"] == 2
    assert set(got["employer_without_known_job_system"]["ids"]) == {str(by["no_system"].id),
                                                                    str(by["no_employer"].id)}
    assert got["by_origin"] == {"scout": 7, "tracker": 1}
    assert got["title_screen_would_close"]["roles"] == 1
    assert got["title_screen_would_close"]["ids"] == [str(by["off_title"].id)]
    assert got["place_screen_would_close"]["roles"] == 0
    assert "Timekeeper" not in repr(got) and "example.test" not in repr(got)


def test_duplicate_groups_follow_a_chain_of_shared_addresses_within_one_employer_only():
    emp, other = uuid.uuid4(), uuid.uuid4()

    def r(**kw):
        return type("R", (), {"id": uuid.uuid4(), "employer_id": emp, "company": "Co", "url": None, "apply_url": None,
                              "source_url": None, "board_url": None, **kw})

    a, b, c = r(url=SHARED), r(source_url=SHARED + "/", apply_url="https://jobs.example.test/posting/1002"), r(
        apply_url="https://jobs.example.test/posting/1002?utm_medium=y")
    elsewhere = r(url=SHARED, employer_id=other)
    junk = r(url="not a link")
    groups = followup_audit.duplicate_groups([a, b, c, elsewhere, junk])
    assert groups == [[a.id, b.id, c.id]], "a chain is one group; another employer's twin and a non-link are not in it"


async def test_a_role_a_listing_settled_as_the_apply_page_is_counted_with_and_without_a_whole_text(js):
    whole = "We run programs and need a person to plan, staff and report on them. " * 12
    async with db.session_factory()() as session:
        by = await _seed(session)
        by["fresh"].description = whole
        for slug in ("fresh", "old"):
            session.add(BrowserItem(owner=OWNER, kind="source", target=str(by[slug].id), role_id=by[slug].id,
                                    domain="jobs.example.test", state="done", last_result=browser_pace.EASY_APPLY,
                                    next_at=datetime(2026, 12, 3, tzinfo=UTC)))
        await session.commit()
        got = (await followup_audit.count(session, OWNER))["easy_apply_settled_still_followup"]
    assert got["roles"] == 2 and got["with_whole_text"] == 1 and got["whole_text_ids"] == [str(by["fresh"].id)]


def test_the_count_is_a_registered_read_that_writes_nothing():
    action = REGISTRY["followup.count"]
    assert action.writes is False


async def test_the_action_changes_no_row_and_takes_no_write_turn(js):
    from app.jobsearch.owner_actions import runner  # noqa: F401  (the registry is filled by importing it)

    async with db.session_factory()() as session:
        await _seed(session)
    before = await _snapshot()
    action = REGISTRY["followup.count"]
    async with db.read_session_factory()() as session:
        with turns_recorded() as turns:
            outcome = await action.run(Ctx(session=session, owner=OWNER), action.inputs())
    assert outcome.result["total"] == 8
    assert not turns.waits and not turns.ends
    assert await _snapshot() == before


def test_two_roles_sharing_a_site_root_are_not_merged():
    """Deep review 2, item 54: a bare site address names no posting, so two distinct roles holding one are no twins."""
    emp = uuid.uuid4()

    def r(**kw):
        return type("R", (), {"id": uuid.uuid4(), "employer_id": emp, "company": "Co", "url": None, "apply_url": None,
                              "source_url": None, "board_url": None, **kw})

    a, b = r(url="https://careers.example.test/"), r(source_url="https://www.careers.example.test")
    assert followup_audit.duplicate_groups([a, b]) == []
    c, d = r(url="https://careers.example.test/jobs/7"), r(apply_url="https://careers.example.test/jobs/7/")
    assert followup_audit.duplicate_groups([c, d]) == [[c.id, d.id]], "a real posting address still groups"


def test_two_roles_sharing_a_board_root_with_a_path_are_not_merged():
    """A job system's board root or a careers home page has a path but opens no one posting: roles holding it are no
    twins, and a real posting address still groups."""
    emp = uuid.uuid4()

    def r(**kw):
        return type("R", (), {"id": uuid.uuid4(), "employer_id": emp, "company": "Co", "url": None, "apply_url": None,
                              "source_url": None, "board_url": None, **kw})

    a, b = r(url="https://boards.jobsystem.example.test/acme"), r(board_url="https://boards.jobsystem.example.test/acme/")
    assert followup_audit.duplicate_groups([a, b]) == []
    c, d = r(url="https://acme.example.test/careers"), r(apply_url="https://acme.example.test/careers/")
    assert followup_audit.duplicate_groups([c, d]) == []
    e, f = r(url="https://boards.jobsystem.example.test/acme/jobs/4001"), r(apply_url="https://boards.jobsystem.example.test/acme/jobs/4001/")
    assert followup_audit.duplicate_groups([e, f]) == [[e.id, f.id]]
