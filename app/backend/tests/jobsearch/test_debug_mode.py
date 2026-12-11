"""Debug mode (2.54.0, JOBSEARCH_DEBUG): crash dumps and the engine's stall logger run only when it is on. Fakes only:
a temp data folder, no real crash."""

import threading

import pytest

from app import crash_dump, settings
from app.jobsearch.work import resources


@pytest.fixture(autouse=True)
def clean():
    resources.reset()
    yield
    crash_dump.disable()
    resources._dog = None
    resources.reset()


def _watchdogs():
    return [t for t in threading.enumerate() if t.name == "loop-watchdog"]


def test_debug_defaults_to_off():
    assert settings.JobSearchSettings(_env_file=None).debug is False


def test_debug_is_read_from_the_settings_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("JOBSEARCH_DEBUG=true\n", encoding="utf-8")
    assert settings.JobSearchSettings(_env_file=str(env)).debug is True


@pytest.mark.asyncio
async def test_debug_off_opens_no_crash_file_and_starts_no_stall_watchdog(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.settings, "debug", False)
    task = resources.start("engine", tmp_path)
    try:
        assert not (tmp_path / "logs" / "crash-engine.log").exists()
        assert crash_dump._open is None
        assert resources._dog is None and _watchdogs() == []
    finally:
        await resources.stop()
        assert task is None or task.done()


@pytest.mark.asyncio
async def test_debug_on_opens_a_crash_file_and_starts_the_stall_watchdog(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.settings, "debug", True)
    resources.start("engine", tmp_path)
    try:
        assert (tmp_path / "logs" / "crash-engine.log").exists()
        assert crash_dump._open is not None
        assert resources._dog is not None and len(_watchdogs()) == 1
    finally:
        await resources.stop()
    assert crash_dump._open is None and _watchdogs() == []


def test_the_crash_file_is_one_per_program_and_appended(tmp_path):
    crash_dump.enable("page", tmp_path, True)
    crash_dump.disable()
    (tmp_path / "logs" / "crash-page.log").write_text("earlier\n", encoding="utf-8")
    crash_dump.enable("page", tmp_path, True)
    crash_dump.disable()
    assert (tmp_path / "logs" / "crash-page.log").read_text(encoding="utf-8") == "earlier\n"


def test_no_data_folder_means_no_crash_file():
    assert crash_dump.enable("page", None, True) is None
