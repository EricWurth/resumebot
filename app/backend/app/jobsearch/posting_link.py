"""What a posting's stored link keeps (docs/PRD.md path 32, 32.7; the owner, 2026-11-24: "We should make sure we strip
all of the optional parameters off posting urls, the "?" stuff."): the address, its path, and only the query parameters
that name the posting itself, never the fragment. A tracking parameter (`utm_*`, `source`, `gh_src`) or a view one
(`sort`, `page`, `lang`) always goes. Which parameters name a posting is data:

  - on a host a runbook's `address` covers (`address.keep_query`, and every query key its `one_posting` rules read, so
    a rule that finds a posting by a parameter keeps it): that runbook's own list, and nothing else of the query;
  - on any other host: a parameter whose name is an id-like key (`id`, `jobid`, `gh_jid`, `req`, `posting`, `job`) and
    whose value looks like an id (it holds a digit, or is a GUID).

Two guards keep a link from turning into another page (never two postings made one): when the strict result no longer
names one posting (`address.is_single_posting`) the parameters whose values look like ids stay, and when even that
loses a shape the original named, the link keeps everything but the tracking. A link that names no one posting (a
search, a listing) loses only its tracking and fragment: a search keeps its filters. Postings are compared by the
stripped address (`browser.reader.canonical`, `ext_form`), so a link with the dropped parameters and one without are the
same posting. Pure: it reads an address and the registry, nothing else."""

import re
from typing import NamedTuple
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from app.jobsearch import address as address_
from app.jobsearch.adapters import id_like
from app.sites import address_rules, registry

#: Parameters that only say how a visitor arrived: dropped from every link, whatever a runbook names.
_TRACKING = re.compile(
    r"^(utm_.*|trk.*|trackingid|refid|ref|referrer|src|source|from|ebp|midtoken|midsig|lipi|lici|eid|fbclid|gclid|"
    r"msclkid|vjs|mc_.*|campaign|gh_src|icid|gad_.*|_ga|_gl|mkt_tok|sid|fb_.*|dclid|yclid|ttclid)$", re.I)
#: Parameters that only say how a page is shown: dropped, unless the link needs one to be a posting at all (the last
#: guard).
_VIEW = re.compile(r"^(sort|sortby|order|orderby|start|offset|limit|page|pagenum|pageno|p|facets?|filters?|locale|lang|"
                   r"language|hl|view|mode|ss|tab|display|size|per_?page)$", re.I)
#: A name that is an id's: `id`, `jobid`, `gh_jid`, `jid`, `req`, `reqid`, `job`, `posting`, `opportunityid`, `jo_num`.
_ID_NAME = re.compile(r"(^|[_-])(id|jid|job|jobs|req|reqs|posting|postings|pid|jk|jl|num|number|no|code)$|"
                      r"(id|num|number)$", re.I)
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_ID_VALUE = re.compile(r"[A-Za-z0-9._~-]{1,100}")


def _id_value(value: str) -> bool:
    """Whether a parameter's value looks like an id: a GUID, or one word that holds a digit."""
    return bool(_GUID.fullmatch(value) or (_ID_VALUE.fullmatch(value) and any(c.isdigit() for c in value)))


def named_by_runbook(host: str) -> frozenset[str] | None:
    """The query parameters the runbook of this host names as a posting's (lower case), or None when the host's runbook
    says nothing of addresses (the generic rule decides)."""
    runbook = registry.for_host(host)
    if runbook is None or not getattr(runbook, "address", None):
        return None
    found: set[str] = {str(k).lower() for k in (*(runbook.address.get("keep_query") or ()),
                                                 *(runbook.address.get("search_query") or ()))}
    sources = [r for key in address_rules.KEYS if (rules := address_rules.rules(runbook, key)) for r in rules]
    for rule in sources:
        found |= {k for k, _ in rule.query}
        found |= {s[6:] for _, s in rule.capture if s.startswith("query:")}
    if not found and "one_posting" not in runbook.address:
        return None
    return frozenset(found)


class SearchState(NamedTuple):
    """A stored link that is a saved search on a careers home: `home` is the careers home with the search left off (the
    page a person opens), `words` what the saved search held (a title's words or a posting's number, as written)."""

    home: str
    words: str


def search_state(link: object) -> SearchState | None:
    """The saved search a stored link is, or None for a link that is a posting's own page or is on a host whose
    runbook names no search parameter. A link is a saved search when its host's runbook says a query parameter holds
    search words (`address.search_query`), the link carries one with a value, and the link names no one posting
    (`address.is_single_posting`): such a link opens the careers home, whatever it was saved as, so it is never opened
    cold (the owner, 2026-12-06). The decision is made from the runbook's data and the link's own query, never a site's
    name. Pure."""
    given = link.strip() if isinstance(link, str) else ""
    try:
        parts = urlsplit(given)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or not parts.query:
        return None
    runbook = registry.for_host(host)
    names = {str(k).lower() for k in (getattr(runbook, "address", None) or {}).get("search_query") or ()}
    if not names or address_.is_single_posting(given):
        return None
    segments = _segments(parts.query)
    held = [value for _, name, value in segments if name.lower() in names and value.strip()]
    if not held:
        return None
    home = _rebuild(parts, [seg for seg in segments if seg[1].lower() not in names])
    return SearchState(home, " ".join(held[0].split()))


def _segments(query: str) -> list[tuple[str, str, str]]:
    """The query's parts as written, each with its decoded name and value (an empty part, as in `a=1&&b=2` or a
    trailing `&`, is left out)."""
    out = []
    for raw in query.split("&"):
        if raw:
            name, _, value = raw.partition("=")
            out.append((raw, unquote_plus(name), unquote_plus(value)))
    return out


def _rebuild(parts, segments) -> str:
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(raw for raw, _, _ in segments), ""))


def _strong(value: str) -> bool:
    """A value that can only be an id: a GUID, five digits in a row, or a long run of hex."""
    return bool(_GUID.fullmatch(value) or re.search(r"\d{5,}", value) or re.fullmatch(r"[0-9a-fA-F]{16,}", value))


def _path_names_posting(path: str) -> bool:
    return any(id_like(part) for part in path.split("/") if part)


def clean(link: object) -> str:
    """`link` as a posting's link is stored: the fragment gone, and the query only what names the posting. Anything that
    is not a web address with a host comes back as given (less the spaces around it); a parameter that stays is kept
    as it was written."""
    given = link.strip() if isinstance(link, str) else ""
    if not given or "?" not in given and "#" not in given:
        return given
    try:
        parts = urlsplit(given)
        host = (parts.hostname or "").lower()
    except ValueError:
        return given
    if parts.scheme not in ("http", "https") or not host:
        return given
    segments = _segments(parts.query)
    bare = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    if not segments:
        return bare
    untracked = [seg for seg in segments if not _TRACKING.match(seg[1])]
    if not address_.is_single_posting(given):
        # A link that names no one posting (a search, a listing) loses only its tracking: it keeps its filters.
        return _rebuild(parts, untracked)
    named = named_by_runbook(host)
    if named is not None:
        kept = [seg for seg in untracked if seg[1].lower() in named]
    else:
        kept = [seg for seg in untracked
                if _ID_NAME.search(seg[1]) and _id_value(seg[2]) and not _VIEW.match(seg[1])]
        if not kept and not _path_names_posting(parts.path):
            # The id is only in the query, under a name nothing says is one's: it still names the posting.
            kept = [seg for seg in untracked if not _VIEW.match(seg[1]) and _strong(seg[2])]
    out = _rebuild(parts, kept) if kept else bare
    if address_.is_single_posting(out):
        return out
    # The strict result names no one posting any more: the parameters whose values look like ids stay, and then,
    # failing that, everything but the tracking.
    ids = [seg for seg in untracked if not _VIEW.match(seg[1]) and _id_value(seg[2])]
    wider = _rebuild(parts, ids) if ids else bare
    if address_.is_single_posting(wider):
        return wider
    loose = _rebuild(parts, untracked)
    return loose if address_.is_single_posting(loose) else (wider if ids else out)


def ext_form(ext_id: str, link: object = None) -> str:
    """A posting's id as the index keeps it, when the reader made the id of the link (the link itself, or its path and
    query): the same link-form with the dropped parameters gone, so a link with them and one without are one posting.
    Any other id (a job system's own) comes back as it is. `link` is the posting's address, which says the host a path
    form belongs to."""
    if ext_id.startswith(("http://", "https://")):
        return clean(ext_id)
    if ext_id.startswith("/") and "?" in ext_id:
        try:
            parts = urlsplit(link) if isinstance(link, str) else None
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
            return ext_id
        base = f"{parts.scheme}://{parts.netloc}"
        stripped = clean(base + ext_id)
        return stripped[len(base):] if stripped.startswith(base) else ext_id
    return ext_id
