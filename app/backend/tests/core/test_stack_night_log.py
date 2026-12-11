"""The launcher's lines in the night log: a restart is written as one line, and night.log is set aside at 5 MB with
8 kept, not at the 10 MB and 3 of the other logs. Made-up folders; nothing waits."""

import importlib.util
import sys
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parents[3] / "scripts" / "local" / "stack.py"

pytestmark = pytest.mark.skipif(not STACK.exists(), reason="the launcher is not in this image")


@pytest.fixture(scope="module")
def stack():
    spec = importlib.util.spec_from_file_location("resumebot_stack_for_night_log", STACK)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_restart_line_names_the_program_and_pids(stack, tmp_path):
    stack.night_say(tmp_path, "restart", program="engine", old_pid=1, exit=3, new_pid=2, why="health check failed")
    text = (tmp_path / "night.log").read_text(encoding="utf-8")
    assert " restart program=engine old_pid=1 exit=3 new_pid=2" in text and 'why="health check failed"' in text


def test_roll_keeps_the_night_log_to_its_own_limit(stack, tmp_path):
    (tmp_path / "night.log").write_bytes(b"x" * (stack.NIGHT_LIMIT + 1))
    (tmp_path / "engine.log").write_bytes(b"x" * (stack.NIGHT_LIMIT + 1))  # over 5 MB, under the others' 10 MB
    stack.roll(tmp_path)
    assert (tmp_path / "night.log.1").exists() and not (tmp_path / "engine.log.1").exists()
