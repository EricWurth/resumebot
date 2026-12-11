"""What every profile document is built from: the kinds, `Part` and `Note` (the master resume's), and the outline of a
posting that What to look for, Gates and Scoring are all written by. Nothing here holds anyone's preferences. See
`profile/schema.py`."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.jobsearch.profile import gate_words

KINDS = ("criteria", "gates", "scoring", "settings")


class Part(BaseModel):
    """Every list item has a stable id, so history can name what changed ("pay floor: 95,000 to 120,000")."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")


class Note(Part):
    """Something from the owner's old profile that no field holds yet, kept word for word until they place it."""

    text: str
    source: str = ""


#: What a profile document once held and no longer does (the owner, 2026-11-19: "Either they are real settings or they
#: aren't"): `positioning` on What to look for, and the `notes` every document kept for text an old profile had no
#: field for. A stored version may still hold them: it loads, they are read past, and the next save leaves them out.
GONE_FIELDS = frozenset({"positioning", "notes"})


def drop_gone_fields(data):
    """`data` without the fields a profile document no longer has (`GONE_FIELDS`); anything else comes back as it is."""
    if isinstance(data, dict) and GONE_FIELDS & data.keys():
        return {k: v for k, v in data.items() if k not in GONE_FIELDS}
    return data


def count_gone_fields(data) -> tuple[int, bool]:
    """How many notes and whether a positioning a stored document holds that a save now leaves out."""
    if not isinstance(data, dict):
        return 0, False
    notes = data.get("notes")
    return (len(notes) if isinstance(notes, list) else 0), bool(str(data.get("positioning") or "").strip())


# --- the outline: the parts of a posting that What to look for, Gates and Scoring are all written by -----------------

#: The parts of a posting, in the order a posting reads, with the words the pages show (docs/PRD.md 30.4 to 30.6). What
#: to look for, Gates and Scoring all follow this outline: an ask or a gate belongs to one of them. The ids are what is
#: stored and stay as they are, whatever the page calls a part.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("company", "Company"),
    ("posting", "Job posting"),
    ("description", "Description"),
    ("responsibilities", "Responsibilities"),
    ("qualifications", "Qualifications"),
    ("preferred", "Preferred"),
    ("compensation", "Benefits / Compensation"),
)
SECTION_IDS = tuple(s for s, _ in SECTIONS)
SECTION_LABEL = dict(SECTIONS)
SectionId = Literal["company", "posting", "description", "responsibilities", "qualifications", "preferred",
                    "compensation"]
assert SECTION_IDS == gate_words.SECTION_IDS  # one outline, written once (gate_words.py)


#: How a fact is compared with a value, for an ask or an employer-fact gate.
#: `in` is a dial's pick list: the fact is one of the listed values, comma-separated (docs/PRD.md 46).
FactOp = Literal[">=", "<=", ">", "<", "=", "!=", "contains", "excludes", "in"]
