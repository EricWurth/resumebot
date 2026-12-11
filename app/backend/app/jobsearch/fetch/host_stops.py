"""A refusal or a bot check stops the host that refused, and a second one stops it for good (the owner, 2026-11-19:
"make it two refusals. one site doing maintenence or being down doesn't mean its broken forever. If it fails - we just
need to make a new runbook"; PRD path 28): the first pauses it for a day (24 hours after the refusal, 48 for a site the
user added), and a refusal after that pause is the second. A site whose runbook says `until_next_off_hours` is stopped
the same day at any refusal, every time (PRD 48.14 d, 2026-11-05; the name is data and stays, what it says is now the
24 hours below). A site that is down or under maintenance (5xx, a closed or refused connection, a timeout) is never a
refusal.

A stop applies to the host that refused (`key_of`: `job-boards.example.test`), never to its whole domain: a shared
platform's other hosts did nothing. **On a host shared by employers** (a job system's page host: its runbook's
`stop_scope`), a refusal is counted, paused and stopped for the one employer's board that was refused
(`scope_key`: `job-boards.example.test|acme`), so the other employers on that host keep being read; where no board can
be told from the address the host's own key stands, never a wider one. The pace and the one worker per site stay per
registrable domain.

The stop is kept on the host's record (`BrowserDomain.stopped_at`, `stopped_for`: when, what answered), so it holds
after a restart and for both ways the app reads a site: the browser's queue (its items end with the reason instead of
resting) and the polite fetcher (`polite.py`: it skips a stopped host in every later run). A 429 or a rate-limit page
is no stop, only a rest. The count of refusals is `BrowserDomain.refusals`: 0, 1 (the stop is a pause that ends), 2
(the stop is for good); any successful read of the host (a hand-back that read a page, the app's own fetch) resets it,
once the pause is over. A refusal while a stop is in force is not counted (parallel requests and items that were
already out). Nothing here clears a stop for good: the owner who wants one lifted does it in the data.

**A stop that ends** (the first refusal of any host, and every refusal of a site whose runbook says `stop:
until_next_off_hours`, `BrowserDomain.stopped_until`): a refusal or security check met while reading such a site, by
whoever reads it (the queue's items, the hand-run read, the guest search through the fetcher), stops its domain for a
day from the refusal (`pause_end`: 24 hours, 48 for a site the user added; the owner, 2026-11-28: "Next block after 24
hours have passed", "Next block after 48 hours have passed", PRD 25.10), recorded on the domain's record as that
moment so every reader holds off; each mission's grid ("When it runs") then picks the first ticked hour at or after it
(`hours.refusal_until`), so a read starts at the first ticked hour after the 24 hours and never inside them, and a
refusal is always on a later day than the one before it; then it is read again by itself, with nothing to
clear. Its waiting items wait for the end instead of being ended with the reason
(`end_waiting` ends only a stop for good), so no role is given a note for it. A stop is in force while `in_force`;
every reader asks that, never `stopped_at` alone. A host's second refusal is the stop for good.

**One stop for the domain** (`stop_key`): a refusal at any host of a domain whose stop ends (`www`, a country's,
`jobs`) is kept under the domain, and every reader asks it there, so the rest of the site is not read after one host
refused. Every other host stays a stop of its own host. Which domains those are, and how fast each is read, is the
registry's (`app.sites.registry`), never a name in this module. **Every reader asks the record** (`refresh`): the
stops this process holds are loaded at its start and added to as it makes them, so a stop another process made (the
hand-run command's) is taken up from the record by the readers that start or take a turn (the night's read, the deck),
never cleared by it.

**Fails closed** (design 2.4): a host whose runbook did not load is refused with a plain reason (`stopped_reason`),
never read at the generic pace; and a stop made where no runbook is known for a domain the record holds an ending stop
for ends at the night too, never for good.

The fetcher is called from everywhere and holds no session, so the stopped domains are kept in this process
(`_stopped`, `_ends` for the ones that end, and `_counted` for the ones that hold a first refusal), loaded at every
start (`load`) and added to when a stop is made. Until loaded (a test with no database) nothing is stopped and nothing
is written."""

import asyncio
import logging
from collections.abc import Container
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import as_read
from app.jobsearch.fetch import fault, traffic
from app.jobsearch.models import BrowserDomain, BrowserItem, Opportunity
from app.sites import registry
from app.timeutil import aware, utc_now

log = logging.getLogger(__name__)

#: The words of a note that says whose fault a failed read was live in `fault` (`fault.Note`); these names stay for
#: the callers that read a pattern by its old name.
RATE_LIMIT = fault.RATE_LIMIT
OWN_FAILURE = fault.OWN_FAILURE
SITE_DOWN = fault.SITE_DOWN
REFUSAL_NAMED = fault.REFUSAL_NAMED
BARE_403 = fault.BARE_403
COOKIE_NOTICE = fault.COOKIE_NOTICE
BANNER_COVER = fault.BANNER_COVER
REAL_STOP = fault.REAL_STOP

#: The domains stopped, with what answered; None until loaded.
_stopped: dict[str, str] | None = None
#: When each stop that ends ends (a runbook's `stop: until_next_off_hours`); a domain stopped with no entry here is
#: stopped for good.
_ends: dict[str, datetime] = {}
#: The domains the record holds a night's stop for (`stopped_until` set, no refusal counted: a first refusal's pause is
#: kept in `_counted`), loaded with the stops. One that no runbook covers (the restricted folder is absent) is still
#: stopped until a night, never for good (design 2.4a).
_ending: set[str] = set()
#: The domains the record holds a first refusal for (`refusals` 1): a successful read of one resets the count.
_counted: set[str] = set()


#: What the reason of a rest says (`soft_limits.Signs.reason`, `polite._page`): a soft limit's rest, which is no
#: refusal, so a read it ends is told apart from one a refusal ended (`is_rest`).
REST_WORDS = "rested for a day"
#: What a rest stored before the grid says (`stopped_for` of a row made before 2.44.0): still a rest.
OLD_REST_WORDS = "rested until the next off hours"


def is_rest(why: str | None) -> bool:
    """Whether a stop's reason says it is a rest (a soft limit, PRD 28.5a) and not a refusal."""
    return REST_WORDS in (why or "") or OLD_REST_WORDS in (why or "")


def rest_name(key: str) -> str:
    """What the owner is told a rest's key is: a job system's group key (`system:<key>`) is the system's own name and
    says it holds for every site read through it; any other key is a host, told as it is."""
    from app.jobsearch.fetch import groups
    from app.sites import registry

    if not groups.is_system(key):
        return key
    system = key.removeprefix(groups.SYSTEM_PREFIX)
    runbook = next((r for r in registry.current().runbooks if r.key == system), None)
    return f"{getattr(runbook, 'name', None) or system} (every site read through it)"


def rest_subject(host: str) -> str:
    """Who a rest is told to be of, for a host: its job system's name when the app reads that system through a group,
    else the host."""
    from app.jobsearch.fetch import groups

    group = groups.group_of_host(host)
    if not groups.is_system(group):
        return host
    return rest_name(group).removesuffix(" (every site read through it)")


def stop_ends(host: str, now: datetime | None = None) -> datetime | None:
    """When the stop or rest that holds this host now ends (the latest of its own and its job system's group's), else
    None: not stopped, or stopped for good, or a stop only this process knows no end of. The item that met it waits
    until then and not a short time (the code worker re-took it every fifteen minutes all night)."""
    now = now or utc_now()
    ends = [end for key in _rest_keys(host) if _stopped is not None and key in _stopped
            and (end := _ends.get(key)) is not None and end > now]
    return max(ends, default=None)


def host_level(key: str) -> str | None:
    """The key of the host a board's key sits on (`<host>|<board>` gives the host's own `stop_key`), None for a key that
    is no board's. A refusal of the host as a whole, or of its job system's own API, is kept under it and holds every
    board on the host."""
    if SCOPE_SEP not in key:
        return None
    return stop_key(host_of_key(key))


def held_by(key: str, stopped: Container[str]) -> str | None:
    """The key among `stopped` that holds `key`: its own or, for a board on a shared host, its host's; else None."""
    if key in stopped:
        return key
    above = host_level(key)
    return above if above is not None and above in stopped else None


def held(key: str, stopped: set[str]) -> bool:
    """Whether `key` (an item's host key) is stopped or resting among `stopped` (the keys of the domains the record
    holds a stop in force for): its own, or its job system's group rest (`record_fetch_rest`)."""
    from app.jobsearch.fetch import groups

    if held_by(key, stopped) is not None:
        return True
    systems = {k for k in stopped if groups.is_system(k)}
    return bool(systems) and groups.group_of_host(host_of_key(key)) in systems


def is_rate_limit(note: str | None) -> bool:
    return fault.rate_limit(note)


def is_own_failure(note: str | None) -> bool:
    """Whether a note says the app's own browser failed, not that the site refused (`fault.own_failure`)."""
    return fault.own_failure(note)


def is_site_down(note: str | None) -> bool:
    """Whether a `blocked` note says the site is down or under maintenance and names no refusal (`fault.site_down`)."""
    return fault.site_down(note)


def is_bare_403(note: str | None) -> bool:
    """Whether a `blocked` note says a posting's page answered 403 with no bot check (`fault.bare_403`)."""
    return fault.bare_403(note)


def is_cookie_notice(note: str | None) -> bool:
    """Whether a `blocked` note says only that a cookie or consent banner came up (`fault.cookie_notice`)."""
    return fault.cookie_notice(note)


def domain_of(host: str) -> str:
    # Imported here: employer_posting reaches polite (through employers), and polite imports this module.
    from app.jobsearch.employers import follow as employer_posting

    return employer_posting.base_domain((host or "").lower())


def key_of(host: str | None) -> str:
    """What a stop is kept under: the host, lowercase, without `www.` or a trailing dot. Empty when there is none."""
    return registry.key_of(host)


#: What joins a host and an employer's board in the key of a stop on a shared host (`scope_key`).
SCOPE_SEP = "|"


def host_of_key(key: str | None) -> str:
    """The host a stop's key names: the key itself, or the part before the board of a scoped key."""
    return (key or "").split(SCOPE_SEP, 1)[0]


def _host_and_url(where: str | None) -> tuple[str, str | None]:
    """The host of a host, an address or a scoped key, and the address when one was given."""
    from urllib.parse import urlsplit

    text = (where or "").strip()
    if not text:
        return "", None
    if SCOPE_SEP in text:
        return host_of_key(text), None
    if "/" not in text and "?" not in text:
        return text, None
    try:
        host = urlsplit(text if "//" in text else f"//{text}").hostname
    except ValueError:
        host = None
    return host or "", text


#: Path parts that name no employer's board on a job system's host (its feed's and its portal's own words). A
#: `first_path_segment` scope passes over them, so `/api/geo/<tenant>/...` is keyed by the tenant and one employer's
#: refusals do not stop the others (3.0.0; the owner: one block does not shut down a job system).
GENERIC_SEGMENTS = frozenset({"api", "geo", "v1", "v2", "candidateportal"})


def _board_of(url: str, how: str) -> str | None:
    """The employer's board an address names on a shared host (`how`: the runbook's `stop_scope`), lowercase; None when
    it names none."""
    from app.jobsearch import ats

    if how == "first_path_segment":
        from urllib.parse import urlsplit

        from app.jobsearch.adapters._address import LOCALE

        try:
            path = urlsplit(url if "//" in url else f"//{url}").path
        except ValueError:
            return None
        parts = [p for p in path.split("/") if p and not LOCALE.match(p) and p.lower() not in GENERIC_SEGMENTS]
        return parts[0].lower() if parts else None
    link = ats.parse(url)
    if link is None or link.board is None:
        return None
    # a part named `host` is the shared host itself (a system that tells its boards apart by a path or query part too)
    named = "/".join(str(v).lower() for k, v in sorted(link.board.parts.items()) if v and k != "host")
    return named or None


def scope_key(where: str | None) -> str:
    """What a refusal at this address is counted, paused and stopped under (`stop_key` for a host). A host shared by
    employers (its runbook's `stop_scope`) gives `<host>|<board>`, the board its address names, so one employer's
    refusal leaves the others on that host read; a host that is one employer's, a bare host, and an address that names
    no board there give `stop_key` of the host, never a wider key. Given a key already scoped it gives it back. Pure."""
    host, url = _host_and_url(where)
    if SCOPE_SEP in (where or ""):
        return f"{key_of(host)}{SCOPE_SEP}{(where or '').split(SCOPE_SEP, 1)[1].strip().lower()}"
    key = stop_key(host)
    if url is None:
        return key
    try:
        how = registry.stop_scope_of(host)
    except registry.RunbookUnavailable:
        return key
    board = _board_of(url, how) if how else None
    return f"{key_of(host)}{SCOPE_SEP}{board}" if board else key


def stop_key(host: str | None) -> str:
    """What a stop is kept and asked under: `key_of` (the host), but one key, the domain's, for every host of a domain
    whose stop ends (the registry's: `registry.stop_key`), so a refusal at one of its hosts (`www`, a country's) stops
    all of them. Kept under the host that refused, the rest of the site would go on being read. A host whose runbook did
    not load keeps its own host as the key: nothing reads it (`stopped_reason`)."""
    if SCOPE_SEP in (host or ""):
        return scope_key(host)
    key = key_of(host)
    try:
        found = registry.stop_key(key)
    except registry.RunbookUnavailable:
        return key
    if found == key and registry.for_host(key) is None:  # no runbook: the record's ending stops still hold the domain
        for domain in _ending:
            if key == domain or key.endswith(f".{domain}"):
                return domain
    return found


def item_key(row: BrowserItem) -> str:
    """The key a browser item's stop is kept under: its link's (`scope_key`: the host, or its employer's board on a
    shared host), else its domain."""
    return key_for(row.link, row.domain)


def key_for(link: str | None, domain: str) -> str:
    """`item_key` from the two columns it reads (the queue's plan reads only those)."""
    from urllib.parse import urlsplit

    try:
        host = urlsplit(link).hostname if link else None
    except ValueError:
        host = None
    return (scope_key(link) if link and host else stop_key(host)) or domain


def ends_with_the_night(host: str) -> bool:
    """Whether a stop of this host ends, not for good: it lasts to the first ticked hour at or after the refusal plus
    24 hours (`pause_end`). A host whose runbook did not load, or a domain the record holds an ending stop for that
    no runbook covers, ends: the way to stop it is not known, and a stop for good is never made on a guess."""
    key = stop_key(host)
    bare = host_of_key(key)
    try:
        if registry.ends_with_the_night(bare):
            return True
    except registry.RunbookUnavailable:
        return True
    return key in _ending and registry.for_host(bare) is None


def _tally(name: str, member_of: str | None = None, at: datetime | None = None) -> None:
    """Book a refusal, rest, stop or lift in the day's tally (`work/day_tally.py`; the `refusals` figure reads it):
    a sum `name`, or the host key `member_of` in the set `name`. Counts only; never raises, touches no table."""
    try:
        from app.jobsearch.work import day_tally, hours

        day = hours.day_of(at)
        if member_of is None:
            day_tally.add(day, name)
        else:
            day_tally.member(day, name, member_of)
    except Exception:  # a count that fails says nothing and changes nothing
        log.debug("refusal tally failed", exc_info=True)


def refusal_kind(status: int, via: str | None = None) -> str:
    """What a refusal is called in the tally: a bot check, or the status that refused (401, 403, 429), else `other`."""
    return "bot_check" if via else (str(status) if status in (401, 403, 429) else "other")


def in_force(row: BrowserDomain, now: datetime | None = None) -> bool:
    """Whether the domain's record says it is stopped now: it holds a stop, and the stop has no end (for good) or its
    end has not come. A stop whose end has come is no stop: the domain is read again."""
    if row.stopped_at is None:
        return False
    until = aware(row.stopped_until)
    return until is None or until > (now or utc_now())


def loaded() -> bool:
    """Whether the stops are loaded in this process (until then nothing is stopped and nothing is written)."""
    return _stopped is not None


def reset() -> None:
    global _stopped
    _stopped = None
    _unsaved.clear()
    _ends.clear()
    _ending.clear()
    _counted.clear()


async def load(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """Read the stopped domains from the data (at every start): the stops in force at `now`, for good or not yet at
    their end; returns how many."""
    global _stopped
    now = now or utc_now()
    await replay_unsaved()  # a stop that could not be saved before is saved now, so the load below finds it
    rows = (await session.execute(select(BrowserDomain.domain, BrowserDomain.stopped_for, BrowserDomain.stopped_until)
                                  .where(BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).all()
    live = [(d, why, aware(until)) for d, why, until in rows]
    live = [(d, why, until) for d, why, until in live if until is None or until > now]
    _stopped = {d: why or "" for d, why, _ in live}
    _ending.clear()
    _ending.update(await session.scalars(select(BrowserDomain.domain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_until.is_not(None), BrowserDomain.refusals == 0)))
    _counted.clear()
    _counted.update(await session.scalars(select(BrowserDomain.domain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None), BrowserDomain.refusals == 1)))
    _ends.clear()
    _ends.update({d: until for d, _, until in live if until is not None})
    for domain, _at, why, _rest, until in _unsaved:  # a stop still not saved holds in memory, whatever the data says
        if until > now:
            _stopped[domain], _ends[domain] = why, until
    soonest = sorted((end, key) for key, end in _ends.items())[:3]
    traffic.say("stops.loaded", count=len(_stopped), rests=sum(1 for why in _stopped.values() if is_rest(why)),
                for_good=sum(1 for key in _stopped if key not in _ends),
                soonest_ends=",".join(f"{key}@{traffic.local(end)}" for end, key in soonest) or "none")
    return len(_stopped)


def stopped_reason(host: str, now: datetime | None = None) -> str | None:
    """Why this host (or, given an address on a shared host, its employer's board) is stopped, else None. Its sister
    hosts on the same domain and the other boards of a shared host are not, and a stop that ends is none once its end
    has come."""
    if why := registry.current().refusal(_host_and_url(host)[0]):  # runbook did not load: not read (design 2.4a)
        return why
    if not _stopped:
        return None
    for key in _rest_keys(host):
        why = _stopped.get(key)
        if why is not None and ((end := _ends.get(key)) is None or end > (now or utc_now())):
            return why
        if why is not None and end is not None and traffic.allow(("ended", key, end), 1, 86400.0):
            traffic.say("stop.ended", key=key, how="expired", ended_at=traffic.local(end),
                        kind="rest" if is_rest(why) else "stop")
    return None


def holding_whys(host: str, now: datetime | None = None) -> list[str]:
    """The reasons of every stop or rest that holds this host now, under each of its keys (`_rest_keys`); empty when
    nothing holds it. `stopped_reason` gives the first; this gives them all, so a caller can tell a hold that is only
    a rest from one that a refusal is part of."""
    if not _stopped:
        return []
    at = now or utc_now()
    return [why for key in _rest_keys(host) if (why := _stopped.get(key)) is not None
            and ((end := _ends.get(key)) is None or end > at)]


def _rest_keys(host: str) -> list[str]:
    """The keys a host's stop or rest is kept under: its own (`stop_key`), and its read group's when the app reads its
    job system through one (`groups.group_of_host`: every tenant of that system shares one rest)."""
    from app.jobsearch.fetch import groups

    keys = [scope_key(host)]
    if (above := host_level(keys[0])) is not None:
        keys.append(above)
    group = groups.group_of_host(_host_and_url(host)[0])
    if groups.is_system(group):
        keys.append(group)
    return keys


async def refresh(session: AsyncSession, owner: str, host: str, now: datetime | None = None) -> str | None:
    """Why this host is stopped now, else None, asking the domain's record in the data (`stop_key`): a stop in force
    there is taken into this process's snapshot (the fetcher and `stopped_reason` hold off from then on), so a stop
    another process made, the hand-run command's, is seen without a restart. Never clears one: where the record holds
    none in force, the answer is the snapshot's own (a stop only this process holds, or one that has run out). Reads
    only."""
    if why := registry.current().refusal(_host_and_url(host)[0]):
        return why
    now = now or utc_now()
    key = scope_key(host)
    row = await session.scalar(select(BrowserDomain).where(BrowserDomain.owner == owner, BrowserDomain.domain == key))
    if (row is None or not in_force(row, now)) and (above := host_level(key)) is not None:
        key = above  # the host as a whole may be stopped, which holds this board too
        row = await session.scalar(
            select(BrowserDomain).where(BrowserDomain.owner == owner, BrowserDomain.domain == key))
    if row is None or not in_force(row, now):
        return stopped_reason(host, now)
    why = row.stopped_for or "refused"
    if _stopped is not None:
        _stopped[key] = why
        if (until := aware(row.stopped_until)) is not None:
            _ends[key] = until
        else:
            _ends.pop(key, None)
    return why


async def stops_in_force(session: AsyncSession, owner: str,
                         now: datetime | None = None) -> dict[str, tuple[str, datetime | None]]:
    """Every stop in force now, as the record in the data says, by the key it is kept under: the reason and when it ends
    (None: no end). One read of the record for a caller that asks of many addresses (`stop_of`); it takes nothing into
    this process's snapshot."""
    now = now or utc_now()
    rows = (await session.execute(select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).scalars().all()
    return {row.domain: (row.stopped_for or "refused", aware(row.stopped_until)) for row in rows
            if in_force(row, now)}


def stop_of(link: str | None, stops: dict[str, tuple[str, datetime | None]]) -> tuple[str, datetime | None] | None:
    """The stop that holds a read of this address (a host or a link) among `stops` (`stops_in_force`): its own key, its
    host's, or its job system's (`_rest_keys`). None when nothing holds it. Pure."""
    if not link or not stops:
        return None
    for key in _rest_keys(link):
        if key in stops:
            return stops[key]
    return None


async def waiting_out(session: AsyncSession, owner: str, now: datetime) -> set[str]:
    """The keys stopped until a time that has not come: their items wait for it (nothing ends them), so no worker is
    kept waiting for one of them."""
    return set(await session.scalars(select(BrowserDomain.domain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None), BrowserDomain.stopped_until > now)))


async def waiting_ids(session: AsyncSession, owner: str, keys: set[str]) -> list:
    """The ids of the waiting items whose own key (`item_key`: its host, or its employer's board on a shared host) is
    one of `keys`: the items that wait for a stop's end. Matched on the item's key, never on its domain column, which a
    host's stop does not equal."""
    from app.jobsearch.browser import pace as browser_pace

    if not keys:
        return []
    rows = (await session.execute(select(BrowserItem.id, BrowserItem.link, BrowserItem.domain).where(
        BrowserItem.owner == owner, BrowserItem.state == browser_pace.WAITING,
        BrowserItem.domain.in_({domain_of(host_of_key(k)) for k in keys} | set(keys))))).all()
    return [i for i, link, domain in rows if held_by(key_for(link, domain), keys) is not None]


#: A first refusal is forgotten once its pause ended this long ago (the owner, 2026-12-09, "Go with your
#: recommendations"): a refusal after that is a first refusal again, a pause, never the second that stops for good.
FIRST_REFUSAL_FORGOTTEN_AFTER = timedelta(days=14)


def pause_end(now: datetime, *, added: bool = False) -> datetime:
    """When a pause that began at `now` ends: a day on (the owner, 2026-11-28: "Next block after 24 hours have
    passed"), two for a site the user added ("Next block after 48 hours have passed"). It is stored as that moment, the
    refusal time plus the days; the grid of whatever mission reads the host then says which ticked hour is the first
    at or after it (`hours.refusal_until`, `hours.added_until`), and since nothing scheduled runs outside a ticked
    hour a read simply starts there. A rest (a soft limit, a 429 that answers again) and a runbook's
    `until_next_off_hours` are the same day."""
    return now + (2 if added else 1) * timedelta(days=1)


def is_added_site(host: str) -> bool:
    """Whether this host is a site the owner added that no runbook covers (the overlay, `sites/added.py`): its refusal
    pauses it for 48 hours, then to the next ticked hour (the owner, 2026-11-28)."""
    bare = host_of_key(stop_key(host))
    try:
        return registry.for_host(bare) is None and registry.current().added_covers(stop_key(host))
    except registry.RunbookUnavailable:
        return False


async def stop(session: AsyncSession, owner: str, domain: str, now: datetime, why: str, *,
               rest: bool = False) -> BrowserDomain:
    """Stop a domain: a refusal's first stop lasts a day (`pause_end`, `refusals` 1), a refusal after that pause is its
    second and stops it for good (`refusals` 2), and a site whose stop ends (`ends_with_the_night`) is stopped for a day
    at every refusal, never counted (a site the owner added: two days). A stop in force keeps its first time,
    reason and end, and counts nothing; one whose end has come is made again. `rest`: a soft limit (`soft_limits`), not
    a refusal: the same day's pause for any host, counted toward nothing. The caller commits."""
    from app.jobsearch.browser import pace as browser_pace

    domain = stop_key(domain) or domain
    pace = await browser_pace._pace(session, owner, domain)
    if not in_force(pace, now):
        counted = (pace.refusals or 0) if pace.stopped_at is not None else 0
        ended = aware(pace.stopped_until)
        if counted == 1 and ended is not None and now - ended > FIRST_REFUSAL_FORGOTTEN_AFTER:
            counted = 0  # a first refusal whose pause ended over 14 days ago is forgotten
        nightly = rest or ends_with_the_night(domain)
        pace.stopped_at, pace.stopped_for = now, (why or "refused")[:400]
        if nightly or counted < 1:
            pace.stopped_until = until = pause_end(now, added=not rest and is_added_site(domain))
            pace.refusals = counted if rest else (0 if nightly else 1)
        else:
            pace.stopped_until, pace.refusals, until = None, 2, None
        _tally("stop:set", domain, now)
        traffic.say("stop.set", warn=True, key=domain, kind="rest" if rest else "stop", trigger=pace.stopped_for,
                    refusals_before=counted, refusals_after=pace.refusals or 0,
                    until=traffic.local(until) if until else "for_good", at=traffic.local(now))
    pace.cool_until = None  # a stop is not a rest
    if _stopped is not None:
        _stopped[domain] = pace.stopped_for or ""
        until = aware(pace.stopped_until)
        if until is not None:
            _ends[domain] = until
        else:
            _ends.pop(domain, None)
        _ending.discard(domain)
        _counted.discard(domain)
        if until is not None:
            (_counted if pace.refusals == 1 else _ending).add(domain)
    return pace


async def clear_count(session: AsyncSession, owner: str, domain: str, now: datetime | None = None) -> bool:
    """A successful read of this host: its first refusal is forgotten (`refusals` back to 0, its pause and reason
    cleared), so a refusal a long time after is a first again. Only once the pause is over; a stop in force, a stop for
    good and a night's stop are left as they are. Returns whether a count was cleared. The caller commits."""
    domain = stop_key(domain) or domain
    row = await session.scalar(select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.domain == domain))
    if row is None or row.refusals != 1 or in_force(row, now or utc_now()):
        return False
    row.refusals, row.stopped_at, row.stopped_for, row.stopped_until = 0, None, None, None
    _counted.discard(domain)
    if _stopped is not None:
        _stopped.pop(domain, None)
        _ends.pop(domain, None)
    _tally("stop:lift", domain, now or utc_now())
    traffic.say("stop.ended", key=domain, how="success_clear", ended_at=traffic.local(now or utc_now()),
                refusals_before=1)
    return True


async def lift(session: AsyncSession, owner: str, host: str, *, dry_run: bool = False) -> tuple[str, str | None, int]:
    """The owner lifts the stop of this host (`stops.lift`): its stop, its reason and its count of refusals are cleared
    as a successful read clears them (`clear_count`), whether the stop is in force or not, and nothing else of the
    domain's record changes (its pace, its rest, its page reading). Returns (the key, the reason it was stopped for or
    None when it held no stop, the refusals it had counted). A dry run changes nothing. The caller commits."""
    from app.jobsearch.fetch import groups

    # A job system's group rest (`record_fetch_rest`) is lifted by its own key, or by any host the system reads.
    keys = [host.lower()] if groups.is_system(host.lower()) else _rest_keys(host)
    own = keys[0] if groups.is_system(keys[0]) else (stop_key(host) or key_of(host))
    if groups.is_system(keys[-1]):  # the hosts of that system that rested with it go with it
        keys += [d for d, why in (await session.execute(select(BrowserDomain.domain, BrowserDomain.stopped_for).where(
            BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).all()
            if d not in keys and is_rest(why) and groups.group_of_host(d) == keys[-1]]
    found: tuple[str, str | None, int] = (own, None, 0)
    for key in keys:
        row = await session.scalar(select(BrowserDomain).where(
            BrowserDomain.owner == owner, BrowserDomain.domain == key))
        if row is None or (row.stopped_at is None and not row.refusals):
            continue
        why, counted = row.stopped_for or ("refused" if row.stopped_at is not None else None), int(row.refusals or 0)
        if found[1] is None:
            found = (key, why, counted)
        if dry_run:
            continue
        row.refusals, row.stopped_at, row.stopped_for, row.stopped_until = 0, None, None, None
        _tally("stop:lift", key, utc_now())
        traffic.say("stop.ended", key=key, how="owner_lift", ended_at=traffic.local(), refusals_before=counted)
        _counted.discard(key)
        _ending.discard(key)
        if _stopped is not None:
            _stopped.pop(key, None)
            _ends.pop(key, None)
    if not dry_run:
        await session.flush()
    return found


async def record_fetch_success(host: str, status: int) -> None:
    """The polite fetcher read a page of this host, or of this employer's board on a shared host (`host` may be the
    address; a 2xx, or a 304, a read that found nothing new): a first refusal on record for it is forgotten
    (`clear_count`). Costs nothing for a host that holds none, and never breaks the fetch."""
    if _stopped is None or not _counted:
        return
    domain = scope_key(host)
    if not domain or domain not in _counted or not (200 <= status < 300 or status == 304):
        return
    from app import db
    from app.settings import settings

    try:
        async with db.session_factory()() as session:
            if await clear_count(session, settings.owner, domain):
                await session.commit()
    except Exception:
        log.exception("browser: could not clear the refusal count of %s", domain)


async def record_fetch_refusal(host: str, status: int, why: str | None = None, via: str | None = None,
                               path: str = "page") -> None:
    """The polite fetcher met a refusal: stop what refused in the data (`stop`: the first refusal pauses it, the second
    stops it for good), in a short transaction of its own. `host` is the host, or the address that refused: on a host
    shared by employers it is that employer's board alone that is stopped (`scope_key`). A refusal at a host already
    stopped counts nothing.
    Does nothing until the stops are loaded, and never breaks the fetch. `why` is what the stop says (the default is
    that the host answered `status`); `via`, given when the refusal was a bot check, records the check
    (`bot_checks.record`: every one, a stop in force or not). `path` is how the read was made, for the day's tally
    (`refuse:<path>:<kind>`): `plain` for the polite fetcher, `page` for a read in the page browser (the default)."""
    if _stopped is None:
        return
    from app.jobsearch.fetch import bot_checks

    domain = scope_key(host)
    if not domain:
        return
    host = _host_and_url(host)[0] or host_of_key(domain)  # `host` may be the address that refused (`scope_key`)
    now = utc_now()
    _tally(f"refuse:{path}:{refusal_kind(status, via)}", None, now)
    if via:
        await bot_checks.record(host, via, now)
    await replay_unsaved()
    # a stop under any key that holds this board (its own, its host's, its job system's group) is in force: a refusal
    # that was in flight when the host's or the group's stop began counts for the board nowhere (review 2026-12, 26)
    for key in _rest_keys(domain):
        if key in _stopped and ((end := _ends.get(key)) is None or end > now):
            if traffic.allow(("in_force", key), 1, 3600.0):
                traffic.say("stop.in_force", key=key, status=status, counted="no",
                            until=traffic.local(end) if end else "for_good")
            return  # a stop is in force: this refusal is not counted
    note = why or f"{domain} answered {status}"
    await _save_stop(domain, now, note, rest=False, added=is_added_site(domain))


#: How often a stop's save is tried when the write turn does not come in time, and the seconds waited before each next
#: (the wait grows with the try: 3, 6, 9).
REST_SAVE_TRIES = 4
REST_SAVE_WAIT = 3.0
_pause = asyncio.sleep  # a test replaces it

#: Stops whose every save failed: (domain, when, why, rest). They are stopped in memory meanwhile, and are saved
#: again at the next load of the stops and before the next refusal or rest is recorded, so none stays memory only.
_unsaved: list[tuple[str, datetime, str, bool, datetime]] = []


async def _try_save(domain: str, now: datetime, why: str, rest: bool) -> None:
    from app import db
    from app.settings import settings

    async with db.session_factory()() as session:
        await stop(session, settings.owner, domain, now, why, rest=rest)
        await session.commit()


async def _save_stop(domain: str, now: datetime, why: str, *, rest: bool, added: bool = False) -> bool:
    """Keep a stop (or a rest) in the data, in a short transaction of its own, trying again after a wait when the write
    turn does not come in time (`REST_SAVE_TRIES`, `REST_SAVE_WAIT`; found live: a stop lost to a `Busy` meant the next
    start read the host again). When every try fails the stop is held in memory and queued (`_unsaved`) to be saved by
    `replay_unsaved`; returns whether it was saved."""
    for attempt in range(REST_SAVE_TRIES):
        try:
            await _try_save(domain, now, why, rest)
            return True
        except Exception as error:
            if attempt + 1 < REST_SAVE_TRIES:
                await _pause(REST_SAVE_WAIT * (attempt + 1))
                continue
            log.exception("browser: could not keep the %s of %s", "rest" if rest else "stop", domain, exc_info=error)
    until = pause_end(now, added=added)
    if _stopped is not None:
        _stopped[domain], _ends[domain] = why, until
    if not any(entry[0] == domain for entry in _unsaved):
        _unsaved.append((domain, now, why, rest, until))
    return False


async def replay_unsaved() -> int:
    """Save again the stops whose every save failed (`_save_stop`), one try each; the ones that still fail stay queued.
    Returns how many were saved. Called at every load of the stops and before every refusal or rest is recorded."""
    if not _unsaved:
        return 0
    saved = 0
    for entry in list(_unsaved):
        domain, at, why, rest, _until = entry
        try:
            await _try_save(domain, at, why, rest)
        except Exception:
            log.warning("browser: the stop of %s is still not saved", domain)
            continue
        _unsaved.remove(entry)
        saved += 1
    return saved


async def record_fetch_rest(host: str, why: str) -> None:
    """The polite fetcher's read was answered "too many requests" again after the wait it was allowed (docs/PRD.md
    28.5a): rest the host, and the whole job-system group when the host's system is read through one, to the owner's
    next off hours start (`stop(..., rest=True)`: counted toward no stop for good), in a short transaction of its own.
    A key already stopped or resting is left as it is. Does nothing until the stops are loaded, and never breaks the
    fetch."""
    if _stopped is None:
        return
    await replay_unsaved()
    now = utc_now()
    booked = False
    for key in _rest_keys(host):
        if key in _stopped and ((end := _ends.get(key)) is None or end > now):
            continue
        if not booked:  # one soft limit, however many keys (the host, its group) rest with it
            booked = True
            _tally("refuse:plain:soft_limit", None, now)
        from app.jobsearch.fetch import groups, refusal_log
        if groups.is_system(key):  # the night's line for the system, as it rests (log only)
            refusal_log.rested(key)
            refusal_log.write_night_line(key)
        await _save_stop(key, now, why, rest=True)


async def end_waiting(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """End the waiting items of every domain stopped for good, each with the reason (the role's note says it); returns
    how many. A stop that ends ends nothing: its items wait for it. A leased item finishes with its
    worker. The items are read with no lock, then locked as they are read again (`as_read.lock`: an item another
    transaction holds, one that left Waiting, or one whose link or domain, which name its host, changed since the read
    is left, and the next look ends it): the queue is made with no lock on the mission's row, so a session may be
    leasing one of them."""
    from app.jobsearch import off_turn
    from app.jobsearch.browser import pace as browser_pace

    now = now or datetime.now(UTC)
    stop_query = select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None), BrowserDomain.stopped_until.is_(None))
    async with off_turn.reading(session) as looking:  # no stop in force: nothing to end, and no writer's turn taken
        if not (await looking.scalars(stop_query.limit(1))).first():
            return 0
    stopped = {p.domain: p for p in (await session.scalars(stop_query)).all()}
    if not stopped:
        return 0
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == browser_pace.WAITING,
        BrowserItem.domain.in_({domain_of(host_of_key(k)) for k in stopped} | set(stopped))))).all()
    held = await as_read.lock(session, BrowserItem, [r for r in rows if held_by(item_key(r), stopped) is not None],
                              stands=(BrowserItem.link, BrowserItem.domain),
                              where=(BrowserItem.state == browser_pace.WAITING,))
    for row in held.rows.values():
        above = held_by(item_key(row), stopped) or item_key(row)
        why = f"{above} is stopped: {stopped[above].stopped_for}"
        row.state, row.done_at = browser_pace.STUCK, now
        row.last_result, row.last_note = browser_pace.BLOCKED, why
        if row.role_id is not None and (role := await session.get(Opportunity, row.role_id)) is not None:
            role.browser_note = why
    await session.flush()
    return len(held.rows)


#: How many held items one batch of `settle_old_stops` writes before it lets the writer's turn go.
OLD_STOP_BATCH = 200
#: What the note of an item (or a role) a stop ended says: "<key> is stopped: <why>".
STOPPED_NOTE = "% is stopped:%"


async def settle_old_stops(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """What the rule that kept a stop per host left behind, settled at every start (migration 0188 converts the stops
    themselves; the owner, 2026-11-22: "we need to sort through all of this so one block doesn't shut down the whole
    app."): a job system's group rest
    (`system:<key>`) with no end, which a rate limit never stops for good, rests to the owner's next off hours start;
    and the blocked items, and their roles' notes, that a host's stop ended ("<host> is stopped: ...") whose own key
    (`item_key`: its employer's board on a shared host) is no longer held go back to
    waiting, as the queue's thaw puts one back (`browser/queue.py`). Looks on a reader and takes no writer's turn when
    there is nothing to do; writes in batches, the turn let go between them. Returns how many rows it changed; the
    in-process stops are loaded again when it changed any."""
    from app import db
    from app.jobsearch import off_turn
    from app.jobsearch.browser import pace as browser_pace
    from app.jobsearch.work import queue

    now = now or utc_now()
    async with off_turn.reading(session) as reader:
        domains = (await reader.scalars(select(BrowserDomain).where(
            BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).all()
        unbounded = [d.domain for d in domains if d.domain.startswith("system:") and d.stopped_until is None]
        stopped = {d.domain for d in domains if in_force(d, now)} - set(unbounded)
        candidates = (await reader.execute(select(BrowserItem.id, BrowserItem.link, BrowserItem.domain).where(
            BrowserItem.owner == owner, BrowserItem.state == browser_pace.STUCK,
            BrowserItem.last_result == browser_pace.BLOCKED, BrowserItem.last_note.like(STOPPED_NOTE)))).all()
    reopen = [i for i, link, domain in candidates if not held(key_for(link, domain), stopped)]
    if not unbounded and not reopen:
        return 0
    changed = 0
    if unbounded:
        end = pause_end(now)
        for row in (await session.scalars(select(BrowserDomain).where(
                BrowserDomain.owner == owner, BrowserDomain.domain.in_(unbounded),
                BrowserDomain.stopped_until.is_(None)))).all():
            row.stopped_until, row.refusals, row.cool_until = end, 0, None
            changed += 1
        log.info("browser: %d job-system rest(s) with no end now rest to %s", changed, end.isoformat())
        await session.flush()
        await db.release_if_free(session)
    for start in range(0, len(reopen), OLD_STOP_BATCH):
        batch = reopen[start:start + OLD_STOP_BATCH]
        rows = (await session.scalars(select(BrowserItem).where(
            BrowserItem.owner == owner, BrowserItem.id.in_(batch), BrowserItem.state == browser_pace.STUCK,
            BrowserItem.last_result == browser_pace.BLOCKED, BrowserItem.last_note.like(STOPPED_NOTE)))).all()
        roles: list = []
        for row in rows:
            row.state, row.tries, row.next_at, row.done_at, row.code_at = browser_pace.WAITING, 0, now, None, None
            row.last_result, row.last_note = None, None
            if row.role_id is not None:
                roles.append(row.role_id)
        if roles:
            await session.execute(update(Opportunity).where(
                Opportunity.owner == owner, Opportunity.id.in_(roles), Opportunity.browser_note.like(STOPPED_NOTE),
            ).values(browser_note=None))
            # The note is read by the deck (`deck._given_up`): a role it parked for the stop rejoins the walk.
            queue.post(session, owner, queue.DECK_DIRTY, [""], cause="core:host_stops.settle_old_stops")
        changed += len(rows)
        await session.flush()
        await db.release_if_free(session)
    if changed:
        await load(session, owner, now)
    return changed


__all__ = ["SCOPE_SEP", "clear_count", "end_waiting", "ends_with_the_night", "in_force", "is_cookie_notice",
           "is_own_failure", "held", "is_rate_limit", "is_rest", "is_site_down", "item_key", "key_of", "load", "loaded",
           "host_of_key", "record_fetch_refusal", "scope_key", "waiting_ids",
           "record_fetch_success", "refresh", "reset", "rest_name", "rest_subject", "settle_old_stops", "stop",
           "stop_key", "stopped_reason", "waiting_out"]
