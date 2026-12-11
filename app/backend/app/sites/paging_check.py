"""What the Check proves of a site's paging and of its search, and the way the site is scanned (docs/PRD.md 29.2; the
owner, 2026-12-01: "I think reading 10 to make sure you've got it makes sense. I think there should also be a point to
check how paging works, since that helps to determine if we rely on search or a title scan - right?").

Pure: no network, no database. `site_check` reads the site (`skills.run_recipe(trace=)`) and hands what the read noted
(`skills.Trace`) to the functions here, which say:
- the way the site is scanned (`way`): `search`, the user's title words go in the site's own search; or `list`, the
  whole list is read and the title screen (docs/PRD.md 30.3a) picks. The recipe's `{phrase}` blank is the record of it;
- whether paging works (`paging`) and whether the list's end was reached (`ended`);
- whether the site's own search narrows the list (`narrows`);
- the findings those make (`findings`): each a fixed sentence, the numbers in its detail, so the same fault reads the
  same every round; and the one Activity sentence (`said`).
"""

from typing import Any

from app.jobsearch.adapters._common import PAGE_REPEATED, TIME_RAN_OUT

#: The count may be off by this fraction of what the item expected, or by this many, whichever is larger.
COUNT_TOLERANCE = 0.10
COUNT_SLACK = 2

SEARCH = "search"
LIST = "list"

#: How paging went.
PAGED = "paged"
ONE_PAGE = "one page"
REPEATS = "repeats"
STOPS_EARLY = "stops early"
NOT_WALKED = "not walked"
#: How the read ended.
END = "end"
TIME = "time"
NOT_REACHED = "not reached"

#: The findings' words: fixed sentences with no number in them (the detail carries the numbers).
PAGING_REPEATS = "Paging does not work"
PAGING_STOPS_EARLY = "Paging stops early"
SEARCH_DOES_NOT_NARROW = "The site's search does not narrow the list"
WHATS = (PAGING_REPEATS, PAGING_STOPS_EARLY, SEARCH_DOES_NOT_NARROW)


def tolerance(expected: int) -> float:
    return max(COUNT_SLACK, COUNT_TOLERANCE * expected)


def way(parsed: Any) -> str:
    """How the site is scanned: `search` for a request or embedded recipe with a `{phrase}` blank (the user's title
    words go in the site's own search, filled each night), `list` for every other recipe (the whole list is read and
    screened by title)."""
    if getattr(parsed, "kind", None) in ("request", "embedded") and "phrase" in set(parsed.blanks()):
        return SEARCH
    return LIST


def paging(parsed: Any, trace: Any, listing: Any) -> dict:
    """`{"paging", "ended"}` of a read: how paging went (`repeats`, `stops early`, `paged`, `one page`, or `not walked`
    for a recipe whose paging is not read here) and how the read ended (`end`, `time`, `not reached`)."""
    note = getattr(listing, "note", None) or ""
    if trace is None or not trace.pages or getattr(parsed, "kind", None) not in ("request", "embedded", "list_page"):
        how = NOT_WALKED
    elif PAGE_REPEATED in note or (len(trace.pages) > 1 and trace.pages[1][0] and not trace.pages[1][1]) or (
            trace.past_rows and not trace.past_short):
        how = REPEATS
    elif trace.past_short:
        how = STOPS_EARLY
    elif len(trace.pages) > 1 and trace.pages[1][1] > 0:
        how = PAGED
    elif trace.ended or getattr(parsed, "page", 1) is None:
        how = ONE_PAGE
    else:
        how = NOT_WALKED
    ended = END if trace is not None and trace.ended else TIME if TIME_RAN_OUT in note else NOT_REACHED
    return {"paging": how, "ended": ended}


def narrows(search_ids_p1: list, search_total: int, search_ended: bool, plain_ids_p1: list, plain_p1_full: bool,
            expected: int | None) -> bool | None:
    """Whether the site's own search narrows the list: False when the search's first page holds the very postings the
    blank search's does; True when the search ended with fewer postings than the page says the list holds, or with fewer
    than one full unfiltered page; None when the two cannot tell."""
    if search_ids_p1 and plain_ids_p1 and set(search_ids_p1) == set(plain_ids_p1):
        return False
    if not search_ended:
        return None
    if expected is not None and search_total < expected - tolerance(expected):
        return True
    if plain_p1_full and search_total < len(plain_ids_p1):
        return True
    return None


def findings(way_: str, how: str, narrowed: bool | None, page_size: int | None, page_rows: int | None) -> list[dict]:
    """The findings paging and the search make, each `{what, detail}` as `site_check._finding` makes them: paging that
    repeats the first page, paging that stops short of the recipe's page size, a search that does not narrow. Nothing
    else is a finding: not a long list, not an unknown narrowing, not a recipe whose paging was not walked."""
    out: list[dict] = []
    if how == REPEATS:
        out.append({"what": PAGING_REPEATS,
                    "detail": "page 2 repeated page 1 (the site ignores the recipe's page number)"})
    elif how == STOPS_EARLY:
        out.append({"what": PAGING_STOPS_EARLY,
                    "detail": f"the site gives {page_rows} a page, not the recipe's {page_size}"})
    if way_ == SEARCH and narrowed is False:
        out.append({"what": SEARCH_DOES_NOT_NARROW, "detail": "read the whole list and let the title screen pick"})
    return out


def said(scan: dict | None) -> str:
    """The one Activity sentence of the way a site is scanned, with no count in it; empty when nothing was recorded."""
    if not scan:
        return ""
    narrowed: dict[Any, str] = {True: "; it narrows the list", False: "; it does not narrow the list"}
    paged = {PAGED: "; paging works", ONE_PAGE: "; the list is one page", REPEATS: "; paging does not work",
             STOPS_EARLY: "; paging stops early"}
    if scan.get("way") == SEARCH:
        text = "Scanned by the site's search" + narrowed.get(scan.get("narrows"), "")
    else:
        text = "Scanned by title scan of the whole list"
    return text + paged.get(str(scan.get("paging")), "")
