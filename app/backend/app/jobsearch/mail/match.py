"""Matching a message to a role (docs/PRD.md 14.5), on go_mail's matcher (`go_mail.match`: the employer by its whole
name in the message or the sender's address, or by an alias of one word with the role beside it, and the title in
the message's words).

A message is matched against the roles still in play (any stage before the end, and Gone Quiet, whose reply moves it
out: 14.6). `go_mail.match` gives each role `SURE` (its employer and its whole title), `UNSURE` (its employer, with
part of the title or none) or nothing. Then, as 14.5 reads:

- the message holds one role's whole title (of two titles where one holds the other, the longer): that role;
- **a mail about the owner's application** (a confirmation, a rejection, an interview request or an offer: kinds that
  move or end a role) that names an employer and one role's whole title is that role, whoever sent it and whatever the
  role's stage, Gated out and Closed included: the owner may have applied outside the app (the owner, 2026-11-26: "it
  literally says in the email what role its about"). Only a job board's mail that does not speak of an application is
  left out (its alerts and digests name roles too);
- **a confirmation, an interview request or an offer** that names an employer with exactly one role in play whose
  title holds every meaningful word of the title read (the owner's role 'Example Dept Planner' against a mail that says
  'Planner'): that role, whoever sent it (the owner, 2026-12-01). A rejection is left out: a wrong one ends a role;
- it names no title, and the kind of mail moves or ends a role (a confirmation, a rejection): only a role that kind may
  act on is meant (`can_take`), and when exactly one is, it is the role. A confirmation may move to Applied only a
  role the owner applied to or Launch opened, or one in Ready to Launch; a rejection may end only a role in Applied or
  Active Discussion, or one Gone Quiet that the owner applied to (the owner, 2026-11-04: a role found by a search and
  never applied to was moved to Applied by an update that named no job). With none such, or several, the candidates
  are returned and the owner decides;
- an interview request or an offer that names no title is the same: only a role the owner applied to (Applied, Active
  Discussion, an Applied move on record, or one Launch opened) may be meant (the owner, 2026-12-07: a placing firm's
  mail moved a scouted role he never applied to); and a mail from the sender whose earlier mail made a role (a role
  made from a mail, `create.py`) is about that role, though the employer it names is the sender's client;
- any other kind that names no title: one role at the employer is the role, whatever the title (nothing else could be
  meant), and several are candidates;
- otherwise nothing is guessed: the candidates are returned and the owner decides.

**Who sent it counts** (docs/PRD.md 14.5) when the mail does not name a whole title: it then names an employer's role
only when it comes from that employer's own domain (the registered domain of its website, its careers page or a site of
its own) or from a known job system's mail domain (`kinds.JOB_SYSTEMS`); a job board's (`kinds.JOB_BOARDS`) only when
its subject speaks of an application, as its alerts and digests name employers too (`kinds.may_name_a_role`). A
newsletter, a job alert or a forward that merely names the employer, or mail from anyone else, is not about the role:
the roles it names are returned as candidates, marked `unverified`; nothing moves or ends on it, and no decision is
raised (`act.py` records it in Activity).

Read-only; the database is read for roles, employers and their sites and nothing is written."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Row, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import off_turn, stages
from app.jobsearch.mail import kinds as mail_kinds
from app.jobsearch.mail import reader as go_mail
from app.jobsearch.models import ORIGIN_EMAIL, Employer, MailMessage, Opportunity, StageMove
from app.mailmine.message import Seen
from app.sites.models import Site

#: The roles a message can be about: in play, or Gone Quiet (a reply from the employer moves it out).
IN_PLAY = (*stages.OPEN, stages.GONE_QUIET)
#: The most candidates a decision lists.
MOST_CANDIDATES = 6


@dataclass
class Candidate:
    """A role, the names its company and employer record go by, and the registered domains of the employer's own sites
    (`own_domains`: where its mail comes from)."""

    role: Opportunity
    names: go_mail.Names
    domains: frozenset[str] = frozenset()
    #: Whether the role is in play (`IN_PLAY`). A role out of play (Gated out, Rejected, Withdrew) is matched only by a
    #: whole title in a mail about the owner's application.
    in_play: bool = True
    #: Whether the role was Applied at some time (a move into that stage, or out of it, is on record), so a role Gone
    #: Quiet, or moved back by hand, is still one the owner applied to.
    applied_before: bool = False
    #: The sender domains of the mails that made this role (`mail/create.py`; its origin is a mail): a later mail from
    #: the same sender is about it, though its employer is the sender's client (a placing firm's mail; 2026-12-07).
    mail_senders: frozenset[str] = frozenset()
    #: The role's title, folded once (`go_mail.fold`), so a message is not matched by folding it again for each message.
    title_folded: str = field(init=False, default="")

    def __post_init__(self) -> None:
        self.title_folded = go_mail.fold(self.role.title)


@dataclass
class Match:
    """What matching found: `role` when exactly one role is meant, else `candidates` (several that fit, nothing
    guessed, or the roles a message names though it did not come from their employer or a job system: `unverified`) or
    neither (no role of an employer the message names)."""

    role: Opportunity | None = None
    candidates: list[Opportunity] = field(default_factory=list)
    unverified: bool = False


def own_domains(employer: Employer | Row[Any] | None, site_urls: Iterable[str | None] = ()) -> frozenset[str]:
    """The registered domains an employer's own mail comes from: its website, its careers page and the sites of its own
    (`site_urls`). Not a job system's host, a job board's or a vendor's, which every employer of theirs shares
    (`pairs.domain_of`)."""
    from app.jobsearch.employers import pairs  # employers reads much of the job search

    urls = [*site_urls, *((employer.website, employer.careers_url) if employer is not None else ())]
    return frozenset(d for url in urls if (d := pairs.domain_of(url)))


async def candidates_of(session: AsyncSession, owner: str) -> list[Candidate]:
    """Every role of the owner's, in any stage (`Candidate.in_play` says which are in play), with the names its employer
    goes by (the company, and its employer record's name and aliases) and the domains its employer's own sites are on.
    The employers and sites are read by owner, not by a list of ids: a list this long binds a value for each."""
    roles = await off_turn.scalars_in_slices(session, select(Opportunity).where(Opportunity.owner == owner))
    # Only the columns matching reads of each employer, as rows, not records: a record is built (and its JSON decoded)
    # for each, and the owner has many.
    employers = {r.id: r for r in await off_turn.rows_in_slices(session, select(
        Employer.id, Employer.name, Employer.aliases, Employer.website, Employer.careers_url).where(
        Employer.owner == owner))}
    sites: dict[uuid.UUID, list[str]] = {}
    for employer_id, url in await off_turn.rows_in_slices(session, select(Site.employer_id, Site.url).where(
            Site.owner == owner, Site.employer_id.is_not(None))):
        if employer_id is not None:
            sites.setdefault(employer_id, []).append(url)
    # Every role the owner ever applied to: a move into Applied, or out of it (a role from before the app recorded its
    # coming in has only that). A handful, read by owner and stage and not by a list of the roles in play: such a list
    # binds a value for each role, and asyncpg refuses a statement of more than 32767.
    applied = set((await session.scalars(select(StageMove.role_id).where(
        StageMove.owner == owner,
        or_(StageMove.to_status == stages.APPLIED, StageMove.from_status == stages.APPLIED)).distinct())).all())
    # The sender of the mail that made a role: its first mail (`create.make` names the role on the mail it makes it
    # from; later mails matched to the role are not the making one).
    made_by: dict[uuid.UUID, set[str]] = {}
    seen_roles: set[uuid.UUID] = set()
    for role_id, sender in await session.execute(select(MailMessage.role_id, MailMessage.sender_key).where(
            MailMessage.owner == owner, MailMessage.role_id.is_not(None)).order_by(
            MailMessage.day, MailMessage.read_at)):
        if role_id is not None and role_id not in seen_roles:
            seen_roles.add(role_id)
            if sender and "@" not in sender:
                made_by.setdefault(role_id, set()).add(sender.lower())
    out = []
    # What an employer's own mail comes from and the names it goes by are the same for each of its roles: worked out
    # once for each employer, not once for each role (the parsing of every address is the cost).
    per_employer: dict[uuid.UUID, tuple[list[str], frozenset[str]]] = {}
    named: dict[tuple[str | None, uuid.UUID | None], go_mail.Names] = {}  # once for each
    for count, role in enumerate(roles):
        if count % off_turn.SLICE == off_turn.SLICE - 1:
            await asyncio.sleep(0)  # the loop is given back: this is pure computing, with no await of its own
        employer = employers.get(role.employer_id) if role.employer_id else None
        own: list[str | None] = [role.company, employer.name] if employer is not None else [role.company]
        if employer is None or role.employer_id is None:
            aliases, domains = [], frozenset()
        else:
            if role.employer_id not in per_employer:
                per_employer[role.employer_id] = (
                    [str(a) for a in (employer.aliases or [])], own_domains(employer, sites.get(role.employer_id, ())))
            aliases, domains = per_employer[role.employer_id]
        key = (role.company, role.employer_id)
        if key not in named:
            named[key] = go_mail.employer_names(own, aliases)
        out.append(Candidate(role, named[key], domains, applied_before=role.id in applied,
                             in_play=role.status in IN_PLAY,
                             mail_senders=frozenset(made_by.get(role.id, ())) if role.origin == ORIGIN_EMAIL
                             else frozenset()))
    return out


def all_keys(candidates: list[Candidate]) -> list[str]:
    """Every employer key of the roles in play (the header filter's: mail from an employer's own address is read)."""
    return sorted({k for c in candidates if c.in_play for k in (*c.names.keys, *c.names.loose)})


def from_the_employer(seen: Seen, candidate: Candidate) -> bool:
    """Whether the message came from the role's employer: the sender's domain is one of its own sites' (or a subdomain
    of one). A sender at a mailbox provider (a person's own address, the owner's forward) is no employer's."""
    sender = seen.sender_key.lower()
    return "@" not in sender and any(sender == d or sender.endswith("." + d) for d in candidate.domains)


#: The stages a mail naming no title may be about, by kind: a confirmation, a role the owner has applied to (or is in
#: Ready to Launch, or Launch opened); a rejection, a role that is Applied or in Active Discussion, or Gone Quiet after
#: the owner applied to it (docs/PRD.md 14.6: a rejection takes it to Rejected).
_APPLIED_TO = (stages.READY_TO_LAUNCH, stages.APPLIED, stages.ACTIVE_DISCUSSION)
_STILL_ALIVE = (stages.APPLIED, stages.ACTIVE_DISCUSSION)
#: The kinds whose move on a guess is a wrong one: they act only on a role they can be about (`can_take`).
NO_GUESS_KINDS = (mail_kinds.CONFIRMATION, mail_kinds.REJECTION, mail_kinds.INTERVIEW, mail_kinds.OFFER)
#: The kinds of mail about the owner's own application: one that names an employer and a role's whole title is that
#: role, from any sender and in any stage.
APPLICATION_KINDS = (mail_kinds.CONFIRMATION, mail_kinds.REJECTION, mail_kinds.INTERVIEW, mail_kinds.OFFER)
#: The kinds that act on the one role in play whose title holds every meaningful word of the title read, whoever sent
#: the mail (owner, 2026-12-01). Not a rejection: a wrong one ends a role, so it keeps the stricter rules.
OWN_TITLE_KINDS = (mail_kinds.CONFIRMATION, mail_kinds.INTERVIEW, mail_kinds.OFFER)


def can_take(kind: str | None, candidate: Candidate) -> bool:
    """Whether a mail of this kind that names no job title may be about this role. A confirmation: the owner applied to
    it (it is Applied or in Active Discussion, or a move into or out of Applied is on record) or Launch opened it
    (`go_opened_at`), or it is in Ready to Launch. An interview or an offer: the owner applied to it (Applied or Active
    Discussion, a move into or out of Applied on record) or Launch opened it; Ready to Launch is not enough (the owner,
    2026-12-07). A rejection: it is Applied or in Active Discussion, or Gone Quiet
    with a move into or out of Applied on record (a role whose posting closed before the owner applied is not). Any
    other kind: any role."""
    role = candidate.role
    if kind == mail_kinds.CONFIRMATION:
        return role.status in _APPLIED_TO or role.go_opened_at is not None or candidate.applied_before
    if kind == mail_kinds.REJECTION:
        return role.status in _STILL_ALIVE or (role.status == stages.GONE_QUIET and candidate.applied_before)
    if kind in (mail_kinds.INTERVIEW, mail_kinds.OFFER):
        return (role.status in (stages.APPLIED, stages.ACTIVE_DISCUSSION) or role.go_opened_at is not None
                or candidate.applied_before)
    return True


def _meaningful_words(title_folded: str) -> set[str]:
    return {w for w in title_folded.split() if w not in go_mail.TITLE_FILLER}


def _shares_a_word(said_words: set[str], title_folded: str) -> bool:
    """Whether the title read (its meaningful words) and a role's folded title share a word that says something of the
    role."""
    return any(w in said_words for w in title_folded.split())


def _holds_every_word(said_words: set[str], title_folded: str) -> bool:
    """Whether every word of the title read that says something of the role (at least one) is a word of the role's
    title: the role 'Example Dept Planner' holds the title 'Planner' read from a mail."""
    return bool(said_words) and said_words <= set(title_folded.split())


def match(seen: Seen, candidates: list[Candidate], kind: str | None = None, *, employer_said: str | None = None,
          title_said: str | None = None) -> Match:
    """Which role in play a message of this kind is about (see the module's docstring). `kind` is what the message was
    classed as; None or a kind that moves nothing on a guess keeps the one-role-at-the-employer rule.

    `employer_said` and `title_said` are what the model read as the employer and the job title (docs/PRD.md 14.5). A
    name counts only where it stands as the employer: when the model read an employer, a role whose employer is another
    is not offered, however its name appears in the text, unless the mail is from that role's own domain; a name inside
    the title is not an employer; and a job system's own name (its sender name and domain) is not the employer of the
    mail it carries. A mail that names a whole title which no role named shares any word of raises no decision."""
    system = mail_kinds.from_a_system(seen) and bool((employer_said or "").strip())
    bare = replace(seen, sender_name="", sender_key="") if system else seen
    # The message is folded once for all the roles it is tried against, not once for each.
    hay = go_mail.fold(f"{bare.subject} {bare.sender_name} {bare.text}")
    said_folded = go_mail.fold(title_said)
    said_title = said_folded.strip()
    named_in = hay.replace(f" {said_title} ", " ") if said_title else hay
    said_words = _meaningful_words(said_folded)
    named_by = []
    for c in candidates:
        from_them = from_the_employer(seen, c)
        said = go_mail.match_folded(hay, named_in, bare.sender_key, c.names, c.title_folded,
                                    employer_said=None if from_them else employer_said)
        if said is not None:
            named_by.append((c, said))
    if title_said and said_title:
        # The mail names a longer title than the role's ("Senior Designer" for the tracked "Designer"): that is another
        # job, which is not guessed onto the shorter one, though its words are all in the mail. A placing firm's mail
        # is the one exception (its longer title for the role it made, pinned in test_mail_order_guard).
        named_by = [(c, said) for c, said in named_by if not (
            said == go_mail.SURE and _held(c.role.title, title_said)
            and (mail_kinds.from_a_system(seen) or from_the_employer(seen, c)))]
    if kind in APPLICATION_KINDS and (not mail_kinds.from_a_system(seen) or mail_kinds.may_name_a_role(seen)):
        # About the owner's application and naming a whole title: that role, whoever sent it, in whatever stage.
        # When several equal titles hold (a live role and an old closed posting of the same name), the role in play is
        # the one meant: the out-of-play ones are set aside before the count.
        for pool in ([c for c, said in named_by if said == go_mail.SURE],
                     [c for c, said in named_by if said == go_mail.SURE and c.in_play]):
            sure_any = [c.role for c in pool]
            whole_any = [r for r in sure_any if not any(r.id != o.id and _held(r.title, o.title) for o in sure_any)]
            if len(whole_any) == 1:
                return Match(role=whole_any[0])
    named_by = [(c, said) for c, said in named_by if c.in_play]  # nothing else is matched to a role out of play
    if (kind in OWN_TITLE_KINDS and title_said
            and (not mail_kinds.from_a_system(seen) or mail_kinds.may_name_a_role(seen))):
        # The mail names the employer and a title that exactly one role in play holds word for word and more (a
        # department prefix the owner gave it): that role, whoever sent it. Several: nothing is guessed.
        holding = [c.role for c, _ in named_by if _holds_every_word(said_words, c.title_folded)]
        if len(holding) == 1:
            return Match(role=holding[0])
    if (kind in (mail_kinds.INTERVIEW, mail_kinds.OFFER) and not mail_kinds.from_a_system(seen)
            and "@" not in seen.sender_key and not any(said == go_mail.SURE for _, said in named_by)
            and not (title_said and said_title)):
        # A mail from the sender whose earlier mail made a role is about that role, though the employer it names is the
        # sender's client (a placing firm's mail; 2026-12-07), when it names no title. Several: nothing is guessed.
        made = [c.role for c in candidates if c.in_play and seen.sender_key.lower() in c.mail_senders]
        if len(made) == 1:
            return Match(role=made[0])
    if title_said and said_title:
        if not any(_shares_a_word(said_words, c.title_folded) for c, _ in named_by):
            return Match()
    if not named_by:
        return Match()
    if mail_kinds.may_name_a_role(seen):
        named = named_by
    elif theirs := [(c, said) for c, said in named_by if from_the_employer(seen, c)]:
        named = theirs  # from an employer's own address: it is about that employer's roles, not another it names
    else:
        return Match(candidates=[c.role for c, _ in named_by][:MOST_CANDIDATES], unverified=True)
    sure = [c.role for c, said in named if said == go_mail.SURE]
    # "Product Manager" is in "Senior Product Manager": a message with the longer title is about the longer, not both.
    whole = [r for r in sure if not any(r.id != o.id and _held(r.title, o.title) for o in sure)]
    if len(whole) == 1:
        return Match(role=whole[0])
    if not sure and kind in NO_GUESS_KINDS:
        # The message names no job: only a role this kind may act on is meant, and it must be the only one.
        fits = [c for c, _ in named if can_take(kind, c)]
        if len(fits) == 1:
            return Match(role=fits[0].role)
        return Match(candidates=[c.role for c in (fits if len(fits) > 1 else [c for c, _ in named])][:MOST_CANDIDATES])
    if len(named) == 1:
        return Match(role=named[0][0].role)
    return Match(candidates=[c.role for c, _ in named][:MOST_CANDIDATES])


def _held(short: str, long: str) -> bool:
    """Whether the short title is inside the longer one (and is not the same)."""
    a, b = go_mail.fold(short).strip(), go_mail.fold(long).strip()
    return a != b and f" {a} " in f" {b} "
