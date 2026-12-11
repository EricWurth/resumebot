"""Follow up's own switch now decides its reads, so a Follow up that was only ever made paused is switched on (docs/PRD.md
25.10; the owner, 2026-12-09: "yes, include the follow up fix too").

The Follow up mission (key `followup`, 2.52.0) was seeded paused and nothing read its state, so its reads ran whatever it
showed. Now its state decides, and a new install seeds it on. For each owner whose `followup` mission is paused and
whose only change rows are the app's own ("resumebot"), nobody ever paused it by hand: it is set on (`paused_until`
empty) and one change row by the app says so. One paused by hand (any change row by someone else) stays paused, and a
second run changes nothing. Plain SQL, no app code. Forward only.

Revision ID: 0211
Revises: 0210
"""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0211"
down_revision = "0210"
branch_labels = None
depends_on = None

BY_APP = "resumebot"
WHY = "its switch now decides its reads (2.58.8); it was made paused by mistake"


def convert(bind) -> int:
    """Switch on every untouched paused Follow up and note it; returns how many changed."""
    missions = sa.table("js_missions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                        sa.column("key", sa.String), sa.column("state", sa.String),
                        sa.column("paused_until", sa.DateTime))
    changes = sa.table("js_mission_changes", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                       sa.column("mission_id", sa.Uuid), sa.column("at", sa.DateTime), sa.column("by", sa.String),
                       sa.column("what", sa.Text), sa.column("why", sa.Text))
    paused = bind.execute(sa.select(missions.c.id, missions.c.owner).where(
        missions.c.key == "followup", missions.c.state == "paused")).all()
    changed = 0
    for mission_id, owner in paused:
        by_hand = bind.execute(sa.select(sa.func.count()).select_from(changes).where(
            changes.c.mission_id == mission_id, changes.c.by != BY_APP)).scalar_one()
        if by_hand:
            continue
        bind.execute(sa.update(missions).where(missions.c.id == mission_id).values(state="on", paused_until=None))
        bind.execute(sa.insert(changes).values(
            id=uuid.uuid4(), owner=owner, mission_id=mission_id, at=datetime.now(UTC).replace(tzinfo=None), by=BY_APP,
            what="Resumed.", why=WHY))
        changed += 1
    return changed


def upgrade() -> None:
    convert(op.get_bind())


def downgrade() -> None:
    # Forward only.
    pass
