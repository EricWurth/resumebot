"""The code Check for one tried item of a site project (docs/PRD.md 29.2): the `site.check` step of
`playbooks/sites/check_one_item.bpmn`. No model and no word from the scout: it runs the site's newest saved skill
through `polite.py` and counts what comes back.

On plan means all of these held:
- postings came back (at least one), unless the item says the site has none (its `result.expected_count` is 0);
- every posting has a title and a link;
- paging works and the site's search narrows (`paging_check`, docs/PRD.md 29.2; the owner, 2026-12-01): the check
  reads a trial of 10 postings and at least two pages, asks once past a short first page, and, for a recipe that
  searches (`{phrase}`), makes one more request with a blank search to see whether the search narrows the list. It
  records which way the site is scanned (`scan`: `search` or `list`); only a paging that repeats or stops short of the
  recipe's page size and a search that does not narrow are findings;
- when the item states the number the page itself shows (`result.expected_count`, a field of the `site.read` kind),
  the count is within 10% of it or 2, whichever is larger;
- up to two sample links open (answer 200). A sample link the app's own pacing gave no turn to before the check's time
  ran out (`TurnLate`: nothing was asked of the site) is no finding: it is noted as not opened (`not_opened`), and the
  item stays on plan (the owner, 2026-11-26; docs/PRD.md 29.2). The same when the turn runs out on the listing read:
  the check was not run (`not_checked`), no finding, the item stays on plan with nothing verified. Nothing downstream
  reads `not_opened` or `not_checked` as a pass; they ride along for the check report only.

The gateway `Gw_found` reads `found.on_plan`, and the step's output is `found`, so the dict returned here is `found`:
`on_plan` (bool) and `difference` (the findings in the plan's words, empty when on plan, cut to 2,000 characters) are
what the process reads. `verdict` ("on_plan" | "off_plan"), `found` (a list of {what, detail}) and `count` ride along
for the check report. An item that already went off plan (`item.status` "off_plan") is off plan with its own reason
(`item.outcome_reason`), and nothing is fetched. The item arrives with how it ended and what it found
(`round_process.checks_facts`)."""

import dataclasses
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch.adapters._common import TIME_RAN_OUT
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.fault import Whose, judge
from app.jobsearch.fetch.polite import Refused, TurnLate
from app.jobsearch.work import functions
from app.sites import paging_check, search_fill
from app.sites.base import CHECK_DIFFERENCE_MAX_CHARS, SITE_DOWN
from app.sites.models import Project
from app.sites.skills import (
    TRIAL_ROWS,
    TRY_SECONDS,
    SkillError,
    Trace,
    current_skill,
    parse_recipe,
    public_url,
    recipe_page_only,
    run_recipe,
)

SAMPLE_LINKS = 2
#: The tag of a finding that is the scout's own off-plan reason for an item, whose words differ every round: the cause
#: that `oversight` compares across rounds is this constant, never the free text (docs/PRD.md 29).
ITEM_OFF_PLAN = "The item did not go to plan"
#: The count may be off by this fraction of what the item expected, or by this many, whichever is larger.
COUNT_TOLERANCE = paging_check.COUNT_TOLERANCE
COUNT_SLACK = paging_check.COUNT_SLACK


class NoTitles(Exception):
    """A recipe that searches the owner's titles, and Search settings holds none: nothing to check it with, so the check
    was not run (no finding, never a pass)."""


def _finding(what: str, detail: str, *, down: bool = False, tag: str | None = None) -> dict:
    """One finding: `what` is a constant sentence (the numbers and names live in `detail`), so it is the same from round
    to round; a finding whose `what` is free text says a stable `tag` instead."""
    return {"what": what, "detail": detail, **({"down": True} if down else {}), **({"tag": tag} if tag else {})}


def site_down(error: httpx.HTTPError) -> bool:
    """Whether a failed read says the site did not answer (no answer in time, a connection refused, reset or closed,
    a 5xx), which is the site's state and no fault of the plan; a 4xx is the site saying something."""
    return judge(error).whose is Whose.SITE_DOWN


def _as_id(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def _site_id(session: AsyncSession, data: dict) -> uuid.UUID | None:
    """The site: `data["site"]`, else `data["project"]["site_id"]`, else the site of the project `data["project"]` names
    (the check file's data model gives the project as its id)."""
    site = data.get("site")
    if isinstance(site, dict):
        site = site.get("id")
    if _as_id(site):
        return _as_id(site)
    project = data.get("project")
    if isinstance(project, dict):
        if _as_id(project.get("site_id")):
            return _as_id(project["site_id"])
        project = project.get("id")
    pid = _as_id(project)
    if pid is None:
        return None
    row = await session.get(Project, pid)
    return row.site_id if row else None


def expected_count(data: dict) -> int | None:
    """The number of postings the page itself shows, which the item reports as `result.expected_count` (0 when the page
    says there are none), or None."""
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    value = result.get("expected_count")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _tolerance(expected: int) -> float:
    return paging_check.tolerance(expected)


def _result(findings: list[dict], count: int, **more: Any) -> dict:
    difference = "; ".join(f"{f['what']}: {f['detail']}" if f["detail"] else f["what"] for f in findings)
    on_plan = not findings
    down = bool(findings) and all(f.get("down") for f in findings)  # only because the site did not answer
    # The cause of an off-plan check: SITE_DOWN when the site did not answer, else the findings' constant sentences
    # (a tag where the sentence is free text), sorted, so the same failure reads the same every round
    # (`oversight.round_causes`).
    cause = SITE_DOWN if down else " + ".join(sorted({f.get("tag") or f["what"] for f in findings}))
    return {
        "on_plan": on_plan, "difference": difference[:CHECK_DIFFERENCE_MAX_CHARS],
        "verdict": "on_plan" if on_plan else "off_plan", "found": findings, "count": count,
        **({"cause": cause} if cause else {}), **more,
    }


def _public_links(postings: list[dict]) -> list[str]:
    return [p["url"] for p in postings if p.get("url") and public_url(p["url"])]


def _samples(postings: list[dict]) -> list[str]:
    """Up to two links to open, taken from the start and the middle of the list."""
    links = list(dict.fromkeys(_public_links(postings)))
    if len(links) <= SAMPLE_LINKS:
        return links
    return [links[0], links[len(links) // 2]]


def site_refused(exc: BaseException) -> bool:
    """Whether `exc` is the site saying no (robots.txt, a refusal): a `Refused` that is not the app's own doing. A
    rest of the host, a stop on record, our own connection being down and an address the app never reads are no answer
    of the site's (`fault.judge`)."""
    return judge(exc).counts_as_refusal


def _name(p: dict) -> str:
    return str(p.get("title") or p.get("url") or p.get("ext_id") or "a posting")[:60]


def _count(listing, expected: int | None, *, cut_by_time_ok: bool = False,
           searched: bool = False) -> tuple[list[dict], int, list[str]]:
    findings: list[dict] = []
    postings = listing.postings
    count = len(postings)
    if count == 0:
        if expected != 0:
            detail = listing.note or "the skill read the site and found no postings"
            findings.append(_finding("Nothing came back", detail))
        return findings, 0, []
    if expected == 0:
        findings.append(_finding("Postings came back from a site the item says has none", f"{count} came back"))
    no_title = [p for p in postings if not p.get("title")]
    no_link = [p for p in postings if not p.get("url")]
    if no_title:
        findings.append(_finding("Postings with no title", f"{len(no_title)} of {count}"))
    if no_link:
        names = ", ".join(_name(p) for p in no_link[:3])
        findings.append(_finding("Postings with no link", f"{len(no_link)} of {count}, such as {names}"))
    # A search's count is never the list's count, and a read the check's own time box cut short while paging works is
    # no shortfall of the plan's (the owner, 2026-12-01; docs/PRD.md 29.2).
    forgiven = searched or (cut_by_time_ok and count < (expected or 0) and TIME_RAN_OUT in (listing.note or ""))
    if expected and not forgiven and abs(count - expected) > _tolerance(expected):
        more = " (the read was cut short)" if listing.truncated and count < expected else ""
        findings.append(_finding(
            "The number of postings is not what the item expected",
            f"{count} came back, {expected} were expected{more}"))
    return findings, count, _samples(postings)


async def _open_samples(fetch, links: list[str]) -> tuple[list[dict], list[str]]:
    """What opening the sample links found, and the links never asked for because the app's own turn queue gave no turn
    in time (not a finding: the site was not asked)."""
    findings: list[dict] = []
    not_opened: list[str] = []
    for link in links:
        try:
            reply = await fetch.get(link, posting=True)  # a sample posting's page: a bare 403 refuses nothing
        except Refused as e:
            verdict = judge(e)
            if verdict.whose is Whose.OUR_LINE:
                findings.append(_finding("A sample link did not open", f"{link}: {type(e).__name__}", down=True))
            elif verdict.no_answer:  # the app's own state: the site was not asked
                not_opened.append(link)
            else:
                what = "A sample link was refused" if verdict.counts_as_refusal else "A sample link was not opened"
                findings.append(_finding(what, f"{link}: {e}"))
            continue
        except httpx.HTTPError as e:
            findings.append(_finding("A sample link did not open", f"{link}: {type(e).__name__}", down=site_down(e)))
            continue
        if reply.status_code != 200:
            findings.append(_finding("A sample link did not open", f"{link} answered {reply.status_code}"))
    return findings, not_opened


def _ids(postings: list[dict]) -> list[str]:
    return [str(p.get("ext_id") or p.get("url")) for p in postings if p.get("ext_id") or p.get("url")]


async def _narrowing(fetch, recipe, search, listing, trace: Trace, expected: int | None) -> tuple[bool | None, int]:
    """Whether the recipe's own search narrows the list, and the requests it took: one more request, with a blank
    search, whose first page is set beside the search's. A recipe the site answers 400 for, or whose address robots.txt
    closes for this blank search, says nothing (None); a refusal or a turn that never came goes up as the listing's
    does. Never retried."""
    plain = Trace()
    blank = dataclasses.replace(search, phrases=("",), places=())
    try:
        found = await run_recipe(fetch, recipe, keep_bad=True, search=blank, enough=1, trace=plain)
    except (SkillError, polite.RobotsRefused):
        return None, plain.requests
    first = trace.pages[0][1] if trace.pages else 0
    full = bool(plain.pages) and getattr(getattr(recipe, "page", None), "size", None) == plain.pages[0][0]
    return paging_check.narrows(
        _ids(listing.postings[:first]), len(listing.postings), trace.ended, _ids(found.postings), full, expected,
    ), plain.requests


@functions.tagged(functions.LEARNING_SITES, explicit=True)
async def _read_site(recipe, search: search_fill.Search | None = None, expected: int | None = None
                     ) -> tuple[Any, tuple[list[dict], list[str]]]:
    """The network part of a check: the site read through `recipe` (its `Listing`), and what opening its sample links
    found. A refusal, a skill that no longer reads the site or a site that did not answer comes back in the listing's
    place, so the check says it the same way wherever the site was read. The listing read is a trial of 10 postings
    that reads at least two pages and asks once past a short first page; a recipe that searches is read with the first
    of the owner's titles, and one more request with a blank search shows whether the search narrows. What was learned
    of the paging and the way the site is scanned rides on the listing as `scan` (`paging_check`). `expected` (the
    number the page itself shows) makes the read walk to the list's end inside the check's time. A recipe on a job
    system read only in the page browser is not read at all: it comes back `TurnLate`, the site was not asked (the
    owner, 2026-11-30: nothing plain is sent to it)."""
    if recipe_page_only(recipe):
        return TurnLate("this site is read only in the page browser"), ([], [])
    way = paging_check.way(recipe)
    if way == paging_check.SEARCH:
        if search is None or not search.phrases:
            return NoTitles("Search settings holds no titles"), ([], [])
        search = dataclasses.replace(search, phrases=search.phrases[:1], places=search.places[:1])
    trace = Trace(min_pages=2, probe_short=True)
    fetch = polite.learning_fetcher(TRY_SECONDS)  # the check reads like a try: a long site is cut short
    try:
        try:
            listing = await run_recipe(
                fetch, recipe, keep_bad=True, search=search, trace=trace,
                enough=TRIAL_ROWS if expected is None else None)
            scan = {"way": way, **paging_check.paging(recipe, trace, listing), "narrows": None,
                    "pages": [list(p) for p in trace.pages],
                    "requests": trace.requests}
            if listing.truncated and polite.timeup(fetch) and scan["paging"] != paging_check.PAGED:
                # the check's own time ran out before paging was proven: the app's time box, not the plan's fault
                return TurnLate("the check's own time ran out before the whole listing was read"), ([], [])
            if way == paging_check.SEARCH and listing.postings and not polite.timeup(fetch):
                scan["narrows"], more = await _narrowing(fetch, recipe, search, listing, trace, expected)
                scan["requests"] += more
            scan["page_size"] = getattr(getattr(recipe, "page", None), "size", None)
            vars(listing)["scan"] = scan  # rides along with the listing, which the callers pass on whole
            return listing, await _open_samples(fetch, _samples(listing.postings))
        except (Refused, SkillError, httpx.HTTPError) as e:
            return e, ([], [])
    finally:
        await fetch.close()


def _ahead_key(site_id: uuid.UUID, version: Any) -> tuple:
    return "site_check", site_id, version


async def read_ahead(session: AsyncSession, project: Project, plan: Any = None) -> dict:
    """The read every check of `project`'s round makes (its site through its newest saved skill), made now with no
    transaction open, for `polite.read_ahead`: the checks run inside the round's run, which cannot end its transaction.
    `session` is released first (`db.release`: what it did so far is committed). Empty, with the session left as it
    is, when there is nothing to read (no site, no skill, a recipe the app cannot run) or it cannot be released. The
    owner's search is read with the project's, and, when `plan` is given and one of its tried items states the number
    the page shows, the read walks the list to its end for that item's check."""
    if not db.can_release(session) or project.site_id is None:
        return {}
    skill = await current_skill(session, project.site_id)
    if skill is None:
        return {}
    try:
        recipe = parse_recipe(skill.recipe)
    except ValueError:
        return {}
    search = await search_fill.read(session, project.owner)
    expected = await _plan_expected(session, project, plan)
    await db.release(session)
    return {_ahead_key(project.site_id, skill.version): await _read_site(recipe, search, expected)}


async def _plan_expected(session: AsyncSession, project: Project, plan: Any) -> int | None:
    """The number the page shows that one of the plan's tried items states (`result.expected_count`), or None."""
    if plan is None:
        return None
    from sqlalchemy import select

    from app.sites.models import PlanItemAction, PlanTask, PlanTaskStatus

    rows = (await session.scalars(select(PlanTask.result).where(
        PlanTask.project_id == project.id, PlanTask.plan_id == plan.id, PlanTask.action == PlanItemAction.do,
        PlanTask.status.in_((PlanTaskStatus.done, PlanTaskStatus.off_plan)), PlanTask.superseded.is_(False),
    ).order_by(PlanTask.position))).all()
    for result in rows:
        if (found := expected_count({"item": {"result": result}})) is not None:
            return found
    return None


async def site_check(session: AsyncSession, instance, data: dict) -> dict:
    """Check one tried item of a site project, in code. `data` is the check's data (`playbooks/sites/
    check_one_item.bpmn`): `owner`, the project's `site` (or `project`, whose site is looked up), the `item` and the
    check record `made`. Returns `found` (see the module's docstring)."""
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    if item.get("status") == "off_plan":
        reason = item.get("outcome_reason") or "It didn't go to plan"
        return _result([_finding(str(reason)[:CHECK_DIFFERENCE_MAX_CHARS], "", tag=ITEM_OFF_PLAN)], 0)

    site_id = await _site_id(session, data)
    if site_id is None:
        return _result([_finding("Nothing came back", "the check does not say which site it is for")], 0)
    skill = await current_skill(session, site_id)
    if skill is None:
        return _result([_finding("Nothing came back", "the site has no saved skill yet")], 0)
    try:
        recipe = parse_recipe(skill.recipe)
    except ValueError as e:
        return _result([_finding("The saved skill is not a recipe the app can run", str(e))], 0)

    expected = expected_count(data)
    ready = polite.ahead(_ahead_key(site_id, skill.version))  # read before the round's run began (`read_ahead`)
    if not isinstance(ready, tuple):
        owner = data.get("owner")
        search = await search_fill.read(session, owner) if session is not None and owner else None
        await db.release_if_free(session)  # called on its own: the site is read with no transaction open
        ready = await _read_site(recipe, search, expected)
    listing, (opened, not_opened) = ready
    if isinstance(listing, NoTitles):  # the recipe searches the owner's titles and there are none: not checked
        return _result([], 0, not_checked=True)
    if isinstance(listing, Refused):
        verdict = judge(listing)
        if verdict.whose is Whose.OUR_LINE:  # nothing was read and no site refused: our own connection is down
            return _result([_finding("Nothing came back", "the app's own connection was down, so the site was not read",
                                     down=True)], 0)
        if verdict.no_answer:  # the app's own state: the site was not asked, no finding
            return _result([], 0, not_checked=True)
        if verdict.whose is Whose.OUR_CODE:
            return _result([_finding("Nothing came back", f"the address is not one the app reads: {listing}")], 0)
        return _result([_finding("Nothing came back", f"the site asks not to be read: {listing}")], 0)
    if isinstance(listing, SkillError):
        return _result([_finding("Nothing came back", str(listing))], 0)
    if isinstance(listing, httpx.HTTPError):
        return _result([_finding("Nothing came back", f"the site did not answer ({type(listing).__name__})",
                                 down=site_down(listing))], 0)
    scan = getattr(listing, "scan", None)
    found_scan = scan is not None
    paged = found_scan and scan["paging"] == paging_check.PAGED
    findings, count, samples = _count(
        listing, expected, cut_by_time_ok=paged, searched=found_scan and scan["way"] == paging_check.SEARCH)
    if found_scan:
        rows = scan["pages"][0][0] if scan["pages"] else None
        findings += paging_check.findings(scan["way"], scan["paging"], scan["narrows"], scan.get("page_size"), rows)
    findings += opened
    return _result(findings, count, skill_version=skill.version, sampled=samples, not_opened=not_opened,
                   **({"scan": scan} if found_scan else {}))
