"""The owner's profile as structure: what to look for (criteria), the hard rules (gates), how fit is scored (scoring)
and how the search runs (settings).

Each is a document the owner manages in the app, stored as versions (`profile/store.py`). Nothing here holds anyone's
preferences: a new install's documents are empty, every gate is off, and every role gets through. Each kind of gate
and ask is generic; the owner's values fill it in.

This module holds the criteria and the settings and puts the four documents together (`Profile`, `parse`); the rest is
split by job:
- `profile/base.py`: the kinds, `Part` and the outline of a posting;
- `profile/gates.py`: the gates, and the sentence the page shows for each;
- `profile/scoring.py`: the asks and rows of scoring, and the sentence the page shows for each;
- `profile/views.py`: the profile as the screening process (`engine_gates`, into `gates.Gates`), the scout
  (`for_scout`) and the readers (`look_for`, `for_titles`) are handed it.
"""

import re
from collections.abc import Iterable
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.jobsearch import ats, stages
from app.jobsearch.profile import agent_models
from app.jobsearch.profile import prices as price_table
from app.jobsearch.profile import work_order as work_rungs
from app.jobsearch.profile.base import KINDS, Part, drop_gone_fields
from app.jobsearch.profile.gates import GateSet
from app.jobsearch.profile.scoring import Ask, Group, Item, Scoring

# --- criteria: what to look for ----------------------------------------------------------------------------------


#: What the three numbers of What to look for and the Missions screen are when the owner sets none (`Criteria`,
#: `Settings`): the days back every source looks (`posted_within_days`: two, so a night that was missed is not lost),
#: the most roles one search run keeps, and the most searches the night's job board read makes. Defaults, not limits on
#: what the owner may type: any number from 1 is taken.
POSTED_WITHIN_DAYS = 2
MAX_ROLES_PER_RUN = 400
BOARD_SEARCHES_A_NIGHT = 60
#: Whether a compressed backup is made after the night's run, and how many days of backups are kept in the data folder
#: (`Settings`; the update's backup script reads the days from the database, and `scripts/lib/backupfile.py`'s
#: `DEFAULT_DAYS` is held equal to this by a test).
BACKUP_NIGHTLY = True
BACKUP_DAYS_KEPT = 7
#: What Agent Settings holds until the owner sets another (`Settings`): the longest session, the most steps of one
#: that does not use the browser, the minutes an item of each kind may take in the browser, and the items one browser
#: session takes.
LONGEST_SESSION_MINUTES = 45
MOST_STEPS = 80
SOURCE_ITEM_MINUTES, READ_ITEM_MINUTES, SCAN_ITEM_MINUTES = 5, 5, 15
BROWSER_ITEMS_PER_SESSION = 8
#: What What to look for holds until the owner sets another (`Criteria`): the results one search of the job board's
#: public search reads (two pages of ten), and what a search is aimed at when "Search now" gives no focus.
RESULTS_PER_SEARCH = 20
DEFAULT_FOCUS = "all of the profile's target functions"
#: What Where to look holds until the owner sets another (`Settings`): how often the browser scans a site again (hours),
#: how often a board with filters is read in full (days), the detail pages one site may be asked for in a night, the
#: most pages one site read walks, and the rules that switch a site off (failed learns allowed,
#: rounds a site's learning may run, days between the looks at an off site and how many are looked at in a night).
SCAN_AGAIN_HOURS = 8
FULL_READ_EVERY_DAYS = 6.5
DETAILS_A_NIGHT = 400
SITE_READ_PAGES = 400
#: The days of the week, Monday first, by the short names a grid (`Settings.run_hours`) holds.
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

#: The missions that have a grid in "When it runs" (`Settings.run_hours`), by the missions' keys
#: (`missions/record.py`; a test keeps the two lists equal). The sweep that closes stuck runs is housekeeping and has no
#: grid. Plain strings: this module cannot import the missions.
RUN_MISSIONS = ("read_boards", "scout_boards", "read_browser", "followup", "research_employers", "analyse_finds",
                "read_mail", "open_apply_tabs")
#: The missions whose work goes through Claude: the owner's peak-hours mask (`Settings.avoid_peak`) greys and holds
#: only these (reading boards and reading mail need no Claude). A test keeps this equal to the kinds' `needs_claude`.
CLAUDE_MISSIONS = frozenset({"scout_boards", "read_browser", "research_employers", "analyse_finds"})
#: The missions that search (boards, the scout's sites, the browser queue): the day's machinery (the order of the sites,
#: the day's caps, the time shared out over the sites, the budget's pace, the backup) works over the union of their
#: grids (`work/hours.DAY`). Employer research is left out on purpose: its default grid is every hour, which would make
#: the day 24 hours long whatever the searching grids say (the audit of 2.44.0, 2026-11-29).
NETWORK_MISSIONS = ("read_boards", "scout_boards", "read_browser", "followup")
#: The hours a grid cell stands for: 0 is midnight to 1 AM, 23 is 11 PM to midnight (the owner's own clock).
ALL_HOURS = tuple(range(24))
#: What each mission's grid holds until the owner sets it: what the mission does today (docs/PRD.md 25.10). The
#: boards, the scout, the browser queue and Follow up from 1 to 7 AM every day; research and analysis at every hour;
#: the mail at 5 AM and 5 PM; the apply tabs nothing (they are off until the owner ticks a cell).
DEFAULT_HOURS: dict[str, tuple[int, ...]] = {
    "read_boards": tuple(range(1, 7)), "scout_boards": tuple(range(1, 7)), "read_browser": tuple(range(1, 7)),
    "followup": tuple(range(1, 7)), "research_employers": ALL_HOURS, "analyse_finds": ALL_HOURS,
    "read_mail": (5, 17), "open_apply_tabs": ()}


def grid_of(hours: Iterable[int] | None = None, *,
            days: tuple[str, ...] = WEEKDAYS) -> dict[str, list[int]]:
    """One grid as it is stored: each weekday's name to the sorted hours ticked in it. `hours` gives each of `days` the
    same hours; the other days hold none."""
    same = sorted({int(h) for h in hours}) if hours is not None else []
    return {d: list(same) if d in days else [] for d in WEEKDAYS}


def default_run_hours() -> dict[str, dict[str, list[int]]]:
    return {m: grid_of(DEFAULT_HOURS[m]) for m in RUN_MISSIONS}


def clean_grid(raw) -> dict[str, list[int]] | None:
    """One stored grid read as a grid: each weekday's name (`WEEKDAYS`, in the week's order) to its whole hours 0 to 23,
    once, sorted. A weekday left out or holding no list has no hour ticked; a value that is no hour is dropped. None
    when `raw` is no grid at all."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[int]] = {}
    for day in WEEKDAYS:
        got = raw.get(day)
        hours = got if isinstance(got, list | tuple) else []
        out[day] = sorted({h for h in hours if isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23})
    return out
LEARN_TRIES = 2
LEARN_ROUNDS = 15
RECHECK_AFTER_DAYS = 30
RECHECKS_A_NIGHT = 10
#: What Agent Settings holds until the owner sets another (`Settings`): whether a small model reads the place, the pay
#: and the way of working of a posting; the minutes a run nothing has heard from is let go before it is closed as
#: failed;
#: the hours an agent that has not called the app is shown as offline and the minutes one that said nothing while it
#: held a search is shown as stuck; the stages whose employers are researched; and the bands of the scale that ranks
#: roles.
SMALL_MODEL_READS_FACTS = True
SILENT_RUN_MINUTES = 120
AGENT_OFFLINE_HOURS = 26
AGENT_STUCK_MINUTES = 30
USAGE_LIMIT_RETRY_MINUTES = 30
RESEARCH_STAGES = (stages.SECOND_IMPRESSION, stages.READY_TO_LAUNCH, stages.APPLIED, stages.ACTIVE_DISCUSSION)
#: The scale a ranker scores a posting on (least score, what it means), highest first.
RANKING_BANDS = (
    (90, "squarely one of the target roles at a level the candidate wants"), (70, "strong"),
    (50, "plausible with a stretch"), (30, "weak"), (0, "not a fit"),
)
#: What the Missions screen holds until the owner sets another (`Settings`, `missions/numbers.py`): the hours an idle
#: pool leaves between searches when the Scout mission has no schedule; the minutes the night's board
#: read is given after the night's end to finish and the hours a read the app's restart cut short may still carry
#: on; the minutes after its time that the morning tabs may still open; the morning posting check's window (the time it
#: starts and the time it stops starting), the hours a check stays good and the roles it checks in one call; the hours a
#: Launch tab and any other tab stay open; the hours an unreadable role waits and the tries it gets; and what Find Gaps
#: reads and asks.
IDLE_SEARCH_GAP_HOURS = 4
BOARD_READ_GRACE_MINUTES = 30
BOARD_READ_RESUME_HOURS = 20
MORNING_TABS_LATE_MINUTES = 75
POSTING_CHECK_FROM = "06:45"
POSTING_CHECK_UNTIL = "07:45"
POSTING_CHECK_FRESH_HOURS = 12
POSTINGS_PER_CHECK = 15
UNREADABLE_RETRY_HOURS = 24
UNREADABLE_TRIES = 3
GAP_POSTINGS_MOST = 10
GAP_POSTINGS_FEWEST = 5
COACH_QUESTIONS_PER_THEME = 2
OPENER_SECONDS_FEWEST = 60
OPENER_SECONDS_MOST = 90
OPENER_WORDS_FEWEST = 120
OPENER_WORDS_MOST = 240
#: The most first-choice questions the Coach has the owner ask, by round (docs/PRD.md 15.2.8).
COACH_FIRST_CHOICES = {"recruiter_screen": 2, "hiring_manager": 5, "panel": 1, "executive": 2}


def number_or_default(default, value, *, whole: bool = True, least: float = 1):
    """A stored number of a setting that has a least: a value that is no number, not whole where it must be, or under
    the least reads as the default (the setting's one definition), and never fails the part's load."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    if value < least or (whole and value != int(value)):
        return default
    return int(value) if whole else value

#: The texts of a target role, in the order a posting reads (the page shows them under these headers).
ROLE_TEXT = ("description", "responsibilities", "qualifications", "preferred", "compensation")


class TargetRole(Part):
    """One job the owner is looking for (docs/PRD.md 30.5). A posting is judged against one role at a time, never a
    blend, and the role it matches is kept with it. `titles` are examples to judge against, not words a posting must
    carry; the texts are the parts of an ideal posting, in the owner's words."""

    name: str = ""
    titles: list[str] = []
    description: str = ""
    responsibilities: str = ""
    qualifications: str = ""
    preferred: str = ""
    #: What the owner wants in pay and benefits. The hard floor is the Compensation gate and the points are Scoring's.
    compensation: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return " ".join(v.split())

    @field_validator(*ROLE_TEXT)
    @classmethod
    def _part(cls, v: str) -> str:
        return v.strip()

    @field_validator("titles")
    @classmethod
    def _titles(cls, v: list[str]) -> list[str]:
        return [" ".join(t.split()) for t in v if t.strip()]

    def says_something(self) -> bool:
        """Whether the role has a name, example titles or a description: what a title can be judged against."""
        return bool(self.name or self.titles or self.description)

    def is_blank(self) -> bool:
        """Whether the role says nothing at all yet (a tab the owner opened and left empty)."""
        return not (self.name or self.titles or any(getattr(self, f) for f in ROLE_TEXT))

    def texts(self) -> dict[str, str]:
        """The role's own texts, in the order a posting reads (`ROLE_TEXT`): each role writes its own, none is shared
        (docs/PRD.md 31.5)."""
        return {f: getattr(self, f) for f in ROLE_TEXT}


class Criteria(BaseModel):
    """What the filter reads to decide whether a posting is the owner's kind of job (docs/PRD.md 30.5): the kind of
    employer (`company`, one text for them all) and the target roles, one for each kind of job the owner is looking
    for, each with its own example titles and texts. A posting is judged against one role at a time and the role it
    matches is kept. It says what the owner wants, never a list of counterexamples. A stored version may still hold
    `positioning` or `notes`, which no longer exist: they are read past (`drop_gone_fields`). `search_plan` is stored
    and not shown: the browser reader once read it (it searches each role's titles now)."""

    model_config = ConfigDict(extra="forbid")
    #: The phrases once typed into a site that needs a typed search. Kept as stored and no longer shown or read: the
    #: browser reader searches the target roles' example titles (PRD 30.8).
    search_plan: list[str] = []
    #: What kind of employer the owner wants: industry, size, how it is run.
    company: str = ""
    #: The places every job board search with a place is made in (PRD 30.x): each title is searched in each. An entry
    #: "Remote" (any case) asks the board's remote-only filter; any other is searched by its words. Empty: titles are
    #: searched with no place. The owner's own words, however many.
    search_locations: list[str] = []
    #: How many days back every source's search looks (What to look for, "Posted within"): the board's guest and
    #: signed-in searches, a site's own recency filter and the look-back of a site read between full reads. Two: a night
    #: that was missed is not lost. At least one day; no most.
    posted_within_days: int = Field(default=POSTED_WITHIN_DAYS, ge=1)
    #: The most roles one search run keeps (What to look for, "Most roles one search run keeps"): the scout's reports
    #: past it are left out, and the run's report says how many. At least one; no most.
    max_roles_per_run: int = Field(default=MAX_ROLES_PER_RUN, ge=1)
    #: The results one search of the job board's public search reads (What to look for, "Results per search"): its pages
    #: are ten results each, so this many results are this many tenths of a page, rounded up. At least one; no most.
    results_per_search: int = Field(default=RESULTS_PER_SEARCH, ge=1)
    #: What a search is aimed at when "Search now" is given no focus of its own (What to look for, "Search focus").
    #: Blank reads as the default.
    default_focus: str = DEFAULT_FOCUS
    target_roles: list[TargetRole] = []

    @model_validator(mode="before")
    @classmethod
    def _drop_gone(cls, data):
        return drop_gone_fields(data)

    @field_validator("company")
    @classmethod
    def _company(cls, v: str) -> str:
        return v.strip()

    @field_validator("results_per_search", mode="before")
    @classmethod
    def _results_or_default(cls, v):
        return number_or_default(RESULTS_PER_SEARCH, v)

    @field_validator("default_focus", mode="before")
    @classmethod
    def _focus_or_default(cls, v):
        text = " ".join(v.split()) if isinstance(v, str) else ""
        return text or DEFAULT_FOCUS

    @field_validator("search_locations")
    @classmethod
    def _locations(cls, v: list[str]) -> list[str]:
        seen: dict[str, str] = {}
        for place in v:
            words = " ".join(place.split())
            if words:
                seen.setdefault(words.lower(), words)
        return list(seen.values())

    @field_validator("search_plan")
    @classmethod
    def _plan(cls, v: list[str]) -> list[str]:
        return [p.strip() for p in v if p.strip()]

    @model_validator(mode="after")
    def _roles(self):
        ids = [r.id for r in self.target_roles]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"target role ids must be unique; repeated: {', '.join(repeated)}")
        return self

    def role(self, role_id: str | None) -> TargetRole | None:
        """The target role with this id, or None."""
        return next((r for r in self.target_roles if r.id == role_id), None) if role_id else None

    def search_phrases(self, first_only: bool = False) -> list[str]:
        """The phrases a site that needs a typed search is searched with, in the owner's browser (docs/PRD.md 30.8):
        each target role's example titles (a role with none is searched by its name), taken one role at a time so every
        role is searched before any is searched twice over; each phrase once, and every one: the titles are the
        owner's, so their number is the owner's. `first_only` gives the first round alone (one phrase for each
        role, its first title else its name, whitespace folded, blanks left out): what the page-only board visit types
        (`postings/person_read.terms_of`). The full list keeps the owner's text as written."""
        if first_only:
            out = []
            for r in self.target_roles:
                phrase = " ".join(((r.titles[0] if r.titles else None) or r.name or "").split())
                if phrase and phrase.lower() not in {x.lower() for x in out}:
                    out.append(phrase)
            return out
        lists = [r.titles or ([r.name] if r.name else []) for r in self.target_roles]
        out: list[str] = []
        seen: set[str] = set()
        for i in range(max(map(len, lists), default=0)):
            for titles in lists:
                if i < len(titles) and titles[i].lower() not in seen:
                    seen.add(titles[i].lower())
                    out.append(titles[i])
        return out

    def screen_phrases(self) -> list[str]:
        """All of the owner's own search words, for the title screen (`gating/title_screen.py`): every target role's
        example titles and its name, and the search plan's phrases."""
        return [*(t for r in self.target_roles for t in (*r.titles, r.name)), *self.search_plan]


# --- settings: how the search runs ------------------------------------------------------------------------------------


#: A nightly budget this large or larger is no limit: what the owner saved before there was a way to say so.
NO_BUDGET_FROM = 100000.0


#: What the queue's numbers are when the owner sets none (`Settings`): the numbers `pipeline` and `board` were first
#: written with (`pipeline.STALE_DAYS` and the others stand for these).
STALE_DAYS = 30
STALE_PENALTY = 21
GOLDEN_HOURS = 72
GOLDEN_BONUS = 20
RESEARCH_START_MULTIPLE = 3
#: How old a posting may be and still count as fresh in the queue's fit order, and the percent it adds
#: (`Settings.fresh_days`, `fresh_bonus`; 6 is the share of the old scale of 25 that the rule's 1.5 points were).
FRESH_DAYS = 14
FRESH_BONUS = 6
#: How far back a dated layoff counts as recent on an employer (`Settings.layoff_window_days`).
LAYOFF_WINDOW_DAYS = 730
#: The mail tabs a server that files mail into them is asked to leave out when the inbox is read
#: (`Settings.mail_leave_out_tabs`).
MAIL_LEAVE_OUT_TABS = ("promotions", "social", "forums")
#: How many roles Second Impression and Ready to Launch each hold (`Settings.second_impression_size`,
#: `ready_to_launch_size`).
DAILY_SIZE = 15
#: Days of freshness a role in Followup needed must have left for the app to chase its posting (`CHASE_FRESH_DAYS`).
CHASE_FRESH_DAYS = 3
#: How many days back the mail is read, until the owner sets another (`Settings.email_lookback_days`).
EMAIL_LOOKBACK_DAYS = 60
#: Settings that are gone and may still be in a stored version (nothing reads them): "Apply queue at a time"
#: (2026-10-28), and, with the title pass, the reader hand-out and the packets mission, the titles judged a night, the
#: postings read a night, the packets a run and "Still worth it? after" (2026-10-30), and the lowest score for Ready to
#: Launch (`ready_minimum`, 2026-11-06: Ready is the top read roles by the one number, whatever they score), and the
#: operating rules (`rules`, 2026-11-21: shown on no screen since 2.15.0, so no longer sent to any agent either), and
#: when the app's Chrome was removed (2026-11-24) the choice of which Chrome the browser agents drove and the hours its
#: tabs stayed open (`browser_chrome`, `launch_tab_hours`, `other_tab_hours`), and when "When it runs" replaced the off
#: hours and the days to search (`off_hours_start`, `off_hours_end`, `search_days`: migration 0200 made their grids).
RETIRED_SETTINGS = frozenset({"apply_batch", "packets_per_run", "ready_stale_days", "titles_per_night",
                              "readers_per_night", "ready_minimum", "rules",
                              "map_window_start", "map_window_hours", "site_read_minutes", "board_read_minutes",
                              "browser_chrome", "launch_tab_hours", "other_tab_hours",
                              "off_hours_start", "off_hours_end", "search_days"})


class AgentChoice(BaseModel):
    """What one kind of agent runs on, as the owner chose it (`Settings.agent_models`): a model and an effort. A part
    left out is the kind's default (`agent_models.KINDS`)."""

    model_config = ConfigDict(extra="forbid")
    model: str | None = None
    effort: str | None = None

    @field_validator("model")
    @classmethod
    def _model(cls, v: str | None) -> str | None:
        if v is not None and v not in agent_models.MODELS:
            raise ValueError(f"one of {', '.join(agent_models.MODELS)}")
        return v

    @field_validator("effort")
    @classmethod
    def _effort(cls, v: str | None) -> str | None:
        if v is not None and v not in agent_models.EFFORTS:
            raise ValueError(f"one of {', '.join(agent_models.EFFORTS)}")
        return v


class Band(BaseModel):
    """One band of the ranking scale (Agent Settings): a posting that scores at least `least` and under the band above
    is a `meaning`."""

    model_config = ConfigDict(extra="ignore")
    least: int = Field(ge=0)
    meaning: str = Field(min_length=1)


def default_bands() -> list[Band]:
    return [Band(least=least, meaning=meaning) for least, meaning in RANKING_BANDS]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The classifier (docs/PRD.md 29.6, 31.1) ranks the postings that pass the gates, the likeliest first, and stops
    #: none: every one waits for the tabs' title check. It learns once the owner has this many positive examples; until
    #: then it ranks nothing and every posting still has its title checked.
    classifier_min_examples: int = Field(20, ge=1, le=10000)
    #: How many sites the Scout mission starts learning to read in a night (docs/PRD.md 29.1), the ones switched on
    #: longest ago first; -1: no limit. At least one: with none a waiting site would never be told when it starts. The
    #: default is 5 since 2.6.0 (it was 3); a value an owner saved stays as saved. A site the user has just added is
    #: learned at once (docs/PRD.md 29.11) and takes none of these.
    site_projects_per_night: int = Field(5, ge=-1, le=100)
    #: The starting-comp method's numbers (docs/PRD.md 26.6): the rules of thumb, the owner's to change. Coverage
    #: tiers as "least coverage:position" pairs, highest first.
    comp_tiers: str = "0.90:0.70, 0.75:0.60, 0.60:0.45, 0.45:0.30, 0:0.15"
    comp_transferable_weight: float = Field(0.5, ge=0, le=1)
    comp_stance_clamp: float = Field(0.10, ge=0, le=0.5)
    comp_stance_min_siblings: int = Field(3, ge=1, le=20)
    #: The likely offer: this share of the band's midpoint at no coverage, rising to the high one at full coverage
    #: (new-hire offers land at about 80 to 100% of a range's midpoint).
    comp_likely_low: float = Field(0.85, ge=0.5, le=1.2)
    comp_likely_high: float = Field(1.00, ge=0.5, le=1.2)
    #: The dollar step the expectation is rounded to and the width of the range under it. Blank (None): a share of the
    #: ask, so one setting fits low pay and high (`comp.round_step`, `comp.range_width`).
    comp_round_to: int | None = Field(None, ge=1, le=50000)
    comp_range_width: int | None = Field(None, ge=0, le=100000)
    #: What the expectation is (base salary or total compensation) and what it assumes (docs/PRD.md 26.10).
    comp_basis: Literal["base", "total"] = "base"
    comp_assumptions: str = ""
    #: Hold new Claude work during Claude's peak hours (docs/PRD.md 25.8): the window as times of day in its zone.
    #: Off for a new install (the owner, 2026-11-24); a version saved with it on keeps it.
    avoid_peak: bool = False
    peak_start: str = "05:00"
    peak_end: str = "11:00"
    #: Not anyone's own place: Anthropic publishes Claude's peak hours in Pacific time, so this is the provider's zone
    #: and the same window (in absolute time) for every user wherever they live. The owner's own zone is only used
    #: for the off hours and finish times.
    peak_zone: str = "America/Los_Angeles"
    #: "When it runs" (docs/PRD.md 25.10): for each scheduled mission (`RUN_MISSIONS`) a 7 x 24 grid of the owner's own
    #: clock hours, weekday name to the hours ticked in it (`work/hours.py` reads it). Nothing scheduled starts outside
    #: its mission's ticked hours; what the owner starts by hand runs at any time. A mission left out, or whose grid is
    #: no grid, holds its default (`DEFAULT_HOURS`); an empty grid is a mission the owner turned off.
    run_hours: dict[str, dict[str, list[int]]] = Field(default_factory=default_run_hours)
    #: The job systems the owner switched off on Where to look (`ats.SYSTEMS` keys): the night's read skips the
    #: employers that post on one of them.
    job_systems_off: list[str] = []
    #: Watch the job board of every employer with a role in play (docs/PRD.md 29.9), set at the top of Employers. Off
    #: unless the owner switches it on: an install, or an owner, who never touched it watches only what they chose.
    watch_in_play: bool = False
    #: Read the signed-out job search of a board whose runbook asks automated readers to stay away, in the night's read
    #: (docs/PRD.md path 48): the owner's own switch for the one read robots.txt does not allow. Off unless the owner
    #: switches it on (`registry.follow_board_on`) by hand through `PUT /sites/robots-exempt`. It is not the read of a
    #: site the user added, which has no switch (docs/PRD.md 55.12) and never looks at this field.
    read_robots_exempt: bool = False
    #: How many of the session lanes (session-1, session-2 ...) may work at once; one over it is told nothing is waiting
    #: and finishes what it has (`session_kinds.next_kind`). Default 1; a saved Settings version without it reads as 1.
    active_sessions: int = Field(1, ge=1, le=5)
    #: The most the app's own background sessions may cost in one off-hours window, in dollars at API prices
    #: (`budget.py`): paced across the window, and no new background session starts once it is reached. What the owner
    #: starts is never counted. None is no limit, and it is the default (the owner, 2026-10-19); a saved number of
    #: NO_BUDGET_FROM or more, once the stand-in for no limit, reads as None.
    nightly_budget: float | None = Field(None, ge=0)
    #: Backups (Agent Settings, "Backups"): after the night's run, once everything has stopped, the engine makes a
    #: compressed backup of the database in the data folder's `backups/`, and every backup older than the days kept is
    #: deleted. Off: no nightly backup (the backup before an update is made whatever this says). At least one day, no
    #: most; a stored value that is none of that reads as the default.
    backup_nightly: bool = BACKUP_NIGHTLY
    backup_days_kept: int = Field(BACKUP_DAYS_KEPT, ge=1)
    #: The most searches the night's job board read makes (the Read mission's "Most searches a night"): each title in
    #: each place is one. At least one; no most. The read carries on where it stopped the next night.
    board_searches_a_night: int = Field(default=BOARD_SEARCHES_A_NIGHT, ge=1)
    #: Where the app's reads leave from (docs/PRD.md 28.14): the path of a WireGuard config file the owner has, and the
    #: country, as a two-letter code, the reads must come out of. Both blank: the feature is off and every read leaves
    #: from this PC as before. The file is the owner's and never copied: the launcher's tunnel points at it.
    wireguard_config: str = ""
    search_from: str = ""
    #: The address of a search engine the owner runs (SearXNG style: it answers JSON for `?q=...&format=json`), which
    #: looks up a role with a title and a company but no link for the company's careers site (docs/PRD.md 32.3). Blank:
    #: the app does not search; it is the one read that leaves outside the tunnel (docs/PRD.md 28.14).
    search_engine_url: str = ""
    #: The model and the effort of each kind of agent (Agent Settings): a map from the kind's key
    #: (`agent_models.KINDS`) to its choice; a kind not in it runs on its default. The writer's steps are in it too.
    agent_models: dict[str, AgentChoice] = {}
    #: The longest one agent session may run before it is stopped, in minutes (Agent Settings); at least one, no most.
    longest_session_minutes: int = Field(default=LONGEST_SESSION_MINUTES, ge=1)
    #: The most steps (turns) a session that does not use the browser may take; at least one, no most.
    most_steps: int = Field(default=MOST_STEPS, ge=1)
    #: How long a browser session may run, in minutes; None is no limit.
    browser_session_minutes: int | None = Field(default=None, ge=1)
    #: How long a browser session may spend on one item, by kind of item: finding a role's posting (source), reading it
    #: and scanning a board's search. At least one minute each, no most.
    source_item_minutes: int = Field(default=SOURCE_ITEM_MINUTES, ge=1)
    read_item_minutes: int = Field(default=READ_ITEM_MINUTES, ge=1)
    scan_item_minutes: int = Field(default=SCAN_ITEM_MINUTES, ge=1)
    #: How many items one browser session takes before it is told to stop and a fresh one continues; at least one.
    browser_items_per_session: int = Field(default=BROWSER_ITEMS_PER_SESSION, ge=1)
    #: The owner's time zone (an IANA name such as "Europe/Paris"): where every night window, today and day count is
    #: read. Blank: the zone the install was set up with (`JOBSEARCH_TIMEZONE`, UTC when none).
    timezone: str = ""
    #: Where to look (docs/PRD.md 30.3a): how often the browser scans a site again, in hours; how often a board with
    #: filters is read in full, in days; the detail pages one site may be asked for in a night; the most pages one
    #: site read walks; and what switches a site off: the failed learns allowed it, the rounds its
    #: learning may run, the days between the looks at a site the app switched off, and how many of those are looked
    #: at in a night. Each at least one; no most. A stored value that is none of that reads as the default.
    scan_again_hours: int = Field(default=SCAN_AGAIN_HOURS, ge=1)
    full_read_every_days: float = Field(default=FULL_READ_EVERY_DAYS, ge=1)
    details_a_night: int = Field(default=DETAILS_A_NIGHT, ge=1)
    site_read_pages: int = Field(default=SITE_READ_PAGES, ge=1)
    learn_tries: int = Field(default=LEARN_TRIES, ge=1)
    learn_rounds: int = Field(default=LEARN_ROUNDS, ge=1)
    recheck_after_days: int = Field(default=RECHECK_AFTER_DAYS, ge=1)
    rechecks_a_night: int = Field(default=RECHECKS_A_NIGHT, ge=1)
    #: The websites the browser may work on (Where to look, "Websites the browser may work on"), by domain, subdomains
    #: included. Empty: every one. An item for any other site waits, held, until the list is widened
    #: (`browser/pace.in_scope`); the app's own page reads are not limited by it.
    browser_domains: list[str] = []
    #: The Missions screen (docs/PRD.md 30.7): each at least one, no most; a stored value that is none of that reads as
    #: the default. The hours an idle pool leaves between searches when Scout has no "every N hours"; the minutes the
    #: night's board read is given after the night's end,
    #: and the hours a read the restart cut short may carry on; the minutes after
    #: its time the morning tabs may still open; the morning posting check's window, how many hours a check stays good
    #: and how many roles a call checks; the hours a Launch tab and any other tab stay open; the hours an unreadable
    #: role waits before its next try and how many tries it gets; the most and fewest postings a Find Gaps run reads;
    #: the most questions the Coach asks for one gap theme.
    idle_search_gap_hours: int = Field(default=IDLE_SEARCH_GAP_HOURS, ge=1)
    board_read_grace_minutes: int = Field(default=BOARD_READ_GRACE_MINUTES, ge=1)
    board_read_resume_hours: int = Field(default=BOARD_READ_RESUME_HOURS, ge=1)
    morning_tabs_late_minutes: int = Field(default=MORNING_TABS_LATE_MINUTES, ge=1)
    posting_check_from: str = POSTING_CHECK_FROM
    posting_check_until: str = POSTING_CHECK_UNTIL
    posting_check_fresh_hours: int = Field(default=POSTING_CHECK_FRESH_HOURS, ge=1)
    postings_per_check: int = Field(default=POSTINGS_PER_CHECK, ge=1)
    unreadable_retry_hours: int = Field(default=UNREADABLE_RETRY_HOURS, ge=1)
    unreadable_tries: int = Field(default=UNREADABLE_TRIES, ge=1)
    gap_postings_most: int = Field(default=GAP_POSTINGS_MOST, ge=1)
    gap_postings_fewest: int = Field(default=GAP_POSTINGS_FEWEST, ge=1)
    coach_questions_per_theme: int = Field(default=COACH_QUESTIONS_PER_THEME, ge=1)
    #: The length of the opener in an interview prep, spoken (seconds) and written (words), the fewest and the most.
    opener_seconds_fewest: int = Field(default=OPENER_SECONDS_FEWEST, ge=1)
    opener_seconds_most: int = Field(default=OPENER_SECONDS_MOST, ge=1)
    opener_words_fewest: int = Field(default=OPENER_WORDS_FEWEST, ge=1)
    opener_words_most: int = Field(default=OPENER_WORDS_MOST, ge=1)
    #: First-choice questions to ask, by round: at least one a round.
    coach_first_recruiter_screen: int = Field(default=COACH_FIRST_CHOICES["recruiter_screen"], ge=1)
    coach_first_hiring_manager: int = Field(default=COACH_FIRST_CHOICES["hiring_manager"], ge=1)
    coach_first_panel: int = Field(default=COACH_FIRST_CHOICES["panel"], ge=1)
    coach_first_executive: int = Field(default=COACH_FIRST_CHOICES["executive"], ge=1)
    #: Agent Settings (docs/PRD.md 16.6). Whether a small model reads the place, the pay and the way of working of a
    #: posting before anyone analyses it (the Title check's model does: pick it above); the minutes a run or a session
    #: that has said nothing is let go before it is closed as failed; the hours an agent that has not called the app is
    #: shown as offline and the minutes one that said nothing while it held a search is shown as stuck (an agent heard
    #: from within the stuck minutes is live); the minutes work waits before it asks again when Claude's usage limit
    #: gave no time it lifts; what the dollar figures
    #: and the nightly budget are worked out from; the order the kinds of work are handed out in (`work_order.RUNGS`);
    #: the stages whose employers are researched; and the bands the ranking scale scores a posting on. A stored value
    #: that is none of that reads as the default.
    small_model_reads_facts: bool = SMALL_MODEL_READS_FACTS
    silent_run_minutes: int = Field(default=SILENT_RUN_MINUTES, ge=1)
    agent_offline_hours: int = Field(default=AGENT_OFFLINE_HOURS, ge=1)
    agent_stuck_minutes: int = Field(default=AGENT_STUCK_MINUTES, ge=1)
    usage_limit_retry_minutes: int = Field(default=USAGE_LIMIT_RETRY_MINUTES, ge=1)
    prices: dict[str, price_table.Price] = Field(default_factory=price_table.defaults)
    web_search_usd: float = Field(default=price_table.WEB_SEARCH_USD, ge=0)
    fallback_input_usd: float = Field(default=price_table.FALLBACK_INPUT_USD, ge=0)
    fallback_output_usd: float = Field(default=price_table.FALLBACK_OUTPUT_USD, ge=0)
    work_order: list[str] = Field(default_factory=lambda: list(work_rungs.DEFAULT))
    research_stages: list[str] = Field(default_factory=lambda: list(RESEARCH_STAGES))
    ranking_bands: list[Band] = Field(default_factory=default_bands)

    @model_validator(mode="before")
    @classmethod
    def _drop_retired(cls, data):
        """A saved version may still hold a setting that is gone (`RETIRED_SETTINGS`): it is read past, never refused,
        and the next save leaves it out."""
        if isinstance(data, dict) and RETIRED_SETTINGS & data.keys():
            data = {k: v for k, v in data.items() if k not in RETIRED_SETTINGS}
        return drop_gone_fields(data)

    @field_validator("email_lookback_days", mode="before")
    @classmethod
    def _blank_lookback_is_the_default(cls, value):
        """A version saved when the days were optional may hold none, or hold less than one day: either reads as the
        default, and never fails the whole Settings load."""
        if value is None or (isinstance(value, int) and not isinstance(value, bool) and value < 1):
            return EMAIL_LOOKBACK_DAYS
        return value

    @model_validator(mode="before")
    @classmethod
    def _fold_the_daily_number(cls, data):
        """A version saved with the one daily number (`apply_per_day`) reads as that number for each size the version
        does not give, so nothing changes until the owner edits a size (2026-10-28). The number itself reads as None."""
        if not isinstance(data, dict) or not data.get("apply_per_day"):
            return data
        old = data["apply_per_day"]
        data = {**data, "apply_per_day": None}
        if isinstance(old, int) and not isinstance(old, bool) and old > 0:
            for size in ("second_impression_size", "ready_to_launch_size"):
                if data.get(size) is None:
                    data[size] = old
        return data

    @field_validator("scan_again_hours", "details_a_night", "site_read_pages", "learn_tries",
                     "learn_rounds", "recheck_after_days", "rechecks_a_night", "idle_search_gap_hours",
                     "board_read_grace_minutes", "board_read_resume_hours",
                     "morning_tabs_late_minutes", "posting_check_fresh_hours", "postings_per_check",
                     "unreadable_retry_hours", "unreadable_tries",
                     "gap_postings_most", "gap_postings_fewest", "coach_questions_per_theme",
                     "opener_seconds_fewest", "opener_seconds_most", "opener_words_fewest", "opener_words_most",
                     "coach_first_recruiter_screen", "coach_first_hiring_manager", "coach_first_panel",
                     "coach_first_executive",
                     "silent_run_minutes",
                     "agent_offline_hours", "agent_stuck_minutes", "usage_limit_retry_minutes", "fresh_days",
                     "layoff_window_days",
                     "second_impression_size", "ready_to_launch_size", "backup_days_kept", mode="before")
    @classmethod
    def _whole_or_default(cls, v, info):
        return number_or_default(cls.model_fields[info.field_name].default, v)

    @field_validator("backup_nightly", mode="before")
    @classmethod
    def _backup_switch(cls, v):
        """The switch is a true or a false; anything else stored reads as the default."""
        return v if isinstance(v, bool) else BACKUP_NIGHTLY

    @field_validator("fresh_bonus", mode="before")
    @classmethod
    def _bonus_or_default(cls, v):
        return number_or_default(FRESH_BONUS, v, least=0)

    @field_validator("mail_leave_out_tabs", mode="before")
    @classmethod
    def _tabs_or_default(cls, v):
        """The tabs as a list of plain words (letters, digits, a hyphen), each once and in lower case; a stored value
        that is no list reads as the default, an empty list is kept (leave none out), and a word that is not plain is
        read without."""
        if not isinstance(v, list | tuple):
            return list(MAIL_LEAVE_OUT_TABS)
        out: list[str] = []
        for tab in v:
            word = tab.strip().lower() if isinstance(tab, str) else ""
            if re.fullmatch(r"[a-z0-9-]+", word) and word not in out:
                out.append(word)
        return out

    @field_validator("small_model_reads_facts", mode="before")
    @classmethod
    def _switch_or_default(cls, v):
        return v if isinstance(v, bool) else SMALL_MODEL_READS_FACTS

    @field_validator("web_search_usd", "fallback_input_usd", "fallback_output_usd", mode="before")
    @classmethod
    def _price_or_default(cls, v, info):
        return number_or_default(cls.model_fields[info.field_name].default, v, whole=False, least=0)

    @field_validator("prices", mode="before")
    @classmethod
    def _prices(cls, v):
        return price_table.read(v)

    @field_validator("work_order", mode="before")
    @classmethod
    def _order(cls, v):
        return work_rungs.read(v)

    @field_validator("research_stages", mode="before")
    @classmethod
    def _research_stages(cls, v):
        """The stages offered (`RESEARCH_STAGES`), each once, in the process's order; a stored value that is no list
        reads as the default, and one that names a stage that is not offered is read without it."""
        if not isinstance(v, list | tuple):
            return list(RESEARCH_STAGES)
        return [s for s in RESEARCH_STAGES if s in v]

    @field_validator("ranking_bands", mode="before")
    @classmethod
    def _bands(cls, v):
        """The bands with a score and words, the highest first and each score once; a stored value that is no list, or
        holds no band, reads as the default."""
        if not isinstance(v, list | tuple):
            return default_bands()
        found: dict[int, str] = {}
        for item in v:
            item = item.model_dump() if isinstance(item, Band) else item
            least = item.get("least") if isinstance(item, dict) else None
            meaning = item.get("meaning") if isinstance(item, dict) else None
            if (isinstance(least, int) and not isinstance(least, bool) and least >= 0
                    and isinstance(meaning, str) and meaning.strip()):
                found.setdefault(least, meaning.strip())
        return [{"least": k, "meaning": found[k]} for k in sorted(found, reverse=True)] or default_bands()

    @field_validator("posting_check_from", "posting_check_until", mode="before")
    @classmethod
    def _clock_or_default(cls, v, info):
        """A time of day as HH:MM; a stored value that is none reads as the default."""
        default = cls.model_fields[info.field_name].default
        m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", v.strip()) if isinstance(v, str) else None
        return f"{int(m.group(1)):02d}:{m.group(2)}" if m else default

    @field_validator("full_read_every_days", mode="before")
    @classmethod
    def _days_or_default(cls, v):
        return number_or_default(FULL_READ_EVERY_DAYS, v, whole=False)

    @field_validator("run_hours", mode="before")
    @classmethod
    def _run_hours(cls, v):
        """Every mission of `RUN_MISSIONS` has a grid: the one stored (`clean_grid`), else its default. A name that is
        no mission is dropped; a value that is no mapping at all reads as every mission's default."""
        stored = v if isinstance(v, dict) else {}
        defaults = default_run_hours()
        out = {m: clean_grid(stored.get(m)) or defaults[m] for m in RUN_MISSIONS}
        if clean_grid(stored.get("followup")) is None and (browser := clean_grid(stored.get("read_browser"))):
            out["followup"] = browser  # a version saved before Follow up had a grid: the hours the browser's queue had
        return out

    @field_validator("browser_domains", mode="before")
    @classmethod
    def _domains(cls, v):
        """Each a lower-case domain with no leading dot, once; a stored value that is no list reads as empty."""
        if not isinstance(v, list | tuple):
            return []
        seen: dict[str, None] = {}
        for item in v:
            if isinstance(item, str) and (d := item.strip().lower().lstrip(".")):
                seen[d] = None
        return list(seen)

    @field_validator("wireguard_config", mode="before")
    @classmethod
    def _config_path(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("search_from", mode="before")
    @classmethod
    def _country(cls, v):
        text = v.strip().upper() if isinstance(v, str) else v
        if isinstance(text, str) and text and not re.fullmatch(r"[A-Z]{2}", text):
            raise ValueError("a two-letter country code, like DE, or blank")
        return text

    @field_validator("search_engine_url", mode="before")
    @classmethod
    def _engine_address(cls, v):
        text = v.strip() if isinstance(v, str) else v
        if isinstance(text, str) and text:
            parts = urlsplit(text)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("an http or https address with a host, like http://localhost:8080/search, or blank")
        return text

    @field_validator("nightly_budget")
    @classmethod
    def _no_limit(cls, v: float | None) -> float | None:
        return None if v is not None and v >= NO_BUDGET_FROM else v

    @field_validator("site_projects_per_night")
    @classmethod
    def _some_sites(cls, v: int) -> int:
        if v == 0:
            raise ValueError("1 or more, or -1 for no limit")
        return v

    @field_validator("peak_start", "peak_end")
    @classmethod
    def _clock(cls, v: str) -> str:
        m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (v or "").strip())
        if not m:
            raise ValueError("a time of day like 05:00")
        return f"{int(m.group(1)):02d}:{m.group(2)}"

    @field_validator("job_systems_off")
    @classmethod
    def _systems(cls, v: list[str]) -> list[str]:
        unknown = sorted({k for k in v if k not in ats.SYSTEMS})
        if unknown:
            raise ValueError(f"not a job system: {', '.join(unknown)}")
        return sorted(set(v))

    @field_validator("agent_models")
    @classmethod
    def _known_kinds(cls, v: dict[str, AgentChoice]) -> dict[str, AgentChoice]:
        unknown = sorted(k for k in v if k not in agent_models.BY_KEY)
        if unknown:
            raise ValueError(f"not a kind of agent: {', '.join(unknown)}")
        return v

    @field_validator("timezone", mode="before")
    @classmethod
    def _owner_zone(cls, v):
        v = "" if v is None else str(v).strip()
        if v:
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise ValueError(f"no time zone called {v!r}") from None
        return v

    @field_validator("peak_zone")
    @classmethod
    def _zone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"no time zone called {v!r}") from None
        return v
    #: How many roles Second Impression (the deck Sonnet reads line by line) and Ready to Launch (the day's list Go
    #: builds packets for and opens) each hold (the owner, 2026-10-28; docs/PRD.md 39.32). None, 0 or less: 15
    #: (`DAILY_SIZE`); a stored blank, 0 or less reads as 15.
    second_impression_size: int = Field(DAILY_SIZE, ge=1)
    ready_to_launch_size: int = Field(DAILY_SIZE, ge=1)
    #: The queue's fit order (`fit/role_order.py`): a posting no older than `fresh_days` days is fresh and adds
    #: `fresh_bonus` percent to the fit it is ordered by (0: no boost).
    fresh_days: int = Field(FRESH_DAYS, ge=1)
    fresh_bonus: int = Field(FRESH_BONUS, ge=0)
    #: A dated layoff newer than this many days counts in an employer's recent layoffs (`employers.facts`).
    layoff_window_days: int = Field(LAYOFF_WINDOW_DAYS, ge=1)
    #: The mail tabs left out when the inbox is searched (Notifications), where the server files mail into tabs.
    mail_leave_out_tabs: list[str] = Field(default_factory=lambda: list(MAIL_LEAVE_OUT_TABS))
    #: The numbers the queue's order and its reading line run with (the owner, 2026-10-28; docs/PRD.md 39.32), each
    #: defaulting to what it was when it was written into the code, so a saved version without them changes nothing.
    #: A posting older than `stale_days` (since it was posted, else since the app found it) is stale and loses
    #: `stale_penalty` points in the order; one found in the last `golden_hours` hours gains `golden_bonus`; new reads
    #: wait until First Impression holds `research_start_multiple` times the Second Impression size in ranked roles
    #: (0: they never wait).
    stale_days: int = Field(STALE_DAYS, ge=1, le=3650)
    stale_penalty: int = Field(STALE_PENALTY, ge=0, le=100)
    golden_hours: int = Field(GOLDEN_HOURS, ge=0, le=8760)
    golden_bonus: int = Field(GOLDEN_BONUS, ge=0, le=100)
    #: The ticks of the two Prioritization rows these numbers are (docs/PRD.md 30.12): unticked, the boost or the
    #: penalty counts zero in the order and the stored numbers stay. On for a saved version without them.
    stale_on: bool = True
    golden_on: bool = True
    research_start_multiple: int = Field(RESEARCH_START_MULTIPLE, ge=0, le=100)
    #: A role in Followup needed has no text of its posting, and the browser chases its original posting only while
    #: the role would still pass the owner's freshness hard pass this many days from now (the owner, 2026-11-04;
    #: `postings/chase.py`). With no freshness hard pass set, every such role is chased. A role past it waits, and is
    #: closed only when the gates are next checked (a save of Hard pass), not as it ages. A saved version without it
    #: reads the default.
    chase_fresh_days: int = Field(CHASE_FRESH_DAYS, ge=0, le=3650)
    #: What the two sizes used to be, one number for both. Only read from a version saved before they were two (see
    #: `_fold_the_daily_number`): it is never set, so a saved version never holds it, and no code reads it.
    apply_per_day: int | None = None
    #: Go, its refill and the 6:30 tabs skip a role at an employer the owner applied to twice within this many
    #: days (`go_checks.employer_gap`): applications started in them count, whatever their stage since (Gone Quiet only
    #: if it had become Applied) except an actively rejected one, by the day it became Applied. None, 0 or less: off.
    days_between_employer_applications: int | None = None
    #: Mail is read from the last this many days (Notifications, "Read mail from the last"): Go's confirmation read and
    #: the Read the mail mission both use it, the first read too. A stored blank reads as the default.
    email_lookback_days: int = Field(EMAIL_LOOKBACK_DAYS, ge=1)
    #: The browser Launch in Browser opens its tabs in (the owner, 2026-11-20; docs/PRD.md 15.1.7b): chrome, the
    #: default (the user's own Chrome), or firefox (the user's own Firefox). A saved version without it reads chrome.
    launch_browser: Literal["chrome", "firefox"] = "chrome"
    #: An Applied role with no word for this many days moves to Gone Quiet, "No word came back" (`quiet.py`). None, 0 or
    #: less: never. Not bounded here, so an older stored version still loads (the bounds are the Missions screen's,
    #: `missions/numbers.py`).
    no_reply_days: int | None = None


MODELS: dict[str, type[BaseModel]] = {"criteria": Criteria, "gates": GateSet, "scoring": Scoring, "settings": Settings}


def parse(kind: str, data: dict | None) -> BaseModel:
    """A document of this kind from stored data (empty when there is none). Raises pydantic's ValidationError."""
    if kind not in MODELS:
        raise ValueError(f"no profile document called {kind!r}; the kinds are {', '.join(KINDS)}")
    return MODELS[kind].model_validate(data or {})


class Profile(BaseModel):
    """All four documents together, as the screening process and the scout read them."""

    criteria: Criteria = Criteria()
    gates: GateSet = GateSet()
    scoring: Scoring = Scoring()
    settings: Settings = Settings()

    def is_set(self) -> bool:
        """Whether there is anything to judge a posting against: the kind of employer, or a target role with a name,
        example titles or a description (docs/PRD.md 30.5)."""
        c = self.criteria
        return bool(c.company.strip() or any(r.says_something() for r in c.target_roles))

    def ask_applies(self, ask: Ask, target_role: str | None) -> bool:
        """Whether an ask is asked of, and counted for, a role with this target role (docs/PRD.md 31.5): one limited to
        some roles applies to those only (a role with no target role is in none of them), one that follows a tab's
        text (31.6) only where the tab has that text written. An ask for every role applies to every role."""
        if ask.roles and target_role not in ask.roles:
            return False
        if ask.derived == "responsibilities":
            role = self.criteria.role(target_role)
            return role is not None and bool(role.responsibilities)
        return True

    def asks_for(self, target_role: str | None) -> list[Ask]:
        """The asks that count for a role with this target role, in the owner's order: All's and the role's own
        (docs/PRD.md 31.9), those in a section that is on (in All's switches for All's asks, in the role's own for its
        asks) and that apply to the role. The independent asks only: the statements of a group are in `items_for`."""
        return [a for a in self.scoring.asks
                if self.scoring.ask_on(a, target_role) and self.ask_applies(a, target_role)]

    def item_applies(self, item: Item, target_role: str | None) -> bool:
        """Whether an ask or a group is asked of, and counted for, a role with this target role (`ask_applies`): a group
        on some roles' tabs applies to those only, and has no built-in ask in it."""
        if isinstance(item, Group):
            return not item.roles or target_role in item.roles
        return self.ask_applies(item, target_role)

    def items_for(self, target_role: str | None) -> list[Item]:
        """The items that count for a role with this target role (docs/PRD.md 30.9, 31.5, 31.9): its asks
        (`asks_for`), then its groups, each in the owner's order. An item counts when it is on All's tab or on the
        role's own, its part is switched on for that tab, and it applies to the role; a role with no target role counts
        All's items only. A group counts as one item, with its statements inside it."""
        s = self.scoring
        return [*self.asks_for(target_role),
                *(g for g in s.groups if s.item_on(g, target_role) and self.item_applies(g, target_role))]
