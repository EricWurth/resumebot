"""An install's packet folder moves from its settings file into Document Creation Rules (the owner, 2026-11-21).

Until now the folder finished packets are saved to was the settings file's `RESUMEBOT_PACKET_DIR`. It is the owner's
`files.folder` on Document Creation Rules now, and the settings file's line is not read. For each owner whose newest
Document Creation Rules holds no folder, this migration saves one new version with the folder the install's settings
named (the process environment first, then the data folder's `.env`), so packets keep being saved where they were. A
document that already names a folder, an install whose settings named none, and an owner with no document get nothing;
a second run changes nothing. A migration reads no app code. Forward only.

Revision ID: 0181
Revises: 0180
"""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0181"
down_revision = "0180"
branch_labels = None
depends_on = None

SETTING = "RESUMEBOT_PACKET_DIR"
DATA_DIR = "RESUMEBOT_DATA_DIR"
SAVED_BY = "migration 0181"
WHY = ("The folder finished packets are saved to is a field on Document Creation Rules now. It is the folder your "
       "install's settings file named, so packets are saved where they were.")

_JSON = sa.JSON()
versions = sa.table("profile_versions", sa.column("id", sa.Uuid), sa.column("owner", sa.String),
                    sa.column("kind", sa.String), sa.column("version", sa.Integer), sa.column("data", _JSON),
                    sa.column("saved_by", sa.String), sa.column("why", sa.Text),
                    sa.column("saved_at", sa.DateTime(timezone=True)))


def _from_env_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""
    found = ""
    for raw in text.splitlines():
        key, sep, value = raw.strip().partition("=")
        if sep and key.strip() == SETTING:
            found = value.strip().strip("\"'")
    return found


def named_folder() -> str:
    """The folder the install's settings named: the environment first, then the data folder's `.env`; "" for none."""
    value = os.environ.get(SETTING, "").strip()
    if value:
        return value
    data = os.environ.get(DATA_DIR, "").strip()
    return _from_env_file(Path(data).expanduser() / ".env") if data else ""


def carry(bind, folder: str) -> int:
    """Add the next version of each owner's Document Creation Rules that has no folder, with `folder` in it. Returns how
    many were added."""
    if not folder:
        return 0
    newest: dict[str, sa.Row] = {}
    for row in bind.execute(sa.select(versions.c.owner, versions.c.version, versions.c.data)
                            .where(versions.c.kind == "writing").order_by(versions.c.owner, versions.c.version)).all():
        newest[row.owner] = row
    added = 0
    for owner, row in newest.items():
        data = row.data if isinstance(row.data, dict) else json.loads(row.data)
        files = data.get("files") if isinstance(data.get("files"), dict) else {}
        if str(files.get("folder") or "").strip():
            continue
        bind.execute(sa.insert(versions).values(
            id=uuid.uuid4(), owner=owner, kind="writing", version=row.version + 1,
            data={**data, "files": {**files, "folder": folder}}, saved_by=SAVED_BY, why=WHY,
            saved_at=datetime.now(UTC)))
        added += 1
    return added


def upgrade() -> None:
    bind = op.get_bind()
    if "profile_versions" in set(sa.inspect(bind).get_table_names()):
        carry(bind, named_folder())


def downgrade() -> None:
    pass
