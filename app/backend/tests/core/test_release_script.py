"""app/scripts/release.ps1: its dry run lists the steps in the order the runbook gives, and a backup that fails
(exit 2 or more) stops before anything changes. PowerShell only, so Windows only, like the suite's other
PowerShell tests."""

import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the release script is PowerShell on Windows")

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "release.ps1"


def _powershell(command: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        capture_output=True, text=True, timeout=120,
    )


def test_dry_run_lists_backup_stop_checkout_setup_start_smoke_in_order_and_runs_nothing():
    run = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
         "-Version", "9.9.9", "-AppDir", "app-dir-nowhere", "-DataDir", "data-dir-nowhere", "-DryRun",
         "-MergedBranches", "fix/a,feat/b"],  # with -File this arrives as one string
        capture_output=True, text=True, timeout=120,
    )
    assert run.returncode == 0, run.stderr
    assert "Branches deleted after the push: release/9.9.9; fix/a; feat/b" in run.stdout
    plan = [line for line in run.stdout.splitlines() if re.match(r"^\d+\. ", line)]
    order = ["back up", "stop the app", "check out", "set up", "start the app", "smoke"]
    positions = [next(i for i, line in enumerate(plan) if key in line) for key in order]
    assert positions == sorted(positions) and len(set(positions)) == len(order)
    release_steps = [i for i, line in enumerate(plan) if line.split(". ", 1)[1].startswith("Release:")]
    assert max(release_steps) < positions[0]  # the release is done before the update begins


def test_a_backup_that_exits_two_or_more_is_fatal(tmp_path):
    fake = tmp_path / "fake-backup.cmd"
    fake.write_text("@exit /b 2\r\n")
    run = _powershell(f". '{SCRIPT}' -Version 9.9.9; Invoke-Backup '{fake}' 'unused.py' 'unused-data'; 'REACHED'")
    assert "No backup was made" in run.stderr
    assert "REACHED" not in run.stdout


def test_a_backup_that_exits_one_goes_on(tmp_path):
    fake = tmp_path / "fake-backup.cmd"
    fake.write_text("@exit /b 1\r\n")
    run = _powershell(f". '{SCRIPT}' -Version 9.9.9; Invoke-Backup '{fake}' 'unused.py' 'unused-data'; 'REACHED'")
    assert "REACHED" in run.stdout


def test_the_door_read_reaches_the_door_with_the_owners_header_and_prints_its_answer(tmp_path):
    """Windows PowerShell 5 drops the double quotes of an argument, so neither the code nor the header may be one."""
    asked = []

    class Door(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.headers.get("X-Made-Up"), body["method"]))
            said = {"result": {"content": [{"type": "text", "text": "read " + str(
                (body.get("params") or {}).get("arguments"))}]}}
            out = json.dumps(said).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack = tmp_path / "stack.py"
    stack.write_text("import json; print(json.dumps({'X-Made-Up': 'a value'}))", encoding="utf-8")
    try:
        run = _powershell(
            f". '{SCRIPT}' -Version 9.9.9 -PagePort {server.server_port}; $AppPython = '{sys.executable}'; "
            f"$Stack = '{stack}'; Invoke-Door 'data.rules'")
    finally:
        server.shutdown()
        server.server_close()
    assert run.returncode == 0, run.stdout + run.stderr
    assert "read {'action': 'data.rules'}" in run.stdout
    assert asked and {header for header, _ in asked} == {"a value"}
    assert "a value" not in run.stdout + run.stderr
