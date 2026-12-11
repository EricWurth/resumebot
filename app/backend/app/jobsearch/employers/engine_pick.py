"""Which result of a search of the owner's own engine is an employer's own site (docs/PRD.md 32.3, 32.3e). The one place
that chooses, for the card lookup (`postings/card_lookup.py`: a role with no link) and for the search for an employer's
job-system board (`resolve.find_by_search`).

A result counts only when it is a public address, not on a host the owner avoids, and its host (or its job-system
board's name) holds the company's name. Never a job board, aggregator or recruiter (`is_board_link`). A job
system's board is the employer's only when its name holds the company's. Two different sites that fit equally are
ambiguous: nothing is learned."""

import re

from app.jobsearch import ats
from app.jobsearch.address import is_board_link
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import follow as employer_posting
from app.sites import avoid
from app.sites.skills import public_url

SHORTEST_NAME = 3


def compact(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def names_of(name: str) -> list[str]:
    """The compact forms of the company's name a result's host must hold one of."""
    return [n for n in dict.fromkeys((compact(employers.key_of(name)), compact(name))) if len(n) >= SHORTEST_NAME]


def _board_parts(link: str) -> str:
    named = ats.parse(link)
    return compact(" ".join(str(v) for v in named.board.parts.values())) if named and named.board else ""


def _fit(result: dict, names: list[str]) -> str | None:
    """`host` when the result's host (or its job-system board's name) holds the company's name, else None. A page title
    is never enough: a result on a site that merely talks about the company is not the company's own."""
    host = compact(avoid.host_of(result["url"]) or "")
    board = _board_parts(result["url"])
    return "host" if any(n in host or n in board for n in names) else None


def candidates(results: list[dict], company: str, hosts: frozenset[str], avoided: frozenset[str],
               ) -> list[tuple[dict, str]]:
    """The results that may be the employer's own site, in the engine's order, each with how it fits."""
    names = names_of(company)
    found = []
    for result in results:
        link = result["url"]
        if not public_url(link) or avoid.on_list([link], avoided) or (fit := _fit(result, names)) is None:
            continue
        named = ats.parse(link)
        if named and named.board:  # a job system's board is this employer's only when its name holds the company's
            if fit != "host":
                continue
        elif is_board_link(link, hosts):
            continue
        found.append((result, fit))
    return found


def _is_board(link: str) -> bool:
    named = ats.parse(link)
    return bool(named and named.board)


def careers_of(results: list[dict], company: str, hosts: frozenset[str], avoided: frozenset[str], *,
               boards: bool = True) -> tuple[str | None, bool]:
    """`(the careers site, ambiguous)`: the best fit's first result, or none and True when two different sites fit
    equally. `boards=False` leaves a job system's board out (it is taken as a board, `boards_of`)."""
    found = [(r, fit) for r, fit in candidates(results, company, hosts, avoided) if boards or not _is_board(r["url"])]
    best = [r for r, fit in found if fit == "host"] or [r for r, _ in found]
    if not best:
        return None, False
    sites = {employer_posting._base_domain(avoid.host_of(r["url"]) or "") for r in best}
    return (None, True) if len(sites) > 1 else (best[0]["url"], False)


def boards_of(results: list[dict], company: str, hosts: frozenset[str], avoided: frozenset[str],
              ) -> list[ats.Board]:
    """The different job-system boards, in the engine's order, that results carrying the company's name point at."""
    seen: dict[tuple, ats.Board] = {}
    for result, fit in candidates(results, company, hosts, avoided):
        named = ats.parse(result["url"])
        if fit == "host" and named and named.board:
            seen.setdefault((named.board.system, tuple(sorted(named.board.parts.items()))), named.board)
    return list(seen.values())
