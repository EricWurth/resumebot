"""A posting read again under its link with or without the parameters that do not name it is the posting already held
(docs/PRD.md 32.7; the owner, 2026-11-24: "We should make sure we strip all of the optional parameters off posting
urls, the "?" stuff."): the browser's hand-in finds it by its new key or by the key it was stored under before, the
index keeps links stripped, and a link the owner pastes is the job it already holds. Every host and id is made up."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import reader as br
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as posting_index
from tests.builders import ONE, browser_card, browser_world, scan_hand_in
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
LINK = f"https://www.{ONE}/jobs/view/1001"


async def _postings() -> list[JobPosting]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(JobPosting))).all())


async def test_a_hand_in_stores_the_link_without_the_parameters_that_do_not_name_the_posting(js):
    await browser_world()
    await scan_hand_in([browser_card(1, url=f"{LINK}?utm_source=x&lang=en#apply", apply_url=f"{LINK}/apply?src=a")],
                       now=NOW)
    (posting,) = await _postings()
    assert (posting.url, posting.links) == (f"https://{ONE}/jobs/view/1001", [f"https://{ONE}/jobs/view/1001"])
    assert posting.apply_url == f"https://www.{ONE}/jobs/view/1001/apply", "an apply link keeps its host as given"


async def test_a_link_read_again_with_other_dropped_parameters_is_the_same_posting_not_a_new_one(js):
    await browser_world()
    first = await scan_hand_in([browser_card(1, url=f"{LINK}?utm_source=x")], now=NOW)
    again = await scan_hand_in([browser_card(1, url=f"{LINK}?lang=en&gh_src=q#top")], now=NOW)
    assert (first["new"], again["new"], again["known"]) == (1, 0, 1)
    assert len(await _postings()) == 1


async def test_a_posting_stored_under_the_key_it_had_before_is_found_by_its_link_and_keeps_that_key(js):
    await browser_world()
    await scan_hand_in([browser_card(1)], now=NOW)
    old_key = br.legacy_key(f"{LINK}?lang=en")
    async with db.session_factory()() as session:
        posting = await session.scalar(select(JobPosting))
        posting.ext_id, posting.url = old_key, f"{LINK}?lang=en"
        await session.commit()
    again = await scan_hand_in([browser_card(1, url=f"{LINK}?lang=en")], now=NOW)
    assert (again["new"], again["known"]) == (0, 1)
    (posting,) = await _postings()
    assert posting.ext_id == old_key, "a posting is never re-keyed by a read"


async def test_two_postings_that_differ_only_by_an_id_parameter_are_two_postings(js):
    await browser_world()
    reply = await scan_hand_in(
        [browser_card(1, url=f"https://{ONE}/careers/open?jobId=1001&utm_source=x"),
         browser_card(2, url=f"https://{ONE}/careers/open?jobId=1002&utm_source=x")], now=NOW)
    assert reply["new"] == 2
    assert sorted(p.ext_id for p in await _postings()) == [
        f"{ONE}/careers/open?jobid=1001", f"{ONE}/careers/open?jobid=1002"]
    assert len({p.url for p in await _postings()}) == 2


def test_the_index_knows_a_posting_whose_id_is_its_link_by_the_stripped_link():
    from app.jobsearch import posting_link

    listed = posting_index._listed(  # pyright: ignore[reportPrivateUsage]
        type("L", (), {"postings": [
            {"ext_id": f"https://{ONE}/job/9?utm_source=a", "title": "A", "url": f"https://{ONE}/job/9?utm_source=a"},
            {"ext_id": f"https://{ONE}/job/9?lang=en", "title": "A", "url": f"https://{ONE}/job/9?lang=en"}]})(),
        company="Acme", company_from_postings=False)
    assert [i.ext_id for i in listed] == [f"https://{ONE}/job/9"], "one posting, listed once"
    assert posting_link.clean(listed[0].posting["url"]) == f"https://{ONE}/job/9"
