"""The natural pace: the app's default way of reading any site (the owner, 2026-11-20: "make the other sites' reads
natural too. these rules should be our default"), taken from the board's signed-in read (2026-11-19).

For a page load in the page browser (`browser/pace.natural_gap`): the gap between two pages is drawn uniformly from
`GAP_SECONDS`; after every `BREAK_EVERY` pages (a whole number drawn uniformly from that range, again after each break)
the gap is one longer break drawn uniformly from `BREAK_SECONDS`; and a posting's own page is scrolled down for a
while before it is read (`dwell_steps`). A runbook's or a site's own slower pace is never undercut: the caller takes the
larger. A runbook may carry a brisker `Profile` for its own domains (`registry.natural_for`); every other site keeps
the default.

For a plain HTTP read, which is no page (`fetch/polite.py`: feeds, job-system adapters): the host keeps its pace, but
each wait is drawn at random at or above it (`wait_factor`), so no host sees a fixed rhythm and no gap is shorter than
the pace (the owner, 2026-11-24, from the kind-visitor audit).

For the reads of a job system (`fetch/groups.py`, `pace_wait`): going from one employer's board to the next waits
`board_gap`, and a job system's first read after a quiet hour waits a start spread (`groups.START_WITHIN`), so a night
never begins with a rush and no job system is taken in a few seconds (the owner, 2026-11-27).

Pure: every function takes the random generator it draws from, so a test hands it a seeded one. The one place these
numbers live; the board's signed-in read keeps its own constants for now."""

import random
from dataclasses import dataclass

#: The seconds between two page loads on a domain.
GAP_SECONDS = (45.0, 150.0)
#: A board's results page is looked at this long (from when it loaded) before its next-page control is clicked: the
#: owner reads a board's titles for 15 to 30 seconds (2026-11-24, 2026-12-03). Drawn afresh for each page.
RESULTS_LOOK_SECONDS = (15.0, 30.0)
#: After this many pages (drawn uniformly, again after each break) one break of `BREAK_SECONDS` seconds.
BREAK_EVERY = (4, 7)
BREAK_SECONDS = (180.0, 480.0)
#: Reading a posting's own page: it is scrolled down in this many steps, each of this fraction of the window's height,
#: with this many seconds between two steps; it stops early at the bottom. It scrolls and does nothing else.
DWELL_STEPS = (4, 8)
DWELL_FRACTION = (0.5, 0.9)
DWELL_PAUSE = (2.0, 6.0)
#: The seconds between one employer's board and the next on one job system, when the night's reads (or the code worker)
#: go from the one to the other: the gap a person takes between closing one board and opening the next, a third to two
#: thirds of the shortest gap between two pages (the owner, 2026-11-27: "as long as we aren't trying to grab an entire
#: site in a few seconds, its fine."). Not human speed: the one rule is never to take a job system in a few seconds.
BOARD_GAP_SECONDS = (GAP_SECONDS[0] / 3, GAP_SECONDS[0] * 2 / 3)
#: A plain HTTP wait is its pace times a factor drawn uniformly from this range (1.0 is the floor: no gap is shorter
#: than the pace), and from the narrower one for a host whose pace its runbook gives. A site's own ask (Crawl-delay,
#: a slow-down, an added site's pace, the owner's exception) is never shortened: `wait_factor(held=True)` is 1.0.
HTTP_FACTOR = (1.0, 2.0)
RUNBOOK_FACTOR = (1.0, 1.5)

#: One tiny wheel event is at most this many pixels, so a step is a run of small ones (`wheel_deltas`).
WHEEL_NOTCH = (40.0, 120.0)


@dataclass(frozen=True)
class Profile:
    """The numbers of one site's natural pace. The default is the constants above; a runbook may carry a brisker one
    (`natural` in its JSON, the owner, 2026-12-02, for the job system read only in the page browser). The wheel notch
    and the step fraction are the same for every site."""

    gap: tuple[float, float]
    break_every: tuple[int, int]
    break_seconds: tuple[float, float]
    dwell_steps: tuple[int, int]
    dwell_pause: tuple[float, float]

    @property
    def board_gap(self) -> tuple[float, float]:
        """From one employer's board to the next: a third to two thirds of the shortest gap between two pages."""
        return (self.gap[0] / 3, self.gap[0] * 2 / 3)


def default_profile() -> Profile:
    """Today's constants, read when asked (a test may set them)."""
    return Profile(GAP_SECONDS, BREAK_EVERY, BREAK_SECONDS, DWELL_STEPS, DWELL_PAUSE)


@dataclass(frozen=True)
class State:
    """What a domain remembers between its pages: how many have loaded since its last break, and the count after which
    the next break is due (0: not drawn yet)."""

    pages: int = 0
    break_after: int = 0


def next_gap(state: State, rng: random.Random, profile: Profile | None = None) -> tuple[float, State]:
    """The seconds to wait before the next page on a domain, and the state after it: a break once `break_after` pages
    have loaded since the last one, else a gap drawn from the profile's gap (the default profile when none)."""
    p = profile or default_profile()
    break_after = state.break_after or rng.randint(*p.break_every)
    if state.pages >= break_after:
        return rng.uniform(*p.break_seconds), State(0, rng.randint(*p.break_every))
    return rng.uniform(*p.gap), State(state.pages + 1, break_after)


def dwell_steps(rng: random.Random, profile: Profile | None = None) -> list[tuple[float, float]]:
    """The scroll of a posting's page: for each step the fraction of the window's height to scroll and the seconds to
    pause after it (the last pause is not waited)."""
    p = profile or default_profile()
    return [(rng.uniform(*DWELL_FRACTION), rng.uniform(*p.dwell_pause)) for _ in range(rng.randint(*p.dwell_steps))]


def wheel_deltas(pixels: float, rng: random.Random) -> list[float]:
    """One scroll step of `pixels` as small wheel notches that add up to it."""
    out: list[float] = []
    left = max(pixels, 0.0)
    while left > 0:
        notch = min(rng.uniform(*WHEEL_NOTCH), left)
        out.append(notch)
        left -= notch
    return out


def wait_factor(rng: random.Random, *, runbook: bool = False, held: bool = False) -> float:
    """What a plain HTTP read's pace is multiplied by for one wait. `held`: the pace is a site's own ask: it stands."""
    if held:
        return 1.0
    return rng.uniform(*(RUNBOOK_FACTOR if runbook else HTTP_FACTOR))


def board_gap(rng: random.Random, profile: Profile | None = None) -> float:
    """The seconds to wait when a job system's reads go from one employer's board to the next; derived from the
    profile's gap the same way as `BOARD_GAP_SECONDS` (no profile: that constant)."""
    return rng.uniform(*(BOARD_GAP_SECONDS if profile is None else profile.board_gap))
