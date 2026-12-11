"""What wrote a packet and which packet an application sent (docs/PRD.md path 10; the owner, 2026-12-02).

Adds `js_packets.writer` (JSON, `{}` for every packet made before: the instruction files' sha and version, the models
and the app's version a packet was written with) and `js_opportunities.applied_packet_id` (a nullable link to the
packet the application sent, emptied when the packet's row goes, indexed).

The link is filled for the roles that were applied before this: the newest packet of the role that was Ready or
Replaced and made at or before the role's first move to Applied; empty when there is none. `writer` is left `{}` on
old packets: what wrote them is not known. Each part is added only if missing (a database made by the models before
Alembic reached this revision has them), and the fill touches only an empty link, so a second run changes nothing.
Forward only.

Revision ID: 0204
Revises: 0203
"""

import sqlalchemy as sa
from alembic import op

revision = "0204"
down_revision = "0203"
branch_labels = None
depends_on = None

LINK = "fk_js_opportunities_applied_packet_id"
INDEX = "ix_js_opportunities_applied_packet_id"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "writer" not in {c["name"] for c in inspector.get_columns("js_packets")}:
        op.add_column("js_packets", sa.Column("writer", sa.JSON(), nullable=False, server_default="{}"))
    if "applied_packet_id" not in {c["name"] for c in inspector.get_columns("js_opportunities")}:
        bind = op.get_bind()
        if bind.dialect.name == "sqlite":
            # Not a batch: it recreates the table, and with foreign keys on, dropping the old one would delete every
            # packet, stage move and note that points at a role. SQLite adds a column with a reference in place.
            kind = sa.Uuid().compile(dialect=bind.dialect)
            op.execute(sa.text(
                f"ALTER TABLE js_opportunities ADD COLUMN applied_packet_id {kind} "
                f"CONSTRAINT {LINK} REFERENCES js_packets (id) ON DELETE SET NULL"))
        else:
            op.add_column("js_opportunities", sa.Column("applied_packet_id", sa.Uuid(), nullable=True))
            op.create_foreign_key(LINK, "js_opportunities", "js_packets", ["applied_packet_id"], ["id"],
                                  ondelete="SET NULL")
    if INDEX not in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("js_opportunities")}:
        op.create_index(INDEX, "js_opportunities", ["applied_packet_id"])
    op.execute(sa.text(
        """
        UPDATE js_opportunities SET applied_packet_id = (
            SELECT p.id FROM js_packets p
            WHERE p.role_id = js_opportunities.id AND p.status IN ('ready', 'replaced')
              AND p.created_at <= (SELECT min(m.at) FROM js_stage_moves m
                                   WHERE m.role_id = js_opportunities.id AND m.to_status = 'applied')
            ORDER BY p.version DESC LIMIT 1)
        WHERE applied_packet_id IS NULL
          AND EXISTS (SELECT 1 FROM js_stage_moves m WHERE m.role_id = js_opportunities.id AND m.to_status = 'applied')
        """
    ))
