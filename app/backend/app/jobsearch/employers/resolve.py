"""The resolution pass (docs/PRD.md 28.2): which job system each employer posts on. First from the links the app already
holds (its roles' postings and apply pages, its careers page), with no network; then, for employers still unknown, by
one search of the owner's own engine for '<company> careers' (`find_by_search`), taking a board only when it is the
employer's own and carries its name; nothing is guessed by name.

What the owner set by hand is never changed. A gated employer is never asked about. A board is one employer's own: its
tenant, id, slug or host on the job system, never the system's root host (`ats.own`), and never one that two employers
hold, which the one whose name it carries keeps and the other looks for again (`from_links`). A board the open feeds
guessed from the name (`probe`, before 2.54.2; its rows remain) is no word of the employer's, and gives way to the
board its links name, unless it is known to be real (`_guesses_that_stand`)."""

import asyncio
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app import settings as app_settings
from app.jobsearch import adapters, ats, off_turn
from app.jobsearch.browser import use
from app.jobsearch.employers.core import ask_scout_again, key_of, learn_careers_url
from app.jobsearch.fetch import host_stops, polite, robots_kept
from app.jobsearch.fetch.fault import Whose, judge
from app.jobsearch.fetch.polite import (
    NOT_NOW,
    Fetcher,
    Refused,
    Rested,
    RobotsRefused,
    public_url,
)
from app.jobsearch.models import Employer, JobPosting, Opportunity
from app.jobsearch.postings.coop import Cooperate
from app.jobsearch.states import FetchKind
from app.jobsearch.work import functions
from app.sites import registry, where
from app.timeutil import owner_today

log = logging.getLogger(__name__)


def _settable(employer: Employer) -> bool:
    return employer.ats_found_by not in ("owner",) and "ats" not in (employer.owner_fields or [])


#: Keys a board keeps beside its address: the boards found gone, and the tenant a read learned.
NOT_ADDRESS = ("gone", "api_tenant")


def address(board: dict | None) -> dict:
    return {k: v for k, v in (board or {}).items() if k not in NOT_ADDRESS}


def _set(employer: Employer, system: str, board: dict, by: str) -> None:
    gone = _gone(employer)
    _drop_old_board_page(employer, system, board)
    employer.ats, employer.ats_found_by = system, by
    employer.board = {**address(board), **({"gone": gone} if gone else {})}
    employer.board_url = ats.board_url(system, employer.board)
    learn_careers_url_from_board(employer)


def take(employer: Employer, system: str, board: dict, by: str) -> None:
    """Give the employer the job system a link named (the researcher's word for it, checked by the caller: the board is
    no other employer's). The caller has seen it is the app's to set (`_settable`)."""
    _set(employer, system, board, by)


#: What an employer's `sources` say of a careers page the app took from its job system's board.
BOARD_SOURCE = "its job system's board"


def learn_careers_url_from_board(employer: Employer) -> bool:
    """An employer on a job system whose board address is whole has its careers site: the board's own page, kept as the
    employer's careers page when it has none (and the owner set none)."""
    if not (employer.ats and employer.board_url and ats.complete(employer.ats, address(employer.board))):
        return False
    return learn_careers_url(employer, employer.board_url, BOARD_SOURCE)


def _gone(employer: Employer) -> list:
    """Boards this employer had that turned out to be gone, so a link to them isn't taken again."""
    return list((employer.board or {}).get("gone") or [])


def best(seen: list[ats.Board], gone: list | None = None) -> tuple[str, dict] | None:
    """The board the links point at most, a whole address before a partial one, never one known to be gone."""
    gone = gone or []
    seen = [d for d in seen if {"ats": d.system, "board": d.parts} not in gone]
    if not seen:
        return None
    tally = Counter((d.system, tuple(sorted(d.parts.items()))) for d in seen)
    (system, board), _n = max(tally.items(), key=lambda kv: (ats.complete(kv[0][0], dict(kv[0][1])), kv[1]))
    return system, dict(board)


def is_gone(employer: Employer, found: ats.Board) -> bool:
    """Whether this board is one the employer had that turned out to be gone (`forget`), so it is not taken again."""
    return best([found], _gone(employer)) is None


def forget(employer: Employer, why: str) -> None:
    """A board that is gone: the employer's system is looked for again, and this board is never taken again. If the
    scout found the board, the scout is asked again too (`ask_scout_again`): its answer was for a board that is not
    there."""
    if employer.ats_found_by == "owner" or "ats" in (employer.owner_fields or []) or not employer.ats:
        return
    gone = [*_gone(employer), {"ats": employer.ats, "board": address(employer.board)}]
    if employer.careers_url == employer.board_url and "careers_url" not in (employer.owner_fields or []):
        employer.careers_url = None  # the careers page the app took from this board goes with it
    employer.ats, employer.board, employer.board_url, employer.ats_found_by = None, {"gone": gone[-5:]}, None, None
    forget_look(employer)  # a board let go is looked for once more on the employer's page (`look`)
    employer.fetch_note, employer.fetch_kind = why, None
    ask_scout_again(employer)


def _board_of(link: str | None, known: dict | None = None) -> ats.Board | None:
    """The employer's board a link names, or None. `known` is a call's own link -> board table (`from_links`), looked up
    before the link is parsed."""
    if known is not None and link in known:
        return known[link]
    found = ats.parse(link)
    return found.board if found else None


#: How many links or employers a loop works through before it gives the event loop back.
_COOP_EVERY = 250


async def _coop(done: int) -> None:
    """Gives the event loop back every `_COOP_EVERY` items of a loop that does no I/O of its own."""
    if done and done % _COOP_EVERY == 0:
        await asyncio.sleep(0)


def _compact(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def spoken(label: str) -> str:
    """A name on a board's address read as an employer's key is (`key_of`: "&", "and" and the legal words out), run
    together: `Acme_and_Co` is `acme`, as is "Acme & Co"."""
    return _compact(key_of(re.sub(r"[^a-z0-9]+", " ", label.lower())))


def _words(text: str) -> tuple[str, ...]:
    """A name as whole words, `key_of` applied, a run of digits or letters each its own word (`zen1029zeta`)."""
    spaced = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return tuple(re.findall(r"[a-z]+|[0-9]+", key_of(spaced)))


def _runs(words: tuple[str, ...]) -> set[str]:
    """Every run of whole consecutive words, run together."""
    return {"".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}


#: Words a job board's site or path carries for every employer ("Careers", "External"), never a name: a label made only
#: of them says nothing of whose board it is (2.55.1).
GENERIC_LABELS = frozenset({
    "careers", "career", "jobs", "job", "external", "internal", "search", "global", "site", "portal", "hiring", "apply",
    "talent", "recruiting", "recruitment", "employment", "opportunities", "openings", "positions", "board", "ext",
    "worldwide"})


def generic(label: str) -> bool:
    """Whether a name on a board's address is only generic job-board words (`GENERIC_LABELS`)."""
    words = re.findall(r"[a-z0-9]+", label.lower())
    return bool(words) and all(w in GENERIC_LABELS for w in words)


def run_carries(run: tuple[str, ...], whole: tuple[str, ...]) -> bool:
    """Whether a run of the words of a board's label (`whole`) can carry a name (2.55.1): the label as a whole can, but
    a run inside it only when it holds at least four letters of words that are not generic job-board words. A run of
    digits, of generic words or of three letters is a piece of a customer code, not a name."""
    if run == whole:
        return True
    return sum(len(w) for w in run if w.isalpha() and w not in GENERIC_LABELS) >= 4


def owns(employer: Employer, system: str, board: dict) -> bool:
    """Whether a board carries the employer's name: its slug, tenant, site, company or customer host
    (`ats.board_labels`) is the employer's name or one of its aliases', both read the same way (`spoken`), the name run
    together or not; or the one is a run of whole words of the other ("Acme Industries" on the board `acme`, a customer
    code `ZEN1029ZETA` for `Zeta`, a host `careers-acme`). A name that only shares letters with the other ("Acme" and
    "Acmes") is not it (2.54.4). What settles whose a board is when two employers claim it."""
    return carries(employer, ats.board_labels(system, board))


def carries(employer: Employer, names: Iterable[str]) -> bool:
    """Whether any name on a board's address is the employer's, as `owns` says; a generic one never is."""
    keys = [(_compact(k), _words(k)) for k in (employer.key, employer.name, *(employer.aliases or []))]
    labels = [(spoken(label), _words(label)) for label in names if not generic(label)]
    for k, kw in keys:
        for n, nw in labels:
            if len(k) >= 3 and len(n) >= 3 and (n == k or n in _runs(kw) or _inside(k, nw)):
                return True
    return False


def _inside(compact: str, words: tuple[str, ...]) -> bool:
    """Whether a name, run together, is a run of the label's words that can carry a name (`run_carries`)."""
    return any("".join(words[i:j]) == compact and run_carries(words[i:j], words)
               for i in range(len(words)) for j in range(i + 1, len(words) + 1))


def board_key(system: str, board: dict) -> tuple | None:
    """What two employers share when they hold one board: its system and address, once the address is one customer's own
    (`ats.own`: never a vendor's root host, nor an address with only its host). None for any other address."""
    parts = {k: v for k, v in (board or {}).items() if k not in NOT_ADDRESS and k != "confirmed"}
    return (system, tuple(sorted(parts.items()))) if ats.own(system, parts) else None


def losers(claims: dict[tuple, list[Employer]]) -> set[uuid.UUID]:
    """The employers that may not hold a board others claim, by the board's key (`board_key`): of those claiming it, the
    ones the owner set it for keep it, else the ones whose name it carries (`owns`); every other claimant loses it, and
    where nobody's name is on it nobody keeps it (two records of one employer both carry its name, and both keep it)."""
    out: set[uuid.UUID] = set()
    for (system, parts), claimants in claims.items():
        if len(claimants) < 2:
            continue
        keep = [e for e in claimants if not _settable(e)] or [e for e in claimants if owns(e, system, dict(parts))]
        out |= {e.id for e in claimants if e not in keep}
    return out


async def held_boards(session: AsyncSession, owner: str) -> dict[tuple, list[Employer]]:
    """The employers that hold each own board (`board_key`), to ask whether a board a page gives is taken (`taken`)."""
    held: dict[tuple, list[Employer]] = {}
    employers = await session.scalars(select(Employer).where(Employer.owner == owner, Employer.ats.is_not(None)))
    for e in employers.all():
        key = board_key(e.ats or "", e.board or {})
        if key is not None:
            held.setdefault(key, []).append(e)
    return held


def taken(held: dict[tuple, list[Employer]], employer: Employer, system: str, board: dict) -> bool:
    """Whether a board a page gives the employer is another employer's: another holds it (`held_boards`) and it does not
    carry this employer's name (`owns`). A page that points at a board is the employer's word for it only when nobody
    else has it, as `from_links` settles two claims."""
    key = board_key(system, board)
    return key is not None and any(o.id != employer.id for o in held.get(key, [])) and not owns(employer, system, board)


def clear(employer: Employer, why: str) -> None:
    """A board that is not the employer's: it is taken from it, with the careers page the app took from that board, and
    the employer's system is looked for again. (Unlike `forget`, the board is not marked gone: it is somebody's.)"""
    _drop_careers_copy(employer)
    gone = _gone(employer)
    employer.ats, employer.board_url, employer.ats_found_by = None, None, None
    employer.board = {"gone": gone} if gone else {}
    employer.fetch_note, employer.fetch_kind = why, None


def _circular(employer: Employer) -> bool:
    """Whether the employer's careers page is the app's own copy of the board it holds, which says nothing new of it."""
    return bool(employer.careers_url) and employer.careers_url == employer.board_url \
        and "careers_url" not in (employer.owner_fields or [])


def _drop_careers_copy(employer: Employer) -> None:
    """The careers page the app took from the board the employer holds goes with it (one the owner wrote stays)."""
    if _circular(employer):
        employer.careers_url = None
        employer.sources = {k: v for k, v in (employer.sources or {}).items() if k != "careers_url"}


def _drop_old_board_page(employer: Employer, system: str, board: dict) -> None:
    """The employer is pointed at another board: the careers page the app took from the old one goes, whether it is the
    old board's address exactly or a page on it (2.54.4; the owner's own careers page stays)."""
    if not (employer.ats and employer.careers_url) or "careers_url" in (employer.owner_fields or []):
        return
    old = {k: v for k, v in address(employer.board).items() if k != "confirmed"}
    if employer.ats == system and old == {k: v for k, v in address(board).items() if k != "confirmed"}:
        return
    if _circular(employer):
        _drop_careers_copy(employer)
        return
    found = _board_of(employer.careers_url)
    if found is not None and found.system == employer.ats and found.parts == old:
        employer.careers_url = None
        employer.sources = {k: v for k, v in (employer.sources or {}).items() if k != "careers_url"}


def _same_board(employer: Employer, system: str, board: dict) -> bool:
    """Whether the board is the one the employer holds, whatever else its record says of it (`confirmed`, `gone`)."""
    held = {k: v for k, v in address(employer.board).items() if k != "confirmed"}
    return employer.ats == system and held == board


def _let_go_of_guess(employer: Employer) -> None:
    """The employer is to have the board its links name instead of the one the open feeds guessed: the guess's careers
    page goes with it, and so does the read of it (a board is taken or left as one piece, `records._BOARD`)."""
    _drop_careers_copy(employer)
    employer.fetched_at = employer.fetch_ok = employer.fetch_kind = employer.fetch_note = employer.open_roles = None


def _no_confirmed(board: dict | None) -> dict:
    return {k: v for k, v in address(board).items() if k != "confirmed"}


def is_unproven_guess(employer: Employer, held_a_posting: bool) -> bool:
    """Whether the employer's job system is a guess the open feeds made (`probe`) on a system that keeps empty accounts
    and the board has never held a posting: nothing yet says the employer posts there, so a read that answers none is
    no clean read of it but a guess that did not hold."""
    return employer.ats_found_by == "probe" and employer.ats in _empty_accounts() and not held_a_posting


def _empty_accounts() -> set[str]:
    """The job systems that keep accounts listing no posting, so that a board guessed on one says nothing of whether the
    employer posts there until it has held a posting: the runbooks whose `probe` does not prove a board
    (`probe.proves_board`). Every other open feed answers only for a board that exists (one that lists a posting, or one
    that carries the employer's name), so a board taken from one is real."""
    return {r.key for r in registry.current().runbooks if r.probe is not None and not r.probe.proves_board}


async def _held_postings(session: AsyncSession, owner: str, employers: Iterable[Employer]) -> set[uuid.UUID]:
    """Of these employers, the ones whose board has held a posting: one its own system's reader listed, open or closed
    now. A posting the employer's own site, the owner's browser or the scout gave is not the board's."""
    ids = [e.id for e in employers]
    if not ids:
        return set()
    return set((await session.scalars(
        select(JobPosting.employer_id).join(Employer, Employer.id == JobPosting.employer_id)
        .where(JobPosting.owner == owner, JobPosting.employer_id.in_(ids), JobPosting.ats == Employer.ats)
        .distinct())).all())


async def _guesses_that_stand(session: AsyncSession, owner: str, guesses: list[Employer]) -> set[uuid.UUID]:
    """Of the employers holding a board the open feeds guessed, the ones whose guess stands against what their links
    say: it has held a posting (`_held_postings`), or its system is not one that keeps empty accounts
    (`_empty_accounts`) and no read of it has found it empty. A guess not read yet is real, as its feed answered only
    for a board that exists: the employer's site was never switched on."""
    return _stand_among(await _held_postings(session, owner, guesses), guesses)


def _stand_among(held: set[uuid.UUID], guesses: list[Employer]) -> set[uuid.UUID]:
    """`_guesses_that_stand`, from the employers that held a posting already read."""
    empty = _empty_accounts()
    return {e.id for e in guesses if e.id in held or (e.ats not in empty and e.fetch_ok is not True)}


async def _held_by_guesses(session: AsyncSession, owner: str) -> set[uuid.UUID]:
    """`_held_postings` for every employer of the owner that holds a board the open feeds guessed, in slices and in
    one statement that names no id list (read apart from the writer's turn by `from_links`)."""
    rows = await off_turn.rows_in_slices(session, (
        select(JobPosting.employer_id).join(Employer, Employer.id == JobPosting.employer_id)
        .where(JobPosting.owner == owner, Employer.owner == owner, Employer.ats_found_by == "probe",
               Employer.ats.is_not(None), JobPosting.ats == Employer.ats).distinct()))
    return {r[0] for r in rows}


async def flush_changes(session: AsyncSession, employers: Iterable[Employer]) -> list[uuid.UUID]:
    """Write the changes made to `employers`, except to a record that is gone: one a merge has deleted since this pass
    loaded it (an update that matches no row fails the whole flush: `StaleDataError`). The change to such a record is
    dropped, and logged; the next pass works its change out again from what is there then. The others are written at
    once. The database is SQLite with one writer, so no record is held by another transaction to be waited for or
    skipped, and the check and the flush are one transaction's: nothing can merge a record away between them. It is a
    read of which records are there and no claim (`work/claim.py` is for a row taken by changing a column of it; a
    pass's own changes are made through the session). Returns the ids left out."""
    changed = {e.id: e for e in employers if session.is_modified(e)}
    left: list[uuid.UUID] = []
    if changed:
        free = set((await session.scalars(
            select(Employer.id).where(Employer.id.in_(changed))
            .execution_options(autoflush=False))).all())
        for employer_id, employer in changed.items():
            if employer_id not in free:
                session.expunge(employer)  # its change goes with it
                left.append(employer_id)
    if left:
        log.warning("%d employer record%s merged away or held by another transaction, so %s left for the next pass: %s",
                    len(left), " was" if len(left) == 1 else "s were", "its change was" if len(left) == 1
                    else "their changes were", ", ".join(str(i) for i in left))
    await session.flush()
    return left


async def from_links(session: AsyncSession, owner: str) -> dict:
    """Each employer's system from the links the app holds: the most common system among them wins. A board is one
    employer's: when two employers claim the same own address (`board_key`), the one it is the owner's word for, else
    the one whose name it carries, keeps it (`losers`), the other is denied it, or has it taken if it held it, and with
    nobody's name on it neither has it and both look again. A careers page that is the app's own copy of a board is not
    a link to it (`_circular`). A board the open feeds guessed (`probe`) is replaced by the one the links name unless it
    stands (`_guesses_that_stand`), and the site the app made for the employer is aimed at the new board
    (`where.reaim_sites`). A record another transaction has merged away or holds is left for the next pass
    (`flush_changes`). Returns how many employers each system now has, and how many are still unknown."""
    # The roles' links are read in a reader's session (no writer's turn) and parsed in slices, before the employers are
    # loaded in `session`: the parse of thousands of addresses is no part of a writer's turn.
    # The held-postings join (`_held_postings`) is read there too, for every employer holding a guess: a superset of
    # the employers loaded below, whichever of them a writer has changed in between.
    async with off_turn.reading(session) as reader:
        link_rows = [tuple(r) for r in await off_turn.rows_in_slices(
            reader, select(Opportunity.employer_id, Opportunity.url, Opportunity.apply_url).where(
                Opportunity.owner == owner, Opportunity.employer_id.is_not(None)))]
    async with off_turn.reading(session) as reader:  # a read of its own: the link read's turn names no employers
        held = await _held_by_guesses(reader, owner)
    from_roles: dict = {}
    boards: dict[str | None, ats.Board | None] = {}
    coop = Cooperate()
    for n, (employer_id, url, apply_url) in enumerate(link_rows, 1):
        from_roles.setdefault(employer_id, []).extend([apply_url, url])
        for link in (apply_url, url):
            if link not in boards:
                boards[link] = _board_of(link)
        await _coop(n)
        await coop()
    employers = await off_turn.scalars_in_slices(
        session, select(Employer).where(Employer.owner == owner).execution_options(populate_existing=True))
    links: dict = {e.id: [None if _circular(e) else e.careers_url, e.website, *from_roles.get(e.id, [])]
                   for e in employers}
    picked: dict[uuid.UUID, tuple[str, dict]] = {}
    claims: dict[tuple, list[Employer]] = {}
    stands = _stand_among(held, [e for e in employers if e.ats_found_by == "probe" and e.ats])
    coop = Cooperate()
    for n, e in enumerate(employers, 1):
        await _coop(n)
        await coop()
        if _settable(e) and (e.ats_found_by != "probe" or e.id not in stands):
            seen = [d for d in (_board_of(u, boards) for u in links.get(e.id, [])) if d]
            pick = best(seen, _gone(e))
            keep = e.ats == (pick or ("",))[0] and ats.complete(e.ats, address(e.board))
            # unchanged is kept as it is, and what a read learned (a system's real tenant) with it
            if pick is not None and not (keep and not ats.complete(*pick)) and (e.ats, address(e.board)) != pick:
                picked[e.id] = pick
        held = picked.get(e.id) or ((e.ats, address(e.board)) if e.ats else None)
        key = board_key(*held) if held else None
        if key is not None:
            claims.setdefault(key, []).append(e)
    denied = losers(claims)
    found: list[uuid.UUID] = []
    cleared: list[uuid.UUID] = []
    let_go: list[tuple[Employer, set[str]]] = []  # each employer that dropped a guess, with the guess's addresses
    for e in employers:
        if e.id in denied:
            if e.id not in picked and _settable(e):  # it holds a board that is not its own
                clear(e, "its board was another employer's too, so its job system will be looked for again")
                cleared.append(e.id)
            continue
        if e.id in picked:
            if e.ats_found_by == "probe" and not _same_board(e, *picked[e.id]):
                let_go.append((e, {a.strip() for a in (e.board_url, e.careers_url) if a}))
                _let_go_of_guess(e)
            _set(e, picked[e.id][0], picked[e.id][1], "link")
            found.append(e.id)
    for e in employers:  # an employer whose system was found before its careers page was kept from it
        learn_careers_url_from_board(e)
    left = set(await flush_changes(session, employers))
    await where.reaim_sites(session, owner, [(e, guess) for e, guess in let_go if e.id not in left])
    return {"found": len(set(found) - left), "cleared": len(set(cleared) - left), **await coverage(session, owner)}


# --- reading careers pages ------------------------------------------------------------------------------------------

_LINK = re.compile(r"""(?:href|src|data-src|action)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_URL = re.compile(r"""https?://[^\s"'<>)]+""")


def links_in(html: str, base: str) -> list[str]:
    """Every link and embedded frame a page names, made whole against its address, plus bare addresses in its
    scripts (careers pages often load their job system's widget from one)."""
    found = [urljoin(base, m) for m in _LINK.findall(html or "")]
    found += _URL.findall(html or "")
    return list(dict.fromkeys(found))


#: What an employer's note begins with when its careers page could not be read, however it failed.
COULDNT_READ = "careers page: couldn't be read"
#: Who refused the server a careers page (`from_pages` returns it): robots.txt asks not to read it, or the site turned
#: the server away (a 403).
BY_ROBOTS, BY_THE_SITE = "robots", "site"


def page_settled(employer: Employer) -> bool:
    """Whether the employer's careers page needs no second look: it was read and names no job system the app knows, or
    robots.txt asks that it not be read (it is not asked again; a site handed to the browser leaves the night's reads
    for good). A page that could not be read for a reason that may pass (the site did not answer, said "not now", or
    answered 403: that settles it only until the host's pause ends, the owner, 2026-12-07) is tried again the next
    night."""
    if employer.fetch_kind == FetchKind.REFUSED:
        return True
    return employer.fetch_kind == FetchKind.CAREERS_PAGE and not (employer.fetch_note or "").startswith(COULDNT_READ)


async def from_pages(session: AsyncSession, owner: str, fetch: Fetcher, limit: int | None = None,
                     only: set | dict | None = None) -> dict:
    """For employers still unknown that have a careers page, read the page (plain HTTP) and take the job system its
    links or frames point at. A page that names no system is noted and not read again; one that could not be read
    because the site did not answer is read again the next night (`page_settled`). One robots.txt asks the server
    not to read is noted as refused (`FetchKind.REFUSED`) and not asked again; one the site itself refused (a 403) is
    noted as not read and asked again after the host's pause ends (the owner, 2026-12-07): `refused` says which, by
    employer id, so the caller can hand its site to the owner's browser (docs/PRD.md 30.3). A board another employer
    holds is not taken from a page unless it carries this employer's name (`taken`). `only` (employer ids) limits it to
    the employers whose site the owner switched on."""
    rows = (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.ats.is_(None), Employer.gated.is_(False),
        Employer.careers_url.is_not(None)).order_by(Employer.name).execution_options(populate_existing=True))).all()
    # a host of a job system read only in the page browser is sent nothing plain (the owner, 2026-11-30; 2.58.5): its
    # employers' pages are the browser look's
    rows = [e for e in rows if not robots_kept.page_only(_site_domain(e.careers_url))]
    rows = _pick([e for e in rows if _settable(e) and not page_settled(e)], only, limit, skip_stopped=True)
    found: dict[uuid.UUID, str] = {}
    refused: dict[uuid.UUID, str] = {}
    held = await held_boards(session, owner)
    # The pages are read with no transaction open. Each employer is written and committed as soon as its page is read
    # (`flush_changes`, then `db.release_if_free`), so a pass that fails later loses none of the pages already read.
    await db.release_if_free(session)

    async def read_one(employer: Employer) -> None:
        try:
            reply = await fetch.get(employer.careers_url)
        except RobotsRefused as exc:
            _refused(employer, str(exc))
            refused[employer.id] = BY_ROBOTS
            return
        except Refused as exc:
            verdict = judge(exc)
            if verdict.no_answer and not isinstance(exc, Rested):
                # the app's own line is down, its own record holds the host, or a scope refused an earlier request of
                # this run (another employer's page, not this one's: gating-data-01): nothing was asked, read again
                return
            if verdict.no_answer or verdict.whose is Whose.OUR_CODE:
                # a rest (a soft limit, PRD 28.5a) or an address the app never reads is no refusal: read again later
                _not_read(employer, str(exc))
                return
            _not_read(employer, str(exc))  # the site's own no holds until the host's pause ends, not for good
            refused[employer.id] = BY_THE_SITE
            return
        except httpx.HTTPError as exc:
            _not_read(employer, str(exc))
            return
        if reply.status_code >= 500 or reply.status_code in NOT_NOW:
            _not_read(employer, f"answered {reply.status_code}")
            return
        seen = [d for d in (_board_of(u) for u in [str(reply.url), *links_in(reply.text, str(reply.url))]) if d]
        pick = best(seen, _gone(employer))
        if pick is None:
            employer.fetch_note = "careers page: names no job system the app knows"
            employer.fetch_kind = FetchKind.CAREERS_PAGE
            return
        if taken(held, employer, *pick):
            employer.fetch_note = "careers page: points at a job system board that is another employer's"
            employer.fetch_kind = FetchKind.CAREERS_PAGE
            return
        _set(employer, pick[0], pick[1], "link")
        key = board_key(*pick)
        if key is not None:
            held.setdefault(key, []).append(employer)
        if employer.fetch_kind == FetchKind.CAREERS_PAGE:  # the page opened this time: the note of the night it did not
            employer.fetch_note = employer.fetch_kind = None
        found[employer.id] = pick[0]

    left: list[uuid.UUID] = []
    for employer in rows:
        await read_one(employer)
        left += await flush_changes(session, [employer])  # a record merged away while its page was read is not written
        await db.release_if_free(session)
    return {"read": len(rows), "found": dict(Counter(s for i, s in found.items() if i not in left)),
            "refused": {i: why for i, why in refused.items() if i not in left}}


#: The mark in an employer's `sources` of when its careers page or board was last asked for and did not give an answer:
#: `{"at": ...}`. The night's limit goes first to the employers asked least lately (`_pick`).
TRIED = "pages_tried"


def _stamp_try(employer: Employer) -> None:
    employer.sources = {**(employer.sources or {}), TRIED: {"at": datetime.now(UTC).isoformat()}}


def _pick(employers: Iterable[Employer], only: Collection | dict | None, limit: int | None,
          *, skip_stopped: bool = False) -> list[Employer]:
    """The employers a night's read takes, `limit` of them: those of `only` when it is given (a dict of employer id to
    place in line ranks them, lowest first), then the one asked least lately (`TRIED`, none first), then by name. An
    employer whose careers host is stopped is left out before the limit when `skip_stopped` (the careers-page read), so
    it takes none of the places; a partial board is not (its job pages are on the job system's host)."""
    rows = [e for e in employers
            if (only is None or e.id in only) and not (skip_stopped and host_stops.stopped_reason(e.careers_url or ""))]
    rows.sort(key=lambda e: (only.get(e.id, len(only)) if isinstance(only, dict) else 0,
                             ((e.sources or {}).get(TRIED) or {}).get("at") or "", e.name))
    return rows[:limit] if limit else rows


def _not_read(employer: Employer, why: str) -> None:
    """The careers page could not be read tonight: say so on the employer; the next night reads it again."""
    employer.fetch_note = f"{COULDNT_READ} ({why[:120]})"
    employer.fetch_kind = FetchKind.CAREERS_PAGE
    _stamp_try(employer)


def _refused(employer: Employer, why: str) -> None:
    """The site refused the server its careers page: say so on the employer, which is not asked again."""
    employer.fetch_note = f"{COULDNT_READ} ({why[:120]})"
    employer.fetch_kind = FetchKind.REFUSED


@functions.tagged(functions.PROBING, explicit=True)
async def complete_boards(session: AsyncSession, owner: str, fetch: Fetcher, limit: int = 20,
                          only: set | dict | None = None) -> dict:
    """For employers whose board address is partial (a link to one job, not to the board), read one of their job pages
    or their careers page and take the whole address its links give (a board's id, a site's name). Only for a
    system the app has a reader for: a whole address is of no use to one it has none for, and its careers page would be
    read every night for nothing, using up the night's `limit`. A whole address another employer holds is not taken
    unless it carries this employer's name (`taken`). `only` (employer ids) limits it to the employers whose site the
    owner switched on. Of the employers wanted the night's `limit` go first to the ones in line first, then to those
    asked least lately (`_pick`)."""
    from app.jobsearch.postings import person_read  # it reads the gates, which read this module

    rows = _pick([e for e in (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.ats.is_not(None), Employer.gated.is_(False)
    ).execution_options(populate_existing=True))).all()
        if e.ats in adapters.ADAPTERS and not ats.complete(e.ats, e.board) and _settable(e)
        and not person_read.is_marked(e)], only, limit)
    links: dict = {}
    for employer_id, url, apply_url in (await session.execute(select(
            Opportunity.employer_id, Opportunity.url, Opportunity.apply_url).where(
            Opportunity.employer_id.in_([e.id for e in rows] or [None])))).all():
        links.setdefault(employer_id, []).extend(u for u in (apply_url, url) if u)
    completed: set[uuid.UUID] = set()
    left: list[uuid.UUID] = []
    held = await held_boards(session, owner)
    await db.release_if_free(session)  # the pages are read with no transaction open, as in `from_pages`
    for employer in rows:
        # Its own job pages on its system first (a link to a job board elsewhere says nothing), then its careers page.
        own = [u for u in links.get(employer.id, []) if (b := _board_of(u)) and b.system == employer.ats]
        for page in [*dict.fromkeys(own[:2]), employer.careers_url]:
            if not page:
                continue
            try:
                reply = await fetch.get(page)
            except (Refused, httpx.HTTPError):
                continue
            seen = [d for d in (_board_of(u) for u in [str(reply.url), *links_in(reply.text, str(reply.url))])
                    if d and d.system == employer.ats and ats.complete(*d)]
            pick = best(seen, _gone(employer))
            if pick is not None and not taken(held, employer, *pick):
                _set(employer, pick[0], pick[1], employer.ats_found_by or "link")
                key = board_key(*pick)
                if key is not None:
                    held.setdefault(key, []).append(employer)
                completed.add(employer.id)
                break
        if employer.id not in completed:
            _stamp_try(employer)  # asked and not completed: the next night's limit goes to the ones not asked lately
        # written and committed now, before the next employer's pages are asked: a later failure loses nothing read
        left += await flush_changes(session, [employer])  # one merged away while its pages were read is not written
        await db.release_if_free(session)
    return {"partial": len(rows), "completed": len(completed - set(left))}


# --- asking the open feeds ------------------------------------------------------------------------------------------


def _site_domain(url: str | None) -> str:
    host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
    return host.removeprefix("www.")


def _names_employer(posting: dict, employer: Employer) -> bool:
    """Whether a posting names the employer (its name or an alias, as a whole word in the posting's own words) or links
    to the employer's own website domain (its address or its apply address)."""
    domain = _site_domain(employer.website)
    for link in (posting.get("url"), posting.get("apply_url")):
        host = _site_domain(link)
        if domain and host and (host == domain or host.endswith("." + domain)):
            return True
    said = " ".join(str(posting.get(k) or "") for k in ("title", "text", "department", "location"))
    said = said.lower()
    names = {n.strip().lower() for n in (employer.name, *(employer.aliases or [])) if n and len(n.strip()) >= 3}
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", said) for n in names)


async def _holds_a_posting_of(fetch: Fetcher, system: adapters.Adapter, board: dict, employer: Employer) -> bool:
    """A board whose feed never names the employer is taken only when it lists a posting, and one of its postings names
    the employer or links to its own website (`_names_employer`): a board of that name with no posting says nothing, and
    one of another company's says it is another's."""
    try:
        listing = await system.read(fetch, board)
    except (adapters.AdapterError, Refused, httpx.HTTPError):
        return False
    return any(_names_employer(p, employer) for p in listing.postings)


#: The mark in an employer's `sources` of the search for its job-system board: `{at, outcome}`. An employer is searched
#: at most once a day (`RETRY`).
SEARCHED = "board_search"
FOUND, AMBIGUOUS, NONE = "found", "ambiguous", "none"
RETRY = timedelta(days=1)
#: `Employer.ats_found_by` for a board a search of the owner's engine named.
SEARCH = "search"


def _searched_lately(employer: Employer, now: datetime | None = None) -> bool:
    at = ((employer.sources or {}).get(SEARCHED) or {}).get("at")
    try:
        return bool(at) and (now or datetime.now(UTC)) - datetime.fromisoformat(at).replace(tzinfo=UTC) < RETRY
    except ValueError:
        return False


def _mark_searched(employer: Employer, outcome: str) -> None:
    employer.sources = {**(employer.sources or {}),
                        SEARCHED: {"at": datetime.now(UTC).isoformat(), "outcome": outcome}}


def _board_from(results: list[dict], employer: Employer, hosts: frozenset[str], avoided: frozenset[str],
                ) -> tuple[str, str | tuple | None]:
    """What the results say of the employer: `(FOUND, (system, parts))` for its one job-system board, `(FOUND, url)`
    for its own careers site, `(AMBIGUOUS, None)` when two different boards or sites fit equally, else `(NONE, None)`.
    A board is taken only when it is the employer's own (`ats.own`), carries its name (`owns`) and is not one it
    let go of (`is_gone`); two employers that both carry it are settled by `from_links` (`losers`) as ever."""
    from app.jobsearch.employers import engine_pick  # it reads the follow-up module, which reads this one

    boards = [b for b in engine_pick.boards_of(results, employer.name, hosts, avoided)
              if ats.own(b.system, b.parts) and owns(employer, b.system, b.parts) and not is_gone(employer, b)]
    if len(boards) > 1:
        return AMBIGUOUS, None
    if boards:
        return FOUND, (boards[0].system, dict(boards[0].parts))
    careers, ambiguous = engine_pick.careers_of(results, employer.name, hosts, avoided, boards=False)
    return (AMBIGUOUS, None) if ambiguous else (FOUND, careers) if careers else (NONE, None)


@functions.tagged(functions.PROBING, explicit=True)
async def find_by_search(session: AsyncSession, owner: str, limit: int | None = None,
                         only: set | None = None) -> dict:
    """Find the job-system board of every employer still unknown (not gated, not set by the owner), after the look at
    its careers page found nothing (`look`: an employer whose look is still to come is left for it), with one search
    of the owner's own engine for '<company> careers' each (docs/PRD.md 32.3e, `fetch/engine_search.py`; the owner,
    2026-12-05: "Why guess? we have search engines"). What a result names is chosen as the card lookup chooses
    (`engine_pick`); a board is recorded as a found board (`_set`, by `search`) and the app's own reads then confirm
    and read it, through the tunnel and at pace; an employer's careers site is recorded where it has none. An employer
    is searched at most once a day. No engine set: nothing is searched and nothing is guessed. A search with no answer
    ends the pass and writes nothing (a failure is no refusal, rest or stop): the employers it did not reach are
    returned as `skipped`, to be asked again another day. `only` (employer ids) limits it to those employers. Returns
    what was found."""
    from app.jobsearch.employers import follow
    from app.jobsearch.fetch import engine_search
    from app.jobsearch.postings import person_read  # it reads the gates, which read this module
    from app.jobsearch.profile import store as profile_store
    from app.sites import avoid

    rows = (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.ats.is_(None), Employer.gated.is_(False)).order_by(Employer.name)
        .execution_options(populate_existing=True))).all()
    rows = [e for e in rows if _settable(e) and (only is None or e.id in only) and not awaiting_look(e)
            and not person_read.is_marked(e) and not _searched_lately(e)]  # a board read like a person is never asked
    rows = rows[:limit] if limit else rows
    found: Counter = Counter()
    skipped: list = []
    address = (await profile_store.current(session, owner)).settings.search_engine_url
    if not rows or not (address or "").strip():
        return {"asked": 0, "found": {}, "skipped": skipped, **await coverage(session, owner)}
    hosts = await follow.job_board_hosts(session, owner)
    avoided = await avoid.hosts(session, owner)
    asked = 0
    for position, employer in enumerate(rows):
        await db.release_if_free(session)  # no transaction is held while the engine is asked
        results = await engine_search.search(address, f"{employer.name} careers")
        if results is None:  # no answer is no conclusion: nothing is written, the rest of the chunk is asked again
            skipped = [e.id for e in rows[position:]]
            break
        asked += 1
        outcome, what = _board_from(results, employer, hosts, avoided)
        if outcome == FOUND and isinstance(what, tuple):
            if {"ats": what[0], "board": _no_confirmed(what[1])} in [
                    {"ats": g.get("ats"), "board": _no_confirmed(g.get("board"))} for g in _gone(employer)]:
                outcome = NONE  # a board let go (`forget`) is never taken again
            else:
                _set(employer, what[0], what[1], SEARCH)
                found[what[0]] += 1
        elif outcome == FOUND and isinstance(what, str):
            learn_careers_url(employer, what, "found by a search of the web")
        _mark_searched(employer, outcome)
        if await flush_changes(session, [employer]) and outcome == FOUND and isinstance(what, tuple):
            found[what[0]] -= 1  # merged away while the engine was asked
        await db.release_if_free(session)  # this employer's outcome is stored now, not with the next one's
    return {"asked": asked, "found": +found, "skipped": skipped, **await coverage(session, owner)}


# --- looking at the employer's own page -------------------------------------------------------------------------------

#: The mark in an employer's `sources` of the look at its careers page (docs/PRD.md 28.2a): `{at, careers_url, found,
#: seen, note}`. It is made once: an employer already looked at is not looked at again, found or not, until its careers
#: address changes or its board is let go (`forget`).
LOOK = "system_look"
#: `Employer.ats_found_by` for a board the look saw on the employer's own page.
LOOKED = "look"
#: The mark in an employer's `sources` of a careers page that crashed the browser's tab (3.0.0): `{day, careers_url}`.
#: A first crash puts the employer off to a later calendar day; a second settles its look with `CRASH_TWICE_NOTE`.
LOOK_CRASH = "system_look_crash"


def forget_look(employer: Employer) -> None:
    """Take away the mark of the look, so the employer gets one new look (its board was let go)."""
    if LOOK in (employer.sources or {}) or LOOK_CRASH in (employer.sources or {}):
        employer.sources = {k: v for k, v in employer.sources.items() if k not in (LOOK, LOOK_CRASH)}


def _crashed_today(employer: Employer) -> bool:
    """Whether the careers page crashed the browser's tab today, on its present address: it waits for a later day."""
    mark = (employer.sources or {}).get(LOOK_CRASH)
    return (bool(mark) and mark.get("careers_url") == employer.careers_url
            and mark.get("day") == owner_today().isoformat())


def looked(employer: Employer) -> bool:
    """Whether the employer has been looked at on its present careers address."""
    mark = (employer.sources or {}).get(LOOK)
    return bool(mark) and mark.get("careers_url") == employer.careers_url


def _look_ban(url: str, employer: Employer | None = None) -> str | None:
    """Why this address is never loaded for a look (a page of a host a runbook keeps for its own browser, of a site
    whose terms deny it, an address that is not public, or a careers page the site already refused the plain read: a
    robots.txt no or a 403 is not got round by opening it in a browser), else None."""
    if employer is not None and employer.fetch_kind == FetchKind.REFUSED:
        return "the site refused the plain read of its careers page"
    host = _site_domain(url)
    if not public_url(url) or not host:
        return "not a public address"
    reg = registry.current()
    if reg.own_browser(url):
        return "its host is read in its own browser"
    if reg.verdict(host) == "forbids":
        return "its host's terms deny it"
    return None


def awaiting_look(employer: Employer) -> bool:
    """Whether a look at the employer's careers page is still to come, so the guess by name waits for it: it has a
    careers page, the page has not been looked at, may be loaded, and its host is not stopped. With no page browser
    installed no look will come, so nothing waits for one."""
    from app.jobsearch.browser import camoufox

    url = employer.careers_url
    return (bool(url) and camoufox.installed() and not looked(employer) and _look_ban(url or "", employer) is None
            and not host_stops.stopped_reason(url or ""))


def _wants_look(employer: Employer, held: set[uuid.UUID]) -> bool:
    """An employer whose job system is unknown, or only a guess by name that is unconfirmed and never held a posting."""
    if not _settable(employer) or employer.gated or not employer.careers_url or looked(employer):
        return False
    if employer.ats is None:
        return True
    return (employer.ats_found_by == "probe" and (employer.board or {}).get("confirmed") is False
            and employer.id not in held)


#: The most one careers page may hold its tab, from asking for it to leaving it. A tab that waits longer (the page
#: browser's drain of the tabs held before it, a load or a scroll that never answers) is let go: the look ends with the
#: browser unavailable (a wait for a tab) or the one page marked (a hang once the tab is held), so one stalled page
#: cannot hold the night's step for hours (the week of nights to 2026-11-28).
PAGE_SECONDS = 300.0


class PageWouldNotLoad(Exception):
    """One page failed to load (a dead host, a name that does not resolve, a site that never answers): the browser is
    there, so this does not end the night's look. The light check says whether our own line is down."""


class PageLetGo(PageWouldNotLoad):
    """One page held its tab for `PAGE_SECONDS` and was let go. Two in a row, with no page answering between, end the
    pass as a wedged browser (2.58.4, PRD 28.2a)."""


@functions.tagged(functions.CAREERS_LOOKS, explicit=True)
async def _page_of(url: str) -> tuple[str, list[str], str | None, str, int]:
    """The careers page in a tab of the shared page browser (Camoufox), loaded and scrolled at the natural pace, a
    cookie banner's accept the only click: (the address it ended on, the addresses its network calls went to, the
    refusal if a bot check stayed or the site refused, its HTML, the page's status). Nothing is filled or submitted.
    The whole of it, the wait for a tab included, is held to `PAGE_SECONDS`. Raises BrowserUnavailable when no
    tab came in time, and PageWouldNotLoad when one page hung while loading, scrolling or being read (2.58.4)."""
    import random

    from app.jobsearch.browser import camoufox
    from app.jobsearch.browser import code as bc
    from app.jobsearch.browser import reader as br
    from app.jobsearch.fetch import groups, natural

    step = ["asking the page browser for a tab"]  # what the page waits on, for the line the log keeps if it stalls
    host = br.host_of(url) or url
    try:
        async with asyncio.timeout(PAGE_SECONDS):
            # one site of a job system at a time, whoever loads it (the page lease: the owner, 2026-11-24)
            async with groups.page_turn_lease(host), camoufox.shared().tab(host) as (driver, tab):
                step[0] = "loading the page"
                try:
                    went = await driver.navigate(tab, url)
                except bc.PageCrashed:
                    raise  # the page's own failure, told apart from one that would not load (3.0.0)
                except bc.BrowserUnavailable as exc:
                    raise PageWouldNotLoad(str(exc)) from exc
                if went.check == camoufox.STAYS:
                    return went.url or url, [], "a bot check stayed", "", went.status
                rng = random.Random()
                step[0] = "scrolling the page"
                try:
                    for fraction, pause in natural.dwell_steps(rng, registry.natural_for(host)):
                        if await driver.scroll(tab, fraction, rng):
                            break
                        await bc.sleep(pause)
                except bc.BrowserUnavailable as exc:  # the page is read all the same
                    log.info("a careers page could not be scrolled (%s): it is looked at as it is", exc)
                step[0] = "reading the page's HTML"
                html = await driver.evaluate(tab, "document.documentElement.outerHTML.slice(0, 2000000)")
    except TimeoutError:
        log.warning("the look at a careers page of %s was let go after %.0f seconds, waiting on: %s; its tab is closed",
                    host, PAGE_SECONDS, step[0])
        use.note("let_go")
        held = f"a careers page of {host} held its tab over {PAGE_SECONDS:.0f} seconds ({step[0]})"
        if step[0] == "asking the page browser for a tab":
            raise bc.BrowserUnavailable(held) from None  # no tab came: the browser is what is stuck
        raise PageLetGo(held) from None  # a tab was held: this one page hung, the browser is there
    status = went.status
    if went.check == camoufox.CLEARED and status in (401, 403, 429):
        status = 0  # a check that cleared by itself is no refusal (CLAUDE.md, 2026-11-20; 2.58.5)
    if status in (401, 403, 429):
        return went.url or url, [], f"answered {status}", "", status
    return went.url or url, [a.url for a in went.answers], None, str(html or ""), status


async def _own_line_down(url: str) -> bool:
    """After a page that would not load: the light check (docs/PRD.md 28.5e), one connection to the host's web port,
    says whether it is the host or our own line. True when our own line is down."""
    from app.jobsearch.fetch import light_check

    fetch = polite.make()
    try:
        return (await light_check.after(fetch, url)).kind == light_check.OWN
    finally:
        await fetch.close()


def _pace_known(host: str) -> bool:
    """Whether the host's pace is known: a host whose is not is never loaded (`look`)."""
    try:
        polite.pace_of(host)
    except registry.RunbookUnavailable:
        return False
    return True


def _what_was_seen(employer: Employer, urls: list[str]) -> tuple[tuple[str, dict], str] | None:
    """The board the addresses name most, and the first address that named it."""
    boards = [(d, u) for u in urls if (d := _board_of(u))]
    pick = best([d for d, _u in boards], _gone(employer))
    if pick is None:
        return None
    return pick, next(u for d, u in boards if (d.system, dict(d.parts)) == (pick[0], pick[1]))


async def _page_gap(session: AsyncSession, owner: str, url: str) -> float:
    """Reserve the next page load of the careers page's domain and say how many seconds to wait before it: the natural
    pace of the domain's read group (`browser/items.page_turn`: a gap, a break every few pages, never under the
    domain's runbook or added pace), whoever loaded the domain's last page. Reserved in a session of its own and
    committed, so nothing is held open while the caller sleeps; inside a savepoint (no release), in the caller's."""
    from app.jobsearch.browser import items
    from app.jobsearch.browser import reader as br

    domain = br.domain(url)
    if not domain:
        return 0.0
    if db.can_release(session):
        await db.release(session)
        async with db.session_factory()() as own:
            wait = await items.page_turn(own, owner, domain, datetime.now(UTC))
            await own.commit()
        return wait
    return await items.page_turn(session, owner, domain, datetime.now(UTC))


async def _wanting_look(session: AsyncSession, owner: str, only: Collection[uuid.UUID] | None = None) -> list[Employer]:
    """The employers whose careers page wants a look (`_wants_look`), by name; `only` limits them to those."""
    rows = (await session.scalars(select(Employer).where(
        Employer.owner == owner, Employer.gated.is_(False), Employer.careers_url.is_not(None))
        .order_by(Employer.name).execution_options(populate_existing=True))).all()
    rows = [e for e in rows if only is None or e.id in only]
    held_posting = await _held_postings(session, owner, [e for e in rows if e.ats_found_by == "probe"])
    return [e for e in rows if _wants_look(e, held_posting) and not _crashed_today(e)]


async def count_wanting_look(session: AsyncSession, owner: str) -> int:
    """How many employers still want a look at their careers page now: the ones `look` would load (it makes no look
    for a banned address or a stopped host). Read only."""
    return sum(1 for e in await _wanting_look(session, owner)
               if _look_ban(e.careers_url or "", e) is None and not host_stops.stopped_reason(e.careers_url or ""))


async def look(session: AsyncSession, owner: str, limit: int | None = None, only: set | dict | None = None,
               go_on: Callable[[], Awaitable[bool]] | None = None) -> dict:
    """For employers whose job system is unknown (or only a guess by name, unconfirmed, that never held a posting), open
    the careers page in the shared Camoufox and take the job system the page shows: the links and frames in it and the
    hosts its own network calls went to, matched against the job systems the registry knows (`_board_of`). A board seen
    sets the system, found by `look`, ahead of a guess by name, never over the owner's word, and never a board another
    employer holds (`taken`).

    A look is made once (`LOOK` in the employer's `sources`, with where it was seen: the address and its host and path),
    found or not, and made again only when the careers address changes or the board is let go (`forget`). A page of a
    host a runbook keeps for its own browser, of a site whose terms deny it, or of a stopped host is not loaded; a bot
    check or a refusal is the host's (`host_stops`) and no look is made. It follows the natural pace and fills or
    submits nothing. `only` limits it to those employers. Returns how many were looked at and how many found one,
    `skipped` (the ids of the employers it did not look at, which wait for something that will change; only when there
    are some), and `ended` ("unavailable" or "line_down") when the page browser or our own line stopped the pass early:
    the catch-up's loop ends there and the next schedule pass starts it again (`missions/catch_up.py`,
    `keep_looking`). `only` given as a dict (employer id to its place in line, lowest first) also puts the employers in
    that order before `limit` is applied, those it does not rank after the ranked ones by name: the night asks for the
    employers of the most held roles first (`waiting.of_held_roles`). `go_on`, when given, is asked before each employer
    and again after the wait for its page; a False ends the pass there (the look in flight is finished, nothing new
    begins), so a caller whose hours end can stop it between two employers."""
    from app.jobsearch.browser import camoufox
    from app.jobsearch.browser import code as bc
    from app.jobsearch.fetch import groups

    out: dict[str, Any] = {"looked": 0}
    if not camoufox.installed():
        return {**out, "found": {}}
    rows = await _wanting_look(session, owner, only)
    if isinstance(only, dict):
        rows = sorted(rows, key=lambda e: only.get(e.id, len(only)))  # stable: the unranked stay by name
    wanting = rows
    if limit:  # an employer whose host is stopped, or has no known pace, is not looked at: it takes none of the places
        rows = [e for e in rows if not host_stops.stopped_reason(e.careers_url or "")
                and _pace_known(_site_domain(e.careers_url))][:limit]
    held = await held_boards(session, owner)
    found: Counter = Counter()
    moved: list[tuple[Employer, set[str]]] = []
    loaded_at: dict[str, float] = {}  # when this pass last loaded a page of each host (its pace holds between two)
    let_go_run = 0  # pages let go in a row, no page answering between: the second ends the pass (a wedged browser)
    settled: set = set()  # the employers whose look is decided: looked at, would-not-load, or banned (marked LOOK)
    for employer in rows:
        if go_on is not None and not await go_on():
            break
        began = time.monotonic()
        await db.release_if_free(session)
        # One line per look, whichever way it ended (the `finally`): where a look's minutes go (PRD 28.2a). Host only.
        tm = {"outcome": "stopped", "gap": 0.0, "load": 0.0, "db": time.monotonic() - began}
        url = employer.careers_url or ""
        host = _site_domain(url)
        try:
            mark: dict = {"at": datetime.now(UTC).isoformat(), "careers_url": employer.careers_url, "found": False}
            if why := _look_ban(url, employer):
                tm["outcome"] = "ban"
                mark["note"] = f"not looked at: {why}"
            elif host_stops.stopped_reason(url):
                continue  # a stopped host's page is not loaded, and no look is made: it waits for the stop to end
            else:
                try:
                    floor = polite.pace_of(host) - (time.monotonic() - loaded_at.get(host, -1e9))
                except registry.RunbookUnavailable:
                    tm["outcome"] = "no_pace"
                    continue  # a host whose pace is not known is not loaded
                # The natural pace of the domain (45-150 s, a break every few pages), kept in its `BrowserDomain` row so
                # the browser's queue, Launch, another pass and this one all space their pages by it. Another domain is
                # a group of its own: employers of different domains wait on each other for nothing beyond the
                # browser's own 5-12 s gap, so no time is lost. The wait is slept with no transaction open.
                moment = time.monotonic()
                wait = max(await _page_gap(session, owner, url), floor)
                tm["db"] += time.monotonic() - moment
                if wait > 0:
                    tm["gap"] = wait
                    await bc.sleep(wait)
                    if go_on is not None and not await go_on():  # the hour ended while this page waited its turn
                        tm["outcome"] = "stopped"
                        break
                loaded_at[host] = time.monotonic()
                asked = time.monotonic()
                try:
                    ended, calls, refused, html, status = await _page_of(url)
                except PageWouldNotLoad as exc:
                    tm["load"] = time.monotonic() - asked
                    tm["outcome"] = "would_not_load"
                    use.note("would_not_load")
                    # One page that would not load: the employer is marked, the light check says whether our own line
                    # is down (it ends the pass), and the look goes on (the review of 2026-12-01, gating-data-02).
                    log.info("a careers page of %s would not load: %s", host, exc)
                    ends = False
                    if isinstance(exc, PageLetGo):
                        let_go_run += 1
                        ends = let_go_run > 1  # the second ends the pass, marked like the first (2.58.5)
                        if ends:
                            tm["outcome"] = "unavailable"
                            out["ended"] = "unavailable"
                            log.info("the look at careers pages ends: two pages in a row were let go")
                    if not ends and await _own_line_down(url):
                        tm["outcome"] = "line_down"
                        out["ended"] = "line_down"
                        log.info("the look at careers pages ends: our own line is down")
                        break
                    mark["note"] = f"the page would not load ({str(exc)[:120]})"
                    employer.sources = {**(employer.sources or {}), LOOK: mark}
                    moment = time.monotonic()
                    await flush_changes(session, [employer])
                    await db.release_if_free(session)
                    tm["db"] += time.monotonic() - moment
                    settled.add(employer.id)
                    if ends:
                        break
                    continue
                except groups.TurnTimeUp as late:  # the job system's page lease did not come: no look, one comes later
                    tm["load"] = time.monotonic() - asked
                    tm["outcome"] = "not_now"
                    log.info("a careers page of %s waits for its job system's page lease: %s", host, late)
                    continue
                except bc.PageCrashed as crash:
                    # The page crashed the tab; the browser is there. Never a refusal, no stop. A first crash waits for
                    # a later calendar day, a second settles this employer's look (the browser queue's two-crash rule).
                    tm["load"] = time.monotonic() - asked
                    tm["outcome"] = "crashed"
                    log.info("a careers page of %s crashed the browser's tab: %s", host, crash)
                    if (employer.sources or {}).get(LOOK_CRASH, {}).get("careers_url") == employer.careers_url:
                        mark["note"] = bc.CRASH_TWICE_NOTE
                        employer.sources = {**(employer.sources or {}), LOOK: mark}
                        settled.add(employer.id)
                    else:
                        employer.sources = {**(employer.sources or {}), LOOK_CRASH: {
                            "day": owner_today().isoformat(), "careers_url": employer.careers_url}}
                    moment = time.monotonic()
                    await flush_changes(session, [employer])
                    await db.release_if_free(session)
                    tm["db"] += time.monotonic() - moment
                    continue
                except bc.BrowserUnavailable as exc:
                    tm["load"] = time.monotonic() - asked
                    tm["outcome"] = "unavailable"
                    out["ended"] = "unavailable"
                    log.info("the look at careers pages ends: %s", exc)
                    break
                tm["load"] = time.monotonic() - asked
                let_go_run = 0
                if refused:
                    tm["outcome"] = "refused"
                    use.note("refused")
                    answered = _site_domain(ended) or host  # a redirect's refusal is the host that answered (3.0.0)
                    # the page's own status (a 429 is a 429, not a 403), and a bot check only when one stayed
                    if status == 429 and refused != "a bot check stayed":
                        # a rate limit is a rest for a day, counted toward no stop for good (2.58.5)
                        await host_stops.record_fetch_rest(answered, f"{host}: {refused}")
                        continue
                    await host_stops.record_fetch_refusal(
                        ended or url, status if status in (401, 403) else 403, f"{host}: {refused}",
                        via="camoufox" if refused == "a bot check stayed" else None)
                    continue
                if status >= 500 or status in NOT_NOW:  # down or "not now": no look was made, one comes later
                    tm["outcome"] = "not_now"
                    continue
                await host_stops.record_fetch_success(url, 200)
                out["looked"] += 1
                use.note("looks")
                use.note("look_s", time.monotonic() - asked)
                tm["outcome"] = "none"
                seen = _what_was_seen(employer, [*calls, ended, *links_in(html, ended)])
                if seen is None:
                    mark["note"] = "the page names no job system the app knows"
                elif taken(held, employer, *seen[0]):
                    mark["note"] = "the page points at a job system board that is another employer's"
                else:
                    (system, board), source = seen
                    if employer.ats_found_by == "probe" and employer.ats and not _same_board(employer, system, board):
                        moved.append((employer, {a.strip() for a in (employer.board_url, employer.careers_url) if a}))
                        _let_go_of_guess(employer)
                    _set(employer, system, board, LOOKED)
                    part = urlsplit(source)
                    mark.update(found=True, seen={"system": system, "host": part.hostname, "path": part.path,
                                                  "url": source[:500]})
                    if key := board_key(system, board):
                        held.setdefault(key, []).append(employer)
                    found[system] += 1
                    use.note("found")
                    tm["outcome"] = "found"
            employer.sources = {**(employer.sources or {}), LOOK: mark}
            moment = time.monotonic()
            await flush_changes(session, [employer])
            await db.release_if_free(session)  # the look is stored now: a later failure of the pass does not lose it
            tm["db"] += time.monotonic() - moment
            settled.add(employer.id)
        finally:
            if app_settings.settings.debug:  # a timing line for the maintainer: debug mode only
                log.info("employer.look host=%s outcome=%s gap_s=%.1f load_s=%.1f db_s=%.1f", host, tm["outcome"],
                         tm["gap"], tm["load"], tm["db"])
    await where.reaim_sites(session, owner, moved)
    # Not looked at, and waiting for something that will change (a stopped host, a refusal, a "not now" answer, a host
    # with no known pace, or the pass ending early): `skipped`, so a caller does not count them as looked. Only said
    # when there are some.
    reported = list(dict.fromkeys(e.id for e in [*rows, *(wanting[:limit] if limit else [])]))
    skipped = [i for i in reported if i not in settled]
    return {**out, "found": dict(found), **({"skipped": skipped} if skipped else {})}


async def coverage(session: AsyncSession, owner: str) -> dict:
    """How many employers are on each system, and how many of them the app can read by feed, by pages, or not yet."""
    grouped = (await session.execute(select(Employer.ats, func.count()).where(Employer.owner == owner).group_by(
        Employer.ats).order_by(func.min(literal_column(f"{Employer.__tablename__}.rowid"))))).all()
    by: Counter = Counter()
    for k, n in grouped:  # '' and NULL are both "unknown"; first appearance is kept for ties
        by[k or "unknown"] += n
    total = sum(by.values())
    systems = [{"ats": k, "label": ats.label(None if k == "unknown" else k), "how": ats.how(k), "employers": n}
               for k, n in by.most_common()]
    how = Counter()
    for s in systems:
        how[s["how"]] += s["employers"]
    return {"employers": total, "systems": systems,
            "by_how": {k: how.get(k, 0) for k in ("feed", "pages", "hard", "unknown")}}
