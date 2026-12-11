"""Whose fault a failed read was, for exceptions: one row per exception, pinned as 2.47.0 behaved (docs/PRD.md 28.5,
29.4). Each row says the kind the failure is classed as (`fetch_kind`), whether it is the site saying no and counted
as a refusal, whether the failure breaks the skill, and whether the round and the try are charged. The rows are pinned
through `fault.judge`; the wrappers (`postings.fault_kind`, `site_check.site_refused`, `site_check.site_down`) are
one-line reads of it, pinned by their own callers' tests.
Made-up exceptions only; no network."""

import asyncio

import httpx
import pytest
from process_engine.errors import EngineError
from process_engine.live import DriveFailed
from sqlalchemy.exc import SQLAlchemyError

from app.errors import Busy
from app.jobsearch import adapters
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser.code import BrowserUnavailable, PageCrashed
from app.jobsearch.browser.recipes import page_run
from app.jobsearch.fetch import fault, groups, polite
from app.jobsearch.postings import index as postings
from app.jobsearch.states import FetchKind
from app.jobsearch.work import availability
from app.sites import refusals, skills

REQUEST = httpx.Request("GET", "https://board.example.test/jobs")


def _status_error(code: int) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError("answered", request=REQUEST, response=httpx.Response(code, request=REQUEST))


def _adapter(status: int | None):
    return lambda: adapters.AdapterError("answered", status)


K = FetchKind
#: id: (how to make it, whose, fetch_kind, charges_round, uses_try, counts_as_refusal)
ROWS: dict[str, tuple] = {
    "Refused": (lambda: polite.Refused("x"), "SITE_REFUSED", K.REFUSED, True, True, True),
    "RobotsRefused": (lambda: polite.RobotsRefused("x"), "SITE_REFUSED", K.REFUSED, True, True, True),
    "Rested": (lambda: polite.Rested("x"), "SITE_LIMITED", K.NETWORK, False, False, False),
    "TurnLate": (lambda: polite.TurnLate("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "ScanFirst": (lambda: polite.ScanFirst("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "OwnConnectionDown": (lambda: polite.OwnConnectionDown("x"), "OUR_LINE", K.NETWORK, False, False, False),
    "EarlierRefusal": (lambda: polite.EarlierRefusal("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "RunbookMissing": (lambda: polite.RunbookMissing("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "HeldRest": (lambda: polite.HeldRest("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "PageOnlyHost": (lambda: polite.PageOnlyHost("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "Stopped": (lambda: polite.Stopped("x"), "OUR_BUSY", K.NETWORK, False, False, False),
    "NotPublic": (lambda: polite.NotPublic("x"), "OUR_CODE", K.REFUSED, True, True, False),
    "ExemptRefused": (lambda: polite.ExemptRefused("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "TooLarge": (lambda: polite.TooLarge("x"), "UNKNOWN", K.NETWORK, True, True, False),
    "NightBusy": (lambda: groups.NightBusy("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "TurnTimeUp": (lambda: groups.TurnTimeUp("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "ScanHasIt": (lambda: groups.ScanHasIt("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "Busy": (lambda: Busy("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "SQLAlchemyError": (lambda: SQLAlchemyError("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "EngineError": (lambda: EngineError("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "CancelledError": (lambda: asyncio.CancelledError(), "OUR_CODE", K.NETWORK, False, True, False),
    "TimeoutError": (lambda: TimeoutError("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "OSError": (lambda: OSError("x"), "OUR_CODE", K.NETWORK, False, True, False),
    # the process engine's own driver raises it, never a read: no read reaches `fault_kind` with one
    "DriveFailed": (lambda: DriveFailed("x"), "OUR_CODE", K.NETWORK, False, True, False),
    "BrowserUnavailable": (lambda: BrowserUnavailable("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "PageCrashed": (lambda: PageCrashed("x"), "UNKNOWN", K.SHAPE, True, True, False),
    "AdapterError 404": (_adapter(404), "SITE_GONE", K.GONE, True, False, False),
    "AdapterError 403": (_adapter(403), "SITE_REFUSED", K.REFUSED, True, True, False),
    "AdapterError 401": (_adapter(401), "SITE_REFUSED", K.REFUSED, True, True, False),
    "AdapterError 400": (_adapter(400), "SITE_REFUSED", K.REFUSED, True, True, False),
    "AdapterError 429": (_adapter(429), "SITE_LIMITED", K.NETWORK, False, False, False),
    "AdapterError 408": (_adapter(408), "SITE_DOWN", K.NETWORK, False, False, False),
    "AdapterError 425": (_adapter(425), "SITE_DOWN", K.NETWORK, False, False, False),
    "AdapterError 500": (_adapter(500), "SITE_DOWN", K.NETWORK, False, False, False),
    "AdapterError 503": (_adapter(503), "SITE_DOWN", K.NETWORK, False, False, False),
    "AdapterError 200": (_adapter(200), "SITE_CHANGED", K.SHAPE, True, True, False),
    "AdapterError None": (_adapter(None), "SITE_CHANGED", K.SHAPE, True, True, False),
    "ReadTimeout": (lambda: httpx.ReadTimeout("x"), "SITE_DOWN", K.NETWORK, False, False, False),
    "ConnectError": (lambda: httpx.ConnectError("x"), "SITE_DOWN", K.NETWORK, False, False, False),
    "RemoteProtocolError": (lambda: httpx.RemoteProtocolError("x"), "SITE_DOWN", K.NETWORK, False, False, False),
    "HTTPStatusError 503": (lambda: _status_error(503), "SITE_DOWN", K.NETWORK, False, False, False),
    "HTTPStatusError 404": (lambda: _status_error(404), "UNKNOWN", K.NETWORK, True, True, False),
    "TooManyRedirects": (lambda: httpx.TooManyRedirects("x"), "UNKNOWN", K.NETWORK, True, True, False),
    "DecodingError": (lambda: httpx.DecodingError("x"), "UNKNOWN", K.NETWORK, True, True, False),
    "UnsupportedProtocol": (lambda: httpx.UnsupportedProtocol("x"), "UNKNOWN", K.NETWORK, True, True, False),
    "bare Exception": (lambda: Exception("x"), "UNKNOWN", K.SHAPE, True, True, False),
}


def _refused_subclasses() -> set[type]:
    found: set[type] = set()
    todo = [polite.Refused]
    while todo:
        for sub in todo.pop().__subclasses__():
            if sub not in found and sub.__module__.startswith("app."):  # a class a test defines is not one of ours
                found.add(sub)
                todo.append(sub)
    return found


def test_every_refused_subclass_has_a_row():
    named = {type(ROWS[name][0]()) for name in ROWS}
    missing = {c.__name__ for c in _refused_subclasses() if c not in named}
    assert not missing, f"a Refused subclass with no row in the table: {sorted(missing)}"


@pytest.mark.parametrize("name", ROWS)
def test_the_classifier_says_what_the_table_says(name):
    make, whose, kind, charges, uses_try, counts = ROWS[name]
    verdict = fault.judge(make())
    assert verdict.whose is fault.Whose[whose]
    assert verdict.fetch_kind == kind
    assert verdict.charges_round is charges
    assert verdict.uses_try is uses_try
    assert verdict.counts_as_refusal is counts
    assert verdict.breaks_skill is (kind in postings.BREAKS)
    assert verdict.why


def test_every_refused_subclass_says_whose_fault_it_is_itself():
    bare = {c.__name__ for c in [polite.Refused, *_refused_subclasses()] if "whose" not in vars(c)}
    assert not bare, f"a Refused subclass that does not declare `whose`: {sorted(bare)}"


@pytest.mark.parametrize("name, no_answer", [
    ("Refused", False), ("RobotsRefused", False), ("NotPublic", False), ("Rested", True), ("TurnLate", True),
    ("ScanFirst", True), ("Stopped", True), ("HeldRest", True), ("OwnConnectionDown", True), ("EarlierRefusal", True),
    ("RunbookMissing", True), ("PageOnlyHost", True)])
def test_a_refusal_the_app_made_itself_is_no_answer_of_the_site(name, no_answer):
    assert fault.judge(ROWS[name][0]()).no_answer is no_answer


# --- status evidence (docs/PRD.md 28.5, 29.4): what an answer's status says, and what ended a Claude read ---------

S = fault.Status
#: id: (evidence, whose, fetch_kind, counts_as_refusal, charges_round, uses_try)
STATUS_ROWS: dict[str, tuple] = {
    "404": (S(404), "SITE_GONE", K.GONE, False, True, False),
    "bare 403 on a posting": (S(403, posting=True), "SITE_GONE", K.GONE, False, True, False),
    "403 on a posting with a bot check": (S(403, posting=True, bot_check=True), "SITE_REFUSED", K.REFUSED, True, True,
                                          True),
    "403 on a listing": (S(403, listing=True), "SITE_REFUSED", K.REFUSED, True, True, True),
    "403 with a bot check": (S(403, bot_check=True), "SITE_REFUSED", K.REFUSED, True, True, True),
    "401": (S(401), "SITE_REFUSED", K.REFUSED, False, True, True),
    "429": (S(429), "SITE_LIMITED", K.NETWORK, False, False, False),
    "999": (S(999), "SITE_LIMITED", K.NETWORK, False, False, False),
    "408": (S(408), "SITE_DOWN", K.NETWORK, False, False, False),
    "425": (S(425), "SITE_DOWN", K.NETWORK, False, False, False),
    "500": (S(500), "SITE_DOWN", K.NETWORK, False, False, False),
    "503": (S(503), "SITE_DOWN", K.NETWORK, False, False, False),
    "400": (S(400), "SITE_REFUSED", K.REFUSED, True, True, True),
    "200": (S(200), "SITE_CHANGED", K.SHAPE, False, True, True),
    "no status": (S(None), "SITE_CHANGED", K.SHAPE, False, True, True),
}


@pytest.mark.parametrize("name", STATUS_ROWS)
def test_a_status_is_judged_as_the_table_says(name):
    evidence, whose, kind, counts, charges, uses_try = STATUS_ROWS[name]
    verdict = fault.judge(evidence)
    assert verdict.whose is fault.Whose[whose]
    assert (verdict.fetch_kind, verdict.counts_as_refusal, verdict.charges_round, verdict.uses_try) == (
        kind, counts, charges, uses_try)


@pytest.mark.parametrize("code", [401, 403, 404, 429, 500, 503, 200])
def test_an_adapter_error_and_a_skill_error_are_judged_by_their_status_and_count_nothing(code):
    # the answer, not the exception, said no: the counting of refusals stays in `host_stops`
    said = fault.judge(S(code, listing=True))
    for error in (adapters.AdapterError("x", code), skills.SkillError("x", code)):
        verdict = fault.judge(error)
        assert verdict.whose is said.whose and verdict.fetch_kind == said.fetch_kind
        assert verdict.counts_as_refusal is False


def test_a_skill_error_with_no_status_is_a_changed_site_as_before():
    verdict = fault.judge(skills.SkillError("the recipe reads nothing"))
    assert (verdict.fetch_kind, verdict.charges_round, verdict.uses_try) == (K.SHAPE, True, True)


#: Reason value: whose; every member of `availability.Reason` is here, so a new one fails the test below
ENDED_ROWS = {"usage": "CLAUDE", "paused": "OWNER", "peak": "OWNER", "day": "OWNER", "restarting": "OUR_BUSY",
              "absent": "OUR_BUSY"}


def test_every_reason_claude_may_not_work_has_a_row():
    assert {r.value for r in availability.Reason} == set(ENDED_ROWS)


@pytest.mark.parametrize("reason", list(availability.Reason))
def test_a_read_that_ended_for_a_reason_is_judged_by_whose_reason_it_is(reason):
    verdict = fault.judge(fault.Ended(reason))
    assert verdict.whose is fault.Whose[ENDED_ROWS[reason.value]]
    assert (verdict.fetch_kind, verdict.charges_round, verdict.uses_try, verdict.counts_as_refusal) == (
        K.NETWORK, False, False, False)
    assert verdict.breaks_skill is False


def test_the_page_browser_reads_a_page_status_by_the_verdict():
    def page(status, html="<p>jobs</p>", check=False):
        return browser_code.Page("https://board.example.test/jobs/1", status, html, check)

    ask = "https://board.example.test/jobs/1"
    for limited in (429, 999):
        assert browser_code._refusal(page(limited), ask)["note"].endswith("so it rests")
    assert "bot check" in browser_code._refusal(page(403, check=True), ask)["note"]
    for quiet in (403, 404, 401, 500, 200):  # a bare 403 is the posting gone, no refusal (PRD 28.5)
        assert browser_code._refusal(page(quiet), ask) is None


class _Guard:
    def __init__(self, statuses):
        self.table = refusals.Table(statuses=statuses)

    async def halt(self, status, why, final=None):
        return RuntimeError(f"halted {status}")


async def test_a_401_in_a_page_read_still_halts_the_host_by_the_learned_table():
    guard = _Guard(dict(refusals.DEFAULT_STATUSES))
    halted = await page_run._refused(guard, "board.example.test", 401)
    assert str(halted) == "halted 401"
    rested = await page_run._refused(guard, "board.example.test", 429)
    assert isinstance(rested, skills.SkillError) and rested.status == 429
    assert fault.judge(rested).whose is fault.Whose.SITE_LIMITED


# --- the words a browser session hands back (`fault.Note`) ------------------------------------------------------------

W = fault.Whose


@pytest.mark.parametrize(("text", "ping", "whose"), [
    ("a Cloudflare bot check", None, W.SITE_REFUSED),
    ("HTTP 403 forbidden: a CAPTCHA", None, W.SITE_REFUSED),
    ("the page answered 403", None, W.SITE_GONE),
    ("HTTP 429 too many requests", None, W.SITE_LIMITED),
    ("HTTP 503 service unavailable", None, W.SITE_DOWN),
    ("the connection was closed twice", None, W.SITE_DOWN),
    ("Target.createTarget: the tab would not open", None, W.OUR_CODE),
    ("a browser tab timed out", None, W.OUR_CODE),  # our own browser failing wins over the word "timed out"
    ("a CAPTCHA", "own", W.OUR_LINE),  # the ping says our own connection is down, whatever the page said
    ("a page that did not load", "down", W.SITE_DOWN),
    ("Target.createTarget: the tab would not open", "down", W.OUR_CODE),
    ("a page that did not load", None, W.SITE_REFUSED),
])
def test_the_words_of_a_failed_page_are_judged_in_the_order_the_hand_back_asked(text, ping, whose):
    assert fault.judge(fault.Note(text, ping)).whose is whose


def test_a_note_says_the_same_as_the_deciders_that_read_it_before():
    from app.jobsearch.fetch import host_stops

    for text in ("HTTP 429 too many requests", "HTTP 503 service unavailable", "the page answered 403",
                 "Target.createTarget failed", "a Cloudflare bot check", "we use cookies", "403 and a CAPTCHA"):
        said = fault.judge(fault.Note(text)).whose
        assert (said is W.SITE_LIMITED) == (host_stops.is_rate_limit(text))
        assert (said is W.SITE_GONE) == host_stops.is_bare_403(text)
        if host_stops.is_site_down(text):
            assert said in (W.SITE_DOWN, W.OUR_CODE)
    assert host_stops.REFUSAL_NAMED is fault.REFUSAL_NAMED and host_stops.REAL_STOP is fault.REAL_STOP
