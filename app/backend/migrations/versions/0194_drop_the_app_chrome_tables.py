"""The app's Chrome is gone (the owner, 2026-11-24: "Remove anything about chrome. we aren't using it."): nothing writes
or reads the tab register or a domain's chosen browser any more.

Drops `js_open_tabs` (one row for each tab the app's Chrome had open for the app, migration 0128) and
`js_browser_domains.browser` (the browser the owner chose for a domain's code-run page reads, migration 0177: every
page is read in the page browser now). Each is dropped only if it is there (a database made by the models after this
revision never had them). Forward only.

Revision ID: 0194
Revises: 0193
"""

import sqlalchemy as sa
from alembic import op

revision = "0194"
down_revision = "0193"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "js_open_tabs" in inspector.get_table_names():
        op.drop_table("js_open_tabs")
    if "browser" in {c["name"] for c in inspector.get_columns("js_browser_domains")}:
        with op.batch_alter_table("js_browser_domains") as batch:
            batch.drop_column("browser")


def downgrade() -> None:
    raise NotImplementedError("migrations only go forward")
