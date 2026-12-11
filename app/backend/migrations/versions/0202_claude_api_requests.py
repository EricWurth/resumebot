"""Claude Code's own telemetry, by hour, lane and kind (the owner, 2026-12-01, the bandwidth question).

Adds `js_claude_api_requests`: one row for each (owner, hour, lane, kind, model) with the count of API requests and the
sums of their input, output, cache-read and cache-creation tokens, cost and time, filled by the engine's `/otlp` door
from the sessions' own OpenTelemetry. No prompt, answer, account or session identity is kept. Added only if missing.
Forward only.

Revision ID: 0202
Revises: 0201
"""

import sqlalchemy as sa
from alembic import op

revision = "0202"
down_revision = "0201"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "js_claude_api_requests" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "js_claude_api_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner", sa.String(80), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lane", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kind", sa.String(40), nullable=False, server_default="unknown"),
        sa.Column("model", sa.String(40), nullable=False, server_default="unknown"),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cache_creation_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.UniqueConstraint("owner", "hour", "lane", "kind", "model", name="uq_js_claude_api_requests_key"),
    )
    op.create_index("ix_js_claude_api_requests_owner_hour", "js_claude_api_requests", ["owner", "hour"])
