"""The install rehearsal's own parts (app/scripts/local/rehearse.py and rehearsal/): the scenario files are well formed
and cover what the plan names, the leak scanner and the port choice do their one job, the fake Claude Code behaves like
the real one where the install depends on it, and two cheap scenarios run end to end. The full tiers run by
`dev.py rehearse` (and the fast tier inside `dev.py check`), not here."""

import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

LOCAL = Path(__file__).resolve().parents[3] / "scripts" / "local"
spec = importlib.util.spec_from_file_location("rehearse_under_test", LOCAL / "rehearse.py")
rehearse = importlib.util.module_from_spec(spec)
sys.modules["rehearse_under_test"] = rehearse
spec.loader.exec_module(rehearse)

SCENARIOS = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((LOCAL / "rehearsal").glob("*.json"))]
FAST_PLAN = {2, 3, 4, 5, 9, 10, 16, 17, 18, 19, 21}
SLOW_PLAN = {1, 6, 8, 14, 20}


def test_every_scenario_names_its_tier_and_only_known_operations_and_checks():
    names = [spec["name"] for spec in SCENARIOS]
    assert len(names) == len(set(names))
    for scenario in SCENARIOS:
        assert scenario["tier"] in ("fast", "slow"), scenario["name"]
        assert scenario.get("steps") or scenario.get("interrupt_each_step"), scenario["name"]
        for step in scenario["steps"]:
            assert sum(key in step for key in ("run", "op", "check")) == 1, (scenario["name"], step)
            assert step.get("op", "file") in rehearse.OPS, (scenario["name"], step)
            assert step.get("check", "exists") in rehearse.CHECKS, (scenario["name"], step)
            assert set(step.get("run", {})) <= {"expect_rc", "args", "repo", "owner"}, (scenario["name"], step)


def test_the_fast_tier_holds_the_plans_fast_scenarios_and_the_slow_tier_the_rest():
    fast = {spec["plan"] for spec in SCENARIOS if spec["tier"] == "fast"}
    slow = {spec["plan"] for spec in SCENARIOS if spec["tier"] == "slow"}
    assert FAST_PLAN <= fast and SLOW_PLAN <= slow


def test_a_scenario_starts_the_default_fast_run_and_the_slow_ones_only_with_the_flag():
    assert {spec["tier"] for spec in rehearse.scenarios(False, [])} == {"fast"}
    assert {"slow", "fast"} == {spec["tier"] for spec in rehearse.scenarios(True, [])}
    assert [spec["name"] for spec in rehearse.scenarios(False, ["fresh-install"])] == ["fresh-install"]


@pytest.mark.parametrize("text", ["sk-ant-oat01-" + "A1b2C3d4" * 6, "x " + "0123456789abcdef" * 4 + " y"])
def test_the_leak_scanner_finds_a_token_shaped_string(text):
    assert rehearse.leaks(text, [])


def test_the_leak_scanner_finds_a_scenarios_own_secret_and_passes_clean_text():
    assert rehearse.leaks("the value is hunter2-hunter2", ["hunter2-hunter2"])
    assert rehearse.leaks("[connect] registered the doors, and they answer", ["hunter2-hunter2"]) == []
    assert "hunter2" not in " ".join(rehearse.leaks("the value is hunter2-hunter2", ["hunter2-hunter2"]))


def test_the_port_pair_is_never_one_of_the_owners_ports():
    for _ in range(300):
        page = rehearse.free_ports()
        assert {page, page + rehearse.ENGINE_OFFSET}.isdisjoint(rehearse.FORBIDDEN_PORTS)
        rehearse.release_ports(page)
    with pytest.raises(AssertionError):
        rehearse.guard_port("http://127.0.0.1:8430/health")
    with pytest.raises(AssertionError):
        rehearse.guard_port("http://127.0.0.1:8653")
    rehearse.guard_port("http://127.0.0.1:25000/health")


class Claude:
    """The fake Claude Code, run as a program with its own configuration folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def __call__(self, *words: str, broken: bool = False):
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.folder)}
        program = [sys.executable, str(LOCAL / "rehearsal" / "fake_claude.py")]
        command = [*program, *(["--broken"] if broken else []), *words]
        return subprocess.run(command, env=env, capture_output=True, check=False)


def test_the_fake_claude_keeps_doors_in_its_own_json_file_and_refuses_a_name_taken(tmp_path):
    claude = Claude(tmp_path)
    add = ["mcp", "add", "--transport", "http", "--scope", "user", "door", "http://127.0.0.1:1/x/", "--header",
           "Authorization: Bearer tok"]
    assert claude(*add).returncode == 0
    assert b"already exists" in claude(*add).stderr
    got = claude("mcp", "get", "door")
    assert got.returncode == 0 and b"URL: http://127.0.0.1:1/x/" in got.stdout and b"Bearer tok" in got.stdout
    assert claude("mcp", "remove", "door", "--scope", "user").returncode == 0
    assert claude("mcp", "get", "door").returncode == 1
    assert json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8"))["mcpServers"] == {}


def test_the_fake_claude_can_print_undefined_bytes_refuse_one_address_and_be_a_broken_copy(tmp_path):
    claude = Claude(tmp_path)
    (tmp_path / "fake-claude-behavior.json").write_text(json.dumps({"junk_bytes": True, "reject_url": "/refused"}))
    assert claude("mcp", "list").stdout.startswith(b"\x81\x8d")
    refused = claude("mcp", "add", "--transport", "http", "n", "http://h/refused", "--header", "Authorization: Bearer")
    assert refused.returncode == 1 and b"refused" in refused.stderr
    assert claude("--version", broken=True).returncode == 1


def test_the_port_range_is_a_block_no_other_stage_draws_from():
    # The runner tests (app/scout) draw from 20000 to 39999, the stack-setup tests from 41000 up; the rehearsal's ports
    # once sat inside the first, and a runner test took one the stand-in app was about to bind.
    low, high = rehearse.PORT_RANGE
    assert low >= 40000 and high + rehearse.ENGINE_OFFSET < 41000


def test_a_port_pair_claimed_is_never_picked_again_until_it_is_released(monkeypatch):
    first = rehearse.free_ports()
    try:
        monkeypatch.setattr(rehearse.random, "randint", lambda low, high: first)
        with pytest.raises(RuntimeError):  # every pick lands on the claimed pair, though nothing is bound to it yet
            rehearse.free_ports()
        rehearse.release_ports(first)
        assert rehearse.free_ports() == first
    finally:
        rehearse.release_ports(first)


def test_a_port_pair_claimed_by_another_process_is_not_picked(monkeypatch):
    # Over a second: it starts a Python, the other process (a second `dev.py rehearse`) the claim has to hold against.
    program = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('r', {str(LOCAL / 'rehearse.py')!r})\n"
        "r = importlib.util.module_from_spec(spec); sys.modules['r'] = r; spec.loader.exec_module(r)\n"
        "print(r.free_ports(), flush=True); sys.stdin.readline()\n")
    holder = subprocess.Popen(
        [sys.executable, "-c", program],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        taken = int(holder.stdout.readline())
        monkeypatch.setattr(rehearse.random, "randint", lambda low, high: taken)
        with pytest.raises(RuntimeError):
            rehearse.free_ports()
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=30)
    monkeypatch.setattr(rehearse.random, "randint", lambda low, high: taken)
    try:
        assert rehearse.free_ports() == taken  # the claim ended with the process that held it
    finally:
        rehearse.release_ports(taken)


class FakePc:
    def __init__(self):
        self.variable = "C:/owner/data"
        self.tasks = {"resumebot": None, "resumebot-start": "<task/>"}
        self.held = {"resumebot.lnk": b"link"}

    def get_variable(self, name):
        return self.variable

    def set_variable(self, name, value):
        self.variable = value

    def get_task(self, name):
        return self.tasks.get(name)

    def set_task(self, name, xml):
        self.tasks[name] = xml

    def task_names(self):
        return [name for name, xml in self.tasks.items() if xml is not None]

    def shortcuts(self):
        return dict(self.held)

    def set_shortcuts(self, held):
        self.held = dict(held)


def test_a_real_pc_rehearsal_that_fails_puts_the_variable_the_tasks_and_the_shortcuts_back():
    pc = FakePc()
    with pytest.raises(RuntimeError):
        with rehearse.keep_pc_as_found(pc):
            pc.variable = "C:/throwaway"
            pc.tasks["resumebot"] = "<new/>"
            pc.tasks["resumebot-start"] = None
            pc.held = {"resumebot-x.lnk": b"other"}
            raise RuntimeError("the install broke")
    assert pc.variable == "C:/owner/data"
    assert pc.tasks == {"resumebot": None, "resumebot-start": "<task/>"}
    assert pc.held == {"resumebot.lnk": b"link"}


def test_a_real_pc_rehearsal_removes_a_hashed_start_task_it_made_and_restores_one_it_removed():
    pc = FakePc()
    pc.tasks["resumebot-start-aaaa1111"] = "<owner/>"
    with rehearse.keep_pc_as_found(pc):
        pc.tasks["resumebot-start-bbbb2222"] = "<made/>"
        del pc.tasks["resumebot-start-aaaa1111"]
    assert pc.task_names() == ["resumebot-start", "resumebot-start-aaaa1111"]
    assert pc.tasks["resumebot-start-aaaa1111"] == "<owner/>"


def _fake_powershell(monkeypatch, scripts, code=0, out=""):
    def run(command, **kwargs):
        scripts.append(command[-1])
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="boom")

    monkeypatch.setattr(rehearse.subprocess, "run", run)


def test_the_restored_variable_keeps_its_backslashes_and_doubles_only_the_quote(monkeypatch):
    scripts: list[str] = []
    _fake_powershell(monkeypatch, scripts)
    rehearse.RealPc().set_variable("RESUMEBOT_DATA_DIR", r"D:\Data\x's\data")
    assert r"'D:\Data\x''s\data'" in scripts[0]


def test_a_failed_powershell_call_raises_instead_of_leaving_the_pc_changed(monkeypatch):
    _fake_powershell(monkeypatch, [], code=1)
    with pytest.raises(RuntimeError):
        rehearse.RealPc().set_task("resumebot", None)


def test_an_empty_desktop_lookup_raises_so_no_shortcut_is_looked_for_in_the_current_folder(monkeypatch):
    _fake_powershell(monkeypatch, [], out="")
    with pytest.raises(RuntimeError):
        rehearse.RealPc().desktop()


def _real_pc_run(monkeypatch, tmp_path, *command):
    calls = []

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(rehearse.subprocess, "run", run)
    monkeypatch.setattr(rehearse, "RealPc", FakePc)
    return calls, rehearse.main(["real-pc", *command])


def test_real_pc_starts_its_command_with_the_rehearsal_guard_in_the_environment(monkeypatch, tmp_path):
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "data"))
    assert code == 0
    assert calls[0][1]["env"]["RESUMEBOT_REHEARSAL"] == "1"


def test_real_pc_refuses_a_data_folder_whose_token_file_is_not_token_shaped(monkeypatch, tmp_path, capsys):
    secrets = tmp_path / "data" / "secrets"
    secrets.mkdir(parents=True)
    (secrets / "claude-oauth-token").write_text("dummy", encoding="utf-8")
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "data"))
    assert code != 0 and calls == []
    assert "token-shaped" in capsys.readouterr().err


def test_real_pc_accepts_a_data_folder_with_no_token_file_or_a_token_shaped_one(monkeypatch, tmp_path):
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "none"))
    assert code == 0 and len(calls) == 1
    rehearse.seed_token_shaped(tmp_path / "seeded")
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", f"--data={tmp_path / 'seeded'}")
    assert code == 0 and len(calls) == 1


def test_a_seeded_token_is_token_shaped_and_not_a_real_value(tmp_path):
    from app import setup_cli

    rehearse.seed_token_shaped(tmp_path)
    install = setup_cli.Install(tmp_path)
    assert setup_cli.token_is_stored(install)
    assert install.agent_token_path.read_text(encoding="utf-8") == "sk-ant-" + "x" * 48


def _no_setup_cli(monkeypatch):
    def refuse():
        raise AssertionError("the real-pc path must not import app.setup_cli (it needs httpx)")

    monkeypatch.setattr(rehearse, "setup_cli", refuse)


def test_real_pc_runs_without_importing_setup_cli(monkeypatch, tmp_path, capsys):
    _no_setup_cli(monkeypatch)
    secrets = tmp_path / "bad" / "secrets"
    secrets.mkdir(parents=True)
    (secrets / "claude-oauth-token").write_text("dummy", encoding="utf-8")
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "bad"))
    assert code != 0 and calls == []
    rehearse.seed_token_shaped(tmp_path / "seeded")
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "seeded"))
    assert code == 0 and len(calls) == 1
    calls, code = _real_pc_run(monkeypatch, tmp_path, "install-it", "--data", str(tmp_path / "none"))
    assert code == 0 and len(calls) == 1


@pytest.mark.parametrize("raw", [
    b"", b"dummy", ("sk-ant-" + "x" * 48).encode(), ("sk-ant-" + "x" * 10).encode(),
    ("sk-ant-xx sk-ant-" + "x" * 40).encode(), ("sk-ant-" + "x" * 20 + " " + "y" * 30).encode(),
    b"\xef\xbb\xbf" + ("sk-ant-" + "x" * 48).encode(), b"\xef\xbb\xbf  \n", ("  sk-ant-" + "x" * 48 + "\n").encode(),
    b"\xff\xfe\x00",
])
def test_the_stdlib_token_check_agrees_with_setup_cli(tmp_path, raw):
    from app import setup_cli

    target = tmp_path / "secrets" / "claude-oauth-token"
    target.parent.mkdir()
    target.write_bytes(raw)
    stored = setup_cli.token_is_stored(setup_cli.Install(tmp_path))
    try:
        empty = not raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        empty = True
    unsafe = rehearse.unsafe_token_seed(["x", "--data", str(tmp_path)])
    assert (unsafe is None) == (stored or empty)


def test_a_missing_token_file_is_not_unsafe(tmp_path):
    assert rehearse.unsafe_token_seed(["x", "--data", str(tmp_path)]) is None


def test_the_settings_seed_names_the_owner_and_zone_init_gives_and_never_overwrites(tmp_path):
    from app import setup_cli

    path = rehearse.seed_settings_file(tmp_path)
    install = setup_cli.Install(tmp_path)
    assert path == tmp_path / ".env"
    assert install.env["JOBSEARCH_OWNER"] == rehearse.OWNER_NAME
    assert install.env["JOBSEARCH_TIMEZONE"] == rehearse.ZONE
    assert install.env_problem is None
    path.write_text("JOBSEARCH_OWNER=Someone\n", encoding="utf-8")
    rehearse.seed_settings_file(tmp_path)
    assert path.read_text(encoding="utf-8") == "JOBSEARCH_OWNER=Someone\n"


def test_a_real_pc_rehearsal_fails_when_the_install_registered_a_watch_task_and_still_removes_it():
    pc = FakePc()
    with pytest.raises(RuntimeError, match="watch task"):
        with rehearse.keep_pc_as_found(pc):
            pc.tasks["resumebot-start-watch"] = "<made/>"
    assert "resumebot-start-watch" not in pc.task_names()
