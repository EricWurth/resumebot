"""A marked board is read like a person in the page browser (the owner, 2026-11-29: "keep ... on overall, make the
improvements to the API process you think will help. I meant you can switch the sites you just tested to use the new
method you just created. Then you will have some workdays using the new browser process. some using the API.").

**Every board of a page-only job system** (its reader's `page_only`, 2026-11-30) is read so, marked or not; for those
no plain request of any kind goes to the host (no feed, no description, no listed-check, no lookup).

**The mark.** Any other employer is marked "read this board like a person" by a fact kept with its others
(`Employer.sources["read_like_person"]`, `{"at": ...}`): set and cleared through the owner's action
`employer.person_read` (`owner_actions/writes.py`), never by research, the scout or a screen. A mark on an employer
whose job system has no way to be read so (its reader gives no `person_page`) does nothing: it is read through its feed
as any board is. An employer that is neither marked nor of a page-only job system is not touched by any of this.

**The read.** In the night's board read (`index._read`), in place of that board's feed read, inside the same turn of its
job system: `browser/recipes/person.py` opens the board's page in the page browser, types the owner's target-title
words in the site's own search box (one phrase for each target-title group, as the owner wrote it: the group's first
example title, else its name) and opens at most a few new postings by click (the module says how many, how long). The
postings it listed come back as the feed would give them (the job system's reader says each row's id and address:
`person_posting`), the opened ones with their text; the listing is marked truncated and as a search, so nothing is
closed and no empty board is claimed (a read of some of the board speaks for none it did not list). Then the board is
left and a person's gap, 60 to 120 seconds, passes before the next board's turn.

**What the app asks of a marked board:** the page loads of a person's visit. No feed request, no lookup, and no
robots.txt ask beyond the kept copy (`Fetcher.allows`). A refusal ends the board for the night, counted as any is, and
is not tried again.

Services flush; the profile and the index are asked in readers' sessions of their own, before any tab is opened."""

import logging
import random
from typing import Any
from urllib.parse import urlsplit

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.adapters._ask import Asked
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.fetch.polite import Fetcher, Refused, Rested, timeup
from app.jobsearch.gating import title_screen
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.models import Employer
from app.jobsearch.postings import board_log
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import clock, functions
from app.sites import skills
from app.timeutil import utc_now

log = logging.getLogger(__name__)

#: The key of the mark among an employer's `sources`.
MARK = "read_like_person"
#: How long the visit waits after a board before the next marked board's turn (seconds).
GAP = (60.0, 120.0)


def is_marked(employer: Employer) -> bool:
    """Whether this employer's board is read like a person: every board of a job system read only in the page browser
    (its reader's `page_only`, the owner, 2026-11-30: "move them all to browser based reads tonight."), and a board of
    any other system the owner marked."""
    if page_only(employer):
        return True
    return isinstance((employer.sources or {}).get(MARK), dict)


def page_only(employer: Employer) -> bool:
    """Whether the employer's job system is read only in the page browser: nothing plain is ever sent to its board."""
    return bool(getattr(adapters.ADAPTERS.get(employer.ats or ""), "page_only", False))


def set_mark(employer: Employer, on: bool) -> None:
    """Mark (or unmark) the employer. The caller commits."""
    sources = {k: v for k, v in (employer.sources or {}).items() if k != MARK}
    if on:
        sources[MARK] = {"at": utc_now().isoformat()}
    employer.sources = sources


def page_of(employer: Employer) -> tuple[skills.PageRecipe, str | None, Any] | None:
    """The page a marked board is read by, its job system's reader that made it, and the selector of the count the
    site says it found (or None): None when the employer is not marked, or its job system's reader says no page for the
    board (it has no `person_page`, the board has no address to open, or the recipe is no valid page recipe)."""
    return page_for(employer) if is_marked(employer) else None


def page_for(employer: Employer) -> tuple[skills.PageRecipe, str | None, Any] | None:
    """`page_of` whether or not the employer is marked: whether its board could be read so."""
    adapter = adapters.ADAPTERS.get(employer.ats or "")
    data = _page_data(adapter, employer.board or {})
    return (data[0], data[1], adapter) if data else None


def recipe_of(adapter: Any, board: dict) -> skills.PageRecipe | None:
    """The page a job system's reader says a person sees of a board, or None when it says none."""
    data = _page_data(adapter, board)
    return data[0] if data else None


def _page_data(adapter: Any, board: dict) -> tuple[skills.PageRecipe, str | None] | None:
    make = getattr(adapter, "person_page", None)
    if not callable(make):
        return None
    try:
        data: Any = make(board)
        return (skills.parse_page(data["recipe"]), data.get("count")) if data else None
    except (ValueError, KeyError, adapters.AdapterError):
        return None


def terms_of(criteria: Any) -> list[str]:
    """The words typed in the site's search box: one phrase for each of the owner's target-title groups, as the owner
    wrote it (the group's first example title, else its name), each once."""
    return criteria.search_phrases(first_only=True)


async def _gap(fetch: Fetcher, rng: random.Random) -> None:
    """A person leaves the board and takes a moment before the next one's turn (not when the night's time is out)."""
    from app.jobsearch.browser import code as bc  # (the browser's modules import this one's, so they are loaded late)

    if not timeup(fetch):
        with clock.wait("page_gap"):  # a person's moment between boards: the owner's pace, not work
            await bc.sleep(rng.uniform(*GAP))


async def _calm_rest(url: str, adapter: Any, refusal: Refused) -> None:
    """A calm job system's board was refused in the page browser: it counts toward the rest of the whole system when
    three different boards are refused in a row (`groups.calm_refused`; with no plain request sent to a page-only
    system, a page refusal is the only kind there is). Raises `Rested` then, as a plain refusal does."""
    host = urlsplit(url).hostname or ""
    group = groups.group_of_host(host)
    if not getattr(adapter, "calm", False) or not groups.calm_refused(group, host_stops.scope_key(url)):
        return
    rest = (f"{host_stops.rest_subject(host)}: {groups.CALM_BOARDS_TO_REST} different boards refused in a row "
            f"({refusal}), so it is {host_stops.REST_WORDS}")
    await host_stops.record_fetch_rest(host, rest)
    raise Rested(rest) from refusal


def row_place(adapter: Any, row: dict) -> str | None:
    """The place a results row shows, else the place its link's path names (`Adapter.link_place`). "N Locations" and the
    like are the gate's to call unclear; a row with neither place is read as now."""
    if shown := (row.get("location") or "").strip():
        return shown
    link_place = getattr(adapter, "link_place", None)
    got = link_place(row.get("href")) if callable(link_place) else None
    return got if isinstance(got, str) else None


async def read(fetch: Fetcher, employer: Employer, rng: random.Random | None = None) -> Listing | None:
    """The board's read like a person (`_visit`), in one time span of the night's ledger (`work/clock.py`)."""
    with clock.span(functions.READING_SITES):
        return await _visit(fetch, employer, rng)


async def _visit(fetch: Fetcher, employer: Employer, rng: random.Random | None = None) -> Listing | None:
    """Read the marked employer's board like a person and give what it listed as a listing. None when the read was not
    begun (the night's time ran out before the browser's turn, or the page browser is not there): the board waits for
    the next night. Raises `Refused` for a refusal (the board is stopped as any refusal stops it) and
    `adapters.AdapterError` when the page is not the shape the visit needs."""
    from app.jobsearch.browser import code as bc
    from app.jobsearch.browser.recipes import page_run, person

    found = page_of(employer)
    if found is None:
        return None
    recipe, count, adapter = found
    board, owner = dict(employer.board or {}), employer.owner
    rng = rng or random.Random()
    from app.jobsearch.postings import site_reads  # the known-text question is the page reads' own

    async with db.read_session_factory()() as reader:
        profile = await profile_store.current(reader, owner)
    criteria = profile.criteria
    place_screen = PlaceScreen.of(profile)

    def place_of_row(row: dict) -> str | None:
        return row_place(adapter, row)

    shape = adapter.person_posting

    def ext_id_of(row: dict) -> str | None:
        fixed = shape(board, row)
        return fixed["ext_id"] if fixed else None

    try:
        visit = await person.read(
            recipe, terms_of(criteria), fetch=fetch, title_words=title_screen.for_criteria(criteria),
            known_text=site_reads._known_text(owner, employer.id), ext_id_of=ext_id_of, count=count, rng=rng,
            employer8=board_log.employer8(employer.id), group=groups.group_of(employer.ats, None),
            place_screen=place_screen, place_of_row=place_of_row)
    except (page_run.NotBegun, bc.BrowserUnavailable) as exc:
        board_log.write(logging.INFO, "board.not_begun", employer8=board_log.employer8(employer.id),
                        job_system=employer.ats or "", reader="page", why=str(exc)[:120])
        return None
    except skills.SkillError as exc:
        await _gap(fetch, rng)
        raise adapters.AdapterError(str(exc), exc.status) from exc
    except Refused as exc:
        await _gap(fetch, rng)
        await _calm_rest(recipe.url, adapter, exc)
        raise
    if visit.refusal is not None:
        # refused after rows were listed (2.58.1): what was read is stored and the refusal counts as any does
        await _gap(fetch, rng)
        try:
            await _calm_rest(recipe.url, adapter, visit.refusal)
        except Rested:  # the system's rest is recorded: the rows read before it are kept all the same
            pass
    else:
        groups.calm_read(groups.group_of(employer.ats, None))  # a board read through: the refusals in a row forgotten
        await _gap(fetch, rng)
    postings = []
    for row in visit.rows:
        fixed = shape(board, row)
        if fixed is None:
            continue
        posting = _posting(raw=row, title=row["title"], location=row.get("location"), apply_url=None,
                           posted=row.get("posted"),
                           **{k: v for k, v in fixed.items() if k in ("ext_id", "url", "work_mode")})
        if row.get("text"):
            posting["text"] = row["text"]
        postings.append(posting)
    said = "; ".join(x for x in (
        f"read like a person: {visit.searches} searches, {visit.opened} postings opened",
        f"{visit.outside} outside your places" if visit.outside else None, *visit.found, visit.off) if x)
    listing = Listing(postings, truncated=True, note=said[:500], requests=visit.searches + visit.opened + 1,
                      asked=Asked(new_only=True, searched=True))
    listing.reader = f"page:{employer.ats}"  # type: ignore[attr-defined]  # who read it (`index.store`'s `reader`)
    return listing
