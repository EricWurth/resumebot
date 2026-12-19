"""The cheap facts of a posting, read in code: the place, the
way of working, the pay it posts, its travel line and the percent it states, and the employer it names (or hides).

They are the facts the owner's code gates decide on, and they sit in a posting's structured data (the schema.org
JobPosting a page embeds, `adapters._common.page_facts`) and in its header and condition lines ("Location: Austin, TX",
"Work type: Hybrid", "Pay range: $90,000 - $115,000", "up to 25% travel"). Reading them needs no model. Each fact is
kept with the line of the posting it rests on (`Found.quote`), word for word, so the owner can see what a gate stopped
a role on, and so a fact a model reads can be held to the same rule: a quote that is not in the posting is no fact
(`quote_in`).

Only what the posting states is taken. A way of working comes from a label line ("Work type: Hybrid"), a header line
that is only that word, or a sentence that says it of this job ("This is an on-site role"); "remote work options" in a
list of benefits says nothing of this job, so it is not taken. Pay comes from a line that has a pay word and a dollar
figure; when a posting gives several ranges (one for each place), the first is the pay and the most generous of them all
is what a gate may stop a role on (`generous`), so a role is never stopped on a range that is not its own.

What code cannot settle goes to one short Haiku read of just the posting's header and condition lines (`lines_for`),
which answers with the same kind of fact and a quote (`gate_facts.py`). Whether the job leads business development is
asked of a read the same way, on the title and the sentences that hold a term of the user's Leads business development
gate (`bd_lines`); code answers `no` itself where the posting has none. This module reads no database.
"""

import functools
import itertools
import re
from dataclasses import dataclass, field

from app.jobsearch.gating import stated_place
from app.jobsearch.gating.stated_place import PLACE_CHARS, stated
from app.jobsearch.measures import dials, employer_name
from app.jobsearch.measures.pay_place import (
    CURRENCY_DEFAULT,
    HYBRID_WORDS,
    PAY_CEILING,
    PAY_FLOOR,
    REMOTE_WORDS,
    comp_ranges,
    has_figure,
    in_other_currency,
    names_a_town,
    parse_comp_text,
    sign_of,
)
from app.jobsearch.postings import stems, whole
from app.jobsearch.postings.record import (  # noqa: F401  (said here too)
    CODE,
    HAIKU,
    LISTING,
    SONNET,
    STRUCTURED,
    _norm,
    quote_in,
)

#: The ways of working a fact can be.
MODES = ("remote", "hybrid", "onsite")
#: The longest quote that is kept of a posting's line.
QUOTE_CHARS = 300
#: The first lines of a posting that are its header, and how much of a posting's header and condition lines a Haiku
#: read is given: a few hundred words, never the posting.
HEADER_LINES = 25
LINE_CHARS = 160
LINES_CHARS = 3_500
#: The most of a posting's sentences that hold a business development term a Haiku read is given (`bd_lines`), and
#: the longest of them: a few hundred words, where the header read's lines are 3,500 characters.
BD_CHARS = 2_500
BD_LINE_CHARS = 400
#: What the Main work read (`main_work_lines`) is given: at most this many sentences that hold a word of the owner's
#: list, each held to `MW_LINE_CHARS`, the whole to `MW_CHARS`.
MW_SENTENCES = 5
MW_LINE_CHARS = 400
MW_CHARS = 2_500
# The smallest and largest year's pay a line is taken for (an hourly figure is a year of 2,080 hours first) are
# `pay_place.PAY_FLOOR` and `PAY_CEILING`, the one pair, shared with the pay gate's worked ask.


@dataclass(frozen=True)
class Found:
    """One fact: its value, the line of the posting it rests on, and who read it (`CODE`, `STRUCTURED`, `LISTING`,
    `HAIKU`)."""

    value: str
    quote: str
    by: str = CODE

    def as_dict(self) -> dict:
        return {"value": self.value, "quote": self.quote, "by": self.by}


@dataclass
class Extracted:
    """What a posting's text states of the cheap facts. `pay` is the first range stated, `bands` every range (low, high,
    line), `generous` the most generous band of them."""

    place: Found | None = None
    mode: Found | None = None
    pay: Found | None = None
    bands: list[tuple[int, int, str]] = field(default_factory=list)
    travel: Found | None = None
    #: The most percent of the time the posting says the job travels (a number as text), with the sentence: the fact the
    #: Travel dial reads (docs/PRD.md 46.4). `travel` stays the whole line, as the structured record keeps it.
    travel_percent: Found | None = None
    employer: Found | None = None
    #: Whether the posting names its employer, `yes` or `no`, stored only when its text says something the listing's
    #: name does not (a staffing firm's "our client is seeking", a label that names or hides the employer): the fact
    #: the Employer named dial reads (docs/PRD.md 46.4). Without one, the name speaks for itself (`employer_name`).
    employer_named: Found | None = None
    #: The most years of experience the posting asks (a number as text), the degree it requires and the one it
    #: prefers (a level word), and whether it asks a security clearance (`required`, `preferred` or `none`): the facts
    #: a dial reads (docs/PRD.md 46.4).
    experience: Found | None = None
    degree_required: Found | None = None
    degree_preferred: Found | None = None
    clearance: Found | None = None
    #: Whether the job leads business development, `yes` or `no`, with the sentence it rests on: the fact the Leads
    #: business development dial reads (docs/PRD.md 46.4). Code gives only `no` (a posting with no sentence about
    #: selling, `leads_bd_from_text`, which stays stored so nothing is asked again but is no fact a gate reads: it is a
    #: word list's miss, not a read); a posting that has some is left to a Haiku read, whose `yes` stands on a quote.
    leads_bd: Found | None = None
    #: The owner's word the posting says is the role's main work, or `none`, with the quote it rests on: the fact the
    #: Main work dial reads. Code gives only `none` (`main_work_from_text`: no word of the owner's list is in
    #: the posting); a word is a Haiku read's, on a quote of the posting.
    main_work: Found | None = None
    #: The answers of a short read to a terms gate on a Claude check (`posting_terms`), by the gate's key.
    terms: dict[str, Found] = field(default_factory=dict)

    def facts(self) -> dict:
        stated = (("location", self.place), ("work_mode", self.mode), ("pay", self.pay),
                  ("travel", self.travel), ("travel_percent", self.travel_percent),
                  ("employer", self.employer), ("employer_named", self.employer_named),
                  ("experience_years", self.experience), ("degree_required", self.degree_required),
                  ("degree_preferred", self.degree_preferred), ("clearance", self.clearance),
                  ("leads_bd", self.leads_bd), ("main_work", self.main_work))
        return {**{k: v.as_dict() for k, v in self.terms.items()},
                **{k: v.as_dict() for k, v in stated if v is not None}}


def _clip(line: str) -> str:
    return " ".join(line.split())[:QUOTE_CHARS]


@functools.lru_cache(maxsize=4)
def _lines(text: str | None) -> tuple[str, ...]:
    """The lines of a text that have a character, their white space made one space. Kept for the last few texts, as a
    tuple nobody changes: one posting is read for a dozen facts, each of which asks for its lines and sentences."""
    return tuple(" ".join(line.split()) for line in (text or "").splitlines() if line.strip())


# --- the way of working --------------------------------------------------------------------------------------------

_MODE_WORDS = (("hybrid", HYBRID_WORDS),
               ("remote", REMOTE_WORDS),
               ("onsite", re.compile(r"\b(?:on[\s-]?site|in[\s-]?(?:the[\s-]?)?office|in[\s-]?person)\b", re.I)))
_LABEL_MODE = re.compile(
    r"^\W*(?:(?:work(?:place)?|job|location|position|employment|office)\s+)?(?:type|mode|model|arrangement|policy|"
    r"setting|status|style|flexibility)\s*[:\-–—]\s*(?P<v>.{1,80})$", re.I)
_REMOTE_LABEL = re.compile(r"^\W*(?:remote|remote work|telecommute|work from home)\s*[:?]\s*(?P<v>.{1,40})$", re.I)
_JUST_MODE = re.compile(r"^\W*(?:100\s*%\s*|fully\s+|completely\s+)?(remote|hybrid|on[\s-]?site|in[\s-]?office)\W*$",
                        re.I)
_SAYS_MODE = re.compile(
    r"\bthis\s+(?:is\s+(?:a|an)\s+|will\s+be\s+(?:a|an)\s+)(?:(?:fully|100%|completely|entirely)\s+)?"
    r"(?P<a>remote|hybrid|on[\s-]?site|in[\s-]?office|in[\s-]?person)\s+(?:role|position|job|opportunity)\b"
    r"|\bthis\s+(?:role|position|job)\s+is\s+(?:(?:a|an)\s+)?(?:(?:fully|100%|completely|entirely)\s+)?"
    r"(?P<b>remote|hybrid|on[\s-]?site|in[\s-]?office)\b(?!\s+(?:or|and|/))"
    r"|\b(?:role|position|job)\s+(?:is|will\s+be)\s+(?:based\s+)?(?P<c>on[\s-]?site|in\s+the\s+office)\b", re.I)


def _mode_of(words: str) -> str | None:
    """The one way of working these words name, or None when they name none or more than one ("Remote or hybrid")."""
    named = {mode for mode, pattern in _MODE_WORDS if pattern.search(words)}
    return named.pop() if len(named) == 1 else None


#: A sentence that says this role may be worked hybrid or remote: remote can be the way, so it is the fact.
_SAYS_EITHER = re.compile(
    r"\b(?:this|the)\s+(?:role|position|job)\s+(?:may|can|could)\s+be\s+(?:worked\s+)?(?:(?:either|fully)\s+)?"
    r"(?:(?P<a>hybrid)\s*,?\s*(?:or|and/or|/)\s*remote|(?P<b>remote)\s*,?\s*(?:or|and/or|/)\s*hybrid)\b", re.I)


def _says_mode(sentence: str) -> str | None:
    if _SAYS_EITHER.search(sentence):
        return "remote"
    found = _SAYS_MODE.search(sentence)
    return _mode_of(next(g for g in found.groups() if g)) if found else None


_REMOTE_YES = re.compile(r"\W*(?:yes|true|100\s*%|fully)\b", re.I)
_SENT_OR_NL = re.compile(r"(?<=[.!?])\s+|\n")
_SENT_END = re.compile(r"(?<=[.!?])\s+")


def mode_from_text(text: str | None) -> Found | None:
    """The way of working the posting states of this job (remote, hybrid or onsite), or None. A label line ("Work type:
    Hybrid", "Remote: Yes"), a header line that is only the word, and a sentence that says it of this job; two readings
    that disagree are no fact."""
    lines = _lines(text)
    found: list[tuple[str, str]] = []
    for at, line in enumerate(lines):
        label = _LABEL_MODE.match(line)
        if label and (mode := _mode_of(label.group("v"))):
            found.append((mode, line))
            continue
        flag = _REMOTE_LABEL.match(line)
        if flag and _REMOTE_YES.match(flag.group("v")):
            found.append(("remote", line))
            continue
        if at < HEADER_LINES and (just := _JUST_MODE.match(line)):
            found.append((_mode_of(just.group(1)) or "", line))
    for sentence in _SENT_OR_NL.split(text or ""):
        if len(sentence) <= 400 and (mode := _says_mode(sentence)):
            found.append((mode, _clip(sentence)))
    found = [(m, q) for m, q in found if m]
    if not found or len({m for m, _ in found}) != 1:
        return None
    return Found(found[0][0], _clip(found[0][1]))


# --- the pay -------------------------------------------------------------------------------------------------------

_PAY_WORD = re.compile(r"salary|compensation|\bpay\b|wage|\bbase\b|\brange\b|\brate\b|annual|per\s+(?:year|annum|hour)"
                       r"|/\s*(?:yr|year|hr|hour)|\bote\b|\busd\b|\$\s?\d[\d,]*\s?[kK]?\s*(?:-|–|—|to)\s*\$?",
                       re.I)
_NOT_PAY = re.compile(r"revenue|raised|funding|valuation|billion|million|\barr\b|\bipo\b|market cap|assets under|"
                      r"in sales|quota|\bbudget\b", re.I)


#: A dollar figure: what `research.posting_parts` still reads a pay line by (the gate itself reads `has_figure`).
_FIGURE = re.compile(r"\$\s?\d")


#: The longest pay a structured record may give: a pay line. A longer value is a text, not a pay.
PAY_CHARS = LINE_CHARS


def _believable(low: int | None, high: int | None) -> tuple[int, int] | None:
    if not low or not high or low < PAY_FLOOR // 4 or high > PAY_CEILING or high < PAY_FLOOR:
        return None
    return low, high


def _band_of(line: str, currency: str = CURRENCY_DEFAULT) -> tuple[int, int] | None:
    return _believable(*parse_comp_text(line, currency=currency))


def _names_place(quote: str, place: str | None) -> bool:
    """Whether a pay line names a town of the role's place (the first piece of each of its entries that names a
    town)."""
    towns = {" ".join(entry.split(",")[0].split()).lower() for entry in (place or "").split(";")
             if names_a_town(entry)}
    low = quote.lower()
    return any(t and re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", low) for t in towns)


#: Between two ranges of a pay line: what surely ends the words of the first (a semicolon, a bar, a full stop), a unit
#: that belongs to the first ("a year"), and a joint (a comma, "and", "or") at either end.
_PAY_STOP = re.compile(r"[;|\u2022]|(?<!\bSt)(?<!\bFt)(?<!\bMt)\.\s")
_PAY_UNIT = re.compile(
    r"\s*(?:(?:(?:US|CA|AU|NZ|SG)D|EUR|GBP|CHF|annually|yearly|hourly|annual|/\s?(?:yr|year|hr|hour)"
    r"|(?:per|an?)\s+(?:year|annum|hour))(?![A-Za-z])\s*)+", re.I)
_PAY_OPENS = re.compile(r"\s*(?:,|and\b|or\b)+", re.I)
_PAY_CLOSES = re.compile(r"(?:,|\band|\bor)\s*$", re.I)
_JOINED = re.compile(r"\b(?:and|or)\b", re.I)
_BRACKETS = re.compile(r"\s*\([^()]*\)")


def _flat(words: str) -> str:
    """The words with what stands in brackets blotted out, so a comma in "(Riverton, CA)" joins nothing."""
    return re.sub(r"\([^()]*\)", lambda m: "x" * len(m.group()), words)


def _unit_end(words: str) -> int:
    return m.end() if (m := _PAY_UNIT.match(words)) else 0


def _shared(gap: str) -> tuple[int, int]:
    """Where the words between two pay ranges part: (the end of the first range's, the start of the second's). A place
    stands before its range ("Riverton: $1 - $2; Oakfield: $3 - $4") or after it ("$1 - $2 (Riverton), $3 - $4
    (Oakfield)"), and the mark that joins the two says which. Words that could be either's are neither's."""
    flat = _flat(gap)
    if stops := list(_PAY_STOP.finditer(flat)):
        return stops[0].start(), stops[-1].end()
    start = _unit_end(flat)
    if bracket := _BRACKETS.match(gap, start):  # the brackets right after a range are its own
        return bracket.end(), bracket.end()
    if flat.rstrip().endswith(":"):  # a label leads to the second range
        return start, start
    opens, closes = _PAY_OPENS.match(flat, start), _PAY_CLOSES.search(flat, start)
    if opens and (not closes or _JOINED.search(opens.group())):
        return start, opens.end()
    if closes and (not opens or _JOINED.search(closes.group())):
        return closes.start(), len(gap)
    if not opens and (joint := _JOINED.search(flat, start)):
        return joint.start(), joint.end()
    return start, len(gap)


def _own_words(line: str, ranges: list[tuple[int, int, int, int]]) -> list[str]:
    """Each range of a pay line with the words that are its own (`_shared`), as they stand in the line. What follows
    the last range is its own when the words after the range before it were that one's."""
    cuts = [_shared(line[a[3]:b[2]]) for a, b in itertools.pairwise(ranges)]
    starts = [0, *(a[3] + cut[1] for a, cut in zip(ranges, cuts, strict=False))]
    ends = [a[3] + cut[0] for a, cut in zip(ranges, cuts, strict=False)]
    last = ranges[-1][3]
    before, tail = line[ranges[-2][3]:ends[-1]], line[last:]
    if before[_unit_end(before):].strip():
        stop = _PAY_STOP.search(_flat(tail))
        ends.append(last + (stop.start() if stop else len(tail)))
    else:
        ends.append(last)
    return [line[start:end].strip(" ;,|") for start, end in zip(starts, ends, strict=True)]


def pay_from_text(
        text: str | None, currency: str = CURRENCY_DEFAULT,
        place: str | None = None) -> tuple[Found | None, list[tuple[int, int, str]]]:
    """The pay a posting states: a line with a dollar figure (or a range with the currency after it) and a pay word
    (the line before it may carry the word: "Pay range:" over "$90,000 - $115,000"), read as a year's pay
    (`gates.parse_comp_text`) in the owner's `currency`. A line that holds several ranges gives each its own band, with
    the words that are its own, before it or after it (`_own_words`). Returns one range as a fact (its value is the
    range as written, `$90,000-$115,000`): the first, or the first whose words name a town of the role's `place` when
    the posting states more than one, and every range stated, each with its line."""
    lines = _sentences(text)
    bands: list[tuple[int, int, str]] = []
    own: tuple[int, int, str] | None = None
    for at, line in enumerate(lines):
        if not has_figure(line, currency) or _NOT_PAY.search(line):
            continue
        before = lines[at - 1] if at and len(lines[at - 1]) <= 80 else ""
        if not (_PAY_WORD.search(line) or _PAY_WORD.search(before)):
            continue
        lead = f"{before} " if before and not _PAY_WORD.search(line) else ""
        ranges = comp_ranges(line, currency)
        if ranges:
            parts = [(_believable(r[0], r[1]), words)
                     for r, words in zip(ranges, _own_words(line, ranges), strict=True)]
        else:
            parts = [(_band_of(line, currency), line)]
        for band, words in parts:
            if band is None:
                continue
            read = (*band, _clip(f"{lead}{words}"))
            if own is None and _names_place(read[2], place):
                own = read  # kept before the repeats go: two towns may have one range
            if all(band != b[:2] for b in bands):
                bands.append(read)
    if not bands:
        return None, []
    low, high, quote = own or bands[0]
    sign = sign_of(currency)
    return Found(f"{sign}{low:,}-{sign}{high:,}" if low != high else f"{sign}{low:,}", quote), bands


def _printed(amount: int) -> str:
    """The ways a posting writes a year's amount ("150,000", "150000.00", "150K"), as a pattern."""
    short = re.escape(f"{amount / 1000:g}")
    return rf"(?:{amount // 1000},?{amount % 1000:03d}(?:\.\d+)?|{short}(?:\.0+)?\s?k\b)"


def states_band(text: str | None, low: int, high: int, currency: str = CURRENCY_DEFAULT) -> bool:
    """Whether a posting's text states this band: one of the ranges read from it (`pay_from_text`), or the two figures
    printed as one range in a form that reader does not take ("150,000.00 - 180,000.00 USD", a band for each place,
    "150-180K"). Two ranges joined are no band it prints, and neither are the figures in another currency."""
    if any((low, high) == (b[0], b[1]) for b in pay_from_text(text, currency)[1]):
        return True
    if not text or low >= high:
        return False
    bare = re.escape(f"{low / 1000:g}") + r"(?=\s*(?:-|–|—|to)\s*\$?\s*[\d.]+\s?k\b)"  # "150-180K"
    ranges = re.compile(rf"(?<![\d,.])(?:{_printed(low)}|{bare})[^\d]{{0,25}}?(?:-|–|—|\bto\b|\band\b)[^\d]{{0,15}}"
                        rf"{_printed(high)}(?!,?\d)", re.I)
    return any(not in_other_currency(text[max(0, m.start() - 6):m.end() + 6], currency) for m in ranges.finditer(text))


def generous(bands: list[tuple[int, int, str]]) -> tuple[int, int] | None:
    """The most generous band the ranges give: the highest bottom and the highest top. A gate stops a role on pay only
    when even this fails, so a range that is for another place is never what stops it."""
    return (max(b[0] for b in bands), max(b[1] for b in bands)) if bands else None


_DIGIT = re.compile(r"\d")
_PAY_TALK = re.compile(r"salary|compensation|pay range|base pay|hourly|per hour|per year|annual", re.I)


def has_pay_words(text: str | None) -> bool:
    """Whether the text has a line that talks of pay with a figure that is not read as one (code found no range): a
    Haiku read may find it."""
    return any(_DIGIT.search(line) and _PAY_TALK.search(line)
               and not _NOT_PAY.search(line) for line in _sentences(text))


# --- travel and the employer ---------------------------------------------------------------------------------------

_TRAVEL = re.compile(r"\btravel(?:l?ing)?\b", re.I)
_TRAVEL_SAYS = re.compile(r"\d+\s*%|percent|up to|occasional|frequent|extensive|minimal|limited|required|willing|"
                          r"ability to|overnight|\bnights?\b|days?\b", re.I)
_EMPLOYER_LABEL = re.compile(
    r"^\W*(?:company|employer|organi[sz]ation|hiring company|client)(?:\s+name)?\s*[:\-–—]\s*(?P<v>.{2,80})$",
    re.I)


def travel_from_text(text: str | None) -> Found | None:
    """The line of the posting that states how much the job travels, or None. The app never judges it: a travel limit is
    a sentence the owner wrote, answered from this line (`gate_facts`)."""
    for line in _sentences(text):
        if _TRAVEL.search(line) and _TRAVEL_SAYS.search(line) and len(line) >= 12:
            return Found(_clip(line), _clip(line))
    return None


# One figure, or the two ends of a range ("10-25%", "10% to 15%"), as a percent.
_PERCENT = re.compile(
    r"(?<![\d.])(?P<lo>\d{1,3}(?:\.\d+)?)\s*(?:%\s*)?(?:-|–|—|to)\s*(?P<hi>\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)"
    r"|(?<![\d.])(?P<n>\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)", re.I)
_TRAVEL_WORD = re.compile(r"\btravel(?:l?(?:ing|ed)|s)?\b", re.I)
#: A percent that is of something else: the cost of travel, paid travel, a discount, a remote role, a match.
_NOT_TIME = re.compile(
    r"^\s*(?:of\s+(?:the\s+|your\s+|all\s+)?(?:travel\s+)?(?:expenses?|costs?|salary|base|pay|premium|fares?)\b|paid\b|"
    r"covered\b|reimburs\w*|remote(?:ly)?\b|from\s+home|at\s+home|virtual(?:ly)?\b|hybrid|on[\s-]?site|"
    r"in[\s-]?(?:the[\s-]?)?office|employer\b|discount|off\b|match\b|funded\b|coverage\b|bonus\b|"
    r"of\s+(?:the\s+)?(?:u\.s\.\s+)?(?:roads|world|globe|population)\b)", re.I)
#: A sentence that says there is no travel ("No travel required", "no requirement to travel"): a figure in it is of
#: something else ("100% remote").
_NO_TRAVEL = re.compile(
    r"\b(?:no|without)\s+(?:(?:\w+\s+){0,2}?)(?:requirement\s+(?:for|to|of)\s+)?travel|"
    r"\bnot\s+(?:required|needed|expected|necessary)\s+to\s+travel|"
    r"\btravel(?:l?ing)?\s+(?:is\s+|are\s+)?not\s+(?:required|needed|expected|necessary)\b", re.I)
#: A short line that is only the word, over a line that is only a figure ("Travel required" over "25%").
_TRAVEL_HEADING = re.compile(
    r"^\W*travel(?:\s+(?:(?:is\s+)?required|requirements?|percentage|expectations?|expected))?\W*$", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
#: How far a figure may stand from the word "travel" in a sentence, and what may not lie between.
NEAR_CHARS = 60


_STOPS = re.compile(r"[;!?]")


def _near(figure: re.Match, word: re.Match, sentence: str) -> bool:
    gap = (sentence[word.end():figure.start()] if word.end() <= figure.start()
           else sentence[figure.end():word.start()] if figure.end() <= word.start() else "")
    return len(gap) <= NEAR_CHARS and not _STOPS.search(gap)


def travel_percent_from_text(text: str | None) -> Found | None:
    """The most percent of the time a posting says the job travels, or None when it states no figure: a sentence with
    the word "travel" and a percent beside it ("up to 25% travel", "Travel: 10-25%", "travel 50% of the time"; a range
    is its top), or a figure alone under a "Travel" heading. A percent that is of something else (paid travel, a
    discount, "100% remote") is not read. Of several figures the largest stands, with the sentence that gave it: a limit
    on travel is held to the most a posting asks. The value is the number as text; no figure is no fact."""
    lines = _lines(text)
    best: tuple[float, str] | None = None
    for at, line in enumerate(lines):
        for sentence in _SENTENCE.split(line):
            words = [] if _NO_TRAVEL.search(sentence) else list(_TRAVEL_WORD.finditer(sentence))
            heading = lines[at - 1] if at and not words and len(sentence) <= 40 and _TRAVEL_HEADING.match(
                lines[at - 1]) else ""
            if not words and not heading:
                continue
            for figure in _PERCENT.finditer(sentence):
                n = float(figure.group("hi") or figure.group("n"))
                if n > 100 or _NOT_TIME.match(sentence[figure.end():]):
                    continue
                if words and not any(_near(figure, w, sentence) for w in words):
                    continue
                if best is None or n > best[0]:
                    best = (n, f"{heading} {sentence}" if heading else sentence)
    return Found(f"{best[0]:g}", _clip(best[1])) if best else None


def employer_from_text(text: str | None) -> Found | None:
    """The employer a header line names ("Company: Acme"), or None."""
    for line in _lines(text)[:40]:
        found = _EMPLOYER_LABEL.match(line)
        if found and (name := found.group("v").strip(" .")):
            return Found(name, _clip(line))
    return None


# --- an employer the posting does not name (docs/PRD.md 46.4, the Employer named dial) ------------------------------

#: "Our client", "my client", "one of our biggest client", and "Staffco has a client": the anchors of a staffing firm's
#: own sentence about the employer it hires for.
_OUR_CLIENT = re.compile(r"\b(?:our|my|one\s+of\s+our)\s+(?:[\w&-]+\s+){0,2}?client\b", re.I)
_HAS_CLIENT = re.compile(r"\bhas\s+(?:an?\s+)?(?:[\w-]+\s+){0,3}?client\b", re.I)
#: That the client is the one hiring.
_CLIENT_HIRES = re.compile(
    r"\b(?:is|are)\s+(?:currently\s+|now\s+|actively\s+|urgently\s+|immediately\s+)?(?:seeking|looking|hiring|"
    r"searching|recruiting|in\s+need|expanding|adding|staffing)\b|"
    r"\bhas\s+(?:an?\s+)?(?:immediate\s+|urgent\s+)?(?:opening|need|opportunity|vacancy)\b", re.I)
#: What may follow "client" when the sentence is about the client and not about a "client service team" or a name
#: ("Our client Wingtip Toys is hiring"), and what may follow "client," when it is a description, not a name.
_AFTER_CLIENT = frozenset({"is", "are", "has", "have", "in", "located", "based", "that", "who", "which"})
_AFTER_COMMA = frozenset({"a", "an", "the", "one", "who", "which", "that", "located", "based", "in", "is", "has", "and",
                          "our", "this"})


def _client_unnamed(sentence: str, anchor: re.Match) -> bool:
    """Whether the sentence, from `anchor` (the word "client" and what leads to it), is about a client that is hiring
    and names none: the client is the subject ("Our client is seeking", "Our client's team is hiring", "Our client, a
    leading provider, is looking"), and no name follows it ("Our client, Wingtip Toys, ..." names it)."""
    rest = sentence[anchor.end():]
    if not _CLIENT_HIRES.search(rest):
        return False
    head = rest.lstrip()
    if rest.startswith(("'s", "’s")) or head.startswith("("):
        return True
    if head.startswith(","):
        word = re.match(r",\s*([A-Za-z][\w&.'-]*)", head)
        return not (word and word.group(1)[0].isupper() and word.group(1).lower() not in _AFTER_COMMA)
    first = re.match(r"[A-Za-z]+", head)
    return bool(first) and first.group(0).lower() in _AFTER_CLIENT


def unnamed_client_from_text(text: str | None) -> Found | None:
    """The sentence in which a client that is hiring is left unnamed ("Our client is seeking a Data Manager", "Staffco
    has a client in Oakfield that is seeking ..."), or None: a staffing firm's posting that names no employer. A
    sentence that names the client, speaks of clients in general ("our clients are seeking value") or of a "client
    service team" says no such thing."""
    for sentence in _sentences(text):
        for pattern in (_OUR_CLIENT, _HAS_CLIENT):
            if any(_client_unnamed(sentence, anchor) for anchor in pattern.finditer(sentence)):
                return Found("no", _clip(sentence))
    return None


def _same_name(a: str, b: str) -> bool:
    """Whether two names are one employer's, loosely: the same letters, or one begins with the other."""
    x, y = (re.sub(r"[^a-z0-9]", "", n.lower()) for n in (a, b))
    return bool(x and y) and (x.startswith(y) or y.startswith(x))


def employer_named_from(company: str | None, text: str | None, employer: Found | None) -> Found | None:
    """What the posting's own words say of whether it names its employer, when that is more than the listing's name says
    (`employer_name.hidden` reads the name on its own): `no` when its label line or its page's data holds a placeholder
    ("Company: Confidential"), or when it speaks of an unnamed client that is hiring; `yes` when the name the listing
    gave is hidden and the text names the employer. A label that names another employer than the listing's is the
    client's, so it is never read as hidden. None when the text adds nothing."""
    if employer is not None:
        if employer_name.hidden(employer.value):
            return Found("no", employer.quote, employer.by)
        if employer_name.hidden(company):
            return Found("yes", employer.quote, employer.by)
        if company and not _same_name(employer.value, company):
            return None  # the label names the client
    found = unnamed_client_from_text(text)
    return Found("no", found.quote, found.by) if found else None


@functools.lru_cache(maxsize=4)
def _sentences(text: str | None) -> tuple[str, ...]:
    """The lines of a text, a long line cut into its sentences (so a keyword is quoted with its sentence, not a
    paragraph)."""
    out: list[str] = []
    for line in _lines(text):
        if len(line) > 300:
            out.extend(s.strip() for s in _SENT_END.split(line) if s.strip())
        else:
            out.append(line)
    return tuple(out)


# --- the years asked, the degree and a clearance (docs/PRD.md 46.4) ------------------------------------------------

_YEARS_EXP = re.compile(
    r"(?<![\w$.,/-])(?P<n>\d{1,2})\s*\+?\s*(?:(?:-|to)\s*\d{1,2}\s*\+?\s*|or\s+more\s+)?years?\b", re.I)
_YEARS_MIN = re.compile(r"\b(?:minimum|min\.?|at\s+least)\s+(?:of\s+)?(?P<n>\d{1,2})\s*\+?\s*years?\b", re.I)
_EXPERIENCE = re.compile(r"\bexperience\b|\bexperienced\b|\bin\s+(?:a|an)\s+(?:similar|related|relevant)\s+role\b",
                         re.I)
_NOT_YEARS = re.compile(r"\bin\s+business\b|\bsince\b|\bfounded\b|\bin\s+a\s+row\b|\byears?\s+(?:old|ago)\b", re.I)
#: The most years a line is taken for.
MOST_YEARS = 40


def experience_from_text(text: str | None) -> Found | None:
    """The most years of experience a posting asks, from its sentences: "N+ years ... experience", "N-M years" (the
    lower figure is what is asked), "minimum N years", "at least N years". A sentence about the employer's own age ("20
    years in business") asks nothing. The value is the largest figure found and the quote the sentence that gave it."""
    best: tuple[int, str] | None = None
    for sentence in _sentences(text):
        low = stems.folded(sentence)
        if low is not None and "year" not in low:  # `_YEARS_MIN` and `_YEARS_EXP` both need the word
            continue
        if _NOT_YEARS.search(sentence):
            continue
        figures = [int(m.group("n")) for m in _YEARS_MIN.finditer(sentence)]
        figures += [int(m.group("n")) for m in _YEARS_EXP.finditer(sentence) if _EXPERIENCE.search(sentence)]
        figures = [n for n in figures if 0 < n <= MOST_YEARS]
        if figures and (best is None or max(figures) > best[0]):
            best = (max(figures), sentence)
    return Found(str(best[0]), _clip(best[1])) if best else None


#: The degree levels, lowest first, as a dial's pick list has them. A bare "degree" names no level.
DEGREE_LEVELS = ("degree", "associate", "bachelor", "master", "doctorate")
_LEVEL_WORDS = (
    ("doctorate", re.compile(r"\bph\.?\s?d\b|\bdoctora(?:te|l)\b|\bjuris doctor\b", re.I)),
    ("master", re.compile(r"\bmaster(?:'s|’s)|\bmasters\s+degree\b|\bmaster\s+(?:of|degree)\b", re.I)),
    ("master", re.compile(r"\bMBA\b")),
    ("bachelor", re.compile(r"\bbachelor(?:'s|’s|s)?\b", re.I)),
    ("associate", re.compile(r"\bassociate(?:'s|’s)\b|\bassociate\s+degree\b", re.I)),
)
#: "BS", "BA" and "MS" are a degree only in a sentence that says "degree" or "equivalent" (they are also states).
_BS_CODE = re.compile(r"\bB\.?S\.?(?:c\.?)?(?=[\s,/)]|$)|\bB\.?A\.?(?=[\s,/)]|$)")
_MS_CODE = re.compile(r"\bM\.?S\.?(?:c\.?)?(?=[\s,/)]|$)")
_DEGREE_WORD = re.compile(r"\bdegrees?\b|\bequivalent\b", re.I)
_STRONG = re.compile(r"\brequire[sd]?\b|\brequirements?\b|\bminimum\b|\bmust\b|\bnecessary\b|\bmandatory\b|\bneeded\b|"
                     r"\bequivalent\b|\bat\s+least\b|\bexpected\b", re.I)
_SOFT = re.compile(r"\bprefer(?:red|ably)?\b|\bdesired?\b|\ba\s+plus\b|\bbonus\b|\bnice\s+to\s+have\b|\bideally\b|"
                   r"\badvantage\b|\bhelpful\b", re.I)


@dataclass
class Degrees:
    """The degree a posting requires and the one it prefers (each a `Found` whose value is a level word), or None."""

    required: Found | None = None
    preferred: Found | None = None


_DEGREE_PHRASE = re.compile(
    r"\b(?:college|university|four-year|4-year)\s+degree\b|\ba\s+degree\b|\bdegree\s+in\b", re.I)
_CLAUSE = re.compile(r";|,\s+(?:and|but)\s+|\s+but\s+")


def _levels_in(clause: str, degree_said: bool) -> list[str]:
    found = {level for level, pattern in _LEVEL_WORDS if pattern.search(clause)}
    if degree_said and _BS_CODE.search(clause):
        found.add("bachelor")
    if degree_said and _MS_CODE.search(clause):
        found.add("master")
    if not found and _DEGREE_PHRASE.search(clause):
        found.add("degree")
    return sorted(found, key=DEGREE_LEVELS.index)


#: The words every match of `_LEVEL_WORDS` and `_DEGREE_PHRASE` holds, one for each of their alternatives
#: (`postings/stems.py`): a new alternative needs its word here. The codes (`_BS_CODE`, `_MS_CODE` and the "MBA" of
#: `_LEVEL_WORDS`) are matched in capitals, so they are asked of the sentence as it is written.
_DEGREE_STEMS = ("ph", "doctora", "juris", "master", "bachelor", "associate", "degree")
_DEGREE_CODES = ("BS", "B.S", "BA", "B.A", "MS", "M.S", "MBA")


def degree_from_text(text: str | None) -> Degrees:
    """The degree a posting requires and the one it prefers, by level, from its sentences. A clause with a level word
    (bachelor, associate, master, MBA, PhD; "BS" and "MS" only in a sentence that says "degree" or "equivalent") and a
    word of requirement (required, minimum, must, "or equivalent") is a required degree; with a word of preference
    (preferred, a plus, desired) a preferred one; with neither it says nothing. A sentence is read a clause at a time,
    so "Master's degree required; PhD preferred" gives both. Of the levels one clause names ("bachelor's or master's")
    the lowest is what is asked; of the clauses the highest stands."""
    best: dict[str, tuple[int, str]] = {}
    for sentence in _sentences(text):
        low = stems.folded(sentence)
        if low is not None and not any(word in low for word in _DEGREE_STEMS) and not any(
                code in sentence for code in _DEGREE_CODES):
            continue
        degree_said = bool(_DEGREE_WORD.search(sentence))
        for clause in _CLAUSE.split(sentence):
            levels = _levels_in(clause, degree_said)
            if not levels:
                continue
            strength = "preferred" if _SOFT.search(clause) else "required" if _STRONG.search(clause) else None
            if strength is None:
                continue
            rank = DEGREE_LEVELS.index(levels[0])
            if strength not in best or rank > best[strength][0]:
                best[strength] = (rank, _clip(sentence))
    found = {s: Found(DEGREE_LEVELS[best[s][0]], best[s][1]) for s in best}
    return Degrees(required=found.get("required"), preferred=found.get("preferred"))


_CLEARANCE = re.compile(r"\bts\s*/\s*sci\b|\btop\s+secret\b|\b(?:secret|security|active|interim)\s+clearance|"
                        r"\bpublic\s+trust\b|\bpolygraph\b|\bclearance\s+(?:is\s+)?(?:required|needed)\b", re.I)
_NO_CLEARANCE = re.compile(r"\b(?:no|not|without|doesn't|does\s+not|don't|do\s+not)\b[^.]{0,40}\bclearance\b|"
                           r"\bclearance\b[^.]{0,30}\b(?:not\s+(?:required|needed|necessary)|isn't\s+required)\b", re.I)


#: The words every match of `_CLEARANCE` and `_NO_CLEARANCE` holds, one for each of their alternatives
#: (`postings/stems.py`): a new alternative needs its word here.
_CLEARANCE_STEMS = ("clearance", "secret", "sci", "trust", "polygraph")


def clearance_from_text(text: str | None) -> Found | None:
    """Whether a posting asks a security clearance: `required` (TS/SCI, a secret or security clearance, public trust, a
    polygraph), `preferred` (with a word of preference) or `none` ("no clearance required"), with its sentence. None
    when it says nothing of one. Of several sentences, required outranks preferred and preferred outranks none."""
    found: dict[str, str] = {}
    for sentence in _sentences(text):
        low = stems.folded(sentence)
        if low is not None and not any(word in low for word in _CLEARANCE_STEMS):
            continue
        if _NO_CLEARANCE.search(sentence):
            found.setdefault("none", sentence)
        elif _CLEARANCE.search(sentence):
            found.setdefault("preferred" if _SOFT.search(sentence) else "required", sentence)
    value = next((v for v in ("required", "preferred", "none") if v in found), None)
    return Found(value, _clip(found[value])) if value else None


# --- whether the job leads business development (docs/PRD.md 46.4) -------------------------------------------------

#: The words that make a sentence of a posting a candidate for "leads business development" are the user's: the terms
#: of the Leads business development gate (`Gate.terms`, whole words, any case, `dials.title_hits`), searched in the
#: part of the posting the gate names. Code holds none (until 2.13.0 it held a word pattern: migration 0174 wrote it
#: into each profile's gate). With no terms listed there is no candidate and nothing is read. A candidate is only that:
#: the sentence is read by a model before it says anything of the job.


def bd_candidates(text: str | None, title: str | None = None, terms=()) -> list[str]:
    """The sentences of a posting that hold one of the gate's terms, in the posting's order and word for word (each held
    to `BD_LINE_CHARS`), and the title first when it does. Nothing when no term is listed or neither does: the posting
    has nothing to read."""
    listed = _listed(terms)
    if not listed:
        return []
    found = [line[:BD_LINE_CHARS] for line in _sentences(text) if dials.title_hits(line, listed)]
    named = " ".join((title or "").split())
    if named and dials.title_hits(named, listed):
        found.insert(0, named[:BD_LINE_CHARS])
    return list(dict.fromkeys(found))


def bd_lines(text: str | None, title: str | None = None, terms=(), limit: int = BD_CHARS) -> str:
    """The lines a Haiku read of "does the job lead business development" is given: the title and every sentence of the
    posting that holds one of the gate's terms (`bd_candidates`), held to `limit` characters; "" when nothing does (code
    answers `no`, `leads_bd_from_text`). Never the posting, and never more than the matching sentences."""
    candidates = bd_candidates(text, title, terms)
    if not candidates:
        return ""
    head = " ".join((title or "").split())[:BD_LINE_CHARS]
    keep = [head, *(c for c in candidates if c != head)] if head and head in candidates else candidates
    out: list[str] = []
    used = 0
    for line in keep:
        if used + len(line) + 1 > limit:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def leads_bd_from_text(text: str | None, title: str | None = None, terms=()) -> Found | None:
    """`no`, with no line to rest on, for a posting that has text and no sentence (and no title) that holds a term of
    the gate: there is nothing for a reader to find in it, and an error here runs toward a pass. None for a posting that
    has some (a reader decides), for no text at all, and for no terms listed (the read is off until a list exists)."""
    if not _listed(terms) or not (text or "").strip() or bd_candidates(text, title, terms):
        return None
    return Found("no", "", CODE)


# --- the role's main work (the owner's Main work dial) -------------------------------------------------------------


def _listed(words) -> str:
    """The owner's Main work words, a list of them or the line's comma-separated value, as one value `dials.title_hits`
    takes."""
    return ",".join(words) if isinstance(words, (list, tuple)) else ",".join(dials.values_of(words))


def main_work_candidates(text: str | None, title: str | None, words) -> list[str]:
    """The sentences of a posting that hold a word of the owner's list (whole words, `dials.title_hits`), in the
    posting's order and word for word, each held to `MW_LINE_CHARS`; none when the list is empty."""
    listed = _listed(words)
    if not listed:
        return []
    return list(dict.fromkeys(line[:MW_LINE_CHARS] for line in _sentences(text) if dials.title_hits(line, listed)))


def main_work_lines(text: str | None, title: str | None, words) -> str:
    """The lines a Haiku read of "what is this role's main work" is given: up to `MW_SENTENCES` sentences of the
    posting that hold a word of the owner's list (the title first, when it holds one), held to `MW_CHARS` in all. Only
    the matching sentences: no opening and no title that holds none. Never the posting."""
    listed = _listed(words)
    head = " ".join((title or "").split())[:MW_LINE_CHARS]
    parts = [head] if head and dials.title_hits(head, listed) else []
    parts += [c for c in main_work_candidates(text, title, words) if c not in parts][:MW_SENTENCES]
    out: list[str] = []
    used = 0
    for part in parts:
        if used + len(part) + 1 > MW_CHARS:
            break
        out.append(part)
        used += len(part) + 1
    return "\n".join(out)


def main_work_from_text(text: str | None, title: str | None, words) -> Found | None:
    """`none`, with no quote, for a posting that has a whole text and holds no word of the owner's list anywhere (the
    title included): there is nothing for a reader to find. Never a word: only a reader's quote makes one. None for no
    list, a thin text (a snippet says nothing of the job) and a posting that holds a word."""
    listed = _listed(words)
    if not listed or not (text or "").strip() or whole.thin(text):
        return None
    if dials.title_hits(f"{title or ''}\n{text}", listed):
        return None
    return Found("none", "", CODE)


# --- everything ----------------------------------------------------------------------------------------------------


def _place_quote(text: str | None) -> str:
    """The posting's own words for the place `stated_place.stated` read: the first label line with its value
    ("Location: Austin, TX"), or a "Locations" heading with the items under it ("Locations - Austin, TX"), as the text
    has them."""
    lines = _lines(text)
    for at, line in enumerate(lines):
        label = stated_place._LABEL.match(line)
        if not label:
            continue
        if label.group("place"):
            return line
        items = []
        for item in lines[at + 1:]:
            if not item.startswith("- "):
                break
            items.append(item)
        if items:
            return " ".join([line, *items])
    return ""


def structured(text: str | None) -> dict:
    """The facts of a schema.org JobPosting the text embeds (`adapters._common.page_facts`), as {location, work_mode,
    pay, employer}: only what the page states. Nothing when the text embeds none."""
    from app.jobsearch.adapters._common import page_facts

    if not text or "ld+json" not in text.lower():
        return {}
    return page_facts(text)


def extract(text: str | None, company: str | None = None, title: str | None = None, bd_terms=(),
            currency: str = CURRENCY_DEFAULT, place: str | None = None,
            held: str | None = None) -> Extracted:
    """What a posting's text states of the cheap facts, each with the line it rests on. The structured data a page
    embeds comes first, then the posting's own lines. `company` is the name the listing gives the employer: with it,
    the text is also read for whether the posting names its employer (`employer_named_from`). `title` is the role's:
    a title that holds a term of the Leads business development gate (`bd_terms`) leaves the posting to a reader
    (`leads_bd_from_text`); with no terms the fact is not read. Pay is read in `currency` (Hard pass's Pay is in); of
    several ranges the one whose line names the role's `place` is the pay, the place the posting states when none is
    given. `held` is the place the role holds: a count ("3 Locations") is not answered by fewer towns
    (`stated_place.stated`)."""
    out = Extracted()
    page = structured(text)
    if page.get("location") and names_a_town(page["location"]):
        out.place = Found(page["location"][:PLACE_CHARS], "schema.org JobPosting: jobLocation", STRUCTURED)
    if page.get("work_mode") in MODES:
        out.mode = Found(page["work_mode"], "schema.org JobPosting: jobLocationType", STRUCTURED)
    if page.get("comp") and len(page["comp"]) <= PAY_CHARS:
        low, high = parse_comp_text(page["comp"], currency=currency)
        if low and high and PAY_FLOOR <= high <= PAY_CEILING:
            out.pay = Found(page["comp"], "schema.org JobPosting: baseSalary", STRUCTURED)
            out.bands = [(low, high, "schema.org JobPosting: baseSalary")]
    if page.get("company"):
        out.employer = Found(page["company"], "schema.org JobPosting: hiringOrganization", STRUCTURED)
    if out.place is None and (place := stated(text, held)):
        out.place = Found(place, _clip(_place_quote(text) or place))
    if out.mode is None:
        out.mode = mode_from_text(text)
    if out.pay is None:
        out.pay, out.bands = pay_from_text(text, currency, place or (out.place.value if out.place else None))
    out.travel = travel_from_text(text)
    out.travel_percent = travel_percent_from_text(text)
    if out.employer is None:
        out.employer = employer_from_text(text)
    if company is not None:
        out.employer_named = employer_named_from(company, text, out.employer)
    out.experience = experience_from_text(text)
    degrees = degree_from_text(text)
    out.degree_required, out.degree_preferred = degrees.required, degrees.preferred
    out.clearance = clearance_from_text(text)
    out.leads_bd = leads_bd_from_text(text, title, bd_terms)
    return out


# --- what a Haiku read is given ------------------------------------------------------------------------------------

#: The words that make a line of a posting a condition of the job: where, how, pay, travel, clearance, hours.
_CONDITION_BEFORE = re.compile(
    r"\bremote\b|hybrid|on[\s-]?site|in[\s-]?(?:the[\s-]?)?(?:office|person)|work(?:ing)?\s+(?:from|at)\s+home|"
    r"telecommut|relocat|\btravel|clearance|sponsor|\bvisa\b|work authori[sz]ation|\bschedule\b|\bshifts?\b|weekend|"
    r"salary|compensation|pay range|base pay|hourly|per year|per hour|\blocations?\b|\bcity\b|\boffice\b", re.I)
#: Every sentence `has_pay_words` counts is handed too (a figure with one of `_PAY_TALK`'s words), so a pay ask is never
#: raised by a line the read is not shown: `annual` was the one `_PAY_TALK` word this list lacked (gate facts reader 3).
_CONDITION = re.compile(_CONDITION_BEFORE.pattern + r"|annual", re.I)


def lines_for(text: str | None, limit: int = LINES_CHARS, *, condition: re.Pattern[str] = _CONDITION) -> str:
    """The lines a Haiku read is given of a posting: its header (the first short lines) and every other line or sentence
    that states a condition of the job (`condition`), in the posting's order and word for word, held to `limit`
    characters. Never the posting."""
    lines = _lines(text)
    keep: list[str] = [line for line in lines[:HEADER_LINES] if len(line) <= LINE_CHARS]
    for sentence in _sentences(text):
        if sentence not in keep and len(sentence) <= 400 and condition.search(sentence):
            keep.append(sentence)
    out: list[str] = []
    used = 0
    for line in keep:
        if used + len(line) + 1 > limit:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def handed_more_than_before(text: str | None) -> bool:
    """Whether the read is handed a line of this posting that it was not before `annual` was a condition word (reader
    3): a role asked under the older lines is asked again only when this is so."""
    return lines_for(text) != lines_for(text, condition=_CONDITION_BEFORE)
