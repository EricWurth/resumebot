"""The SQLite file the port's tests (`test_sqlite_*.py`) work on: the worker's one `schema_template`, copied for each
test. A module's own fixture of the same name is the one it uses (`test_sqlite_bootstrap.py` makes its own, to start
from a file that is not yet in write-ahead log mode)."""

import shutil
from pathlib import Path

import pytest

from app import db, setup_cli
from tests.support import let_go


@pytest.fixture
def template(schema_template):
    """The file every copy is made from: the worker's `schema_template`, stamped at head."""
    return schema_template


@pytest.fixture
async def lite(template, tmp_path, monkeypatch):
    """The app's engine on its own copy of the made file. `db.among` makes ids one argument on SQLite;
    here the reads of rows by id run with a plain `IN`."""
    monkeypatch.setattr(db, "among", lambda column, ids: column.in_(list(ids)))
    path = tmp_path / "app.db"
    shutil.copyfile(template, path)
    engine = db.configure(db.sqlite_url(path))
    yield engine
    await let_go()


@pytest.fixture
async def lite_real_among(template, tmp_path):
    """The app's engine on its own copy of the made file, with the real SQLite `db.among` (`lite` swaps it for a plain
    `IN`)."""
    path = tmp_path / "app.db"
    shutil.copyfile(template, path)
    engine = db.configure(db.sqlite_url(path))
    yield engine
    await let_go()


def copying_the_schema(template: Path):
    """What stands in for `setup_cli.create_database`: it copies the worker's `schema_template` (create_schema plus the
    stamp at head, the same content) instead of building one (about 3 s each). Only the real-build tests ask for the
    real function."""
    def copy(url):
        path = setup_cli.database_file(url)
        if path is None or path.exists():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(template, path)
        return True

    return copy


@pytest.fixture
def copy_schema(monkeypatch, schema_template):
    """`setup_cli.init` makes its database by copying the worker's one `schema_template`, with no schema built."""
    monkeypatch.setattr(setup_cli, "create_database", copying_the_schema(schema_template))
