"""What Launch says of a Ready to Launch role it passed over or did not reach (the owner, 2026-11-29: "When Launch
passes over a Ready to Launch role, record why"; docs/PRD.md path 18).

The words go in the field the app already uses for Launch's word on a role, `Opportunity.go_skip`, which the role's card
reads ("Launch in Browser skips it: ..." for a skip, these sentences as they are for a pass). A pass is not a skip: it
holds nothing (`placement.Hold.SKIPPED` ignores it), so a role passed over keeps the place it had and is judged by the
same rules as before. A note names the time, in the owner's own time, and is cleared when it stops being true: the
next run of Launch clears every note it left (`step_check`), research that is back clears a re-check note, and a role
that leaves Ready to Launch loses it with any other skip reason. This module imports nothing of the app, so the
placement rules and the card can read it."""

#: How a note starts: the role was looked at and set aside, or the run ended before its turn.
PASSED, NOT_REACHED = "Launch passed it over", "Launch did not reach it"
#: The reasons that are about the role's research, said once and cleared when the research is back.
RECHECKING = "its research is being made again, so it is offered once its gates are confirmed"
UNGRADED = "no Second Impression graded its posting, so it has no place here until a read does"
NO_BROWSER = "the browser could not be started, so its page was not opened; its packet is kept for the next Launch"
PLACES_FILLED = "the day's places were filled by the roles ahead of it"
RAN_OUT = "the run ended before its turn"
APP_STOPPED = "the app stopped while Launch was running"
FAILED_RUN = "the run ended with an error ({what}) before it was checked"


def is_note(why: str | None) -> bool:
    """Whether a `go_skip` is one of these notes, not a skip."""
    return bool(why) and why.startswith((PASSED, NOT_REACHED))  # type: ignore[union-attr]


def is_recheck(why: str | None) -> bool:
    return is_note(why) and RECHECKING in why  # type: ignore[operator]


def words(kind: str, why: str, when: str) -> str:
    """The sentence kept on the role: `kind` at `when` (the owner's own time), then why. One line of at most 300
    characters, the field's width."""
    return f"{kind} at {when}: {why}."[:300]
