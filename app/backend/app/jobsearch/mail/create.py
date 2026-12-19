"""A mail about a role the app does not have makes that role (docs/PRD.md path 57; the owner, 2026-11-25: "Why don't we
set emails up as a second ingestion path. Then if a recruiter emails a lead, we can log it and make the original source
an email. Then it follows the same pattern").

Until now a mail moved or ended a role the app already had (`act.py`); a mail about one it did not have ended
`UNMATCHED` and was lost. Here the mail is a second way in beside the job boards. A classed mail makes a role when it
is one of the kinds that stand for a job the owner is in (an interview invitation, an application confirmation, an
offer) or one a recruiter put forward (outreach), it names an employer and a job title, and the app has no such role in
any stage. It never makes one for a rejection, a job alert, a newsletter, a digest or a mail it could not read.

The employer is the one the model read (`employer_said`), else the employer whose own address sent the mail (the
sender's domain is one of its sites', as `match.from_the_employer` tells). A mail that names none (an agency writing
about "a client") makes nothing. The employer is looked up by name and alias, so a role at an employer under another of
its names is the role the owner has (`same_role`: the company and title in any writing, in any stage, ended or not).

Where the role starts (the owner's decision 2): an interview invitation or an offer, in Active Discussion, and the
interview the invitation carries is added as it is for a matched role; a confirmation, in Applied; outreach at the
start, a Landing Zone role like a job board's find, which goes through the gates and the rankings as any find does.
A role in Applied or Active Discussion is never closed by a gate (`regate.MOVABLE`). The role is the mail's own
(`ORIGIN_EMAIL`, its board "Email"), and the mail row names it (`MailMessage.role_id`): the source is the email until
the app finds the employer's own posting by the lookup every role waits for (a role with no text is in Followup needed,
or built out when it is Applied or in talks: `chase.wanted`, `unbuilt.roles`), and a role whose posting is never found
stays with the mail as its only source (the noise rule leaves it open).

Services flush; the caller commits."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import stages
from app.jobsearch.employers import core as employers
from app.jobsearch.mail import act as mail_act
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import match as mail_match
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import ORIGIN_EMAIL, Employer, MailMessage, Opportunity
from app.jobsearch.postings import same_role
from app.mailmine.message import scrub_quote
from app.sites.models import Site
from app.timeutil import owner_today
from app.trail import service as trail

#: The kinds of mail that make a role, and the stage each makes it in. A confirmation and an interview invitation are
#: made at the start and moved by their own effect (`act.applied`, `act.interview`), so the move is written as it is
#: for a matched role; an offer is part of Active Discussion and moves nothing.
STARTS = {mail_kinds.CONFIRMATION: stages.LANDING_ZONE, mail_kinds.INTERVIEW: stages.LANDING_ZONE,
          mail_kinds.OFFER: stages.ACTIVE_DISCUSSION, mail_kinds.OUTREACH: stages.LANDING_ZONE}
BOARD = "Email"
SENTENCE = "Came in from a mail: its source is the email until its own posting is found."


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


async def employer_of(session: AsyncSession, owner: str, row: MailMessage) -> str:
    """The employer a mail is about, by name: the one the model read, else the employer whose own address sent it (a
    sender at a mailbox provider is no employer's). Empty when the mail names none."""
    said = _clean(row.employer_said)
    if said:
        return said
    sender = (row.sender_key or "").lower()
    if not sender or "@" in sender:
        return ""
    employers_ = list((await session.scalars(select(Employer).where(Employer.owner == owner))).all())
    sites: dict[uuid.UUID, list[str]] = {}
    for employer_id, url in (await session.execute(select(Site.employer_id, Site.url).where(
            Site.owner == owner, Site.employer_id.is_not(None)))).all():
        if employer_id is not None:
            sites.setdefault(employer_id, []).append(url)
    for employer in employers_:
        domains = mail_match.own_domains(employer, sites.get(employer.id, ()))
        if any(sender == d or sender.endswith("." + d) for d in domains):
            return employer.name
    return ""


async def the_role(session: AsyncSession, owner: str, company: str, title: str) -> uuid.UUID | None:
    """The role the owner already has for this company and title, in any stage, under any name its employer goes by."""
    return (await same_role.known_roles_for(session, owner, [(company, title, None, ())])).find(company, title)


async def make(session: AsyncSession, owner: str, row: MailMessage) -> Opportunity | None:
    """The role this mail is about, made, or None when the mail makes none: not a kind that makes one, or it names no
    employer or no job title. The caller has looked for a role the owner already has (`the_role`)."""
    start = STARTS.get(row.kind or "")
    title = _clean(row.title_said)
    company = await employer_of(session, owner, row)
    if start is None or not company or not title:
        return None
    from app.jobsearch.imports.tracker import slugify  # the tracker's module reads much of the job search

    employer = await employers.find_or_make(session, owner, company)
    name = employer.name if employer is not None else company
    role = Opportunity(
        id=uuid.uuid4(), owner=owner, slug=slugify(name, title), company=name, title=title, status=start,
        found=owner_today(), board=BOARD, match_key=match_key(name, title), origin=ORIGIN_EMAIL,
        employer_id=employer.id if employer is not None else None, fit_breakdown={}, gate_answers=[],
        sourced_at=None)  # not Sourced: its source is the mail until the app finds the employer's own posting
    with mail_act.dated(session, row):  # the role's first move is the mail's day, not the day the app read it
        session.add(role)
        await session.flush()
    row.role_id = role.id
    await trail.record(
        session, owner, event=mail_act.CREATED_EVENT, link=("opportunity", role.id), tier="routine",
        sentence=f"Added {title} at {name} from a mail: {SENTENCE}",
        detail=f'The mail of {row.day:%d %b %Y} from {scrub_quote(row.sender, 80)}: "{scrub_quote(row.subject, 160)}".')
    return role
