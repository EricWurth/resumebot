"""The browser queue's night: the app's own queue (`browser/queue.py` makes the items, `items.py` hands them out,
`leases.py` keeps and takes them back, `handback.py` settles them, the door `browser/mcp.py` answers the sessions),
the pool's hand-out of sessions (`work/session_kinds.hand_out`, with its claims, `work/hand_outs.py`), the code-first
worker's calls (`items.code_take`, `page_turn`, `code_pass_on`) and the page browser's pace, all real, over a database
of their own and the virtual clock. What is faked is what leaves the program: the Claude sessions (a fake session calls
the door's tools on a script and loads its pages in the fake page browser, `_fakepage.py`, so every page load is one
ledger row the pace and grid invariants read), the runner that starts them, and the pages. No model, no browser.

A scenario that wants it is a `QueueScenario` (its `queue` is true): `_world.py` then leaves the queue's `watch` and the
pool's `next_kind` in, starts the app's start-up fix-ups instead of its schedule and minute loops, and hands the rest
of the night to `QueuePlay`. Every other night is as it was. The roles are made up (`*.example.test`) and each is a
`read` item (a Sourced role whose original posting holds no text): what happens to it is `QItem.script`, one word
for each try a session makes, and `QItem.code`, what the code-first worker does with it.

What the night records (`_ledger.py`) is read by `_invariants_q.py`: who was given what (`Take`), what became of each
hold (`Settle`, read from the app's own attempt log at the end), the sessions started and the claims made for them
(`Start`, `Claim`) and each rise of an item's tries with the last attempt's outcome (`TryRise`)."""

import asyncio
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

from sqlalchemy import select

from app import db
from app.jobsearch.models import BrowserAttempt, BrowserItem, HandOut
from app.sites.models import Site
from app.timeutil import aware

from . import Scenario
from ._clock import EPOCH
from ._ledger import Claim, Settle, Start, Take, TryRise

#: What a session does with a page it loads: "text" hands back the posting, "blank" says the page was empty, "gone" that
#: the posting is down, "slow" works on past its item's time box (calling the heartbeat, so its lease is renewed), and
#: "hang" goes silent so its lease runs out. The page's status wins over the word: a refusal is handed back as a block.
SCRIPTS = ("text", "blank", "gone", "slow", "hang")
#: What the code-first worker does: pass the item on to a session, or settle it itself.
CODE_WORDS = ("pass", "text", "blank")
#: The job board the queue's sessions also scan (a site read in the browser makes sessions worth starting).
SITE = "board.example.org"
POLL, IDLE, CODE_LOOK = 1800.0, 1800.0, 600.0
#: The longest a night's session works before the runner ends it (the app's own stop is its item share).
MOST_CALLS = 400
#: A posting's whole text, made of sentences that differ, so no check takes it for a stub or a repeat.
BODY = " ".join(
    f"Responsibility {n}: the director of {topic} leads the work, sets the priorities and reports on the results to "
    f"the executive team each quarter, and the role manages {n + 2} people." for n, topic in enumerate(
        ("programs", "operations", "partnerships", "data", "people", "finance", "planning", "outreach"), 1))


@dataclass(frozen=True)
class QItem:
    """One role the queue is to read: its `name`, the `host` its original posting is on, what each session try does
    (`script`: the first word for the first try, the last word for every one after), and what the code-first worker
    does (`code`)."""

    name: str
    host: str
    script: tuple[str, ...] = ("text",)
    code: str = "pass"

    def __post_init__(self) -> None:
        if not self.script or any(word not in SCRIPTS for word in self.script):
            raise ValueError(f"a session's script is words of {SCRIPTS}, not {self.script!r}")
        if self.code not in CODE_WORDS:
            raise ValueError(f"the code worker's word is one of {CODE_WORDS}, not {self.code!r}")


@dataclass(frozen=True)
class QueueScenario(Scenario):
    """A night of the browser queue. `sessions` runners ask the pool for work; `code` turns the code-first worker on;
    `lost_starts` are the numbers (from 1) of the sessions whose start never reached the runner (the claim is given
    back, as the dispatcher gives a claim back when its command is lost)."""

    queue: bool = True
    items: tuple[QItem, ...] = ()
    sessions: int = 2
    code: bool = False
    lost_starts: tuple[int, ...] = ()


def body_of(name: str) -> str:
    return f"{name}: {BODY}"


class QueuePlay:
    """The queue's night, for one `World`."""

    def __init__(self, world) -> None:
        self.world = world
        self.scenario: QueueScenario = world.scenario
        self.ledger = world.ledger
        self.tasks: list[asyncio.Task] = []
        self.names: dict[str, str] = {}  # a role's id -> its name
        self.item_names: dict[str, str] = {}  # an item's id -> its role's name
        self.claim_labels: dict[str, str] = {}
        self.released: dict[str, float] = {}  # a claim given back -> when
        self.tried: dict[str, int] = {}
        self.tries: dict[str, int] = {}
        self.started = 0
        self.saved: list[tuple[object, str, object]] = []

    # --- the surroundings -------------------------------------------------------------------------------------------

    def _put(self, obj, name: str, value) -> None:
        self.saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    async def start(self) -> None:
        from app.jobsearch.browser import pace as browser_pace
        from app.jobsearch.loops import startup
        from app.settings import settings

        from ._world import OWNER

        token = self.world.folder / "browser-token"
        token.write_text("night-token\n", encoding="utf-8")
        self._put(settings, "browser_token_file", str(token))
        async with db.session_factory()() as session:
            with db.background():
                await startup.run_startup_fixups(session, OWNER, late=False)
            await session.commit()
        if self.scenario.code:
            browser_pace.code_running(OWNER, True)
        await self.seed()
        for n in range(1, self.scenario.sessions + 1):
            self.tasks.append(asyncio.create_task(self.runner(n), name=f"runner {n}"))
        if self.scenario.code:
            self.tasks.append(asyncio.create_task(self.code_worker(), name="code worker"))
        self.tasks.append(asyncio.create_task(self.reconcile(), name="reconcile"))

    async def stop(self) -> None:
        from app.jobsearch.browser import pace as browser_pace

        from ._world import OWNER

        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        browser_pace.code_running(OWNER, False)
        while self.saved:
            obj, name, value = self.saved.pop()
            setattr(obj, name, value)

    async def seed(self) -> None:
        from app.jobsearch import stages  # noqa: F401  (the roles' stage below is a stage's name)
        from app.jobsearch.browser import queue as browser_queue
        from app.jobsearch.measures.pay_place import match_key
        from app.jobsearch.missions import core as missions
        from app.jobsearch.models import Opportunity
        from app.jobsearch.research import analysis
        from app.timeutil import owner_today
        from tests.support import learn_sites

        from ._world import OWNER

        async with db.session_factory()() as session:
            await missions.ensure(session, OWNER)
            mission = await missions.get(session, OWNER, missions.BROWSER)
            await missions.resume(session, mission, by="Tester")
            for n, item in enumerate(self.scenario.items, 1):
                link = f"https://{item.host}/jobs/{n}"
                role = Opportunity(
                    owner=OWNER, slug=item.name, company=f"Org {item.name}", title=f"Programs Director {n}",
                    match_key=match_key(f"Org {item.name}", f"Programs Director {n}"), origin="scout",
                    status="second_impression", found=owner_today(), url=link, board_url=f"https://board.example.test/{n}",
                    source_url=link, source_kind="employer", sourced_at=EPOCH, analysis_state=analysis.NO_TEXT)
                session.add(role)
                await session.flush()
                self.names[str(role.id)] = item.name
            site = Site(owner=OWNER, url=f"https://{SITE}/jobs/", kind="job_board", label="Board", read_by="browser",
                        created_at=EPOCH, added_by="app")
            session.add(site)  # a board read in the browser: the queue holds a scan of it, and sessions are handed out
            await session.flush()
            await learn_sites(session, site)
            await session.commit()
        async with db.session_factory()() as session:
            await browser_queue.refresh(session, OWNER)
            await session.commit()
        await self.look("seed")

    # --- what the night looks at ------------------------------------------------------------------------------------

    async def item_name(self, item_id: str) -> str:
        if item_id not in self.item_names:
            async with db.read_session_factory()() as reader:
                target = await reader.scalar(select(BrowserItem.target).where(BrowserItem.id == uuid.UUID(item_id)))
                await reader.commit()
            self.item_names[item_id] = self.names.get(str(target), f"scan:{target}")
        return self.item_names[item_id]

    async def look(self, cause: str) -> None:
        """Every item's tries as the database holds them now; a rise is a `TryRise`, with the outcome of the item's last
        attempt (what the app made of it)."""
        async with db.read_session_factory()() as reader:
            rows = (await reader.execute(select(BrowserItem.id, BrowserItem.tries))).all()
            last = {}
            for row_id, tries in rows:
                before = self.tries.get(str(row_id), 0)
                if (tries or 0) > before:
                    outcome = await reader.scalar(select(BrowserAttempt.outcome).where(
                        BrowserAttempt.item_id == row_id).order_by(BrowserAttempt.at.desc()).limit(1))
                    last[row_id] = (before, tries or 0, outcome or "none")
            await reader.commit()
        for row_id, (before, after, outcome) in last.items():
            name = await self.item_name(str(row_id))
            self.ledger.rises.append(TryRise(self.world.clock.t, name, before, after, outcome))
        self.tries = {str(row_id): tries or 0 for row_id, tries in rows}

    async def reconcile(self) -> None:
        """The work queue's `browser.reconcile` to-do, as the app runs it: the queue is made to match the roles, a
        leased item left to its worker."""
        from app.jobsearch.browser import queue as browser_queue

        from ._world import OWNER

        while True:
            await asyncio.sleep(POLL)
            if not self.world.ticked(self.world.clock.t):
                continue
            async with db.session_factory()() as session:
                await browser_queue.refresh(session, OWNER)
                await session.commit()

    # --- a session's calls ------------------------------------------------------------------------------------------

    def ctx(self, sid: str, claim: str | None = None) -> SimpleNamespace:
        headers = {"authorization": "Bearer night-token", "x-session-id": sid}
        if claim:
            headers["x-claim"] = claim
        return SimpleNamespace(headers=headers)

    async def call(self, tool, ctx, *args, **kwargs) -> dict:
        reply = await tool(ctx, *args, **kwargs)
        await self.look(getattr(tool, "__name__", "call"))
        return reply

    async def ask(self, runner: str) -> dict:
        from app.jobsearch.work import session_kinds

        from ._world import OWNER

        async with db.session_factory()() as session:
            reply = await session_kinds.hand_out(session, OWNER, runner)
            await session.commit()
        return reply

    async def runner(self, number: int) -> None:
        """A runner of the pool: it asks for work, and starts a session for a claim of the browser's kind."""
        from app.jobsearch.work.hand_outs import BROWSER_READER

        name = f"session-{number}"
        end = self.scenario.days * 86400.0 - 600.0
        while self.world.clock.t < end:
            if not self.world.ticked(self.world.clock.t):
                await asyncio.sleep(IDLE)
                continue
            reply = await self.ask(name)
            if reply.get("next") == BROWSER_READER and reply.get("claim"):
                await self.session(name, reply["claim"])
            else:
                await asyncio.sleep(POLL)

    async def session(self, runner: str, claim: str) -> None:
        from app.jobsearch.browser import mcp
        from app.jobsearch.work import hand_outs

        from ._world import OWNER

        self.started += 1
        label, claim_label = f"s{self.started}", f"c{self.started}"
        self.claim_labels[claim] = claim_label
        self.ledger.starts.append(Start(self.world.clock.t, label, claim_label))
        if self.started in self.scenario.lost_starts:  # the start never reached the runner
            async with db.session_factory()() as session:
                await hand_outs.release(session, OWNER, claim)
                await session.commit()
            self.released[claim] = self.world.clock.t
            await asyncio.sleep(POLL)
            return
        sid = f"browser_reader-{self.started:08x}"
        held: str | None = None
        first = True
        for _ in range(MOST_CALLS):
            ctx = self.ctx(sid, claim if first else None)
            first = False
            reply = await self.call(mcp.browser_next_item, ctx)
            if reply.get("stop"):
                return
            if wait := reply.get("wait_seconds"):
                await asyncio.sleep(wait)
                continue
            item = reply.get("item")
            if not item:
                await asyncio.sleep(POLL)
                continue
            name = await self.item_name(item["item_id"])
            if item["item_id"] != held:
                self.ledger.takes.append(Take(self.world.clock.t, label, name, item["domain"]))
                held = item["item_id"]
            await self.work(ctx, label, name, item)
            held = None

    async def load(self, host: str, url: str) -> int:
        async with self.world.pages.browser().tab(host) as (_driver, tab):
            return await tab.go(url)

    async def work(self, ctx, label: str, name: str, item: dict) -> None:
        """What a session does with the item it holds: ask the door when it may load, load the page, hand back."""
        from app.jobsearch.browser import mcp

        script = next((i.script for i in self.scenario.items if i.name == name), ("scan",))
        tried = self.tried.get(name, 0)
        word = script[min(tried, len(script) - 1)]
        self.tried[name] = tried + 1
        beat = await self.call(mcp.browser_heartbeat, ctx)
        if beat.get("item_returned") or beat.get("holding") is False:
            return  # the item went back (its page was not due before its time box ended)
        status = await self.load(item["domain"], item["link"])
        item_id = item["item_id"]
        if status in (401, 403, 429):
            await self.call(mcp.browser_hand_back, ctx, item_id, "blocked", url=item["link"],
                            note=f"HTTP {status}: a bot check page, Just a moment, checking your browser")
        elif item["kind"] == "scan":
            await self.call(mcp.browser_hand_back, ctx, item_id, "done")
        elif word == "hang":
            await asyncio.sleep(3 * 3600.0)  # silent: its lease runs out (the app's own, 10 minutes)
        elif word == "slow":
            for _ in range(60):  # works on past the time box, and calls the heartbeat as a session does
                await asyncio.sleep(120.0)
                beat = await self.call(mcp.browser_heartbeat, ctx)
                if beat.get("holding") is False:
                    break
        elif word == "gone":
            await self.call(mcp.browser_hand_back, ctx, item_id, "gone", note="the page says the job is no longer open")
        elif word == "blank":
            await self.call(mcp.browser_hand_back, ctx, item_id, "unreadable",
                            note=f"the page loaded blank on try {tried + 1}, nothing to read")
        else:
            await self.call(mcp.browser_hand_back, ctx, item_id, "text", text=body_of(name))

    # --- the code-first worker --------------------------------------------------------------------------------------

    async def code_worker(self) -> None:
        """The app's own code-first worker, as far as the queue is concerned: it takes what code has still to try, keeps
        the domain's page turn (`items.page_turn`), loads the page, and settles the item or passes it on to a
        session."""
        from app.jobsearch.browser import handback, items
        from app.jobsearch.browser import pace as browser_pace
        from app.timeutil import utc_now

        from ._world import OWNER

        sid = f"{browser_pace.CODE}-night"
        end = self.scenario.days * 86400.0 - 600.0
        while self.world.clock.t < end:
            if not self.world.ticked(self.world.clock.t):
                await asyncio.sleep(IDLE)
                continue
            browser_pace.code_turn(sid, True)
            try:
                async with db.session_factory()() as session:
                    row = await items.code_take(session, OWNER, sid)
                    await session.commit()
                await self.look("code_take")
                if row is None:
                    due = items.code_due(sid)  # when the earliest item it passed over is ready, else a look in a while
                    wait = (due - utc_now()).total_seconds() if due is not None else CODE_LOOK
                    await asyncio.sleep(min(max(wait, 30.0), CODE_LOOK))
                    continue
                name = await self.item_name(str(row.id))
                self.ledger.takes.append(Take(self.world.clock.t, "code", name, row.domain))
                word = next((i.code for i in self.scenario.items if i.name == name), "pass")
                async with db.session_factory()() as session:
                    try:
                        turn = await items.page_turn(session, OWNER, row.domain, utc_now(), wall_left=120.0)
                        await session.commit()
                    except items.PaceAhead as ahead:
                        await items.code_hold(session, OWNER, sid, row.id, ahead.until, utc_now(), row.domain)
                        await session.commit()
                        self.ledger.settles.append(Settle(self.world.clock.t, "code", name, "held"))
                        await self.look("code_hold")
                        continue
                await asyncio.sleep(turn)
                status = await self.load(row.domain, row.link or "")
                async with db.session_factory()() as session:
                    if status in (401, 403, 429):
                        await handback.hand_back(session, OWNER, row.id, "blocked", url=row.link, sid=sid,
                                                 note=f"HTTP {status}: a bot check page, Just a moment")
                    elif word == "pass":
                        await items.code_pass_on(session, OWNER, sid, row.id, "the page needs a person to read it")
                    elif word == "blank":
                        await handback.hand_back(session, OWNER, row.id, "unreadable", sid=sid,
                                                 note="the page loaded blank for the app's code")
                    else:
                        await handback.hand_back(session, OWNER, row.id, "text", text=body_of(name), sid=sid)
                    await session.commit()
                await self.look("code")
            finally:
                browser_pace.code_turn(sid, False)

    # --- what the night left ----------------------------------------------------------------------------------------

    async def records(self) -> None:
        """The app's own attempt log as `Settle`s, and the claims' outcomes (called when the night ends)."""
        async with db.read_session_factory()() as reader:
            attempts = (await reader.execute(select(
                BrowserAttempt.at, BrowserAttempt.session_id, BrowserAttempt.item_id, BrowserAttempt.outcome,
            ).order_by(BrowserAttempt.at))).all()
            claims = (await reader.scalars(select(HandOut).order_by(HandOut.created_at))).all()
            await reader.commit()
        labels = {f"browser_reader-{n:08x}": f"s{n}" for n in range(1, self.started + 1)}
        for at, sid, item_id, outcome in attempts:
            actor = "code" if (sid or "").startswith("code-") else labels.get(sid or "", sid or "app")
            name = await self.item_name(str(item_id))
            self.ledger.settles.append(Settle(((aware(at) or EPOCH) - EPOCH).total_seconds(), actor, name, outcome))
        for row in claims:
            label = self.claim_labels.get(str(row.id))
            if label is None:
                continue
            outcome = "taken" if row.session_id is not None else "lapsed"
            self.ledger.claims.append(Claim(((aware(row.created_at) or EPOCH) - EPOCH).total_seconds(), label, outcome))
        for claim, at in self.released.items():
            self.ledger.claims.append(Claim(at, self.claim_labels[claim], "released"))

