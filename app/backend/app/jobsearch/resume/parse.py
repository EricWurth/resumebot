"""Import your resume (Me, the master resume): the owner chooses their resume file or pastes its text, and a small
Claude session (Haiku, the `parser` kind, the resume mode of the job `jobs/parse.py` keeps) divides it into the fields
of the master resume as the Me page holds them, for the owner to look over before saving anything.

This file is what the resume mode adds to the posting parser: the fields a session reports, how many entries each
holds, the check of a report, and the words the session is handed. The job's states, timeouts, readiness and tools are
`jobs/parse.py`'s, the same for both kinds; reading a file's text is `resume/text.py`.

What a session reports is the resume's words, never rewritten: `summary`, `achievements`, `competencies`, `roles`
(each with its employer, title, place, dates, scope line, what the employer is, and bullets), `education`,
`philosophy`, `awards`, `projects`, and the owner's `contact` details, which fill the facts forms ask for (the about
document), not a part of the resume itself. A role's evidence is not a part of a resume, so a session never fills
it.

Nothing has a most: a line, a summary or a bullet is as long as the resume has it, and a field holds as many entries
as the resume does (the owner, 2026-11-19: the owner's own resume is never refused for being long). A report that
shortened a line, or dropped entries, would be the resume rewritten. The resume's own size is bounded only by what an
agent can be sent with the answer shape (`parse_routes.py`, `owner_text.py`).
"""

import re
import unicodedata
from typing import Any

#: The fewest characters a resume's text can have.
MIN_CHARS = 50

#: What a session reports, in the order the Me page holds them.
TEXT_FIELDS = ("summary", "philosophy")
LINE_FIELDS = ("achievements", "awards", "projects")
FIELDS = (
    "summary", "achievements", "competencies", "roles", "education", "philosophy", "awards", "projects", "contact")

ROLE_SHORT = ("employer", "title", "location", "start", "end", "descriptor")
ROLE_FIELDS = (*ROLE_SHORT, "intro", "bullets")
EDUCATION_FIELDS = ("degree", "school")
COMPETENCY_FIELDS = ("area", "items")
CONTACT_SHORT = ("name", "location", "address", "phone", "email")
CONTACT_FIELDS = (*CONTACT_SHORT, "links")

NOTHING_FOUND = "The agent found nothing it could use in that text. Check that it is your resume."

#: What the session is handed with the text, in the words of its instructions.
HOW = (
    "This is a resume, not a job posting: divide it into the master resume's fields, each from the resume's own "
    "words, copied verbatim and never reworded or polished, however plainly written (a line of several distinct "
    "facts may be split into one line per fact, in the same words): summary, achievements (a list of lines), "
    "competencies (a list of {area, items}), roles (a list of {employer, title, location, start, end, intro, "
    "descriptor, bullets}), education (a list of {degree, school}), philosophy, awards and projects (lists of "
    "lines) and contact {name, location, address, phone, email, links}. Leave a field empty ('' or []) when the "
    "resume does not have it; never invent or add. Send them with jobs.parse_report: {id, fields}. Then call "
    "jobs.parse_next again."
)


class Problems:
    """What is wrong with a report, collected so every problem is named at once."""

    def __init__(self) -> None:
        self.found: list[str] = []

    def add(self, problem: str) -> None:
        self.found.append(problem)

    def text(self, where: str, value: Any) -> str:
        """`value` as trimmed text, however long: None is empty; anything but text is a problem."""
        if value is None:
            return ""
        if not isinstance(value, str):
            self.add(f"{where} must be text, not {type(value).__name__}")
            return ""
        return value.strip()

    def lines(self, where: str, value: Any, each: str = "line") -> list[str]:
        """A list of text lines: trimmed, empty ones left out, however many there are."""
        if value is None:
            return []
        if not isinstance(value, list):
            self.add(f"{where} must be a list of text, one {each} each")
            return []
        kept = [self.text(f"{where}[{i}]", item) for i, item in enumerate(value)]
        return [k for k in kept if k]

    def objects(self, where: str, value: Any) -> list[tuple[int, dict]]:
        """A list of objects, each with its place in the list; anything else is a problem."""
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            self.add(f"{where} must be a list of objects")
            return []
        return list(enumerate(value))

    def known(self, where: str, raw: dict, allowed: tuple[str, ...]) -> None:
        unknown = [str(k) for k in raw if k not in allowed]
        if unknown:
            self.add(f"{where}: {', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not "
                     f"{'a field' if len(unknown) == 1 else 'fields'}; the fields are {', '.join(allowed)}")


def _competencies(p: Problems, value: Any) -> list[dict]:
    out = []
    for i, raw in p.objects("competencies", value):
        where = f"competencies[{i}]"
        p.known(where, raw, COMPETENCY_FIELDS)
        area = p.text(f"{where}.area", raw.get("area"))
        items = p.lines(f"{where}.items", raw.get("items"), "term")
        if area or items:
            out.append({"area": area, "items": items})
    return out


def _roles(p: Problems, value: Any) -> list[dict]:
    out = []
    for i, raw in p.objects("roles", value):
        where = f"roles[{i}]"
        p.known(where, raw, ROLE_FIELDS)
        role = {key: p.text(f"{where}.{key}", raw.get(key)) for key in ROLE_SHORT}
        role["intro"] = p.text(f"{where}.intro", raw.get("intro"))
        role["bullets"] = p.lines(f"{where}.bullets", raw.get("bullets"), "bullet")
        if any(role.values()):
            out.append(role)
    return out


def _education(p: Problems, value: Any) -> list[dict]:
    out = []
    for i, raw in p.objects("education", value):
        where = f"education[{i}]"
        p.known(where, raw, EDUCATION_FIELDS)
        entry = {key: p.text(f"{where}.{key}", raw.get(key)) for key in EDUCATION_FIELDS}
        if any(entry.values()):
            out.append(entry)
    return out


def _contact(p: Problems, value: Any) -> dict:
    out: dict = {key: "" for key in CONTACT_SHORT}
    out["links"] = []
    if value is None:
        return out
    if not isinstance(value, dict):
        p.add("contact must be an object: {" + ", ".join(CONTACT_FIELDS) + "}")
        return out
    p.known("contact", value, CONTACT_FIELDS)
    for key in CONTACT_SHORT:
        out[key] = p.text(f"contact.{key}", value.get(key))
    out["links"] = p.lines("contact.links", value.get("links"), "link")
    return out


def _folded(value: str) -> str:
    """Only the words of `value`, lower case and one space apart: case, punctuation and spacing are folded away."""
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def _lines_of(fields: dict) -> list[tuple[str, str]]:
    """Every line a checked report holds, each with its place in the report."""
    found: list[tuple[str, str]] = []

    def add(where: str, value: str) -> None:
        if value:
            found.append((where, value))

    for key in TEXT_FIELDS:
        add(key, fields[key])
    for key in LINE_FIELDS:
        for i, line in enumerate(fields[key]):
            add(f"{key}[{i}]", line)
    for i, entry in enumerate(fields["competencies"]):
        add(f"competencies[{i}].area", entry["area"])
        for j, term in enumerate(entry["items"]):
            add(f"competencies[{i}].items[{j}]", term)
    for i, role in enumerate(fields["roles"]):
        for key in (*ROLE_SHORT, "intro"):
            add(f"roles[{i}].{key}", role[key])
        for j, bullet in enumerate(role["bullets"]):
            add(f"roles[{i}].bullets[{j}]", bullet)
    for i, entry in enumerate(fields["education"]):
        for key in EDUCATION_FIELDS:
            add(f"education[{i}].{key}", entry[key])
    for key in CONTACT_SHORT:
        add(f"contact.{key}", fields["contact"][key])
    for j, link in enumerate(fields["contact"]["links"]):
        add(f"contact.links[{j}]", link)
    return found


def not_in_text(fields: dict, text: str) -> list[str]:
    """The lines of a checked report whose words are not in the resume's own text, one problem each naming the line.
    A line is there when its words, in order, are a run of the text's words, whatever the case, punctuation or
    spacing, and a word the text breaks with a hyphen at a line end or a soft hyphen counts as one word (the text is
    also folded with those joined): the import copies the owner's words and never writes any of its own."""
    mended = re.sub(r"-[^\S\n]*\n\s*", "", text.replace("\u00ad", ""))
    haystacks = (f" {_folded(text)} ", f" {_folded(mended)} ")
    out = []
    for where, line in _lines_of(fields):
        words = _folded(line)
        if words and not any(f" {words} " in hay for hay in haystacks):
            out.append(f"{where} is not in the resume's text: {line!r}")
    return out


def check(raw: Any, text: str | None = None) -> tuple[dict, list[str]]:
    """The master resume's fields as a session reported them, tidied (text trimmed, lines and entries with nothing in
    them left out, every field there, empty when the resume does not have it), and every problem with the report
    named at once, so the session can fix it and send it again. With the resume's `text`, a line whose words are not
    in it is a problem too (`not_in_text`); without it only the shape is checked."""
    if not isinstance(raw, dict):
        return {}, ["fields must be an object: {" + ", ".join(FIELDS) + "}"]
    p = Problems()
    p.known("fields", raw, FIELDS)
    out: dict = {}
    for key in TEXT_FIELDS:
        out[key] = p.text(key, raw.get(key))
    for key in LINE_FIELDS:
        out[key] = p.lines(key, raw.get(key))
    out["competencies"] = _competencies(p, raw.get("competencies"))
    out["roles"] = _roles(p, raw.get("roles"))
    out["education"] = _education(p, raw.get("education"))
    out["contact"] = _contact(p, raw.get("contact"))
    fields = {key: out[key] for key in FIELDS}
    if text is not None and not p.found:
        p.found.extend(not_in_text(fields, text))
    return fields, p.found


def is_empty(fields: dict) -> bool:
    """Whether a checked report holds nothing: the text was not a resume."""
    contact = fields["contact"]
    return not (any(fields[k] for k in FIELDS if k != "contact") or any(contact.values()))
