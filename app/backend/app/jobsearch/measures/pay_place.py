"""The facts the screening process decides on, and the gates in the shape it compares them.

The owner's gates are part of their profile (`profile/`, set in the app);
`profile_views.engine_gates` turns them into a `Gates`. The *thresholds* are conditions in
`playbooks/jobsearch/screen_one_role.bpmn`; this module only works out the facts those conditions compare
(`role_facts`): a role's age in days, whether its location is acceptable, whether it names an excluded employer, the
figure its pay gives. A gate passes until it is proven failed (docs/PRD.md 30.2): a place the posting doesn't make
clear, pay it doesn't post and an employer fact nobody has found all pass. No gate reads a role's fit: Prioritization
ranks roles and never stops one (docs/PRD.md 30.4).

Order, cheapest first: excluded employer, location, pay, staleness.
"""

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from functools import cache

from app.jobsearch.measures.countries import abroad
from app.jobsearch.measures.places import match as place_match

#: What a new pay gate compares its amount with when the owner has not chosen: the posted maximum, so a band that
#: reaches the amount is kept whatever its bottom is. (An install that chose "ask" has it stored: migration 0044.)
PAY_AGAINST_DEFAULT = "maximum"
#: What a new install assumes of a posting that states no way of working (`ASSUMED_WAYS`) and the currency its pay
#: is read in (`CURRENCIES`): the owner changes both on Hard pass (docs/PRD.md 30.4).
ASSUMED_WAY_DEFAULT = "onsite"
CURRENCY_DEFAULT = "USD"
#: The ways a posting that states none may be taken as: a way of working the gate judges it as, or "unknown", which
#: holds the place with a note to check it (never a pass or a fail).
ASSUMED_WAYS = ("onsite", "hybrid", "remote", "unknown")

WORK_MODES = ("remote", "hybrid", "onsite", "restricted_remote", "unknown")

#: The numbers and words the process's conditions read (`gates.<name>`); the lists stay with the code that matches text.
#: `says` is each gate's sentence, the reason a role it stops is given.
PROCESS_KEYS = ("stale_days", "comp_floor", "says")


@dataclass
class Gates:
    """The gates as the process compares them. The defaults let every role through: no age rule, no pay amount, no
    excluded employer, no place rule (`profile_views.engine_gates` fills in what the owner has turned on)."""

    #: A posting older than this many days is gated out (the posting-age gate; the default is older than any posting).
    stale_days: int = 100_000
    #: The amount a year the pay must reach (0: no pay gate), what it is compared with (`minimum`, `maximum` or `ask`)
    #: and how wide a posted band may be before its middle is not taken as the ask.
    comp_floor: int = 0
    comp_against: str = PAY_AGAINST_DEFAULT
    comp_wide_band_ratio: float = 1.5
    #: The currency pay is read in (`CURRENCIES`), and what a posting that states no way of working is judged as
    #: (`ASSUMED_WAYS`): Hard pass's own settings, filled whether or not a gate is on.
    pay_currency: str = CURRENCY_DEFAULT
    assumed_way: str = ASSUMED_WAY_DEFAULT
    excluded_employers: list[str] = field(default_factory=list)
    #: False: the owner has no work location gate, so every place is fine.
    places_gated: bool = False
    remote_ok: bool = True
    #: Where a remote role may be (the countries, as the owner listed them); empty: any.
    remote_countries: list[str] = field(default_factory=list)
    #: Hybrid and in person: allowed, and the locations (lowercased) that count; allowed with none: anywhere.
    hybrid_ok: bool = True
    hybrid_places: list[str] = field(default_factory=list)
    onsite_ok: bool = True
    onsite_places: list[str] = field(default_factory=list)
    #: The sentence of each gate that is on (location, compensation, age): the reason a role it stops is given.
    says: dict[str, str] = field(default_factory=dict)
    #: A target role's own gates, by the role's id (Hard pass's role tabs, docs/PRD.md 31.9): the same numbers and
    #: lists, only the ones the role's tab has on. They ADD to these (All's): a posting the title pass matched to the
    #: role must pass both.
    by_role: dict[str, "Gates"] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    def adds_anything(self) -> bool:
        """Whether any gate here is on: a place rule, a pay amount or an age limit."""
        plain = Gates()
        return self.places_gated or self.comp_floor != plain.comp_floor or self.stale_days != plain.stale_days

    def for_process(self) -> dict:
        """What the process reads as `gates`: only the numbers and words its conditions compare."""
        return {k: getattr(self, k) for k in PROCESS_KEYS}


# --- the facts a role is decided on ----------------------------------------------------------------------------


_HOURLY = re.compile(r"/\s*h(?:ou)?r|per hour|an hour|hourly", re.I)
_MONTHLY = re.compile(r"/\s*mo(?:nth)?(?![a-z])|per month|a month|monthly", re.I)
#: A figure that is not the salary: a bonus, a stipend or equity named right after it ("$5,000 signing bonus") or right
#: before it ("signing bonus of $5,000").
_EXTRA = r"(?:signing|sign-on|relocation|retention|referral|performance|annual|cash|stock)?\s*(?:bonus|stipend|equity)"
_EXTRA_AFTER = re.compile(rf"^\s*(?:{_EXTRA}|sign-?on|signing)", re.I)
_EXTRA_BEFORE = re.compile(rf"(?:{_EXTRA}|sign-?on|signing)\s*(?:of|is|up to|worth|:|-)?\s*$", re.I)
#: A month's pay this size or more is a year's already.
MONTHLY_CEILING = 30_000


_NUMBER = r"(\d[\d,]*(?:\.\d+)?)\s*([kK])?"


@dataclass(frozen=True)
class Currency:
    """A currency pay is read in: its `sign` (what a card shows before a figure), the `marks` that name it in a pay
    line ("C$", "CAD": a regular expression) and whether a plain "$" is its own (a dollar of the owner's country)."""

    code: str
    sign: str
    marks: str


#: The currencies pay can be read in, in the order the page lists them (US dollars, today's reading, first).
CURRENCIES: dict[str, Currency] = {c.code: c for c in (
    Currency("USD", "$", r"\bUS\$|\bUSD"),
    Currency("CAD", "C$", r"\bC\$|\bCA\$|\bCAD"),
    Currency("AUD", "A$", r"\bA\$|\bAU\$|\bAUD"),
    Currency("NZD", "NZ$", r"\bNZ\$|\bNZD"),
    Currency("SGD", "S$", r"\bS\$|\bSGD"),
    Currency("EUR", "€", r"€|\bEUR"),
    Currency("GBP", "£", r"£|\bGBP"),
    Currency("CHF", "CHF ", r"\bCHF"),
)}
#: Marks of money the app does not read at all (a pay in them is never judged, whichever currency is chosen).
_UNREAD_MONEY = r"\b(?:SEK|NOK|DKK|INR|JPY|CNY|RMB|MXN|BRL)\b|[¥₹]|\bMX\$|\bR\$"


def currency_of(code: str | None) -> Currency:
    """The currency a code names; anything unknown is the default (an older document holds none)."""
    return CURRENCIES.get((code or "").strip().upper()) or CURRENCIES[CURRENCY_DEFAULT]


def sign_of(code: str | None) -> str:
    """What a card shows before a figure in this currency ("$", "€", "£", "C$" ...)."""
    return currency_of(code).sign


def _own_mark(cur: Currency) -> str:
    """What marks a figure as this currency's: its own marks and a plain "$" where that is its own (US dollars read it
    wherever it stands, as before; another dollar currency reads it where no letters stand before it)."""
    if cur.code == CURRENCY_DEFAULT:
        return rf"\$|{cur.marks}"
    return rf"{cur.marks}|(?<![A-Za-z])\$" if cur.sign.endswith("$") else cur.marks


@cache
def _figure_of(code: str) -> re.Pattern[str]:
    """A figure with a currency mark and, in a range, the second figure after a dash or "to" without one ("USD 40 -
    50"). A bare number with no mark anywhere in its range ("5 days", "401k") is never a figure."""
    mark = _own_mark(currency_of(code))
    return re.compile(
        rf"(?:{mark})\s?" + _NUMBER
        + rf"(?:\s*(?:-|–|—|\bto\b)\s*(?!{mark})" + _NUMBER + r"(?![\d%]))?", re.I)


@cache
def _elsewhere_of(code: str) -> re.Pattern[str]:
    """The marks of every currency but this one's (and of the ones never read): a line that holds one is pay in another
    currency, which stays as it was posted and is not judged."""
    parts = [c.marks for c in CURRENCIES.values() if c.code != code]
    if not currency_of(code).sign.endswith("$"):
        parts.append(r"\$")  # a dollar is no euro, pound or franc
    return re.compile("|".join([*parts, _UNREAD_MONEY]), re.I)


def in_other_currency(text: str | None, code: str | None = None) -> bool:
    """Whether a pay line names money that is not the chosen currency's ("C$90,000" read in US dollars)."""
    return bool(text and _elsewhere_of(currency_of(code).code).search(text))


@cache
def _trailing_of(code: str) -> re.Pattern[str]:
    """A range whose currency stands after the figures ("155,000.00 - 210,000.00 USD"), in the chosen currency's own
    marks only: a range, never one figure, and never one whose first figure already has a mark of its own. With a
    figure between the two (the second pair of groups), it may be a minimum, a midpoint and a maximum."""
    dash = r"\s*(?:-|–|—|\bto\b)\s*"
    return re.compile(r"(?<![\w$.,])" + _NUMBER + rf"(?:{dash}{_NUMBER})?" + dash + _NUMBER
                      + rf"\s*(?:{currency_of(code).marks})(?![A-Za-z])", re.I)


def has_figure(text: str | None, code: str | None = None) -> bool:
    """Whether a line holds a figure with the chosen currency's mark ("$90,000", "€ 80k"), or a range that ends in it
    ("90,000 - 120,000 USD")."""
    cur = currency_of(code).code
    return bool(text and (_figure_of(cur).search(text) or _trailing_of(cur).search(text)))


#: How far from the middle of a range the figure printed between its two ends may stand and still be its midpoint.
MIDPOINT_NEAR = 0.1


def _trailing_figures(m: re.Match[str]) -> list[tuple[int, int, str, str | None]]:
    """The two figures of a range with the currency after it: the first and the last of three when the one between is
    near the middle of them (a minimum, a midpoint and a maximum), else the last two (a number before the range is no
    part of it)."""
    figures = [(m.start(n), m.end(n) + len(m.group(n + 1) or ""), m.group(n), m.group(n + 1))
               for n in (1, 3, 5) if m.group(n)]
    if len(figures) == 2:
        return figures
    low, mid, high = (float(digits.replace(",", "")) * (1000 if kilo else 1) for _, _, digits, kilo in figures)
    if low <= mid <= high and abs(mid - (low + high) / 2) <= (low + high) / 2 * MIDPOINT_NEAR:
        return [figures[0], figures[2]]
    return figures[1:]


_DASH = re.compile(r"\s*(?:-|–|—|\bto\b)\s*", re.I)


def _groups(text: str, code: str = CURRENCY_DEFAULT) -> list[tuple[int, int, list[tuple[int, int, str, str | None]]]]:
    """Each match of a pay figure or range in a line, in order, as (start, end, its figures): the figures as
    (start, end, digits, k). A range with the currency after it that a mark before it already covers is one range."""
    cur = currency_of(code).code
    out = []
    for m in _figure_of(cur).finditer(text):
        figs = [(m.start(), m.end(1) + len(m.group(2) or ""), m.group(1), m.group(2))]
        if m.group(3):
            figs.append((m.start(3), m.end(3) + len(m.group(4) or ""), m.group(3), m.group(4)))
        out.append((m.start(), m.end(), figs))
    taken = [(a, b) for a, b, _ in out]
    for m in _trailing_of(cur).finditer(text):
        if any(a < m.end() and m.start() < b for a, b in taken):
            continue
        figs = _trailing_figures(m)
        out.append((figs[0][0], m.end(), figs))
    out.sort(key=lambda g: g[0])
    merged: list[tuple[int, int, list[tuple[int, int, str, str | None]]]] = []
    for group in out:  # "$130,000 - $150,000": a mark on each figure makes two matches, and one range
        if merged and len(merged[-1][2]) == 1 and len(group[2]) == 1 and _DASH.fullmatch(text[merged[-1][1]:group[0]]):
            merged[-1] = (merged[-1][0], group[1], merged[-1][2] + group[2])
        else:
            merged.append(group)
    return merged


def _figures(text: str, code: str = CURRENCY_DEFAULT):
    """(start, end, digits, k) of each pay figure in a line, in order."""
    for _, _, figs in _groups(text, code):
        yield from figs


_PART_TIME = re.compile(r"\bfractional\b|\bpart[-_ ]?time\b|\bper[- ]engagement\b", re.I)
_HOURS_A_WEEK = re.compile(r"\b(\d{1,3})(?:\s*(?:-|–|to)\s*(\d{1,3}))?\s*(?:hours|hrs?)\s*(?:a|per|/)\s*week\b", re.I)
#: Hours a week this many or more is full time.
FULL_TIME_HOURS = 30


def is_part_time(*texts: str | None) -> bool:
    """Whether the title or text says the role is fractional, part time, paid per engagement or under 30 hours a week
    (whole words; docs/PRD.md 30.4). Such a role's hourly pay is no full-time year."""
    text = " ".join(t for t in texts if t)
    if _PART_TIME.search(text):
        return True
    return any(int(m.group(2) or m.group(1)) < FULL_TIME_HOURS for m in _HOURS_A_WEEK.finditer(text))


def hourly_part_time(title: str | None, comp: str | None, description: str | None = None) -> bool:
    """Whether the role is part time (`is_part_time`) and its pay is posted by the hour: the pay that makes no yearly
    range and no yearly ask."""
    return bool(comp and _HOURLY.search(comp)) and is_part_time(title, comp, description)


#: A pay line that is only a bare figure or range with no mark of money or unit ("70 - 75", "60"), as a listing chip
#: gives it, optionally with an hourly mark ("70 - 75 per hour").
_BARE_FIGURE = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_BARE_PAY = re.compile(
    rf"\s*{_BARE_FIGURE}(?:\s*(?:-|–|—|\bto\b)\s*{_BARE_FIGURE})?\s*(?:{_HOURLY.pattern})?\s*", re.I)
#: A bare figure this size is read as dollars an hour (no year's pay is posted in so few dollars, and no hourly rate is
#: over the second); one this size, as dollars a year: the one guess the app makes of a unit, and only for a line with
#: no mark of money or unit at all.
BARE_HOURLY_MIN, BARE_HOURLY_MAX = 10, 200
BARE_YEARLY_MIN, BARE_YEARLY_MAX = 10_000, 1_000_000


def _read_groups(text: str, currency: str = CURRENCY_DEFAULT) -> list[tuple[int, int, list[tuple[float, str]]]]:
    """The pay figures of a line as `_read` takes them, each pay figure or range of the line apart: (start, end, its
    figures with their unit). A match with no pay figure in it (a bonus, "5 days") is left out."""
    hourly, monthly = bool(_HOURLY.search(text)), bool(_MONTHLY.search(text))
    groups = []
    for first, last, figures in _groups(text, currency):
        found: list[tuple[float, str]] = []
        for start, end, digits, kilo in figures:
            if _EXTRA_AFTER.match(text[end:end + 30]) or _EXTRA_BEFORE.search(text[max(0, start - 30):start]):
                continue
            value = float(digits.replace(",", ""))
            value = value * 1000 if kilo else value
            if hourly and value < 1000:
                found.append((value, "hour"))
            elif monthly and not hourly and value < MONTHLY_CEILING:
                found.append((value, "month"))
            elif not kilo and value < 1000:
                continue  # "$5" in "5 days" is not a salary
            else:
                found.append((value, "year"))
        if found:
            groups.append((first, last, found))
    return groups


def _read(text: str, currency: str = CURRENCY_DEFAULT) -> list[tuple[float, str]]:
    """Each pay figure of a line as it was posted, with its unit ("hour", "month" or "year"): the one reading of pay
    text that `parse_comp_text` (a year's range, for the gates and the ask) and `hourly_range` (what a card shows) both
    take. A bonus, stipend or equity figure is not the pay. A line that is only a bare figure or range between
    `BARE_HOURLY_MIN` and `BARE_HOURLY_MAX` is read as dollars an hour, one between `BARE_YEARLY_MIN` and
    `BARE_YEARLY_MAX` as dollars a year. A line that names another currency than `currency` (the owner's, on Hard
    pass) is not read: pay in it stays as it was posted."""
    if in_other_currency(text, currency):
        return []
    found = [x for _, _, group in _read_groups(text, currency) for x in group]
    if not found and (bare := _BARE_PAY.fullmatch(text)):
        values = [float(g.replace(",", "")) for g in bare.groups() if g]
        if all(BARE_HOURLY_MIN <= v <= BARE_HOURLY_MAX for v in values):
            found = [(v, "hour") for v in values]
        elif all(BARE_YEARLY_MIN <= v <= BARE_YEARLY_MAX for v in values) and not says_hourly(text):
            found = [(v, "year") for v in values]
    return found


def parse_comp_text(
        text: str | None, *, part_time: bool = False,
        currency: str = CURRENCY_DEFAULT) -> tuple[int | None, int | None]:
    """(low, high) a year from a pay line like `$120,000 - $160,000`, `$120K-$160K` or `up to $150K`; hourly
    figures are read as a 2,080-hour year and monthly ones as twelve months. A bonus, stipend or equity figure is not
    the pay ("$120,000 plus a $5,000 signing bonus" is $120,000). (None, None) when the line has no figure, or when
    `part_time` and the pay is hourly: a fractional or part-time role's hour is not a full-time year's."""
    if not text:
        return None, None
    found = _read(text, currency)
    if part_time and any(unit == "hour" for _, unit in found):
        return None, None
    years = [int(round(v * {"hour": 2080, "month": 12}.get(unit, 1))) for v, unit in found]
    if not years:
        return None, None
    return min(years), max(years)


def comp_ranges(text: str | None, currency: str = CURRENCY_DEFAULT) -> list[tuple[int, int, int, int]]:
    """Each range of a pay line apart, as (low, high, start, end) a year (the same reading as `parse_comp_text`): only
    when the line holds two or more ranges of two figures ("Zone A $130,000 - $150,000; Zone B $100,000 - $120,000"),
    else none, and the line is one band as `parse_comp_text` reads it."""
    if not text or in_other_currency(text, currency):
        return []
    ranges = []
    for start, end, found in _read_groups(text, currency):
        if len(found) == 2:
            years = [int(round(v * {"hour": 2080, "month": 12}.get(unit, 1))) for v, unit in found]
            ranges.append((min(years), max(years), start, end))
    return ranges if len(ranges) >= 2 else []


def says_hourly(text: str | None) -> bool:
    """Whether a pay line names its unit as the hour: "/hr", "per hour", "an hour" or "hourly"."""
    return bool(text and _HOURLY.search(text))


def hourly_range(text: str | None, currency: str = CURRENCY_DEFAULT) -> tuple[float, float] | None:
    """(low, high) dollars an hour when the line's pay is hourly, as it was posted (the same reading as
    `parse_comp_text`, so what a card shows and what the gates and the ask judge agree), else None. A line in another
    currency is not read (its figures would be shown as dollars)."""
    if not text:
        return None
    found = _read(text, currency)
    if not found or any(unit != "hour" for _, unit in found):
        return None
    values = [v for v, _ in found]
    return min(values), max(values)


def provisional_ask(low: int | None, high: int | None, wide_ratio: float = 1.5) -> int | None:
    """The estimated ask before research works one out: the middle of the posted band, or the one figure given. A band
    whose top is over `wide_ratio` times its bottom is too wide to judge (None: kept, left to later); no pay is None
    too."""
    if low and high:
        if high > wide_ratio * low:
            return None
        return int(round(low + 0.5 * (high - low)))
    return low or high or None


#: The smallest and largest year's pay that is believable (a posted line or a worked ask outside it is no pay figure).
PAY_FLOOR, PAY_CEILING = 20_000, 2_000_000

#: What a figure the pay gate compared is called, for the reason a role is given.
PAY_FROM = {"minimum": "posted minimum", "maximum": "posted maximum", "ask": "estimated ask"}


def pay_check(low: int | None, high: int | None, gates: Gates,
              worked: int | None = None) -> tuple[str, int | None, str]:
    """The pay gate on one role (docs/PRD.md 30.4): ("pass" | "fail" | "unknown", the figure compared, what it is).

    The amount is compared with the posted minimum, the posted maximum or the estimated ask, as the owner chose. The
    estimated ask is the one the analyst worked out (`worked`). Until then the posted range settles an ask-based gate
    only where it is certain (the owner, 2026-10-19: `posted_pay_verdict`): a middle `POSTED_MARGIN` or more under the
    amount fails, since no ask is above the middle, whatever the width of the band; a band the ask cannot be under the
    amount for passes; anything nearer is left for the analysis ("unknown"). With no posted pay the estimated ask is
    used whichever was chosen; with neither the role passes ("unknown": nothing to judge). One posted figure is both
    the minimum and the maximum. The one rule for every path that judges a role: the gate-facts step before analysis,
    the re-gate and the settle after research all come here (docs/PRD.md 39.11)."""
    amount = gates.comp_floor
    if not amount:
        return "unknown", None, ""
    if worked is not None and not PAY_FLOOR <= worked <= PAY_CEILING:
        worked = None  # an ask that is no believable year's pay (a band in thousands read as dollars) is no ask
    low, high = low or high or None, high or low or None
    posted = low is not None
    if posted and gates.comp_against == "minimum":
        figure, source = low, PAY_FROM["minimum"]
    elif posted and gates.comp_against == "maximum":
        figure, source = high, PAY_FROM["maximum"]
    else:
        figure, source = (worked, PAY_FROM["ask"]) if worked is not None else (None, "")
        if figure is None and posted:
            figure = provisional_ask(low, high, gates.comp_wide_band_ratio)
            source = PAY_FROM["ask"]
            certain = posted_pay_verdict(low, high, gates)[0] == "fail"
            if figure is None and high is not None and high < amount:
                figure, source = high, PAY_FROM["maximum"]
            elif figure is None and certain:  # too wide to find the middle, but the middle is under all the same
                figure = int(((low or 0) + (high or 0)) / 2)
            elif figure is not None and figure < amount and not certain:
                figure = None  # the middle is under, but no ask is certain to be: left for the analysis
    if figure is None:
        return "unknown", None, ""
    return ("fail" if figure < amount else "pass"), figure, source


#: The most the estimated ask can sit above the middle of a posted range (comp.py, method v4): the ask is at most the
#: likely offer, which is at most the midpoint, except the round-up to the next $1,000 that lifts a single figure or a
#: range under $2,000 wide by less than $1,000.
POSTED_MARGIN = 1_000


def posted_pay_verdict(low: int | None, high: int | None, gates: Gates) -> tuple[str, str]:
    """What the posted range alone settles of an ask-based pay gate, before any analysis: ("fail" | "pass" | "unknown",
    the evidence). A midpoint at least `POSTED_MARGIN` under the floor is a certain fail (no ask is above it); a bottom
    at or above the floor is a certain pass (no ask is below it); anything else, or no range, or a gate that is not on
    the estimated ask, is unknown (left for the analysis). Hourly pay is annualised by `parse_comp_text`."""
    floor = gates.comp_floor
    if not floor or gates.comp_against != "ask":
        return "unknown", ""
    low, high = low or high or None, high or low or None
    if low is None or high is None:
        return "unknown", ""
    low, high = min(low, high), max(low, high)
    mid = (low + high) / 2
    sign = sign_of(gates.pay_currency)
    posted = f"{sign}{low:,}" if low == high else f"{sign}{low:,}-{sign}{high:,}"
    if mid <= floor - POSTED_MARGIN:
        return "fail", (f"the posted {posted} has its midpoint at {sign}{mid:,.0f}, at least {sign}{POSTED_MARGIN:,} "
                        f"under the {sign}{floor:,} pay floor, so the estimated ask is under it")
    if low >= floor:
        return "pass", f"the posted {posted} starts at or above the {sign}{floor:,} pay floor"
    return "unknown", ""


def mostly_below_floor(low: int | None, high: int | None, floor: int) -> tuple[int, int] | None:
    """The posted range (low, high) when its middle is under the floor but its top reaches it: a role the pay gate keeps
    (the gate closes a role only when the top is under the floor) that the owner wants told, and the ranker given. None
    for no floor, no range, a range whose middle reaches the floor, or one whose top does not (the gate closes that)."""
    if not floor or not low or not high or low >= high:
        return None
    return (low, high) if (low + high) / 2 < floor <= high else None


def below_floor_words(band: tuple[int, int], currency: str | None = None) -> str:
    sign = sign_of(currency)
    return f"Pay mostly below your floor: {sign}{band[0]:,}–{sign}{band[1]:,}"


def age_in_days(posted: date | None, found: date | None, today: date) -> int | None:
    """Days since the posting's own date; failing that since the day it was first seen; None when neither is known
    (an unknown age is never stale)."""
    when = posted or found
    if when is None:
        return None
    return max((today - when).days, 0)


#: A word that is no place: a count of places ("26 Locations", which is all a job system's list says of a posting that
#: has several), "Multiple Locations", "Various", or a placeholder ("N/A", "Not stated").
_VAGUE = (r"(?:(?:\d+|multiple|various|several|many)\s+)?locations?|various|n\s*/\s*a|none|unknown|unspecified|tbd|"
          r"not\s+(?:stated|specified|given|provided|available|listed)")
#: A location that says nothing about where the work is (an empty one too): no place and no country.
_SAYS_NOTHING = re.compile(rf"^\W*(?:{_VAGUE})?\W*$", re.I)
_COUNTED = re.compile(r"^\W*(\d+)\s+locations?\W*$", re.I)


def says_no_place(location: str | None) -> bool:
    """Whether a location says nothing about where the work is: empty, or only a word that is no place ("26 Locations",
    "Multiple Locations", "N/A", "Not stated"). Such a place is unknown: it neither passes nor fails the work location
    gate, and the filter goes on to the next step instead of stopping the posting."""
    return bool(_SAYS_NOTHING.match(location or ""))


def counted_places(location: str | None) -> int | None:
    """How many places a location that is only a count names ("26 Locations": 26), else None."""
    found = _COUNTED.match(location or "")
    return int(found.group(1)) if found else None


# --- a location written as free text ---------------------------------------------------------------------------------
#
# A scout or a reader writes the place as a sentence as often as a town: "Not stated (HOLD)", "US, work mode not
# stated", "Remote or Atlanta, GA (listing conflicts: ...)", "United States Work at Home". The gate reads it in pieces.

#: What ends one piece of a written place: a comma, semicolon, colon, slash, bar or bracket, or a dash with spaces round
#: it ("N/A" is taken out first: its slash is no break).
_PIECES = re.compile(r"[,;:|/()\[\]]|\s[-\N{EN DASH}\N{EM DASH}]\s|[\N{EN DASH}\N{EM DASH}]")
#: A piece that is a note about the posting and no place: "not stated", "work mode not stated", "posting does not say",
#: "no city or work mode in JD", "HOLD".
_NOTE = re.compile(
    r"\b(?:not|no|never|unknown|unspecified|unclear|tbd|hold|stated|specified|mentioned|posting|listing|jd)\b"
    r"|\w+n(?:'|\N{RIGHT SINGLE QUOTATION MARK})t\b", re.I)
#: The words in a piece that name no town: a country (for hybrid and in person that is no place), a way of working, a
#: count, and the small words between them.
_NO_TOWN = re.compile(
    r"(?<![a-z])(?:united states|usa|u\.s\.a?\.?|us|nationwide|north america"
    r"|remote(?:ly)?|hybrid|on[\s-]?site|in[\s-]?(?:office|person)|flexible|telecommut\w*|wfh|home[\s-]?based"
    r"|work(?:ing)?[\s-]+(?:at|from)[\s-]+home"
    r"|\d+|multiple|various|several|many|other|others|locations?|and|or|in|the|a|an|of|at|to|for|from|with|within"
    r"|only|if|based)(?![a-z])", re.I)
#: A posting that says it is remote: the word, and the other ways a board says it ("Work at Home", "Telecommuter"). A
#: remote that is denied ("not remote", "no remote work", "remote work is not available") is not one; "remote not
#: stated" does not deny it either, it only does not say.
_REMOTE = re.compile(
    r"\b(?:remote(?:ly)?|telecommut\w*|wfh|home[\s-]?based|work(?:ing)?[\s-]+(?:at|from)[\s-]+home)\b", re.I)
_REMOTE_DENIED = re.compile(
    r"\b(?:not|non|no|never|without)\b[\s-]+"
    r"(?:(?:fully|completely|entirely|full|100%|a|an|any|eligible|for)[\s-]+){0,2}"
    r"(?:remote|telecommut\w*|work(?:ing)?[\s-]+(?:at|from)[\s-]+home)"
    r"|\bremote\w*(?:\s+work)?\s+(?:is\s+|are\s+)?"
    r"(?:not\s+(?:available|allowed|offered|possible|permitted|supported|an\s+option|eligible)|unavailable)\b", re.I)
#: The words that say a job is hybrid, or remote (a place's or a posting's text), which code reads a way of working by
#: (`posting_facts._MODE_WORDS` takes them from here).
HYBRID_WORDS = re.compile(r"\bhybrid\b", re.I)
REMOTE_WORDS = re.compile(r"\b(?:remote(?:ly)?|work(?:ing)?[\s-]+(?:from|at)[\s-]+home|telecommut\w*)\b", re.I)
#: A place that names hybrid or in person work as well as remote ("Remote or hybrid in Oakfield").
_OTHER_WAY = re.compile(r"hybrid|on[\s-]?site|in[\s-]?(?:office|person)", re.I)
#: A place that calls itself hybrid or on-site, and the days or weeks it names: it is saying which days are remote
#: ("Hybrid - Mon and Fri remote"), and a role that is remote some days is not remote.
_HYBRID = re.compile(r"hybrid|on[\s-]?site", re.I)
_DAYS = re.compile(
    r"\bdays?\b|\bweeks?\b|%|\bpartial|\boccasional"
    r"|\b(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day)?s?\b|\b(?:tuesday|wednesday|thursday|saturday)s?\b",
    re.I)
#: A remote that is open in every country, so open in the owner's.
_WORLDWIDE = re.compile(r"\b(?:global(?:ly)?|worldwide|world-wide|anywhere in the world|any country|all countries)\b",
                        re.I)


def _pieces(text: str) -> list[str]:
    """The pieces of a written place that are not notes about the posting."""
    text = re.sub(r"\bn\s*/\s*a\b", " ", text, flags=re.I)
    return [piece for piece in (x.strip() for x in _PIECES.split(text)) if piece and not _NOTE.search(piece)]


def _says_nothing(text: str) -> bool:
    """Whether a written place says nothing about where the work is once its notes are set aside: empty, a count or a
    placeholder, with or without a note after it ("Not stated (HOLD)", "Location not stated", "Multiple Locations
    (US)"). `says_no_place` is the same for a place that is only that."""
    return all(_SAYS_NOTHING.match(piece) for piece in _pieces(text))


#: The US states and the District, by name, and by two-letter code. A state alone names no town. "New York" and
#: "Washington" are left out: each is a city as much as a state.
_STATE_NAMES = frozenset((
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "west virginia", "wisconsin", "wyoming"))
_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NC ND OH OK OR PA RI "
    "SC SD TN TX UT VT VA WV WI WY DC".split())


def _is_state(rest: str) -> bool:
    """Whether what a piece has left, once the words that name no town are taken out, is a state's name or its code."""
    rest = " ".join(rest.split())
    return rest in _STATE_CODES or rest.lower() in _STATE_NAMES


def _names_a_town(text: str) -> bool:
    """Whether a written place names anything that could be a town: it does not when it is empty, a placeholder, a note,
    a country, a state or a way of working alone ("US, work mode not stated", "Hybrid", "United States (no city in
    JD)", "Indiana, United States"). A state's name beside a state's code ("Indiana, PA") is a town in that state."""
    rests = [" ".join(_NO_TOWN.sub(" ", piece).split()) for piece in _pieces(text)]
    rests = [r for r in rests if re.search(r"[^\W\d_]", r)]
    has_code = any(r in _STATE_CODES for r in rests)
    return any(not _is_state(r) or (has_code and r.lower() in _STATE_NAMES) for r in rests)


def _says_remote(text: str) -> bool:
    """Whether a written place says the work is remote: it does not when it denies it, and not when it is hybrid or
    on-site and gives the days (remote some days is hybrid)."""
    text = _REMOTE_DENIED.sub(" ", text)
    return bool(_REMOTE.search(text)) and not (_HYBRID.search(text) and _DAYS.search(text))


def names_a_town(location: str | None) -> bool:
    """Whether a written place names anything that could be a town, as the work location gate reads it: "United
    States", "Remote", "Hybrid" or "Not stated" do not, so a hybrid or in person role with only that is undecided."""
    return _names_a_town(location or "")


def says_remote(text: str) -> bool:
    """Whether a written place (lowercase) says the work is remote, as the work location gate reads it."""
    return _says_remote(text)


def _remote_ok(location: str | None, text: str, gates: Gates) -> bool | None:
    """The remote part of a role's place: closed when remote work is off, closed when the place is another country's
    (never when it says it is open worldwide), unknown with countries named and no place said."""
    if not gates.remote_ok:
        return False
    if gates.remote_countries:
        if _WORLDWIDE.search(text):
            return True
        if abroad(location, gates.remote_countries):
            return False
        if _says_nothing(text):  # nothing says which country: it cannot be told
            return None
    return True


def _in_person_ok(location: str | None, text: str, mode: str, gates: Gates) -> bool | None:
    """The hybrid and in person part of a role's place, judged on the towns the text names."""
    if not _names_a_town(text):  # no town: a placeholder, a note, a bare country or a way of working alone
        return None
    if mode == "hybrid":
        ways = [(gates.hybrid_ok, gates.hybrid_places)]
    elif mode == "onsite":
        ways = [(gates.onsite_ok, gates.onsite_places)]
    else:
        ways = [(gates.hybrid_ok, gates.hybrid_places), (gates.onsite_ok, gates.onsite_places)]
    ways = [(ok, names) for ok, names in ways if ok]
    if not ways:
        return False
    found = [place_match(location or "", name) for _, names in ways for name in names]
    if True in found or any(not names for _, names in ways):
        return True
    return None if None in found else False


def location_ok(
    location: str | None, work_mode: str | None, gates: Gates, *, unlisted_is_unknown: bool = True,
) -> bool | None:
    """True when the role may be worked the way and where it says, False when it may not, None when the posting
    doesn't say enough to tell (held, not guessed: the role is kept, with a note to check the place). With no work
    location gate every place passes. A location that says nothing (empty, a count such as "26 Locations", a
    placeholder, a bare country or a way of working, with or without a note: "Not stated (HOLD)", "US, work mode not
    stated") is unknown, never a pass and never a fail (`_names_a_town`), and so is a work mode that is none of
    `WORK_MODES` (a word an imported tracker holds, such as "local" or "lateral").

    Remote passes when remote work is on (and, with countries named, the place is not in another country, unless it
    says it is open worldwide; with countries named and no place stated, it is unknown). A place written as free text
    that says it is remote ("Remote or Atlanta, GA", "Hybrid/remote (US)", "United States Work at Home",
    "Telecommuter") and has no work mode is read that way even when it names hybrid, in person or a town too: the role
    can be worked remote, so the rest of the line is not held against it. When remote is closed to the owner (off, or
    in another country) and the place names hybrid or in person work too, the towns it names decide. Hybrid and in
    person pass when that way of working is on and a listed place is named; on with no places listed, anywhere. A
    place with no work mode, and no word in it for hybrid, in person or no remote, that is not listed is unknown, not a
    fail: nothing says the role is worked in person, and it is judged again when the work mode is known. With a work
    mode, or one of those words, a place that isn't listed fails, and a posting that lists several places passes when
    one of them is allowed. A listed town written with its state ("Oakfield, OH") is named by that town in that state
    only, and a posting that names the town and no state is unknown (`places.match`)."""
    if not gates.places_gated:
        return True
    mode = (work_mode or "unknown").strip().lower()
    if mode not in WORK_MODES:
        mode = "unknown"
    text = (location or "").strip().lower()
    if mode == "remote" or (mode == "unknown" and _says_remote(text)):
        remote = _remote_ok(location, text, gates)
        if remote is not False or mode == "remote" or not _OTHER_WAY.search(text):
            return remote
        # Remote is closed to the owner, but the place also names hybrid or in person work: the towns it names decide.
    in_person = _in_person_ok(location, text, mode, gates)
    says_how = _OTHER_WAY.search(text) or _REMOTE_DENIED.search(text)
    if unlisted_is_unknown and in_person is False and mode == "unknown" and not says_how:
        return None  # a place says nothing of how the work is done: not on site until something says so
    return in_person


def matching_place(location: str | None, work_mode: str | None, gates: Gates) -> str | None:
    """The one place of a posting listed in several (written apart with a semicolon) that passes the work location gate
    by itself, the first such; None when the posting names one place only, or none of them passes alone. It lets the
    line say which place of the many let the posting through."""
    pieces = [x.strip() for x in (location or "").split(";") if x.strip()]
    if len(pieces) < 2:
        return None
    return next((x for x in pieces if location_ok(x, work_mode, gates) is True), None)


#: The ways of working a posting could have when it states none (`fails_every_way`).
STATED_MODES = ("remote", "hybrid", "onsite")


def fails_every_way(location: str | None, work_mode: str | None, gates: Gates) -> bool:
    """Whether a place the work location gate cannot decide for want of the way of working fails it in every way the
    posting could have (the owner, 2026-10-23): with no way of working stated, a place that fails remote (the owner's
    countries), hybrid and in person (the owner's listed places) alike is a fail, since no missing fact can rescue it
    (a town abroad when remote is open only in the owner's country and in person only at their towns). Only a place the
    posting does name: one that says nothing ("26 Locations", "Not stated") stays unknown, and so does one any way of
    working could pass. Everything it compares is the owner's own settings (`gates`)."""
    mode = (work_mode or "unknown").strip().lower()
    if mode in (*STATED_MODES, "restricted_remote"):
        return False
    if not (location or "").strip() or says_no_place(location):
        return False
    return all(location_ok(location, way, gates) is False for way in STATED_MODES)


#: The way of working a posting that states none is judged as (the owner, 2026-11-05, docs/PRD.md 30.2 and 48.14 e), in
#: the words `location_ok` reads, and what a gate says of
#: it. Never stored on a posting or a role: it is what the work location gate assumes while nothing states a way.
#: The words a stop on the assumption gives (the default, on-site, is `ASSUMED_WAY_DEFAULT`; the owner's choice is
#: `Gates.assumed_way`).
ASSUMED_WAY_WORDS = "on-site assumed: the posting states no remote or hybrid"


def assumed_way_words(way: str | None) -> str:
    """What a line says of the way a posting that states none was judged as (`Gates.assumed_way`)."""
    if (way or ASSUMED_WAY_DEFAULT) == ASSUMED_WAY_DEFAULT:
        return ASSUMED_WAY_WORDS
    if way == "unknown":
        return "way of working not stated: check it"
    return f"{way} assumed: the posting states no way of working"


#: The words of a place that state a way of working the gate's own reading (`_REMOTE`, `_OTHER_WAY`) does not know: a
#: virtual office or address, "anywhere", "nationwide", home teleworkers, a flexible place. "Anywhere in Country",
#: "Virtual Office", "Home Teleworkers" and "Flexible" must not be judged as in person. They state a way, not one the
#: gate can judge, so the way stays unknown, as before.
_WAY_WORDS_OF_A_PLACE = re.compile(r"\b(?:virtual|anywhere|nationwide|telework\w*|flexible)\b", re.I)
#: The words of a posting's text that say a job is hybrid or remote: the words code reads a way of working by, and
#: the two more a board writes (teleworking, "WFH").
_WAY_WORDS_OF_A_TEXT = re.compile(
    rf"{HYBRID_WORDS.pattern}|{REMOTE_WORDS.pattern}|\btelework\w*|\bwfh\b", re.I)


#: What joins two words of one phrase: a space on the same line, or a hyphen with none around it, so a tag ("Hybrid",
#: "Remote -") is never joined to the next line or field.
_JOIN = r"(?:[ \t]+|-)"
#: What joins two members of a list on one line ("cloud, hybrid, and on-premises", "agile/hybrid", "cloud and hybrid").
_LISTED = r"(?:[ \t]*[,/][ \t]*(?:(?:and|or|and/or)[ \t]+)?|[ \t]+(?:and|or|and/or|&)[ \t]+)"
_CLOUD = r"(?:(?:public[ \t]+|private[ \t]+)?cloud(?:-native|-based)?|multi-?cloud|aws|azure|gcp|saas)"
_ON_PREM = r"on[ \t-]?prem\w*"
_HOSTED = rf"(?:{_CLOUD}|{_ON_PREM}|edge|ot|self-hosted)"
#: What is hosted: the thing that a list of hosts is said of. Plural for the words a workplace uses too.
_HOSTED_NOUN = (r"(?:environments|infrastructures?|architectures?|estates?|networks?|networking|connectivity"
                r"|deployments?|integrations?|platforms|solutions|workloads|identity|technolog(?:y|ies)"
                r"|operating[ \t]+models?)")
_METHOD = r"(?:agile|waterfall|scrum|kanban|safe|traditional|predictive|iterative)"
_METHOD_NOUN = (r"(?:(?:(?:project|program|programme|product|portfolio|software|technology|development)[ \t-]+)*"
                r"(?:deliver(?:y|ies)|methodolog(?:y|ies)|management|methods|frameworks?|approaches|sdlc|development))")
#: The words after a phrase that make it speak of the job and not of technology: a job title or a role ("Remote Support
#: Engineer", "Hybrid technical program manager role"), or work itself ("an agile, hybrid approach to working"), at
#: most two words on; or the days or the office, in the same sentence ("hybrid delivery, two days in the office").
_OF_THE_JOB = (
    r"(?![ \t]+(?:[\w&/+-]+[ \t]+){0,2}(?:engineers?|analysts?|architects?|managers?|specialists?|consultants?"
    r"|developers?|administrators?|technicians?|representatives?|reps?|agents?|associates?|assistants?|coordinators?"
    r"|directors?|leads?|leaders?|officers?|advis[eo]rs?|scientists?|nurses?|clerks?|operators?|supervisors?"
    r"|strategists?|designers?|programmers?|experts?|executives?|interns?|roles?|positions?|jobs?|opportunity|entry"
    r"|careers?|team|staff|work|working|workplaces?|workforce|workers?|ways|schedules?|policy)\b)"
    r"(?![^.\n]{0,60}\b(?:days?|in[ \t-](?:the[ \t]+|our[ \t]+)?office)\b)")
#: "hybrid" or "remote" said of technology or method, which is no way of working (the owner, 2026-12-14: "hybrid cloud",
#: "agile or hybrid delivery methodologies", "hybrid identity environments", "remote access", "remote monitoring",
#: "remote desktop", "remote sensing", "remote patient monitoring"). Narrow on purpose: in doubt the posting still
#: speaks of a way. A word that work is described by too ("hybrid approach", "hybrid system", "hybrid environments",
#: "hybrid solutions") counts only beside a host or a method, and nothing counts that is said of the job ("this job is
#: remote support", `_OF_THE_JOB`).
_TECH_WAY = re.compile(
    r"(?<!\bis )(?<!\bare )(?<!\bbe )(?:"
    # one thing: "hybrid cloud", "hybrid network architecture", "hybrid delivery"
    rf"\bhybrid{_JOIN}(?:{_CLOUD}s?|{_ON_PREM}|identity|infrastructures?|architectur(?:es?|al)|network(?:s|ing)?"
    r"|connectivity|deployments?|integrations?|search|retrieval|exchange|edge|compute"
    r"|data[ \t]+(?:architectures?|platforms?|cent(?:er|re)s?)"
    r"|it[ \t]+(?:environments?|infrastructures?|estates?)|technical[ \t]+delivery"
    r"|technology[ \t]+(?:solutions?|delivery|environments?|platforms?|estates?)|technologies"
    r"|deliver(?:y|ies)|methodolog(?:y|ies)|(?:project|program|programme)[ \t-]+management)\b"
    # "hybrid environments" with a host named right after it
    rf"|\bhybrid[ \t]+environments\b(?=[^.\n]{{0,40}}\b(?:{_CLOUD}|{_ON_PREM}|data[ \t]+cent(?:er|re)s?)\b)"
    # in a list of hosts: "cloud and hybrid environments", "hybrid or on-premises environments"
    rf"|\b(?:{_HOSTED}{_LISTED})+hybrid(?:{_LISTED}{_HOSTED})*[ \t]+(?:(?!work)\w+[ \t]+)?{_HOSTED_NOUN}\b"
    rf"|\bhybrid(?:{_LISTED}{_HOSTED})+[ \t]+(?:(?!work)\w+[ \t]+)?{_HOSTED_NOUN}\b"
    rf"|\b(?:{_CLOUD}{_LISTED}{_ON_PREM}|{_ON_PREM}{_LISTED}{_CLOUD}){_LISTED}hybrid\b"
    # in a list of methods: "agile or hybrid delivery", "agile, waterfall, or hybrid", "hybrid agile/waterfall"
    rf"|\b(?:{_METHOD}{_LISTED})+hybrid(?:{_LISTED}{_METHOD})*[ \t]+{_METHOD_NOUN}\b"
    rf"|\bhybrid(?:{_LISTED}{_METHOD})+[ \t]+{_METHOD_NOUN}\b"
    rf"|\bwaterfall{_LISTED}(?:{_METHOD}{_LISTED})*hybrid\b"
    rf"|\bhybrid(?:{_LISTED}|[ \t]+)(?:{_METHOD}{_LISTED})*waterfall\b"
    # remote: the thing that is reached from afar, and the far place itself
    rf"|\bremote{_JOIN}(?:access|(?:patient{_JOIN})?monitoring|desktops?|sensing|servers?|connectivity"
    r"|support[ \t]+(?:tools?|tooling|technolog(?:y|ies)|software|sessions?|platforms?)"
    r"|diagnostics|stroke|code[ \t]+execution|procedure[ \t]+calls?"
    r"|data[ \t]+(?:collection|acquisition|capture|replication|cent(?:er|re)s?)"
    r"|sites|areas|communities|villages|clinics)\b"
    r"|\b(?:manag(?:e|es|ing)|terraform)[ \t]+remote[ \t]+state\b"
    r"|\bremote[ \t]+(?:and|or)[ \t]+(?:urban|rural)\b"
    rf"){_OF_THE_JOB}", re.I)


def states_a_way(work_mode: str | None, location: str | None) -> bool:
    """Whether a way of working is stated, by the way of working itself (one of `STATED_MODES`, or restricted remote)
    or by the words of the place: it says it is remote, hybrid or on-site, or denies remote ("Remote or Atlanta, GA",
    "Hybrid - Oakfield", "not remote"), or uses a word of a way the gate does not read (`_WAY_WORDS_OF_A_PLACE`:
    "Virtual Office", "Anywhere in Country"). The work location gate reads the first words itself (`location_ok`), so a
    place that says one is never assumed on-site; a way that is empty, "unknown" or a word the gate does not know is
    none."""
    if (work_mode or "").strip().lower() in (*STATED_MODES, "restricted_remote"):
        return True
    text = (location or "").strip().lower()
    return bool(_says_remote(text) or _OTHER_WAY.search(text) or _REMOTE_DENIED.search(text)
                or _WAY_WORDS_OF_A_PLACE.search(text))


def text_states_a_way(text: str | None) -> bool:
    """Whether a posting's text has a word of hybrid or remote work in it anywhere ("#LI-REMOTE", "Work arrangement
    Remote", "Location-based hybrid policy", "follows a hybrid work model"), outside a remote that is denied ("not
    remote", "remote work is not available": `_REMOTE_DENIED`, as the gate reads a place). Code reads only some of these
    as the way of working of this job (`posting_facts.mode_from_text`); the rest still say the posting speaks of one, so
    a posting that has one is never taken to state none (the owner, 2026-11-05). On-site words say nothing of the kind:
    the assumption is already that."""
    return bool(_WAY_WORDS_OF_A_TEXT.search(_TECH_WAY.sub(" ", _REMOTE_DENIED.sub(" ", text or ""))))


def is_excluded(company: str | None, gates: Gates) -> bool:
    name = (company or "").strip().lower()
    return bool(name) and any(re.search(rf"\b{re.escape(e)}\b", name) for e in gates.excluded_employers)


def role_facts(role: dict, gates: Gates, today: date) -> dict:
    """What the screening process compares for one reported role. `role` is the scout's dict (company, title,
    location, work_mode, comp, comp_min, comp_max, posted, found, fit)."""
    low, high = role.get("comp_min"), role.get("comp_max")
    if hourly_part_time(role.get("title"), role.get("comp")):
        low = high = None  # a part-time hour is no full-time year, whatever figure an earlier reading stored
    elif in_other_currency(role.get("comp"), gates.pay_currency):
        low = high = None  # pay in another currency than the owner's is left as posted and not judged
    elif low is None and high is None:
        low, high = parse_comp_text(role.get("comp"), currency=gates.pay_currency)
    low = int(low) if low else None
    high = int(high) if high else None
    posted = as_date(role.get("posted"))
    found = as_date(role.get("found"))
    target = role.get("target_role")
    own = gates.by_role.get(target) if target else None
    result, judged, judged_from = pay_check(low, high, gates)
    place_ok = location_ok(role.get("location"), role.get("work_mode"), gates)
    floor, stale_days = gates.comp_floor, gates.stale_days
    # What a gate says when it is the role's own that decides: the sentence the process drops a role with.
    says: dict[str, str] = {}
    if own is not None:
        # A role's own gates ADD to All's (docs/PRD.md 31.9): the role must pass both. Where All's already fails, All's
        # sentence stands; where only the role's fails, the role's does.
        own_place = location_ok(role.get("location"), role.get("work_mode"), own)
        if own_place is False and place_ok is not False:
            place_ok, says["location"] = False, own.says.get("location", "")
        elif place_ok is True and own_place is None:
            place_ok = None
        if own.comp_floor and result != "fail":
            own_result = pay_check(low, high, own)
            if own_result[0] == "fail" or result == "unknown":
                (result, judged, judged_from), floor = own_result, own.comp_floor
                if result == "fail":
                    says["compensation"] = own.says.get("compensation", "")
        if own.stale_days < stale_days:
            stale_days, says["age"] = own.stale_days, own.says.get("age", "")
    return {
        "key": match_key(role.get("company"), role.get("title")),
        # The score the reader's answers add up to. No gate reads it: it passes through to the stored role.
        "fit": int(role["fit"]) if role.get("fit") is not None else 0,
        "age_days": age_in_days(posted, found, today),
        # The posting age that makes a posting stale for this role: All's, or the role's own when that is lower.
        "stale_days": stale_days,
        "excluded": is_excluded(role.get("company"), gates),
        "location_ok": place_ok,
        "location": role.get("location") or "",
        "comp_max": high,
        "ask": provisional_ask(low, high, gates.comp_wide_band_ratio),
        # The figure the pay gate compared (empty when there is nothing to judge) and what it is, and the amount it was
        # compared with (All's, or the role's own when that gate is the one that judged).
        "comp_judged": judged, "comp_from": judged_from, "comp_floor": floor,
        # The sentences of the gates that are the role's own, where they are the ones that decide (empty otherwise: the
        # process uses All's `gates.says`).
        "says": says,
    }


def match_key(company: str | None, title: str | None) -> str:
    """The dedupe key: lowercased `company|title` (tracker_io.make_match_key), with every run of whitespace (a double
    space, a tab, a non-breaking space) folded to one space. The one place a key is made: a posting's, a reported
    role's and a stored role's must agree or a role is read, and dropped, twice. It is exact on purpose; whether
    two keys are one role written two ways is `same_role`'s to say."""
    return f"{' '.join((company or '').split()).lower()}|{' '.join((title or '').split()).lower()}"


def as_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
