"""Bring back the job-system reader skills one failed pass retired together.

Found 2026-11-24 (docs/PRD.md 29.4): during a night read on 2026-11-23, 55 sites of one job system had their reader
skill retired in one second, because the app's own stop of that host was taken for the site's refusal. Each of them got
a learning project the next night. A skill is a recorded reader of a known job system, so restoring it costs nothing and
the next read decides if it works.

What it restores: an adapter skill retired in a bulk, meaning ten or more adapter skills of one job system retired
within the same minute (one site does not change its board shape in step with ten others), whose site has no version
in force and no newer version. A skill retired alone, in a small group, or replaced by a project's own version stays
retired. Run twice, the second finds nothing to restore: a restored skill has no `retired_at` left. Forward only.

Revision ID: 0190
Revises: 0189
"""

import json
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "0190"
down_revision = "0189"
branch_labels = None
depends_on = None

BULK = 10


def restore(bind) -> int:
    """Clear `retired_at` on the skills of each bulk retirement; returns how many came back."""
    rows = bind.execute(sa.text(
        "SELECT id, site_id, version, recipe, retired_at FROM js_site_skills WHERE retired_at IS NOT NULL")).all()
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for row_id, site_id, version, recipe, retired_at in rows:
        data = json.loads(recipe) if isinstance(recipe, str) else (recipe or {})
        if data.get("kind") == "adapter" and data.get("ats"):
            groups[(data["ats"], str(retired_at)[:16])].append((row_id, site_id, version))
    back = 0
    for members in groups.values():
        if len(members) < BULK:
            continue
        for row_id, site_id, version in members:
            newer = bind.execute(sa.text(
                "SELECT 1 FROM js_site_skills WHERE site_id = :s AND (version > :v OR "
                "(retired_at IS NULL AND id <> :i)) LIMIT 1"), {"s": site_id, "v": version, "i": row_id}).first()
            if newer is None:
                bind.execute(sa.text("UPDATE js_site_skills SET retired_at = NULL WHERE id = :i"), {"i": row_id})
                back += 1
    return back


def upgrade() -> None:
    restore(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("migrations only go forward")
