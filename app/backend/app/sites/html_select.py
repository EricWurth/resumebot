"""A small CSS selector engine for HTML recipes (docs/PRD.md path 49.2): the recipe's selectors are run over a page the
app fetched itself, without a browser, so the engine is the app's own, standard library only, and its grammar is closed:
what the recorder writes and nothing a page could turn into a program.

**Grammar.** One or more comma-separated selectors; each is compound parts joined by a space (a descendant) or `>` (a
child). A compound part is an optional tag and any of `#id`, `.class`, `[attr]`, `[attr=v]`, `[attr^=v]`, `[attr$=v]`,
`[attr*=v]` (the value quoted or bare, `i` after it for case-blind) and `:nth-of-type(n)`; it names at least one of
them. Anything else (`*`, `:not`, `+`, `~`, pseudo-elements, a brace or a script word) is refused by `check` with a
ValueError.

**The tree.** `parse` reads HTML tolerantly (a page's own mistakes are not ours): void tags have no children, a `li`,
`p`, `td`, `tr`, `option`, `dt` or `dd` that is not closed ends where the next of its kind starts, a stray end tag is
ignored, and nesting deeper than `DEPTH_MAX` is flattened. No script runs; `script`, `style`, `template` and `noscript`
hold no text. Nothing here recurses over the page, so a hostile page cannot overflow the stack."""

import re
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

#: The longest selector (as in `skills.SELECTOR_MAX`), the deepest nesting kept, the most HTML read and elements kept.
SELECTOR_MAX = 200
DEPTH_MAX = 400
HTML_MAX = 8_000_000
ELEMENTS_MAX = 400_000

VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                  "track", "wbr"})
SILENT = frozenset({"script", "style", "template", "noscript", "head"})
#: Tags that start a new line of text.
BLOCKS = frozenset({"address", "article", "aside", "blockquote", "br", "dd", "details", "div", "dl", "dt", "fieldset",
                    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
                    "main", "nav", "ol", "p", "pre", "section", "table", "tr", "ul"})
#: What a start tag of a key ends when it is the open element on top.
ENDS = {"li": {"li"}, "p": {"p"}, "td": {"td", "th"}, "th": {"td", "th"}, "tr": {"td", "th", "tr"},
        "option": {"option"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}}


class Node:
    """An element: its tag, attributes (lowercase names, values as written), parent and children (elements and text)."""

    __slots__ = ("tag", "attrs", "parent", "children", "index", "seen")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None") -> None:
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: list[Node | str] = []
        self.index = 0  # its place among its parent's elements of the same tag, from 1
        self.seen: dict[str, int] = {}  # how many children of each tag it has had

    def get(self, name: str) -> str | None:
        return self.attrs.get(name.lower())

    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def elements(self):
        """Every element below this one, in document order (no recursion)."""
        stack = [c for c in reversed(self.children) if isinstance(c, Node)]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(c for c in reversed(node.children) if isinstance(c, Node))

    def text(self, apart: str = "") -> str:
        """The words under this element as a visitor reads them: block elements and `br` start a line, runs of spaces
        are one, blank lines are dropped; script, style and the like hold none. `apart` stands between the words of two
        elements, which a page may print with nothing between them."""
        parts: list[str] = []
        stack: list[Node | str] = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                parts.append(item)
                continue
            if item.tag in SILENT:
                continue
            if item.tag in BLOCKS:
                stack.append("\n")
            stack.extend(reversed(item.children))
            if item.tag in BLOCKS:
                parts.append("\n")
        lines = (" ".join(line.split()) for line in apart.join(parts).split("\n"))
        return "\n".join(line for line in lines if line)


class Builder(HTMLParser):
    """The tree (`root`) of what it is fed: a whole page (`parse`), or the tags another parser hands on."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.stack = [self.root]
        self.count = 0

    def handle_starttag(self, tag, attrs):
        top = self.stack[-1]
        closes = ENDS.get(tag)
        if closes:
            while len(self.stack) > 1 and self.stack[-1].tag in closes:
                self.stack.pop()
            top = self.stack[-1]
        if self.count >= ELEMENTS_MAX:
            return
        self.count += 1
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs if k}, top)
        node.index = top.seen[tag] = top.seen.get(tag, 0) + 1
        top.children.append(node)
        if tag not in VOID and len(self.stack) < DEPTH_MAX:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and len(self.stack) > 1 and self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse(html: str) -> Node:
    """The page as a tree. Never raises: a page that is no HTML at all is an empty tree."""
    builder = Builder()
    try:
        builder.feed(str(html or "")[:HTML_MAX])
        builder.close()
    except Exception:  # a page's own mistakes are not ours
        pass
    return builder.root


# --- the title of a posting's link --------------------------------------------------------------------------------

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
#: Parts of a posting's address that are the site's own words, never the posting's title.
_PATH_WORDS = frozenset({"job", "jobs", "career", "careers", "position", "positions", "opening", "openings", "apply",
                         "detail", "details", "view", "posting", "requisition"})
#: Words that name a job. An address's part with none may as well be a place or a team ("new-york", "human-resources"),
#: so it is not taken for a title; a title with none keeps the link's whole words. Left out: words that name teams and
#: places as often ("sales", "partner", "tech", "head").
_JOB_WORDS = frozenset((
    "accountant administrator adviser advisor advocate agent aide analyst apprentice architect artist assembler "
    "assistant associate attendant attorney audiologist auditor barista bartender bookkeeper broker buyer caregiver "
    "carpenter cashier chaplain chef chemist chief cleaner clerk clinician cna coach coder consultant controller "
    "coordinator counsel counselor crna curator custodian dentist designer developer dietitian director dispatcher "
    "driver editor educator electrician engineer estimator examiner executive fellow foreman generalist geologist "
    "handler helper housekeeper hygienist inspector installer instructor intern interpreter investigator janitor "
    "laborer lawyer lead leader librarian lpn lvn machinist manager mechanic merchandiser nurse nutritionist officer "
    "operator optometrist organizer painter paralegal paramedic pathologist pharmacist phlebotomist photographer "
    "physician planner plumber practitioner president principal producer professor programmer psychiatrist "
    "psychologist receptionist recruiter registrar representative researcher rn scheduler scientist secretary "
    "sonographer specialist strategist superintendent supervisor surgeon surveyor teacher technician technologist "
    "teller therapist trainer translator treasurer tutor underwriter veterinarian vp welder worker writer"
).split())


def _title_words(text: str) -> list[str]:
    """The words of a title or of an address's part, lower-case; one that holds a digit (an id, a count) is none."""
    found = re.findall(r"[^\W_]+", re.sub(r"['\u2019]", "", text).lower())
    return [w for w in found if not any(c.isdigit() for c in w)]


def _says(text: str, title: list[str]) -> bool:
    """Whether a text holds the words of a title, whole and in a row."""
    words = _title_words(text)
    return any(words[i:i + len(title)] == title for i in range(len(words) - len(title) + 1))


def _address_title(href: str) -> list[str]:
    """The words the last part of a posting's address that has any says: its title, on the sites that write it there."""
    for part in reversed(urlsplit(href).path.split("/")):
        words = _title_words(unquote(part))
        if words and not set(words) <= _PATH_WORDS:
            return words
    return []


def names_job(text: str) -> bool:
    """Whether a text holds a word that names a job ("Programs Director", not "New York" or "Human Resources")."""
    return not _JOB_WORDS.isdisjoint(_title_words(text))


def link_title(a: Node, href: str) -> str | None:
    """The title in a posting's link, when a part of the link is surely it (docs/PRD.md 49.2): a link that is the
    whole row holds the place, the work type and the date too. None when no part is, and the link's whole words stay:
    its first part may be a label, a place or a date.

    The title the address says is believed only when it names a job: the address may say a place or a team instead. It
    is taken where the link, or the heading inside it, opens with it and names no other job after it, and where a part
    is exactly it and the heading does not say it (an employer or a team above the title). A heading inside the link is
    the title otherwise, the first that says the address's title before any other; but one that names no job is no
    title when the rest of the link names a job, or holds what the address says and the heading does not."""
    said = _address_title(href)
    title = said if names_job(" ".join(said)) else []
    headings = [n for n in a.elements() if n.tag in _HEADINGS and n.text()]
    scope = next((h for h in headings if title and _says(h.text(), title)), headings[0] if headings else a)
    if headings:
        elsewhere = bool(said) and not _says(scope.text(), said) and _says(a.text(" "), said)
        if title and elsewhere and (exact := [p for p in _parts(a) if _title_words(p) == title]):
            return min(exact, key=len)
        if not names_job(scope.text()) and (elsewhere or names_job(a.text(" "))):
            return None
    words = _title_words(scope.text(" "))
    if title and words[:len(title)] == title and not names_job(" ".join(words[len(title):])):
        if opening := [p for p in _parts(scope) if _title_words(p)[:len(title)] == title]:
            return min(opening, key=len)
    return scope.text().split("\n")[0] if headings else None


def _parts(scope: Node) -> list[str]:
    """The texts an element is made of: each line of it and of every element in it, and the words it opens with before
    any element."""
    parts = [line for n in (scope, *scope.elements()) for line in n.text().split("\n")]
    first = next((c for c in scope.children if not isinstance(c, str) or c.strip()), None)
    if isinstance(first, str):
        parts.append(" ".join(first.split()))
    return parts


# --- selectors ----------------------------------------------------------------------------------------------------

_IDENT = r"-?[A-Za-z_][\w-]*"
_VALUE = r"\"[^\"]{0,80}\"|'[^']{0,80}'|[^\]\s\"'\\]{1,80}"
_PART = re.compile(
    rf"(?P<tag>{_IDENT})|#(?P<id>{_IDENT})|\.(?P<cls>{_IDENT})"
    rf"|\[\s*(?P<attr>{_IDENT})\s*(?:(?P<op>[\^$*]?=)\s*(?P<val>{_VALUE})(?P<ci>\s+i)?)?\s*\]"
    r"|:nth-of-type\(\s*(?P<nth>\d{1,3})\s*\)")


_STEP = re.compile(r"\s*>\s*|\s+")


class _Compound:
    def __init__(self) -> None:
        self.tag: str | None = None
        self.id: str | None = None
        self.classes: list[str] = []
        self.attrs: list[tuple[str, str | None, str | None, bool]] = []
        self.nth: int | None = None


def _split(selector: str) -> list[str]:
    """The comma-separated selectors, a comma inside brackets or quotes left alone."""
    out, depth, quote, last = [], 0, "", 0
    for i, ch in enumerate(selector):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(selector[last:i])
            last = i + 1
    out.append(selector[last:])
    return out


def _compile_one(text: str) -> list[tuple[str, _Compound]]:
    """The compounds of one selector with the combinator that joins each to the one before it (the first has " ")."""
    text = text.strip()
    if not text:
        raise ValueError("a selector is empty")
    chain: list[tuple[str, _Compound]] = []
    pos, comb = 0, " "
    while pos < len(text):
        compound, start = _Compound(), pos
        while pos < len(text):
            m = _PART.match(text, pos)
            if m is None:
                break
            pos = m.end()
            if m["tag"]:
                if compound.tag or compound.id or compound.classes or compound.attrs or compound.nth:
                    raise ValueError("a tag comes first in a compound selector")
                compound.tag = m["tag"].lower()
            elif m["id"]:
                compound.id = m["id"]
            elif m["cls"]:
                compound.classes.append(m["cls"])
            elif m["attr"]:
                val = m["val"]
                if val and val[0] in "\"'":
                    val = val[1:-1]
                compound.attrs.append((m["attr"].lower(), m["op"], val, bool(m["ci"])))
            else:
                compound.nth = int(m["nth"])
        if pos == start:
            raise ValueError(f"selector not allowed here: {text[pos:pos + 20]!r}")
        chain.append((comb, compound))
        if pos >= len(text):
            break
        step = _STEP.match(text, pos)
        if step is None:
            raise ValueError(f"selector not allowed here: {text[pos:pos + 20]!r}")
        comb, pos = (">" if ">" in step.group() else " "), step.end()
        if pos >= len(text):
            raise ValueError("a selector cannot end on a combinator")
    return chain


_CACHE: dict[str, list[list[tuple[str, _Compound]]]] = {}


def compile_selector(selector: str) -> list[list[tuple[str, _Compound]]]:
    """The selector as its alternatives, each a chain of compounds. ValueError says why a selector is not allowed."""
    if not isinstance(selector, str) or not selector.strip() or len(selector) > SELECTOR_MAX:
        raise ValueError(f"a selector is 1 to {SELECTOR_MAX} characters")
    got = _CACHE.get(selector)
    if got is None:
        got = [_compile_one(part) for part in _split(selector)]
        if len(_CACHE) > 500:
            _CACHE.clear()
        _CACHE[selector] = got
    return got


def check(selector: str) -> str:
    """The selector as given when it is inside the grammar, else ValueError."""
    compile_selector(selector)
    return selector


def _attr_ok(node: Node, name: str, op: str | None, value: str | None, blind: bool) -> bool:
    have = node.attrs.get(name)
    if have is None:
        return False
    if op is None:
        return True
    want = value or ""
    if blind:
        have, want = have.lower(), want.lower()
    if op == "=":
        return have == want
    if op == "^=":
        return bool(want) and have.startswith(want)
    if op == "$=":
        return bool(want) and have.endswith(want)
    return bool(want) and want in have


def _is(node: Node, c: _Compound) -> bool:
    if c.tag and node.tag != c.tag:
        return False
    if c.id and node.attrs.get("id") != c.id:
        return False
    if c.classes and not set(c.classes) <= set(node.classes()):
        return False
    if c.nth and node.index != c.nth:
        return False
    return all(_attr_ok(node, *a) for a in c.attrs)


def _matches(
    node: Node, chain: list[tuple[str, _Compound]], at: int, dead: set[tuple[int, int, int]] | None = None
) -> bool:
    """Whether `node` is the element the compound `chain[at]` names and the compounds before it hold above it. `dead`
    remembers the (chain, element, position) triples that failed, so a descendant combinator never retries one."""
    if dead is None:
        dead = set()
    key = (id(chain), id(node), at)
    if key in dead:
        return False
    if not _is(node, chain[at][1]):
        dead.add(key)
        return False
    if at == 0:
        return True
    comb = chain[at][0]
    above = node.parent
    if comb == ">":
        if above is not None and above.tag != "#root" and _matches(above, chain, at - 1, dead):
            return True
    else:
        while above is not None and above.tag != "#root":
            if _matches(above, chain, at - 1, dead):
                return True
            above = above.parent
    dead.add(key)
    return False


def matches(node: Node, selector: str) -> bool:
    return any(_matches(node, chain, len(chain) - 1, set()) for chain in compile_selector(selector))


def select(root: Node, selector: str) -> list[Node]:
    """Every element below `root` the selector names, in document order."""
    chains = compile_selector(selector)
    dead: set[tuple[int, int, int]] = set()
    return [n for n in root.elements() if any(_matches(n, chain, len(chain) - 1, dead) for chain in chains)]


def select_one(root: Node, selector: str) -> Node | None:
    chains = compile_selector(selector)
    dead: set[tuple[int, int, int]] = set()
    return next((n for n in root.elements() if any(_matches(n, chain, len(chain) - 1, dead) for chain in chains)), None)


def closest(node: Node, selector: str) -> Node | None:
    """The element itself or the nearest ancestor the selector names, or None."""
    compile_selector(selector)
    here: Node | None = node
    while here is not None and here.tag != "#root":
        if matches(here, selector):
            return here
        here = here.parent
    return None
