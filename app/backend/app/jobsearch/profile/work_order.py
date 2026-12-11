"""The order the pool hands out the kinds of work in (Agent Settings, docs/PRD.md 16.6, the owner, 2026-11-21): the
owner's, kept in the profile's Settings as `work_order`, a list of the keys below, the first one first. A rung left out
of the list is not handed out; the walk (`work/session_kinds.py`) takes the rungs from the list in the order it holds
them, each under the gate it has there. `RUNGS` says what each is for the screen, and a test keeps it and the walk's
table the same. `DEFAULT` is the order the pool used before it was a setting: the most rightward job first (the owner,
2026-10-15), and peak hours hold all of it but Launch."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Rung:
    key: str
    label: str
    #: What the rung hands out, in a line for the screen.
    hint: str


#: Every rung, in the default order.
RUNGS: tuple[Rung, ...] = (
    Rung("launch", "Launch in Browser's packets", "The packets of roles you launched, at any hour."),
    Rung("parse", "A posting to split or a resume to import", "What you asked the parser for."),
    Rung("check_roles", "A check of your roles", "Check my roles on What to look for."),
    Rung("gaps", "Find Gaps", "A Find Gaps run you started."),
    Rung("your_packets", "Packets and library you asked for", "A packet or the story library your edit started."),
    Rung("mail", "Mail", "The job mail the rules could not settle."),
    Rung("map", "Mapping a site", "The browser's items that map a site."),
    Rung("browser", "Browser items", "The browser's items: finding a posting, reading it, scanning a board."),
    Rung("site_learning", "Learning a site", "The sessions that learn how a site is read."),
    Rung("night_packets", "Packets", "Packets for the roles that are ready."),
    Rung("coach", "Interview prep", "Prep for an interview that has a date."),
    Rung("facts", "Reading a role's header", "The short reads of place, pay and way of working."),
    Rung("employer_research", "Employer research", "Reading an employer's public pages."),
    Rung("analysis", "Role research", "Researching and scoring a role."),
    Rung("search", "Searching", "Searching the job boards."),
    Rung("tagging", "Tagging", "The one-off tagging of roles, when there is room."),
)
DEFAULT: tuple[str, ...] = tuple(r.key for r in RUNGS)
BY_KEY = {r.key: r for r in RUNGS}


def read(stored) -> list[str]:
    """The order from what was stored: a value that is no list reads as the default; a key that is no rung, and a
    repeat, are left out. A rung the list does not hold is not handed out."""
    if not isinstance(stored, list | tuple):
        return list(DEFAULT)
    return list(dict.fromkeys(k for k in stored if isinstance(k, str) and k in BY_KEY))


def listing() -> list[dict]:
    """What Agent Settings shows of the rungs (`GET /agent-kinds/models`): each with what it hands out."""
    return [{"key": r.key, "label": r.label, "hint": r.hint} for r in RUNGS]
