"""The night log and the quieter logs (lane log-foundation): what a night line may hold, which access lines are left
out, how a Busy and a repeated traceback read, what the event loop says of a task nobody awaited, and what reaches
night.log.
Fakes only: log records are made by hand and files are in a temp folder."""

import asyncio
import logging
import sys

import pytest

from app import db, log_setup, night_log
from app.errors import Busy


def test_url_logs_host_only():
    text = night_log.line("fetch", url="https://example.test/a/b?key=secret&q=words")
    assert "example.test" in text and "secret" not in text and "/a/b" not in text


def test_url_inside_free_text_loses_its_query():
    assert "secret" not in night_log.scrub("GET https://example.test/x?token=secret failed")


def test_free_text_is_cut_to_120():
    text = night_log.line("said", why="word " * 100)
    assert len(text.split("why=", 1)[1]) <= 122 + 1


def test_values_not_allow_listed_are_dropped():
    text = night_log.line("x", count=3, secret_amount=99, thing=object(), rows=[1], flag=True)
    assert "count=3" in text and "flag=yes" in text
    assert "secret_amount" not in text and "thing" not in text and "rows" not in text


def test_a_failing_field_never_raises():
    class Bad:
        def __str__(self):
            raise RuntimeError("no")

    assert night_log.line("x", why=Bad(), ok=1).startswith("x")
    night_log.emit("t", "x", why=Bad())  # no raise


def test_once_per_hour_and_bounded_memory():
    night_log.forget_said()
    assert night_log.once_per_hour("k", now=0.0)
    assert not night_log.once_per_hour("k", now=100.0)
    assert night_log.once_per_hour("k", now=3601.0)
    small = night_log.Bounded(3)
    for n in range(10):
        small[n] = n
    assert list(small) == [7, 8, 9]


def _access(path, status):
    return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                             ("127.0.0.1:1", "GET", path, "1.1", status), None)


def test_access_filter_drops_quiet_successes_keeps_failures_and_summarises(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(night_log, "emit", lambda area, event, **f: seen.append((event, f)))
    quiet = log_setup.QuietAccess()
    for path in ("/health", "/mcp/x", "/api/v1/agent/pull"):
        assert quiet.filter(_access(path, 200)) is False
        assert quiet.filter(_access(path, 302)) is False
    assert quiet.filter(_access("/mcp/x", 500)) is True
    assert quiet.filter(_access("/api/v1/agent/pull", 404)) is True
    assert quiet.filter(_access("/api/v1/roles", 200)) is True
    quiet.flush()
    assert seen and seen[0][0] == "access_summary" and seen[0][1]["dropped"] == 6


def _record(exc: BaseException) -> logging.LogRecord:
    try:
        raise exc
    except BaseException:
        info = sys.exc_info()
    return logging.LogRecord("x", logging.ERROR, "", 0, "pass failed", None, info)


def test_busy_traceback_is_one_line():
    record = _record(Busy("held"))
    assert log_setup.TracebackFilter().filter(record)
    assert record.exc_info is None and "Busy" in record.getMessage()


def test_identical_traceback_is_written_once_in_the_window():
    f = log_setup.TracebackFilter()

    def boom():
        raise ValueError("x")

    def fail():
        try:
            boom()
        except ValueError:
            return logging.LogRecord("x", logging.ERROR, "", 0, "failed", None, sys.exc_info())

    first, second = fail(), fail()
    f.filter(first)
    f.filter(second)
    assert first.exc_info is not None
    assert second.exc_info is None and "ValueError" in second.getMessage()


def test_process_that_does_not_load_is_logged_once():
    f = log_setup.TracebackFilter()
    def make():
        return logging.LogRecord("x", logging.WARNING, "", 0, "how they work: %s doesn't load as a process",
                                 ("jobsearch_round",), None)
    assert f.filter(make()) is True
    assert f.filter(make()) is False


def test_strict_io_message_has_no_query_string(monkeypatch):
    monkeypatch.setattr(db, "in_transaction", lambda: True)
    with pytest.raises(db.IoInTransaction) as caught:
        db.outside_transaction("GET https://example.test/p?key=secret")
    assert "secret" not in str(caught.value) and "example.test" in str(caught.value)
    db.io_caught.clear()


async def test_loop_handler_names_the_task_and_nothing_secret(caplog):
    async def worker():
        raise RuntimeError("password=hunter2")

    task = asyncio.create_task(worker(), name="the-worker")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    context = {"message": "Task exception was never retrieved", "exception": task.exception(), "task": task}
    with caplog.at_level(logging.ERROR):
        log_setup.loop_exception_handler(asyncio.get_running_loop(), context)
    text = caplog.text
    assert "the-worker" in text and "RuntimeError" in text and "hunter2" not in text


def test_night_log_gets_night_lines_only(tmp_path, monkeypatch):
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    from app import settings

    monkeypatch.setattr(settings, "data_dir", lambda: tmp_path)
    handler = log_setup.night_file_handler()
    assert handler is not None
    night = logging.getLogger(night_log.LOGGER)
    night.addHandler(handler)
    monkeypatch.setattr(night, "level", logging.INFO)
    try:
        night_log.emit("engine", "start", program="engine", version="1.0.0", pid=5)
        night_log.emit("engine", "schema_ready", program="engine", ms=12)
        night_log.emit("page", "stop", program="page")
        logging.getLogger("app.other").warning("not a night line")
    finally:
        night.removeHandler(handler)
    text = (tmp_path / "logs" / night_log.FILE_NAME).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 3 and "not a night line" not in text
    assert "start program=engine" in lines[0] and "schema_ready" in lines[1] and "stop" in lines[2]
    assert lines[0][4] == "-" and ("+" in lines[0][:30] or "-" in lines[0][19:30])  # ISO time with its offset


def test_night_handler_sets_the_file_aside_at_its_limit(tmp_path):
    handler = night_log.NightHandler(tmp_path / "night.log", limit=50, keep=2)
    logger = logging.getLogger("app.night.test_rotate")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        for n in range(20):
            logger.info("line number %d with some padding", n)
    finally:
        logger.removeHandler(handler)
    assert (tmp_path / "night.log.1").exists() and not (tmp_path / "night.log.3").exists()


async def test_loop_handler_logs_the_oserror_codes(caplog):
    err = OSError(0, "x")
    err.winerror = 1450  # type: ignore[attr-defined]
    err.errno = 12
    with caplog.at_level(logging.ERROR):
        log_setup.loop_exception_handler(asyncio.get_running_loop(), {"message": "m", "exception": err})
    assert "winerror 1450" in caplog.text and "errno 12" in caplog.text


def _record_with(exc: BaseException, level=logging.ERROR) -> logging.LogRecord:
    try:
        raise exc
    except BaseException:
        return logging.LogRecord("x", level, "", 0, "failed", None, sys.exc_info())


@pytest.mark.parametrize("exc", [asyncio.CancelledError(), ConnectionResetError(10054, "reset"),
                                 OSError(0, "gone", None, 64)])
def test_restart_and_client_drop_tracebacks_are_not_errors(exc):
    record = _record_with(exc)
    shown = log_setup.TracebackFilter().filter(record)
    assert record.levelno == logging.DEBUG and shown is False


def test_a_real_error_still_logs_at_error_with_its_traceback():
    record = _record_with(ValueError("boom"))
    assert log_setup.TracebackFilter().filter(record) is True
    assert record.levelno == logging.ERROR and record.exc_info is not None
