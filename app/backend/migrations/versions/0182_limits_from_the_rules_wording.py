"""The page and word limits are filled once from the rules' existing wording (the owner, 2026-11-21).

2.23.0 moved the resume's most pages and the letter's fewest and most words from the Resume Rules and Cover Letter Rules
sentences to fields (`limits.resume_pages_most`, `limits.letter_words_fewest`, `limits.letter_words_most`), empty until
set, so an install whose sentences say "at most two pages" or "about 250 to 400 words" was held to no limit. For each
owner, this migration reads the number from the sentences in the newest writing version for each field that is empty
and saves one new version with it. A field already set is never changed; a sentence naming no number leaves its field
empty; no sentence is touched. A second run changes nothing. A migration reads no app code. Forward only.

Revision ID: 0182
Revises: 0181
"""

import json
import re
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0182"
down_revision = "0181"
branch_labels = None
depends_on = None

SAVED_BY = "migration 0182"
WHY = ("The most pages of a resume and the fewest and most words of a letter are fields now. They hold the figures "
       "your Resume Rules and Cover Letter Rules sentences gave, which stay as you wrote them.")

_PAGES = re.compile(r"\b(?:at most|no more than|up to|never more than|maximum of|max(?:imum)?|within)\s+"
                    r"(one|two|three|1|2|3)\s+(?:full\s+)?pages?\b", re.I)
_PAGE_WORDS = {"one": 1, "two": 2, "three": 3, "1": 1, "2": 2, "3": 3}
_LETTER_RANGE = re.compile(r"\b(\d{2,4})\s*(?:to|-|–|and)\s*(\d{2,4})\s+words\b", re.I)
_LETTER_MAX = re.compile(r"\b(?:no more than|never (?:over|more than|passes?)|at most|up to|not (?:over|more than))"
                         r"\s+(\d{2,4})\s+words\b", re.I)
_LETTER_MIN = re.compile(r"\b(?:at least|no fewer than|no less than)\s+(\d{2,4})\s+words\b", re.I)

_JSON = sa.JSON()
versions = sa.table("profile_versions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                    sa.column("kind", sa.String), sa.column("version", sa.Integer), sa.column("data", _JSON),
                    sa.column("saved_by", sa.String), sa.column("why", sa.Text),
                    sa.column("saved_at", sa.DateTime(timezone=True)))


def _texts(data: dict, *names: str) -> list[str]:
    out = []
    for name in names:
        for rule in data.get(name) or []:
            if isinstance(rule, dict) and isinstance(rule.get("says"), str):
                out.append(rule["says"].split("Verify:")[0])
    return out


def resume_pages(data: dict) -> int | None:
    found = [_PAGE_WORDS[m.lower()] for t in _texts(data, "resume_global", "resume_experience")
             for m in _PAGES.findall(t)]
    return min(found) if found else None


def letter_words(data: dict) -> tuple[int | None, int | None]:
    lows: list[int] = []
    highs: list[int] = []
    for text in _texts(data, "letter_global"):
        for a, b in _LETTER_RANGE.findall(text):
            lows.append(min(int(a), int(b)))
            highs.append(max(int(a), int(b)))
        highs += [int(x) for x in _LETTER_MAX.findall(text)]
        lows += [int(x) for x in _LETTER_MIN.findall(text)]
    return (max(lows) if lows else None), (min(highs) if highs else None)


def _is_set(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def fill(bind) -> int:
    """Add the next version of each owner's writing rules with the limits their sentences name, for each empty field.
    Returns how many versions were added."""
    newest: dict[str, sa.Row] = {}
    for row in bind.execute(sa.select(versions.c.owner, versions.c.version, versions.c.data)
                            .where(versions.c.kind == "writing").order_by(versions.c.owner, versions.c.version)).all():
        newest[row.owner] = row
    added = 0
    for owner, row in newest.items():
        data = row.data if isinstance(row.data, dict) else json.loads(row.data)
        limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
        fewest, most = letter_words(data)
        named = {"resume_pages_most": resume_pages(data), "letter_words_fewest": fewest, "letter_words_most": most}
        new = {k: v for k, v in named.items() if v is not None and not _is_set(limits.get(k))}
        if not new:
            continue
        bind.execute(sa.insert(versions).values(
            id=uuid.uuid4(), owner=owner, kind="writing", version=row.version + 1,
            data={**data, "limits": {**limits, **new}}, saved_by=SAVED_BY, why=WHY, saved_at=datetime.now(UTC)))
        added += 1
    return added


def upgrade() -> None:
    bind = op.get_bind()
    if "profile_versions" in set(sa.inspect(bind).get_table_names()):
        fill(bind)


def downgrade() -> None:
    pass
