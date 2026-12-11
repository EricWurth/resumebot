"""The night's evidence: the rows a run of the app leaves, with no logic in them.

One ledger row for every request, whichever path made it (`via`: a plain HTTP read, a page-browser load, a session's
own request, or a database write), so a rule that spans two paths (one pace across plain and page reads) can
be read off one list. `actor_id` is a stable label (a host, a lane's name, an ordinal), never a database uuid, so two
runs of one scenario give equal rows. The other records are the few facts the other rules need. Times are seconds from
the scenario's start, a Monday 00:00 in the owner's zone."""

from dataclasses import dataclass

#: Statuses of a ledger row. "ok" and "refusal" are the two that move the ladder; the rest count toward nothing.
OK, REFUSAL = "ok", "refusal"
COUNTS_NOTHING = (
    "rest",  # a 429 that answered again after its wait: a rest of the system, never a refusal
    "posting_403",  # a bare 403 on one posting's own page
    "posting_404",
    "5xx",
    "timeout",
    "bot_check_clears",  # a bot check that cleared by itself, with no click
    "robots_unreadable",
)


@dataclass(frozen=True)
class Row:
    """One request. `scope` is the host, or the board id on a host shared by many employers; `board` names the
    employer's board a read belongs to (a job system's host serves many); `dur` is how long it was in flight."""

    t: float
    scope: str
    via: str
    status: str
    actor_id: str
    board: str | None = None
    dur: float = 0.0

    def line(self) -> str:
        board = f" board={self.board}" if self.board else ""
        return f"t={self.t:.1f} {self.via:<5} {self.scope} {self.status} by {self.actor_id}{board} dur={self.dur:.1f}"


@dataclass(frozen=True)
class Read:
    """One posting read, and what the app kept of it: a role (`kept`) or the reason it did not."""

    t: float
    posting: str
    kept: bool
    reason: str | None = None


@dataclass(frozen=True)
class Handover:
    """One time the pool handed item `item` to a session."""

    t: float
    item: str


@dataclass(frozen=True)
class Turn:
    """One write turn, `held` seconds, taken by `actor_id`."""

    t: float
    actor_id: str
    held: float


@dataclass(frozen=True)
class Fault:
    """A failure on `scope`, whose fault the app judged it (`fault_of`: app, site or network) and whether it left a stop
    on the scope. `label` is what the classifier said, None until the classifier exists."""

    t: float
    scope: str
    fault_of: str
    left_stop: bool
    label: str | None = None


@dataclass(frozen=True)
class Lease:
    """A session's hold on work, from `start` to `end` (None: still held at the trace's end)."""

    actor_id: str
    start: float
    end: float | None


@dataclass(frozen=True)
class Backup:
    t: float


@dataclass(frozen=True)
class QueueEvent:
    """`action` is asked (it joined the queue) or handed (it went to a session). `kind` is owner, added or challenger;
    `number` is a challenger's Second Impression number."""

    t: float
    item: str
    kind: str
    action: str
    number: float | None = None


@dataclass(frozen=True)
class RunRecord:
    """A run as the database holds it at the trace's end, and the task that owns it (None: no task)."""

    run_id: str
    status: str
    task: str | None


@dataclass(frozen=True)
class Take:
    """The browser queue gave item `item` (a role's name) on `domain` to `actor`: a session ("s1") or the code worker
    ("code")."""

    t: float
    actor: str
    item: str
    domain: str


@dataclass(frozen=True)
class Settle:
    """`actor` no longer holds `item`: `outcome` is the result it was handed back with, or what the app made of it
    ("no_result": a lease that ran out, a pass to a session, a session that ended; "unreadable" with the note of a time
    box that ran out)."""

    t: float
    actor: str
    item: str
    outcome: str


@dataclass(frozen=True)
class Start:
    """A session the pool started for a hand-out (`claim`, the claim's label), and what it did: `took` is how many
    items it was handed (0: it was started for nothing)."""

    t: float
    actor: str
    claim: str


@dataclass(frozen=True)
class Claim:
    """A claim the app made for a runner: `outcome` is "taken" (a session took it), "released" (the runner's start
    failed and it was given back) or "lapsed" (nobody took it and nobody gave it back)."""

    t: float
    claim: str
    outcome: str


@dataclass(frozen=True)
class TryRise:
    """An item's tries went from `before` to `after` between two looks of the night, and `outcome` is what its last
    attempt was (`BrowserAttempt.outcome`)."""

    t: float
    item: str
    before: int
    after: int
    outcome: str


class Ledger:
    """What the fake edges write while a night runs, one list for each kind of record. `trace` hands them to the
    checker. An edge writes a row when its request begins and fills `dur` when it ends, so a request cut short by the
    night's end still shows."""

    def __init__(self) -> None:
        self.rows: list[Row] = []
        self.reads: list[Read] = []
        self.handovers: list[Handover] = []
        self.turns: list[Turn] = []
        self.faults: list[Fault] = []
        self.leases: list[Lease] = []
        self.backups: list[Backup] = []
        self.queue: list[QueueEvent] = []
        self.takes: list[Take] = []
        self.settles: list[Settle] = []
        self.starts: list[Start] = []
        self.claims: list[Claim] = []
        self.rises: list[TryRise] = []

    def begin(self, row: Row) -> int:
        """Add a request that has begun; the index to `end` it by."""
        self.rows.append(row)
        return len(self.rows) - 1

    def end(self, at: int, *, status: str | None = None, dur: float) -> None:
        old = self.rows[at]
        self.rows[at] = Row(old.t, old.scope, old.via, status or old.status, old.actor_id, old.board, dur)
