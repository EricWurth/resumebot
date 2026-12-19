"""The top of a posting's page: its place, read as soon as the page is drawn (the owner, 2026-12-02: "usually they put
the location near the top. can we not grab that quick and move on if its not a match"; docs/PRD.md 28.5b neighbour).

A page's place is read before the page is scrolled at the natural pace (the 30 to 70 seconds of a read), and when the
owner's own place rule CLEARLY rules it out, the read ends there: nothing is scrolled and the role is gated out with the
gate's own reason (`PLACE_OUT`, handed back by the app's code alone, `browser/handback.py`). The read is of the page's
data only (its schema.org JobPosting script blocks and the first words of its text): nothing is clicked and nothing is
typed. Anything unclear is read as now: no JobPosting, a remote posting, several places, a count of places, a place the
parser cannot read, a place the gate does not fail. The owner's places are his data (the profile's work location gate,
`PlaceScreen`); nothing about a place is named here."""

import logging
import re
from typing import Any, NamedTuple

from app.jobsearch.adapters._common import job_posting, page_facts
from app.jobsearch.gating.place_screen import PlaceScreen
from app.jobsearch.gating.stated_place import says_no_place

log = logging.getLogger(__name__)

#: The code worker's own result for a read whose page's place is a clear mismatch. Sessions never send it: it is not one
#: of the results the door advertises (`pace.RESULTS`), and `hand_back` takes it from the app's code alone.
PLACE_OUT = "place_out"

#: How many characters of the page's own text are read for a sign of several places.
HEAD_CHARS = 3000

#: Reads the page's data only: each schema.org script block's markup, and the first words of the page's text.
PAGE_PLACE_JS = (
    "({ld: Array.from(document.querySelectorAll('script[type=\"application/ld+json\"]')).slice(0, 6)"
    ".map(s => s.outerHTML.slice(0, 200000)), "
    f"head: ((document.body && document.body.innerText) || '').slice(0, {HEAD_CHARS})}})"
)

#: What a page says of more than one place ("3 Locations", "Multiple Locations", "+2 more", "Additional locations").
_SEVERAL = re.compile(r"\b\d+\s+locations?\b|\bmultiple\s+locations?\b|\badditional\s+locations?\b|\+\s*\d+\s+more\b"
                      r"|\bmore\s+locations?\b|\bseveral\s+locations?\b", re.IGNORECASE)


def judge(facts: dict, head: str, screen: PlaceScreen) -> str | None:
    """The gate's own words when the page's place is a clear mismatch with the owner's place rule, else None. Judged
    with no way of working, so it fails only when remote, hybrid and in person all fail for it; a remote posting is
    never judged."""
    place = (facts.get("location") or "").strip()
    if not place or (facts.get("work_mode") or "").lower() == "remote" or says_no_place(place) or ";" in place:
        return None
    if _SEVERAL.search(head or ""):
        return None
    if not screen.fails(place, None):
        return None
    return screen.reason(place, None) or None


def _facts(data: Any) -> tuple[dict, str]:
    """The JobPosting facts of what the page answered, and the head of its text; ({}, "") for anything unclear: no
    JobPosting, a posting that lists more than one place."""
    if not isinstance(data, dict):
        return {}, ""
    said, listed = data.get("head"), data.get("ld")
    head = said if isinstance(said, str) else ""
    blocks = [b for b in (listed if isinstance(listed, list) else []) if isinstance(b, str)]
    markup = "".join(blocks)
    posting = job_posting(markup) if markup else None
    if not posting:
        return {}, head
    where = posting.get("jobLocation")
    if isinstance(where, list) and len(where) != 1:
        return {}, head
    return page_facts(markup), head


class Top(NamedTuple):
    """What the top of a page holds, from its data only: the JobPosting `facts` the place is judged by ({} for anything
    unclear: no JobPosting, a posting that lists more than one place), the `head` words of its text, and the page's own
    `block`: whether it embeds a JobPosting at all, and its `datePosted` (`posted`, the day as `adapters.page_facts`
    gives it), whatever the places it lists."""

    facts: dict
    head: str
    block: bool = False
    posted: str | None = None


async def look(driver: Any, tab: Any, running: Any = None) -> Top | None:
    """The top of the page as its data says it (`Top`), or None for a page that cannot be asked or answers with anything
    but data. `running(tab, what)` is the page browser's own watch on a call. Asks once and clicks and types nothing."""
    try:
        if running is not None:
            with running(tab, "read the page's place"):
                data = await driver.evaluate(tab, PAGE_PLACE_JS)
        else:
            data = await driver.evaluate(tab, PAGE_PLACE_JS)
    except Exception:  # the page is read as it is, scrolled and all
        log.info("a posting's place could not be read at the top of its page: it is read as it is")
        return None
    if not isinstance(data, dict):
        return None
    facts, head = _facts(data)
    listed = data.get("ld")
    markup = "".join(b for b in (listed if isinstance(listed, list) else []) if isinstance(b, str))
    block = bool(markup and job_posting(markup))
    return Top(facts, head, block, page_facts(markup).get("posted") if block else None)


def place_out(top: Top | None, screen: PlaceScreen) -> dict | None:
    """The page's place when it is a clear mismatch: {"location", "work_mode", "reason"}, else None."""
    if top is None or not top.facts:
        return None
    reason = judge(top.facts, top.head, screen)
    if reason is None:
        return None
    return {"location": top.facts.get("location"), "work_mode": top.facts.get("work_mode"), "reason": reason}


async def read(driver: Any, tab: Any, screen: PlaceScreen, running: Any = None) -> dict | None:
    """The page's place when it is a clear mismatch: {"location", "work_mode", "reason"}, else None (the page is then
    read as it always was). `running(tab, what)` is the page browser's own watch on a call. A page that cannot be asked,
    or answers with anything but data, is no reason to end the read."""
    return place_out(await look(driver, tab, running), screen)
