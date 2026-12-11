"""Every role is in the log as a posting, and the text the app fetched is kept on it (docs/PRD.md 39.4, 39.7 and
39.9).

The log is the posting index (28.8). A role the app finds on a board is made from a posting it read there, and the
posting knows the role it became. Two kinds of role were not: a role the scout reports directly, and a role the owner's
tracker holds. Each gets a posting of its own here, its system `scout` or `import` (`ats.SCOUT`, `ats.IMPORT`), linked
to the role, so no role is outside the log and a re-run over the log reaches it as it reaches any role. A job the owner
adds by pasting its link gets one the same way, its system `owner` (`ats.OWNER`, `add_link.py`).

Such a posting is filed under a source of its own, not under the role's employer (`source_id`). What an employer's board
read lists is what the employer's postings are, and a read that no longer finds a posting closes it (`postings.store`):
a role's posting is not a board's, and no read of a board may close it, count it as the employer's hiring or offer it as
the employer's own listing of a role (`employer_posting._own_listings_of`).

A posting already in the log that is the role, in any writing of its company and title or by its link (`same_role`), is
the role's: it is linked to the role and no second posting is added (28.8). The tracker import adds one posting for
each role it makes, so importing the file again adds none; the migration that brought this in (0063) gave the roles that
were there before it theirs.

What the app fetched from a posting's page is kept as the posting's text where the posting has none
(`posting_text.take`), so the next reader is handed it and fetches nothing (39.7).

Services flush; the route, tool or process step commits.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, time

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import ats, posting_link
from app.jobsearch.measures.pay_place import WORK_MODES
from app.jobsearch.models import CleansedPosting, JobPosting, Opportunity
from app.jobsearch.postings import hold, raw_copies, same_role
from app.timeutil import owner_zone

#: The ways of working a posting holds as its `work_mode`: a role's `move_type` is one of them or some other word (an
#: older import kept the older plugin's tiers there), and only these go on the posting.
WAYS_OF_WORKING = tuple(mode for mode in WORK_MODES if mode != "unknown")


def source_id(owner: str, system: str) -> uuid.UUID:
    """What the postings of an owner's roles hold as `employer_id`, by the system they hold (`ats.SCOUT` or
    `ats.IMPORT`): a fixed id of the owner's, never an employer's or a site's. (Migration 0063 makes the same ids.)"""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"resumebot:{owner}:{system}")


def put_of(role: dict) -> hold.Put | None:
    """The text a role's own description gives its posting, to be put with the raw row and the copy (`hold.hold`): None
    for a role with none. The posting's `detail_at` is set with the posting (`posting_of`), so it is kept as it is."""
    text = (role.get("description") or "").strip()
    return hold.Put(text, hold.KEEP) if text else None


def posting_of(role: dict, system: str, now: datetime) -> JobPosting:
    """The posting of a role (`role` is its stored fields: id, owner, company, title, match_key, location, move_type,
    comp, posted, found, url, apply_url, and the description and when it was read, when it has them), linked to it.
    The posting's text is not set on it: the role's description is its raw row's and its copy's (`put_of`).
    Nothing was judged about it as a posting: the role is what was judged, so the posting is in the log as one the
    filter has already looked at (`filtered_at`), as the filter marks a posting that is a role the owner has.

    The dates are the role's own. A tracker role was first seen on the day the tracker says it was found, at the
    moment that day begins for the owner (their zone, not UTC: 00:00 UTC is the evening before in the Americas); a
    role the scout reported was first seen now."""
    found = role.get("found")
    seen = datetime.combine(found, time.min, owner_zone()).astimezone(UTC) if system == ats.IMPORT and found else now
    text = (role.get("description") or "").strip()
    read_at = (role.get("description_at") or now) if text else None
    link, way = role.get("url"), role.get("move_type")
    apply_link = role.get("apply_url")
    if system != ats.IMPORT:  # the owner's tracker links are the owner's words, kept as written
        link = posting_link.clean(link) or link
        apply_link = posting_link.clean(apply_link) or apply_link
    return JobPosting(
        owner=role["owner"], employer_id=source_id(role["owner"], system), ats=system, ext_id=str(role["id"]),
        match_key=role["match_key"], company=role["company"], title=role["title"][:500], location=role.get("location"),
        work_mode=way if way in WAYS_OF_WORKING else None, comp=role.get("comp"), posted=role.get("posted"), url=link,
        apply_url=apply_link, detail_at=read_at, first_seen=seen, last_seen=seen,
        links=[link] if link else [], opportunity_id=role["id"], filtered_at=now)


async def log_imported(session: AsyncSession, roles: Iterable[dict], now: datetime | None = None) -> int:
    """A posting for each role the tracker import just made (docs/PRD.md 39.9): its link, employer, title, place and
    dates, with the import as its source. The caller passes only the roles that were stored now, so importing the file
    again, which makes none, adds no second posting. Returns how many were added."""
    now = now or datetime.now(UTC)
    rows = list(roles)
    made = [posting_of(role, ats.IMPORT, now) for role in rows]
    session.add_all(made)
    await session.flush()
    for role, posting in zip(rows, made, strict=True):
        await hold.hold(session, posting, hold.reported(role, "import"), put=put_of(role), now=now)
    return len(made)


async def log_reported(session: AsyncSession, role: dict, now: datetime | None = None) -> JobPosting:
    """The log's posting for a role the scout reported directly, which no posting read from a board became (docs/PRD.md
    39.4). A posting the log already holds that is this role (the same company and title in any writing, or the same
    link) is the role's: it is linked to it when no other role has it, and no second posting is added. Otherwise the
    role gets a posting of its own, which says the scout reported it. Returns the role's posting."""
    now = now or datetime.now(UTC)
    owner, link = role["owner"], role.get("url")
    held = await same_role.same_posting(session, owner, role["company"], role["title"], role["match_key"])
    if held is None and link:
        held = await session.scalar(select(JobPosting).where(
            JobPosting.owner == owner, JobPosting.url == link).order_by(JobPosting.first_seen).limit(1))
    if held is not None:
        if held.opportunity_id is None:
            held.opportunity_id = role["id"]
            await session.flush()
        return held
    posting = posting_of(role, ats.SCOUT, now)
    session.add(posting)
    await session.flush()
    await hold.hold(session, posting, hold.reported(role, "scout"), put=put_of(role), now=now)
    return posting


async def of_role(session: AsyncSession, role: Opportunity) -> list[JobPosting]:
    """The postings that are this role (a job system's, the scout's, the tracker's), with their text."""
    return list((await session.scalars(select(JobPosting).where(
        JobPosting.owner == role.owner, JobPosting.opportunity_id == role.id))).all())


def text_across_layers(let_go_at: datetime | None, copy_text: str | None) -> str:
    """`working_text` from a posting's `text_let_go_at` and its current copy's text."""
    return (copy_text or "").strip() if let_go_at is None else ""


def working_text(posting: JobPosting, copy_text: str | None) -> str:
    """The text a posting holds, stripped: its current cleansed copy's (`copy_text`, the working layer, docs/PRD.md 58),
    and "" for a posting with no copy. A posting whose text was let go (`text_let_go_at`) holds none: its copy is the
    text the role said is not the posting's."""
    return text_across_layers(posting.text_let_go_at, copy_text)


async def copy_texts(session: AsyncSession, postings: Iterable[JobPosting]) -> dict[uuid.UUID, tuple[str, bool]]:
    """The text of the current copy of each of these postings that has one and whose text was not let go, by posting id,
    with whether the copy is the whole text a role may take as its own (`raw_copies.whole_copy`: not empty, not thin,
    not partial): a role made from a posting names it for its text (`Opportunity.text_posting_id`, docs/PRD.md 58)
    only when it is, and otherwise holds the text as its own description. One statement, reads only."""
    ids = [p.id for p in postings]
    if not ids:
        return {}
    rows = await session.execute(
        select(JobPosting.id, CleansedPosting.text_clean, raw_copies.whole_copy(CleansedPosting))
        .join(CleansedPosting, and_(CleansedPosting.id == JobPosting.current_cleansed_id,
                                    CleansedPosting.owner == JobPosting.owner))
        .where(db.among(JobPosting.id, ids), JobPosting.text_let_go_at.is_(None)))
    return {posting_id: (text, bool(whole)) for posting_id, text, whole in rows.all() if text}


_COPY = "_copy_text"


async def stash_copies(session: AsyncSession, postings: Iterable[JobPosting]) -> None:
    """Put each posting's current copy text on it, for a sync reader of many postings (`working_of`: the classifier's
    rating of a posting). One batch, reads only; a posting with no copy gets none and `working_of` answers "" for it."""
    rows = [p for p in postings if p.current_cleansed_id is not None]
    if not rows:
        return
    found = dict((await session.execute(select(CleansedPosting.id, CleansedPosting.text_clean).where(
        db.among(CleansedPosting.id, [p.current_cleansed_id for p in rows])))).all())
    for posting in rows:
        setattr(posting, _COPY, found.get(posting.current_cleansed_id) if posting.current_cleansed_id else None)


def working_of(posting: JobPosting) -> str:
    """The text of a posting from the copy `stash_copies` gave it (`working_text`)."""
    return working_text(posting, getattr(posting, _COPY, None))


#: The postings of roles read at once, with their copies (one statement, the ids bound a few at a time).
_AT_ONCE = 400


async def of_roles_texts(session: AsyncSession, owner: str, roles: Iterable[Opportunity], *, at_least: int | None = None
                         ) -> dict[uuid.UUID, list[tuple[JobPosting, str]]]:
    """The postings of these roles (the ones linked to each, and the one a role names for its text,
    `Opportunity.text_posting_id`), each with its working text (`working_text`), by role id. `at_least`: only postings
    whose current copy's text has that many bytes (a text under `cleansed.MIN_TEXT` characters has fewer bytes than
    that, which `octet_length` says without unpacking it). Reads only."""
    roles = list(roles)
    found: dict[uuid.UUID, list[tuple[JobPosting, str]]] = {r.id: [] for r in roles}
    by_posting = {r.text_posting_id: r.id for r in roles if r.text_posting_id is not None}
    for start in range(0, len(roles), _AT_ONCE):
        part = roles[start:start + _AT_ONCE]
        ids = [r.id for r in part]
        named = [r.text_posting_id for r in part if r.text_posting_id is not None]
        linked = JobPosting.opportunity_id.in_(ids)
        where = or_(linked, JobPosting.id.in_(named)) if named else linked
        query = (select(JobPosting, CleansedPosting.text_clean)
                 .outerjoin(CleansedPosting, and_(CleansedPosting.id == JobPosting.current_cleansed_id,
                                                  CleansedPosting.owner == JobPosting.owner))
                 .where(JobPosting.owner == owner, where))
        if at_least is not None:
            query = query.where(func.octet_length(CleansedPosting.text_clean) >= at_least)
        for posting, copy_text in (await session.execute(query)).all():
            pair = (posting, working_text(posting, copy_text))
            if posting.opportunity_id is not None and posting.opportunity_id in found:
                found[posting.opportunity_id].append(pair)
            if posting.id in by_posting and by_posting[posting.id] != posting.opportunity_id:
                found[by_posting[posting.id]].append(pair)
    return found


async def of_role_texts(session: AsyncSession, role: Opportunity) -> list[tuple[JobPosting, str]]:
    """`of_role`, each posting with its working text (`working_text`): the one read of a role's postings for a reader
    that asks what text they hold. Includes the posting the role names for its own text."""
    return (await of_roles_texts(session, role.owner, [role]))[role.id]
