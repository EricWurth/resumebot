"""What could be done for the roles in Followup needed, counted and never changed (the owner, 2026-12-03: "yes to the
count"; docs/PRD.md 32.6, the proposal's question 5). The owner door's `followup.count` answers with it.

For the roles in Followup needed now it counts: all of them; those still worth chasing (`chase.wanted`, the freshness
margin the chase keeps); those that would be over the freshness limit before their turn (`chase.unreachable`, the
queue's own predicate asked of the chaseable roles in the order the queue hands them out: none where a group has
settled nothing in the last days, since nothing is guessed); those that share a posting with another role
(`duplicate_groups`: the same employer and the same posting address); those whose employer's job system is not known;
the split by origin; the roles the title screen and the place screen would close (their own dry runs); and, of the roles
a `source` item settled as the board's own listing (`easy_apply`), how many still stand in Followup needed and how many
of those hold a whole text. Each count comes with up to `SHOWN` role ids, never a title, employer or link.

It reads on the session it is given and nothing else: no write, no turn, no network. Nothing here commits."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, undefer

from app.jobsearch import address, stages
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser import takeable
from app.jobsearch.fetch import groups
from app.jobsearch.models import OWN_ORIGINS, BrowserItem, Employer, Opportunity
from app.jobsearch.postings import chase, whole
from app.jobsearch.postings import text as role_text
from app.jobsearch.work import hours as night

#: How many role ids each count shows.
SHOWN = 5


def _keys(role: Any) -> set[str]:
    """The posting addresses a role holds, each as `reader.canonical` keys it (its apply, source, own and board links):
    the same posting however its address is dressed (tracking, a trailing slash, `www.`). A bare site address (no
    path, no query) and a board root or careers home page with a path name no posting and give no key (deep review 2,
    item 54; the 3.2.1 hunt, B8: roles sharing a root are no twins)."""
    found: set[str] = set()
    for link in (role.apply_url, role.source_url, role.url, role.board_url):
        if not (link or "").strip():
            continue
        try:
            key = br.canonical(link)[0]
        except br.BrowserError:  # not a web address: it names no posting
            continue
        if address.is_single_posting(link):  # a site's or board's root names no one posting
            found.add(key)
    return found


def duplicate_groups(roles: Iterable[Any]) -> list[list[uuid.UUID]]:
    """The roles that share a posting: of one employer (its record, else the company's name, folded) and holding the
    same posting address (`_keys`, any of their links). Roles linked by a chain of shared addresses are one group.
    Only groups of two or more come back, each in the order its roles were given, groups in the order of their first
    role. Pure: it reads the roles' own columns (`id`, `employer_id`, `company` and the four links)."""
    roles = list(roles)
    parent = list(range(len(roles)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[tuple[str, str], int] = {}
    for i, role in enumerate(roles):
        who = str(role.employer_id) if role.employer_id else (role.company or "").strip().lower()
        for key in _keys(role):
            at = seen.setdefault((who, key), i)
            if at != i:
                parent[find(i)] = find(at)
    groups: dict[int, list[uuid.UUID]] = defaultdict(list)
    for i, role in enumerate(roles):
        groups[find(i)].append(role.id)
    return [ids for ids in groups.values() if len(ids) > 1]


def _shown(ids: Sequence[uuid.UUID]) -> list[str]:
    return [str(i) for i in ids[:SHOWN]]


def _part(ids: Sequence[uuid.UUID]) -> dict[str, Any]:
    return {"roles": len(ids), "ids": _shown(ids)}


async def _aging(session: AsyncSession, owner: str, chaseable: Sequence[Opportunity],
                 now: datetime) -> list[uuid.UUID]:
    """Of the chaseable roles, those `chase.unreachable` leaves unchased: each as the queue would make its source item
    (the board link else its own, the backlog's priority, the role's date), in its read group's order."""
    rows = [(r, SimpleNamespace(id=r.id, role_id=r.id, kind=browser_pace.SOURCE, priority=browser_pace.BACKLOG,
                                order_at=br._order_at(r), created_at=r.created_at))
            for r in chaseable if r.origin not in OWN_ORIGINS and br.host_of(
                (r.board_url or "").strip() or (r.url or "").strip())]
    matches = await takeable.matches_of(session, owner, [row for _, row in rows])
    night_key = night.day_of(now).isoformat()
    entries = []
    for role, row in rows:
        link = (role.board_url or "").strip() or (role.url or "").strip()
        entries.append((role.id, groups.group_of_host(br.domain(link)),
                        takeable._order(row, night_key, None, matches.get(role.id))))
    return sorted(await chase.unreachable(session, owner, entries, now), key=str)


async def count(session: AsyncSession, owner: str) -> dict[str, Any]:
    """The counts of the module's top (see there), for `owner`'s roles in Followup needed."""
    from app.jobsearch.gating import followup_places, followup_titles  # engine-side: loaded when called

    roles = list((await session.scalars(
        select(Opportunity).where(Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED)
        .order_by(Opportunity.created_at, Opportunity.id).options(defer(Opportunity.description)))).all())
    ids = [r.id for r in roles]
    chasing = await chase.wanted(session, owner, base=Opportunity.status == stages.FOLLOWUP_NEEDED)
    chaseable = [r.id for r in chasing]
    aging = await _aging(session, owner, chasing, datetime.now(UTC))
    in_a_group = [i for group in duplicate_groups(roles) for i in group]
    known = {e_id: ats for e_id, ats in (await session.execute(
        select(Employer.id, Employer.ats).where(Employer.owner == owner))).all()}
    no_system = [r.id for r in roles if r.employer_id is None or known.get(r.employer_id) is None]
    origins = Counter(r.origin for r in roles)
    titles = await followup_titles.run(session, owner, dry_run=True)
    places = await followup_places.run(session, owner, dry_run=True)

    settled = (await session.scalars(
        select(BrowserItem.role_id).where(BrowserItem.owner == owner, BrowserItem.kind == "source",
                                          BrowserItem.last_result == browser_pace.EASY_APPLY,
                                          BrowserItem.role_id.is_not(None)).distinct())).all()
    settled_ids = set(settled)
    still = [r for r in roles if r.id in settled_ids]
    held = await role_text.role_texts(session, (await session.scalars(
        select(Opportunity).where(Opportunity.id.in_([r.id for r in still])).options(undefer(Opportunity.description))
    )).all()) if still else {}
    whole_text = [r.id for r in still
                  if (held.get(r.id) or "").strip() and whole.refusal(held[r.id], "the text") is None]

    return {
        "writes": "nothing",
        "total": len(ids),
        "still_chaseable": _part(chaseable),
        "will_age_out_before_reached": _part(aging),
        "share_a_posting": {**_part(in_a_group), "groups": len(duplicate_groups(roles))},
        "employer_without_known_job_system": _part(no_system),
        "by_origin": dict(sorted(origins.items())),
        "title_screen_would_close": {"roles": titles["would_close"],
                                     "ids": [r["role"] for r in titles["sample_closed"]][:SHOWN]},
        "place_screen_would_close": {"roles": places["would_close"],
                                     "ids": [r["role"] for r in places["sample_closed"]][:SHOWN]},
        "easy_apply_settled_still_followup": {**_part([r.id for r in still]), "with_whole_text": len(whole_text),
                                              "whole_text_ids": _shown(whole_text)},
    }
