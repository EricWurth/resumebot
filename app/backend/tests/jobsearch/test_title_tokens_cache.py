"""`title_tokens` folds a title once per distinct title (2.x perf round 1, lane 1D): the browser queue's refresh
compares every followed title with every posting title, ~180k distinct titles in the strict and the loose form, so a
cache of 8,192 entries thrashed and the body ran 192,704 times for a plan. The cache holds the whole title set
(262,144 entries, about 130 MB when measured on the live shape of the data)."""

from app.jobsearch.employers import follow

N = 10_000


def _titles() -> list[tuple[str, str]]:
    return [(f"Role {i} Engineer (Remote)", f"Role {i} Engineer - Hybrid") for i in range(N)]


def test_titles_match_runs_the_body_once_per_distinct_title():
    follow.title_tokens.cache_clear()
    pairs = _titles()
    for a, b in pairs:
        follow.titles_match(a, b)
    first = follow.title_tokens.cache_info().misses
    for a, b in pairs:
        follow.titles_match(a, b)
    again = follow.title_tokens.cache_info().misses
    assert again == first, "the second pass folded titles again: the cache is too small for the title set"
    assert first <= 4 * N  # a, b, strict and loose of each pair, once


def test_the_cache_holds_the_whole_title_set():
    assert follow.title_tokens.cache_info().maxsize == 262_144
