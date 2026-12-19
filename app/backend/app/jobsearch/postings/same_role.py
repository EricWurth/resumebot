"""Whether a role the app meets is one the owner already has (docs/PRD.md 28.8).

A role is stored under its match key (`gates.match_key`): the company and the title, lowercased, with the spaces
folded. That key is exact on purpose, because it is what keeps one row for one role. But one role is written more than
one way: the tracker has "Director, Product" where the employer's own site says "Director - Product", and a board says
"Acme, Inc." where the tracker says "Acme". Set side by side letter for letter, the second writing is a new role, and a
role the owner already applied to comes back as a new role.

So every place that sets a known role aside asks here: the search round's dedupe and the repeats inside one report
(`actions.py`), the nightly filter (`sift.py`) and the browser reader (`browser/reader.py`). A role is one the owner has
when

1. its match key is one a stored role has, or
2. its company and title read the same once folded (`writings`): the company as `employers.key_of` folds it ("Acme,
   Inc." and "Acme and Company" are "Acme", "(via Someone)" and "(Retail)" are left out), the title as
   `employer_posting.title_tokens` folds it (case, spacing, every comma and dash, "&" and "and", "Sr." and "Senior",
   "II" and "2", and a tag that only says where, "(Remote)"); or
3. a link of one names the same posting as a link of the other (`marks`): the same host and the same id, the id being
   what the job system puts at the end of the address or in its job parameter, and the companies fold to the same
   employer (`employers.key_of`), because a tracker row can carry another employer's posting link and a link across
   two employers is not a match. Both must carry an id. A link with no id says nothing, because two roles can share a
   careers page.

One kind of role has no company to hold a link's match to: a job the owner added by pasting its link, until research
reads the posting and names it (`models.is_unnamed`, docs/PRD.md 24.10). It is known by each job id its links carry
whatever the company of what asks (`Known.add`, `unnamed`), so the employer's own listing of that job, or the scout's
report of it, met before the name is known, is that role and not a second one. Once research names it, it is an
ordinary role again. A job board's host is folded to the board's name for these ids (`board_marks`): the same
the board job on `uk.board.example` and on `board.example` is one job.

A role's company is every name its employer goes by (`known_roles_for`), not only the one it was found under: a merge of
two employer records renames the one it keeps and leaves each role's company as it was found, and a board is read
under the record's name. Another employer with a similar name is another employer.

Nothing that tells two jobs apart is folded. Every word of the title that says what the job is stays, so "Director, X"
and "Senior Director, X" are two roles, and so are "Product Owner" and "Senior AI Product Owner". Where a fold would
lose words it is not used: a title with letters the fold cannot read (Japanese, an accent) is compared whole, and "C++"
and "C#" keep their symbol, because "C", "C++" and "C#" are three jobs. The place is not folded in either: it was never
part of a role's identity (the stored key has no place), so the same title in two cities is one role here as it always
was.

`Known` is the whole question, asked of an index of roles.

Pure functions and an index, and one read of the roles a writing could be (`known_roles_for`, made for the writings
asked about and kept by no one). Services flush; this writes nothing.

The folds are pure functions of their arguments, and every role and posting asks for them again (a company's name is
folded once for each of its roles, a title twice, an address twice, and the index made for a batch asks
for every one), so four of them are kept between calls (`lru_cache`): the company's key (`_company_key`), the title's
words (`_title_words`), what an address names (`_link_marks`) and a board's host (`_board_host`). A cache holds only
what its arguments make, so it is never stale; it is bounded, so it does not grow with every title the scout ever
read; and what it hands back is a string, a tuple or a frozen set, so no caller can change what the next one is given.
Making the index again from a large account's roles is far quicker with them than with none.
"""

import re
import uuid
from collections.abc import Iterable
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch import ats
from app.jobsearch.employers.core import key_of
from app.jobsearch.employers.follow import title_tokens
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import ADDED_LINK, ORIGIN_OWNER, Employer, JobPosting, Opportunity
from app.jobsearch.postings.coop import Cooperate
from app.sites import avoid

#: The query parameters that carry a posting's id: the ones the job systems and boards use for it. Any other parameter
#: names a filter, a page or a visitor, and says nothing.
_ID_PARAMS = frozenset({"gh_jid", "jid", "jobid", "job_id", "job", "jobreqid", "reqid", "req_id",
                        "requisitionid", "requisition_id", "opportunityid", "currentjobid", "jk", "vjk"})
#: A job system's own id key ends in this (`gh_jid`): any such key carries a posting's id.
_JID_SUFFIX = "_jid"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
#: A path segment that is itself the id: a number (`/jobs/view/3912345678`) or a requisition as a job system writes it
#: ("R-102345", "JR352235"; the number is the id).
_NUMBER = re.compile(r"[0-9]{5,}")
_REQUISITION = re.compile(r"[A-Za-z]{1,3}-?([0-9]{5,})")
#: An id inside the last segment: a slug that ends in it (`director-3912345678`) or starts with it (`7910947-manager`),
#: six digits or more because a slug also ends in a zip code; or the requisition a job system's title ends in after an
#: underscore (`Director_R-102345`, `Director_JR12345`, and `_R-102345-1` for a repost), five digits or more.
_SLUG_END = re.compile(r"(?:^|[-.])([0-9]{6,})$|_(?:[A-Za-z]{1,3}-?)?([0-9]{5,})(?:-[0-9]{1,2})?$")
_SLUG_START = re.compile(r"^([0-9]{6,})(?=[-_.])")
#: A number that is a day written out (20261013) is not an id.
_A_DAY = re.compile(r"20[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])")
#: "C++", "C#" and "F#" are not "C" and "F": a symbol stuck to a lone letter is spelt out before a title is folded.
_SYMBOL_WORD = re.compile(r"(?<![A-Za-z0-9])([A-Za-z])(\+\+|#)")


#: How many answers each cache keeps (`lru_cache`). A pass over the roles asks for each company, title and address in
#: turn, and a cache smaller than the pass misses on every ask (the one used longest ago is always the next one asked),
#: so each is a good deal larger than a pass over tens of thousands of roles: a title is kept once, for both of its
#: folds. The bound is what keeps a cache from growing with every title the scout reads.
_COMPANIES, _TITLES, _LINKS, _HOSTS = 2**13, 2**16, 2**16, 2**12


# --- the same company and title ---------------------------------------------------------------------------------


def _squash(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _unreadable(text: str | None) -> bool:
    """Whether a fold would lose letters from `text`. The folds read a-z and 0-9 only, so a letter beyond ASCII
    (Japanese, an accent) falls out, and two different words could fold to one."""
    return any(c.isalnum() and not c.isascii() for c in text or "")


@lru_cache(maxsize=_COMPANIES)
def _company_key(company: str | None) -> str:
    return _squash(company) if _unreadable(company) else (key_of(company) or _squash(company))


@lru_cache(maxsize=_TITLES)
def _title_words(title: str | None) -> tuple[str, str]:
    """A title's words folded the two ways `writings` keys it by: whole, then without a tag that only says where."""
    if _unreadable(title):
        words = _squash(title)
        return words, words
    spelt = _SYMBOL_WORD.sub(lambda m: f"{m[1]} {'plus plus' if m[2] == '++' else 'sharp'} ", title or "")
    return (" ".join(title_tokens(spelt, loose=False)) or _squash(title),
            " ".join(title_tokens(spelt, loose=True)) or _squash(title))


def writings(company: str | None, title: str | None) -> tuple[str, ...]:
    """The keys a company and title are known by once folded: one for the title whole (`s`) and one for the title
    without a tag that only says where (`l`), as `employer_posting.titles_match` has it. Two writings of one role share
    at least one. Empty when either folds to nothing."""
    firm = _company_key(company)
    whole, loosely = _title_words(title)
    keys = []
    for tag, words in (("s", whole), ("l", loosely)):
        if firm and words:
            keys.append(f"{tag}:{firm}|{words}")
    return tuple(keys)


# --- the same posting -------------------------------------------------------------------------------------------


def _path_ids(path: str) -> set[str]:
    """The ids a path carries. Only the places a job system puts a posting's own: a segment that is wholly an id or a
    requisition, and the end or start of the last segment. An id anywhere else in the path is a tenant's, a board's or
    a site's, which every posting of it shares (a job system's section, an organisation's number, a board of one), and
    says nothing."""
    segments = [s for s in unquote(path).split("/") if s]
    found = {m[1] for s in segments if (m := _REQUISITION.fullmatch(s))}
    if segments:
        last = segments[-1]
        if _UUID.fullmatch(last) or _NUMBER.fullmatch(last):
            found.add(last.lower())
        elif m := _SLUG_END.search(last):
            found.add(m[1] or m[2])
        elif m := _SLUG_START.match(last):
            found.add(m[1])
    return {token for token in found if not _A_DAY.fullmatch(token)}


def _ids(link: str) -> set[str]:
    """The ids an address carries: those in its path (`_path_ids`) and the value of a parameter that names the job."""
    text = link.strip()
    try:
        parts = urlsplit(text if "//" in text else f"//{text}")
        pairs = parse_qsl(parts.query)
    except ValueError:
        return set()
    found = _path_ids(parts.path)
    for name, value in pairs:
        value = value.strip().lower()
        key = name.lower()
        named = key in _ID_PARAMS or key.endswith(_JID_SUFFIX)
        if named and 4 <= len(value) <= 64 and any(c.isdigit() for c in value):
            found.add(value)  # an id has a digit in it: `job=engineering` is a category
    return found


@lru_cache(maxsize=_LINKS)
def _link_marks(link: str) -> frozenset[str]:
    """What one address names: each id it carries, with its host (`marks`)."""
    host = avoid.host_of(link)
    return frozenset(f"{host}#{token}" for token in _ids(link)) if host else frozenset()


def marks(links: Iterable[object]) -> frozenset[str]:
    """What links name: each id an address carries, with the address's host (`jobs.example.test#48213`), so two links
    name one posting when they share a mark, whatever else their addresses say (a title slug, a tracking parameter, a
    `www.`). A link with no id names no posting: it may be a careers page, and two roles can share one."""
    found: set[str] = set()
    for link in links:
        if isinstance(link, str):
            found |= _link_marks(link)
    return frozenset(found)


def board_host(host: str, boards: Iterable[str] = ()) -> str:
    """A job board's host as the board's name: a board is one site whichever country's address a posting is on
    (`uk.board.example` is `board.example`, as `analysis.site_of` folds it). `boards` are the owner's own job sites,
    besides the boards the app knows by name (`ats.BOARDS`). Any other host is its own name."""
    return _board_host(host, tuple(boards))


@lru_cache(maxsize=_HOSTS)
def _board_host(host: str, boards: tuple[str, ...]) -> str:
    """`board_host` for boards in the order they were given: the first that covers the host is its name, so the order
    is part of the question."""
    return next((b for b in (*ats.BOARDS, *boards) if avoid.covers(b, host)), host)


def board_marks(links: Iterable[object], boards: Iterable[str] = ()) -> frozenset[str]:
    """`marks` with a job board's host folded to its name (`board_host`), so one job's id is one mark whichever
    country's address of the board names it: `ca.board.example/jobs/view/3912345678` and
    `www.board.example/jobs/view/3912345678` are `board.example#3912345678`. The id of a job is the board's, not a
    country's; any other host keeps its own."""
    found: set[str] = set()
    for mark in marks(links):
        host, _, token = mark.partition("#")
        found.add(f"{board_host(host, boards)}#{token}")
    return frozenset(found)


def posting_links(posting: JobPosting) -> list[str | None]:
    """Every address a posting is known by: its own, its apply link and each link it appeared under."""
    return [posting.url, posting.apply_url, *(posting.links or [])]


# --- the roles the owner has ------------------------------------------------------------------------------------


class Known[T]:
    """Roles by every key above, answering which one a writing is. The first to add a key keeps it, so add the oldest
    first. `T` is whatever names a role to the caller (a row's id, a place in a list).

    The keys are kept in two layers, asked in turn for each key: the roles' own writings, then the other names their
    employers go by (`add_by_other_name`)."""

    def __init__(self) -> None:
        self._at: dict[str, T] = {}
        self._then: dict[str, T] = {}

    @staticmethod
    def _keys(company: str | None, title: str | None, links: Iterable[object], key: str | None) -> list[str]:
        """What a writing is known by, in the order it is asked: its exact keys, its folded ones, then its marks. A
        mark is the employer's as well: a tracker row can carry another employer's posting link, and a link is the same
        posting only for the same employer (a company with no name has no marks)."""
        # A new kind of key (a tag besides `_KEY_TAGS`) must also be given a rule in `known_roles_for`'s candidates.
        exact = match_key(company, title)
        keys = [f"x:{exact}"] if exact != "|" else []
        if key:
            keys.append(f"x:{key}")
        keys.extend(writings(company, title))
        firm = _company_key(company)
        if firm:
            keys.extend(f"m:{firm}|{mark}" for mark in sorted(marks(links)))
        return keys

    @staticmethod
    def _unnamed_keys(links: Iterable[object]) -> list[str]:
        """What a job the owner added by its link, with no name yet, is known by besides: each job id its links carry,
        with its host, and no company (`board_marks`)."""
        return [f"u:{mark}" for mark in sorted(board_marks(links))]

    def add(self, ident: T, company: str | None, title: str | None, links: Iterable[object] = (), *,
            key: str | None = None, unnamed: bool = False) -> None:
        """Put a role in. `key` is the match key it is stored under, when that is not what its company and title make
        (a tracker's own key column can be stale). `unnamed` is a job the owner added by its link that research has not
        named (`models.is_unnamed`): its company is no employer's, so it is also known by each id its links carry,
        whatever company asks (`find`)."""
        self._put(self._at, ident, company, title, links, key, unnamed)

    def add_by_other_name(self, ident: T, company: str | None, title: str | None, links: Iterable[object] = ()) -> None:
        """Put a role in under another name its employer goes by: the keys of that name are asked after every role's
        own."""
        self._put(self._then, ident, company, title, links, None, False)

    def _put(self, layer: dict[str, T], ident: T, company: str | None, title: str | None, links: Iterable[object],
             key: str | None, unnamed: bool) -> None:
        links = list(links)
        for item in [*self._keys(company, title, links, key), *(self._unnamed_keys(links) if unnamed else [])]:
            layer.setdefault(item, ident)

    def find(self, company: str | None, title: str | None, links: Iterable[object] = (), *,
             key: str | None = None) -> T | None:
        """The role this writing is, or None. `key` is a match key the writing is also known by (a posting's stored
        one). A writing's ids are asked of the jobs that are not named yet last, with no company: those are known by
        their ids alone."""
        links = list(links)
        for item in [*self._keys(company, title, links, key), *self._unnamed_keys(links)]:
            found = self._at.get(item)
            if found is None:
                found = self._then.get(item)
            if found is not None:
                return found
        return None


async def same_posting(session: AsyncSession, owner: str, company: str | None, title: str | None,
                       key: str) -> JobPosting | None:
    """The posting the owner's index already holds for this company and title: the earliest one under its match key
    `key`, else the earliest with the same company and title in another writing. None when there is none.

    No column holds the folded key, so the postings of a company whose name has this one's longest word in it are read
    (the id, the company and the title only) and folded here: a few for most companies, a board's whole list for the
    largest. A name with no word of three letters (nothing to narrow by) is not looked for in another writing."""
    posting = await session.scalar(select(JobPosting).where(
        JobPosting.owner == owner, JobPosting.match_key == key).order_by(JobPosting.first_seen).limit(1))
    wanted = set(writings(company, title))
    word = max(key_of(company).split(), key=len, default="")
    if posting is not None or not wanted or len(word) < 3:
        return posting
    rows = (await session.execute(select(JobPosting.id, JobPosting.company, JobPosting.title).where(
        JobPosting.owner == owner, JobPosting.company.icontains(word, autoescape=True)
    ).order_by(JobPosting.first_seen))).all()
    same = next((row.id for row in rows if wanted & set(writings(row.company, row.title))), None)
    return await session.get(JobPosting, same) if same is not None else None


#: The columns of a role that `known_roles_for` reads.
_ROLE_COLUMNS = (Opportunity.id, Opportunity.created_at, Opportunity.employer_id, Opportunity.match_key,
                 Opportunity.company, Opportunity.title, Opportunity.url, Opportunity.apply_url,
                 Opportunity.board_url, Opportunity.origin)


async def _put_in(known: Known[uuid.UUID], rows: list, called: dict[uuid.UUID, list[str]]) -> None:
    """Every role of `rows` (oldest first) put in under its own company, and under each other name its employer goes
    by: the loop is given back between roles."""
    coop = Cooperate()
    for row in rows:
        await coop()
        links = (row.url, row.apply_url, row.board_url)
        # `models.is_unnamed`, asked of the columns: a job the owner added by its link, which research has not named
        known.add(row.id, row.company, row.title, links, key=row.match_key,
                  unnamed=row.origin == ORIGIN_OWNER and row.company == ADDED_LINK)
        own = _squash(row.company)
        for name in called.get(row.employer_id, ()):
            if _squash(name) != own:
                known.add_by_other_name(row.id, name, row.title, links)


#: The tags of the keys `Known._keys` makes (`x:` exact, `s:` and `l:` writings, `m:` marks); `_unnamed_keys` makes
#: `u:`. `known_roles_for` has a rule for the roles that could hold each; a test fails on a tag not listed here.
_KEY_TAGS = ("x:", "s:", "l:", "m:")
#: How many values one statement of `known_roles_for` asks for (a statement has a parameter for each).
AT_ONCE = 500


def _slices(values: list, width: int = 1) -> Iterable[list]:
    """`values` in parts that ask for `AT_ONCE` parameters at most, `width` of them for each value."""
    step = max(AT_ONCE // width, 1)
    for at in range(0, len(values), step):
        yield values[at:at + step]


async def known_roles_for(session: AsyncSession, owner: str,
                          asked: Iterable[tuple[str | None, str | None, str | None, Iterable[object]]]
                          ) -> Known[uuid.UUID]:
    """The index of the owner's roles (the tracker's, a search's, one a gate stopped), oldest first, by role id, built
    only from the roles that could hold a key a writing in `asked` is looked up by: each `(company, title, stored
    key, links)` is what `Known.find` is later given. Nothing is kept between calls:
    it reads the roles as they are and returns an index of its own, so there is nothing to go stale.

    **The answers are the whole index's.** `find` is equality of a derived key, and the answer is the first role to
    hold the first key asked, the roles added oldest first. An index of every role that could hold a key that is asked
    for gives the same first holder of each, and a role that is no holder of one asked for is never missed: extra roles
    change nothing. A role could hold a key asked for when

    1. its stored key is one a writing asks for (`x:`: the unique index on the owner's keys);
    2. its company, folded as its keys fold it, is the company part of a key asked for: every part up to a `|` of every
       key, because a name or an id can hold one, and the stored key of either side can be stale (`x:`, the writings
       `s:` and `l:` and the marks `m:` all begin with the role's own company);
    3. its employer goes by a name that folds so (the other names: `add_by_other_name`); or
    4. it is a job the owner added by its link, which no company holds (`u:`): its company is `ADDED_LINK`, and every
       role of it is read (`_put_in` says which are unnamed), a handful.

    A role's company is looked for as the text of the column, never matched by a part of it (the folds drop words)."""
    keys: set[str] = set()
    for company, title, key, links in asked:
        keys.update(Known._keys(company, title, list(links), key))
    assert all(key[:2] in _KEY_TAGS for key in keys), "a kind of key `known_roles_for` has no rule for"
    stored = sorted({key[2:] for key in keys if key.startswith("x:")})
    # Every company part a role's key could begin with: the body of each key and each piece of it up to a `|`.
    parts = {""}
    for key in keys:
        body = key[2:]
        parts.add(body)
        parts.update(body[:at] for at, char in enumerate(body) if char == "|")

    def held(name: str | None) -> bool:
        return (_company_key(name) in parts or _squash(name) in parts
                or " ".join((name or "").split()).lower() in parts)

    found: dict[uuid.UUID, Any] = {}

    async def read(*where: Any) -> None:
        for row in (await session.execute(select(*_ROLE_COLUMNS).where(Opportunity.owner == owner, *where))).all():
            found[row.id] = row

    for some in _slices(stored):
        await read(Opportunity.match_key.in_(some))
    # The companies a role is filed under, with its employer: a role is read by both, which the index on the owner's
    # employer and company serves (a scan of every role's row for a company was most of the cost).
    pairs = [(employer, name) for employer, name in (await session.execute(
        select(Opportunity.employer_id, Opportunity.company).where(Opportunity.owner == owner).distinct())).all()
        if held(name) or name == ADDED_LINK]
    for some in _slices([name for employer, name in pairs if employer is None]):
        await read(Opportunity.employer_id.is_(None), Opportunity.company.in_(some))
    for some in _slices([pair for pair in pairs if pair[0] is not None], 2):
        await read(tuple_(Opportunity.employer_id, Opportunity.company).in_(some))
    named = (await session.execute(select(Employer.id, Employer.name, Employer.aliases).where(
        Employer.owner == owner))).all()
    called = {row.id: [str(name) for name in (row.name, *(row.aliases or [])) if name] for row in named}
    for some in _slices([employer for employer, names in called.items() if any(held(name) for name in names)]):
        await read(Opportunity.employer_id.in_(some))
    known: Known[uuid.UUID] = Known()
    await _put_in(known, sorted(found.values(), key=lambda row: (row.created_at, row.id)), called)
    return known
