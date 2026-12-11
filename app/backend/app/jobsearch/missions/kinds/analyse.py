"""Analyse the finds: the analyst's night (docs/PRD.md 23.3, 39.17). The roles never researched, the ones the
owner moved by hand first and then the best ranked (`analysis.picks`, the deck's order), are put in front of the analyst
one after another, up to the mission's roles a night (-1: all). There is no research bar: a role before Ready has
passed the gates.

The run follows its roles and ends when every one has been researched (or has failed), or is stopped at the finish time
or by Claude's usage limit, which gives back the roles no session began. A catch-up after a tracker import is in this
mission's history too (`catch_up.py`), but it is not the night's own run: its own process says how far it is."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import limits, process, stages
from app.jobsearch.missions import catch_up, record
from app.jobsearch.missions.kinds.base import Batch, Seed, Start, by_words, finish, is_limit, limit
from app.jobsearch.missions.record import ANALYSE, SCOUT
from app.jobsearch.models import Mission, MissionRun, Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.research import analysis, line
from app.jobsearch.work import day_tally, hours
from app.jobsearch.work.session_kinds import RESEARCHER
from app.timeutil import utc_now

#: The day's tally set of the hours Analyse the finds worked without a mission run (`missions/measures.py` counts them
#: as ran hours, as it does Research employers' `ran:research_employers`): a role the pool hands to a session.
RAN_ANALYSE = f"ran:{ANALYSE}"


def tally_hour(now: datetime | None = None) -> None:
    """Mark the hour cell of `now` as an hour Analyse the finds worked. In memory only, never raises, no database."""
    now = now or utc_now()
    day_tally.member(hours.day_of(now), RAN_ANALYSE, hours.cell_start(now).isoformat())


async def release(session: AsyncSession, entry: MissionRun, why: str) -> None:
    """Send the night's roles that no session began back to the research queue (picked again next night). A role the
    owner asked research of in the meantime (`analysis.ask`) is theirs, not the night's: it stays."""
    for rid in (entry.started or {}).get("roles", []):
        role = await session.get(Opportunity, uuid.UUID(rid))
        if role is not None and role.analysis_state == line.WAITING:
            await line.leave(session, role, line.SWEEP, why=why)  # the owner's ask stays in line


#: Why a held challenger is held, in one line's words (`pipeline.Why`; the card's longer ones: `row.CHALLENGE_WORDS`).
HELD_WORDS = {
    "board_stopped": "its job board is stopped",
    "employer_gap": "its employer has two applications within the gap",
    "waiting_for_fact": "waiting for a fact it needs",
    "waiting_for_ranking": "waiting for the other roles to be ranked", "given_up": "its posting could not be found",
    "no_item": "waiting to be given its work",
}


async def held_words(session: AsyncSession, owner: str) -> str:
    """The night's challengers that were held and why, in one line (the diagnosis's F7): "Held 3 challengers: 2 waiting
    for the ranking, 1 its employer has two applications within the gap." A challenger is an unread First Impression
    role above the bar (docs/PRD.md 24.15b) that holds the text of its posting (24.24: a role with none has no number
    and is no challenger); it is held when the deck can do nothing with it now (`pipeline.HELD`)."""
    from app.jobsearch.browser import takeable  # the browser's queue reads the deck too
    from app.jobsearch.pipeline import deck

    size = (await profile_store.current(session, owner)).settings.second_impression_size
    ledger = await deck.ledger_of_stored(session, owner, await takeable.challengers(session, owner, size))
    why: dict[str, int] = {}
    for c in ledger.values():
        if c.code in deck.HELD:
            why[c.code.value] = why.get(c.code.value, 0) + 1
    if not why:
        return "No challenger was held."
    total = sum(why.values())
    return (f"Held {total} challenger{'' if total == 1 else 's'}: "
            + ", ".join(f"{n} {HELD_WORDS[k]}" for k, n in sorted(why.items(), key=lambda kv: (-kv[1], kv[0]))) + ".")


class AnalyseFinds(Batch):
    key = ANALYSE
    name = "Analyse the finds"
    activity = "analysing"
    needs_claude = True
    agent = "analyst"
    group = RESEARCHER
    defaults = {"target": limits.NO_LIMIT, "finish_by": None}

    def first(self, last_search: datetime | None) -> Seed:
        # Paused everywhere at first: each research is a session on the owner's Claude subscription, so the owner turns
        # it on when they want the queue worked (a change from docs/PRD.md 23.11).
        return Seed(playbook=process.ANALYSE, schedule={"kind": "after", "mission": SCOUT},
                    settings=dict(self.defaults), state="paused")

    def check(self, values: dict) -> dict:
        return {"target": limit(values, "target", 1, 1000, "roles to research"), "finish_by": finish(values)}

    def done_when(self, settings: dict) -> str | None:
        target = settings.get("target")
        return f"{f'{target} roles researched' if is_limit(target) else 'every role on deck researched'}" \
               f"{by_words(settings)}"

    async def start(self, session: AsyncSession, owner: str, mission: Mission, by: str) -> Start:
        """The roles never researched, the ones the owner moved by hand first and then the best ranked
        (`analysis.picks`, the deck's order), put in front of the analyst one after another."""
        target = int(mission.settings.get("target") or self.defaults["target"])
        roles = await analysis.picks(session, owner, None if limits.unlimited(target) else target)
        if not roles:
            return Start("done", "Nothing is waiting for research.", {})
        for role in roles:
            await analysis.start(session, owner, role)
        names = ", ".join(f"{r.title} at {r.company}" for r in roles)
        return Start("running", f"Sent {len(roles)} role{'s' if len(roles) != 1 else ''} to the analyst: {names}.", {
            "roles": [str(r.id) for r in roles],
            "instances": [str(r.analysis_instance_id) for r in roles if r.analysis_instance_id],
            "knock": [str(roles[0].id)], "reason": "analysis_asked", "target": target, "done": 0})

    async def settle(self, session: AsyncSession, entry: MissionRun) -> None:
        """A catch-up in this mission's history says how far it is by its own process; the night's own run is over when
        every role it sent has been researched (or has failed)."""
        if catch_up.is_catch_up(entry):
            await catch_up.refresh(session, entry)
            return
        started = dict(entry.started or {})
        if not started.get("roles"):
            return
        rows = (await session.scalars(select(Opportunity).where(
            Opportunity.id.in_([uuid.UUID(i) for i in started["roles"]])))).all()
        finished = [r for r in rows if r.analysis_state != "waiting"]
        entry.started = {**started, "done": len(finished)}
        if len(finished) < len(rows):
            return
        counts: dict[str, int] = {}
        for r in rows:
            word = ("failed" if r.analysis_state == "failed" else "waiting for the posting's text"
                    if r.analysis_state == analysis.NO_TEXT else stages.LABELS.get(r.status, r.status))
            counts[word] = counts.get(word, 0) + 1
        record.end(entry, "failed" if rows and all(r.analysis_state == "failed" for r in rows) else "done",
                   "Researched: " + ", ".join(f"{n} {word}" for word, n in sorted(counts.items())) + ". "
                   + await held_words(session, entry.owner),
                   record.stop_for(started, len(rows)),
                   at=max((r.analysed_at for r in rows if r.analysed_at is not None), default=None))

    async def release(self, session: AsyncSession, entry: MissionRun, why: str) -> None:
        await release(session, entry, why)


KIND = AnalyseFinds()
