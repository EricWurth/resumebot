"""A job system's posting is read in two tiers (the owner, 2026-11-21: "its a tier system. its 'try the API if we think
we have it' if it doesn't work for some reason, fall back to the browser"): the job system's own answer first, whatever
browser is chosen, then the page in the chosen browser (Camoufox by default). A refusal or a rest of the host is no
reason to try the other tier. Fake job system, fake browser: no network."""
# ruff: noqa: F811  (the imported `no_browser` fixture is asked for by name)

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from app.jobsearch.fetch import polite
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import (
    BARE_PAGE,
    CAREERS,
    _sourced,
    no_browser,  # noqa: F401  (the fixture: the app's browser is a stand-in)
    posting_page,
    serve,
)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import POSTING_WORDS

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0001"
LINK = CAREERS.format(n=1)
HOST = "careers.northwind1.test"
#: The page browser's own load, kept before the `no_browser` stand-in takes its place.
REAL_OPEN_PAGE = browser_code.open_page


def _a_job_system(monkeypatch, answer) -> list[int]:
    """The link is a job system's posting whose own answer is `answer` (a dict, or an exception to raise)."""
    calls: list[int] = []

    async def detail(_fetch, _parts, _posting):
        calls.append(1)
        if isinstance(answer, Exception):
            raise answer
        return answer

    stub = SimpleNamespace(read=SimpleNamespace(reader=SimpleNamespace(detail=detail), board=SimpleNamespace(parts=()),
                                                posting="1"),
                           reader=object(), system="a-system", board=None)
    real = browser_code.ats.parse
    monkeypatch.setattr(browser_code.ats, "parse", lambda url: stub if url == LINK else real(url))
    return calls


def _job() -> browser_code.Job:
    return browser_code.Job("i", "read", LINK, HOST, "Programs Director 1", False)


async def _turn():
    return None


async def test_the_job_systems_own_answer_is_the_text_under_camoufox_and_no_browser_is_opened(monkeypatch, no_browser):
    _a_job_system(monkeypatch, {"text": POSTING_WORDS})
    got = await browser_code.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT and "Five years of programs experience" in got["text"]
    assert no_browser.asked == [], "the first tier answered: no page was opened"


async def test_when_the_job_systems_answer_fails_the_page_is_read_in_the_chosen_browser(monkeypatch, no_browser):
    _a_job_system(monkeypatch, {})  # an answer with no text
    no_browser.shown[LINK] = browser_code.Page(LINK, 200, posting_page())
    got = await browser_code.read_by_code(_job(), frozenset(), _turn)
    assert got is not None and got["result"] == bp.TEXT and "Five years of programs experience" in got["text"]
    assert no_browser.asked == [LINK]


async def test_a_refusal_of_the_host_in_the_first_tier_opens_no_browser_and_uses_no_try(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    _a_job_system(monkeypatch, polite.Rested("the host rests until the next off hours"))
    no_browser.shown[LINK] = browser_code.Page(LINK, 200, posting_page())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert no_browser.asked == [], "no fallback around a refusal"
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert "rests until the next off hours" in row.last_note


async def test_when_both_tiers_fail_one_settle_carries_both_reasons_and_the_log_the_host_and_note(
        js, monkeypatch, no_browser, caplog):
    await browser_world(extra_sites=False)
    await _sourced(1)
    _a_job_system(monkeypatch, {})
    serve(monkeypatch, {LINK: (200, BARE_PAGE)})
    no_browser.shown[LINK] = browser_code.Page(LINK, 200, BARE_PAGE)
    with caplog.at_level(logging.INFO, logger=browser_code.log.name):
        assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.last_result, row.tries) == ("unreadable", 1), "one counted try"
    assert "the job system's own answer gave no whole text" in row.last_note
    assert "the page in the app's browser showed no whole text" in row.last_note
    settled = [r.getMessage() for r in caplog.records if "settled by code" in r.getMessage()]
    assert len(settled) == 1 and HOST in settled[0] and "showed no whole text" in settled[0]


async def test_a_browser_that_was_not_there_after_the_first_tier_failed_uses_no_try(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    _a_job_system(monkeypatch, {})  # no page shown: the stand-in browser is unavailable
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)


async def test_the_page_browsers_load_waits_for_the_pages_text_to_fill_before_reading(monkeypatch):
    waits: list[float] = []
    lengths = iter([0, 0, 120, 900, 900])
    asked: list[str] = []

    class Driver:
        async def navigate(self, tab, url, *, bodies=False):
            return cf.Navigated(200, url, [], None, False)

        async def scroll(self, tab, fraction, rng=None):
            return True

        async def evaluate(self, tab, expression):
            asked.append(expression)
            if "innerText" in expression:
                return next(lengths)
            return "<html>" + "x" * 900 + "</html>"

    async def sleep(seconds):
        waits.append(seconds)

    driver = Driver()

    class Shared:
        def tab(self, _host):
            return _Tab()

    class _Tab:
        async def __aenter__(self):
            return driver, SimpleNamespace()

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(cf, "shared", lambda: Shared())
    monkeypatch.setattr(browser_code, "sleep", sleep)
    page = await REAL_OPEN_PAGE(LINK)
    assert page.html.startswith("<html>")
    lengths_asked = [e for e in asked if "innerText" in e]
    assert len(lengths_asked) == 4, "asked until 400 characters showed"
    assert waits[0] == browser_code.SETTLE_SECONDS


def test_the_reads_that_fell_to_unreadable_on_the_job_systems_note_come_back_and_no_other_item_does(
        tmp_path, schema_template):
    import importlib.util
    import shutil
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text


    note = "the job system's own answer gave no whole text (nothing whole came of it); its postings are read by code"
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0180_job_system_reads_again.py"
    spec = importlib.util.spec_from_file_location("migration_0180", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    shutil.copyfile(schema_template, tmp_path / "a.db")
    engine = create_engine(f"sqlite:///{(tmp_path / 'a.db').as_posix()}")
    with engine.begin() as connection:
        for n, (kind, state, tries, said) in enumerate((
                ("read", "waiting", 1, note), ("read", "stuck", 3, note),
                ("read", "waiting", 1, "the page could not be read in full"), ("listing", "waiting", 1, note))):
            connection.execute(text(
                "INSERT INTO js_browser_items (id, owner, kind, target, state, tries, last_result, last_note, next_at, "
                "created_at, domain, priority) VALUES (:id, 'o', :kind, :id, :state, :tries, 'unreadable', :said, "
                "'2099-01-01 00:00:00', '2026-11-20 00:00:00', 'd', 1)"),
                {"id": f"{n:032x}", "kind": kind, "state": state, "tries": tries, "said": said})
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
        rows = connection.execute(text(
            "SELECT kind, state, tries, last_result, next_at FROM js_browser_items ORDER BY id")).all()
    assert [tuple(r[:4]) for r in rows] == [("read", "waiting", 0, None), ("read", "waiting", 0, None),
                                            ("read", "waiting", 1, "unreadable"),
                                            ("listing", "waiting", 1, "unreadable")]
    assert rows[0][4] < "2099", "due now"
