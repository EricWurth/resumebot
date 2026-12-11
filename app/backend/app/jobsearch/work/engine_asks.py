"""What the engine does when the page asks it something (the split of the app into a page and an engine).

A route whose answer needs work the page must not do (a profile re-rank, a site probe, adding a link, an owner action)
calls `engine_calls.ask(session, owner, name, args, wait_s)`. The ask is two rows saved together: the fact `ask:<id>`
(`{"name", "args", "asked_at"}`, JSON) and a to-do of the topic `ask` with the key <id>. The dispatcher's handler
(`handlers.engine_ask`) hands each ask to the function registered here under its name, saves the function's return
value as the fact `answer:<id>` (JSON), and then tells the page twice: one datagram (`notice.tell_page`, which does
nothing and returns False in a program that has no ports, as in the tests) and the waiters of this process
(`notice.waiters.notify`, which is how a one-program run such as a test hears its own answer; in the two-program
instance the engine's process has no waiter, so it costs nothing). The page re-reads the answer fact once when its
wait ends, so a notice that never came costs nothing.

A function registered here is `async def fn(session, owner, args)` and returns plain data that is not None (a dict).
`session` is a writer's session with no transaction open yet. A function that fetches or waits calls
`await db.release(session)` before it does (the repository's rule: the writer's turn is for writing), and may write
rows through `session`; the handler saves the answer in the same session and commits. A function that raises leaves the
to-do to back off and try again, and the page's wait ends in None.

At every start the dispatcher posts the topic `ask` once with the key `*` (and the hour's sweep does too): the handler
reads that as "every ask younger than a day that has no answer", which is how an ask whose to-do was lost, or whose
engine was down, is answered. Facts older than a day are forgotten by the hour tick (`facts.age_out`)."""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app import db, notice
from app.jobsearch import facts
from app.jobsearch.fetch import robots_kept
from app.jobsearch.work import engine_calls
from app.jobsearch.work.queue import topics

log = logging.getLogger(__name__)

#: The kind a notice, a waiter and the to-do are filed under (`engine_calls.ASK_KIND` is the same word).
KIND = "ask"

Ask = Callable[[AsyncSession, str, dict[str, Any]], Awaitable[Any]]

#: The functions, by the name the page asks for.
_asks: dict[str, Ask] = {}


def register(name: str, fn: Ask) -> None:
    """Say which function answers the ask called `name`. Asking again with the same name replaces the first."""
    _asks[name] = fn


def is_registered(name: str) -> bool:
    """Whether a function answers the ask called `name` in this process."""
    return name in _asks


async def run_here(session: AsyncSession, owner: str, name: str, args: dict[str, Any]) -> Any:
    """The whole app in one process (the test seam, `resumebot serve`) has no other program to ask: the function of the
    ask runs here and now, in the caller's own session, and what it returns comes back as `engine_calls.ask` would give
    it (plain data, read back from JSON). What the caller wrote so far is saved first, as `ask` saves it before it
    waits; no row is written for the ask. Raises `KeyError` when nothing is registered under `name`
    (`is_registered`)."""
    await db.release(session)
    result = await _asks[name](session, owner, args)
    await session.commit()
    return json.loads(json.dumps(result))


#: What `run_apart` began and has not finished (a task is only weakly held by the loop), so `settled` can wait for it.
_apart: set[asyncio.Task] = set()


def run_apart(owner: str, name: str, args: dict[str, Any]) -> None:
    """The one-program run of an ask nobody waits for (`engine_calls.ask` with no wait): the function runs as a task of
    its own, in a session of its own, so the request that asked answers at once. A failure is logged and loses nothing
    the ask wrote (the caller's work is saved before it)."""

    async def run() -> None:
        try:
            async with db.session_factory()() as session:
                await run_here(session, owner, name, args)
        except Exception:
            log.warning("engine ask %s failed when run apart", name, exc_info=True)

    task = asyncio.get_running_loop().create_task(run())
    _apart.add(task)
    task.add_done_callback(_apart.discard)


async def settled() -> None:
    """Wait for the asks `run_apart` began (a test, a stop)."""
    while _apart:
        await asyncio.gather(*list(_apart), return_exceptions=True)


async def unanswered(owner: str, keys: Iterable[str], now: datetime) -> list[tuple[str, dict[str, Any]]]:
    """The asks to answer, as (id, the ask's JSON read): those named by `keys` (an ask's id), or every ask when `keys`
    holds `*`; only those with no `answer:<id>` yet and asked less than a day before `now`. Read on a reader, so a look
    that finds nothing takes no writer's turn. A fact that cannot be read is logged and left."""
    named = tuple(keys)
    async with db.read_session_factory()() as reader:
        if topics.ANY in named:
            asked = await facts.get_many(reader, owner, "ask:")
        else:
            asked = {}
            for key in named:
                text = await facts.get(reader, owner, f"ask:{key}")
                if text is not None:
                    asked[f"ask:{key}"] = text
        answered = await facts.get_many(reader, owner, "answer:")
    cutoff = now - facts.FORGOTTEN_AFTER
    due: list[tuple[str, dict[str, Any]]] = []
    for fact_key, text in asked.items():
        ask_id = fact_key.removeprefix("ask:")
        if f"answer:{ask_id}" in answered:
            continue
        try:
            ask = json.loads(text)
            if not isinstance(ask["name"], str):
                raise TypeError("the name of the ask is not text")
            fresh = datetime.fromisoformat(ask["asked_at"]) >= cutoff
        except (ValueError, KeyError, TypeError):
            log.warning("engine ask %s cannot be read; left alone", ask_id)
            continue
        if fresh:
            due.append((ask_id, ask))
    return due


#: The asks being answered in this process now. The dispatcher runs each ask apart (`service.PER_KEY`) and a sweep's `*`
#: run names them all, so a second run that finds an ask already being answered leaves it to the first.
_answering: set[str] = set()

#: How many asks one run answers at once: the ask lane's own width (`queue.loop.LANES`), so a slow ask (a re-gate) does
#: not hold the quick ones read with it.
SLOTS = 2


def _clock() -> float:
    return time.monotonic()


def _today():
    from app.jobsearch.work import hours  # late: `hours` reads the profile

    return hours.day_of()


def _time_it(name: str, seconds: float) -> None:
    """Tally how long an ask took the engine (G15, docs/PRD.md 50.5): `ask:<name>:n`, `:seconds`, and the day's longest
    `:max_s`. Never raises: a count that fails says nothing."""
    try:
        from app.jobsearch.work import day_tally

        day = _today()
        day_tally.add(day, f"ask:{name}:n")
        day_tally.add(day, f"ask:{name}:seconds", seconds)
        day_tally.top(day, f"ask:{name}:max_s", seconds)
    except Exception:
        log.debug("engine ask timing failed", exc_info=True)


async def answer(owner: str, ask_id: str, ask: dict[str, Any]) -> None:
    """Run the function of the ask, save its return value as `answer:<id>` in the same transaction, commit, then tell
    the page. Raises `LookupError` when nothing is registered under the ask's name. An ask this process is answering
    already is left to that run."""
    name = ask["name"]
    fn = _asks.get(name)
    if fn is None:
        raise LookupError(f"no engine ask is registered under {name!r}")
    if ask_id in _answering:
        return
    _answering.add(ask_id)
    try:
        async with db.session_factory()() as session:
            began = _clock()
            result = await fn(session, owner, ask.get("args") or {})
            _time_it(name, _clock() - began)
            await facts.put(session, owner, f"answer:{ask_id}", json.dumps(result))
            await session.commit()
    finally:
        _answering.discard(ask_id)
    notice.tell_page(owner, [(KIND, ask_id)])
    notice.waiters.notify(KIND, [ask_id])


async def answer_due(owner: str, keys: Iterable[str], now: datetime) -> int:
    """Answer every ask `unanswered` finds, up to `SLOTS` at once, so a slow one does not hold the rest. An ask whose
    function raises is logged and the others are still answered; the first error is raised at the end, so the
    dispatcher keeps the to-do and backs off. Returns how many it tried."""
    due = [(i, a) for i, a in await unanswered(owner, keys, now) if i not in _answering]
    slots = asyncio.Semaphore(SLOTS)
    failures: list[Exception] = []

    async def one(ask_id: str, ask: dict[str, Any]) -> None:
        async with slots:
            try:
                await answer(owner, ask_id, ask)
            except Exception as exc:
                log.warning("engine ask %s (%s) failed", ask_id, ask.get("name"), exc_info=True)
                failures.append(exc)

    await asyncio.gather(*(one(i, a) for i, a in due))
    if failures:
        raise failures[0]
    return len(due)


async def _profile_after_save(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, str]:
    """What the page's save or restore of a profile part leaves to the engine. `args` is
    `{"kind", "version", "how"}`: the part, the version just stored (committed before the ask) and how it came to be, in
    the words a role's history says it ("was saved"). A new Hard pass checks every posting and role against the gates
    again (`after_save.run`, which takes the engine's `regate:<owner>` lock itself); a new Prioritization works every
    score out again, a page to a turn (`profile_store.works_out_again`); no other part runs anything. The answer is
    `{"said": <the sentence>}` (empty when there is nothing to say), and the same sentence is kept as the fact
    `said:<kind>:<version>`. The line of the scores comes first, as a save always said it."""
    from app.jobsearch.profile import after_save  # engine modules: imported where used, never at the page's import
    from app.jobsearch.profile import store as profile_store

    kind, version, how = str(args["kind"]), int(args["version"]), str(args["how"])
    said: list[str] = []
    await after_save.run(session, owner, kind, version, how, said)
    line = await profile_store.works_out_again(session, owner, kind, version)
    if line:
        said.insert(0, line)
    sentence = " ".join(said)
    await facts.put(session, owner, f"said:{kind}:{version}", sentence)
    return {"said": sentence}


register("profile.after_save", _profile_after_save)


# --- the asks of the site and employer routes -------------------------------------------
# The page saves the change and asks; the engine does the fetch or the re-gate. Each imports its engine module inside
# the function, so loading this file loads none of them.


async def schedule_open(session: AsyncSession, owner: str) -> bool:
    """Whether a site the owner added or switched on may be fetched now: inside a ticked hour of the grids of the
    missions that search, or the owner started the pathfinder lately (Run now, Wake up). Outside it nothing
    fetches the site's pages (the owner, 2026-11-23: "if i add a site, or ask you to add it, it waits until midnight.
    Thats the point of the timebox"; 2026-11-28: it waits for the next ticked hour; PRD 37.16, 55.12)."""
    from app.jobsearch.pool import core as pool
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import schedule_gate

    if await pool.owner_running(session, owner, pool.PATHFINDER):
        return True
    settings = (await profile_store.current(session, owner)).settings
    return await schedule_gate.running(session, owner, settings, schedule_gate.SEARCHING)


async def learn_first(owner: str, site_id: uuid.UUID) -> None:
    """The site's first fetches, in the grid's hours, just before its first recording: its terms are read and waited for
    (`_terms_first`) and the server tests it (`read_probe.settle`). The recording item calls it for a site the owner
    added, whose terms and test have not been done yet (`site.learn` outside the window made only the request)."""
    from app.sites import added, read_probe, terms_read
    from app.sites.models import Site

    async with db.read_session_factory()() as reader:
        site = await reader.get(Site, site_id)
        if site is None or site.owner != owner:
            return
        polite = site.polite if isinstance(site.polite, dict) else {}
        open_job = bool(polite.get("asked_at")) and not polite.get("read_at")  # `site.learn` posted it, no answer yet
        if terms_read.settled(site.polite) and not open_job and (site.read_found is not None or site.read_by != "auto"):
            return
    if open_job:
        await _wait_terms(owner, site_id)  # the answer sets the pace and hours the first listing page is loaded at
    else:
        await _terms_first(owner, site_id)
    async with db.read_session_factory()() as reader:
        site = await reader.get(Site, site_id)
        if site is None or site.read_found is not None or site.read_by != "auto":
            return
    async with db.session_factory()() as session:
        site = await session.get(Site, site_id)
        if site is None:
            return
        await added.reload()
        await read_probe.settle(session, site)
        await session.commit()


async def _site_probe(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`site.probe`, args `{site_id}`: test an `auto` site that has not been tested, from here (`read_probe.settle`: the
    polite fetch, at most 15 seconds) and write what was found on its row. Answers `{read, note}`; both are None when
    the site is gone, is not `auto`, or was tested already, or when it is not the grid's hours (nothing is fetched then:
    the test is made when the site's first recording is, `learn_first`)."""
    from app.sites import added, read_probe
    from app.sites.models import Site

    site = await session.get(Site, uuid.UUID(args["site_id"]))
    if site is None or site.owner != owner:
        return {"read": None, "note": None}
    if site.read_by == "auto" and site.read_found is None and not await schedule_open(session, owner):
        from app.sites import where

        if await where.adapter_system(session, site) is None:  # code reads that one: the answer needs no fetch
            return {"read": None, "note": None}
    from app.sites import where

    board = await where.adapter_system(session, site) is not None  # a board link of a job system
    address = site.url if board else None
    await db.release(session)
    if address:  # the board is new to the app: its host's robots.txt is read once now and kept (`robots_kept.learn`)
        await robots_kept.learn([address])
    await added.reload()  # the site was saved just before this ask: the overlay knows its host before it is tried
    site = await session.get(Site, site.id)
    if site is None:
        return {"read": None, "note": None}
    found = await read_probe.settle(session, site)
    return {"read": found.read if found else None, "note": found.note if found else None}


async def _site_regate(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`site.regate`, args `{cause}`: check every posting in the log and every role again against the gates now in force
    (`regate.run`), after a site to avoid was added or taken off the list. `cause` is the words the history says.
    Answers `{said}`, the line the re-gate says of what it changed."""
    from app.jobsearch.gating import regate

    report = await regate.run(session, owner, cause=str(args["cause"]))
    return {"said": report.said}


async def _employer_regate(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`employer.regate`, args `{employer_id, by}`: an employer's gate was changed and saved by the page
    (`employers.edit` with `defer_gate_change`). Check the log and the roles again, write the trail line, then settle
    which employers are watched, which the roles it moved can change (the order the save had when it did both itself).
    Answers `{said}`, or `{said: None}` when the employer is gone."""
    from app.jobsearch.employers import core as employers
    from app.jobsearch.models import Employer
    from app.sites import where

    employer = await session.get(Employer, uuid.UUID(args["employer_id"]))
    if employer is None or employer.owner != owner:
        return {"said": None}
    report = await employers.gate_changed(session, owner, employer, str(args["by"]))
    await db.release_if_free(session)  # the check and its line are committed; settling the watch is a turn of its own
    await where.settle_watch(session, owner)
    return {"said": report.said}


#: How long `site.learn` waits for the terms job of a site just added (a parse session reads the terms page), and how
#: often it looks. A job that is still waiting when the time is out leaves the first recording to the app's own pace and
#: hours; the job keeps its place and its answer still lands on the row (`terms_read.keep`).
TERMS_WAIT_S = 600.0
TERMS_POLL_S = 5.0

#: The sites `site.learn` is working on in this process now (a double click makes one recording, not two).
_learning: set[str] = set()


async def _learn_problem(session: AsyncSession, owner: str, site_id: uuid.UUID) -> str | None:
    """Why a site is not for `site.learn`, as a word, or None when it is: the site the owner added to search, switched
    on and not read in their own browser, that has no adapter reader, no skill or recipe in force, no open project and
    no open recording."""
    from sqlalchemy import select

    from app.sites import added, skills, where
    from app.sites.models import BY_BROWSER, Project, Site, SiteRecipe, SiteRecording

    site = await session.get(Site, site_id)
    if site is None or site.owner != owner:
        return "gone"
    if not added.owner_added_search(site):
        return "not added"
    if not site.on or site.read_by == BY_BROWSER:
        return "off"
    if await where.adapter_system(session, site) is not None:
        return "adapter"
    if added.runbook_covers(added.host_of(site.url)):  # a runbook of the registry reads it (docs/PRD.md 29.11)
        return "runbook"
    if await skills.current_skill(session, site.id) is not None or await session.scalar(
            select(SiteRecipe.id).where(SiteRecipe.site_id == site.id, SiteRecipe.retired_at.is_(None),
                                        SiteRecipe.state == "live").limit(1)) is not None:
        return "recipe"
    if await session.scalar(select(Project.id).where(
            Project.owner == owner, Project.site_id == site.id, Project.finished_at.is_(None)).limit(1)) is not None:
        return "project"
    if await session.scalar(select(SiteRecording.id).where(
            SiteRecording.owner == owner, SiteRecording.site_id == site.id,
            SiteRecording.state == "requested").limit(1)) is not None:
        return "recording"
    return None


async def _terms_first(owner: str, site_id: uuid.UUID, *, wait: bool = True) -> None:
    """Read the added site's terms before its first recording, and wait for the answer: the pace and hours they ask for
    are then known to the recording. Success or failure, the wait ends; a read that fails leaves the site at the app's
    own defaults, and its row says so (`terms_read.settle`). Reads on readers and waits with no transaction open.
    `wait` false (`site.learn`, which runs in the ask lane of width two, deep review 2, item 66): the terms job is
    posted and the parse session woken, and it returns at once; the recording item reads the answer
    (`learn_first`)."""
    from sqlalchemy import select

    from app.jobsearch.models import ParseJob
    from app.jobsearch.states import ParseKind
    from app.sites import terms_read
    from app.sites.models import Site

    if await terms_read.ask(owner, site_id) != "queued":
        return
    role = f"{terms_read.ROLE_PREFIX}{site_id}"

    async def state() -> tuple[uuid.UUID | None, str | None, Any]:
        async with db.read_session_factory()() as reader:
            job = await reader.scalar(select(ParseJob).where(
                ParseJob.owner == owner, ParseJob.kind == ParseKind.TERMS.value,
                ParseJob.role_id == role).order_by(ParseJob.created_at.desc()).limit(1))
            site = await reader.get(Site, site_id)
            read_at = site.polite.get("read_at") if site is not None and isinstance(site.polite, dict) else None
            return (job.id if job is not None else None), (job.state if job is not None else None), read_at

    job_id, _, _ = await state()
    if job_id is not None:
        await engine_calls.knock(str(job_id), reason=engine_calls.PARSE_ASKED)  # a parse session is woken for it
    if not wait:
        return
    await _wait_terms(owner, site_id)


async def _wait_terms(owner: str, site_id: uuid.UUID) -> None:
    """Wait (up to `TERMS_WAIT_S`, no transaction open) until the terms job of a site is answered or has ended, then
    leave a job that failed at the defaults (`terms_read.settle`). The recording item calls it (`learn_first`)."""
    from sqlalchemy import select

    from app.jobsearch.fetch import time_box
    from app.jobsearch.models import ParseJob
    from app.jobsearch.states import ParseKind, ParseState
    from app.sites import terms_read
    from app.sites.models import Site

    role = f"{terms_read.ROLE_PREFIX}{site_id}"

    async def state() -> tuple[str | None, Any]:
        async with db.read_session_factory()() as reader:
            job = await reader.scalar(select(ParseJob).where(
                ParseJob.owner == owner, ParseJob.kind == ParseKind.TERMS.value,
                ParseJob.role_id == role).order_by(ParseJob.created_at.desc()).limit(1))
            site = await reader.get(Site, site_id)
            read_at = site.polite.get("read_at") if site is not None and isinstance(site.polite, dict) else None
            return (job.state if job is not None else None), read_at

    waited = 0.0
    while waited < TERMS_WAIT_S:
        job_state, read_at = await state()
        if read_at or job_state in (ParseState.DONE.value, ParseState.FAILED.value):
            break
        async with time_box.waiting("the site's terms read"):  # a wait, not work: it never eats the item's box
            await asyncio.sleep(TERMS_POLL_S)
        waited += TERMS_POLL_S
    async with db.session_factory()() as session:  # a job that failed leaves its site at the defaults, and says so
        if await terms_read.settle(session, owner):
            await session.commit()


async def _site_learn(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`site.learn`, args `{site_id}`: a site the owner added to search (or switched on again) is learned at once, not
    in some night's slot. In this order: the site's terms job is posted and the parse session woken, without waiting for
    it (`_terms_first`, `wait` false: the ask lane is two wide and a terms read may take minutes, deep review 2,
    item 66), and a first recording of its listing page is asked
    for (`record.request`, reason `first`: the `record` item is the owner's own, first in the line but taken only in the
    grid hours, `record.wanted`; the terms' answer and the server's test (`read_probe.settle`) are taken when that item
    runs, `learn_first`).
    It uses none of the night's project slots, and a recording that fails does
    not count toward the browser's `learn_tries` setting: the site stays listed, and can be switched off and on again to
    try again. A site that has an adapter reader, a recipe, an open project or recording, that is to avoid, or that the
    app added itself, is left alone, and so is a second ask for a site being learned now. Answers `{learning, why}`:
    `why` is the word for what kept it from starting (`learning` false)."""
    from app.jobsearch.browser.recipes import record as recipe_record
    from app.sites import added, where
    from app.sites.models import Site

    site_id = uuid.UUID(args["site_id"])
    key = f"{owner}:{site_id}"
    if key in _learning:
        return {"learning": False, "why": "being learned"}
    _learning.add(key)
    try:
        async with db.read_session_factory()() as reader:
            why = await _learn_problem(reader, owner, site_id)
        if why == "adapter":  # code reads its job system: the night reads the site by an adapter skill made from it
            site = await session.get(Site, site_id)
            if site is not None:
                await where.adapter_skill(session, site)
        if why is not None:
            return {"learning": False, "why": why}
        if not await schedule_open(session, owner):
            # Nothing fetches the site now: only the request for its first recording is made, and the item waits for the
            # grid hours (`record.wanted`, `takeable.map_held`); `learn_first` reads its terms and tests it then.
            site = await session.get(Site, site_id)
            if site is None:
                return {"learning": False, "why": "gone"}
            await added.reload()
            await recipe_record.request(session, owner, site, "first")
            return {"learning": True, "why": None}
        await db.release(session)
        await _terms_first(owner, site_id, wait=False)  # posts the terms job and returns: the ask lane is not held
        site = await session.get(Site, site_id)  # the engine's turn: look again at the row it goes on to change
        why = await _learn_problem(session, owner, site_id)
        if why is not None or site is None:
            return {"learning": False, "why": why or "gone"}
        await added.reload()  # the overlay knows the site's host before its terms and its test (docs/PRD.md 29.11)
        await recipe_record.request(session, owner, site, "first")  # terms and test come with it (`learn_first`)
        return {"learning": True, "why": None}
    finally:
        _learning.discard(key)


register("site.probe", _site_probe)
register("site.learn", _site_learn)
register("site.regate", _site_regate)
register("employer.regate", _employer_regate)


async def _add_link(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`POST /roles`: the page asks for `role.add_link` with `{"url": <the text the owner pasted>}`. Puts the
    job through the gates with database work only (no page is read, and the page does not wait for this) and answers
    what `add_link.add` answers (`role` or `posting`, `already`, `said`, `stage`, ...). A text the app cannot use
    answers `{"refused": <the words>}`, which the page makes a 422 (the page has checked the text itself first, so this
    is only for a text that reads
    differently here)."""
    from app.jobsearch.browser import add_link, link_text  # the engine's own reader: the page never loads it

    try:
        return await add_link.add(session, owner, args["url"], args.get("posting"))
    except link_text.LinkError as refused:
        return {"refused": str(refused)}


register("role.add_link", _add_link)


# --- the asks of the role and employer routes -------------------------------------------------
# The page saves the owner's change and asks; the engine does the reading, the research or the settling that followed
# the save. Each imports its engine modules inside the function, so loading this file loads none of them. An ask that
# wakes someone commits first: a wake goes out only after the commit.


async def wake_for(role_id: uuid.UUID | str, done: dict[str, Any]) -> None:
    """Wake what the asked work left, as the routes did after their commit: the analyst when research was newly asked
    (`done["research"]`), the writer when a packet was asked (`done["packet"]`), and one pass of the dispatcher when a
    sourcing, a rank or new research is waiting."""
    research = done.get("research")
    fresh = bool(research and not research["already"])
    if fresh:
        await engine_calls.knock(str(role_id), reason=engine_calls.ANALYSIS_ASKED)
    if done.get("packet"):
        await engine_calls.knock(done["packet"], reason=engine_calls.PACKET_ASKED)
    if done.get("source") or done.get("rank") or fresh:
        await engine_calls.dispatch_now()


async def _role_research(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`role.research`, args `{role_id}`: the owner asked for the research of a role (`analysis.ask`: the role is put
    in the analyst's line through the process, which reads the network to begin). Commits, wakes the analyst when the
    ask was new, and answers `{asked: <what analysis.ask said>}`, or `{refused: {status, message}}` for a refusal (no
    such role 404), after which nothing is changed."""
    from app.errors import DomainError
    from app.jobsearch.research import analysis

    try:
        asked = await analysis.ask(session, owner, uuid.UUID(args["role_id"]))
    except DomainError as exc:
        await session.rollback()
        return {"refused": {"status": exc.status, "message": str(exc)}}
    await session.commit()
    if not asked["already"]:
        await engine_calls.knock(asked["role"], reason=engine_calls.ANALYSIS_ASKED)
    return {"asked": asked}


async def _role_settle(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`role.settle`, args `{role_id, cause}`: the page saved a change the role's score and gates read (a corrected
    class, `analysis.correct_class` with `defer_settle`). Settle the role again (`settle.roles`: the expectation, the
    score, the gates). Answers `{said}`, the line the gates wrote in its history, or None when they wrote none or the
    role is gone."""
    from app.jobsearch.models import Opportunity
    from app.jobsearch.research import settle

    role = await session.get(Opportunity, uuid.UUID(args["role_id"]))
    if role is None or role.owner != owner:
        return {"said": None}
    settled = await settle.roles(session, [role], cause=str(args["cause"]))
    return {"said": settled.gated.get(role.id)}


async def _role_regate(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`role.regate`, args `{role_id}`: the page moved a role back from Closed (`board.move_back` with `defer_reads`).
    Run the gates on it again (`regate.one_role`), so a gate that still stops it closes it at once, and commit.
    Answers `{said}`, the line the gates wrote in its history, or None when they wrote none or the role is gone or is
    no longer where the move put it."""
    from app.jobsearch.gating import regate
    from app.jobsearch.models import Opportunity
    from app.jobsearch.pipeline import board

    role = await session.get(Opportunity, uuid.UUID(args["role_id"]), populate_existing=True)
    if role is None or role.owner != owner:
        return {"said": None}
    said = await regate.one_role(session, owner, role, cause=board.MOVED_BACK_CAUSE)
    await session.commit()
    return {"said": said}


async def _role_read_first(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`role.read_first`, args `{role_id}`: the page saved a move to Ready to Launch that was held for the read
    (`board.move` with `defer_reads`: `Opportunity.ready_asked_at` is the mark). Put the role at the front of what it
    still lacks (`favorites.ask_reads`), commit, and wake what was asked. Answers `{done}` (the keys `ask_reads` gives),
    or `{done: None}` when the role is gone or the owner moved it elsewhere since (that withdraws the mark)."""
    from app.jobsearch.models import Opportunity
    from app.jobsearch.pipeline import favorites

    role = await session.get(Opportunity, uuid.UUID(args["role_id"]), populate_existing=True)
    if role is None or role.owner != owner or role.ready_asked_at is None:
        return {"done": None}
    done = await favorites.ask_reads(session, owner, role)
    await session.commit()
    await wake_for(role.id, done)
    return {"done": done}


async def _role_fast_track(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`role.fast_track`, args `{role_id}`: the page starred a role (`favorites.set_favorite` with
    `defer_fast_track`). Fast-track it (`favorites.fast_track`: its reads first, or its place in Ready to Launch and its
    packet), commit, and wake what was asked. Answers `{done}` (`moved`, `source`, `rank`, `research`, `packet`), or
    `{done: None}` when the role is gone or no longer starred."""
    from app.jobsearch.models import Opportunity
    from app.jobsearch.pipeline import favorites

    role = await session.get(Opportunity, uuid.UUID(args["role_id"]), populate_existing=True)
    if role is None or role.owner != owner or not favorites.is_favorite(role):
        return {"done": None}
    done = await favorites.fast_track(session, owner, role)
    await session.commit()
    await wake_for(role.id, done)
    return {"done": done}


async def _employer_refresh(session: AsyncSession, owner: str, args: dict[str, Any]) -> dict[str, Any]:
    """`employer.refresh`, args `{employer_ids, cause, keep_gated_out}`: the page merged two employer records or split
    roles out of one (`records.merge` and `split` with `defer_refresh`). Work the gates and scores of the roles at these
    records out again (`employer_research.after_a_change`, which runs in a savepoint and logs a failure rather than
    undo the merge or split). Answers `{refreshed: True}`."""
    from app.jobsearch.research import employer as employer_research

    await employer_research.after_a_change(
        session, owner, [uuid.UUID(i) for i in args["employer_ids"]], cause=str(args["cause"]),
        keep_gated_out=bool(args["keep_gated_out"]))
    return {"refreshed": True}


register("role.research", _role_research)
register("role.settle", _role_settle)
register("role.regate", _role_regate)
register("role.read_first", _role_read_first)
register("role.fast_track", _role_fast_track)
register("employer.refresh", _employer_refresh)
