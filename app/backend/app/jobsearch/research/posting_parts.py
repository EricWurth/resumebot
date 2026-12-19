"""A posting cut into the text parts of the profile's outline, by code and never by a model (docs/PRD.md 30.4, 30.12):
Description (the whole text), Responsibilities, Qualifications, Preferred and Benefits / Compensation. Each part is its
lines verbatim and in the order they stand, or None when the posting has none of it: a gate that searches a part it
cannot find passes the role and says so, and never falls back to the whole text. Pure: the same text gives the same
parts.

Qualifications and Preferred are `requirement_lines.split` as it is. Responsibilities are the lines under a duties
heading ("Responsibilities", "Duties", "What you'll do", "In this role", "The role"), bullets and prose alike, to the
next heading of another part (`requirement_lines.duty_bullets` finds the duties one by one, for the analyst).
Compensation is the lines under a pay or benefits heading and every line the pay reader (`posting_facts.pay_from_text`)
reads as pay. Nothing here names a person, an employer, a site or a term of anyone's search."""

import functools
import re
from collections.abc import Mapping
from types import MappingProxyType

from app.jobsearch.gating import posting_facts
from app.jobsearch.research import requirement_lines as rl

DESCRIPTION, RESPONSIBILITIES, QUALIFICATIONS, PREFERRED, COMPENSATION = (
    "description", "responsibilities", "qualifications", "preferred", "compensation")
#: The outline's text parts, in the outline's order (`profile/base.py` SECTIONS, less Company and Job posting).
PARTS = (DESCRIPTION, RESPONSIBILITIES, QUALIFICATIONS, PREFERRED, COMPENSATION)

_AP = rl._AP
#: "The role" and "In this role" alone on a line; the other duties headings are `requirement_lines._DUTIES_HEADING`.
_ROLE_HEADING = re.compile(r"^(?:the role|in this role)$", re.I)
#: A sentence that opens the duties itself: "In this role, you will lead the team."
_DUTY_SENTENCE = re.compile(rf"^in this role,?\s+(?:you(?: will|{_AP}ll)|we)\b", re.I)
_PAY_HEADING = re.compile(
    r"^(?:(?:base |annual |total )?(?:compensation|salary|pay)(?: (?:range|transparency|and benefits|&\s*benefits))?|"
    r"(?:benefits|perks)(?:\s+(?:and|&)\s+(?:perks|benefits|compensation))?|total rewards|what we offer(?: you)?|"
    rf"what you(?: will|{_AP}ll) (?:get|receive)|salary range|pay range|compensation (?:and|&) benefits)$", re.I)


def _is_duty_heading(phrase: str) -> bool:
    phrase = phrase.strip()
    return rl._DUTIES_HEADING.match(phrase) is not None or _ROLE_HEADING.match(phrase) is not None


def _paid(lines: list[str]) -> set[int]:
    """The indexes of the lines the pay reader reads as pay (a short line that names the pay and the figure on the line
    after it count as one)."""
    out: set[int] = set()
    for at, line in enumerate(lines):
        if any(posting_facts.pay_from_text(s)[0] is not None for s in posting_facts._sentences(line)):
            out.add(at)
        elif (at and len(lines[at - 1]) <= 80 and posting_facts._FIGURE.search(line)
              and posting_facts.pay_from_text(f"{lines[at - 1]}\n{line}")[0] is not None):
            out.update((at - 1, at))
    return out


def _walk(lines: list[str]) -> tuple[dict[int, str], dict[int, str]]:
    """The lines under a duties heading and under a pay or benefits heading, by index, as the text to keep (a line that
    opens its part with its heading in front of it ("Duties: lead the team") keeps what follows the colon)."""
    duties: dict[int, str] = {}
    pay: dict[int, str] = {}
    sect: str | None = None
    for at, raw in enumerate(lines):
        bulleted = rl._BULLET.match(raw) is not None
        line = rl._BULLET.sub("", raw).strip()
        if rl._BOILERPLATE.search(line):
            # The salary notice that closes a posting is pay; the other closing text ends the part.
            if sect == "pay" and posting_facts.has_pay_words(line):
                pay[at] = line
            else:
                sect = None
            continue
        keep = line
        if not bulleted:
            hashed = rl._MARKDOWN.match(line)
            plain = (hashed.group(1) if hashed else line).strip()
            bare = plain.rstrip(":").strip()
            phrase = rl._PHRASE.match(plain)
            label = phrase.group(1).strip() if phrase and len(phrase.group(1).split()) <= 8 else ""
            if _is_duty_heading(bare) or (hashed and _is_duty_heading(plain)):
                sect = "duties"
                continue
            if _PAY_HEADING.match(bare):
                sect = "pay"
                continue
            if _DUTY_SENTENCE.match(plain):
                sect = "duties"
            elif phrase and label and (_is_duty_heading(label) or _PAY_HEADING.match(label)):
                sect = "duties" if _is_duty_heading(label) else "pay"
                keep = plain[phrase.end():].strip()
            elif rl._opens_another_part(plain):
                sect = None
                continue
        if sum(c.isalnum() for c in keep) < 2:
            continue
        if sect == "duties":
            duties[at] = keep
        elif sect == "pay":
            pay[at] = keep
    return duties, pay


def _lines(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").replace("\r", "").split("\n") if x.strip()]


def whole(text: str | None) -> str | None:
    """The Description part: the whole text, its lines trimmed and the empty ones dropped; no cut is made."""
    return "\n".join(_lines(text)) or None


def cut(text: str | None) -> Mapping[str, str | None]:
    """The five parts of a posting's text: each its text, or None when the posting has no such part. Description is the
    whole text. The answer is a read-only mapping, kept for the last few texts: a gate set reads one posting's parts
    many times."""
    return _cut(text or "")


@functools.lru_cache(maxsize=32)
def _cut(text: str) -> Mapping[str, str | None]:
    lines = _lines(text)
    split = rl.split(text)
    required = "\n".join(x.text for x in split if x.part == rl.REQUIRED) or None
    preferred = "\n".join(x.text for x in split if x.part == rl.PREFERRED) or None
    duties, pay = _walk(lines)
    for at in _paid(lines):
        pay.setdefault(at, rl._BULLET.sub("", lines[at]).strip())
    return MappingProxyType({
        DESCRIPTION: "\n".join(lines) or None,
        RESPONSIBILITIES: _joined(duties),
        QUALIFICATIONS: required,
        PREFERRED: preferred,
        COMPENSATION: _joined(pay),
    })


def _joined(kept: dict[int, str]) -> str | None:
    return "\n".join(kept[i] for i in sorted(kept)) or None
