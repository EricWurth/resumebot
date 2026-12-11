"""Two diagnostic log lines (2026-12-01 night diagnosis): the long-hold warning names a short stack of app frames
where the turn was taken, and a read group the browser queue hides is logged once per change with its lease holder."""

import logging

from app import db
from app.jobsearch.browser import takeable
from app.jobsearch.fetch import groups


def _inner():
    return db._place_of_turn()


def _outer():
    return _inner()


def test_the_place_of_a_turn_is_a_few_app_frames_not_one():
    place = _outer()
    frames = place.split(" < ")
    assert 2 <= len(frames) <= 4
    assert frames[0].endswith(f"{_inner.__name__}:{_inner.__code__.co_firstlineno + 1}")
    assert any(f"{_outer.__name__}" in f for f in frames)
    assert "\n" not in place


def test_the_long_hold_warning_carries_the_stack(caplog):
    with caplog.at_level(logging.WARNING, logger=db.log.name):
        db._warn_long_hold(db.HOLD_WARN_SECONDS + 1, "app.a:f:1 < app.b:g:2", "mcp x")
    assert "taken at app.a:f:1 < app.b:g:2" in caplog.text and "mcp x" in caplog.text


async def test_a_hidden_group_is_logged_once_per_change_with_its_holder(caplog, monkeypatch):
    takeable._last_hidden.clear()
    lease = groups._lease("grp-one")
    lease.take("some-site", groups.BATCH)
    try:
        with caplog.at_level(logging.INFO, logger=takeable.log.name):
            assert "grp-one" in takeable.held_groups()
            takeable.held_groups()
        lines = [r.getMessage() for r in caplog.records if "grp-one" in r.getMessage()]
        assert len(lines) == 1
        assert "some-site" in lines[0] and groups.BATCH in lines[0] and "http" not in lines[0]
        lease.give_up(groups.BATCH)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=takeable.log.name):
            takeable.held_groups()
        assert "grp-one" not in caplog.text
        lease.take("other-site", groups.BATCH)
        with caplog.at_level(logging.INFO, logger=takeable.log.name):
            takeable.held_groups()
        assert "other-site" in caplog.text
    finally:
        lease.holders.clear()
        lease.site = None


def _end_long_turn(**kw):
    held = {"waited": 0.0, "held": db.HOLD_WARN_SECONDS + 3, "place": "app.a:f:1", "holder": "mcp x"}
    db._end_turn(**{**held, **kw})


def test_debug_mode_says_what_a_long_hold_waited_on_when_the_file_lock_did_it(caplog, monkeypatch):
    """PRD 17.12 (3.0.0): a turn held over 2 s names what it waited on in debug mode, so a stall can be told apart."""
    monkeypatch.setattr(db.settings, "debug", True)
    with caplog.at_level(logging.DEBUG, logger=db.log.name):
        _end_long_turn(stmt=0.1, file_wait=4.0)
    said = [r.getMessage() for r in caplog.records if "waited on" in r.getMessage()]
    assert len(said) == 1 and "file lock" in said[0] and "app.a:f:1" in said[0] and "mcp x" in said[0]


def test_debug_mode_says_a_long_hold_with_no_database_time_was_the_holders_own_code(caplog, monkeypatch):
    monkeypatch.setattr(db.settings, "debug", True)
    with caplog.at_level(logging.DEBUG, logger=db.log.name):
        _end_long_turn(stmt=0.0, file_wait=0.0)
    said = [r.getMessage() for r in caplog.records if "waited on" in r.getMessage()]
    assert len(said) == 1 and "own code" in said[0]


def test_normal_mode_and_short_holds_add_no_waited_on_line(caplog, monkeypatch):
    with caplog.at_level(logging.DEBUG, logger=db.log.name):
        monkeypatch.setattr(db.settings, "debug", False)
        _end_long_turn(stmt=0.1, file_wait=4.0)
        monkeypatch.setattr(db.settings, "debug", True)
        _end_long_turn(held=0.5, stmt=0.1, file_wait=4.0)
    assert "waited on" not in caplog.text
