"""Whose fault a failed read was, said once (docs/PRD.md 28.5 and 29.4). One door, `judge(evidence)`, answers with a
`Verdict`: who the fault is (`Whose`) and the five things callers decide by it: whether it counts as the site refusing
us, whether it breaks the site's skill, which kind of failed read it is (`FetchKind`), whether it charges a check's
round, and whether it uses up one of the learner's tries. It judges four kinds of evidence: an exception, a `Status`
(what an answer's HTTP status says), an `Ended` (why Claude's read did not run) and a `Note` (the words a browser
session or a recording handed back, and the ping of the site, if one was made). The table of what each `Whose`
means is the only place those consequences are written, and a row that is odd on purpose (a bad address in a
recipe is our own code's fault and still retires the skill) says so in `_OVERRIDES`.

Pure: no I/O, no session, no clock, and nothing imported from `polite`, which imports this. An exception class says
whose fault it is with a class attribute `whose`; the other exceptions are told apart here by what they are."""

import re
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, replace
from enum import StrEnum

import httpx

from app.jobsearch.states import FetchKind

#: The statuses of an answer that says "not now" (timeout, too early, too many requests), not "no": a try tomorrow.
NOT_NOW = (408, 425, 429)


@dataclass(frozen=True, slots=True)
class Status:
    """What an answer's status says. `posting`: the page is one posting's own page, where a bare 403 is the posting
    taken down (docs/PRD.md 28.5). `bot_check`: the page showed a bot check. `listing`: a listing or search page. None
    when the answer carried no status."""

    code: int | None
    posting: bool = False
    bot_check: bool = False
    listing: bool = False


@dataclass(frozen=True, slots=True)
class Ended:
    """Why a read that needed Claude did not run: a member of `work.availability.Reason`, or its value (this module
    imports nothing of the layers above it, and a test pins that every member has a row)."""

    reason: str


@dataclass(frozen=True, slots=True)
class Note:
    """The words a browser session (or the app's own recording) handed back with a failed page, and `ping`: what the one
    ping of the site said (`light_check`: "own" for the app's connection down, "down" for the site not answering), when
    one was made. The patterns that read the words are the ones `host_stops` always read; they are listed here once."""

    text: str | None
    ping: str | None = None


#: The ping's answers that say something (`light_check.OWN`, `light_check.DOWN`).
PING_OWN, PING_DOWN = "own", "down"

#: What a note says when the site only asked the app to slow down: a rest, not a stop.
RATE_LIMIT = re.compile(r"\b429\b|rate[- ]?limit|too many requests|slow(?:ing)? down|try again (?:later|in)", re.I)

#: What a note says when the app's own browser failed (a tab that would not open, a DevTools or connection error, a
#: timeout on our side): the site never answered, so it is neither a stop nor a rest.
OWN_FAILURE = re.compile(
    r"Target\.createTarget|DevTools|\bCDP\b|websocket|"
    r"\b(?:tab|tabs|browser)\b[^.;]{0,40}\b(?:did not|didn't|would not|wouldn't|could not|couldn't|cannot|"
    r"can't|won't|failed to|is not running|not running)\b|"
    r"\b(?:tab|browser)\b[^.;]{0,40}time(?:d)?[- ]?out", re.I)

#: What a note says when the site did not answer, or answered that it is down: a 5xx, a closed, refused or reset
#: connection, a timeout, a maintenance notice. Not a refusal.
SITE_DOWN = re.compile(
    r"\b(?:http|status|error|code)\W{0,3}5\d\d\b|\b5\d\d\W{1,3}(?:error|server|internal|bad|service|gateway)\b|"
    r"bad gateway|service unavailable|gateway time-?out|temporarily unavailable|maintenance|"
    r"\b(?:site|server|website)\b[^.;]{0,20}\b(?:is )?(?:down|offline|unreachable)\b|"
    r"ERR_(?:CONNECTION|TIMED_OUT|NAME_NOT_RESOLVED|EMPTY_RESPONSE|SSL|INTERNET)\w*|"
    r"connection (?:was )?(?:closed|refused|reset|timed out)|closed the connection|did not respond|not responding|"
    r"\btime(?:d)?[- ]?out\b", re.I)
#: What a note says when the page refused the visitor, whatever else it says about the connection.
REFUSAL_NAMED = re.compile(
    r"\b40[13]\b|captcha|forbidden|denied|\bbots?\b|\bhuman\b|\bautomat\w*|robots|security (?:check|verification)|"
    r"verify (?:that )?you|unusual (?:activity|traffic)|suspicious|just a moment|checking your browser|refus\w*|"
    r"turned? (?:\w+ )?away|\bblocked (?:us|the app)\b", re.I)

#: A connection our side could not make ("DevTools connection refused", ERR_CONNECTION_REFUSED): a network word, not a
#: page refusing the visitor, so it does not make an own-browser failure the site's (`_note`).
_CONNECTION_REFUSED = re.compile(r"connection[ _](?:was )?refused|ECONNREFUSED", re.I)

#: What a note says when a page answered 403 (`is_bare_403`).
BARE_403 = re.compile(r"\b403\b")

#: What a note says when all a session met was a cookie or consent banner (the owner, 2026-11-04: never a block): it
#: names one, and once what a banner does to a page ("a cookie notice blocked the page", "hides the posting") is taken
#: out, nothing in it is a real stop's word.
COOKIE_NOTICE = re.compile(
    r"\bcookies?\b|\bconsent\b|\bgdpr\b|\bccpa\b|tracking (?:choices|preferences)|"
    r"privacy (?:choices|preferences|settings)", re.I)
_BANNER = (r"(?:(?:cookies?|consent|gdpr|ccpa|privacy|tracking)[ -]+){1,3}"
           r"(?:notices?|banners?|walls?|pop-?ups?|dialogs?|dialogues?|overlays?|prompts?|bars?|messages?|modals?)")
_COVERS = r"(?:blocks?|blocked|blocking|covers?|covered|covering|hides?|hid|hidden|hiding|obscur(?:es|ed|ing))"
#: A banner doing what banners do to a page: "the cookie notice blocked the page", "blocked by a cookie banner".
BANNER_COVER = re.compile(
    rf"\b{_BANNER}\s+(?:(?:is|are|was|were|has|had|been|still|also|\w+ly)\s+){{0,2}}{_COVERS}\b|"
    rf"\b{_COVERS}\s+by\s+(?:an?\s+|the\s+)?{_BANNER}", re.I)
#: What a real refusal says, which a session that met one writes whatever else the page showed. It is a list of what a
#: refusal says, not of what a banner says, so it errs toward stopping: a missed stop makes the app keep going to a site
#: that refused it ("a refusal is a stop"), and a stop that was not needed is the cheaper mistake.
REAL_STOP = re.compile(
    r"captcha|\brobots?\b|\bbots?\b|\bhuman\b|\bautomat\w*|\bcrawl\w*|\bscrap(?:er|ers|ing)\b|"
    r"verify (?:that )?you|confirm (?:that )?you|prove you|are you a|press (?:and|&)? ?hold|"
    r"unusual (?:activity|traffic)|suspicious|abnormal|\bflagged\b|"
    r"denied|forbidden|prohibit\w*|not allowed|disallow\w*|robots\.txt|restricted|refus\w*|"
    r"turned? (?:\w+ )?away|unauthori[sz]ed|\bblock(?:s|ed|ing)?\b|\bban(?:s|ned|ning)?\b|\bblacklist\w*|"
    r"security (?:check|verification)|challenge|just a moment|checking your browser|attention required|"
    r"pardon our interruption|one more step|"
    r"incident|\bray id\b|reference (?:id|number)|support id|"
    r"cloudflare|akamai|imperva|incapsula|datadome|perimeterx|kasada|sucuri|shape security|"
    r"hcaptcha|turnstile|arkose|bot management|\byour ip\b|"
    r"sign(?:ed)?[- ]?in\b|log(?:ged)?[- ]?in\b|\bauthwall|\bsign up\b|\bjoin now\b|"
    r"\b[45]\d\d\b|\b999\b|rate[- ]?limit|too many requests|throttl\w*", re.I)



def rate_limit(note: str | None) -> bool:
    """Whether a note says the site only asked the app to slow down."""
    return bool(RATE_LIMIT.search(note or ""))


def own_failure(note: str | None) -> bool:
    """Whether a note says the app's own browser failed, not that the site refused."""
    return bool(OWN_FAILURE.search(note or ""))


def site_down(note: str | None) -> bool:
    """Whether a `blocked` note says the site is down or under maintenance (a 5xx page, a closed or refused
    connection, a timeout, a maintenance notice) and names no refusal. That is no refusal and no rest (the owner,
    2026-11-19: one site down "doesn't mean its broken forever"): the hand-back goes back as a plain failure, on the
    normal tries."""
    note = note or ""
    return (bool(SITE_DOWN.search(note)) and not REFUSAL_NAMED.search(_CONNECTION_REFUSED.sub(" ", note))
            and not rate_limit(note))


def bare_403(note: str | None) -> bool:
    """Whether a `blocked` note says the posting's page answered 403 and shows no bot check (no challenge, CAPTCHA or
    check page named, no rate limit): a posting taken down, not the site refusing the app (the owner, 2026-11-23: a 403
    counts against a site only when it shows a bot check or comes from a listing or search page; "Two postings being
    removed isn't a sign the site is blocking us."). The hand-back of a posting's page (`read`, `source`; never a
    `listing`'s list page) settles it as gone."""
    from app.jobsearch.fetch import bot_checks  # imported here: it reaches the fetcher, which imports this module

    note = note or ""
    return bool(BARE_403.search(note)) and not bot_checks.looks_like(note) and not rate_limit(note)


def cookie_notice(note: str | None) -> bool:
    """Whether a `blocked` note says only that a cookie or consent banner came up. That is no block: the session
    accepts the banner and reads on (`handback.hand_back` refuses the hand-back and says so), never a stop or a rest.
    A note with any word a real refusal uses, even beside a cookie one, is not (`REAL_STOP`); what a banner did to the
    page ("blocked the page") is taken out first (`BANNER_COVER`)."""
    note = note or ""
    return bool(COOKIE_NOTICE.search(note)) and not REAL_STOP.search(BANNER_COVER.sub(" ", note))


#: A board's own rate limit, besides 429.
BOARD_LIMIT = 999


class Whose(StrEnum):
    """Whose fault a failed read was. Not the stored string `sites.base.SITE_DOWN` and not the `host_stops` regex of
    that name: always import `Whose` and compare its members."""

    SITE_REFUSED = "site_refused"  # the site said no (robots.txt, a refusal)
    SITE_LIMITED = "site_limited"  # the site asked for a rest (a second 429, a soft limit)
    SITE_DOWN = "site_down"  # the site did not answer: a 5xx, a timeout, a closed connection
    SITE_GONE = "site_gone"  # the board or posting is not there
    SITE_CHANGED = "site_changed"  # the site answers in a shape the reader does not know
    OUR_LINE = "our_line"  # this app's own connection or tunnel is down
    OUR_BUSY = "our_busy"  # our own lease queue, time box or stop record: nothing was asked
    OUR_CODE = "our_code"  # a busy database, a cancelled task, a bad address in a recipe
    CLAUDE = "claude"  # the model's side: usage, a seat that timed out
    OWNER = "owner"  # held by the owner: paused, peak hours, outside the day
    UNKNOWN = "unknown"  # nothing says: it behaves as a read that changed shape


@dataclass(frozen=True, slots=True)
class Verdict:
    """What a failed read was and what follows from it. `breaks_skill`: the skill no longer fits the site, so it is
    retired (`FetchKind` of refused, shape or empty). `counts_as_refusal`: the exception is the site saying no (the
    counting of refusals toward a pause or a stop stays in `host_stops`). `charges_round`: a check round that met it
    is charged. `uses_try`: the learner's try is spent on it."""

    whose: Whose
    why: str
    counts_as_refusal: bool
    fetch_kind: FetchKind
    charges_round: bool
    uses_try: bool

    @property
    def breaks_skill(self) -> bool:
        return self.fetch_kind in BREAKS

    @property
    def no_answer(self) -> bool:
        """The read ended with no answer of the site's: it rests (a soft limit), the app's own queue, stop record or
        connection kept the request from being made, or the app's own registry could not say how to read the host.
        Nothing said anything of the site, its skill or a posting."""
        return self.whose in (Whose.SITE_LIMITED, Whose.OUR_BUSY, Whose.OUR_LINE) or (
            self.whose is Whose.OUR_CODE and not self.breaks_skill)


#: What a failed read says about the site's skill (docs/PRD.md 29.4): `refused` (the site asks not to be read), `shape`
#: (it changed the way it answers) and `empty` (it had roles and answered none) mean the skill no longer fits the
#: site, so it is retired and the site gets a project again; `gone` and `network` leave the skill alone.
BREAKS = (FetchKind.REFUSED, FetchKind.SHAPE, FetchKind.EMPTY)

#: counts_as_refusal, fetch_kind, charges_round, uses_try, by whose
_ROWS: dict[Whose, tuple[bool, FetchKind, bool, bool]] = {
    Whose.SITE_REFUSED: (True, FetchKind.REFUSED, True, True),
    Whose.SITE_LIMITED: (False, FetchKind.NETWORK, False, False),
    Whose.SITE_DOWN: (False, FetchKind.NETWORK, False, False),
    Whose.SITE_GONE: (False, FetchKind.GONE, True, False),
    Whose.SITE_CHANGED: (False, FetchKind.SHAPE, True, True),
    Whose.OUR_LINE: (False, FetchKind.NETWORK, False, False),
    Whose.OUR_BUSY: (False, FetchKind.NETWORK, False, False),
    Whose.OUR_CODE: (False, FetchKind.NETWORK, False, True),
    Whose.CLAUDE: (False, FetchKind.NETWORK, False, False),
    Whose.OWNER: (False, FetchKind.NETWORK, False, False),
    Whose.UNKNOWN: (False, FetchKind.SHAPE, True, True),
}


def _verdict(whose: Whose, why: str, **override) -> Verdict:
    counts, kind, charges, uses = _ROWS[whose]
    return replace(Verdict(whose, why, counts, kind, charges, uses), **override)


def _own_family() -> tuple[type[BaseException], ...]:
    """The app's own trouble: a busy database or a lock wait, a cancelled or interrupted read, an instance the process
    engine had already closed, a closed connection."""
    import asyncio

    from process_engine.errors import EngineError
    from process_engine.live import DriveFailed
    from sqlalchemy.exc import SQLAlchemyError

    from app.errors import Busy

    return (Busy, SQLAlchemyError, EngineError, DriveFailed, asyncio.CancelledError, TimeoutError, OSError)


def _status(evidence: Status, why: str) -> Verdict:
    """What an answer's status says (the table of docs/PRD.md 28.5). The retry-after wait and the rest of a 429 stay in
    `polite`; the owner-learned table of which statuses stop or rest a site stays in `sites/refusals.py`."""
    code = evidence.code
    if code is None:
        return _verdict(Whose.SITE_CHANGED, why)
    if code == 404:
        return _verdict(Whose.SITE_GONE, why)
    if code == 403 and evidence.posting and not evidence.bot_check:  # one posting taken down: no refusal
        return _verdict(Whose.SITE_GONE, why)
    if code == 401:  # polite: a 401 changes no stop, pace or rule
        return _verdict(Whose.SITE_REFUSED, why, counts_as_refusal=False)
    if code == 429 or code == BOARD_LIMIT:
        return _verdict(Whose.SITE_LIMITED, why)
    if code >= 500 or code in NOT_NOW:
        return _verdict(Whose.SITE_DOWN, why)
    if 400 <= code < 500:
        return _verdict(Whose.SITE_REFUSED, why)
    return _verdict(Whose.SITE_CHANGED, why)


#: Whose fault it is that Claude's read did not run, by `availability.Reason` value.
_ENDED: dict[str, Whose] = {
    "usage": Whose.CLAUDE, "paused": Whose.OWNER, "peak": Whose.OWNER, "day": Whose.OWNER,
    "restarting": Whose.OUR_BUSY, "absent": Whose.OUR_BUSY,
}


def _ended(evidence: Ended) -> Verdict:
    reason = str(getattr(evidence.reason, "value", evidence.reason))
    return _verdict(_ENDED.get(reason, Whose.UNKNOWN), f"Claude may not work now: {reason}")


def _answered(status: int | None, why: str) -> Verdict:
    """An exception that carries the status of an answer: the answer, not the exception, says no, so nothing counts as a
    refusal (the counting stays in `host_stops`)."""
    verdict = _status(Status(status, listing=True), why)
    return replace(verdict, counts_as_refusal=False)


def _exc(exc: BaseException) -> Verdict:
    why = str(exc) or exc.__class__.__name__
    whose = getattr(exc, "whose", None)
    if isinstance(whose, Whose):
        # a bad address in a recipe is our own code's fault, and is still read as a refusal: it charges the round and
        # retires the skill, which is the pressure that makes the learner write the site's public address
        if whose is Whose.OUR_CODE and getattr(exc, "reads_as_refused", False):
            return _verdict(whose, why, fetch_kind=FetchKind.REFUSED, charges_round=True)
        return _verdict(whose, why)
    if isinstance(exc, _own_family()):  # the app's own trouble says nothing about the site
        return _verdict(Whose.OUR_CODE, why)
    from app.jobsearch.adapters import AdapterError  # imported here: the adapters import the fetcher
    from app.sites.skills import SkillError

    if isinstance(exc, AdapterError | SkillError):
        return _answered(exc.status, why)
    if isinstance(exc, httpx.HTTPError):
        if isinstance(exc, httpx.HTTPStatusError):
            down = exc.response.status_code >= 500
        else:
            down = isinstance(exc, httpx.TimeoutException | httpx.NetworkError | httpx.RemoteProtocolError)
        if down:
            return _verdict(Whose.SITE_DOWN, why)
        return _verdict(Whose.UNKNOWN, why, fetch_kind=FetchKind.NETWORK)  # a finding that charges the round
    return _verdict(Whose.UNKNOWN, why)


def _note(evidence: Note) -> Verdict:
    """Whose fault the words of a failed page say it was, in the order the hand-back always asked: the ping says the
    app's own connection is down; the app's own browser failed; the ping or the words say the site did not answer; the
    site asked the app to slow down; a posting's page answered a bare 403 (the posting is gone); anything else a
    blocked page said is the site refusing. A cookie banner is no fault: `cookie_notice` is asked before this."""
    text = evidence.text or ""
    if evidence.ping == PING_OWN:
        return _verdict(Whose.OUR_LINE, "the app's own connection is down")
    # a note that names a refusal ("CAPTCHA shown; the browser could not get past") is the site's, not ours; a refused
    # connection is a network word, not a refusal ("DevTools connection refused: browser is not running" is ours)
    if own_failure(text) and not REFUSAL_NAMED.search(_CONNECTION_REFUSED.sub(" ", text)):
        return _verdict(Whose.OUR_CODE, "the app's own browser failed")
    if evidence.ping == PING_DOWN:
        return _verdict(Whose.SITE_DOWN, "the site did not answer a ping")
    if site_down(text):
        return _verdict(Whose.SITE_DOWN, "the page says the site is down")
    if rate_limit(text):
        return _verdict(Whose.SITE_LIMITED, "the page says to slow down")
    if bare_403(text):
        return _verdict(Whose.SITE_GONE, "a posting's page answered 403 and showed no bot check")
    return _verdict(Whose.SITE_REFUSED, "the page refused the visit")


def judge(evidence: BaseException | Status | Ended | Note) -> Verdict:
    """Whose fault the failed read was: `evidence` is the exception it raised, the status it was answered with, the
    reason Claude's read did not run or the words a session handed back."""
    if isinstance(evidence, Status):
        return _status(evidence, f"answered {evidence.code}" if evidence.code is not None else "answered no status")
    if isinstance(evidence, Ended):
        return _ended(evidence)
    if isinstance(evidence, Note):
        return _note(evidence)
    return _exc(evidence)


def own_trouble(exc: BaseException) -> bool:
    """Whether a read failed for the app's own reason (a busy database or a lock wait, a cancelled read, a closed
    instance): it says nothing about the site or its skill, so the read is tried again and nothing is retired."""
    verdict = judge(exc)
    return verdict.whose is Whose.OUR_CODE and not verdict.breaks_skill


#: The night's tally of failed reads by whose fault they were, for the run in this task's context (None outside one).
#: The read's own task begins it (`begin_tally`); the places that first record an answer count into it (`count`), and
#: the run's numbers carry it as `fault_tally` (`{whose: n}`), so the summary and the log say what the counting did.
_TALLY: ContextVar[Counter[str] | None] = ContextVar("fault_tally", default=None)


def begin_tally() -> Counter[str]:
    """Start a fresh tally in this task's context and return it."""
    tally: Counter[str] = Counter()
    _TALLY.set(tally)
    return tally


def count(whose: Whose) -> None:
    """Add one failed read of this fault to the tally in force; nothing when none is (a test, a request)."""
    tally = _TALLY.get()
    if tally is not None:
        tally[whose.value] += 1


def tally_of(tally: Counter[str] | None = None) -> dict[str, int]:
    """The tally as the run's numbers hold it: `{whose: n}`, the most first; the one in force when none is given."""
    got = _TALLY.get() if tally is None else tally
    return dict(sorted((got or {}).items(), key=lambda kv: (-kv[1], kv[0])))
