"""The supervisor watch task of 2.53.0 is gone (the owner, 2026-12-04: "a watcher to watch the watcher"): the install
registers none, and setup removes one an earlier install left for this data folder. Everything is faked: no task is
registered or removed and no process is started."""

import subprocess
from pathlib import Path

import pytest

from app import setup_cli

STACK = Path(__file__).resolve().parents[3] / "scripts" / "local" / "stack.py"


class Shell:
    """What PowerShell would answer: `held` maps a task name to its arguments."""

    def __init__(self, held=None):
        self.scripts, self.held = [], held or {}

    def powershell(self, script):
        self.scripts.append(script)
        name = script.split("-TaskName '")[1].split("'")[0] if "-TaskName '" in script else ""
        if "Unregister-ScheduledTask" in script:
            self.held.pop(name, None)
        text = f"TASK {self.held[name]}\n" if "Get-ScheduledTask" in script and name in self.held else ""
        return subprocess.CompletedProcess([], 0, text, "")


def _use(monkeypatch, shell):
    monkeypatch.setattr(setup_cli, "PLATFORM", type("P", (), {"powershell": staticmethod(shell.powershell)}))
    monkeypatch.setattr(setup_cli.sys, "platform", "win32")


def test_registering_the_start_task_registers_no_watch_task(tmp_path, monkeypatch):
    shell = Shell()
    _use(monkeypatch, shell)
    monkeypatch.setattr(setup_cli, "_start_task", lambda name: None)
    program, arguments = setup_cli.start_command(tmp_path)
    assert setup_cli._register_task(program, arguments, "resumebot-start-ab12cd34") is None
    registered = [script for script in shell.scripts if "Register-ScheduledTask" in script]
    assert len(registered) == 1 and registered[0].count("Register-ScheduledTask") == 1
    assert "start-watch" not in registered[0] and "revive" not in registered[0]


def test_the_start_task_is_registered_with_no_wake_timer(tmp_path, monkeypatch):
    """R-SCH-07: no wake timer, so people can run the app while they work and sleep at night (docs/PRD.md 25.14)."""
    shell = Shell()
    _use(monkeypatch, shell)
    monkeypatch.setattr(setup_cli, "_start_task", lambda name: None)
    program, arguments = setup_cli.start_command(tmp_path)
    setup_cli._register_task(program, arguments, "resumebot-start-ab12cd34")
    registered = next(script for script in shell.scripts if "Register-ScheduledTask" in script)
    assert "WakeToRun" not in registered
    # the owner, 2026-12-10: the one trigger is a sign-in, never a clock or a repetition
    assert registered.count("New-ScheduledTaskTrigger") == 1 and "-AtLogOn" in registered
    assert "Repetition" not in registered


def test_the_launcher_has_no_revive_command():
    assert "revive" not in STACK.read_text(encoding="utf-8")


def test_the_watch_task_is_removed_for_the_same_data_folder_only(tmp_path, monkeypatch):
    mine, other = tmp_path / "mine", tmp_path / "other"
    shell = Shell({"resumebot-start-watch": f'"stack.py" --data "{other}" revive'})
    _use(monkeypatch, shell)
    assert setup_cli.remove_watch_task(mine) is False
    assert not any("Unregister-ScheduledTask" in script for script in shell.scripts)
    shell.held["resumebot-start-watch"] = f'"stack.py" --data "{mine}" revive'
    assert setup_cli.remove_watch_task(mine) is True
    assert "resumebot-start-watch" not in shell.held


@pytest.mark.parametrize("tagged", [False, True])
def test_setup_removes_a_leftover_watch_task_naming_this_data_folder(tmp_path, monkeypatch, capsys, tagged):
    mine = tmp_path / "mine"
    name = f"resumebot-start-watch-{setup_cli._data_tag(mine)}" if tagged else "resumebot-start-watch"
    shell = Shell({name: f'"stack.py" --data "{mine}" revive',
                   "resumebot-start-watch-other": f'"stack.py" --data "{tmp_path / "other"}" revive'})
    _use(monkeypatch, shell)
    assert setup_cli.remove_leftover_watch_tasks(mine) == [name]
    assert name not in shell.held and "resumebot-start-watch-other" in shell.held
    assert "removed the old supervisor watch task" in capsys.readouterr().out
