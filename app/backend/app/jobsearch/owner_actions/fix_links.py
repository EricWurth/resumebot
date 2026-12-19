"""The owner's clean-up of employer links and sites (2.54.4; the owner, 2026-12-05, after the site audit).
`employers.fix_links` takes a list of edits and applies them, each in a write turn of its own and recorded as the
owner's clean-up with its reason: clear an employer's careers page or board, set either, rename an employer,
merge one into another, or
switch a Where to look site off or on. A dry run (the default) says, per edit, what is there now and what would change,
and refuses the whole call when a target is missing. A fact the owner wrote by hand (`owner_fields`) is left alone
unless the edit says `owner_ok`. A clean-up is not a hand edit: it never marks a field the owner's."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

from pydantic import model_validator

from app import db
from app.errors import NotFound
from app.jobsearch import off_turn
from app.jobsearch.actors import BY_OWNER
from app.jobsearch.employers import core as employers
from app.jobsearch.employers import records
from app.jobsearch.models import Employer
from app.jobsearch.owner_actions.registry import Args, BadArguments, Ctx, Outcome, register
from app.jobsearch.work import engine_calls
from app.sites import where
from app.sites.models import Site

#: What a board is, as one piece (`records._BOARD`): clearing takes all of it, setting leaves the read's own marks.
_BOARD = records._BOARD


class Edit(Args):
    op: Literal["clear", "set", "rename", "merge", "site"]
    why: str
    #: The employer (a name, an alias or an id) for every op but `site`.
    employer: str | None = None
    #: clear: which of the two to take away.
    careers_url: str | None = None
    clear_careers_url: bool = False
    clear_board: bool = False
    #: set: the new facts (a board needs `ats` and `board_url`; `board` are its parts).
    ats: str | None = None
    board_url: str | None = None
    board: dict | None = None
    #: rename: the new name; merge: the employer that stays (a name, an alias or an id).
    to: str | None = None
    #: site: the Where to look site's id and its switch.
    site: str | None = None
    on: bool | None = None
    #: Leave a fact the owner set by hand alone, unless this is true.
    owner_ok: bool = False

    @model_validator(mode="after")
    def _shape(self) -> "Edit":
        if not self.why.strip():
            raise ValueError("every edit says why")
        if self.op == "site":
            if not self.site or self.on is None:
                raise ValueError("a site edit takes `site` (its id) and `on`")
        elif not self.employer:
            raise ValueError(f"a {self.op} edit takes `employer`")
        if self.op == "clear" and not (self.clear_careers_url or self.clear_board):
            raise ValueError("a clear edit takes `clear_careers_url` and/or `clear_board`")
        if self.op == "set" and not (self.careers_url or self.ats or self.board_url or self.board):
            raise ValueError("a set edit takes `careers_url` and/or a board (`ats`, `board_url`, `board`)")
        if self.op in ("rename", "merge") and not self.to:
            raise ValueError(f"a {self.op} edit takes `to`")
        return self


class FixLinksArgs(Args):
    edits: list[Edit]


async def _employer(ctx: Ctx, wanted: str) -> Employer | None:
    try:
        found = await ctx.session.get(Employer, uuid.UUID(wanted))
    except ValueError:
        return await employers.find(ctx.session, ctx.owner, wanted)
    return found if found is not None and found.owner == ctx.owner else None


def _held(employer: Employer, field: str, edit: Edit) -> bool:
    return field in (employer.owner_fields or []) and not edit.owner_ok


def _board_now(e: Employer) -> dict:
    return {"ats": e.ats, "board_url": e.board_url, "board": e.board or {}}


def _note(employer: Employer, field: str, edit: Edit, stamp: str) -> None:
    employer.sources = {**(employer.sources or {}), field: {
        "source": f"the owner's clean-up: {edit.why.strip()}", "at": stamp, "by": BY_OWNER}}


async def _plan(ctx: Ctx, edit: Edit) -> dict:
    """What one edit would do: its target, what is there now, what changes, and what is left alone. Nothing is
    written. A target that is missing is `NotFound`."""
    if edit.op == "site":
        site = await ctx.session.get(Site, uuid.UUID(edit.site or "")) if _is_id(edit.site) else None
        if site is None or site.owner != ctx.owner:
            raise NotFound(f"no site {edit.site}")
        return {"op": "site", "site": str(site.id), "url": site.url, "now": {"on": site.on}, "to": {"on": edit.on},
                "changes": site.on != edit.on, "skipped": []}
    employer = await _employer(ctx, edit.employer or "")
    if employer is None:
        raise NotFound(f"no employer matches {edit.employer}")
    plan: dict = {"op": edit.op, "employer": employer.name, "employer_id": str(employer.id), "skipped": [],
                  "now": {}, "to": {}}
    if edit.op == "clear":
        if edit.clear_careers_url:
            plan["now"]["careers_url"], plan["to"]["careers_url"] = employer.careers_url, None
            if _held(employer, "careers_url", edit):
                plan["skipped"].append("careers_url (the owner's own)")
        if edit.clear_board:
            plan["now"].update(_board_now(employer))
            plan["to"].update({"ats": None, "board_url": None, "board": {}})
            if _held(employer, "board", edit) or _held(employer, "ats", edit):
                plan["skipped"].append("board (the owner's own)")
    elif edit.op == "set":
        if edit.careers_url:
            plan["now"]["careers_url"], plan["to"]["careers_url"] = employer.careers_url, edit.careers_url
            if _held(employer, "careers_url", edit):
                plan["skipped"].append("careers_url (the owner's own)")
        if edit.ats or edit.board_url or edit.board:
            plan["now"].update(_board_now(employer))
            plan["to"].update({"ats": edit.ats or employer.ats, "board_url": edit.board_url or employer.board_url,
                               "board": edit.board if edit.board is not None else (employer.board or {})})
            if _held(employer, "board", edit) or _held(employer, "ats", edit):
                plan["skipped"].append("board (the owner's own)")
    elif edit.op == "rename":
        plan["now"]["name"], plan["to"]["name"] = employer.name, " ".join((edit.to or "").split())
        taken = await employers.find(ctx.session, ctx.owner, edit.to)
        if taken is not None and taken.id != employer.id:
            raise BadArguments(f"{taken.name} is already an employer; merge into it instead")
        if _held(employer, "name", edit):
            plan["skipped"].append("name (the owner's own)")
    else:
        keep = await _employer(ctx, edit.to or "")
        if keep is None:
            raise NotFound(f"no employer matches {edit.to}")
        if keep.id == employer.id:
            raise BadArguments("that is the same employer")
        plan["now"]["employer"], plan["to"]["into"] = employer.name, keep.name
        plan["into_id"] = str(keep.id)
    plan["changes"] = bool(plan["to"]) and not plan["skipped"] and plan["to"] != {
        k: plan["now"].get(k) for k in plan["to"]}
    return plan


def _check_batch(edits: list[Edit], plans: list[dict]) -> None:
    """The plans were each made against the database as it stands; the batch is applied one edit after another, so
    refuse what an earlier edit of the same call would break: an edit on an employer an earlier merge removes, or a
    name an earlier rename already takes. The dry run then says so, and nothing is changed."""
    gone: set[str] = set()
    names: dict[str, str] = {}
    for edit, plan in zip(edits, plans, strict=True):
        if edit.op == "site":
            continue
        if plan["employer_id"] in gone or plan.get("into_id") in gone:
            raise NotFound(f"{plan['employer']} is merged away by an earlier edit of this call")
        if edit.op == "rename" and not plan["skipped"]:
            key = employers.key_of(plan["to"]["name"])
            if key in names and names[key] != plan["employer_id"]:
                raise BadArguments(f"{plan['to']['name']} is named by an earlier edit of this call")
            names[key] = plan["employer_id"]
        elif edit.op == "merge":
            gone.add(plan["employer_id"])


def _is_id(raw: str | None) -> bool:
    try:
        uuid.UUID(raw or "")
    except ValueError:
        return False
    return True


async def _apply(ctx: Ctx, edit: Edit, plan: dict) -> dict | None:
    """Make one edit. A merge answers what the engine is to work out again once the turn is committed (the ask
    `employer.refresh`: the gates and scores of the roles that moved); every other edit answers None."""
    stamp = datetime.now(UTC).isoformat()
    if edit.op == "site":
        await where.switch(ctx.session, ctx.owner, uuid.UUID(plan["site"]), bool(edit.on), by=BY_OWNER)
        site = await ctx.session.get(Site, uuid.UUID(plan["site"]))
        if site is not None and not edit.on:
            site.off_by, site.off_note, site.off_at = BY_OWNER, f"the owner's clean-up: {edit.why.strip()}"[:500], \
                datetime.now(UTC)
        return None
    employer = await _employer(ctx, plan["employer_id"])
    if employer is None:
        raise NotFound(f"no employer matches {edit.employer}")
    if edit.op == "merge":
        # The roles' gates and scores are worked out again by the engine once this turn is committed, not inside it
        # (`employer.refresh`, as the employer page's merge does): the turn is every other writer's wait.
        done = await records.merge(ctx.session, ctx.owner, uuid.UUID(plan["into_id"]), employer.id,
                                   why=f"the owner's clean-up: {edit.why.strip()}", by=BY_OWNER, defer_refresh=True)
        return done.refresh
    if edit.op == "rename":
        if plan["skipped"]:
            return None
        key = employers.key_of(plan["to"]["name"])
        employer.name, employer.key = plan["to"]["name"], key or employer.key
        _note(employer, "name", edit, stamp)
        return None
    if "careers_url" in plan["to"] and not any(s.startswith("careers_url") for s in plan["skipped"]):
        employer.careers_url = plan["to"]["careers_url"]
        _note(employer, "careers_url", edit, stamp)
    if "board_url" in plan["to"] and not any(s.startswith("board") for s in plan["skipped"]):
        if edit.op == "clear":
            for field in _BOARD:
                setattr(employer, field, {} if field == "board" else None)
        else:
            employer.ats, employer.board_url = plan["to"]["ats"], plan["to"]["board_url"]
            employer.board = plan["to"]["board"]
            employer.ats_found_by = "owner"
        _note(employer, "board", edit, stamp)
    return None


async def _refresh(owner: str, args: dict) -> None:
    """Ask the engine to work the gates and scores of the roles of a merged record out again (`employer.refresh`),
    once the turn that merged it is committed. The answer is not waited for; the ask is kept until the engine runs it.
    """
    async with db.session_factory()() as session:
        await engine_calls.ask_apart(session, owner, "employer.refresh", args)


@register("employers.fix_links", "Clean up employer links and sites, each edit saved in its own turn and recorded as "
          "the owner's clean-up with its reason: clear an employer's careers page and/or board, set either, rename an "
          "employer, merge one employer into another, or switch a Where to look site off or on (by its id). Ask a "
          "dry run first: it says per edit what is there and what would change, and refuses an edit whose target is "
          "missing. A fact the owner set by hand is left alone unless the edit says owner_ok.",
          FixLinksArgs, writes=True)
async def fix_links(ctx: Ctx, args: FixLinksArgs) -> Outcome:
    # The plans only read: on a reader, which takes no turn, and a missing target refuses the call before any write.
    async with off_turn.reading(ctx.session) as reader:
        plans = [await _plan(replace(ctx, session=reader), edit) for edit in args.edits]
    _check_batch(args.edits, plans)
    if not ctx.dry_run:
        for edit, plan in zip(args.edits, plans, strict=True):
            refresh = await _apply(ctx, edit, plan)
            # Each edit is saved in a turn of its own: a merge is the longest, and a batch held the file's one writer
            # for the whole call (the owner, 2026-12-05: 116 and 120 s, every other writer told busy meanwhile).
            await db.release(ctx.session)
            if refresh is not None:
                # Asked as soon as its merge is committed, not from the returned outcome: a later edit that fails
                # must not lose the re-gate and rescore of a merge that is already kept (2.56.0).
                await _refresh(ctx.owner, refresh)
    changing = sum(1 for p in plans if p["changes"])
    left = sum(1 for p in plans if p["skipped"])
    tail = f" ({left} left alone: the owner's own)" if left else ""
    return Outcome({"edits": plans, "changing": changing, "left_alone": left},
                   did=f"cleaned up links: {changing} of {len(plans)} edit(s) changed something{tail}",
                   would=f"clean up links: {changing} of {len(plans)} edit(s) would change something{tail}")
