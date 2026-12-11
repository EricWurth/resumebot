"""Migration 0181 carries an install's packet folder from its settings into Document Creation Rules (`files.folder`).
Everything here is made up."""

import importlib.util

import sqlalchemy as sa

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0181_packet_folder_into_writing.py"
_spec = importlib.util.spec_from_file_location("migration_0181", _path)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def _bind():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    table = sa.Table("profile_versions", meta, sa.Column("id", sa.Uuid), sa.Column("owner", sa.String),
                     sa.Column("kind", sa.String), sa.Column("version", sa.Integer), sa.Column("data", sa.JSON),
                     sa.Column("saved_by", sa.String), sa.Column("why", sa.Text),
                     sa.Column("saved_at", sa.DateTime(timezone=True)))
    meta.create_all(engine)
    return engine, table


def _put(conn, table, owner, kind, version, data):
    conn.execute(sa.insert(table).values(id=sa.func.hex(sa.func.randomblob(16)), owner=owner, kind=kind,
                                         version=version, data=data, saved_by="t", why="", saved_at=None))


def test_a_document_with_no_folder_gets_the_settings_folder_as_its_next_version():
    engine, table = _bind()
    with engine.begin() as conn:
        _put(conn, table, "a", "writing", 1, {"files": {"folder": "", "part_most": 40}})
        assert m.carry(conn, "D:/mine") == 1
        newest = conn.execute(sa.select(table.c.version, table.c.data).where(table.c.owner == "a")
                              .order_by(table.c.version.desc())).first()
    assert newest.version == 2
    assert newest.data["files"] == {"folder": "D:/mine", "part_most": 40}


def test_a_folder_already_named_a_second_run_and_no_setting_change_nothing():
    engine, table = _bind()
    with engine.begin() as conn:
        _put(conn, table, "a", "writing", 1, {"files": {"folder": "E:/theirs"}})
        _put(conn, table, "b", "writing", 1, {})
        _put(conn, table, "c", "resume", 1, {})
        assert m.carry(conn, "") == 0
        assert m.carry(conn, "D:/mine") == 1  # only b: a names one, c is another document
        assert m.carry(conn, "D:/mine") == 0


def test_the_folder_is_read_from_the_environment_then_the_data_folders_settings_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("JOBSEARCH_OWNER=x\nRESUMEBOT_PACKET_DIR=F:/from-file\n", encoding="utf-8")
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RESUMEBOT_PACKET_DIR", raising=False)
    assert m.named_folder() == "F:/from-file"
    monkeypatch.setenv("RESUMEBOT_PACKET_DIR", "G:/from-env")
    assert m.named_folder() == "G:/from-env"
    monkeypatch.delenv("RESUMEBOT_PACKET_DIR")
    monkeypatch.delenv("RESUMEBOT_DATA_DIR")
    assert m.named_folder() == ""
