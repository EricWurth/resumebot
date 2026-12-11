"""The owner's `role.from_mail` action (docs/PRD.md path 57.8): one pass over mail acted on that matched no role,
making the roles a new mail now makes (`mail/backfill.py`). No model call."""

from app.jobsearch.mail import backfill
from app.jobsearch.owner_actions.registry import Ctx, NoArgs, Outcome, register


def _roles(n: int) -> str:
    return f"{n:,} role" + ("" if n == 1 else "s")


@register("role.from_mail", "Go once over the stored mail that matched no role (an interview invitation, a "
          "confirmation, "
          "an offer or a recruiter's outreach that named an employer and a job title) and make the roles a new mail "
          "makes now, with the email as the source, in the stage each puts it in. A role the owner already has is "
          "named, not made again; a second run makes none. Uses only what the mail row kept: no model. A dry run lists "
          "what it would make (employer, title, start stage) and changes nothing.", NoArgs, writes=True, long=True,
          refuses="the same backfill is running", one_at_a_time=True)
async def backfill_mail(ctx: Ctx, args: NoArgs) -> Outcome:
    done = await backfill.run(ctx.session, ctx.owner, between=ctx.say)
    made = done["created"]
    assert isinstance(made, list)
    result: dict = {"created": made, "known": done["known"], "looked_at": done["looked_at"]}
    if ctx.dry_run:
        result = {"would_create": made, "known": done["known"], "looked_at": done["looked_at"]}
    return Outcome(result, did=f"made {_roles(len(made))} from past mail",
                   would=f"make {_roles(len(made))} from past mail")
