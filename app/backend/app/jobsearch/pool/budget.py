"""The nightly dollar budget (the owner, 2026-10-19): what the app's own background sessions may cost in one
day, in dollars at API prices (the setting `Settings.nightly_budget`; none, no limit,
unless the owner sets one).

Each session reports what it cost (Claude Code's own `total_cost_usd`, with its token counts) on its `ended`
heartbeat; `record` keeps it, once by session id. A session the runner stopped (a run limit, a restart) reports the
tokens it had used so far, flagged `partial`, and they are priced at the owner's fallback prices. A session is
classed (`is_background`) by the moment it started (`note_start`), else by its end.

`hold` is asked before the pool hands out work of its own: it is held when the night's
spend, with a guess for the sessions still running, has reached what the clock allows, so the budget is spread
across the day's ticked hours (not burnt in the first one) and stops for good at the budget. A held pool still
hands out what the owner started (`session_kinds.ORDER`: the same path as outside the ticked hours), in the same
order, so the owner's priorities and the pull to the right are kept. Work the owner started is never counted
against the budget (`is_background`). Services flush; the route commits."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import roster
from app.jobsearch.models import AgentSpend
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import heartbeat
from app.jobsearch.work import hours as night
from app.jobsearch.work.session_kinds import of_runner
from app.timeutil import utc_now

#: The head start the pacing gives the day's first ticked minutes, so the first sessions are not held for a rounding.
HEAD_START = timedelta(minutes=30)
#: The rough API prices in dollars per million tokens (input, output) used only when a session's result gave no cost are
#: the owner's (the profile's Settings: `fallback_input_usd`, `fallback_output_usd`; Agent Settings).


def _day(s, now: datetime) -> tuple[datetime, timedelta, timedelta]:
    """The owner's calendar day `now` is in (a night is one calendar day, the owner, 2026-11-28): its start, the ticked
    time it holds (the grids of the missions that search, `hours.DAY`) and the part of that already gone. The
    times are elapsed time, so the day the clocks change holds what it holds."""
    day = night.day_of(now)
    start = night.day_start(day)
    return (start, timedelta(seconds=night.ticked_in_day(s, night.DAY, day)),
            timedelta(seconds=night.ticked_seconds(s, night.DAY, start, now)))


#: When each session started, by (owner, session id): the `started` word notes it, `record` classes the session by it
#: (found in the 2026-12-01 code review, pool-spend-03: a session that began in the last ticked hour and ended after it,
#: or began before the owner pressed Run now and ended inside it, was classed by its end). Kept in the process: a
#: restart forgets it, and the session is then classed by its end, as before. Only what is recent is kept.
_STARTED: dict[tuple[str, str], datetime] = {}
_STARTED_KEEP = timedelta(days=2)
_STARTED_MAX = 2000


def note_start(owner: str, session_id: str, now: datetime | None = None) -> None:
    """A session said it started: remember when, for `record`. Touches no database."""
    if not session_id:
        return
    now = now or utc_now()
    if len(_STARTED) >= _STARTED_MAX:
        for key in [k for k, at in _STARTED.items() if now - at > _STARTED_KEEP] or list(_STARTED)[:_STARTED_MAX // 2]:
            _STARTED.pop(key, None)
    _STARTED.setdefault((owner, session_id[:80]), now)


def started_at(owner: str, session_id: str) -> datetime | None:
    """When a session said it started, if this process heard it. Touches no database."""
    return _STARTED.get((owner, session_id[:80]))


def drop_start(owner: str, session_id: str) -> None:
    """Forget a session's start once its ended word has settled without being refused as busy."""
    _STARTED.pop((owner, session_id[:80]), None)


def forget_starts() -> None:
    """Empty the starts (the tests, between cases)."""
    _STARTED.clear()


def cost_of(body: dict, s) -> float:
    """What a session's `ended` heartbeat says it cost: the runner's `cost_usd` (Claude Code's `total_cost_usd`), else a
    guess from its token counts at the owner's fallback prices (`s`, the profile's Settings)."""
    cost = body.get("cost_usd")
    if isinstance(cost, (int, float)) and cost > 0:
        return float(cost)
    inp, out = (max(int(body.get(k) or 0), 0) for k in ("input_tokens", "output_tokens"))
    return (inp * s.fallback_input_usd + out * s.fallback_output_usd) / 1_000_000


async def is_background(session: AsyncSession, owner: str, kind: str | None, now: datetime) -> bool:
    """Whether a session was the app's own pull, counted against the budget: not the owner's asks (a posting to split, a
    check of their roles, Find Gaps), nothing started while their Run now, Wake up or Go stood, and nothing outside the
    ticked hours (the pool starts only what the owner started then). The maps the app queued itself go in the off hours
    too, and are part of the nightly workload budget (the owner, 2026-11-22)."""
    from app.jobsearch.pool import core as pool
    from app.jobsearch.writing import packets

    pooled = of_runner(kind or "")
    if pooled is None or pooled.group is None or await pool.owner_running(session, owner, pooled.group, now):
        return False
    if pooled.group == "writer" and await packets.owner_was_writing(session, owner, now):
        return False  # a packet the owner asked for himself: his, whatever else the writers do (2.58.2)
    settings = (await profile_store.current(session, owner)).settings
    return night.in_ticked(settings, night.DAY, now)


def lost(session_id: str, kind: str | None, spend: object, why: str, cost: float | None = None) -> None:
    """An ended word whose cost was not kept: one WARNING in the night log with the session, why and the cost it
    carried (the runner's own figure, or the one priced from its tokens when the caller has it), so a night's spend can
    be added up from the log. It only says; it keeps nothing and fixes nothing. Never raises."""
    try:
        got = spend if isinstance(spend, dict) else {}
        heartbeat.count("pool.cost_lost")
        figure = cost if cost is not None else got.get("cost_usd")
        heartbeat.say("session.cost_lost", warn=True, why=why, kind=kind or "unknown", sid=session_id[:80] or "-",
                      cost_usd=figure if isinstance(figure, int | float) and not isinstance(figure, bool) else None,
                      in_tokens=got.get("input_tokens"), out_tokens=got.get("output_tokens"))
    except Exception:
        return


async def record(session: AsyncSession, owner: str, session_id: str, kind: str | None, spend: object,
                 now: datetime | None = None) -> AgentSpend | None:
    """Keep what a finished session cost (the `spend` of its `ended` heartbeat). Nothing for a session that reported no
    cost or tokens, or one already kept. The caller commits. A word that carried a cost and could not be kept is said
    (`lost`)."""
    if not isinstance(spend, dict) or not session_id:
        lost(session_id or "", kind, spend, "no_session" if isinstance(spend, dict) else "not_a_record")
        return None
    now = now or utc_now()
    started = _STARTED.get((owner, session_id[:80]))  # classed by the session's start, else by its end
    body = {k: spend.get(k) for k in ("cost_usd", "input_tokens", "output_tokens")}
    cost = cost_of(body, (await profile_store.current(session, owner)).settings)
    if cost <= 0:
        if any(isinstance(v := body[k], int | float) and v > 0 for k in ("cost_usd", "input_tokens", "output_tokens")):
            lost(session_id, kind, spend, "unpriced", cost)
        return None
    if await session.scalar(select(AgentSpend.id).where(
            AgentSpend.owner == owner, AgentSpend.session_id == session_id).limit(1)) is not None:
        return None
    row = AgentSpend(owner=owner, session_id=session_id[:80], kind=kind, cost_usd=cost,
                     input_tokens=max(int(body["input_tokens"] or 0), 0),
                     output_tokens=max(int(body["output_tokens"] or 0), 0),
                     background=await is_background(session, owner, kind, started or now), at=now)
    session.add(row)
    await session.flush()
    # The start stays: a word refused as busy later in the call rolls this row back and is sent again, and the retry
    # is classed by the start too. The caller forgets it once the word has settled (`drop_start`).
    from app.jobsearch.browser.recipes import record as recipe_record  # it reads the pool, which reads this

    await recipe_record.add_spend(session, owner, session_id, cost)
    return row


async def spent_since(session: AsyncSession, owner: str, since: datetime) -> tuple[float, int]:
    """What background sessions cost since `since`, and how many."""
    total, n = (await session.execute(
        select(func.coalesce(func.sum(AgentSpend.cost_usd), 0.0), func.count(AgentSpend.id)).where(
            AgentSpend.owner == owner, AgentSpend.background.is_(True), AgentSpend.at >= since))).one()
    return float(total), int(n)


@dataclass
class State:
    budget: float | None  # None: no limit
    spent: float
    running: float  # a guess for the sessions still working
    allowed: float | None  # what the clock allows to be spent by now
    sessions: int

    @property
    def total(self) -> float:
        return self.spent + self.running

    @property
    def reached(self) -> bool:
        return self.budget is not None and self.total >= self.budget

    @property
    def held(self) -> bool:
        return self.allowed is not None and self.total >= self.allowed


async def budget_of(session: AsyncSession, owner: str) -> float | None:
    budget = (await profile_store.current(session, owner)).settings.nightly_budget
    return None if budget is None else float(budget)


async def _background_working(session: AsyncSession, owner: str, s, now: datetime) -> int:
    """How many working runners are at the pull's own work, the sessions the average of `spent / n` is of: not the
    owner's (a kind they started lately, `is_background`), and none at all outside the ticked hours."""
    from app.jobsearch.pool import core as pool

    if not night.in_ticked(s, night.DAY, now):
        return 0
    owners = await pool.owners_running(session, owner, now)
    stuck = roster.clocks_of(s).stuck
    count = 0
    for r in await roster.runner_rows(session, owner):
        pooled = of_runner(r.kind or "")
        if (r.state == "working" and now - r.seen_at <= stuck and pooled is not None and pooled.group is not None
                and pooled.group not in owners):
            count += 1
    return count


async def state(session: AsyncSession, owner: str, now: datetime | None = None) -> State:
    now = now or utc_now()
    s = (await profile_store.current(session, owner)).settings
    start, span, gone = _day(s, now)
    spent, n = await spent_since(session, owner, start)
    working = await _background_working(session, owner, s, now)
    running = working * (spent / n) if n else 0.0
    share = min(1.0, max((gone + HEAD_START) / span, 0.0)) if span > timedelta(0) else 1.0
    budget = None if s.nightly_budget is None else float(s.nightly_budget)
    allowed = None if budget is None else budget * share
    return State(budget=budget, spent=spent, running=running, allowed=allowed, sessions=n)


#: What the pool's hold last was for each owner (`reached`, `pacing`, or None), so the night log says a change and not
#: every ask.
_held: dict[str, str | None] = {}


def _say_hold(owner: str, st: State, cause: str | None) -> None:
    """One night line when the hold changes (`pool.hold`, `pool.hold_lifted`), with the figures; each ask is counted."""
    heartbeat.count(f"pool.hold.{cause or 'none'}")
    before = _held.get(owner)
    if cause == before:
        return
    _held[owner] = cause
    if cause is None:
        if before is not None:
            heartbeat.say("pool.hold_lifted", was=before, spent_usd=round(st.total, 2))
        return
    heartbeat.say("pool.hold", cause=cause, spent_usd=round(st.total, 2), budget_usd=st.budget,
                  allowed_usd=None if st.allowed is None else round(st.allowed, 2), sessions=st.sessions)


async def hold(session: AsyncSession, owner: str, now: datetime | None = None) -> str | None:
    """Why the pool starts no work of its own now, or None: the night's budget is reached, or spread across the window
    so far and the clock allows no more yet. A change of the answer is said in the night log (`pool.hold`)."""
    st = await state(session, owner, now)
    if st.budget is None:
        if _held.get(owner):
            _say_hold(owner, st, None)
        return None
    if st.reached or st.held:
        from app.jobsearch.figures import sessions as figure  # a late import: the figures read the pool

        figure.note_hold("budget", now)
    if st.reached:
        _say_hold(owner, st, "reached")
        return f"the nightly budget of ${st.budget:,.0f} is reached"
    if st.held:
        _say_hold(owner, st, "pacing")
        return f"pacing the nightly budget: ${st.total:,.2f} of ${st.budget:,.0f} is spent for this hour of the night"
    _say_hold(owner, st, None)
    return None


def line(st: State, left: dict[str, str] | None = None) -> str:
    """The night's spend in one line, for the health line at the end of the window: the spend, and what was left
    undone."""
    if st.budget is None:
        words = f"Spent ${st.spent:,.2f} in the night"
    else:
        words = f"Spent ${st.spent:,.2f} of the ${st.budget:,.0f} nightly budget"
    if st.reached:
        words += " (reached: no more background sessions were started)"
    undone = [f"{k.replace('_', ' ')} {v.split(': ', 1)[-1].rstrip('.')}" for k, v in (left or {}).items()
              if not v.endswith("none left.")]
    return words + (". Left undone: " + "; ".join(undone) + "." if undone else ". Nothing was left undone.")
