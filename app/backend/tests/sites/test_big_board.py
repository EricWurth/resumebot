"""A big board's read (docs/PRD.md 39.5 and 28.17, 3.0.0): a list that is newest first is read, between full reads, only
down to the first page of postings older than the days asked for; the plan of a board's pages comes from its own list's
total; a read whose time ends keeps the pages it has read; and a repeated last page of a list that shifted while it was
read is its end. A made-up feed behind a stand-in fetcher; nothing here names a site."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.jobsearch import adapters
from app.jobsearch.adapters import Ask
from app.jobsearch.adapters.feeds import FeedAdapter
from app.jobsearch.fetch import groups
from app.jobsearch.fetch.polite import TurnLate
from app.sites import feed_read, feed_schema

HOSTS = ("example.test",)
WHO = "Example Feed"
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)
TODAY = NOW.date()
GROUP = "system:big"


def parsed(**paging) -> feed_schema.Read:
    return feed_schema.check({
        "kind": "request", "url": "https://feeds.example.test/{slug}/jobs?p={page}", "items": "jobs",
        "fields": {"ext_id": "id", "title": "title", "posted": "posted"},
        "paging": {"param": "page", "size": 2, "total": "total", **paging}}, HOSTS)


class Feed:
    """The stand-in fetcher: answers page `p` of `rows` (`size` a page) and says what it was asked for. `fail_at`: the
    page whose request raises the fetcher's own "the read's time ran out"."""

    def __init__(self, rows: list[dict], size: int, total: int | None = None, fail_at: int | None = None,
                 pages: dict[int, list[dict]] | None = None) -> None:
        self.rows, self.size, self.total, self.fail_at, self.pages = rows, size, total, fail_at, pages
        self.asked: list[int] = []
        self.hook = None  # called with the page about to be answered

    async def get(self, url: str, headers: dict | None = None) -> httpx.Response:
        page = int(httpx.URL(url).params["p"])
        if page == self.fail_at:
            raise TurnLate("the read's time ran out")
        self.asked.append(page)
        if self.hook is not None:
            self.hook(page)
        start = (page - 1) * self.size
        rows = self.pages.get(page, []) if self.pages is not None else self.rows[start:start + self.size]
        total = self.total if self.total is not None else len(self.rows)
        return httpx.Response(200, json={"total": total, "jobs": rows}, request=httpx.Request("GET", url))


def newest_first(days_old: list[int]) -> list[dict]:
    """Rows newest first: one row for each age in days."""
    return [{"id": i, "title": f"R{i}", "posted": (TODAY - timedelta(days=d)).isoformat()}
            for i, d in enumerate(days_old)]


# --- the list is asked for what is new -----------------------------------------------------------------------------


# five pages of two rows: pages 1 and 2 hold what is new (0 to 3 days old), page 3 is all older than 3 days
AGES = [0, 1, 2, 3, 5, 6, 8, 9, 12, 20]


async def test_between_full_reads_a_list_that_is_newest_first_is_read_down_to_the_first_page_that_is_all_older():
    feed = Feed(newest_first(AGES), 2)
    found = await feed_read.read_board(feed, parsed(newest_first=True), {"slug": "a"}, who=WHO, hosts=HOSTS,
                                       ask=Ask(None, new_days=4), now=NOW)
    assert feed.asked == [1, 2, 3], "page 3 is the first page all older than 4 days: nothing after it is read"
    assert [p["ext_id"] for p in found.postings] == ["0", "1", "2", "3", "4", "5"]
    assert found.asked is not None and found.asked.new_only, "it asked only for what is new: nothing is closed by it"
    assert not found.truncated


async def test_a_full_read_of_a_list_that_is_newest_first_reads_every_page():
    for ask in (None, Ask(None)):
        feed = Feed(newest_first(AGES), 2)
        found = await feed_read.read_board(feed, parsed(newest_first=True), {"slug": "a"}, who=WHO, hosts=HOSTS,
                                           ask=ask, now=NOW)
        assert feed.asked == [1, 2, 3, 4, 5] and len(found.postings) == 10
        assert found.asked is None, "the whole board was read: it can close what it did not list"


async def test_a_page_with_a_posting_that_gives_no_day_does_not_end_the_read():
    ages = newest_first(AGES)
    ages[4]["posted"] = None  # page 3 holds one older posting and one with no day
    feed = Feed(ages, 2)
    await feed_read.read_board(feed, parsed(newest_first=True), {"slug": "a"}, who=WHO, hosts=HOSTS,
                               ask=Ask(None, new_days=4), now=NOW)
    assert feed.asked == [1, 2, 3, 4], "page 3 is not all older, page 4 is"


async def test_a_list_not_declared_newest_first_is_read_whole_whatever_is_asked():
    feed = Feed(newest_first(AGES), 2)
    found = await feed_read.read_board(feed, parsed(), {"slug": "a"}, who=WHO, hosts=HOSTS,
                                       ask=Ask(None, new_days=4), now=NOW)
    assert feed.asked == [1, 2, 3, 4, 5] and found.asked is None


def test_newest_first_goes_with_a_posted_field():
    with pytest.raises(ValueError, match="posted"):
        feed_schema.check({"kind": "request", "url": "https://feeds.example.test/x?p={page}", "items": "jobs",
                           "fields": {"ext_id": "id", "title": "title"},
                           "paging": {"param": "page", "size": 2, "newest_first": True}}, HOSTS)


def test_a_runbook_that_declares_its_list_newest_first_is_asked_for_what_is_new():
    declared = [a for a in adapters.ADAPTERS.values()
                if isinstance(a, FeedAdapter) and a.feed.paging and a.feed.paging.newest_first]
    assert declared, "a board of thousands that is listed newest first declares it"
    assert all(a.filters for a in declared)
    assert all(not a.filters for a in adapters.ADAPTERS.values()
               if isinstance(a, FeedAdapter) and not (a.feed.paging and a.feed.paging.newest_first))


# --- the plan is sized from the list's own total, and a cut read keeps what it read ------------------------------


@pytest.fixture
def night(monkeypatch):
    """A night of one hour, planned for one board of a job system from 8 requests (what a read cut short stored)."""
    made = groups.Night("n", window_seconds=3600.0)
    made.expect(GROUP, 1, last_requests=8, last_boards=1)
    monkeypatch.setattr(groups, "ACTIVE", made)
    monkeypatch.setattr(groups, "group_of_host", lambda host: GROUP)
    monkeypatch.setattr(groups, "is_system", lambda group: group == GROUP)
    return made


async def test_a_board_is_planned_from_the_pages_its_own_list_states_not_from_a_cut_reads_count(night):
    rows = [{"id": i, "title": f"R{i}", "posted": TODAY.isoformat()} for i in range(2183)]
    feed = Feed(rows, 25)
    at_page: dict[int, tuple[int, float | None]] = {}
    pacer = night.pacer(GROUP)
    feed.hook = lambda page: at_page.setdefault(page, (pacer.left, pacer.mean_gap(night.began)))
    planned = night.pacer(GROUP).left
    assert planned < 20, "8 stored requests, padded"
    await feed_read.read_board(feed, parsed(size=25), {"slug": "a"}, who=WHO, hosts=HOSTS)
    left, gap = at_page[2]
    assert left >= 87, "88 pages in the list: 87 are still to come after the first"
    assert gap == pytest.approx(3600.0 / 87, rel=0.05)


async def test_a_read_whose_time_runs_out_between_pages_keeps_the_rows_it_read_and_closes_nothing(night):
    rows = [{"id": i, "title": f"R{i}", "posted": TODAY.isoformat()} for i in range(100)]
    feed = Feed(rows, 25, fail_at=3)
    found = await feed_read.read_board(feed, parsed(size=25), {"slug": "a"}, who=WHO, hosts=HOSTS)
    assert len(found.postings) == 50 and found.truncated
    assert found.note and "time allowed" in found.note


async def test_a_read_whose_time_ran_out_before_its_first_page_is_still_a_late_read():
    with pytest.raises(TurnLate):
        await feed_read.read_board(Feed([], 25, fail_at=1), parsed(size=25), {"slug": "a"}, who=WHO, hosts=HOSTS)


# --- a list that shifted while it was read -------------------------------------------------------------------------


async def test_a_last_page_that_repeats_rows_when_the_total_is_reached_to_within_a_page_is_the_end_not_a_cut():
    rows = [{"id": i, "title": f"R{i}", "posted": TODAY.isoformat()} for i in range(20)]
    feed = Feed(rows, 10, total=23, pages={1: rows[:10], 2: rows[10:], 3: rows[17:]})
    found = await feed_read.read_board(feed, parsed(size=10, counts="kept"), {"slug": "a"}, who=WHO, hosts=HOSTS)
    assert len(found.postings) == 20 and feed.asked == [1, 2, 3]
    assert not found.truncated and found.note is None


async def test_a_repeated_page_far_from_the_total_is_still_a_runaway():
    rows = [{"id": i, "title": f"R{i}", "posted": TODAY.isoformat()} for i in range(10)]
    feed = Feed(rows, 10, total=100, pages={1: rows, 2: rows})
    found = await feed_read.read_board(feed, parsed(size=10, counts="kept"), {"slug": "a"}, who=WHO, hosts=HOSTS)
    assert found.truncated and found.note and "repeated" in found.note

