"""A role the app's code could not get the original posting of is closed as noise (the owner, 2026-11-13: "yes,
code-only for followup needed. If we can't get it by code, we close it as noise").

A role in Followup needed is the backlog: it has no text, so nothing ranks it. Its `source` item is the app's code's
alone (`BrowserItem.code_only`, `browser/queue.py`: no Claude session is handed it). When the code tried it and could
not get the posting (no address, an address the app refuses, a page it cannot read, not a whole posting, a sign-in
wall) and the item has used its tries, the role is closed here: Gone Quiet with the reason `noise`, a history line that
says why, and the role kept with that reason on the Pipeline like any closed role (every role is kept, with a reason).

Never closed: a role the owner starred, asked to read first or to research, opened in Go or skipped there, moved by
hand or asked a packet of, one that has a packet, one of the owner's own data (their tracker's, or added by their link),
one a mail made (its source is the mail, `ORIGIN_EMAIL`), and any role not in Followup needed. A board role whose
board page the app's code is still to read waits for that
read (its copy is the other way to get a text); the read's last try closes it. A rest or a stop of the host never closes
a role: that is the item waiting, not the code having tried.

Roles already waiting are closed by `sweep` (the queue's refresh runs it): a role whose employer page read (`read`
item) ended unreadable on its last try (a Sourced role too: it has the employer's address and no text), a role with no
address at all (no link, apply link or source link: no item is ever made for it), and a role whose board page was said
gone, or dropped by the queue, with nothing else open or wanted. A read that ended blocked behind a host stop is never
one of these, and an item or role on a host with a stop in force is left: a stop never closes a role.

A page that could not be loaded is not a read; it never closes a role as Noise (the owner, 2026-12-08: it counts like a
site that is down); `reopen_unloaded` puts back the roles an earlier release closed for it.

Services flush; the caller commits."""

import uuid

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement

from app import db, night_log
from app.jobsearch import go_notes, off_turn, stages
from app.jobsearch.actors import CODE_CHECKER
from app.jobsearch.fetch import host_stops
from app.jobsearch.models import (
    ORIGIN_EMAIL,
    OWN_ORIGINS,
    BrowserDomain,
    BrowserItem,
    JobPosting,
    Opportunity,
    Packet,
    board_link_unread_posting,
    board_unread_posting,
    is_on_followed_board,
    is_read_first,
)
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import BrowserKind, BrowserState
from app.models.work import TrailEvent
from app.sites import registry
from app.timeutil import utc_now

#: What the code's read of a role's posting says when the job system's own answer gave no whole text
#: (`browser/code.py`); the start of the note, which goes on with the cause.
JOB_SYSTEM_NOTE = "the job system's own answer gave no whole text"
#: What the note says when the job system's feed was never asked and only the posting's page was read.
PAGE_READ_NOTE = "the job system's feed was not asked, so its page was read"
#: Why a posting whose job system's feed and page robots.txt closes to automated readers is not read (the owner,
#: 2026-11-28, 5 A). The item is ended with it and the role is kept, never closed as noise for it.
FEED_CLOSED_NOTE = "Can't be read: the job system's feed is closed to automated readers"
EVENT = "noise_closed"
SENTENCE = "Closed as noise: the original posting could not be read by code."
#: The reason's words on the role's history line, which the owner reads.
REASON = "Noise: the original posting could not be read by code"


async def _owner_holds(session: AsyncSession, role: Opportunity) -> bool:
    """Whether the role is one the owner has a hand in, so the app never closes it as noise: a research asked for, a
    hand move or a packet asked for, or a packet. A move back from Closed is an undo and holds nothing."""
    from app.jobsearch.pipeline import quiet  # it reads the postings' modules; imported here, never at the top
    from app.jobsearch.research import line  # analysis reads the browser's modules

    own = role.origin in (*OWN_ORIGINS, ORIGIN_EMAIL)
    if is_read_first(role) or role.go_opened_at is not None or own or (
            bool(role.go_skip) and not go_notes.is_note(role.go_skip)):  # a note of a pass holds nothing
        return True
    if await session.scalar(select(Opportunity.id).where(Opportunity.id == role.id, line.owners_asks())):
        return True
    if await quiet.hand_since(session, role.owner, [role.id], undo_is_hand=False):
        return True
    return await session.scalar(select(Packet.id).where(Packet.role_id == role.id).limit(1)) is not None


async def _board_page_pending(session: AsyncSession, role: Opportunity) -> bool:
    """Whether a board role's board page is still to be read by the app's code, the other way to a text for it
    (the board's copy hook): a `listing` item that waits or is held, or an unread board posting of the role
    with no `listing` item given up on yet. False for a role not found on the board or while the owner does not read
    the board."""
    from app.jobsearch.postings import raw_copies

    board = registry.board_reader("guest")  # it reads postings
    if board is None or not is_on_followed_board(role):
        return False
    if not registry.follow_board_on((await profile_store.current(session, role.owner)).settings):
        return False
    states = select(BrowserItem.state).where(
        BrowserItem.role_id == role.id, BrowserItem.kind == BrowserKind.LISTING.value)
    seen = set((await session.scalars(states)).all())
    if seen & {BrowserState.WAITING.value, BrowserState.LEASED.value}:
        return True
    if seen & {BrowserState.STUCK.value, BrowserState.DONE.value}:
        return False
    if BrowserState.DROPPED.value in seen:  # the queue let it go; it is still to be read only if the chase wants it
        from app.jobsearch.postings import chase

        return bool(await chase.wanted(session, role.owner, Opportunity.id == role.id, chase.listed(role.owner),
                                       base=Opportunity.status == stages.FOLLOWUP_NEEDED))
    return bool(await session.scalar(select(exists().where(
        JobPosting.opportunity_id == role.id,
        (board_unread_posting(board.source_id(role.owner), raw_copies.board_page())
         | board_link_unread_posting(raw_copies.board_page()))))))


async def close(session: AsyncSession, role: Opportunity, why: str, *, by_code: bool = True,
                link: str | None = None, path: str = "code_read") -> bool:
    """Close a role in Followup needed as noise: its original posting could not be read by code (`why`, in a few words:
    what the code found). `path` names the road for the night log (`closure` line: `code_read` for the code's own
    read, `no_address`, `page_gone`, `unreadable` for the sweep). Returns whether it was closed; a role the owner has
    a hand in, or whose board page is yet to be read, is left as it is."""
    from app.jobsearch.pipeline import quiet  # it reads the postings' modules; imported here, never at the top
    from app.jobsearch.research import line

    if role.status != stages.FOLLOWUP_NEEDED or await _owner_holds(session, role):
        return False
    if await _board_page_pending(session, role):
        return False
    await line.leave(session, role, line.ROLE_CLOSED)  # research that was done stays done; one in line leaves the line
    role.browser_note = None
    words = (why or "").strip().rstrip(".")
    detail = f"{REASON}{f' ({words})' if words else ''}."
    if link:
        detail += f" The link the app tried: {link}"
    await quiet.end_role(session, role.owner, role, reason=stages.NOISE, event=EVENT, sentence=SENTENCE, detail=detail,
                         who=CODE_CHECKER if by_code else None, path=path,
                         evidence={"host": night_log.host_only(link) if link else "", "why": words[:80]})
    return True


#: Why a role with no address at all is closed: the code has nothing to open.
NO_ADDRESS = "no address to read: the role has no link, apply link or source link"
#: Why a role whose board page is gone, with nothing else queued, is closed.
PAGE_GONE = "the board page is gone and no other way to a text is open"


def _blank(column: InstrumentedAttribute[str | None]) -> ColumnElement[bool]:
    return func.trim(func.coalesce(column, "")) == ""


async def reopen_refused(session: AsyncSession, owner: str) -> int:
    """Put back the roles that were closed as noise because the job system's own route was refused: their read ended
    unreadable with the job system's generic note, and the system is one whose read route robots.txt refuses
    (`robots_refused.held`), or the role's board host is one it refused (`robots_refused.hosts`, a per-tenant system's
    refusal holds that host alone). A refusal of the reader's own route says nothing of the posting, so it is not known
    closed.
    Each goes back the way the owner's move back from Closed does (`board.move_back`: to the status it held before the
    close, and a gate that still stops it closes it again), and its read item waits again, with no tries used, for the
    next reader. Returns how many. The caller commits."""
    from app.jobsearch import ats
    from app.jobsearch.pipeline import board
    from app.sites import robots_refused

    async with off_turn.reading(session) as looking:  # a look that finds nothing takes no writer's turn
        refused = await robots_refused.held(looking, owner)
        refused_hosts = await robots_refused.hosts(looking, owner)  # a per-tenant board host holds that board alone
    if not refused and not refused_hosts:
        return 0
    async with off_turn.reading(session) as reader:
        rows = (await reader.execute(
            select(BrowserItem.id, BrowserItem.role_id, BrowserItem.link).join(
                Opportunity, Opportunity.id == BrowserItem.role_id).where(
                Opportunity.owner == owner, Opportunity.status.in_(stages.CLOSED),
                Opportunity.ended_reason == stages.NOISE, BrowserItem.owner == owner,
                BrowserItem.kind == BrowserKind.READ.value, BrowserItem.last_result == "unreadable",
                BrowserItem.last_note.like(f"{JOB_SYSTEM_NOTE}%")))).all()
    back = 0
    for item_id, role_id, link in rows:
        found = ats.parse(link or "")
        if role_id is None or found is None:
            continue
        found_board = getattr(found, "board", None)
        parts = getattr(found_board, "parts", None)
        host = robots_refused.read_host(found.system or "", parts) if refused_hosts else None
        if found.system not in refused and host not in refused_hosts:
            continue
        await board.move_back(session, owner, role_id)
        item = await session.get(BrowserItem, item_id)
        if item is not None:
            item.state, item.tries = BrowserState.WAITING.value, 0
            item.last_result = item.last_note = None
            item.next_at = utc_now()
        back += 1
    return back


async def sweep(session: AsyncSession, owner: str) -> int:
    """Close, as noise, the roles in Followup needed that wait with no way forward for the app's code: the `read` item
    of their employer page ended `unreadable` on its last try (stuck); no address at all; or their board page `gone`
    with no `source` item, no open item and no chase to queue one (`chase.wanted` leaves them out). The guards of
    `close` hold for each (the owner's, a board page still to read). A read stopped by a host (`blocked`) is not
    touched. Returns how many were closed. The caller commits."""
    from app.jobsearch.pipeline import quiet  # it reads the postings' modules; imported here, never at the top
    from app.jobsearch.postings import chase

    await reopen_refused(session, owner)
    base_followup = and_(Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED)
    followup = and_(base_followup, Opportunity.sourced_at.is_(None))  # a Sourced role has an address: never no-address
    open_states = (BrowserState.WAITING.value, BrowserState.LEASED.value)
    other = aliased(BrowserItem)
    async with off_turn.reading(session) as reader:
        unread = {role_id: (note, link, domain) for role_id, note, link, domain in (await reader.execute(
            select(BrowserItem.role_id, BrowserItem.last_note, BrowserItem.link, BrowserItem.domain).join(
                Opportunity, Opportunity.id == BrowserItem.role_id).where(
                base_followup, BrowserItem.owner == owner, BrowserItem.kind == BrowserKind.READ.value,
                BrowserItem.state == BrowserState.STUCK.value, BrowserItem.last_result == "unreadable",
                func.coalesce(BrowserItem.last_note, "").not_like(f"{FEED_CLOSED_NOTE}%")))).all()}
        no_address = set((await reader.scalars(select(Opportunity.id).where(
            followup, _blank(Opportunity.url), _blank(Opportunity.board_url), _blank(Opportunity.apply_url),
            _blank(Opportunity.source_url)))).all())
        paged = {role_id: (link, domain) for role_id, link, domain in (await reader.execute(
            select(BrowserItem.role_id, BrowserItem.link, BrowserItem.domain)
            .join(Opportunity, Opportunity.id == BrowserItem.role_id)
            .where(followup, BrowserItem.owner == owner, BrowserItem.kind == BrowserKind.LISTING.value,
                   BrowserItem.state.in_((BrowserState.DONE.value, BrowserState.DROPPED.value)),
                   or_(BrowserItem.last_result == "gone", BrowserItem.state == BrowserState.DROPPED.value),
                   ~exists().where(other.role_id == Opportunity.id, or_(
                       other.kind == BrowserKind.SOURCE.value, other.state.in_(open_states)))))).all()}
        if paged:  # a role the chase still wants is queued again by the queue, not closed
            kept = {r.id for r in await chase.wanted(
                reader, owner, Opportunity.id.in_(list(paged)), base=Opportunity.status == stages.FOLLOWUP_NEEDED)}
            paged = {role_id: v for role_id, v in paged.items() if role_id not in kept}
        stopped = {r.domain for r in (await reader.scalars(select(BrowserDomain).where(
            BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).all() if host_stops.in_force(r)}
        if stopped:  # a host's stop never closes a role: what waits behind one is left (the queue's own rule)
            unread = {i: v for i, v in unread.items() if not host_stops.held(host_stops.key_for(v[1], v[2]), stopped)}
            paged = {i: v for i, v in paged.items() if not host_stops.held(host_stops.key_for(*v), stopped)}
        # `close`'s two refusing guards, asked here on the reader: a role the owner holds, or whose board page is
        # still to be read, is left, so a pass whose candidates are all refused takes no writer's turn.
        wanted = {*paged, *no_address, *unread}
        if wanted:
            for role in (await reader.scalars(select(Opportunity).where(db.among(Opportunity.id, wanted)))).all():
                if (role.status != stages.FOLLOWUP_NEEDED or await _owner_holds(reader, role)
                        or await _board_page_pending(reader, role)):
                    wanted.discard(role.id)
        unread = {i: v for i, v in unread.items() if i in wanted}
        paged = {i: v for i, v in paged.items() if i in wanted}
        no_address &= wanted
    todo: dict = {role_id: (why, link, road) for role_id, (why, link, road) in (
        *((i, (PAGE_GONE, link, "page_gone")) for i, (link, _domain) in paged.items()),
        *((i, (NO_ADDRESS, None, "no_address")) for i in no_address),
        *((i, (note or "the page could not be read", link, "unreadable")) for i, (note, link, _domain)
          in unread.items()))}
    closed = 0
    quiet.begin_pass()  # the night log says the first closures of the pass, then how many more
    try:
        for role_id, (why, link, road) in todo.items():
            role = await session.get(Opportunity, role_id)
            if role is not None and await close(session, role, why, link=link, path=road):
                closed += 1
    finally:
        quiet.end_pass()
    return closed



#: What the note of a page that failed the browser starts with (`browser/code.py`): its detail, in brackets, is what the
#: browser said. It is written for every page fault, a crashed tab too, so the prefix alone selects nothing.
PAGE_FAILED_NOTE = "the page failed the browser ("
#: The two forms of the detail: the browser's own words, and the same behind the browser's "would not load" opening.
WOULD_NOT_LOAD = "a page of the page browser would not load"
#: How many roles one call of `reopen_unloaded` puts back, and how many ids a dry run shows.
REOPEN_CAP = 500
REOPEN_SHOWN = 5
#: How many roles `reopen_unloaded` puts back in one writer's turn; the turn is let go between batches.
REOPEN_BATCH = 25
#: The form of a page-failed note whose browser detail is empty: the asyncio timeout of the page load, which carries no
#: words. It is an unloadable page, and is counted on its own.
EMPTY_TIMEOUT = "empty_timeout"


def _unloaded_form(note: str | None) -> str | None:
    """Which form of the page-failed note this is when the browser's words in it say the page could not be loaded at
    all (`browser/pace.unloadable_text`: a timeout, a network error; never a crashed tab), else None. An empty detail
    is the load's own timeout (`EMPTY_TIMEOUT`)."""
    from app.jobsearch.browser import pace as browser_pace  # the engine's browser modules; imported here

    text = (note or "").strip()
    if not text.startswith(PAGE_FAILED_NOTE) or not text.endswith(")"):
        return None
    detail = text[len(PAGE_FAILED_NOTE):-1]
    if not detail.strip():
        return EMPTY_TIMEOUT
    if not browser_pace.unloadable_text(detail):
        return None
    return "would_not_load" if detail.startswith(WOULD_NOT_LOAD) else "page_failed"


async def reopen_unloaded(session: AsyncSession, owner: str, *, dry_run: bool = False,
                          cap: int = REOPEN_CAP) -> dict:
    """Put back the roles that were closed as noise because their page could not be loaded (the owner, 2026-12-08:
    "yes count it like a site that's down"). A role is one when it is Gone Quiet as Noise, the code checker's line
    `noise_closed` is on it, and EVERY stuck or dropped `listing`, `read` or `source` item of it ended on a note that
    is the page-failed note whose detail the browser pace's classifier calls an unloadable page (both forms, and an
    empty detail, the load's own timeout: `_unloaded_form`), `unreadable` (a `source` item: `not_found` too): never a
    crashed tab, a bot check, a refusal or any other Noise note, and never a role the owner closed himself. A role
    with any other such item that does not pass is left and counted in `left_by_rule`. A role the owner has a hand in
    (`_owner_holds`) is left and counted.

    Each goes back the way the owner's move back from Closed does (`board.move_back`), and its items that passed wait
    again (waiting, no tries, no result or note, due now), so the stuck code-only item is tried again. The gates run
    again inside the move back: a role one now stops closes again with its own reason, which a dry run cannot predict
    and does not claim to (`closed_again` says it after a real run). Nothing is deleted; the closure's history stays.
    At most `cap` roles a call, in batches of `REOPEN_BATCH`, each in a writer's turn of its own that is let go before
    the next (each role and its items are looked at again before they change); `remaining` counts the rest. A dry run
    writes nothing: `would_reopen`, the count by note form, `empty_timeout`, `left_by_rule`, `held_by_owner`,
    `remaining` and a sample of role ids and hosts. Returns the counts. The caller commits."""
    from app.jobsearch.pipeline import board

    closure = select(TrailEvent.id).where(
        TrailEvent.owner == owner, TrailEvent.link_kind == "opportunity", TrailEvent.link_id == Opportunity.id,
        TrailEvent.event == EVENT, TrailEvent.actor == "agent").exists()
    kinds = (BrowserKind.LISTING.value, BrowserKind.READ.value, BrowserKind.SOURCE.value)
    waiting = (BrowserState.STUCK.value, BrowserState.DROPPED.value)
    async with off_turn.reading(session) as reader:
        candidates = set((await reader.scalars(
            select(BrowserItem.role_id).join(Opportunity, Opportunity.id == BrowserItem.role_id)
            .where(Opportunity.owner == owner, Opportunity.status == stages.GONE_QUIET,
                   Opportunity.ended_reason == stages.NOISE, closure, BrowserItem.owner == owner,
                   BrowserItem.kind.in_(kinds), BrowserItem.state.in_(waiting),
                   or_(BrowserItem.last_result == "unreadable",
                       and_(BrowserItem.kind == BrowserKind.SOURCE.value, BrowserItem.last_result == "not_found")),
                   BrowserItem.last_note.like(f"{PAGE_FAILED_NOTE}%")))).all())
        rows = (await reader.execute(
            select(BrowserItem.id, BrowserItem.role_id, BrowserItem.kind, BrowserItem.last_result,
                   BrowserItem.last_note, BrowserItem.link, BrowserItem.domain)
            .where(BrowserItem.owner == owner, BrowserItem.role_id.in_(candidates), BrowserItem.kind.in_(kinds),
                   BrowserItem.state.in_(waiting))
            .order_by(BrowserItem.role_id, BrowserItem.id))).all() if candidates else []
        items: dict[uuid.UUID, list[tuple[uuid.UUID, str | None, str | None, str | None, str | None]]] = {}
        for item_id, role_id, kind, outcome, note, link, domain in rows:
            if role_id is None:
                continue
            form = _unloaded_form(note) if (
                outcome == "unreadable" or (kind == BrowserKind.SOURCE.value and outcome == "not_found")) else None
            items.setdefault(role_id, []).append((item_id, form, link, domain, note))
        passing = [role_id for role_id, held in items.items() if all(form for _i, form, _l, _d, _n in held)]
        left_by_rule = len(items) - len(passing)
        roles = {r.id: r for r in (await reader.scalars(select(Opportunity).where(Opportunity.id.in_(passing)))).all()}
        todo: list[uuid.UUID] = []
        held_by_owner = 0
        for role_id in passing:
            role = roles.get(role_id)
            if role is None:
                continue
            if await _owner_holds(reader, role):
                held_by_owner += 1
            else:
                todo.append(role_id)
    today = todo[:cap]
    forms: dict[str, int] = {}
    for role_id in todo:
        form = items[role_id][0][1] or ""
        forms[form] = forms.get(form, 0) + 1
    empty = sum(1 for role_id in todo if any(form == EMPTY_TIMEOUT for _i, form, _l, _d, _n in items[role_id]))
    result: dict = {"left_by_rule": left_by_rule, "held_by_owner": held_by_owner, "forms": forms,
                    "empty_timeout": empty}
    if dry_run:
        result.update(would_reopen=len(todo), remaining=max(0, len(todo) - cap), sample=[
            {"role": str(role_id), "host": night_log.host_only(items[role_id][0][2] or "")}
            for role_id in todo[:REOPEN_SHOWN]])
        return result
    back = again = 0
    for start in range(0, len(today), REOPEN_BATCH):
        for role_id in today[start:start + REOPEN_BATCH]:
            role = await session.get(Opportunity, role_id)
            if role is None or role.status != stages.GONE_QUIET or role.ended_reason != stages.NOISE:
                continue
            rows_now = [(await session.get(BrowserItem, item_id), note) for item_id, _f, _l, _d, note in items[role_id]]
            if any(item is None or item.state not in waiting or item.last_note != note for item, note in rows_now):
                continue  # the role or an item moved since it was read: left as it is
            await board.move_back(session, owner, role_id)
            for item, _note in rows_now:
                assert item is not None
                item.state, item.tries = BrowserState.WAITING.value, 0
                item.last_result = item.last_note = None
                item.next_at = utc_now()
            back += 1
            again += role.status in stages.CLOSED
        await session.flush()
        await db.release_if_free(session)  # the writer's turn is let go before the next batch
    result.update(reopened=back, closed_again=again, remaining=len(todo) - len(today))
    return result
