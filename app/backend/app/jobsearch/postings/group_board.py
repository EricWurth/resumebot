"""A group's board recorded for one of its companies (2.54.4; narrowed in 2.55.1 after a measurement: the first build
judged 370 of 1,353 employers' own boards to be a group's, nearly all the employer's own under an odd slug, tenant code
or site id).

A board is a group's for an employer only on positive evidence: the part of its address that names the customer (its
slug, tenant, company or customer host; never the site or path part, such as a career site's name or a site id) carries
the whole name (or an alias) of ANOTHER employer in the owner's index, the board's parent, and does not carry this
employer's. A board with no other employer's name on it, however odd its slug, is the employer's own and is never
touched. A posting read from a group's board is the employer's only when it names it:

- **the feed's own company field** (`company`, `brand`, `hiringOrganization` and the like, top level of the item) says
  the employer: the posting is the employer's; it says the parent: the parent's; it names a third company: that
  company's (`company` is the name the feed gave, so the role is made under that company, found or made by name, as a
  job board's role naming its company is, never a name made from a host or slug);
- **no such field**: the posting's own title or text names the employer (a whole run of its name or an alias): the
  employer's;
- **neither**: the posting is the parent's, the employer the board carries. It is never stopped (every posting has a
  company).

A company field that names a company on a board that is not a group's changes nothing. Pure functions here;
`index.store` calls them and `move_roles` moves a role already made from a posting that now names another company."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import ats, stages

#: The line the first build stopped a posting under when it named no company of its group's board
#: (`js_postings.stop_gate_id`). Nothing stops under it now; a posting that still holds it is released at its next read
#: (`CLEARED`) or its next re-gate.
LINE = "group_board_company"

#: The keys of a feed's item that name the company a posting is for, compared with case and punctuation folded.
COMPANY_KEYS = frozenset({
    "company", "companyname", "brand", "brandname", "employer", "employername", "hiringorganization",
    "hiringorganisation", "organization", "organisation", "organizationname", "legalentity", "subsidiary"})
_WORDS = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Attribution:
    """Whose a posting of a group's board is: the company it is stored under."""

    company: str


@dataclass(frozen=True)
class Held:
    """A group's board as an employer holds it: the employer and the parent, the other employer whose name is on it."""

    employer: Any
    parent: Any


class Names:
    """The owner's employers by the names they go by (name, key, aliases), as a board's address spells them, to find
    whose name an address carries (`parent_of`)."""

    def __init__(self, rows: Iterable[Any]) -> None:
        self.by_name: dict[str, list[Any]] = {}
        for e in rows:
            for name in {resolve().spoken(n) for n in (e.name, e.key, *(getattr(e, "aliases", None) or [])) if n}:
                if len(name) >= 3:
                    self.by_name.setdefault(name, []).append(e)

    def carried(self, labels: list[str], besides: Any) -> Any | None:
        """The other employer (not `besides`) whose whole name is a run of whole words of one of the labels, the
        longest name first; None when none. A run of generic job-board words is no name."""
        res = resolve()
        best: tuple[int, Any] | None = None
        for label in labels:
            if res.generic(label):
                continue
            words = res._words(label)
            for i in range(len(words)):
                for j in range(i + 1, len(words) + 1):
                    run = words[i:j]
                    if not res.run_carries(tuple(run), tuple(words)):
                        continue
                    for e in self.by_name.get("".join(run), ()):
                        if e is not besides and getattr(e, "id", None) != getattr(besides, "id", None) and (
                                best is None or len(run) > best[0]):
                            best = (len(run), e)
        return best[1] if best else None


def resolve():
    from app.jobsearch.employers import resolve as module  # it imports this module's neighbours

    return module


def parent_of(employer: Any, names: Names) -> Any | None:
    """The parent of the employer's board when it is a group's (see the module's rule), else None."""
    system, board = getattr(employer, "ats", None), getattr(employer, "board", None)
    if not system or not board:
        return None
    labels = ats.customer_labels(system, board)
    if not labels or resolve().carries(employer, labels):
        return None
    return names.carried(labels, employer)


def held(employer: Any, names: Names) -> Held | None:
    """The employer's group board (`parent_of`), or None when its board is its own."""
    parent = parent_of(employer, names)
    return Held(employer, parent) if parent is not None else None


def label(employer: Any, names: Names | None = None) -> str:
    """What Where to look calls the employer's site: its name, and the parent whose board it holds when that is a
    group's (`parent_of`)."""
    parent = parent_of(employer, names) if names is not None else None
    return f"{employer.name} (on the {parent.name} group's board)" if parent is not None else employer.name


def _words(text: str | None) -> list[str]:
    return _WORDS.findall((text or "").lower())


def _runs(words: list[str], inside: list[str]) -> bool:
    """Whether `words` are a whole run of the words `inside`."""
    n = len(words)
    return bool(n) and any(inside[i:i + n] == words for i in range(len(inside) - n + 1))


def _names(employer: Any) -> list[list[str]]:
    """The employer's name and aliases as word lists: those with at least three letters in all."""
    out = []
    for name in (employer.name, *(getattr(employer, "aliases", None) or [])):
        words = _words(name)
        if len("".join(words)) >= 3:
            out.append(words)
    return out


def names_employer(employer: Any, said: str | None) -> bool:
    """Whether a company the feed gave is the employer: its words are a run of the employer's name (or an alias) or the
    other way round ("Acme Industries" for "Acme"); never a name that only shares letters."""
    words = _words(said)
    return bool(words) and any(_runs(words, name) or _runs(name, words) for name in _names(employer))


def mentions(employer: Any, text: str | None) -> bool:
    """Whether a text (a title, a description) names the employer: its name or an alias, as whole words."""
    inside = _words(text)
    return any(_runs(name, inside) for name in _names(employer))


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def said_company(item: Any) -> str | None:
    """The company the feed's own data says the posting is for: the first of `COMPANY_KEYS` in the item the posting
    was read from (or in the posting itself) with a name, a string or an object with a `name`; None when none."""
    sources = [item]
    raw = getattr(item, "raw", None)
    if isinstance(raw, Mapping):
        sources.insert(0, raw)
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key, value in source.items():
            if not isinstance(key, str) or _key(key) not in COMPANY_KEYS:
                continue
            if isinstance(value, Mapping):
                value = value.get("name") or value.get("legalName")
            if isinstance(value, str) and value.strip():
                return " ".join(value.split())[:200]
    return None


def attribute(group: Held, item: Any, title: str) -> Attribution:
    """Whose a posting read from the employer's group board is (see the module's rule)."""
    employer, parent = group.employer, group.parent
    said = said_company(item)
    if said:
        if names_employer(employer, said):
            return Attribution(employer.name)
        return Attribution(parent.name if names_employer(parent, said) else said)
    text = item.get("text") if isinstance(item, Mapping) else None
    if mentions(employer, title) or mentions(employer, text):
        return Attribution(employer.name)
    return Attribution(parent.name)


#: What a posting keeps no more of the first build's stop (`LINE`).
CLEARED = {"filtered_at": None, "filtered_by": None, "judged_by": None, "judged_by_version": None,
           "stop_gate": None, "stop_gate_id": None, "stop_hard_pass": None}


async def move_roles(session: AsyncSession, owner: str, moved: Iterable[Any]) -> int:
    """The roles already made from postings that now name another company (their `company` just changed): a role not yet
    applied for goes to that company (found by name or made, never made from a host), with its match key when no other
    role holds it. A role past Ready to Launch is the owner's and is left. Services flush. Returns how many moved."""
    from app.jobsearch.employers import core as employers
    from app.jobsearch.models import Opportunity

    done = 0
    for posting in moved:
        role = await session.get(Opportunity, posting.opportunity_id) if posting.opportunity_id else None
        if role is None or role.status not in stages.PRE_APPLY or role.company == posting.company:
            continue
        links = (posting.url, posting.apply_url, *(posting.links or []))
        employer = await employers.find_or_make(session, owner, posting.company, links=links)
        role.company = posting.company
        role.employer_id = employer.id if employer is not None else None
        if posting.match_key and posting.match_key != role.match_key:
            clash = await session.scalar(select(Opportunity.id).where(
                Opportunity.owner == owner, Opportunity.match_key == posting.match_key, Opportunity.id != role.id))
            if clash is None:
                role.match_key = posting.match_key
        done += 1
    if done:
        await session.flush()
    return done
