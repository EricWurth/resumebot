"""The Hard pass gate that searches one part of a posting for the user's terms (docs/PRD.md 30.4, 30.12). Pure code: the
part is cut from the held text by `research/posting_parts.py` (never by a model, never stored), the terms are whole
words in any case (`dials.title_hits`), and a sentence that holds one is the sentence the stop quotes.

What a gate says of one posting, `judge`:
- no terms listed: nothing to say (unknown, passes);
- no text held yet: unknown, passes, and the gate-facts step reads the role once its text comes;
- the part is not in the posting: passes, with a note naming the part (never the whole text instead);
- no term in the part: passes;
- a term in a sentence of the part and no Claude check: stops, naming the part, the sentence and the term;
- a term and the Claude check on: the matching sentences (and only they) go to the short Claude read
  (`gate_facts.ASK_TERMS`), whose answer is stored with the line it quotes: yes stops, no passes, none yet is unknown
  (the role passes meanwhile). The answer is stored under `key`, which changes when the part or the terms do, so an
  edited gate is asked again and never judged on an answer given to other words.

Nothing here names a person, an employer, a site or a term of anyone's search."""

import hashlib
from dataclasses import dataclass

from app.jobsearch.measures import dials
from app.jobsearch.profile.gate_words import PART_WORDS

KIND = "posting_terms"
#: The longest a sentence is quoted in a stop.
SENTENCE_CHARS = 400
#: What a stored answer's value is: the lines say what the terms name (`yes`) or do not (`no`).
YES, NO = "yes", "no"


@dataclass(frozen=True)
class Hit:
    """A sentence of the part and the first listed term it holds."""

    sentence: str
    term: str


@dataclass(frozen=True)
class Verdict:
    """What `judge` found: `result` (`pass`, `fail` or `unknown`), the fact it rests on, and the stop's sentence."""

    result: str
    fact: str
    said: str | None = None


def name_of(part: str) -> str:
    return PART_WORDS.get(part, part)


def key(gate) -> str:
    """The name a Claude answer for this gate is stored under: its id and a hash of its part and terms."""
    words = "|".join(sorted(t.casefold() for t in gate.terms))
    return f"terms_{gate.id}_{hashlib.sha1(f'{gate.part}|{words}'.encode()).hexdigest()[:8]}"


def part_of(text: str | None, part: str) -> str | None:
    """The text of a part of the posting, or None when the posting has none (or no text at all)."""
    from app.jobsearch.research import posting_parts  # it reads `posting_facts`, which reads this module's caller

    if not (text or "").strip():
        return None
    return posting_parts.whole(text) if part == posting_parts.DESCRIPTION else posting_parts.cut(text).get(part)


def hits(text: str | None, gate) -> list[Hit]:
    """The sentences of the gate's part that hold a term of its list, in the posting's order, each with its first
    term. Empty when the part is missing or no term is in it."""
    return _hits_in(part_of(text, gate.part), gate)


def _hits_in(found: str | None, gate) -> list[Hit]:
    """`hits` on a part already cut."""
    from app.jobsearch.gating import posting_facts  # imported here: `check` imports this module

    if not found or not gate.terms:
        return []
    listed = ",".join(gate.terms)
    out: list[Hit] = []
    for sentence in posting_facts._sentences(found):
        if words := dials.title_hits(sentence, listed):
            out.append(Hit(" ".join(sentence.split()), words[0]))
    return list(dict.fromkeys(out))


def lines_for_read(found: list[Hit]) -> str:
    """The matching sentences a Claude read is given: every one, none cut or left out. An answer of `no` is stored for
    the gate as the answer to all of them, so a sentence the read was not given would never be judged (deep review 2,
    item 55; docs/PRD.md 30.4: no size cap cuts what a read is given)."""
    return "\n".join(hit.sentence for hit in found)


def quote_window(sentence: str, term: str) -> str:
    """The sentence as a stop quotes it: whole when it is short, else cut to SENTENCE_CHARS around the term, so the
    quote always holds the term it names. (The read is given the whole sentence: `lines_for_read`.)"""
    if len(sentence) <= SENTENCE_CHARS:
        return sentence
    at = max(sentence.lower().find(term.lower()), 0)
    start = max(0, min(at - SENTENCE_CHARS // 4, len(sentence) - SENTENCE_CHARS))
    return sentence[start:start + SENTENCE_CHARS]


def stop_words(gate, sentence: str, term: str) -> str:
    """The sentence a stop is given: the part, the term and the sentence it was found in."""
    return f'The {name_of(gate.part)} has "{term}": "{quote_window(sentence, term)}"'


def judge(gate, text: str | None, stored: dict | None) -> Verdict:
    """What one terms gate says of a posting's held `text`, given the facts stored of the role (the Claude answer, if
    one came)."""
    if not gate.terms:
        return Verdict("unknown", "")
    if not (text or "").strip():
        return Verdict("unknown", "no text of the posting is held yet")
    part = part_of(text, gate.part)
    if part is None:
        return Verdict("pass", f"the posting has no {name_of(gate.part)} part, so this gate passes it")
    found = _hits_in(part, gate)
    if not found:
        return Verdict("pass", f"none of the terms is in the {name_of(gate.part)}")
    first = found[0]
    if not gate.claude_check:
        said = stop_words(gate, first.sentence, first.term)
        return Verdict("fail", f'"{first.term}" in: "{quote_window(first.sentence, first.term)}"', said)
    answer = (stored or {}).get(key(gate))
    answer = answer if isinstance(answer, dict) else {}
    value = answer.get("value")
    if value == YES:
        quote = answer.get("quote") or first.sentence
        term = next((t for t in dials.title_hits(quote, ",".join(gate.terms))), first.term)
        quote = quote_window(quote, term)
        return Verdict("fail", f'a Claude read found "{term}" in: "{quote}"', stop_words(gate, quote, term))
    if value == NO:
        return Verdict("pass", f'a Claude read of the {len(found)} matching sentence(s) found they do not say it')
    return Verdict("unknown", f"waiting for a Claude read of the {len(found)} sentence(s) that hold a term")


def to_read(gate, text: str | None, stored: dict | None) -> list[Hit]:
    """The matching sentences a Claude read is still owed for this gate on this text: none unless the gate is on a
    Claude check, has terms in its part, and no answer is stored for its words."""
    if not gate.claude_check or not gate.terms or key(gate) in (stored or {}):
        return []
    return hits(text, gate)


async def text_of(session, role) -> str | None:
    """The text the app holds of one role's posting (`postings.text.held`), loaded when the role was read without it."""
    from sqlalchemy import inspect

    from app.jobsearch.postings import text as posting_text

    if {"description", "description_at", "text_posting_id"} & inspect(role).unloaded:
        await session.refresh(role, ["description", "description_at", "text_posting_id"])
    return (await posting_text.held(session, role)).text or None


async def texts_of(session, owner: str, roles) -> dict:
    """The text each of these roles is judged on (`gate_facts.judged`), in one read of their postings: for a run that
    judges many roles. The roles' descriptions must be loaded."""
    from app.jobsearch.gating import gate_facts

    return await gate_facts._judged_texts(session, owner, list(roles))


def wanted(gates, text: str | None, stored: dict | None) -> list[tuple[object, str, list[Hit]]]:
    """(gate, key, sentences) for each of these gates a Claude read is still owed."""
    out = []
    for gate in gates:
        if gate.kind == KIND and gate.on and not gate.dial_fact and (found := to_read(gate, text, stored)):
            out.append((gate, key(gate), found))
    return out
