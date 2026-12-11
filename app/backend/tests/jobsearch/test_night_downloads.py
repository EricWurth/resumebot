"""The night counts what it downloads (the owner, 2026-11-27: "yes count plain reads too"; docs/PRD.md 28.8c): the
plain reads' requests and the bytes as sent over the wire, the page browser's page loads and the bytes of its answers,
one line in the night's summary. Fakes only: a mock transport, a fake answer, no network, no browser."""

import gzip
from types import SimpleNamespace

import httpx

from app.jobsearch.browser.camoufox import PageDriver
from app.jobsearch.fetch import polite, refusal_log, traffic
from app.jobsearch.missions import boards_night


def test_nothing_downloaded_says_nothing():
    assert traffic.line() is None
    assert boards_night._with_downloads("Read 1 employer board.") == "Read 1 employer board."


async def test_a_plain_read_counts_one_request_and_its_compressed_bytes():
    body = gzip.compress(b"x" * 50_000)

    class Wire(httpx.AsyncByteStream):  # a stream, as a real transport gives: its bytes are counted as they arrive
        async def __aiter__(self):
            yield body

    def handle(request):
        return httpx.Response(200, stream=Wire(), headers={"Content-Encoding": "gzip"})

    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    got = await fetch._exchange("GET", "https://plain.example/jobs", {}, {}, 1_000_000)
    assert len(got.content) == 50_000, "the reader still gets the decoded body"
    assert traffic._plain == [1, len(body)], "the wire's bytes, not the 50,000 decoded ones"
    assert "1 plain request, " in traffic.line() and "compressed" in traffic.line()


async def test_a_304_is_a_request_with_its_few_bytes():
    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(304))),
                           per_host_seconds=0)
    await fetch._exchange("GET", "https://plain.example/jobs", {"If-None-Match": '"a"'}, {}, 1_000_000)
    assert traffic._plain == [1, 0]
    assert "1 plain request, 0 bytes (as sent over the wire, compressed), 1 came back unchanged" in traffic.line()


async def test_every_request_through_the_fetcher_counts_and_a_ping_is_none():
    fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=b"abc"))), per_host_seconds=0)
    await fetch._exchange("GET", "https://plain.example/jobs", {}, {}, 1000)
    await fetch._exchange("GET", "https://plain.example/a", {}, {}, 1000)
    assert traffic._plain == [2, 6], "a client that says no wire count gives the decoded one"


async def test_a_page_browser_answer_counts_the_browsers_own_size_else_its_content_length():
    async def sizes():
        return {"responseBodySize": 900, "responseHeadersSize": 100}

    sized = SimpleNamespace(request=SimpleNamespace(sizes=sizes), headers={"content-length": "5"})

    async def broken():
        raise RuntimeError("the browser would not say")

    unsized = SimpleNamespace(request=SimpleNamespace(sizes=broken), headers={"content-length": "250"})
    silent = SimpleNamespace(request=SimpleNamespace(sizes=broken), headers={})
    for answer in (sized, unsized, silent):
        await PageDriver._count_bytes(answer)
    assert traffic._pages == [0, 1250]


def test_the_line_names_both_counts_and_their_basis():
    traffic.plain_request()
    traffic.plain_bytes(2_500_000)
    traffic.page_load()
    traffic.page_load()
    traffic.page_bytes(12_345)
    assert traffic.line() == ("Downloaded tonight: 1 plain request, 2.5 MB (as sent over the wire, compressed); "
                              "2 page loads in the page browser, 12.3 KB (at least, as the browser counted it).")
    assert boards_night._with_downloads("Read 1 employer board.").endswith("\n" + traffic.line())


def test_the_counts_begin_again_with_a_new_search_day():
    refusal_log.new_night("2026-11-27")
    traffic.plain_request()
    refusal_log.new_night("2026-11-27")  # the same day: kept
    assert traffic._plain[0] == 1
    refusal_log.new_night("2026-11-28")
    assert traffic.line() is None


def test_the_line_can_be_built_from_the_days_figures_instead_of_this_process_counters():
    day = {"plain_requests": 423, "plain_bytes": 2_500_000, "plain_unchanged": 5, "page_loads": 1, "page_bytes": 12_345}
    assert traffic.line(day) == ("Downloaded tonight: 423 plain requests, 2.5 MB (as sent over the wire, compressed), "
                                 "5 came back unchanged; 1 page load in the page browser, 12.3 KB (at least, as the "
                                 "browser counted it).")
    assert traffic.line({}) is None


async def test_the_nights_downloads_survive_an_engine_restart(js, monkeypatch):
    """Found 2026-12-08 (bug hunt 19): the sentence read this process's counters, so a restart in the night dropped
    what the first process had downloaded (975 boards read, '12 page loads' said)."""
    from datetime import UTC, datetime

    from app.jobsearch.fetch import day_counts
    from app.jobsearch.work import day_tally, hours
    from tests.support import OWNER, pin_clock

    now = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
    pin_clock(monkeypatch, now, "UTC")
    day_tally.reset()
    day_counts.reset()
    try:
        day_tally.add(hours.day_of(now), "plain_requests", 423)  # the first process's, stored before the restart
        day_tally.add(hours.day_of(now), "plain_bytes", 3_000_000)
        await day_tally.flush(OWNER)
        day_tally.reset()  # the restart: nothing pending in this process
        await day_counts.carry(OWNER, now)
        traffic.page_load()  # this process, after the restart: 1 page load
        words = boards_night._with_downloads("Read 975 boards.")
        assert "423 plain requests, 3.0 MB" in words and "1 page load in the page browser" in words
    finally:
        day_tally.reset()
        day_counts.reset()
