"""Leads business development and Main work become gates that search the posting for the user's terms (PRD 30.12, 46.4,
the owner, 2026-11-18: "a Hard pass gate that searches one part of the posting for terms the user lists").

Each owner's newest Hard pass (`gates`) that holds a line on either dial gets one new version, saved by this migration
with the reason below; nothing else is touched and no stored version is edited. In it:
- a Main work line (`job_fact`, fact `main_work`, op `excludes`) becomes a `posting_terms` line: its words are its
  `terms`, its `part` is `description` (the whole posting, so no result changes), `claude_check` is on, and `fact` stays
  `main_work` so the gate keeps the stored fact a short read fills;
- a Leads business development line that stops a role that leads it (`job_fact`, fact `leads_bd`, value `no`) becomes a
  `posting_terms` line the same way, with the word list the code held until now as its `terms` (`BD_TERMS`, below, frozen
  here: the list the pattern `_BD` of `gating/posting_facts.py` was made of, whole words in any case);
- a Leads business development line that wants it (value `yes`) stays as it was and gets the same list as `terms`, so the
  roles it reads are the roles it read;
- every other line, every id, every switch and every other word is unchanged.
A document with neither dial gets nothing; a line already of the new shape is left alone, so a second run changes
nothing. A profile that holds only a Prefer on Leads business development gets no list (the Prefer is not a Hard pass
line): the read is off until a list exists, as it is for a new install.

One thing the word list cannot say: the pattern allowed up to two words between "close" and "deals" ("close all the
deals"), and whole-word terms are adjacent words, so those wordings are not candidates any more; "closing deals",
"closing sales" and the rest of the adjacent wordings are, and every sentence the pattern read that holds "sales",
"new business", "new clients" or another term below still is.

A migration reads no app code: the words and the reason are frozen below. Forward only.

Revision ID: 0174
Revises: 0173
"""

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0174"
down_revision = "0173"
branch_labels = None
depends_on = None

LEADS_BD, MAIN_WORK = "leads_bd", "main_work"
SAVED_BY = "migration 0174"
WHY = ("Leads business development and Main work are gates that search the posting for terms now. Your Main work words "
       "are its terms, and Leads business development lists the words the app used to look for; both search the whole "
       "posting and ask Claude to read the matching sentences, as they did, so nothing they stopped changes.")

_PIPELINES = ("sales", "business", "revenue", "deal", "client", "customer", "prospect", "opportunity", "account")
_CLOSE = ("close", "closes", "closed", "closing")
_CLOSED = ("deal", "deals", "sale", "sales", "business", "contract", "contracts")

#: The words the code searched for, as terms: selling, business development, new business, quota, bookings, a pipeline of
#: selling, a revenue target or goal, new clients, customers, accounts or logos, closing deals, sales, business or
#: contracts.
BD_TERMS = [
    "sales", "selling", "business development", "biz dev", "bizdev", "new business", "quota", "quotas", "booking",
    "bookings",
    *[f"{kind} {noun}" for kind in _PIPELINES for noun in ("pipeline", "pipelines")],
    "revenue target", "revenue targets", "revenue goal", "revenue goals",
    *[f"new {noun}" for noun in ("client", "clients", "customer", "customers", "account", "accounts", "logo", "logos")],
    *[f"{verb} {noun}" for verb in _CLOSE for noun in _CLOSED],
]

_JSON = sa.JSON()
versions = sa.table("profile_versions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                    sa.column("kind", sa.String), sa.column("version", sa.Integer), sa.column("data", _JSON),
                    sa.column("saved_by", sa.String), sa.column("why", sa.Text),
                    sa.column("saved_at", sa.DateTime(timezone=True)))


def _words(value) -> list[str]:
    return [w.strip().lower() for w in str(value or "").split(",") if w.strip()]


def _terms_line(line: dict, terms: list[str]) -> dict:
    kept = {k: v for k, v in line.items() if k not in ("op", "value", "section", "except_words")}
    return {**kept, "kind": "posting_terms", "section": "description", "part": "description", "terms": terms,
            "claude_check": True}


def convert(data: dict) -> dict | None:
    """The Hard pass document with its two dial lines written as terms gates, or None when it holds none to write."""
    lines, changed = [], False
    for line in data.get("other") or []:
        if not isinstance(line, dict) or line.get("kind") != "job_fact":
            lines.append(line)
            continue
        fact, words = line.get("fact"), _words(line.get("value"))
        if fact == MAIN_WORK and line.get("op") == "excludes":
            lines.append(_terms_line(line, words))
            changed = True
        elif fact == LEADS_BD and words == ["no"]:
            lines.append(_terms_line(line, list(BD_TERMS)))
            changed = True
        elif fact == LEADS_BD and not line.get("terms"):
            lines.append({**line, "terms": list(BD_TERMS)})
            changed = True
        else:
            lines.append(line)
    return {**data, "other": lines} if changed else None


def write_terms(bind) -> int:
    """Add the next version of each owner's Hard pass that holds a line on either dial. Returns how many were added."""
    newest: dict[str, sa.Row] = {}
    for row in bind.execute(sa.select(versions.c.owner, versions.c.version, versions.c.data)
                            .where(versions.c.kind == "gates").order_by(versions.c.owner, versions.c.version)).all():
        newest[row.owner] = row
    added = 0
    for owner, row in newest.items():
        data = row.data if isinstance(row.data, dict) else json.loads(row.data)
        converted = convert(data)
        if converted is None:
            continue
        bind.execute(sa.insert(versions).values(
            id=uuid.uuid4(), owner=owner, kind="gates", version=row.version + 1, data=converted,
            saved_by=SAVED_BY, why=WHY, saved_at=datetime.now(UTC)))
        added += 1
    return added


def upgrade() -> None:
    write_terms(op.get_bind())


def downgrade() -> None:
    pass
