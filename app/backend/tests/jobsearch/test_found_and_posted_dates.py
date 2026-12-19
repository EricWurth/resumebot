"""Found and posted dates (the owner, 2026-12-12, "yes to the date proposal"; docs/PRD.md 24.15d).

The age limit counts from the older of the posted and the found day (`freshness.posted_basis` holds a posted date to the
day the app first saw the posting); the new-role bonus needs a posted date (an employer's, or with none a job board's);
a card shows both dates. Every name and number here is made up."""

import uuid
from datetime import date, datetime, time, timedelta

import pytest

from app import db
from app.jobsearch import stages
from app.jobsearch.fit import freshness
from app.jobsearch.gating import check as gating
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.pipeline import deck
from app.jobsearch.pipeline import row as role_row
from app.timeutil import owner_today, owner_zone, utc_now
from tests.builders import rank_roles
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

pytestmark = pytest.mark.usefixtures("the_clock_says_noon")


def ago(days: int) -> date:
    return owner_today() - timedelta(days=days)


def seen(day: date) -> datetime:
    return datetime.combine(day, time(12), tzinfo=owner_zone())


def _bare(**over) -> Opportunity:
    return Opportunity(**{"owner": OWNER, "slug": "x", "company": "Co x", "title": "Role x", "origin": "scout",
                          "created_at": utc_now(), **over})


def test_the_age_limit_counts_from_the_older_of_the_posted_and_the_found_day():
    later = freshness.posted_basis(None, None, [(ago(1), seen(ago(9)))])
    assert (later.day, later.basis) == (ago(9), freshness.SEEN), "a reposted date never makes the role younger"
    earlier = freshness.posted_basis(None, None, [(ago(20), seen(ago(9)))])
    assert (earlier.day, earlier.basis) == (ago(20), freshness.POSTED), "a posted date older than first seen counts"
    for posted_on, first_seen, counted_from in ((1, 9, "found"), (20, 9, "posted")):
        day = freshness.posted_basis(None, None, [(ago(posted_on), seen(ago(first_seen)))])
        subject = gating.role_subject(_bare(posted=ago(posted_on), found=ago(first_seen)), None, posted=day)
        assert (subject.found, subject.posted) == ((ago(9), None) if counted_from == "found" else (None, ago(20)))


def test_a_role_with_no_posted_date_gets_no_first_hours_bonus_and_one_with_a_posted_date_gets_it_all():
    now = utc_now()
    none = _bare(found=ago(0), created_at=now - timedelta(hours=1))
    dated = _bare(posted=ago(0), found=ago(0), created_at=now - timedelta(hours=1))
    assert deck.first_hours_bonus(none, 70, None, False, ago(0), now) == 0
    assert deck.first_hours_bonus(dated, 70, None, False, ago(0), now) == 20
    assert deck.points(none, 70, None, False, ago(0), now) == 70
    first_seen = freshness.PostedDay(ago(0), freshness.SEEN, now)
    assert deck.first_hours_bonus(dated, 70, None, False, ago(0), now, first_seen) == 0, "a day counted from first seen"
    board = freshness.PostedDay(ago(0), freshness.POSTED, board=True)
    assert deck.first_hours_bonus(none, 70, None, False, ago(0), now, board) == 20, "a job board's date counts"


async def test_a_rows_age_holds_both_dates_and_none_when_the_posted_date_is_not_given(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        both = _bare(slug="both", status=stages.FIRST_IMPRESSION, posted=ago(5), found=ago(2),
                     match_key="co both|role both")
        found_only = _bare(slug="found", status=stages.FIRST_IMPRESSION, found=ago(1), match_key="co found|role found")
        session.add_all([both, found_only])
        await session.flush()
        await rank_roles(session, {both.id: 70, found_only.id: 70})
        one = await role_row.row(session, OWNER, both.id)
        two = await role_row.row(session, OWNER, found_only.id)
    assert (one["age"]["posted"], one["age"]["found"]) == (ago(5).isoformat(), ago(2).isoformat())
    assert (two["age"]["posted"], two["age"]["found"]) == (None, ago(1).isoformat())
    assert two["first_hours_bonus"] == 0 and two["new"] is True, "the New tag is as it was; only the bonus needs a date"


def test_a_posted_date_held_to_the_day_first_seen_still_counts_as_known():
    """A posting dated 3 days after the app first saw it: the age counts from first seen (SEEN) and the bonus from that
    day, but the posted date is known, so the role keeps the bonus and shows the date the posting gave."""
    day = freshness.posted_basis(None, None, [(ago(0), seen(ago(1)))])
    assert (day.day, day.basis) == (ago(1), freshness.SEEN)
    assert day.has_posted_date is True
    now = utc_now()
    role = _bare(found=ago(1), created_at=now)
    assert deck.first_hours_bonus(role, 70, None, False, ago(0), now, day) > 0
    unknown = freshness.posted_basis(None, ago(1), [(None, seen(ago(1)))])
    assert unknown.has_posted_date is False, "no date at all: still not known"


async def test_a_rows_age_posted_is_the_date_the_posting_gave_though_it_counts_from_first_seen(js):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        role = _bare(slug="repost", status=stages.FIRST_IMPRESSION, found=ago(3), match_key="co repost|role repost")
        session.add(role)
        await session.flush()
        session.add(JobPosting(owner=OWNER, employer_id=uuid.uuid4(), ats=EXAMPLE_SYSTEM, ext_id="repost-a",
                               company=role.company, title=role.title, match_key=role.match_key,
                               first_seen=seen(ago(3)),
                               last_seen=seen(ago(3)), links=[], opportunity_id=role.id, posted=ago(0)))
        await session.flush()
        await rank_roles(session, {role.id: 70})
        got = await role_row.row(session, OWNER, role.id)
    assert (got["age"]["days"], got["age"]["from"]) == (3, "found")
    assert (got["age"]["posted"], got["age"]["found"]) == (ago(0).isoformat(), ago(3).isoformat())
