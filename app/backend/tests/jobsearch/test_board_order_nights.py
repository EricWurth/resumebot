"""Boards are drawn at random, weighted by nights since last read (PRD 28.17): the boards unread longer are more
likely to come first, so a job system whose night covers only part of its boards rotates through all of them. Made-up
boards; the draws are seeded."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.jobsearch.fetch import groups
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import site_reads

NOON = datetime(2026, 11, 24, 17, 0, tzinfo=UTC)


def _board(name: str, nights_ago: int | None):
    at = None if nights_ago is None else NOON - timedelta(days=nights_ago)
    return SimpleNamespace(name=name, fetched_at=at)


def _nights(b) -> float:
    return postings.nights_unread(b, NOON)



NIGHTS_TO_COVER = 6


def _lead_share(boards, first_name: str, keys: int = 400, unread=lambda _: False) -> float:
    wins = sum(groups.Night(f"k{k}").order("g", boards, unread, _nights)[0].name == first_name for k in range(keys))
    return wins / keys


def test_the_same_night_gives_the_same_order_twice_and_another_night_another():
    boards = [_board(f"b{i}", i + 1) for i in range(10)]
    first = groups.Night("n1").order("g", boards, lambda _: False, _nights)
    again = groups.Night("n1").order("g", boards, lambda _: False, _nights)
    other = groups.Night("n2").order("g", boards, lambda _: False, _nights)
    assert [b.name for b in first] == [b.name for b in again]
    assert [b.name for b in first] != [b.name for b in other]


def test_a_board_unread_ten_nights_leads_one_unread_a_night_more_often_but_not_always():
    # weights 11 and 2: P(first leads) = 11 / 13, about 85 percent
    share = _lead_share([_board("old", 10), _board("new", 1)], "old")
    assert 0.75 <= share <= 0.93


def test_a_never_read_board_weighs_the_cap():
    # weights CAP + 1 and 2 against a board read 40 nights ago, also capped: an even draw
    even = _lead_share([_board("never", None), _board("ancient", 40)], "never")
    assert 0.4 <= even <= 0.6
    assert groups.NIGHTS_CAP == 30
    # weights 31 and 2: about 94 percent
    assert _lead_share([_board("never", None), _board("new", 1)], "never") >= 0.88


def test_boards_left_unread_stay_ahead_of_read_ones_whatever_their_age():
    boards = [_board("fresh_a", None), _board("fresh_b", 1)] + [_board(f"old{i}", 20) for i in range(4)]
    for k in range(50):
        out = groups.Night(f"k{k}").order("g", boards, lambda b: b.name.startswith("fresh"), _nights)
        assert {b.name for b in out[:2]} == {"fresh_a", "fresh_b"}


def test_with_equal_weights_every_board_leads_at_least_once():
    boards = [_board(f"b{i}", 3) for i in range(5)]
    leaders = {groups.Night(f"k{k}").order("g", boards, lambda _: False, _nights)[0].name for k in range(200)}
    assert leaders == {b.name for b in boards}


def test_every_board_is_read_within_a_few_nights_when_a_night_covers_three_of_ten():
    boards = [_board(f"b{i}", None) for i in range(10)]
    read_on: dict[str, int] = {}
    for night in range(12):
        now = NOON + timedelta(days=night)
        unread = lambda b, at=now: postings.needs_a_read(b, at)  # noqa: E731
        age = lambda b, at=now: postings.nights_unread(b, at)  # noqa: E731
        order = groups.Night(f"n{night}").order("g", boards, unread, age)
        for b in order[:3]:
            b.fetched_at = now
            read_on[b.name] = night
        if night >= NIGHTS_TO_COVER:
            assert len(read_on) == 10, f"after night {night}, boards never read: {10 - len(read_on)}"


def test_without_nights_unread_the_order_is_the_old_unread_first_draw():
    items = [SimpleNamespace(n=i, u=i % 2 == 0) for i in range(8)]
    out = groups.Night("n1").order("g", items, lambda i: i.u)
    assert [i.u for i in out] == [True] * 4 + [False] * 4


def test_site_reads_order_draws_the_longer_unread_site_ahead_more_often(monkeypatch):
    monkeypatch.setattr(site_reads, "datetime", SimpleNamespace(now=lambda tz=None: NOON))
    ahead = 0
    for k in range(200):
        fresh = SimpleNamespace(employer=_board("a", 1), group_key="g")
        old = SimpleNamespace(employer=_board("b", 20), group_key="g")
        out = site_reads.ordered(groups.Night(f"k{k}"), [fresh, old])
        ahead += out.index(old) < out.index(fresh)
    assert 0.8 <= ahead / 200 <= 0.97  # weights 21 and 2: about 91 percent
