"""The numbers a mission runs with, shown and changed on the mission they govern (docs/PRD.md 30.7).

They are fields of the profile's Settings document (`profile.Settings`), which used to have a page of its own. That
page is gone: each field moved to the mission whose work reads it, and Claude's peak hours, which hold every mission
that needs Claude, to a section of their own. Storage did not change: a save here is the next version of the
Settings document, with every other field kept, so the history is the profile's.

The four numbers of the queue's order (stale days, stale penalty, first hours, first-hours bonus) are no longer here:
they sit at the foot of Prioritization (docs/PRD.md 30.6, the owner, 2026-11-18) and save as the profile's Settings
document like any other part. `jobsearch/pipeline/deck.py` reads them from `profile.Settings` unchanged.

**Adding a setting to a mission is one line in `NUMBERS` below.** The registry drives the API (`fields` says what the
screen draws; `check` refuses what doesn't fit its kind and limits) and the screen draws whatever the API says, so
the frontend needs nothing. The field itself must exist on `profile.Settings` (a test checks that).

A mission's own done conditions (roles or employers to research, number of matches, most searches, finish by) are not
here: they belong to the mission row and are changed with `missions.change`.

A setting that is a count limit (the sites to learn a night) is marked `unlimited`: it takes -1, no limit
(`limits.py`), as well as a number in its range. Its help line says so.

Services flush; the route commits.
"""

import math
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import DomainError
from app.jobsearch import limits
from app.jobsearch.missions.record import ANALYSE, BROWSER, GO, READ, READ_MAIL, SCOUT
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Criteria, Settings

#: The section for Claude's peak hours, which applies to every mission that needs Claude. The missions' own keys are
#: `missions/record.py`'s.
PEAK = "peak_hours"
#: The section for what Find Gaps reads and what the Coach asks about the gaps it finds (not a mission: it runs when the
#: owner asks, from My Resume).
GAPS = "find_gaps"

#: What an input is: a whole number, a number from 0 to 1, a yes or no, a time of day (HH:MM) or a time zone name.
KINDS = ("whole", "fraction", "flag", "time", "zone", "choice")
_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


class NumbersError(DomainError):
    """A value that doesn't fit its setting. The message says what to fix."""

    status = 422


@dataclass(frozen=True)
class Number:
    #: The field of `profile.Settings`.
    name: str
    #: A short name; the screen also uses it in one line ("Research bar 50%").
    label: str
    #: One plain line saying what it does.
    help: str
    kind: str
    #: Limits, inclusive (whole numbers and fractions).
    low: float | None = None
    high: float | None = None
    #: Shown after the value ("%").
    unit: str = ""
    #: Whether it can be left blank (none set).
    optional: bool = False
    #: Whether it is a count limit, which takes -1 for no limit as well as a number in its range (`limits.py`).
    unlimited: bool = False
    #: For a `choice`: the values it takes, each with the words the screen shows.
    choices: tuple[tuple[str, str], ...] = ()


#: The registry: for each mission key, the Settings fields it governs, in the order the screen shows them.
NUMBERS: dict[str, tuple[Number, ...]] = {
    READ: (
        Number("classifier_min_examples", "Examples before it learns",
               "Once you've kept this many roles, the app learns your taste and puts the likeliest new postings "
               "first. It only changes the order: no posting is hidden or dropped.", "whole", 1, 10000),
        Number("no_reply_days", "Applied roles go quiet after",
               "How many days an Applied role can go without a reply before it moves to Gone Quiet. The days count "
               "from the day you applied or the last mail from the employer, whichever is later. Blank: never.",
               "whole", 1, 3650, " days", optional=True),
        Number("board_searches_a_night", "Most searches a night",
               "The most searches the night's read of a job board makes. Each of your titles in each place you "
               "search is one search; a night that runs out of room carries on where it stopped the next night.",
               "whole", 1),
        Number("board_read_grace_minutes", "Time given to finish after that",
               "A read still running this long after the night's end (the end of the off hours) is stopped, and the "
               "run is closed as failed with the step it was at.", "whole", 1, unit=" minutes"),
        Number("board_read_resume_hours", "A cut-short read carries on for",
               "A read the app's restart cut short carries on if it began no longer ago than this; an older one is "
               "closed as failed.", "whole", 1, unit=" hours"),
    ),
    READ_MAIL: (),  # its days of mail are on Notifications (`Settings.email_lookback_days`)
    SCOUT: (
        Number("site_projects_per_night", "Sites to learn a night",
               "How many of the sites you switched on that have no way to be read yet the scout starts learning in a "
               "night, the ones switched on longest ago first. -1 for no limit.",
               "whole", 1, 100, unlimited=True),
        Number("idle_search_gap_hours", "Gap between searches with no schedule",
               "How long an idle pool leaves between one search for new roles and the next when this mission has no "
               "\"every N hours\" schedule.", "whole", 1, unit=" hours"),
    ),
    BROWSER: (
        Number("unreadable_retry_hours", "Try an unreadable role again after",
               "A role the browser could not read, or whose posting it could not find, waits this long before its next "
               "try.", "whole", 1, unit=" hours"),
        Number("unreadable_tries", "Tries before a role is given up on",
               "After this many tries that found nothing, the role is left as it is with the reason on its card.",
               "whole", 1, unit=" tries"),
    ),
    ANALYSE: (),  # the roles to research a night is on the mission itself
    GO: (
        Number("second_impression_size", "Roles in Second Impression",
               "How many roles are on deck: the next best after Ready to Launch, each read line by line by the "
               "analyst. It is also how many roles the analyst reads at a time.",
               "whole", 1, unit=" roles"),
        Number("ready_to_launch_size", "Roles in Ready to Launch",
               "How many roles are in Ready to Launch: the day's list Launch in Browser builds packets for and opens.",
               "whole", 1, unit=" roles"),
        Number("research_start_multiple", "Start new research when First Impression holds",
               "New reads wait until First Impression holds at least this many times the Second Impression size in "
               "ranked roles, so the best of many is read first. 0: new reads never wait. Default 3.",
               "whole", 0, 100, " × the Second Impression size"),
        Number("chase_fresh_days", "Chase a missing posting only while at least",
               "A role in Followup needed has no text of its posting, so the browser goes to the employer's own "
               "posting to get it. It does that only while your Freshness hard pass would still pass the role this "
               "many days from now: with a pass of 15 days and this at 3, a role posted up to 12 days ago. A role "
               "past that waits in Followup needed. It is closed only when your Hard pass is next checked and it is "
               "over its limit (saving the Hard pass checks it), not as it gets older. A starred role and a "
               "role in Second Impression are always chased. With no Freshness hard pass set, every such role "
               "is chased. Default 3.", "whole", 0, 3650, " days of freshness are left"),
        Number("days_between_employer_applications", "Days between applications to the same employer",
               "Launch in Browser and the 6:30 tabs skip a role at an employer you applied to twice within this many "
               "days, and open the next role instead; a rejection frees a spot. The skipped role stays in Ready to "
               "Launch. Blank: off.",
               "whole", 1, 3650, " days", optional=True),
        Number("launch_browser", "Browser Launch opens its tabs in",
               "The first role opens in a new window of your own Chrome or Firefox, and each later one as a new tab of "
               "that window. The app reads nothing in them. If the browser isn't installed, the pages open in your "
               "default browser and the run says so.", "choice",
               choices=(("chrome", "Chrome"), ("firefox", "Firefox"))),
        Number("morning_tabs_late_minutes", "Morning tabs may still open after their time, for",
               "When the app was down at the time set for the morning tabs, it opens them on starting if no more than "
               "this long has passed; later, that morning is skipped.", "whole", 1, unit=" minutes"),
        Number("posting_check_from", "Morning posting check starts at",
               "The time of day, in your time zone, from which the night's check that each role's posting is still "
               "open may start.", "time"),
        Number("posting_check_until", "Morning posting check stops starting at",
               "The time of day, in your time zone, after which the night's posting check no longer starts.", "time"),
        Number("posting_check_fresh_hours", "A posting check stays good for",
               "A role whose posting was checked this recently is not checked again by Launch.", "whole", 1,
               unit=" hours"),
        Number("postings_per_check", "Roles checked in one call",
               "How many roles one posting check takes when roles come into Ready to Launch; the rest wait for the "
               "next call.", "whole", 1, unit=" roles"),
    ),
    GAPS: (
        Number("gap_postings_most", "Postings a Find Gaps run reads, at most",
               "The most postings one run reads for a role, one from each employer. More give a truer picture and "
               "cost more.", "whole", 1, unit=" postings"),
        Number("gap_postings_fewest", "Postings a Find Gaps run needs, at least",
               "A run with fewer postings than this is not started, or is sent to look for more.", "whole",
               1, unit=" postings"),
        Number("coach_questions_per_theme", "Questions the Coach asks for one gap theme, at most",
               "The most questions the Coach may ask for one Transferable or Unproven theme of a Find Gaps run.",
               "whole", 1, unit=" questions"),
        Number("opener_seconds_fewest", "Interview prep opener, spoken, at least",
               "The shortest the opener of an interview prep may run when spoken.", "whole", 1, unit=" seconds"),
        Number("opener_seconds_most", "Interview prep opener, spoken, at most",
               "The longest the opener of an interview prep may run when spoken.", "whole", 1, unit=" seconds"),
        Number("opener_words_fewest", "Interview prep opener, written, at least",
               "The fewest words the opener of an interview prep may have.", "whole", 1, unit=" words"),
        Number("opener_words_most", "Interview prep opener, written, at most",
               "The most words the opener of an interview prep may have.", "whole", 1, unit=" words"),
        Number("coach_first_recruiter_screen", "First-choice questions to ask a recruiter screen, at most",
               "The most questions the Coach marks first choice for the owner to ask in a recruiter screen.",
               "whole", 1, unit=" questions"),
        Number("coach_first_hiring_manager", "First-choice questions to ask a hiring manager, at most",
               "The most questions the Coach marks first choice for the owner to ask in a hiring manager round.",
               "whole", 1, unit=" questions"),
        Number("coach_first_panel", "First-choice questions to ask a panel, at most",
               "The most questions the Coach marks first choice for the owner to ask in a panel round.", "whole", 1,
               unit=" questions"),
        Number("coach_first_executive", "First-choice questions to ask an executive, at most",
               "The most questions the Coach marks first choice for the owner to ask in an executive round.",
               "whole", 1, unit=" questions"),
    ),
    PEAK: (
        Number("avoid_peak", "Avoid Claude's peak hours",
               "Peak hours burn tokens faster. When this is checked, no Claude work happens in the window: anything "
               "running stops, the run buttons are off, and everything waits until it ends. Uncheck it to run "
               "something now.", "flag"),
        Number("peak_start", "Peak hours start", "A time of day, in the time zone below.", "time"),
        Number("peak_end", "Peak hours end", "A time of day, in the time zone below.", "time"),
        Number("peak_zone", "Time zone",
               "The zone the peak hours are read in, by its name (Anthropic gives them in Pacific time).", "zone"),
    ),
}

BY_NAME: dict[str, Number] = {}
for _section in NUMBERS.values():
    for _number in _section:
        if _number.kind not in KINDS:
            raise ValueError(f"{_number.name}: no kind called {_number.kind!r}; the kinds are {', '.join(KINDS)}")
        if _number.name in BY_NAME:
            raise ValueError(f"{_number.name} is listed twice in NUMBERS")
        BY_NAME[_number.name] = _number


def searches_made(criteria: Criteria) -> int:
    """How many searches the owner's titles and places make: each title (`search_phrases`) in each place of "Locations
    to search", or in no place when there are none."""
    return len(criteria.search_phrases()) * max(1, len(criteria.search_locations))


def notes(settings: Settings, criteria: Criteria | None) -> dict[str, str]:
    """A line of fact beside a setting, by its name: how many searches the titles and places make beside "Most searches
    a night", so the owner can see whether the night has room for them. Empty without the criteria."""
    if criteria is None:
        return {}
    made = searches_made(criteria)
    room = settings.board_searches_a_night
    plural = "search" if made == 1 else "searches"
    line = f"Your titles and places make {made:,} {plural}."
    if made > room:
        line += f" That is more than {room:,}, so each night reads {room:,} of them and the next carries on after."
    return {"board_searches_a_night": line}


def fields(key: str, settings: Settings, criteria: Criteria | None = None) -> list[dict]:
    """What the screen draws for one mission (or `PEAK`): each setting, with its value now, and (`note`) the line of
    fact beside it when it has one (`notes`, which needs the criteria). Empty for a mission that has none."""
    said = notes(settings, criteria)
    out = []
    for n in NUMBERS.get(key, ()):
        out.append({"name": n.name, "label": n.label, "help": n.help, "kind": n.kind, "low": n.low, "high": n.high,
                    "unit": n.unit, "optional": n.optional, "unlimited": n.unlimited,
                    "value": getattr(settings, n.name), "note": said.get(n.name),
                    **({"choices": [{"value": v, "label": t} for v, t in n.choices]} if n.kind == "choice" else {})})
    return out


def _limits(n: Number) -> str:
    if n.low is not None and n.high is not None:
        words = f"{n.low:g} to {n.high:g}{n.unit}"
    else:
        words = f"at least {n.low:g}{n.unit}" if n.low is not None else f"at most {n.high:g}{n.unit}"
    return f"{words}, or -1 for no limit" if n.unlimited else words


def _one(n: Number, raw):
    """One value as the setting stores it, or a NumbersError."""
    blank = raw is None or (isinstance(raw, str) and not raw.strip())
    if blank and n.optional:
        return None
    if blank:
        raise NumbersError(f"{n.label}: needs a value")
    if n.kind == "flag":
        if not isinstance(raw, bool):
            raise NumbersError(f"{n.label}: yes or no")
        return raw
    if n.kind in ("whole", "fraction"):
        if isinstance(raw, bool):
            raise NumbersError(f"{n.label}: a number")
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise NumbersError(f"{n.label}: a number") from None
        if not math.isfinite(number):
            raise NumbersError(f"{n.label}: a number")
        if n.kind == "whole":
            if number != int(number):
                raise NumbersError(f"{n.label}: a whole number")
            number = int(number)
        if n.unlimited and number == limits.NO_LIMIT:
            return limits.NO_LIMIT
        if (n.low is not None and number < n.low) or (n.high is not None and number > n.high):
            raise NumbersError(f"{n.label}: {_limits(n)}")
        return number
    text = str(raw).strip()
    if n.kind == "choice":
        if text not in dict(n.choices):
            raise NumbersError(f"{n.label}: one of {', '.join(v for v, _ in n.choices)}")
        return text
    if n.kind == "time":
        m = _CLOCK.fullmatch(text)
        if not m:
            raise NumbersError(f"{n.label}: a time of day like 05:00")
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        raise NumbersError(f"{n.label}: no time zone called {text!r}, try a name like America/Los_Angeles") from None
    return text


def check(values: dict) -> dict:
    """The values as Settings stores them. A name no mission lists, or a value that doesn't fit, is a NumbersError."""
    if not isinstance(values, dict) or not values:
        raise NumbersError("nothing to change")
    unknown = sorted(set(values) - set(BY_NAME))
    if unknown:
        raise NumbersError(f"{', '.join(unknown)}: not a setting a mission lists")
    return {name: _one(BY_NAME[name], raw) for name, raw in values.items()}


def _in_order(merged: dict) -> None:
    """The settings that are a pair must make sense together: the fewest postings of a Find Gaps run is not over its
    most,
    and the morning posting check starts before it stops starting."""
    if merged["gap_postings_fewest"] > merged["gap_postings_most"]:
        raise NumbersError("Postings a Find Gaps run needs can't be more than the most it reads")
    for kind in ("seconds", "words"):
        if merged[f"opener_{kind}_fewest"] > merged[f"opener_{kind}_most"]:
            raise NumbersError(f"The fewest {kind} of the opener can't be more than the most")
    if merged["posting_check_from"] >= merged["posting_check_until"]:
        raise NumbersError("The morning posting check must start before it stops starting")


async def save(session: AsyncSession, owner: str, values: dict, *, by: str, why: str = "") -> int | None:
    """Store the values as the next version of the Settings document, every other field as it was. Returns the new
    version, or None when nothing changed."""
    checked = check(values)
    current = (await profile_store.current(session, owner)).settings
    _in_order({**current.model_dump(mode="json"), **checked})
    labels = ", ".join(BY_NAME[name].label.lower() for name in checked if getattr(current, name) != checked[name])
    try:
        return await profile_store.save(
            session, owner, "settings", {**current.model_dump(mode="json"), **checked}, by=by,
            why=" ".join(why.split()) or (f"changed {labels}" if labels else ""))
    except profile_store.ProfileError as exc:
        raise NumbersError(str(exc)) from exc
