"""One review by a stronger agent when a site project keeps failing the same way (docs/PRD.md 29; the owner, 2026-12-01:
"Rather than stopping ... designate an oversight path. Escalate to a stronger agent for a single call").

The rule, all of it here (the file `playbooks/sites/project.round.bpmn` routes on its answer, PR-12G):

- A *counted round* is a plan that ran and failed on its own work: a round whose checks only found the site down
  (`plan_check.site_was_down`) is no round, and neither counts nor breaks a streak; one revised before it ran is none
  either. A round whose checks all passed or were never run (`not_checked`) names no cause and breaks a streak.
- The *causes* of a round are the tags of its off-plan checks (`site_check`: constant sentences, so the same fault reads
  the same every round) and `UNTRIED` when an item of the plan never ran.
- After `SAME_CAUSE_ROUNDS` counted rounds in a row that share one cause, the round's Act is one session on the stronger
  model, with the project's whole history (`state` says `review`). A project gets at most one.
- Its fix gets `FIX_ROUNDS` rounds. If both fail too (each names a cause), the project rests (`state` says `rest`): it
  is ended in the round's own step and started fresh on a later calendar day (`autostart`). The owner's `learn_rounds`
  keeps its meaning across rests (`carried_rounds`).
- A review Act is taken only by the session the app claimed for it (`may_take`, `record_claim`), whose model the claim's
  reply names (`jobsearch/work/session_kinds.py`). The scout runner starts it on that model.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jsonsql
from app.planengine.budget import fit_rows
from app.sites import act_summary, autostart, plan_check
from app.sites.base import SITE_DOWN
from app.sites.models import (
    Plan,
    PlanItemAction,
    PlanTask,
    PlanTaskStatus,
    Project,
    ReviewReport,
)
from app.sites.records import report_for_version
from app.textutil import one_line

#: How many counted rounds in a row must share a cause for the review; how many rounds the review's fix gets.
SAME_CAUSE_ROUNDS = 3
FIX_ROUNDS = 2
#: The cause of a round in which an item of the plan never ran.
UNTRIED = "An item was never tried"
#: Why a rested project ended (its `finish_summary`): `autostart` starts the site fresh on a later day when it reads it.
RESTED_REASON = "The same problem came back after a stronger agent reviewed it, so the project rests and starts fresh."
#: The most characters of history the review is handed (the newest rounds whole, older ones left out).
HISTORY_BUDGET_CHARS = 24_000
HISTORY_ITEM_CHARS = 200
#: What the next project is told of the review it follows.
FRESH_WORDS_CHARS = 1_000
_JOIN = " + "
_REVIEWING = (PlanTaskStatus.todo, PlanTaskStatus.in_progress)


# --- the causes ------------------------------------------------------------------------------------------------------


async def round_causes(session: AsyncSession, project_id: uuid.UUID, plan: Plan) -> set[str]:
    """Why a plan's round failed: the tags of its done, off-plan checks (a cause is one or several tags joined by
    ` + `), without `SITE_DOWN` or a check that names none (an older row), and `UNTRIED` when an item never ran."""
    causes: set[str] = set()
    for task in await plan_check._plan_checks(session, project_id, plan.id):
        finding = (task.findings or [{}])[0] if task.status == PlanTaskStatus.done else {}
        cause = finding.get("cause") if finding.get("verdict") == "issue" else None
        if cause and cause != SITE_DOWN:
            causes.update(part for part in str(cause).split(_JOIN) if part)
    if await plan_check._untried_keys(session, plan):
        causes.add(UNTRIED)
    return causes


async def counted_rounds(session: AsyncSession, project: Project, upto_plan: Plan) -> list[Plan]:
    """The project's rounds up to `upto_plan`, oldest first, that count: plans that ran, less a round that failed only
    because the site was down (the same filter as `autostart.rounds_before`) and one revised before it ran (no done
    check and nothing untried)."""
    plans = (await session.scalars(
        select(Plan).where(
            Plan.project_id == project.id, Plan.status.in_(autostart.RAN), Plan.version <= upto_plan.version,
        ).order_by(Plan.version)
    )).all()
    counted: list[Plan] = []
    for plan in plans:
        if await plan_check.site_was_down(session, project.id, plan.id):
            continue
        ran = any(t.status == PlanTaskStatus.done for t in await plan_check._plan_checks(session, project.id, plan.id))
        if ran or await plan_check._untried_keys(session, plan):
            counted.append(plan)
    return counted


async def shared_causes(
    session: AsyncSession, project: Project, plan: Plan, rounds: int = SAME_CAUSE_ROUNDS,
) -> set[str]:
    """The causes the last `rounds` counted rounds up to `plan` all share: empty when there are fewer, or one names
    none (that round passed, was not checked or says no cause)."""
    last = (await counted_rounds(session, project, plan))[-rounds:]
    if len(last) < rounds:
        return set()
    sets = [await round_causes(session, project.id, p) for p in last]
    return set.intersection(*sets) if all(sets) else set()


# --- the review -----------------------------------------------------------------------------------------------------


async def review_act(session: AsyncSession, project: Project) -> PlanTask | None:
    """The project's review Act (the Act whose data says `oversight`), however it ended: a project has at most one."""
    return await session.scalar(
        select(PlanTask).where(
            PlanTask.project_id == project.id, PlanTask.action == PlanItemAction.act,
            jsonsql.has(PlanTask.data, "oversight"),
        ).order_by(PlanTask.created_at.desc()).limit(1)
    )


async def open_review(session: AsyncSession, project: Project, *statuses: PlanTaskStatus) -> PlanTask | None:
    """The review Act while it is still to do (todo, or held by its session)."""
    task = await review_act(session, project)
    return task if task is not None and task.status in (statuses or _REVIEWING) and not task.superseded else None


async def state(session: AsyncSession, project: Project, plan: Plan, report: ReviewReport) -> str:
    """What the round's report says about oversight: `review` (this round's Act goes to the stronger agent), `rest`
    (the review's fix failed twice: the project ends and starts fresh on a later day) or an empty string."""
    if report.verdict == "accepted":
        return ""
    review = await review_act(session, project)
    if review is None:
        return "review" if await shared_causes(session, project, plan) else ""
    counted = await counted_rounds(session, project, plan)
    after = [p for p in counted if p.version > review.plan_version]
    if len(after) != FIX_ROUNDS or after[-1].id != plan.id:
        return ""
    return "rest" if all([await round_causes(session, project.id, p) for p in after]) else ""


def may_take(task: PlanTask) -> bool:
    """Whether the caller may take `task`: anything but a review Act, which only the session the app claimed it for may
    take (the claim `record_claim` wrote on the task is the one the session was started with, `X-Claim`)."""
    from app.jobsearch.work import door

    review = (task.data or {}).get("oversight")
    if not isinstance(review, dict):
        return True
    claim = review.get("claim")
    return bool(claim) and door.caller.get().claim == claim


async def record_claim(session: AsyncSession, owner: str, claim) -> None:
    """A claim for a site session was made (`hand_outs.claim`): when the project it holds has its review Act waiting,
    the Act keeps the claim's id, over any earlier one (a new claim for a project can only be made once no live claim
    holds it). The session started with that id is the one that may take the review."""
    for raw in claim.items:
        try:
            project = await session.get(Project, uuid.UUID(str(raw)))
        except ValueError:
            continue
        if project is None or project.owner != owner:
            continue
        task = await open_review(session, project, PlanTaskStatus.todo)
        if task is not None:
            task.data = {**task.data, "oversight": {**task.data["oversight"], "claim": str(claim.id)}}
    await session.flush()


async def claimed_model(session: AsyncSession, claim_id: object, project_ids) -> str | None:
    """The model a claim's session is started on: the review's, when the claim is the one the review Act waits for."""
    for raw in project_ids:
        try:
            project = await session.get(Project, uuid.UUID(str(raw)))
        except ValueError:
            continue
        task = await open_review(session, project) if project is not None else None
        review = (task.data or {}).get("oversight") if task is not None else None
        if review and review.get("claim") == str(claim_id):
            return review.get("model")
    return None


# --- what the review is handed ------------------------------------------------------------------------------------


async def history(session: AsyncSession, project: Project) -> list[dict]:
    """The project's whole history for the review, one row for each counted round, newest first, held to
    `HISTORY_BUDGET_CHARS` (the newest rounds whole, older ones left out): the plan's summary, the round's report and
    findings, its causes, each item's key, status and outcome (the trial and full-read numbers live in their text), and
    what the round's Act said it learned and would do next."""
    from app.sites import loop  # the loop imports the round, which reads this module

    plan = await session.scalar(
        select(Plan).where(Plan.project_id == project.id, Plan.status.in_(autostart.RAN))
        .order_by(Plan.version.desc()).limit(1))
    if plan is None:
        return []
    rounds = list(reversed(await counted_rounds(session, project, plan)))

    async def row(round_plan: Plan) -> dict:
        report = await report_for_version(session, project.id, round_plan.version)
        act = await loop._loop_task(session, project.id, round_plan.id, PlanItemAction.act)
        said = act_summary.parts_of(act) or {}
        out = {
            "version": round_plan.version, "plan": one_line(round_plan.summary, 300),
            "report": one_line(report.summary, 300) if report is not None else "",
            "findings": one_line(report.findings_summary, 600) if report is not None else "",
            "causes": sorted(await round_causes(session, project.id, round_plan)),
            "items": [
                {"key": i["key"], "status": i["status"],
                 "outcome": one_line(f"{i['outcome']} {i['evidence']}", HISTORY_ITEM_CHARS)}
                for i in await loop.round_items(session, round_plan)
            ],
        }
        return {**out, **{k: said[k] for k in ("learned", "next") if said.get(k)}}

    rendered = [await row(p) for p in rounds]
    listed, _left_out = fit_rows(rendered, HISTORY_BUDGET_CHARS, lambda r: r)
    return listed


async def fresh_start_words(session: AsyncSession, project: Project) -> str:
    """What the next project on a site is told of the rested project's review: what the review learned and said to do
    next, in at most `FRESH_WORDS_CHARS` characters."""
    task = await review_act(session, project)
    said = act_summary.parts_of(task) or {}
    text = " ".join(said[k] for k in ("learned", "next") if said.get(k)) or one_line(task.evidence if task else "", 600)
    lead = "An earlier project on this site rested after a stronger review."
    return one_line(f"{lead} It said: {text}" if text else lead, FRESH_WORDS_CHARS)


async def rested_before(session: AsyncSession, project: Project) -> list[Project]:
    """The site's earlier projects that ended rested, newest first, in an unbroken run back to the last one that ended
    any other way."""
    earlier = (await session.scalars(
        select(Project).where(
            Project.owner == project.owner, Project.site_id == project.site_id, Project.id != project.id,
            Project.created_at <= project.created_at, Project.finished_at.is_not(None),
        ).order_by(Project.created_at.desc())
    )).all()
    run: list[Project] = []
    for other in earlier:
        if other.finish_summary != RESTED_REASON:
            break
        run.append(other)
    return run


async def carried_rounds(session: AsyncSession, project: Project) -> int:
    """The counted rounds of the site's earlier projects that rested, in an unbroken run: the owner's `learn_rounds`
    counts them beside the project's own, so a site that never becomes readable is given up after all, not rested and
    restarted for ever (`autostart.rounds_before`)."""
    total = 0
    for other in await rested_before(session, project):
        last = await session.scalar(
            select(Plan).where(Plan.project_id == other.id, Plan.status.in_(autostart.RAN))
            .order_by(Plan.version.desc()).limit(1))
        total += len(await counted_rounds(session, other, last)) if last is not None else 0
    return total
