"""boards.reads (docs/PRD.md 28.17, 50.5; the owner, 2026-12-09: "Yeah, add tools to measure this."): what the record of
every board read (`js_board_reads`) says. A read-only action with no screen and no setting: the recent reads, for each
day and job system how the order the boards were read in lined up with how long each had gone unread (the rule of
2.53.0: boards unread longer are more likely to be read first), and the biggest reads by seconds.

The same figures answer the morning verdict's check `boards unread longest went first` (`night_verdict.py`)."""

import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.models import BoardRead, Employer
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.work import hours
from app.timeutil import iso_or_none

#: The day is judged only when the job systems together read at least this many boards.
MIN_POOLED = 12
#: One-sided 5% bound of the z of a rank correlation (z = r * sqrt(n - 1)): above it, the order is against the rule.
Z_AGAINST = 1.645
#: Rows a read gives of its lists.
MOST_RECENT = 60
BIGGEST = 10
DEFAULT_DAYS = 7


def _ranks(values: list[float]) -> list[float]:
    """The rank of each value, from 1, a tie sharing the mean of its places."""
    order = sorted(range(len(values)), key=lambda n: values[n])
    out = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        for n in order[start:end + 1]:
            out[n] = (start + end) / 2 + 1
        start = end + 1
    return out


def rank_correlation(days_unread: list[float], position: Sequence[float]) -> float | None:
    """Spearman's rank correlation of days unread and the place in the order: negative when the boards unread longer
    were read earlier. None for fewer than two boards or when either side has one value only."""
    if len(days_unread) < 2 or len(set(days_unread)) < 2 or len(set(position)) < 2:
        return None
    a, b = _ranks(days_unread), _ranks([float(p) for p in position])
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    top = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    bottom = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return top / bottom if bottom else None


def longest_first_share(days_unread: list[float], position: list[int]) -> float | None:
    """Of every pair of boards with different days unread, the share where the longer-unread board came first. None
    when no two boards differ."""
    pairs = ahead = 0
    for i, di in enumerate(days_unread):
        for j, dj in enumerate(days_unread):
            if di > dj:
                pairs += 1
                ahead += position[i] < position[j]
    return ahead / pairs if pairs else None


def orderings(rows: list[BoardRead]) -> list[dict[str, Any]]:
    """For each day and job system, how the order lined up with the days unread, one entry each, the oldest day first.
    A board counts once a day, by its first read of the day (a later block's read finds the day's order drawn anew over
    the boards left, and its days unread already nothing). A board never read before has days unread of infinity."""
    first: dict[tuple, BoardRead] = {}
    for r in sorted(rows, key=lambda r: r.started_at):
        first.setdefault((r.owner_day, r.job_system, r.employer_id), r)
    grouped: dict[tuple, list[BoardRead]] = defaultdict(list)
    for (day, system, _), r in first.items():
        grouped[(day, system)].append(r)
    out: list[dict[str, Any]] = []
    for (day, system), reads in sorted(grouped.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        days = [math.inf if r.days_unread is None else r.days_unread for r in reads]
        place = [r.position for r in reads]
        corr, share = rank_correlation(days, place), longest_first_share(days, place)
        out.append({"day": day.isoformat(), "job_system": system, "boards": len(reads),
                    "never_read": sum(r.days_unread is None for r in reads),
                    "rank_correlation": None if corr is None else round(corr, 3),
                    "longest_unread_half_first_share": None if share is None else round(share, 3)})
    return out


def judge_order(systems: list[tuple[str, list[float], list[int]]]) -> tuple[bool, dict[str, Any]]:
    """Whether the day's order shows the boards unread longer were not read last, judged over every job system pooled:
    each board's place among its system's boards and its days unread among its system's, as fractions, one correlation
    over them all. Fails only when that correlation is positive with one-sided
    significance (`Z_AGAINST`, 5%): a weighted
    random draw (weight 1 + days) put the longest unread first on average but is random, so on a few boards it fails
    a zero-or-more rule by chance on a quarter of correct nights; a reversed order fails this one. Under `MIN_POOLED`
    boards there is too little to judge, and the answer is yes, said so."""
    x: list[float] = []
    y: list[float] = []
    for _, days, place in systems:
        if len(days) < 2:
            continue
        n = len(days)
        x += [(r - 0.5) / n for r in _ranks(days)]
        y += [(r - 0.5) / n for r in _ranks([float(p) for p in place])]
    n = len(x)
    evidence: dict[str, Any] = {"rule": f"all job systems together, once {MIN_POOLED} or more boards were read: days "
                                        "unread against read place (both as a share of the job system's boards); "
                                        "no for a positive correlation with one-sided significance of 5%",
                                "boards_judged": n}
    corr = rank_correlation(x, y) if n >= MIN_POOLED else None
    if n < MIN_POOLED or corr is None:
        evidence["note"] = (f"too few boards to judge ({n} of the {MIN_POOLED} needed)" if n < MIN_POOLED
                            else "too few boards to judge (their days unread, or their places, did not differ)")
        return True, evidence
    z = corr * math.sqrt(n - 1)
    evidence.update(rank_correlation=round(corr, 3), z=round(z, 2))
    return z <= Z_AGAINST, evidence


async def order_check(session: AsyncSession, owner: str, day) -> tuple[bool, Any]:
    """The verdict's check (`boards unread longest went first`, `judge_order`): no only when the day's boards, pooled
    over
    its job systems, were read in an order that put the longer unread later, with enough evidence. A day with too few
    boards to judge is yes and says so."""
    rows = list((await session.scalars(select(BoardRead).where(
        BoardRead.owner == owner, BoardRead.owner_day == day))).all())
    first: dict[tuple, BoardRead] = {}
    for r in sorted(rows, key=lambda r: r.started_at):
        first.setdefault((r.job_system, r.employer_id), r)
    by_system: dict[str, list[BoardRead]] = defaultdict(list)
    for (system, _), r in first.items():
        by_system[system].append(r)
    ok, evidence = judge_order([(s, [math.inf if r.days_unread is None else r.days_unread for r in rs],
                                 [r.position for r in rs]) for s, rs in by_system.items()])
    evidence["boards_recorded"] = len(rows)
    return ok, evidence


class BoardReadsArgs(Args):
    days: int = DEFAULT_DAYS
    employer: str | None = None


def _row(r: BoardRead, name: str | None) -> dict[str, Any]:
    return {"employer": name, "employer_id": str(r.employer_id), "job_system": r.job_system,
            "day": r.owner_day.isoformat(), "started_at": iso_or_none(r.started_at),
            "ended_at": iso_or_none(r.ended_at),
            "result": r.result, "listed": r.listed, "new": r.new, "closed": r.closed,
            "new_share": round(r.new / r.listed, 3) if r.listed else None,
            "read_s": r.read_s, "turn_wait_s": r.turn_wait_s, "days_unread": r.days_unread, "position": r.position}


@register("boards.reads", "What the record of board reads says (3.0.0): the recent reads (each board's job system, "
          "day, result, listed, new and closed, seconds read and waited, days unread when the day's order was drawn "
          "and its place in the order), for each day and job system the rank correlation of days unread and read "
          "place (negative: boards unread longer were read first) and the share of board pairs where the longer-unread "
          "one came first, and the biggest reads by seconds with their new share of listed. days is how many owner "
          "days back (default 7); employer (an id or a name) narrows the reads and the biggest, not the orderings. "
          "Reads only.", BoardReadsArgs)
async def boards_reads(ctx: Ctx, args: BoardReadsArgs) -> Outcome:
    s, owner = ctx.session, ctx.owner
    since = hours.day_of() - timedelta(days=max(args.days, 1) - 1)
    rows = list((await s.scalars(select(BoardRead).where(
        BoardRead.owner == owner, BoardRead.owner_day >= since))).all())
    names = {i: n for i, n in (await s.execute(select(Employer.id, Employer.name).where(
        Employer.owner == owner, Employer.id.in_({r.employer_id for r in rows})))).all()} if rows else {}
    shown = rows
    if args.employer:
        try:
            wanted = {uuid.UUID(args.employer)}
        except ValueError:
            wanted = {i for i, n in names.items() if n.casefold() == args.employer.casefold()}
        shown = [r for r in rows if r.employer_id in wanted]
    recent = sorted(shown, key=lambda r: r.ended_at, reverse=True)
    biggest = sorted((r for r in shown if r.read_s is not None), key=lambda r: r.read_s or 0.0, reverse=True)
    return Outcome({
        "from_day": since.isoformat(), "days": args.days, "boards_recorded": len(rows),
        "reads": [_row(r, names.get(r.employer_id)) for r in recent[:MOST_RECENT]],
        "orderings": orderings(rows),
        "biggest": [_row(r, names.get(r.employer_id)) for r in biggest[:BIGGEST]],
        "rule": "a board counts once a day, by its first read; days_unread is null for a board never read before"})
