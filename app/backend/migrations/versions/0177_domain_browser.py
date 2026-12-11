"""The browser chosen for a domain (docs/PRD.md 28.x; the owner, 2026-11-20).

Adds `js_browser_domains.browser`: `camoufox` when the owner chose that browser for the domain's code-run page reads,
absent for the app's Chrome. Every existing row stays absent. Made only if missing (a database made by the models
before Alembic reached this revision already has it). Forward only.

Revision ID: 0177
Revises: 0176
"""

import sqlalchemy as sa
from alembic import op

revision = "0177"
down_revision = "0176"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("js_browser_domains")}
    if "browser" not in columns:
        with op.batch_alter_table("js_browser_domains") as batch:
            batch.add_column(sa.Column("browser", sa.String(10), nullable=True))
