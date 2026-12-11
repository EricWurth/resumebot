"""The world a night is played in: the app's own engine over a database of its own, on the virtual clock, with fake
edges.

What is real: the database (a copy of the schema template, on the app's engines, with its calls run inline on the one
thread, `_clock.py`), the engine's start-up fix-ups, the schedule's own pass (`schedule.schedule_pass`: the missions'
ticks and the grid), the board read with its groups and pacers, the night's backup (`night_backup.start_if_due`, asked
once a minute as the work queue's tick does) and the fetcher with its pace, robots.txt and ladder of refusals. What is
faked is what leaves the program: the network (`_fakenet.py`, a transport that answers from a script and writes the
ledger), the page browser (`_fakepage.py`) and the Claude sessions (`_fakelane.py`). A job system's reader is a stand-in
(`_fakenet.FakeSystem`) whose requests go through the real fetcher.

What is left out, on purpose: the work queue's dispatcher (a dispatch is a look at the database every 30 seconds, and
at the schedule's cost a day of them is minutes of real time; its minute tick is the backup's look here), the schedule
loop's other parts (Go's pre-check, the mail, the night's cost), and the schedule pass's steps that need a lane or the
page browser (`_surroundings` names each). The two loops look at the app's own tick at the edges of each ticked block
and less often away from them (`sleep_for`).

Everything the run changes outside itself is put back: the app's database engines, `settings.owner`, the zone, the
data folder variable, the fetcher factory, the job systems, the clocks (`_clock.swept`), the random generators and the
module state a restart empties (`_restart.RESTART`)."""

import asyncio
import collections
import contextlib
import dataclasses
import os
import random
import shutil
import tempfile
import types
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import event, select

from app import db
from app.jobsearch.adapters import Listing
from app.jobsearch.models import BrowserDomain, JobPosting, Mission, MissionRun

from . import Scenario, Trace, _restart
from ._clock import EPOCH, Clock, import_the_app, run_virtual
from ._fakelane import FakeLanes, Lane
from ._fakenet import Board, FakeNet, FakeSystem
from ._fakepage import FakePages
from ._ledger import COUNTS_NOTHING, Backup, Fault, Lease, Ledger, QueueEvent, Read, Row, RunRecord, Turn
from ._queue import QueuePlay

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OWNER = "tester"
#: The loops look at the app's own tick this long either side of the edge of a block, and (the minute's look at the
#: backup) after a block's end; inside a block they look every `INSIDE_EVERY` seconds and away from a block
#: `QUIET_EVERY`. A look of the schedule costs about a tenth of a second of real time, so the app's own tick all day is
#: half a minute of a day's play, and the edges are where the rules of a night are made.
AT_EDGES = 900.0
AFTER_END = 7200.0
INSIDE_EVERY = 3600.0
QUIET_EVERY = 7200.0

#: The state a restart empties, as it was before any night ran in this process: taken once every module of the app is
#: imported (a module registers its starters, its handlers and its tables as it is imported), at the harness's own
#: import, which is at collection.
import_the_app()
PRISTINE = _restart.Pristine()
template_path: Path | None = None  # the worker's `schema_template`, set once by the night folder's session fixture


def template() -> Path:
    """The SQLite file with every table the app owns, stamped at the newest migration: the tests' own `schema_template`
    (`tests/support.py`, made once for the worker). Each night works on a copy."""
    if template_path is None:
        raise RuntimeError("the night's schema template is set by the night folder's `_night_template` fixture")
    return template_path


def job_systems(n: int) -> list[str]:
    """`n` keys of job systems the install ships a runbook for and whose terms allow a reader: what a scenario's labels
    stand for. No key is named here."""
    from app.sites import registry

    current = registry.current()
    found = [r.key for r in current.runbooks
             if r.kind == "job_system" and current.verdict(r.hosts[0]) in ("allows", "silent")]
    if n > len(found):
        raise RuntimeError(f"the scenario names {n} job systems and the install has {len(found)} to stand for them")
    return found[:n]


@contextlib.contextmanager
def _put(obj: object, name: str, value: object) -> Iterator[None]:
    """`obj.name` is `value` for the block, and what it was after it."""
    before = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, before)


async def _nothing(*_args, **_kwargs) -> None:
    return None


async def _empty_list(*_args, **_kwargs) -> list:
    return []


async def _empty_dict(*_args, **_kwargs) -> dict:
    return {}


#: The path a ping is asked under, so a scenario's rule can answer it (`_fakenet.Rule(path=PING)`); a rule whose path is
#: empty answers pings too.
PING = "/__ping__"
PING_SECONDS = 0.05


@dataclass(frozen=True)
class Trouble:
    """Trouble the night is played with, and whose fault the scenario says it is (`fault_of`: app, network or site).
    `scope` is a host, or "db" for the database. `kind`: "line" and "5xx" are scripted by the scenario's own rules (a
    host that gives no answer, with the ping failing as well, or answers 503): the world only names them; "turn_late"
    makes the host's reader raise what the fetcher raises when the read's time or turn runs out (`polite.TurnLate`);
    "busy" makes the board read's step find the write turn busy (`errors.Busy`). A scenario that wants any is a
    `Scenario` with a field `troubles` (a subclass), and `World` reads it by name."""

    scope: str
    kind: str
    window: tuple[float, float]
    fault_of: str
    times: int | None = None  # how many reads or steps it bites (None: every one in the window)


def troubles_of(scenario: Scenario) -> tuple[Trouble, ...]:
    return tuple(getattr(scenario, "troubles", ()))


class _Reader:
    async def readline(self) -> bytes:
        return b""


class _Writer:
    def write(self, data: bytes) -> None:
        raise AssertionError("a ping sends nothing")

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


class Pings:
    """The connection a ping opens (`polite._open` and `polite.resolve`): no socket is made. Each made-up host resolves
    to an address of its own (a public one), and a connection to it is a ledger row (`via` "plain", status "ping") that
    the scenario's rules for `PING` may fail (`fail` "down": refused, "timeout": no answer)."""

    def __init__(self, world_of: Callable[[], "World"]) -> None:
        self.world_of = world_of
        self.address: dict[str, str] = {}
        self.host: dict[str, str] = {}

    async def resolve(self, host: str, port: int) -> list[str]:
        if host not in self.address:
            n = len(self.address)
            self.address[host] = f"93.184.{n // 250}.{n % 250 + 1}"
            self.host[self.address[host]] = host
        return [self.address[host]]

    async def open(self, address: str, port: int):
        world = self.world_of()
        host = self.host.get(address, address)
        at = world.clock.t
        answer = world.net.answer_for(host, PING, at)
        row = world.ledger.begin(Row(at, host, "plain", "ping", f"ping:{host}", None, PING_SECONDS))
        await asyncio.sleep(PING_SECONDS)
        world.ledger.end(row, dur=PING_SECONDS)
        if answer.fail == "down":
            raise ConnectionRefusedError(host)
        if answer.fail == "timeout":
            raise TimeoutError(host)
        return _Reader(), _Writer()


class TroubledSystem(FakeSystem):
    """`FakeSystem` whose reader runs out of its time or turn (`polite.TurnLate`) while a "turn_late" trouble of the
    host is on: what the fetcher raises, nothing asked."""

    def __init__(self, key: str, boards: tuple[Board, ...], calm: bool, world_of: Callable[[], "World"]) -> None:
        super().__init__(key, boards, calm)
        self.world_of = world_of

    async def read(self, fetch, board) -> Listing:
        from app.jobsearch.fetch import polite

        host = board["host"]
        world = self.world_of()
        if world.active(host, "turn_late"):
            raise polite.TurnLate(f"{host} gave the read no turn (the read's time ran out)")
        return await super().read(fetch, board)


#: The page a page-only board is read by (`browser/recipes/person.py`): selectors the fake tab answers to.
RECIPE = {"kind": "page", "search": "input#q", "links": "a.job", "row": "li.row", "location": ".where",
          "job_id": ".req", "text": "div#desc"}
PAGE_PATH = "/careers"
POSTING_BODY = ("The role leads the work, sets priorities, manages the team and reports to the executive team. " * 8)


class PageOnlySystem(TroubledSystem):
    """A job system read only in the page browser (`page_only`): its reader says how a board is read as a person
    (`person_page`, `person_posting`), so the app's own visit (`person.read`) runs, and the board's page is what the
    fake tab (`PersonTab`) answers. `read`, the plain feed, is left as `FakeSystem`'s: a read that reaches it makes a
    plain request, which the ledger shows and `page_only` flags."""

    page_only = True

    def person_page(self, board: dict) -> dict:
        return {"recipe": {**RECIPE, "url": f"https://{board['host']}{PAGE_PATH}"}, "count": "#count"}

    def person_posting(self, board: dict, row: dict) -> dict | None:
        return {"ext_id": row.get("job_id") or row["href"].rsplit("/", 1)[-1], "url": row["href"]}


class PersonTab:
    """`page_run.Tab`'s face as the visit uses it, over one board: its page lists the board's roles whatever is typed,
    and a click opens one. The ledger row (`via` "page") begins at the board's page load, with the status the scenario's
    rules gave the page (`PAGE_PATH`), and ends when the tab is closed: a visit is one hold of the page lease."""

    def __init__(self, world: "World", host: str) -> None:
        self.world, self.host = world, host
        self.state = "none"
        self.statuses: tuple[int, ...] = ()
        self.refused_at: str | None = None
        self.tools, self.sid = None, ""
        self.backend = types.SimpleNamespace(driver=self, page=self, scroll=self.scroll, requests=lambda: [])
        self.keyboard = types.SimpleNamespace(press=self.press)
        self.row: int | None = None
        self._pending: int | None = None

    def roles(self) -> list[tuple[str, str, str]]:
        board = next(b for b in self.world.scenario.boards if b.host == self.host)
        return [(title, f"https://{self.host}/careers/job/{i}", f"{self.host.split('.')[0]}-{i}")
                for i, title in enumerate(board.roles, 1)]

    async def go(self, url: str) -> int | None:
        at = self.world.clock.t
        answer = self.world.net.answer_for(self.host, PAGE_PATH, at)
        board = next((b for b in self.world.scenario.boards if b.host == self.host), None)
        self.row = self.world.ledger.begin(Row(at, self.host, "page", answer.label, f"page:{self.host}",
                                               board.employer if board else self.host, 0.0))
        await asyncio.sleep(2.0)  # the load
        self.state = "board"
        if answer.status in (401, 403, 429):
            self.refused_at = url
            return answer.status
        return None

    def stop(self, host: str) -> int | None:
        got, self._pending = self._pending, None
        return got

    def close(self) -> None:
        if self.row is not None:
            row = self.world.ledger.rows[self.row]
            self.world.ledger.end(self.row, dur=max(self.world.clock.t - row.t, 2.0))

    async def wait_for(self, selector: str) -> bool:
        return {"input#q": self.state in ("board", "results"), "a.job": self.state == "results",
                "div#desc": self.state == "posting", "#count": self.state == "results"}.get(selector, False)

    async def value(self, expression: str):
        import json
        import re

        name, args = re.match(r"/\*rb:(\w+)\*/ //(.*)", expression).groups()  # type: ignore[union-attr]
        if name == "rows":
            return [{"href": href, "title": title, "location": "Remote", "job_id": job, "company": None, "apply": None}
                    for title, href, job in self.roles()]
        if name == "password":
            return {"password": False}
        if name == "text":
            return {"text": "Count 3 results" if json.loads(args)[0] == "#count" else POSTING_BODY}
        raise AssertionError(f"the visit ran a script it should not: {name}")

    # the driver's and the page's calls
    async def type_text(self, page, selector, text, rng=None) -> bool:
        return True

    async def press(self, key: str) -> None:
        self.state = "results"

    async def settle(self, page):
        return None, False

    async def click_row(self, page, links, href) -> bool:
        self.state = "posting"
        return True

    async def go_back(self, **options) -> None:
        self.state = "results"

    async def scroll(self, sleep) -> int:
        await sleep(1.0)
        return 3


@dataclass(frozen=True)
class QueueItem:
    """One role in the analyst's line: its name, and `kind` (owner: the owner asked for it; added: the owner added it by
    its link; challenger: a First Impression role that earned a place, with its number)."""

    name: str
    kind: str
    number: int = 0


class Actors:
    """The sessions and the learner of a night: tasks the world starts after the engine and stops before it ends. A lane
    takes from the app's own hand-out (`analysis.claim_next`, over the ledger of `hand_outs.take_next`) and answers
    through a stand-in for the door that applies an answer only to the role the session holds; the learner is a fetcher
    that reads for learning (`Fetcher.learning`), which the scan's turn turns away."""

    #: A lane with nothing to take asks again after this long; a lane that never answers or crashed asks again after the
    #: app has taken its role back (`analysis.SESSION_SILENCE`) and a little more.
    IDLE, RECOVER = 60.0, 300.0
    LEARN_EVERY = 600.0

    def __init__(self, world: "World") -> None:
        self.world = world
        self.tasks: list[asyncio.Task] = []
        self.ids: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.refused: list[tuple[float, str]] = []
        self.rounds = 0

    async def seed(self) -> None:
        from app.jobsearch import stages
        from app.jobsearch.models import Opportunity
        from app.jobsearch.research.line import ASKED_BY, ASKED_BY_OWNER, WAITING
        from app.timeutil import owner_today

        roles: tuple[QueueItem, ...] = tuple(getattr(self.world.scenario, "roles", ()))
        if not roles:
            return
        async with db.session_factory()() as session:
            for n, item in enumerate(roles):
                role = Opportunity(
                    owner=OWNER, slug=item.name, company=f"Org {item.name}", title="Programs Lead", fit=70,
                    origin="scout",
                    match_key=f"{item.name}|programs lead", status=stages.SECOND_IMPRESSION, found=owner_today(),
                    location="Remote, US", move_type="remote", url=f"https://careers.{item.name}.example.test/jobs/1",
                    description="x" * 400, source_url=f"https://careers.{item.name}.example.test/jobs/1",
                    source_kind="employer", sourced_at=datetime(2026, 1, 1, tzinfo=UTC), queue_points=item.number,
                    analysis_state=WAITING, analysis_asked_at=EPOCH + timedelta(seconds=n),
                    analysis={ASKED_BY: ASKED_BY_OWNER} if item.kind in ("owner", "added") else {})
                session.add(role)
                await session.flush()
                self.ids[item.name] = str(role.id)
                self.names[str(role.id)] = item.name
                number = float(item.number) if item.kind == "challenger" else None
                self.world.ledger.queue.append(QueueEvent(0.0, item.name, item.kind, "asked", number))
            await session.commit()

    def start(self) -> None:
        for lane in getattr(self.world.scenario, "lanes", ()):
            self.tasks.append(asyncio.create_task(self.lane_loop(lane), name=f"lane {lane.name}"))
        learn = getattr(self.world.scenario, "learn", None)
        if learn:
            self.tasks.append(asyncio.create_task(self.learner(learn), name="learner"))

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()

    async def lane_loop(self, lane: Lane) -> None:
        """A session's life: ask for work, hold it, answer by the script, in the ticked hours."""
        from app.jobsearch.research import analysis
        from app.timeutil import utc_now

        end = self.world.scenario.days * 86400.0 - 600.0
        kinds = {i.name: i.kind for i in getattr(self.world.scenario, "roles", ())}
        while self.world.clock.t < end:
            if not self.world.ticked(self.world.clock.t):  # a session works in the ticked hours only
                await asyncio.sleep(self.IDLE)
                continue
            self.rounds += 1
            sid = f"{lane.name}-{self.rounds}"

            async def take(sid: str = sid) -> list[str]:
                async with db.session_factory()() as session:
                    role = await analysis.claim_next(session, OWNER, utc_now(), session_id=sid, runner=lane.name)
                    await session.commit()
                    if role is None:
                        return []
                    name = self.names[str(role.id)]
                    self.world.ledger.queue.append(QueueEvent(
                        self.world.clock.t, name, kinds[name], "handed",
                        float(role.queue_points) if kinds[name] == "challenger" else None))
                    return [name]

            async def answer(name: str, sid: str = sid) -> None:
                await self.answer(sid, name)

            try:
                held = await self.world.lanes.work(lane, take, answer)
            except RuntimeError:  # the session crashed holding its role: another is started a while later
                held = ["crashed"]
            self.lapse(lane.name)
            quiet = lane.script in ("never", "crash")
            await asyncio.sleep(self.RECOVER if held and quiet else self.IDLE if not held else 1.0)

    def lapse(self, lane: str) -> None:
        """The leases of a lane that went quiet end when the app takes its role back (`analysis.SESSION_SILENCE`)."""
        from app.jobsearch.research import analysis

        end = analysis.SESSION_SILENCE.total_seconds()
        for n, lease in enumerate(self.world.ledger.leases):
            if lease.end is None and lease.actor_id.startswith(f"{lane}#"):
                self.world.ledger.leases[n] = Lease(lease.actor_id, lease.start, lease.start + end)

    async def answer(self, sid: str, name: str) -> None:
        """The door, as far as a night is concerned: an answer is taken from the session the role is with, and refused
        from any other (a session that took it too late, or twice)."""
        from app.jobsearch.models import Opportunity
        from app.jobsearch.research.line import DONE, SESSION_KEY, WAITING

        async with db.session_factory()() as session:
            role = await session.get(Opportunity, uuid.UUID(self.ids[name]))
            assert role is not None
            if role.analysis_state == WAITING and (role.analysis or {}).get(SESSION_KEY) == sid:
                role.analysis_state = DONE
            else:
                self.refused.append((self.world.clock.t, name))
            await session.commit()

    async def learner(self, host: str) -> None:
        """Learning reads a board of the scan's job system now and then, as a site's project does; the scan's turn turns
        it away (`polite.ScanFirst`) while it holds the system. Its requests are labelled `learn:` in the ledger."""
        import dataclasses

        import httpx

        from app.jobsearch.fetch import polite

        world = self.world

        async def handle(request: httpx.Request) -> httpx.Response:
            before = len(world.ledger.rows)
            reply = await world.net.handle(request)
            for n in range(before, len(world.ledger.rows)):
                row = world.ledger.rows[n]
                world.ledger.rows[n] = dataclasses.replace(row, actor_id=f"learn:{row.scope}")
            return reply

        while world.clock.t < world.scenario.days * 86400.0 - 600.0:
            if not world.ticked(world.clock.t):
                await asyncio.sleep(self.IDLE)
                continue
            fetch = polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True))
            fetch.learning = True
            at = world.clock.t
            try:
                await fetch.get(f"https://{host}/jobs")
                status = "ok"
            except polite.TurnLate:
                status = "turned_away"
            except Exception:  # a learner's failure is its own
                status = "failed"
            world.ledger.rows.append(Row(at, host, "db", status, f"learn:{host}", None, 0.0))
            await asyncio.sleep(self.LEARN_EVERY)


def _local_backend() -> type:
    from app.jobsearch.work import engine_calls

    return engine_calls.Local


class PathNet(FakeNet):
    """`FakeNet` whose ledger rows say which path they asked (`Row.board`: "/robots.txt", "/jobs", "/jobs/3"), so a rule
    about what was read (a board's list, once a night) can be read off the ledger. Plain rows carry no board
    otherwise."""

    async def handle(self, request):
        before = len(self.ledger.rows)
        try:
            return await super().handle(request)
        finally:
            for n in range(before, len(self.ledger.rows)):
                row = self.ledger.rows[n]
                if row.board is None:
                    self.ledger.rows[n] = dataclasses.replace(row, board=request.url.path)


class _Backend(_local_backend()):  # type: ignore[misc]
    """The engine door in a night: a start is the app's own, and every call that would wake a Claude session, a worker
    or the dispatcher is told nothing and does nothing."""

    async def knock(self, run_id: str, reason: str) -> bool:
        return True

    async def dispatch_now(self) -> int:
        return 0

    async def knocks(self, pending: list) -> None:
        return None

    async def send_wakes(self, wakes) -> list[str]:
        return []

    def nudge(self) -> None:
        return None


def _for_host(real: Callable, world_of: Callable[[], "World"]) -> Callable:
    """`registry.for_host` that knows which job system each made-up host is on (the scenario's labels, each standing for
    a system the install ships a runbook for), so the pace and the one-at-a-time of a system hold for them as for its
    own hosts. Every other host is the registry's own answer."""

    def for_host(host: str | None):
        world = world_of()
        for board in world.scenario.boards:
            if host == board.host:
                key = world.keys.get(board.system)
                return next((r for r in registry_runbooks() if r.key == key), None)
        return real(host)

    return for_host


def registry_runbooks():
    from app.sites import registry

    return registry.current().runbooks


@contextlib.contextmanager
def _env(name: str, value: str) -> Iterator[None]:
    before = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


class _UuidSource:
    """`uuid.uuid4` reads `os.urandom`; in a night it reads this, so the ids a night makes (and the order that comes of
    sorting by them) are the same every time."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)

    def __getattr__(self, name: str):
        return getattr(os, name)

    def urandom(self, n: int) -> bytes:
        return self._rng.getrandbits(8 * n).to_bytes(n, "big")


def _no_syncs(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=OFF")
    cursor.close()


class World:
    """One night's surroundings. `build` makes the database and the stand-ins, `start_engine` replays the engine's
    start,
    `restart` is a restart of it, and `trace` reads what happened."""

    def __init__(self, scenario: Scenario, clock: Clock, folder: Path) -> None:
        self.scenario = scenario
        self.clock = clock
        self.folder = folder
        self.ledger = Ledger()
        self.net = PathNet(self.ledger, scenario.rules, clock)
        self.pages = FakePages(self.ledger, self.net, clock)
        self.lanes = FakeLanes(self.ledger, clock)
        self.tasks: list[asyncio.Task] = []
        self.keys: dict[str, str] = {}
        self.tasks_started: list[str] = []
        #: The scripted trouble that bit, in order: (when, scope, kind), for the faults of the trace.
        self.fired: list[tuple[float, str, str]] = []
        self.actors = Actors(self)
        self.queue = QueuePlay(self) if getattr(scenario, "queue", False) else None
        self.bitten: dict[Trouble, int] = collections.Counter()

    def active(self, scope: str, kind: str) -> bool:
        """Whether a trouble of `kind` on `scope` is on now (it is then noted as having bit)."""
        for trouble in troubles_of(self.scenario):
            low, high = trouble.window
            if trouble.kind == kind and trouble.scope == scope and low <= self.clock.t < high:
                if trouble.times is not None and self.bitten[trouble] >= trouble.times:
                    continue
                self.bitten[trouble] += 1
                self.fired.append((self.clock.t, scope, kind))
                return True
        return False

    # --- the database and what is in it ---------------------------------------------------------------------------

    async def build(self) -> None:
        from app.jobsearch import facts
        from app.jobsearch.employers import core as employers
        from app.jobsearch.work import night_backup
        from app.sites import where
        from tests.support import NO_SCREEN, PROFILE, load_profile

        labels = sorted({b.system for b in self.scenario.boards} | set(self.scenario.group_of.values()))
        self.keys = dict(zip(labels, job_systems(len(labels)), strict=False))
        grid = {d: sorted(self.scenario.grid.get(i, ())) for i, d in enumerate(WEEKDAYS)}
        run_hours = {m: dict(grid) for m in PROFILE["settings"]["run_hours"]}
        # A page-only job system is read by the owner's target-title words typed in its search box.
        target = ([{"id": "t0", "name": "Director of Programs", "titles": ["Director of Programs"]}]
                  if self.scenario.page_only else None)
        async with db.session_factory()() as session:
            await load_profile(
                session, OWNER,
                criteria={**PROFILE["criteria"], **NO_SCREEN, "search_plan": ["director"],
                          **({"target_roles": target} if target else {})},
                settings={**PROFILE["settings"], "run_hours": run_hours, "backup_nightly": True})
            await session.commit()
        async with db.session_factory()() as session:
            for board in self.scenario.boards:
                employer = await employers.find_or_make(session, OWNER, board.employer)
                assert employer is not None
                employer.ats, employer.board = self.keys[board.system], FakeSystem.parts(board.host)
                employer.board_url, employer.check_directly = f"https://{board.host}/jobs", True
            await where.seed_employer_sites(session, OWNER)
            await self.seed_owed(session)
            # The night before was backed up (a start that finds yesterday uncovered makes that backup at once).
            await facts.put(session, OWNER, night_backup.FACT, f"day:{(EPOCH - timedelta(days=1)).date().isoformat()}")
            await session.commit()

    async def seed_owed(self, session) -> None:
        """The postings a board's `owed` says it already holds: open, through the code gates (a day ago), no text, so
        the night owes their texts (`needing_text`) before it reads any board."""
        from app.jobsearch.employers import core as employers
        from app.jobsearch.measures.pay_place import match_key
        from tests.jobsearch.text_layers import enter_texts, holding

        before = EPOCH - timedelta(days=1)
        for board in self.scenario.boards:
            if not board.owed:
                continue
            employer = await employers.find_or_make(session, OWNER, board.employer)
            assert employer is not None
            title = board.roles[0]
            have = {p.ext_id for p in (await session.scalars(select(JobPosting).where(
                JobPosting.employer_id == employer.id))).all()}
            session.add_all(holding(JobPosting(
                owner=OWNER, employer_id=employer.id, ext_id=f"owed-{n}", company=board.employer, title=title,
                ats=self.keys[board.system], match_key=match_key(board.employer, f"{title}-{n}"), first_seen=before,
                last_seen=before, links=[], filtered_at=before, route="titles",
                url=f"https://{board.host}/jobs/owed-{n}"), None)
                for n in range(1, board.owed + 1) if f"owed-{n}" not in have)
        await enter_texts(session)

    async def start_engine(self) -> None:
        """The engine's start, as `main._running` makes it, up to the loops: the start-up fix-ups (the stops are loaded,
        a read the last stop cut short is settled, the missions are made), then the schedule's loop and the minute's
        look at the backup."""
        from app.jobsearch.loops import startup

        async with db.session_factory()() as session:
            with db.background():
                await startup.run_startup_fixups(session, OWNER, late=False)
            await session.commit()
        with db.background():
            with db.turn_for("schedule pass"):
                self.tasks.append(asyncio.create_task(self.schedule_loop(), name="schedule"))
            with db.turn_for("work queue"):
                self.tasks.append(asyncio.create_task(self.minute_loop(), name="minute"))

    def edges(self) -> list[tuple[float, bool]]:
        """The instants the grid's ticked state changes (an hour boundary where one side is ticked and the other not),
        with whether a block begins there, for the scenario's days and the day after."""
        grid, found, ticked = self.scenario.grid, [], None
        for hour in range(int((self.scenario.days + 1) * 24) + 1):
            now = grid.get(int(hour // 24) % 7, frozenset())
            on = (hour % 24) in now
            if ticked is not None and on != ticked:
                found.append((hour * 3600.0, on))
            ticked = on
        return found

    def ticked(self, at: float) -> bool:
        return (int(at // 3600) % 24) in self.scenario.grid.get(int(at // 86400) % 7, ())

    def sleep_for(self, now: float, base: float, *, ends_only: bool = False) -> float:
        """How long a loop whose own tick is `base` seconds sleeps from `now`. It keeps the app's tick (every `base`
        seconds from the start) `AT_EDGES` either side of the edge of a block (`ends_only`: of a block's end, and for
        `AFTER_END` after it, where the backup waits for what still runs), looks every `INSIDE_EVERY` seconds inside a
        block and `QUIET_EVERY` away from one, and never sleeps past the start of an edge's window. Every look is on the
        app's own lattice."""
        lattice = base - now % base
        edges = [at for at, began in self.edges() if not (ends_only and began)]
        if any(-AT_EDGES <= now - at <= AT_EDGES for at in edges) or (
                ends_only and any(0 <= now - at <= AFTER_END for at in edges)):
            return lattice
        step = INSIDE_EVERY if self.ticked(now) else QUIET_EVERY
        wake = now + min([step, *(at - AT_EDGES - now for at in edges if at - AT_EDGES > now)])
        return max(wake - wake % base - now, lattice)

    async def schedule_loop(self) -> None:
        """`schedule.schedule_loop`'s pass at the app's own tick (`SCHEDULE_CHECK_SECONDS`, from the same instant), with
        the looks thinned away from the edges of a block (`sleep_for`: a pass costs about a tenth of a real second)."""
        from app.jobsearch.loops import schedule

        step = float(schedule.SCHEDULE_CHECK_SECONDS)
        while True:
            await schedule.schedule_pass()
            await asyncio.sleep(self.sleep_for(self.clock.t, step))

    async def minute_loop(self) -> None:
        """The work queue's minute tick, as far as a night is concerned: the night's backup, asked for once a minute
        after a block's end, and less often away from it."""
        from app.jobsearch.work import night_backup
        from app.timeutil import utc_now

        while True:
            await night_backup.start_if_due(OWNER, utc_now())
            await asyncio.sleep(self.sleep_for(self.clock.t, 60.0, ends_only=True))

    async def stop_engine(self) -> None:
        """What `main._running` does at a stop: the loops end (a backup in flight with them), the board reads end
        (`boards_night.stop_all`), the traffic meter's last window is written, and every task is waited for."""
        from app.jobsearch.fetch import traffic
        from app.jobsearch.missions import boards_night
        from app.jobsearch.work import night_backup

        running = [*self.tasks, *(t for t in (night_backup._running,) if t is not None and not t.done())]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self.tasks.clear()
        await boards_night.stop_all()
        await traffic.stop_meter()
        await asyncio.sleep(0)

    async def restart(self) -> None:
        """An engine restart: the loops are cancelled, the module state is emptied, the database file is kept, and the
        start-up runs again."""
        await self.stop_engine()
        PRISTINE.restore()
        PRISTINE.seed(self.scenario.seed)
        await self.start_engine()

    # --- the record -------------------------------------------------------------------------------------------------

    def trace(self, alive: tuple[str, ...], reads: tuple[Read, ...], runs: tuple[RunRecord, ...]) -> Trace:
        ledger = self.ledger
        return Trace(
            scenario=self.scenario, rows=tuple(ledger.rows), reads=reads, handovers=tuple(ledger.handovers),
            turns=tuple(ledger.turns), faults=tuple(ledger.faults), leases=tuple(ledger.leases),
            backups=tuple(ledger.backups), queue=tuple(ledger.queue), runs=runs, alive=alive,
            takes=tuple(ledger.takes), settles=tuple(ledger.settles), starts=tuple(ledger.starts),
            claims=tuple(ledger.claims), rises=tuple(ledger.rises))

    async def fault_records(self) -> None:
        """One `Fault` for each scripted trouble that bit (a failing row of the ledger on its scope in its window, or
        the trouble the world made itself): when it first bit, whose fault the scenario says it was, and whether the
        database holds a stop, a pause, a rest or a refusal count on its scope at the end (`BrowserDomain`)."""
        async with db.read_session_factory()() as reader:
            kept = (await reader.scalars(select(BrowserDomain).where(
                (BrowserDomain.stopped_at.is_not(None)) | (BrowserDomain.refusals > 0)))).all()
            await reader.commit()
        stopped = [row.domain for row in kept]
        for trouble in troubles_of(self.scenario):
            seen = [t for t, scope, kind in self.fired if scope == trouble.scope and kind == trouble.kind]
            seen += [r.t for r in self.ledger.rows
                     if r.scope == trouble.scope and r.via == "plain" and trouble.window[0] <= r.t < trouble.window[1]
                     and trouble.kind in ("line", "5xx") and r.status in COUNTS_NOTHING]
            if not seen:
                continue
            left = any(trouble.scope == "db" or d == trouble.scope or trouble.scope.endswith(f".{d}")
                       or d.startswith(f"{trouble.scope}|") for d in stopped)
            self.ledger.faults.append(Fault(min(seen), trouble.scope, trouble.fault_of, left))

    async def records(self) -> tuple[tuple[Read, ...], tuple[RunRecord, ...]]:
        from app.jobsearch.missions import boards_night

        async with db.read_session_factory()() as reader:
            postings = (await reader.scalars(
                select(JobPosting).order_by(JobPosting.first_seen, JobPosting.ext_id))).all()
            reads = tuple(
                Read((p.first_seen - EPOCH).total_seconds(), p.ext_id,
                     p.opportunity_id is not None or (p.filtered_at is not None and p.filtered_by is None),
                     p.filtered_by) for p in postings)
            rows = (await reader.execute(
                select(MissionRun.id, MissionRun.outcome, Mission.key).join(
                    Mission, Mission.id == MissionRun.mission_id).order_by(MissionRun.started_at, MissionRun.id))).all()
            await reader.commit()
        runs = tuple(
            RunRecord(f"{key}#{n}", outcome, "read-task" if run_id in boards_night._tasks else None)
            for n, (run_id, outcome, key) in enumerate(rows, 1))
        return reads + await self.role_reads(), runs

    async def role_reads(self) -> tuple[Read, ...]:
        """What became of each role in the analyst's line, as the checker's `Read`: kept when it was analysed, with the
        reason it was given up on otherwise, none when it is still waiting (a role dropped with no word)."""
        from app.jobsearch.models import Opportunity
        from app.jobsearch.research.line import DONE, FAILED
        from app.models.work import TrailEvent

        if not self.actors.ids:
            return ()
        async with db.read_session_factory()() as reader:
            roles = (await reader.scalars(select(Opportunity).where(Opportunity.analysis_state.is_not(None)))).all()
            said = {e.link_id for e in (await reader.scalars(select(TrailEvent).where(
                TrailEvent.event == "analysis_failed"))).all()}
            await reader.commit()
        return tuple(
            Read(0.0, self.actors.names[str(r.id)], r.analysis_state == DONE,
                 "given up on after three hand-overs" if r.analysis_state == FAILED and r.id in said else None)
            for r in sorted(roles, key=lambda r: self.actors.names[str(r.id)]) if str(r.id) in self.actors.names)


@contextlib.contextmanager
def _surroundings(scenario: Scenario, folder: Path, world_of: Callable[[], World]) -> Iterator[None]:
    """Everything a night changes outside itself, for the length of the run."""
    from app import backups, egress, timeutil
    from app.errors import Busy
    from app.jobsearch import adapters
    from app.jobsearch.fetch import polite
    from app.jobsearch.work import night_backup
    from app.settings import settings

    data = folder / "data"
    data.mkdir()
    from app.jobsearch.browser import camoufox
    from app.jobsearch.browser import queue as browser_queue
    from app.jobsearch.browser.recipes import page_run
    from app.jobsearch.missions import boards_night, catch_up
    from app.jobsearch.postings import index
    from app.jobsearch.research import analysis
    from app.jobsearch.research import employer as employer_research
    from app.jobsearch.work import engine_calls, session_kinds
    from app.sites import registry

    saved_db = (db._engine, db._sessions, db._read_sessions, db._lifeline_engine, db._lifeline_sessions)
    saved_random = random.getstate()
    real_write = backups.files.write

    def write(source, target, at):
        world = world_of()
        world.ledger.backups.append(Backup(world.clock.t))
        return real_write(source, target, at)

    seed = scenario.seed
    random.seed(seed)
    with contextlib.ExitStack() as stack:
        stack.enter_context(_put(settings, "owner", OWNER))
        stack.enter_context(_put(settings, "timezone", "UTC"))  # the owner's zone, whatever the machine's is
        stack.enter_context(_put(timeutil, "_chosen_zone", ""))
        stack.enter_context(_put(timeutil, "_last_unique", datetime.min.replace(tzinfo=UTC)))
        stack.enter_context(_env("RESUMEBOT_DATA_DIR", str(data)))
        stack.enter_context(_put(uuid, "os", _UuidSource(seed)))
        stack.enter_context(_put(polite, "make", lambda: world_of().net.make()))
        stack.enter_context(_put(backups.files, "write", write))
        stack.enter_context(_put(night_backup, "_running", None))
        stack.enter_context(_put(night_backup, "_failed_at", None))
        stack.enter_context(_put(adapters, "ADAPTERS", {}))
        stack.enter_context(_put(camoufox, "shared", lambda: world_of().pages.browser()))
        stack.enter_context(_put(engine_calls, "_backend", _Backend()))
        pings = Pings(world_of)
        stack.enter_context(_put(polite, "resolve", pings.resolve))
        stack.enter_context(_put(polite, "_open", pings.open))
        stack.enter_context(_put(egress.settings, "egress_proxy", ""))
        stack.enter_context(_put(egress.settings, "egress_wanted", False))
        real_step = boards_night._do_step

        async def do_step(*args, **kwargs):
            if world_of().active("db", "busy"):
                raise Busy("the write turn did not come in time")
            return await real_step(*args, **kwargs)

        stack.enter_context(_put(boards_night, "_do_step", do_step))

        @contextlib.asynccontextmanager
        async def person_tab(url: str | None = None):
            from urllib.parse import urlsplit

            tab = PersonTab(world_of(), urlsplit(url or "").hostname or "")
            try:
                yield tab
            finally:
                tab.close()

        stack.enter_context(_put(page_run, "tab", person_tab))
        stack.enter_context(_put(registry, "for_host", _for_host(registry.for_host, world_of)))
        # A board's stops are kept under the address it is read at: the made-up host's, as a real board's own.
        stack.enter_context(_put(index, "board_link", lambda employer: employer.board_url))
        # What a night here does not play: the page browser's queue, Claude's analysis and the catch-up after an import
        # (the page and the lanes are the other fakes, `_fakepage.py` and `_fakelane.py`). A scenario with a `queue`
        # (`_queue.py`) plays the browser's queue and the pool's hand-out of sessions as the app has them: the other
        # nights leave both out.
        left_out = [(catch_up, "advance", _empty_list),
                    (catch_up, "look_for_boards", _empty_list), (catch_up, "read_ahead", _empty_dict),
                    (analysis, "settle_rounds", _nothing), (analysis, "resume_waiting", _nothing),
                    (employer_research, "finish_boards", _nothing)]
        if not getattr(scenario, "queue", False):
            left_out += [(browser_queue, "watch", _nothing), (session_kinds, "next_kind", _nothing)]
        for owner, name, value in left_out:
            stack.enter_context(_put(owner, name, value))
        stack.callback(random.setstate, saved_random)
        stack.callback(lambda: setattr_all(db, saved_db))
        yield


def setattr_all(module: types.ModuleType, saved: tuple) -> None:
    module._engine, module._sessions, module._read_sessions, module._lifeline_engine, module._lifeline_sessions = saved


async def _night(scenario: Scenario, clock: Clock, folder: Path, holder: list[World]) -> Trace:
    from process_engine import loader

    from app.jobsearch import adapters
    from app.jobsearch.fetch import traffic
    from app.jobsearch.work import session_kinds

    world = World(scenario, clock, folder)
    holder.append(world)
    path = folder / "app.db"
    shutil.copyfile(template(), path)
    PRISTINE.restore()
    PRISTINE.seed(scenario.seed)
    db.configure(db.sqlite_url(path))
    for engine in (db._engine, db._lifeline_engine):  # a throwaway file: no wait on the disk's flush at each commit
        event.listen(engine.sync_engine, "connect", _no_syncs)  # type: ignore[union-attr]
    loader.set_owner_versions({}, {})
    session_kinds.forget()
    turns: list[Turn] = []

    def held(seconds: float) -> None:
        turns.append(Turn(clock.t, db._holder.get() or "writer", seconds))

    db.turn_watchers.append(held)
    try:
        await world.build()
        keyed = {key: scenario.boards for key in world.keys.values()}
        for label, key in world.keys.items():
            mine = tuple(b for b in keyed[key] if b.system == label)
            made = PageOnlySystem if mine and all(b.host in scenario.page_only for b in mine) else TroubledSystem
            adapters.ADAPTERS[key] = made(key, mine, label in scenario.calm, lambda: world)  # type: ignore[assignment]
        await world.actors.seed()
        if world.queue is not None:  # the queue's night starts the app's fix-ups, not its schedule (`_queue.py`)
            await world.queue.start()
        else:
            await world.start_engine()
        world.actors.start()
        end = scenario.days * 86400.0
        for at in sorted(scenario.restarts):
            await asyncio.sleep(max(at - clock.t, 0.0))
            await world.restart()
        await asyncio.sleep(max(end - clock.t, 0.0))
        await world.actors.stop()
        if world.queue is not None:
            await world.queue.stop()
            await world.queue.records()
        await world.stop_engine()
        reads, runs = await world.records()
        await world.fault_records()
        world.ledger.turns.extend(turns)
        others = tuple(sorted(f"{t.get_name()} {t.get_coro()!r}" for t in asyncio.all_tasks()
                              if t is not asyncio.current_task()))
        return world.trace(others, reads, runs)
    finally:
        db.turn_watchers.remove(held)
        await world.actors.stop()
        if world.queue is not None:
            await world.queue.stop()
        await world.stop_engine()
        await db.dispose()
        traffic.meter.reset()  # the meter a stop ended is a new one for whatever runs next in this process
        db._engine = db._sessions = db._read_sessions = db._lifeline_engine = db._lifeline_sessions = None
        PRISTINE.restore()


def play(scenario: Scenario) -> Trace:
    """Play `scenario` on a virtual clock from Monday 00:00 for its days, and return its trace. The same scenario and
    seed give the same trace."""
    import_the_app()
    folder = Path(tempfile.mkdtemp(prefix="night-"))
    holder: list[World] = []
    try:
        with _surroundings(scenario, folder, lambda: holder[0]):
            return run_virtual(lambda clock: _night(scenario, clock, folder, holder))
    finally:
        shutil.rmtree(folder, ignore_errors=True)

