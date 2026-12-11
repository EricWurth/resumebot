"""The owner's way to mark a board to be read like a person (the owner, 2026-11-29: "keep ... overall ... you can
switch the sites you just tested to use the new method you just created. Then you will have some workdays using the new
browser process. some using the API."). `employer.person_read` marks employers, by name or id, so that the night reads
their boards in the page browser as a person reads a career site (`postings/person_read.py`), or takes the mark off so
that the night reads them through their job system's feed again. It sets one fact on the employer and nothing else; a
board whose job system has no such way to be read keeps being read through its feed, and the answer says so."""

import uuid

from app.errors import NotFound
from app.jobsearch.employers import core as employers
from app.jobsearch.models import Employer
from app.jobsearch.owner_actions.registry import Args, Ctx, Outcome, register
from app.jobsearch.postings import person_read


class PersonReadArgs(Args):
    employers: list[str]
    on: bool = True


async def _employer(ctx: Ctx, wanted: str) -> Employer | None:
    try:
        found = await ctx.session.get(Employer, uuid.UUID(wanted))
    except ValueError:
        return await employers.find(ctx.session, ctx.owner, wanted)
    return found if found is not None and found.owner == ctx.owner else None


@register("employer.person_read", "Mark employers (by name or id) so that the night reads their boards the way a "
          "person reads a career site, in the page browser, or take the mark off (on false) so that it reads them "
          "through the job system's feed again. A job system with no such way to be read keeps being read through its "
          "feed.",
          PersonReadArgs, writes=True)
async def mark_person_read(ctx: Ctx, args: PersonReadArgs) -> Outcome:
    done: list[str] = []
    no_page: list[str] = []
    missing: list[str] = []
    for wanted in args.employers:
        employer = await _employer(ctx, wanted)
        if employer is None:
            missing.append(wanted)
            continue
        if not ctx.dry_run:
            person_read.set_mark(employer, args.on)
        done.append(employer.name)
        if args.on and person_read.page_for(employer) is None:
            no_page.append(employer.name)
    if missing and not done:
        raise NotFound(f"no employer matches {', '.join(missing)}")
    if not ctx.dry_run:
        await ctx.session.flush()
    word = "marked" if args.on else "unmarked"
    return Outcome({"employers": done, "marked": args.on, "not_found": missing,
                    "read_by_feed_still": no_page},
                   did=f"{word} {len(done)} employer(s) to be read like a person: {', '.join(done)}",
                   would=f"{word[:-2]} {len(done)} employer(s): {', '.join(done)}")


