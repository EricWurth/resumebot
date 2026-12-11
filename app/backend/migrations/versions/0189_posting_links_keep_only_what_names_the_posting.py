"""A posting's stored link keeps only what names the posting.

The owner, 2026-11-24: "We should make sure we strip all of the optional parameters off posting urls, the "?" stuff."
New links are stored that way (`app/jobsearch/posting_link.py`: no fragment, and of the query only the parameters that
name the posting). This brings the links already stored to the same form, so that a link read again, with or without
the dropped parameters, is the posting already held and not a new one.

What it changes, found by evidence in a copy of the owner's database (about 790 of 242,000 postings, 560 scout roles):
the `url`, `apply_url` and `links` of a posting, and the `url`, `apply_url` and `board_url` of a role the scout found or
the owner added by its link. A role the owner's tracker held (origin `tracker`) keeps the links as the owner wrote them.
A posting whose id the reader made of its link (the link itself) takes the stripped link as its id too, with the raw
copies filed under it, when no posting of the same source already holds that id: two postings are never merged, and
none was found to collide. A link that names no one posting (a search) loses only its tracking and fragment, so a
search keeps its filters. The links are worked out by the live rules (`posting_link.clean`), which are pure, so a second
run finds nothing to change. Forward only.

Revision ID: 0189
Revises: 0188
"""

import json
import logging

import sqlalchemy as sa
from alembic import op

revision = "0189"
down_revision = "0188"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")


def _stripped(link):
    from app.jobsearch import posting_link

    return (posting_link.clean(link) or link) if isinstance(link, str) and link.strip() else link


def strip_links(bind) -> dict[str, int]:
    """Bring every stored posting link to its stripped form; returns how many rows of each kind changed."""
    from app.jobsearch import posting_link

    done = {"postings": 0, "ids": 0, "roles": 0}
    marked = "%?%", "%#%"
    rows = bind.execute(sa.text(
        "SELECT id, owner, employer_id, ext_id, url, apply_url, links FROM js_postings WHERE "
        "url LIKE :q OR url LIKE :h OR apply_url LIKE :q OR apply_url LIKE :h OR links LIKE :q OR links LIKE :h "
        "OR ext_id LIKE :q"), {"q": marked[0], "h": marked[1]}).all()
    for row_id, owner, source, ext_id, url, apply_url, links in rows:
        held = json.loads(links) if isinstance(links, str) else list(links or [])
        new_url, new_apply = _stripped(url), _stripped(apply_url)
        new_links = list(dict.fromkeys(_stripped(x) for x in held))
        new_ext = posting_link.ext_form(ext_id, new_url or url)
        if new_ext != ext_id:
            taken = bind.execute(sa.text(
                "SELECT 1 FROM js_postings WHERE owner = :o AND employer_id = :s AND ext_id = :e"),
                {"o": owner, "s": source, "e": new_ext}).first()
            rawed = bind.execute(sa.text(
                "SELECT 1 FROM js_raw_postings WHERE owner = :o AND source_id = :s AND ext_id = :e LIMIT 1"),
                {"o": owner, "s": source, "e": new_ext}).first()
            if taken is None and rawed is None:
                bind.execute(sa.text("UPDATE js_raw_postings SET ext_id = :e WHERE owner = :o AND source_id = :s "
                                     "AND ext_id = :old"), {"e": new_ext, "o": owner, "s": source, "old": ext_id})
                bind.execute(sa.text("UPDATE js_postings SET ext_id = :e WHERE id = :id"), {"e": new_ext, "id": row_id})
                done["ids"] += 1
        if (new_url, new_apply, new_links) != (url, apply_url, held):
            bind.execute(sa.text("UPDATE js_postings SET url = :u, apply_url = :a, links = :l WHERE id = :id"),
                         {"u": new_url, "a": new_apply, "l": json.dumps(new_links), "id": row_id})
            done["postings"] += 1
    roles = bind.execute(sa.text(
        "SELECT id, url, apply_url, board_url FROM js_opportunities WHERE origin <> 'tracker' AND ("
        "url LIKE :q OR url LIKE :h OR apply_url LIKE :q OR apply_url LIKE :h OR board_url LIKE :q "
        "OR board_url LIKE :h)"), {"q": marked[0], "h": marked[1]}).all()
    for row_id, url, apply_url, board_url in roles:
        now = _stripped(url), _stripped(apply_url), _stripped(board_url)
        if now != (url, apply_url, board_url):
            bind.execute(sa.text("UPDATE js_opportunities SET url = :u, apply_url = :a, board_url = :b WHERE id = :id"),
                         {"u": now[0], "a": now[1], "b": now[2], "id": row_id})
            done["roles"] += 1
    return done


def upgrade() -> None:
    done = strip_links(op.get_bind())
    log.info("0189: %(postings)d posting(s), %(ids)d posting id(s) and %(roles)d role(s) now hold stripped links", done)


def downgrade() -> None:
    pass
