"""The title screen (the owner, 2026-11-24): of a board's listing, only the rows whose title shares a word with the
words the owner searches for are worth opening. The screen decides one thing, which rows get a read of their own page
or a detail fetch; every row is still stored, a screened one as stopped with its reason, so a later change of the
words (the owner's saved criteria, or this module's lists) lets it through again: the re-gate that runs at each start
and at the night's read finds a screened row whose title passes now (`gating/regate.py`, `stale`) and judges it again
(`gating/check.py`, the line `LINE`).

**How.** The owner's own search words (`Criteria.screen_phrases`: each target role's example titles and its name, and
the search plan's phrases) are taken, less the generic words (`GENERIC`), with the short forms that stand for them
(`ALIASES`), and a listing title passes when it holds any one of what is left, as a whole word (a plural counts as its
singular: `fold`). `for_criteria` is the one way to get the words from the saved criteria, so every reader (the gate
check, the sift, the boards' detail reads) agrees. A generous single-word match on purpose: "Data engineer" passes for
"Data analyst" and the gates catch it later; "Timekeeper - Temporary" and "Payroll Implementation Manager" do not pass
for "IT Project Manager", because "manager" alone never counts.

**A title of generic words only** (the owner, 2026-12-03, adding "Chief of Staff", PRD 30.3a): a target title or search
phrase of two or more words, all generic, counts as a whole phrase, and a listing title passes when its words hold that
phrase as a contiguous run ("Chief of Staff, GTM Americas" passes; "Staff Accountant" and "Chief Engineer" do not). A
phrase of one generic word never counts. The phrases ride on the words (`ScreenWords.phrases`), so every reader that
passes the words along is unchanged.

**What it never does.** It never reads the blurb or anything but the title. It never stops a row when it has nothing to
go on: no target titles and no usable words or phrases, or a row with no title, pass everything. It is not a
stemmer and does not claim to be: it folds a plural to its singular and nothing else.

**The generic list** is a heuristic, English only, kept in code (no editor): ranks, levels and the words every
employer's titles share, which would let any title through. It is data of this module and the one place to change it.

**The alias list** (`ALIASES`) is the same kind of heuristic, English only, in code: a short form of a word the owner
searches for counts as that word, so "ePMO Lead" passes for a "program manager". It is added only when the owner's
own words hold a word the short form stands for, and only a true short form of that word: a field's own vocabulary
("scrum", "agile") is no short form of "program" and goes in the owner's target titles.
Never "pm" (it is also "5:00 PM") and never "it"."""

import re

#: A word of a title: a run of letters or digits (any script), so "Data-Analyst" is two words and "C++" is one.
_WORD = re.compile(r"[^\W_]+")

#: Words that never count alone, whatever the owner's titles: ranks and levels, roman and arabic numerals, the nouns
#: of a job's standing and the small words a title is joined with. What is left of a title is what it is about.
GENERIC = frozenset("""
manager managers senior sr junior jr lead leader head chief director directors associate assistant specialist
coordinator officer executive principal staff supervisor vp vice president intern trainee
i ii iii iv v vi vii viii 1 2 3 4 5 level grade tier remote hybrid onsite contract temporary temp
a an and of the for to in at on with or by as
""".split())

#: Short forms and what they stand for, in code and English only: (the words of the owner's that make the short forms
#: count, all of them needed; the short forms added). Never "pm" (a time of day) and never "it" (a pronoun).
ALIASES: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"program"}), frozenset({"pmo", "epmo", "pmp", "tpm", "prog", "proj"})),
    (frozenset({"project"}), frozenset({"pmo", "epmo", "pmp", "tpm", "prog", "proj"})),
    (frozenset({"management"}), frozenset({"mgmt"})),
    (frozenset({"analyst", "business"}), frozenset({"ba", "bsa"})),
    (frozenset({"ai"}), frozenset({"artificial"})),
    (frozenset({"artificial"}), frozenset({"ai"})),
)


def fold(word: str) -> str:
    """A word lowered and with a plural made singular: "analysts" is "analyst", "companies" "company", "boxes" "box".
    Nothing more (no stemmer): a word under four letters, or one ending in "ss", is left as it is."""
    word = word.lower()
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes", "sses")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words_of(text: str | None) -> list[str]:
    """The folded words of a title, in order."""
    return [fold(w) for w in _WORD.findall(text or "")]


class ScreenWords(frozenset):
    """The screen's words (a frozenset of folded words) and, beside them, `phrases`: the whole-phrase matches kept for
    target titles made only of generic words. Set operations return plain frozensets, which carry no phrases."""

    phrases: tuple[tuple[str, ...], ...] = ()

    def __new__(cls, words=(), phrases=()):
        self = super().__new__(cls, words)
        self.phrases = tuple(phrases)
        return self

    def __bool__(self) -> bool:
        return bool(len(self) or self.phrases)


def meaningful(phrases: list[str] | tuple[str, ...]) -> ScreenWords:
    """The words of the owner's target titles that count: every word of every title less the generic ones (a generic
    word is generic however it is written, plural or not), and the short forms they stand for (`ALIASES`). Empty when
    there are no titles or only single generic words, which means the screen passes everything. A phrase of two or
    more words, all generic, is kept whole in `.phrases`."""
    generic = {fold(g) for g in GENERIC}
    words = frozenset(w for phrase in phrases for w in words_of(phrase) if w not in generic)
    extra = frozenset(a for needs, added in ALIASES if needs <= words for a in added)
    kept: list[tuple[str, ...]] = []
    for phrase in phrases:
        run = tuple(words_of(phrase))
        if len(run) >= 2 and all(w in generic for w in run) and run not in kept:
            kept.append(run)
    return ScreenWords(words | extra if words else words, kept)


def for_criteria(criteria) -> ScreenWords:
    """The screen's words for the owner's saved criteria: the one place they are made, for every reader."""
    return meaningful(criteria.screen_phrases())


def passes(title: str | None, words: frozenset[str]) -> bool:
    """Whether a listing title is worth a read: it holds one of the `words` (`meaningful`) as a whole word. With no
    words to go on, or no title, it passes: the screen stops only what it can tell is off. It also passes when the
    title's words hold a kept phrase (`ScreenWords.phrases`) as a contiguous run."""
    if not words or not (title or "").strip():
        return True
    found = words_of(title)
    if any(w in words for w in found):
        return True
    for phrase in getattr(words, "phrases", ()):
        n = len(phrase)
        if any(tuple(found[i:i + n]) == phrase for i in range(len(found) - n + 1)):
            return True
    return False


def title_screen(title: str | None, phrases: list[str] | tuple[str, ...]) -> bool:
    """True when the title is worth a read for the owner's target titles (`phrases`), False when it is screened out."""
    return passes(title, meaningful(phrases))
