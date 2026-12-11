"""Migration 0182 fills the page and word limits from the rules' wording once. Everything here is made up."""

import importlib.util

import sqlalchemy as sa

from app import db

_path = db.BACKEND_DIR / "migrations" / "versions" / "0182_limits_from_the_rules_wording.py"
_spec = importlib.util.spec_from_file_location("migration_0182", _path)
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


def _put(conn, table, owner, version, data, kind="writing"):
    conn.execute(sa.insert(table).values(id=sa.func.hex(sa.func.randomblob(16)), owner=owner, kind=kind,
                                         version=version, data=data, saved_by="t", why="", saved_at=None))


def _newest(conn, table, owner):
    return conn.execute(sa.select(table.c.version, table.c.data).where(table.c.owner == owner)
                        .order_by(table.c.version.desc())).first()


def _rule(says):
    return {"id": "r", "says": says}


def test_wording_with_numbers_fills_the_fields_and_leaves_the_sentences_alone():
    engine, table = _bind()
    data = {"resume_global": [_rule("Keep it to at most two pages.")],
            "letter_global": [_rule("About 250 to 400 words. Verify: count the words.")]}
    with engine.begin() as conn:
        _put(conn, table, "a", 1, data)
        assert m.fill(conn) == 1
        newest = _newest(conn, table, "a")
    assert newest.version == 2
    assert newest.data["limits"] == {"resume_pages_most": 2, "letter_words_fewest": 250, "letter_words_most": 400}
    assert newest.data["resume_global"] == data["resume_global"]
    assert newest.data["letter_global"] == data["letter_global"]


def test_wording_without_a_number_leaves_the_fields_empty_and_adds_no_version():
    engine, table = _bind()
    with engine.begin() as conn:
        _put(conn, table, "a", 1, {"resume_global": [_rule("Keep it short.")], "letter_global": [_rule("Be warm.")]})
        assert m.fill(conn) == 0
        assert _newest(conn, table, "a").version == 1


def test_only_the_empty_fields_are_filled_and_a_set_field_is_never_overwritten():
    engine, table = _bind()
    data = {"resume_global": [_rule("At most two pages.")], "letter_global": [_rule("Never more than 400 words.")],
            "limits": {"resume_pages_most": 1, "letter_words_fewest": None, "i_in_a_row": 3}}
    with engine.begin() as conn:
        _put(conn, table, "a", 1, data)
        assert m.fill(conn) == 1
        newest = _newest(conn, table, "a")
        assert m.fill(conn) == 0  # a second run changes nothing
    assert newest.data["limits"] == {"resume_pages_most": 1, "letter_words_fewest": None, "i_in_a_row": 3,
                                     "letter_words_most": 400}


def test_only_the_newest_version_and_only_the_writing_document_are_read():
    engine, table = _bind()
    with engine.begin() as conn:
        _put(conn, table, "a", 1, {"resume_global": [_rule("At most one page.")]})
        _put(conn, table, "a", 2, {"resume_global": [_rule("Fine.")]})
        _put(conn, table, "b", 1, {"resume_global": [_rule("At most one page.")]}, kind="resume")
        assert m.fill(conn) == 0
