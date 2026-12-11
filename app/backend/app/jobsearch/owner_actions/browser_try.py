"""The owner's way to run ONE queued browser item now (docs/PRD.md path 50.5, `browser.try_item`).

The item is handled by the code worker's own path (`browser/code.py`, `code_once` for one named item): the same
handling and the same settling as when the worker takes it, in the page browser or the board's own browser as the
item's host says, with the app's fetcher, pace, robots rules and host stops, whatever the hour and the grid's hours.
Nothing is read around a refusal: a stopped or resting host, an item a worker or a session holds, an item that is no
longer waiting, an item only a session takes (a map or a scan), a board whose own browser is not there, the owner's
pause of reading in the browser and the country the owner chose are refused in words, and nothing is run.
No site is named here."""

import time
import uuid
from typing import Any

from sqlalchemy import select

from app import db, egress
from app.errors import Unprocessable
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser import takeable
from app.jobsearch.fetch import host_stops
from app.jobsearch.missions import core as missions
from app.jobsearch.models import BrowserItem
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.profile import store as profile_store
from app.sites import registry

CAMOUFOX, OWN = "camoufox", "the site's own browser"
CODE_KINDS = (browser_pace.SOURCE, browser_pace.READ, browser_pace.RECORD, browser_pace.LISTING)


class TryItemArgs(Args):
    item: str | None = None
    site: str | None = None


def _browser_of(link: str | None) -> str:
    return OWN if registry.own_browser(link) else CAMOUFOX


def _told(row: BrowserItem) -> dict[str, Any]:
    return {"item": str(row.id), "kind": row.kind, "host": br.host_of(row.link) or row.domain,
            "browser": _browser_of(row.link), "tries": row.tries, "last_note": row.last_note}


def _items_of_site(rows: list[BrowserItem], host: str) -> list[BrowserItem]:
    domain = host_stops.domain_of(host)
    return [r for r in rows if br.host_of(r.link) == host or r.site == host or r.domain in (host, domain)]


async def _find(session, owner: str, args: TryItemArgs) -> tuple[BrowserItem | None, str | None]:
    """The item asked for, or why there is none (a refusal in words). An unknown id or site is `Unprocessable`."""
    if bool(args.item) == bool(args.site):
        raise Unprocessable("send one of item (a browser item's id) or site (a site's id, address or host)")
    if args.item:
        try:
            row = await session.get(BrowserItem, uuid.UUID(args.item.strip()))
        except ValueError:
            row = None
        if row is None or row.owner != owner:
            raise Unprocessable(f"no browser item has the id {args.item!r}")
        return row, None
    from app.jobsearch.browser.recipes import record as recipe_record  # an engine module: not loaded by the page

    site = await recipe_record.find_site(session, owner, args.site or "")
    if site is None:
        raise Unprocessable(f"no site to search matches {args.site!r}: send its id, address or host")
    host = br.host_of(site.url)
    rows = _items_of_site(list((await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner).order_by(BrowserItem.created_at, BrowserItem.id))).all()), host)
    waiting = [r for r in rows if r.state == browser_pace.WAITING]
    if waiting:
        return waiting[0], None
    held = sum(1 for r in rows if r.state == browser_pace.LEASED)
    return None, f"{host} has no waiting browser item" + (f" ({held} held by a worker or session)" if held else "")


async def _refusal(session, owner: str, row: BrowserItem) -> str | None:
    if row.state == browser_pace.LEASED:
        return f"the item is held by {row.leased_by or 'a worker'}: wait for it to be handed back"
    if row.state != browser_pace.WAITING:
        return f"the item is not waiting (it is {row.state})"
    if row.kind not in CODE_KINDS:
        return f"a {row.kind} item is a session's, which the app's code does not run"
    if not await takeable.mission_on(session, owner, bool(row.code_only)):
        return "Follow up is paused" if row.code_only else "reading in the browser is paused"
    host = br.host_of(row.link) or row.domain
    if why := await host_stops.refresh(session, owner, host):
        return f"{host} is stopped or resting: {why}"
    if row.link and registry.own_browser(row.link) and row.kind in (browser_pace.SOURCE, browser_pace.READ):
        from app.jobsearch.browser import code as browser_code

        own_reader = registry.board_reader("signed_in")
        if registry.board_reader("capture") is None or own_reader is None or registry.board_reader("guest") is None:
            return browser_code.NEEDS_OWN_BROWSER
        if not own_reader.own_browser():
            return own_reader.unusable_words()
    return None


@register("browser.try_item", "Run ONE queued browser item now through the code worker's own path (a record, listing, "
          "read or source item), in the page browser or the board's own browser as its host says, with the app's "
          "fetcher, pace, robots rules and host stops, whatever the hour or grid hours, and settle it as the worker "
          "would. Send item (a browser item's id) or site (a site's id, address or host: its oldest waiting item). A "
          "dry run names the item it would run and changes nothing. Refused in words: no waiting item, an item a "
          "worker or session holds, a stopped or resting host, a map or scan item (a session's), a board whose own "
          "browser is not there, reading paused. Answers item, kind, host, browser, outcome, its note and the "
          "seconds.", TryItemArgs, writes=True, long=True, one_at_a_time=True, limit=300.0,
          refuses="another browser.try_item is running")
async def try_item(ctx: Ctx, args: TryItemArgs) -> Outcome:
    from app.jobsearch.browser import code as browser_code  # an engine module: not loaded by the page

    s, owner = ctx.session, ctx.owner
    row, none_why = await _find(s, owner, args)
    if row is None:
        return Outcome({"status": "refused", "refusal": none_why, "would_run": False},
                       did=f"ran no browser item: {none_why}", would=f"refuse to run a browser item: {none_why}")
    told = _told(row)
    refusal = await _refusal(s, owner, row)
    if ctx.dry_run:
        if refusal:
            return Outcome({**told, "status": "refused", "refusal": refusal, "would_run": False},
                           would=f"refuse to run the {row.kind} item of {told['host']}: {refusal}")
        return Outcome({**told, "status": "would_run", "would_run": True},
                       would=f"run the {row.kind} item of {told['host']} in {told['browser']}")
    if refusal is None:  # reads leave from the country the owner chose or not at all (docs/PRD.md 28.14)
        await missions.verify_egress(s, owner)
        refusal = egress.blocked((await profile_store.current(s, owner)).settings)
    if refusal:
        return Outcome({**told, "status": "refused", "refusal": refusal, "outcome": None, "seconds": 0.0},
                       did=f"ran no {row.kind} item of {told['host']}: {refusal}")
    item_id, kind = row.id, row.kind
    await ctx.say(f"running the {kind} item of {told['host']} in {told['browser']}")
    await db.release_if_free(s)
    sid = f"{browser_pace.CODE}-door-{uuid.uuid4().hex[:8]}"
    began = time.monotonic()
    ran = await browser_code.code_once(owner, sid, only=item_id)
    seconds = round(time.monotonic() - began, 1)
    after = await s.get(BrowserItem, item_id, populate_existing=True)
    if not ran or after is None:
        why = "the item was taken by another worker before it could be run"
        return Outcome({**told, "status": "refused", "refusal": why, "outcome": None, "seconds": seconds},
                       did=f"ran no {kind} item of {told['host']}: {why}")
    outcome = {"state": after.state, "result": after.last_result, "note": after.last_note, "tries": after.tries}
    return Outcome({**told, "status": "ran", "outcome": outcome, "tries": after.tries, "last_note": after.last_note,
                    "seconds": seconds},
                   did=f"ran the {kind} item of {told['host']}: {after.state}"
                       + (f", {after.last_result}" if after.last_result else ""))
