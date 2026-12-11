"""A job system whose feed is rested is read on its posting pages (the owner, 2026-11-28, "yes", to the text
"descriptions read in the page browser when the job system refuses plain reads (rest the feed; read the waiting
descriptions on their posting pages at the natural pace, challengers first)"), and, to the question of whether every job
system is read so, "yes, every job system". It holds for every job system with a runbook; the flag `page_when_rested`
that 2.39.0 set in one runbook no longer decides anything.

It changes one thing in PRD 28.5c: a rest of the feed no longer holds the job system's description reads, which go to
the page browser, at its natural pace (28.5b), under the page lease. It changes nothing else. A hold that a refusal is
part of (a 403, a bot check, a stop for good) still holds every read; so does a stop on the page host; the feed itself
is not asked while it rests; a refusal met on the page counts as any refusal does; nothing is signed in or filled.
"""

from collections.abc import Iterable

from app.jobsearch import ats
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.fetch import host_stops


def page_only(link: str | None) -> bool:
    """Whether a link is on a job system read only in the page browser (its reader's `page_only`): it has no feed, so
    nothing of it is ever read plain, and a rest or a stop of it holds its page reads like any other (the owner,
    2026-11-30: last night the whole system rested at 03:06 and its reads went on until 04:42)."""
    found = ats.parse(link) if link else None
    return bool(found is not None and getattr(found.reader, "page_only", False))


def flagged(link: str | None) -> bool:
    """Whether a link is on a job system, every one of which reads its postings' pages while its feed is rested, except
    a system read only in the page browser: it has no feed to rest, so its rest is a rest of the pages themselves."""
    found = ats.parse(link) if link else None
    return bool(found is not None and found.system is not None and not page_only(link))


def instead(link: str | None, kind: str, whys: Iterable[str | None]) -> bool:
    """Whether an item held by the stops whose reasons are `whys` is read on its page instead of waiting: it is a
    description read, its link is on a job system, something holds it, and everything that holds it is a rest."""
    held = list(whys)
    return kind == browser_pace.READ and bool(held) and all(host_stops.is_rest(w) for w in held) and flagged(link)
