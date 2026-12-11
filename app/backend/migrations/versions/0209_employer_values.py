"""The employer's own stated mission and values (the owner, 2026-12-06).

`js_employers.values` holds what research quoted from the employer's own site: {mission?, values: [{name,
definition?}]}. Null until found. The composer speaks to them only when it is set (docs/PRD.md 36.2, 43). Add column
only. Forward only.

Revision ID: 0209
Revises: 0208
"""

import sqlalchemy as sa
from alembic import op

revision = "0209"
down_revision = "0208"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_employers")}
    if "values" not in have:
        op.add_column("js_employers", sa.Column("values", sa.JSON(), nullable=True))
