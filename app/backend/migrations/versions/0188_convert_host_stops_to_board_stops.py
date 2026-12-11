"""A stop stored on a shared job-system host becomes a stop on the employer board that refused.

Until now a refusal was counted, paused and stopped per host, so one employer's refusal on a host that many employers
share stopped every one of them (the owner, 2026-11-22: "we need to sort through all of this so one block doesn't shut
down the whole app."). The app now keeps that stop per employer board (`host_stops.scope_key`: `<host>|<board>`). This
moves the stops already stored: for each stop on a bare host that is shared by employers (the registry's `stop_scope`,
read from the shipped files, with no engine), the address that refused is found in what the app recorded (the newest
blocked browser item of that host that is not just a held one, else any blocked item of it, else an address in the
stop's own reason), a row keyed by that address's `scope_key` is written with the same time, reason, end and count of
refusals, and the host's own stop is cleared (its row is deleted when it holds nothing else: its pace, its page-read
mark and the owner's browser choice stay). When no address can be found the host's stop is lifted: the next refusal
counts fresh. The roles the old stop held are reopened at the next start (`host_stops.settle_old_stops`), which also
gives a job-system rest that had no end its end.

Rows of a host that is one employer's, a row already keyed by a board and a rest with a time are left alone, so a second
run changes nothing. Forward only.

Revision ID: 0188
Revises: 0187
"""

import logging
import re
import uuid
from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op

revision = "0188"
down_revision = "0187"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

ADDRESS = re.compile(r"https?://[^\s\"'<>)]+", re.I)


def _host(address: str) -> str:
    try:
        return (urlsplit(address).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _refusing_address(bind, owner: str, domain: str, why: str | None, scope_key) -> str | None:
    """The scoped key of the address that refused at this shared host, else None. Items first: a blocked item of the host
    whose note is not the held one ("<host> is stopped: ...", which the stop gave every other waiting item), newest
    first, then any blocked item of the host; then an address in the stop's own reason."""
    rows = bind.execute(sa.text(
        "SELECT link, last_note FROM js_browser_items WHERE owner = :o AND last_result = 'blocked' "
        "AND link IS NOT NULL AND link LIKE :like ORDER BY done_at DESC, created_at DESC"),
        {"o": owner, "like": f"%{domain}%"}).all()
    held = f"{domain} is stopped"
    own = [link for link, note in rows if not (note or "").lower().startswith(held)]
    held_only = [link for link, note in rows if (note or "").lower().startswith(held)]
    for link in [*own, *held_only, *ADDRESS.findall(why or "")]:
        if _host(link) != domain and not _host(link).endswith(f".{domain}"):
            continue
        key = scope_key(link)
        if "|" in key:
            return key
    return None


def convert(bind) -> tuple[int, int]:
    """Move the stops of shared hosts to their boards; returns (moved, lifted)."""
    from app.jobsearch.fetch import host_stops
    from app.sites import registry

    moved = lifted = 0
    rows = bind.execute(sa.text(
        "SELECT id, owner, domain, stopped_for, browser, page_read FROM js_browser_domains "
        "WHERE stopped_at IS NOT NULL AND domain NOT LIKE '%|%' AND domain NOT LIKE 'system:%'")).all()
    for row_id, owner, domain, why, browser, page_read in rows:
        try:
            shared = bool(registry.stop_scope_of(domain))
        except registry.RunbookUnavailable:
            shared = False
        if not shared:
            continue
        key = _refusing_address(bind, owner, domain, why, host_stops.scope_key)
        if key is not None:
            taken = bind.execute(sa.text("SELECT 1 FROM js_browser_domains WHERE owner = :o AND domain = :d"),
                                 {"o": owner, "d": key}).first()
            if taken is None:
                bind.execute(sa.text(
                    "INSERT INTO js_browser_domains (id, owner, domain, stopped_at, stopped_for, stopped_until, "
                    "refusals) SELECT :id, owner, :key, stopped_at, stopped_for, stopped_until, refusals "
                    "FROM js_browser_domains WHERE id = :old"), {"id": uuid.uuid4().hex, "key": key, "old": row_id})
            moved += 1
            log.info("0188: the stop of %s now holds for %s", domain, key)
        else:
            lifted += 1
            log.info("0188: the stop of %s names no employer's board and is lifted; the next refusal counts fresh",
                     domain)
        if browser is None and page_read is None:
            bind.execute(sa.text("DELETE FROM js_browser_domains WHERE id = :old"), {"old": row_id})
        else:
            bind.execute(sa.text(
                "UPDATE js_browser_domains SET stopped_at = NULL, stopped_for = NULL, stopped_until = NULL, "
                "refusals = 0 WHERE id = :old"), {"old": row_id})
    return moved, lifted


def upgrade() -> None:
    moved, lifted = convert(op.get_bind())
    log.info("0188: %d shared-host stop(s) moved to a board, %d lifted", moved, lifted)


def downgrade() -> None:
    pass
