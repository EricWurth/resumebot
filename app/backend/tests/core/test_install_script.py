"""The install script (app/scripts/local/install.py): its steps, in order, each looking before it acts. Everything it
touches on the machine (git, the app's commands, the clock, the health check, the process table) is a fake here; the
folders are made up under tmp_path. Nothing starts a program, a server or a window."""

import datetime as dt
import gzip
import hashlib
import importlib.util
import json
import re
import sqlite3
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "local" / "install.py"
spec = importlib.util.spec_from_file_location("install_script", SCRIPT)
inst = importlib.util.module_from_spec(spec)
sys.modules["install_script"] = inst
spec.loader.exec_module(inst)

#: Token-shaped text a child prints; none of it may reach the screen, the log or the status file.
SECRET = "sk-ant-oat01-" + "A1b2C3d4" * 6
LONG_RUN = "Z9y8X7w6" * 7


class FakeHost(inst.Host):
    """git, uv, node, the venv's Python, stack.py and the resumebot program, as one table of canned answers."""

    def __init__(self, code: Path, data: Path) -> None:
        super().__init__()
        self.code, self.data = code, data
        self.tags = ["app-v2.5.5"]
        self.calls: list[list[str]] = []
        self.sleeps: list[float] = []
        self.missing: set[str] = set()
        self.fail: dict[str, int] = {}
        self.app_up = False
        self.stop_works = True
        self.version = ""
        self.live_pids: set[int] = set()
        self.script_text = SCRIPT.read_bytes().decode("utf-8")
        self.registered = False
        self.child_rc = 0
        self.unfinished = False  #: `status` says an init was cut short
        self.broken_env = False  #: the venv has a python.exe that does not run (no pip)
        self.free = {"code": 50 << 30, "data": 50 << 30}  #: free bytes beside the code folder and the data folder
        self.stack_output = ""  #: what a failing stack command prints
        self.taken_ports: set[int] = set()  #: ports another program holds
        self.app_ports: set[int] = set()  #: ports the installed app holds until it is stopped
        self.clone_output = ""  #: what a failing clone prints
        self.skew = 0  #: seconds added to the wall clock, so two backups never share a stamp
        self.elapsed = 0.0  #: the steady clock, moved only by `spent` and by sleeping
        self.spent: dict[str, float] = {}  #: seconds a stack or app command word takes
        self.hold: threading.Event | None = None  #: setup waits on it (a long step)
        self.node = inst.Result(0, "v22.12.0\n")  #: what `node --version` answers
        self.uv_python = True  #: uv already holds its Python 3.12
        self.awake = False  #: the install asked that the PC not sleep
        self.signin_out: str | None = None  #: what a sign-in that ends without a token prints (it fails)
        self.doctor_lines: list[str] = []  #: more lines the doctor prints, and then it fails
        self.web: dict[str, bytes] = {}  #: what each address serves; any other address fails
        self.web_down = 0  #: the next downloads that fail whatever the address
        self.fetched: list[str] = []  #: every address asked for
        self.winget_fixes: set[str] = set()  #: programs a winget call makes appear

    # the machine
    def which(self, name):
        if name not in self.missing:
            return f"C:/fake/{name}"
        folder = Path(inst.tool_folder(name)) if name in ("uv", "node") else None
        return str(folder / f"{name}.exe") if folder and (folder / f"{name}.exe").exists() else None

    def download(self, url, dest):
        self.fetched.append(url)
        if self.web_down > 0:
            self.web_down -= 1
            raise OSError("network is down")
        if url not in self.web:
            raise OSError(f"404 {url}")
        dest.write_bytes(self.web[url])

    def registry_path(self):
        return []

    def registry_user_variable(self, name):
        return None

    def pid_alive(self, pid):
        return pid in self.live_pids

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.elapsed += seconds

    def clock(self):
        return self.elapsed

    def free_bytes(self, folder):
        return self.free["code" if Path(folder) == self.code.parent else "data"]

    def port_free(self, port):
        return port not in self.taken_ports and port not in self.app_ports

    def now(self):
        return super().now() + dt.timedelta(seconds=self.skew)

    def health(self, url):
        return {"status": "ok", "version": self.version} if self.app_up else None

    def keep_awake(self):
        self.awake = True

    # programs
    def run(self, argv, cwd=None, timeout=600):
        argv = [str(part) for part in argv]
        self.calls.append(argv)
        name = Path(argv[0]).name.lower()
        if name == "git":
            return self.git(argv)
        if name == "node":
            return self.node
        if name == "winget":
            self.missing -= {program for program, wid in inst.WINGET_IDS.items() if wid in argv} & self.winget_fixes
            return inst.Result(0, "installed\n")
        if name == "uv":
            if argv[1:3] == ["python", "find"] and not self.uv_python:
                return inst.Result(2, "no managed Python 3.12\n")
            self.uv_python = self.uv_python or argv[1:3] == ["python", "install"]
            return inst.Result(0, "C:/py/python.exe\n")
        if len(argv) > 1 and argv[1].endswith("install.py"):
            return inst.Result(self.child_rc, "the newer script ran\n")
        if len(argv) > 1 and argv[1].endswith("stack.py"):
            return self.stack(argv)
        if len(argv) > 1 and argv[1] == "-c":
            return inst.Result(1, "No module named 'pip'\n") if self.broken_env else inst.Result(0, "3.51.3\n")
        if name.startswith("resumebot"):
            return self.app(argv)
        raise AssertionError(f"an unfaked program was run: {argv}")

    def git(self, argv):
        if "ls-remote" in argv:
            return inst.Result(0, "".join(f"abc123\trefs/tags/{tag}\n" for tag in self.tags))
        if "clone" in argv and self.clone_output:
            return inst.Result(128, self.clone_output)
        if "clone" in argv:
            tag, target = argv[argv.index("--branch") + 1], Path(argv[-1])
            files = (("app/scripts/local/stack.py", "# stack"), ("app/scripts/local/install.py", self.script_text),
                     ("app/backend/requirements.lock", "locked " + tag),
                     ("app/frontend/package-lock.json", "{}"), (".git/HEAD", "ref"))
            for part, text in files:
                (target / part).parent.mkdir(parents=True, exist_ok=True)
                (target / part).write_bytes(text.encode("utf-8"))
            (target / ".fake-tag").write_text(tag, encoding="utf-8")
            return inst.Result(0, "")
        if "describe" in argv:
            folder = Path(argv[argv.index("-C") + 1])
            try:
                return inst.Result(0, (folder / ".fake-tag").read_text(encoding="utf-8") + "\n")
            except OSError:
                return inst.Result(128, "fatal: no tag")
        raise AssertionError(argv)

    def stack(self, argv):
        word = argv[-1] if argv[-1] != "--no-page" else argv[-2]
        self.elapsed += self.spent.get(word, 0)
        if word == "setup" and self.hold is not None:
            assert self.hold.wait(10), "no progress line came while the step was running"
        if self.fail.get(word):
            return inst.Result(self.fail[word], self.stack_output or f"{word} broke: {SECRET}\n")
        if word == "setup":
            self.broken_env = False
            for path in (inst.venv_python(self.code), inst.resumebot_program(self.code)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fake", encoding="utf-8")
        elif word == "stop" and self.stop_works:
            self.app_up = False
            self.app_ports = set()
        return inst.Result(0, "")

    def app(self, argv):
        word = argv[1]
        self.elapsed += self.spent.get(word, 0)
        if self.fail.get(word):
            return inst.Result(self.fail[word], f"{word} broke\nAuthorization: Bearer {SECRET}\n{LONG_RUN * 2}\n")
        if word == "status":
            env = self.data / ".env"
            ready = env.exists() and "JOBSEARCH_OWNER" in env.read_text(encoding="utf-8")
            if ready and self.unfinished:
                return inst.Result(0, "install: started here but not finished: missing the secret owner-token\n")
            return inst.Result(0, "install: set up\n" if ready else "install: not set up\n")
        if word == "init":
            self.unfinished = False
            (self.data / ".env").write_text(f"JOBSEARCH_OWNER={argv[argv.index('--owner') + 1]}\n", encoding="utf-8")
        elif word == "start":
            self.app_up = True
            self.version = ".".join(re.findall(r"\d+", (self.code / ".fake-tag").read_text(encoding="utf-8")))
        elif word == "signin":
            if self.signin_out is not None:
                return inst.Result(1, self.signin_out)
            token = self.data / "secrets" / "claude-oauth-token"
            token.parent.mkdir(parents=True, exist_ok=True)
            token.write_text("stored", encoding="utf-8")
            return inst.Result(0, "signed in\n")
        elif word == "connect":
            said = "already registered\n" if self.registered else "registered\n"
            self.registered = True
            return inst.Result(0, said)
        elif word == "shortcut":
            marker = self.data.parent / "shortcut-made"
            said = "shortcut already on your desktop\n" if marker.exists() else "shortcut is on your desktop\n"
            marker.write_text("x", encoding="utf-8")
            return inst.Result(0, said)
        elif word == "doctor":
            lines = list(self.doctor_lines)
            if not (self.data / "secrets" / "claude-oauth-token").exists():
                lines.insert(0, "MISSING  agents sign in: no token stored: run `resumebot signin`")
            return inst.Result(1 if lines else 0, "\n".join(lines or ["ok       everything"]) + "\n")
        return inst.Result(0, "")


@pytest.fixture
def world(tmp_path):
    code, data = tmp_path / "Programs" / "resumebot", tmp_path / "local" / "resumebot"
    data.mkdir(parents=True)
    return code, data, FakeHost(code, data), tmp_path


def run(world, *extra):
    code, data, host, tmp = world
    lines: list[str] = []
    args = ["--data", str(data), "--code", str(code), "--repo", "fake://repo", "--bootstrap", str(tmp / "boot"),
            "--owner", "Test Person", *extra]
    return inst.main(args, host=host, out=lines.append), lines


def snapshot(*folders: Path, skip: tuple[str, ...] = ()) -> dict[str, str]:
    seen = {}
    for folder in folders:
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder.parent).as_posix()
            if path.is_file() and not any(relative.startswith(f"{folder.name}/{part}/") for part in skip):
                seen[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return seen


def step_order(lines):
    found = []
    for line in lines:
        match = re.match(r"\[(\w+)\]", line)
        if match and match.group(1) in inst.STEPS and match.group(1) not in found:
            found.append(match.group(1))
    return found


def test_a_fresh_install_runs_the_steps_in_order(world):
    code, data, host, _ = world
    rc, lines = run(world)
    assert rc == 0
    assert step_order(lines) == list(inst.STEPS)
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert not code.with_name("resumebot-new").exists()
    assert json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))["state"] == "done"


def test_a_second_run_says_already_and_changes_no_file_in_the_code_or_data_folders(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    before = snapshot(code, data, skip=("install", "run"))
    host.calls.clear()
    rc, lines = run(world)
    assert rc == 0
    text = "\n".join(lines)
    for step in ("fetch", "stop", "backup", "replace", "setup", "init", "start", "signin", "connect", "shortcut"):
        assert re.search(rf"\[{step}\] .*already", text), step
    assert snapshot(code, data, skip=("install", "run")) == before
    assert not [call for call in host.calls if "clone" in call], "the tag is current: nothing is downloaded"
    assert not [call for call in host.calls if call[-1] in ("stop", "setup")], "nothing is stopped or rebuilt"


def test_an_update_stops_backs_up_swaps_and_keeps_the_old_code(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    with sqlite3.connect(data / "resumebot.db") as db:
        db.execute("create table t (a)")
        db.execute("insert into t values (1)")
    db.close()
    for folder in ("logs", "claude", "work", "browser-profile"):
        (data / folder).mkdir()
        (data / folder / "big.bin").write_text("skip me", encoding="utf-8")
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    owned = snapshot(data, skip=("install", "run", "backups"))
    rc, lines = run(world)
    assert rc == 0, chr(10).join(lines)
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0"
    assert list(code.parent.glob("resumebot-old-*")), "the old code is kept"
    backup = next((data / "backups").iterdir())
    assert (backup / ".env").exists() and (backup / "secrets" / "claude-oauth-token").exists()
    assert not any((backup / folder).exists() for folder in ("logs", "claude", "work", "browser-profile"))
    assert not (backup / "resumebot.db").exists(), "the database copy is compressed, not left plain"
    plain = data.parent / "unpacked.db"
    with gzip.open(backup / "resumebot.db.gz", "rb") as packed:
        plain.write_bytes(packed.read())
    with sqlite3.connect(plain) as copy:
        assert copy.execute("pragma quick_check").fetchone() == ("ok",)
        assert copy.execute("select a from t").fetchone() == (1,)
    assert snapshot(data, skip=("install", "run", "backups")) == owned, "the data folder is only added to"
    assert step_order(lines).index("stop") < step_order(lines).index("backup") < step_order(lines).index("replace")


def test_the_backup_refuses_while_the_app_still_answers(world, monkeypatch):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.stop_works = False
    monkeypatch.setattr(inst, "STOP_POLLS", 2)
    before = snapshot(code, data, skip=("install", "run"))
    rc, lines = run(world)
    assert rc == inst.NO_BACKUP == 4
    assert snapshot(code, data, skip=("install", "run")) == before
    assert not list(code.parent.glob("resumebot-old-*")) and not (data / "backups").exists()
    assert any(line.startswith("backup: ") and "still answers" in line for line in lines)


def test_an_interrupted_replace_is_finished_when_the_new_code_is_ready(world):
    code, data, host, _ = world
    old = code.with_name("resumebot-old-1")
    old.mkdir(parents=True)
    (old / ".fake-tag").write_text("app-v2.5.5", encoding="utf-8")
    new = code.with_name("resumebot-new")
    (new / "app/scripts/local").mkdir(parents=True)
    (new / ".install-ready").write_text("app-v2.6.0", encoding="utf-8")
    (new / ".fake-tag").write_text("app-v2.6.0", encoding="utf-8")
    (new / ".git").mkdir()
    host.tags = ["app-v2.6.0"]
    args = inst.parser().parse_args(["--data", str(data), "--code", str(code)])
    install = inst.Install(args, host, lambda text: None)
    install.recover()
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0" and not new.exists()
    assert not (code / ".install-ready").exists()  # the swap's marker does not stay in the finished code folder


def test_an_interrupted_replace_is_undone_when_the_new_code_is_not_ready(world):
    code, data, host, _ = world
    old = code.with_name("resumebot-old-1")
    old.mkdir(parents=True)
    (old / ".fake-tag").write_text("app-v2.5.5", encoding="utf-8")
    code.with_name("resumebot-new").mkdir()
    args = inst.parser().parse_args(["--data", str(data), "--code", str(code)])
    install = inst.Install(args, host, lambda text: None)
    install.recover()
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"


def test_a_half_made_new_folder_is_cleared_before_the_next_download(world):
    code, data, host, _ = world
    new = code.with_name("resumebot-new")
    (new / "junk").mkdir(parents=True)
    (new / "junk" / "half.txt").write_text("half", encoding="utf-8")
    assert run(world)[0] == 0
    assert not (code / "junk").exists()


def test_a_second_run_is_refused_while_the_first_is_alive_and_a_stale_lock_is_taken(world):
    code, data, host, _ = world
    (data / "run").mkdir()
    (data / "run" / "install.lock").write_text("4242", encoding="utf-8")
    host.live_pids = {4242}
    rc, lines = run(world)
    assert rc == inst.BUSY == 10
    assert "already running (pid 4242)" in "\n".join(lines)
    host.live_pids = set()
    host.missing = {"git"}  # stops at the prelude, which comes after the lock
    assert run(world)[0] == inst.PREREQUISITE
    assert not (data / "run" / "install.lock").exists(), "the lock is let go"


def test_the_data_folder_can_never_be_removed_or_overlap_the_code_folder(world, tmp_path):
    code, data, host, _ = world
    with pytest.raises(inst.Fail):
        inst.safe_remove(data, code, data)
    with pytest.raises(inst.Fail):
        inst.safe_remove(tmp_path, code, data)  # a folder holding the data folder
    with pytest.raises(inst.Fail):
        inst.safe_remove(code, code, data)  # only <code>-new is ever cleared
    inside_data = data / "app"
    assert run((inside_data, data, host, tmp_path))[0] == inst.USAGE
    assert run((tmp_path, data, host, tmp_path))[0] == inst.USAGE  # data lies inside the code folder
    assert run((data, data, host, tmp_path))[0] == inst.USAGE
    assert data.exists()


@pytest.mark.parametrize(("step", "fail", "code"), [
    ("prelude", "missing", 3), ("setup", "setup", 5), ("init", "init", 5), ("start", "start", 6), ("smoke", "smoke", 6),
    ("signin", "signin", 7), ("doctor", "doctor", 9)])
def test_each_failure_has_its_exit_code_and_one_sentence(world, step, fail, code, monkeypatch):
    monkeypatch.setattr(inst, "SMOKE_TRIES", 2)
    _, _, host, _ = world
    if fail == "missing":
        host.missing = {"uv"}
    else:
        host.fail[fail] = 1
    rc, lines = run(world)
    assert rc == code
    sentence = next(line for line in lines if line.startswith(f"{step}: "))
    assert sentence.count(": ") >= 2, "<step>: <what failed>: <what to do>"
    assert step_order(lines)[-1] == step or step == "prelude"


def test_a_missing_owner_name_is_a_usage_error_only_when_the_settings_are_missing(world):
    code, data, host, tmp = world
    args = ["--data", str(data), "--code", str(code), "--repo", "x", "--bootstrap", str(tmp / "b")]
    assert inst.main(args, host=host, out=lambda text: None) == inst.USAGE
    assert inst.main([*args, "--owner", "A B"], host=host, out=lambda text: None) == 0
    assert inst.main(args, host=host, out=lambda text: None) == 0  # complete: no owner needed


def test_an_init_that_a_stop_cut_short_is_finished_not_taken_for_complete(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.unfinished = True  # status now names a missing piece, though the settings file has its owner
    rc, lines = run(world)
    assert rc == 0 and not host.unfinished
    assert any(line.startswith("[init] wrote") for line in lines)


def test_sign_in_waits_for_the_user_in_the_status_file_with_one_sentence(world):
    code, data, host, _ = world
    seen = []
    original = host.app

    def watching(argv):
        if argv[1] == "signin":
            seen.append(json.loads((data / "install" / "install.json").read_text(encoding="utf-8")))
        return original(argv)

    host.app = watching
    rc, lines = run(world)
    assert rc == 0
    assert seen[0]["state"] == "waiting-for-user"
    assert seen[0]["action"] == "approve the sign-in in the browser tab that opened"
    assert sum("waiting for you" in line for line in lines) == 1
    assert "action" not in json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))


def test_a_newer_copy_of_the_script_takes_over(world):
    code, data, host, tmp = world
    host.script_text = "# a newer install script\n"
    host.child_rc = 0
    rc, lines = run(world)
    assert rc == 0
    child = next(call for call in host.calls if len(call) > 1 and call[1].endswith("install.py"))
    assert "--no-reexec" in child and Path(child[1]).parent == tmp / "boot"
    assert Path(child[1]).read_text(encoding="utf-8") == "# a newer install script\n"
    assert not [call for call in host.calls if call[-1] == "setup"], "the older script does nothing more"
    assert not (data / "run" / "install.lock").exists(), "the lock is let go for the newer copy"
    host.child_rc = 6
    shutil_rc, _ = run(world)
    assert shutil_rc == 6, "the newer copy's exit code is ours"


def test_nothing_printed_or_logged_holds_a_token(world):
    code, data, host, _ = world
    host.fail["connect"] = 1
    rc, lines = run(world)
    assert rc == 0, "a door that would not register is a note, not a failed install"
    everything = "\n".join(lines) + "".join(
        path.read_text(encoding="utf-8", errors="replace") for path in (data / "install").iterdir() if path.is_file())
    assert "Bearer" not in everything.replace("Bearer [token]", "")
    for text in (SECRET, LONG_RUN * 2, "A1b2C3d4" * 6):
        assert text not in everything
    host.fail = {"setup": 1}
    host.fail["setup"] = 1
    rc, lines = run((code.with_name("other"), data.with_name("data2"), host, data.parent))
    assert SECRET not in "\n".join(lines)
    assert inst.redact(f"x Bearer {SECRET} y") == "x Bearer [token] y"


def test_an_unmapped_exception_ends_in_the_steps_exit_code_and_one_sentence(world, monkeypatch):
    code, data, host, _ = world

    def boom(self):
        raise RuntimeError(f"surprise {SECRET}")

    monkeypatch.setattr(inst.Install, "signin", boom)
    rc, lines = run(world)
    assert rc == inst.SIGNIN_FAILED == 7
    assert any(re.match(r"signin: .+: .+", line) and "RuntimeError" in line for line in lines)
    log = (data / "install" / "install.log").read_text(encoding="utf-8")
    assert "Traceback" in log and "surprise" in log
    assert SECRET not in log and SECRET not in "\n".join(lines)
    assert json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))["state"] == "failed"


def test_an_unmapped_exception_still_ends_in_the_exit_code_when_the_log_and_the_screen_fail_too(world, monkeypatch):
    code, data, host, tmp = world
    gone = []

    def broken(*_a, **_k):
        raise RuntimeError("the data folder is gone")

    def boom(self):
        monkeypatch.setattr(inst.Journal, "log", broken)  # the data folder fails at the moment of the failure
        gone.append(True)
        raise RuntimeError("surprise")

    def out(line):
        if gone:
            broken()

    monkeypatch.setattr(inst.Install, "signin", boom)
    args = ["--data", str(data), "--code", str(code), "--repo", "fake://repo", "--bootstrap", str(tmp / "boot"),
            "--owner", "Test Person"]
    assert inst.main(args, host=host, out=out) == inst.SIGNIN_FAILED == 7


def test_an_unmapped_exception_in_a_setup_step_is_exit_5(world, monkeypatch):
    monkeypatch.setattr(inst.Install, "replace", lambda self: 1 / 0)
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED == 5
    assert any(line.startswith("replace: ") for line in lines)


def test_the_new_folder_is_cleared_whole_read_only_files_and_a_link_included_and_the_data_stays(world):
    code, data, _host, _tmp = world
    new = code.with_name(code.name + "-new")
    held = new / ".git" / "objects" / "ab" / "cdef"
    held.parent.mkdir(parents=True)
    held.write_text("x", encoding="utf-8")
    held.chmod(0o444)  # git writes its objects read-only; Windows will not delete such a file as it is
    (new / "app" / "frontend" / "node_modules").mkdir(parents=True)
    (new / "app" / "frontend" / "node_modules" / "left.js").write_text("x", encoding="utf-8")
    link = new / "app" / "node_modules"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(new / "app" / "frontend" / "node_modules"), str(link))
    else:
        link.symlink_to(new / "app" / "frontend" / "node_modules", target_is_directory=True)
    (data / "resumebot.db").write_bytes(b"the user's work")
    inst.safe_remove(new, code, data)
    assert not new.exists()
    assert (data / "resumebot.db").read_bytes() == b"the user's work"


def test_a_half_made_environment_is_rebuilt_by_uvs_python_not_by_the_python_inside_it(world):
    """On Windows a python.exe cannot delete the venv it runs from (found by the real rehearsal, plan scenario 13)."""
    code, data, host, _tmp = world
    assert run(world)[0] == 0
    host.broken_env = True
    host.calls.clear()
    rc, lines = run(world)
    assert rc == 0
    (setup,) = [call for call in host.calls if call[-1] == "setup"]
    assert Path(setup[0]) == Path("C:/py/python.exe")
    assert Path(setup[0]) != inst.venv_python(code)
    assert any(line.startswith("[setup] set up") for line in lines)


def test_a_backup_that_fails_part_way_leaves_no_folder_that_looks_complete(world, monkeypatch):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    (data / "resumebot.db").write_bytes(b"")
    real = inst.shutil.copytree

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(inst.shutil, "copytree", broken)
    rc, lines = run(world)
    monkeypatch.setattr(inst.shutil, "copytree", real)
    assert rc == inst.NO_BACKUP == 4
    assert not list((data / "backups").glob("install-*")), "no partial backup is left behind"
    assert not list(code.parent.glob("resumebot-old-*")), "nothing was replaced"


def test_a_good_backup_is_renamed_from_its_temporary_name(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    assert run(world)[0] == 0
    names = [folder.name for folder in (data / "backups").iterdir()]
    assert len(names) == 1 and not names[0].endswith(".partial")


def test_the_data_folder_is_the_variable_then_a_registered_door_then_the_default(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.delenv(inst.DATA_VARIABLE, raising=False)
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {
        "other": {"args": ["--data", str(tmp_path / "wrong")]},
        "resumebot-owner": {"args": ["x", "--data", str(tmp_path / "doored")]}}}), encoding="utf-8")

    class Plain(inst.Host):
        def registry_user_variable(self, name):
            return None

    def data_for(*extra):
        args = inst.parser().parse_args([*extra])
        return inst.Install(args, Plain(), lambda text: None).data

    assert data_for() == tmp_path / "doored"
    monkeypatch.setenv(inst.DATA_VARIABLE, str(tmp_path / "variable"))
    assert data_for() == tmp_path / "variable"
    monkeypatch.delenv(inst.DATA_VARIABLE)
    (home / ".claude.json").unlink()
    assert data_for() == inst.default_data_folder()


def test_an_environment_made_through_a_link_is_not_current_and_a_real_one_is(tmp_path, monkeypatch):
    """uv's managed Python sits behind a junction on Windows and every access through it leaks kernel memory (the
    2026-11-25 finding): such an environment is made again from the real folder."""
    cfg = inst.venv_python(tmp_path).parent.parent / "pyvenv.cfg"
    assert inst.venv_home_is_real(tmp_path)  # no environment: nothing to rebuild
    cfg.parent.mkdir(parents=True)
    cfg.write_text("home = /uv/cpython-3.12\nversion = 3.12.16\n", encoding="utf-8")
    behind_a_link = {"/uv/cpython-3.12": "/uv/cpython-3.12.16"}
    monkeypatch.setattr(inst.os.path, "realpath", lambda p: behind_a_link.get(str(p), str(p)))
    assert not inst.venv_home_is_real(tmp_path)
    monkeypatch.setattr(inst.os.path, "realpath", lambda p: str(p))  # no link anywhere: macOS, a real folder
    assert inst.venv_home_is_real(tmp_path)


def test_a_replacing_install_makes_no_backup_anywhere_but_under_the_data_folders_backups(world):
    code, data, host, tmp = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    before = {p for p in tmp.rglob("*")}
    assert run(world)[0] == 0
    added = [p for p in tmp.rglob("*") if p not in before]
    allowed = (data / "backups", data / "install", data / "run", code)
    strays = [p.relative_to(tmp).as_posix() for p in added
              if not any(p == place or place in p.parents for place in allowed)
              and not (p.parent == code.parent and p.name.startswith("resumebot-old-"))
              and not any(q.parent == code.parent and q.name.startswith("resumebot-old-") for q in p.parents)]
    assert strays == []
    assert any((data / "backups") in p.parents for p in added), "the one backup is made under the data folder"


def _older_install_backup(data: Path, stamp: str = "20200101-000000") -> Path:
    older = data / "backups" / f"install-{stamp}"
    older.mkdir(parents=True)
    (older / "resumebot.db.gz").write_bytes(gzip.compress(b"x" * 10))
    return older


def test_only_the_newest_installer_backup_is_kept_and_other_files_are_left_alone(world):
    """docs/PRD.md path 55 (2.58.1): the installer's backup follows the backup rule: one newest kept."""
    code, data, host, _ = world
    assert run(world)[0] == 0
    with sqlite3.connect(data / "resumebot.db") as db:
        db.execute("create table t (a)")
    db.close()
    older = _older_install_backup(data)
    nightly = data / "backups" / "resumebot-20200101-000000Z.sqlite3.gz"
    nightly.write_bytes(b"nightly")
    stranger = data / "backups" / "notes.txt"
    stranger.write_text("not ours", encoding="utf-8")
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    assert run(world)[0] == 0
    kept = sorted(p.name for p in (data / "backups").glob("install-*"))
    assert len(kept) == 1 and kept[0] != older.name
    assert nightly.exists() and stranger.exists()


def test_an_installer_backup_that_fails_deletes_no_older_one(world, monkeypatch):
    code, data, host, _ = world
    assert run(world)[0] == 0
    older = _older_install_backup(data)
    (data / "resumebot.db").write_bytes(b"")
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    monkeypatch.setattr(inst.shutil, "copytree", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert run(world)[0] == inst.NO_BACKUP
    assert older.exists(), "the only backup there is stays when the new one fails"


def test_an_older_plain_installer_backup_is_pruned_when_the_new_one_is_compressed(tmp_path):
    """docs/PRD.md path 55 (2.58.1): installer backups made before 2.58.1 hold a plain database; a gzipped new
    copy is far smaller on disk, yet it is the same database, so the older folder goes (like with like)."""
    backups = tmp_path / "backups"
    old = backups / "install-20200101-000000"
    old.mkdir(parents=True)
    (old / "resumebot.db").write_bytes(bytes(range(256)) * 2000)
    new = backups / "install-20210101-000000"
    new.mkdir()
    with gzip.open(new / "resumebot.db.gz", "wb") as packed:
        packed.write(bytes(range(256)) * 2000)
    assert (new / "resumebot.db.gz").stat().st_size * 2 < (old / "resumebot.db").stat().st_size
    assert inst.prune_install_backups(new) == [old.name]
    assert not old.exists()


def test_the_settings_file_reads_a_bom_and_a_comment_after_a_value_as_the_launcher_does(tmp_path):
    (tmp_path / ".env").write_bytes(
        "\ufeffA=1\nB=\"v\" # c\nC=v # c\nexport D='x y' #z\nE=\"a # b\"\nF=\"a # b\" # c\n".encode("utf-8"))
    assert inst.read_env(tmp_path / ".env") == {
        "A": "1", "B": "v", "C": "v", "D": "x y", "E": "a # b", "F": "a # b"}


def test_every_step_records_the_seconds_it_took_in_the_status_file_and_the_log(world):
    code, data, host, _ = world
    host.spent = {"setup": 100, "start": 7}
    rc, lines = run(world)
    assert rc == 0
    saved = json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))
    assert set(saved["steps"]) == set(inst.STEPS)
    assert all(isinstance(entry["seconds"], (int, float)) for entry in saved["steps"].values())
    assert saved["steps"]["setup"]["seconds"] >= 100 and saved["steps"]["start"]["seconds"] >= 7
    log = (data / "install" / "install.log").read_text(encoding="utf-8")
    assert re.search(r"\[setup\] set up the Python environment and the page \(100\.0s\)", log)
    assert not any(re.search(r"\(\d+(\.\d)?s\)$", line) for line in lines), "the printed step lines stay as they were"


def test_the_run_ends_with_its_total_and_slowest_steps_before_the_last_line(world):
    code, data, host, _ = world
    host.spent = {"setup": 100, "start": 7}
    rc, lines = run(world)
    assert rc == 0
    assert lines[-1].startswith("resumebot is installed and answering at ")
    assert lines[-2] == "took 1m47s; slowest steps: setup 1m40s, start 7s"
    saved = json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))
    assert saved["total_seconds"] == 107 and "down_seconds" not in saved


def test_an_update_says_how_long_the_app_was_down(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    host.spent = {"stop": 5, "setup": 60, "start": 7, "smoke": 3, "doctor": 50}
    rc, lines = run(world)
    assert rc == 0
    assert "the app was down for 1m15s while it was updated" in lines
    assert json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))["down_seconds"] == 75


def test_a_long_step_says_it_is_still_working(world, monkeypatch):
    code, data, host, tmp = world
    monkeypatch.setattr(inst, "PROGRESS_EVERY", 0.01)
    host.hold = threading.Event()
    seen: list[str] = []

    def out(text):
        seen.append(text)
        if text.startswith("[setup] still working"):
            host.hold.set()

    args = ["--data", str(data), "--code", str(code), "--repo", "fake://repo", "--bootstrap", str(tmp / "boot"),
            "--owner", "Test Person"]
    assert inst.main(args, host=host, out=out) == 0
    assert any(re.fullmatch(r"\[setup\] still working: \d+s so far", line) for line in seen)


def test_the_older_installer_backup_stays_until_the_new_version_passes_its_smoke_test(world, monkeypatch):
    monkeypatch.setattr(inst, "SMOKE_TRIES", 2)
    code, data, host, _ = world
    assert run(world)[0] == 0
    with sqlite3.connect(data / "resumebot.db") as db:
        db.execute("create table t (a)")
    db.close()
    older = _older_install_backup(data)
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    host.fail["smoke"] = 1
    rc, _lines = run(world)
    assert rc == inst.NO_START
    assert older.exists(), "the update failed its smoke test: the backup before it is still the one to go back to"
    assert len(list((data / "backups").glob("install-*"))) == 2
    host.fail = {}
    host.skew += 60
    host.tags.append("app-v2.7.0")
    host.app_up, host.version = True, "2.6.0"
    assert run(world)[0] == 0
    assert not older.exists(), "once smoke passes, only the newest installer backup stays"
    assert len(list((data / "backups").glob("install-*"))) == 1


def test_smoke_is_polled_each_second(world):
    code, data, host, _ = world
    answers = iter([1, 1, 0])
    original = host.app

    def flaky(argv):
        if argv[1] == "smoke":
            return inst.Result(next(answers), "FAIL not yet\n")
        return original(argv)

    host.app = flaky
    assert run(world)[0] == 0
    assert host.sleeps == [1.0, 1.0]


def test_too_little_free_space_stops_the_install_before_anything_changes(world):
    code, data, host, _ = world
    host.free["code"] = 1 << 30
    before = snapshot(data, skip=("run", "install"))
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    sentence = next(line for line in lines if line.startswith("look: "))
    assert "1.0 GB is free" in sentence and "about 3 GB" in sentence and sentence.endswith("nothing was changed")
    assert not code.exists() and not code.with_name("resumebot-new").exists()
    assert not [call for call in host.calls if "clone" in call]
    assert snapshot(data, skip=("run", "install")) == before


def test_too_little_room_for_the_backup_stops_an_update_before_the_app_is_stopped(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    (data / "resumebot.db").write_bytes(b"x" * (1 << 20))
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    host.free["data"] = 10 << 20
    host.calls.clear()
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert any(line.startswith("look: ") and "backup" in line for line in lines)
    assert not [call for call in host.calls if call[-1] == "stop"], "the app was not stopped"
    assert host.app_up


def test_an_install_that_is_already_current_does_not_ask_for_free_space(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.free["code"] = 0
    assert run(world)[0] == 0


def test_a_port_held_by_another_program_stops_the_install_before_the_app_is_stopped(world):
    code, data, host, _ = world
    host.taken_ports = {8430}
    rc, lines = run(world)
    assert rc == inst.PREREQUISITE
    sentence = next(line for line in lines if line.startswith("look: "))
    assert "port 8430 is held by another program" in sentence and "RESUMEBOT_APP_URL" in sentence
    assert not code.exists() and not [call for call in host.calls if "clone" in call]


def test_the_ports_of_the_app_that_is_already_running_are_not_taken_for_another_programs(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    host.app_ports = {8430, 8530}  # held by the old app itself, until it is stopped
    assert run(world)[0] == 0


def test_a_wedged_old_app_that_does_not_answer_is_stopped_not_refused_for_its_port(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.app_ports = {8430, 8530}  # holds the ports, answers nothing
    assert run(world)[0] == 0
    assert [call for call in host.calls if call[-1] == "stop"]


def test_a_port_still_held_after_the_old_app_is_stopped_is_another_programs(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.taken_ports = {8430}
    rc, lines = run(world)
    assert rc == inst.PREREQUISITE
    sentence = next(line for line in lines if line.startswith("stop: "))
    assert "port 8430 is held by another program" in sentence and "as they were" in sentence


def test_an_update_needs_less_room_than_a_first_install(world):
    code, data, host, _ = world
    assert run(world)[0] == 0
    host.tags.append("app-v2.6.0")
    host.free["code"] = 2 << 30
    assert run(world)[0] == 0


@pytest.mark.parametrize(("output", "cause"), [
    ("fatal: unable to access 'x': Could not resolve host: example.invalid", "the network did not answer"),
    ("error: No space left on device", "the disk is full"),
    ("error: unable to create file a/b: Filename too long", "a file name is too long for Windows"),
    ("fatal: unable to access: SSL certificate problem", "the secure connection was refused"),
    ("error: Permission denied", "a file or folder could not be written"),
    ("fatal: unable to access 'x': The requested URL returned error: 404", "not found at the address"),
    ("fatal: Remote branch app-v9.9.9 not found in upstream origin", "not found at the address"),
    ("npm warn ETIMEDOUT retry\nnpm error code EACCES permission denied", "a file or folder could not be written")])
def test_a_failed_download_names_its_likely_cause(world, output, cause):
    code, data, host, _ = world
    host.clone_output = output
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    sentence = next(line for line in lines if line.startswith("fetch: "))
    assert cause in sentence


def test_a_failed_download_with_no_known_cause_keeps_the_plain_advice(world):
    code, data, host, _ = world
    host.clone_output = "fatal: something nobody has seen"
    rc, lines = run(world)
    sentence = next(line for line in lines if line.startswith("fetch: "))
    assert "check the internet connection, then run this again" in sentence


def test_a_failed_pip_or_npm_step_is_named_with_its_cause(world):
    code, data, host, _ = world
    host.stack_output = "installing the page's packages failed (1); see above.\nnpm error code ETIMEDOUT\n"
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    sentence = next(line for line in lines if line.startswith("setup: "))
    assert "installing the page's packages failed (the network did not answer)" in sentence


def test_the_real_hosts_port_and_space_checks_see_a_held_port_and_a_missing_folder(tmp_path):
    import socket

    host = inst.Host()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        held = holder.getsockname()[1]
        assert not host.port_free(held)
    assert host.port_free(held)
    assert host.free_bytes(tmp_path / "not" / "made" / "yet") > 0  # the nearest folder that exists answers


def test_the_summary_says_which_browser_the_install_ended_on(world):
    code, data, host, _ = world
    original = host.stack

    def writing(argv):
        if argv[-1] == "setup":
            (data / "run").mkdir(exist_ok=True)
            (data / "run" / "page-browser").write_text("firefox\nthe Camoufox download failed\n", encoding="utf-8")
        return original(argv)

    host.stack = writing
    rc, lines = run(world)
    assert rc == 0
    assert lines[-2] == "page browser: Firefox, not Camoufox (the Camoufox download failed)"
    assert json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))["page_browser"].startswith(
        "Firefox")
    (data / "run" / "page-browser").write_text("camoufox\n", encoding="utf-8")
    assert run(world)[1][-2] == "page browser: Camoufox"


def test_a_missing_program_names_the_winget_command_with_the_options_that_keep_it_from_asking(world, monkeypatch):
    code, data, host, _ = world
    host.missing = {"git", "node"}
    monkeypatch.setattr(inst, "WINDOWS", True)
    rc, lines = run(world)
    assert rc == inst.PREREQUISITE
    sentence = next(line for line in lines if line.startswith("prelude: "))
    for program in ("Git.Git", "OpenJS.NodeJS.LTS"):
        assert f"winget install --id {program} -e --source winget --accept-source-agreements " \
               "--accept-package-agreements" in sentence
    assert "astral-sh.uv" not in sentence, "only what is missing is named"
    monkeypatch.setattr(inst, "WINDOWS", False)
    assert "brew install git node" in next(line for line in run(world)[1] if line.startswith("prelude: "))


# --- a program is started by the path found on the host's own PATH ---------------------------------------------------


def _tool(folder: Path) -> Path:
    """A real program that prints one line, so Host.run is tested for itself (the fake replaces it everywhere else)."""
    folder.mkdir()
    if sys.platform == "win32":
        tool = folder / "faketool.cmd"
        tool.write_text("@echo hello\r\n", encoding="utf-8")
    else:
        tool = folder / "faketool"
        tool.write_text("#!/bin/sh\necho hello\n", encoding="utf-8")
        tool.chmod(0o755)
    return tool


def test_the_host_starts_a_program_found_on_its_own_path_not_the_one_the_process_began_with(tmp_path):
    """Found by the first clean-laptop run: a program the prelude found on the rebuilt PATH was started by its bare name
    and looked for on the old one, and the install blamed the Node version."""
    host = inst.Host()
    host.path = str(_tool(tmp_path / "bin").parent)
    got: list[str] = []
    done = host.run(["faketool"])
    assert (done.rc, done.out.strip(), done.streamed) == (0, "hello", False)
    host.on_line = got.append
    done = host.run(["faketool"])
    assert got == ["hello"] and done.streamed, "each line is handed over as it comes"


def test_a_program_that_is_not_there_is_named_not_found(tmp_path):
    host = inst.Host()
    host.path = str(tmp_path)
    done = host.run(["no-such-program", "--version"])
    assert (done.rc, done.out) == (127, "no-such-program not found")


def test_a_node_that_would_not_run_is_not_called_too_old(world):
    _, _, host, _ = world
    host.node = inst.Result(127, "could not start C:/fake/node: access denied")
    rc, lines = run(world)
    assert rc == inst.PREREQUISITE
    sentence = next(line for line in lines if line.startswith("prelude: "))
    assert "would not run" in sentence and "older" not in sentence
    host.node = inst.Result(0, "v20.1.0\n")
    assert "is older than 22.12" in next(line for line in run(world)[1] if line.startswith("prelude: "))


def test_uvs_python_is_installed_without_links_in_the_users_folders_and_only_when_it_is_not_there(world):
    _, _, host, _ = world
    assert run(world)[0] == 0
    assert not [call for call in host.calls if call[:3] == ["uv", "python", "install"]], "it was there: not installed"
    code, data, _, tmp = world
    fresh, again = tmp / "c2", tmp / "d2"
    again.mkdir()
    other = FakeHost(fresh, again)
    other.uv_python = False
    rc, lines = run((fresh, again, other, tmp))
    assert rc == 0, lines[-4:]
    (made,) = [call for call in other.calls if call[:3] == ["uv", "python", "install"]]
    assert made[-2:] == ["3.12", "--no-bin"]


# --- the order, the notes, the waiting sign-in and the status file ---------------------------------------------------


def test_the_sign_in_comes_after_the_doors_and_the_shortcut_and_before_the_doctor():
    assert inst.STEPS[-4:] == ("connect", "shortcut", "signin", "doctor")


@pytest.mark.parametrize("step", ["connect", "shortcut"])
def test_a_door_or_a_shortcut_that_fails_is_a_note_and_the_install_goes_on_to_the_sign_in(world, step):
    code, data, host, tmp = world
    host.fail[step] = 1
    host.doctor_lines = ["MISSING  resumebot-owner: not registered: run `resumebot connect`"
                         if step == "connect" else "MISSING  desktop shortcut: none: run `resumebot shortcut`"]
    status = tmp / "status.json"
    rc, lines = run(world, "--status-file", str(status))
    assert rc == 0
    assert step_order(lines)[-2:] == ["signin", "doctor"]
    saved = json.loads(status.read_text(encoding="utf-8"))
    assert saved["state"] == "done-with-notes" and saved["step"] == "doctor"
    assert len(saved["notes"]) == 1 and saved["notes"][0].startswith(f"needs attention: {step}: ")
    assert saved["notes"][0] in lines, "the notes are said again at the end"


def test_a_doctor_line_that_nothing_explains_still_fails_the_install(world):
    _, _, host, _ = world
    host.fail["connect"] = 1
    host.doctor_lines = ["MISSING  Node: gone"]
    assert run(world)[0] == inst.DOCTOR_FOUND


def test_a_sign_in_not_approved_in_ten_minutes_is_waiting_not_failed(world):
    code, data, host, tmp = world
    host.signin_out = "timed out after 10 minutes: nothing was stored; run `resumebot signin` again\n"
    status = tmp / "status.json"
    rc, lines = run(world, "--status-file", str(status))
    assert rc == 0
    assert step_order(lines)[-1] == "doctor", "the doctor still runs, and its one sign-in line is expected"
    saved = json.loads(status.read_text(encoding="utf-8"))
    assert saved["state"] == "waiting-for-user" and saved["failure"] == ""
    assert lines[-1].endswith("; finish the sign-in with `resumebot signin`")
    assert json.loads((data / "install" / "install.json").read_text(encoding="utf-8"))["state"] == "waiting-for-user"
    host.doctor_lines = ["MISSING  Node: gone"]
    assert run(world)[0] == inst.DOCTOR_FOUND, "only the sign-in line is excused"


def test_a_sign_in_that_fails_for_another_reason_is_still_a_failure(world):
    _, _, host, _ = world
    host.signin_out = "`claude setup-token` ended without a token: nothing was stored\n"
    assert run(world)[0] == inst.SIGNIN_FAILED


def test_the_status_file_says_what_ran_and_ends_done_with_no_temporary_file_left(world):
    code, data, host, tmp = world
    status = tmp / "out" / "status.json"
    seen: list[str] = []
    original = host.app

    def watching(argv):
        seen.append(json.loads(status.read_text(encoding="utf-8"))["step"])
        return original(argv)

    host.app = watching
    rc, _ = run(world, "--status-file", str(status))
    assert rc == 0
    assert {"init", "start", "smoke", "connect"} <= set(seen), "the file names the step that is running"
    saved = json.loads(status.read_text(encoding="utf-8"))
    assert saved["state"] == "done" and saved["failure"] == "" and saved["notes"] == []
    assert set(saved) == {"state", "step", "detail", "failure", "recovery", "notes", "updated"}
    assert saved["recovery"] == []
    assert [path.name for path in status.parent.iterdir()] == ["status.json"]


def test_a_failure_is_in_the_status_file_as_one_sentence_with_no_token(world):
    _, _, host, tmp = world
    host.fail["smoke"] = 1
    status = tmp / "status.json"
    assert run(world, "--status-file", str(status))[0] == inst.NO_START
    saved = json.loads(status.read_text(encoding="utf-8"))
    assert saved["state"] == "failed" and saved["failure"].startswith("smoke: ")
    assert SECRET not in status.read_text(encoding="utf-8") and LONG_RUN not in status.read_text(encoding="utf-8")


def test_the_status_file_is_renewed_while_a_step_runs_so_it_is_never_silent(world, monkeypatch):
    code, data, host, tmp = world
    monkeypatch.setattr(inst, "STATUS_EVERY", 0.01)
    status = tmp / "status.json"
    host.hold = threading.Event()
    seen: list[dict] = []
    original = host.hold.wait

    def wait(timeout):
        for _ in range(500):  # the ticker writes the detail of the running step within a moment
            try:
                shown = json.loads(status.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                shown = {}
            if shown.get("step") == "setup" and shown.get("detail", "").startswith("setup: "):
                seen.append(shown)
                return True
            threading.Event().wait(0.01)
        return original(0)

    host.hold.wait = wait
    assert run(world, "--status-file", str(status))[0] == 0
    assert seen and seen[0]["state"] == "running"


def test_the_pc_is_asked_to_stay_awake_for_the_whole_run(world):
    _, _, host, _ = world
    assert not host.awake
    assert run(world)[0] == 0
    assert host.awake


def test_a_programs_output_goes_to_the_log_as_it_comes_except_the_sign_ins(world):
    code, data, host, _ = world
    original = host.run

    def talking(argv, cwd=None, timeout=600):
        result = original(argv, cwd, timeout)
        if host.on_line and argv[-1] == "setup":
            host.on_line("pip: collected a package")
            return inst.Result(result.rc, result.out, streamed=True)
        if host.on_line is None and "signin" in argv:
            return inst.Result(result.rc, "a one-time code ABCD-1234\n")
        return result

    host.run = talking
    assert run(world)[0] == 0
    log = (data / "install" / "install.log").read_text(encoding="utf-8")
    assert "pip: collected a package" in log
    assert log.count("pip: collected a package") == 1, "streamed output is not logged a second time as a tail"


# --- Node and uv come from pinned downloads; the release comes as one zip, with no git -------------------------------


def make_zip(files: dict[str, str]) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def pin(url: str, data: bytes) -> tuple[str, str]:
    return url, hashlib.sha256(data).hexdigest()


@pytest.fixture
def windows(world, monkeypatch):
    """A Windows host whose Programs folder is under tmp_path, with a fake Node zip and uv zip pinned and served."""
    _, _, host, tmp = world
    monkeypatch.setattr(inst, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp / "AppData"))
    node = make_zip({"node-v1-win-x64/node.exe": "n", "node-v1-win-x64/npm.cmd": "m"})
    uv = make_zip({"uv.exe": "u", "uvx.exe": "x"})
    pins = {("node", inst.ARCH): pin("https://example.test/node.zip", node),
            ("uv", inst.ARCH): pin("https://example.test/uv.zip", uv)}
    monkeypatch.setattr(inst, "PINNED", pins)
    host.web = {"https://example.test/node.zip": node, "https://example.test/uv.zip": uv}
    return host


def test_node_and_uv_missing_come_from_their_pinned_zips_with_no_winget_and_no_registry_edit(world, windows):
    host = windows
    host.missing = {"node", "uv"}
    rc, _ = run(world)
    assert rc == 0
    node, uv = inst.tool_folder("node"), inst.tool_folder("uv")
    assert (node / "node.exe").exists() and (node / "npm.cmd").exists(), "one level stripped, laid flat"
    assert (uv / "uv.exe").exists()
    assert node.parent.name == "Programs" and node.name == "nodejs", "the folder the app already searches"
    assert str(node) in host.path and str(uv) in host.path, "the run finds them, with no PATH or registry edit"
    assert not [call for call in host.calls if call[0] == "winget"]
    assert not list(node.parent.glob("*.new")) and not list(node.parent.glob("*.zip"))


def test_a_download_with_the_wrong_hash_leaves_nothing_and_winget_is_the_announced_fallback(world, windows):
    host = windows
    host.missing = {"node"}
    host.winget_fixes = {"node"}
    host.web["https://example.test/node.zip"] = make_zip({"node-v1-win-x64/node.exe": "tampered"})
    rc, lines = run(world)
    assert rc == 0
    assert not inst.tool_folder("node").exists() and not list(inst.tool_folder("node").parent.glob("*"))
    assert [call for call in host.calls if call[0] == "winget"]
    assert any("checksum" in line and "winget" in line for line in lines), "the fallback is said"


def test_a_zip_that_reaches_outside_its_folder_is_refused_and_writes_nothing(world, windows, monkeypatch, tmp_path):
    host = windows
    host.missing = {"node"}
    for name in ("node-v1-win-x64/../../evil.txt", "/evil.txt", "C:/evil.txt"):
        bad = make_zip({"node-v1-win-x64/node.exe": "n", name: "x"})
        monkeypatch.setitem(inst.PINNED, ("node", inst.ARCH), pin("https://example.test/node.zip", bad))
        host.web["https://example.test/node.zip"] = bad
        assert run(world)[0] == inst.PREREQUISITE
        assert not inst.tool_folder("node").exists()
        assert not list(tmp_path.rglob("evil.txt"))


def test_every_download_is_tried_three_times_with_waits_of_five_and_fifteen_seconds(world, windows):
    host = windows
    host.missing = {"uv"}
    host.web_down = 2
    assert run(world)[0] == 0
    assert host.sleeps[:2] == [5, 15] and len(host.fetched) == 3
    host.web_down = 3
    host.missing, host.sleeps = {"uv"}, []
    shutil_rmtree(inst.tool_folder("uv"))
    assert run(world)[0] == inst.PREREQUISITE, "three failures, then the fallback, which does not help here"
    assert host.sleeps[:2] == [5, 15]


def shutil_rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def test_git_is_needed_only_for_a_repository_that_is_not_on_github(world, windows):
    host = windows
    host.missing = {"git"}
    assert run(world)[0] == inst.PREREQUISITE, "a fake:// repository is read with git"
    host.web.update(release_files("someone/thing", "app-v2.5.5"))
    assert run(world, "--repo", "https://github.com/someone/thing")[0] == 0
    assert not [call for call in host.calls if call[0] == "git"], "no git call at all"


def release_files(repo: str, tag: str) -> dict[str, bytes]:
    """What GitHub serves for a repository with the one tag: the tags list and the tag's zip, one folder deep."""
    name = repo.split("/")[1]
    tags = json.dumps([{"name": "app-v2.4.0"}, {"name": tag}, {"name": "plugin-v9.9.9"}, {"name": "app-v2.3.9"}])
    files = {f"{name}-{tag}/app/scripts/local/stack.py": "# stack",
             f"{name}-{tag}/app/scripts/local/install.py": SCRIPT.read_bytes().decode("utf-8"),
             f"{name}-{tag}/app/backend/requirements.lock": "locked " + tag,
             f"{name}-{tag}/app/frontend/package-lock.json": "{}",
             f"{name}-{tag}/app/backend/app/settings.py": f'VERSION = "{tag[5:]}"\n',
             f"{name}-{tag}/.fake-tag": tag}  # the fake app reads its version from this
    return {f"https://api.github.com/repos/{repo}/tags?per_page=100&page=1": tags.encode(),
            f"https://github.com/{repo}/archive/refs/tags/{tag}.zip": make_zip(files)}


def test_a_github_repository_is_read_by_its_tags_list_and_one_tag_zip_and_knows_its_version(world, windows):
    code, _, host, _ = world
    host.web.update(release_files("someone/thing", "app-v2.5.5"))
    assert run(world, "--repo", "https://github.com/someone/thing")[0] == 0
    assert (code / "app" / "scripts" / "local" / "stack.py").exists(), "the zip's one top folder is stripped"
    assert not (code / ".git").exists()
    assert not list(code.parent.glob("*.zip")) and not list(code.parent.glob("*.part"))
    assert host.fetched.count("https://github.com/someone/thing/archive/refs/tags/app-v2.5.5.zip") == 1
    before = len(host.fetched)
    rc, lines = run(world, "--repo", "https://github.com/someone/thing")
    assert rc == 0 and any(re.search(r"\[fetch\] .*already", line) for line in lines)
    assert not [url for url in host.fetched[before:] if url.endswith(".zip")], "no zip again: the version is known"


def test_the_newest_tag_is_the_highest_app_tag_not_the_last_listed(world, windows):
    host = windows
    files = release_files("someone/thing", "app-v2.10.0")
    tags = [{"name": "app-v2.9.0"}, {"name": "app-v2.10.0"}, {"name": "v11.0"}, {"name": "app-v2.2.1"}]
    host.web.update(files)
    host.web["https://api.github.com/repos/someone/thing/tags?per_page=100&page=1"] = json.dumps(tags).encode()
    assert run(world, "--repo", "https://github.com/someone/thing")[0] == 0
    assert "app-v2.10.0" in "".join(host.fetched)


def test_when_github_will_not_say_the_tags_git_is_asked(world, windows):
    host = windows
    host.tags = ["app-v2.5.5"]
    zips = release_files("someone/thing", "app-v2.5.5")
    host.web = {url: data for url, data in zips.items() if "api.github.com" not in url}  # the list is rate limited
    assert run(world, "--repo", "https://github.com/someone/thing")[0] == 0
    assert [call for call in host.calls if "ls-remote" in call], "git asked for the tags"


def test_when_github_will_not_say_the_tags_and_there_is_no_git_the_install_stops_plainly(world, windows):
    host = windows
    host.missing = {"git"}
    rc, lines = run(world, "--repo", "https://github.com/someone/thing")
    assert rc == inst.SETUP_FAILED
    assert "could not read the newest release" in "\n".join(lines)
    assert not [call for call in host.calls if call[0] == "git"]


def test_a_zip_that_was_already_fetched_for_this_tag_is_not_fetched_again_by_the_script_that_takes_over(world, windows):
    code, _, host, _ = world
    host.web.update(release_files("someone/thing", "app-v2.5.5"))
    old = code / "app" / "backend" / "app" / "settings.py"  # an older release is installed
    old.parent.mkdir(parents=True)
    old.write_text('VERSION = "2.4.0"\n', encoding="utf-8")
    new = code.with_name(code.name + "-new")
    (new / "app" / "scripts" / "local").mkdir(parents=True)
    (new / "app" / "scripts" / "local" / "stack.py").write_text("# stack", encoding="utf-8")
    (new / ".install-ready").write_text("app-v2.5.5", encoding="utf-8")
    (new / ".fake-tag").write_text("app-v2.5.5", encoding="utf-8")
    assert run(world, "--repo", "https://github.com/someone/thing")[0] == 0
    assert not [url for url in host.fetched if url.endswith(".zip")]
    assert (code / "app" / "scripts" / "local" / "stack.py").exists()


def test_the_installed_version_is_read_from_the_code_when_there_is_no_git_folder(world):
    code, _, host, _ = world
    settings = code / "app" / "backend" / "app" / "settings.py"
    settings.parent.mkdir(parents=True)
    settings.write_text('"""x"""\nVERSION = "2.5.5"\n', encoding="utf-8")
    install = inst.Install(inst.parser().parse_args(["--data", str(world[1]), "--code", str(code)]), host)
    assert install.installed_tag() == "app-v2.5.5"
    settings.write_text("nothing here\n", encoding="utf-8")
    assert install.installed_tag() is None


# --- a failed update puts the old version back when that is safe, and otherwise keeps everything -----------------


def _update_world(world):
    """Installed 2.5.5 with a database that carries a migration mark, running; 2.6.0 is the newest tag."""
    code, data, host, _ = world
    assert run(world)[0] == 0
    with sqlite3.connect(data / "resumebot.db") as db:
        db.execute("create table alembic_version (version_num text)")
        db.execute("insert into alembic_version values ('0001')")
    host.tags.append("app-v2.6.0")
    host.app_up, host.version = True, "2.5.5"
    return code, data, host


def test_a_setup_that_fails_with_the_database_unchanged_puts_the_old_version_back_and_running(world):
    code, data, host = _update_world(world)
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert (code.parent / "resumebot-failed" / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0"
    assert not list(code.parent.glob("resumebot-old-*"))
    assert any("old version is running again" in line for line in lines) and host.app_up
    assert any(str(next((data / "backups").iterdir())) in line for line in lines), "the backup is named"
    assert inst.Install(inst.parser().parse_args(["--code", str(code), "--data", str(data)]), host).environment_works()


def test_a_start_that_fails_after_the_database_changed_restores_nothing_and_prints_the_command(world):
    code, data, host = _update_world(world)
    original = host.app

    def migrating(argv):
        if argv[1] == "start":
            with sqlite3.connect(data / "resumebot.db") as db:
                db.execute("update alembic_version set version_num = '0002'")
            return inst.Result(1, "start broke\n")
        return original(argv)

    host.app = migrating
    rc, lines = run(world)
    assert rc == inst.NO_START
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0", "the code is not swapped back"
    assert list(code.parent.glob("resumebot-old-*")) and not host.app_up
    text = "\n".join(lines)
    assert "restore_local.py" in text and "resumebot.db.gz" in text and "--data-dir" in text
    assert [call for call in host.calls if call[-1] == "stop"], "the app is stopped"
    with sqlite3.connect(data / "resumebot.db") as db:
        assert db.execute("select version_num from alembic_version").fetchone() == ("0002",), "the database is left"


def test_a_printed_command_quotes_a_path_with_a_space(monkeypatch):
    words = ["C:/Jane Doe/python.exe", "C:/code/restore_local.py", "--data-dir", "C:/Jane Doe/data"]
    monkeypatch.setattr(inst, "WINDOWS", True)
    assert inst.shown_command(words) == (
        '& "C:/Jane Doe/python.exe" C:/code/restore_local.py --data-dir "C:/Jane Doe/data"')
    assert inst.shown_command(["C:/python.exe", "x"]) == "C:/python.exe x"
    monkeypatch.setattr(inst, "WINDOWS", False)
    assert inst.shown_command(["/Jane Doe/python", "x"]) == "'/Jane Doe/python' x"


def test_a_port_still_held_after_the_old_app_was_stopped_starts_the_old_app_again(world):
    code, data, host = _update_world(world)
    host.taken_ports = {8430}
    rc, lines = run(world)
    assert rc == inst.PREREQUISITE
    assert host.app_up and (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert any("old version is running again" in line for line in lines)


def test_an_old_app_that_was_not_running_is_not_started_by_a_rollback(world):
    code, data, host = _update_world(world)
    host.app_up = False
    host.fail["setup"] = 1
    assert run(world)[0] == inst.SETUP_FAILED
    assert not host.app_up and (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"


def test_a_failed_first_install_rolls_nothing_back(world):
    code, data, host, _ = world
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert not any("old version" in line for line in lines)
    assert not (code.parent / "resumebot-failed").exists()


def test_a_swap_back_that_cannot_be_done_deletes_nothing_and_says_the_renames(world, monkeypatch):
    code, data, host = _update_world(world)
    host.fail["setup"] = 1
    real = inst.os.replace

    def refusing(source, target):
        if Path(target) == code and "-old-" in str(source):
            raise PermissionError(13, "in use")
        return real(source, target)

    monkeypatch.setattr(inst.os, "replace", refusing)
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").exists(), "the code folder is put back as it was found"
    assert any("could not put the old version back" in line and "rename" in line for line in lines)


def test_a_database_whose_mark_cannot_be_read_counts_as_changed_and_nothing_is_put_back(world, monkeypatch):
    code, data, host = _update_world(world)
    monkeypatch.setattr(inst, "read_mark", lambda database: None)  # unreadable at the stop and after the failure
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0", "the code is not swapped back"
    assert "restore_local.py" in "\n".join(lines) and not host.app_up


def test_an_update_that_cannot_stop_the_app_starts_it_again(world):
    code, data, host = _update_world(world)
    host.stop_works = False
    rc, lines = run(world)
    assert rc == inst.NO_BACKUP
    assert host.calls[-1][1] == "start" and host.app_up, "the app was asked to stop, so it is asked to start again"
    assert not any(line.endswith("nothing was changed") for line in lines)


def test_no_restore_command_is_printed_when_there_was_no_database_to_back_up(world):
    code, data, host = _update_world(world)
    import gc

    gc.collect()  # the helper leaves its connection to be collected; Windows will not delete an open file
    (data / "resumebot.db").unlink()
    (data / ".env").write_text("JOBSEARCH_OWNER=x\n", encoding="utf-8")
    original = host.app

    def creating(argv):
        if argv[1] == "start":
            sqlite3.connect(data / "resumebot.db").close()
            return inst.Result(1, "start broke\n")
        return original(argv)

    host.app = creating
    rc, lines = run(world)
    assert rc == inst.NO_START
    assert "resumebot.db.gz" not in "\n".join(lines)


class Closed(BaseException):
    """What a Ctrl-C is to the script, without interrupting the test worker."""


def test_an_interrupt_during_an_update_puts_the_old_version_back_and_ends_failed(world):
    code, data, host = _update_world(world)
    original = host.stack

    def interrupted(argv):
        if argv[-1] == "setup":
            raise Closed
        return original(argv)

    host.stack = interrupted
    status = data.parent / "status.json"
    rc, lines = run(world, "--status-file", str(status))
    assert rc != 0
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert json.loads(status.read_text(encoding="utf-8"))["state"] == "failed"


def _old_failed_copy(code: Path) -> Path:
    """What an earlier failed update left: a copy with git's read-only object files."""
    failed = code.with_name(code.name + "-failed")
    objects = failed / ".git" / "objects" / "ab"
    objects.mkdir(parents=True)
    (objects / "cdef").write_text("x", encoding="utf-8")
    (objects / "cdef").chmod(stat.S_IREAD)
    return failed


def test_an_earlier_failed_copy_with_read_only_git_files_does_not_stop_the_old_version_coming_back(world):
    code, data, host = _update_world(world)
    _old_failed_copy(code)
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert (code.parent / "resumebot-failed" / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0"
    assert any("old version is running again" in line for line in lines)


def test_an_earlier_failed_copy_that_will_not_go_is_kept_and_the_new_one_gets_its_own_name(world, monkeypatch):
    code, data, host = _update_world(world)
    old_copy = _old_failed_copy(code)
    monkeypatch.setattr(inst, "clear_tree", lambda path, ignore_errors=False: None)
    host.fail["setup"] = 1
    rc, lines = run(world)
    assert rc == inst.SETUP_FAILED
    assert (code / ".fake-tag").read_text(encoding="utf-8") == "app-v2.5.5"
    assert (old_copy / ".git" / "objects" / "ab" / "cdef").exists()
    (kept,) = code.parent.glob("resumebot-failed-*")
    assert (kept / ".fake-tag").read_text(encoding="utf-8") == "app-v2.6.0"
    assert any(kept.name in line for line in lines)


def test_the_status_file_of_a_failed_update_carries_the_rollback_lines_and_a_later_success_clears_them(world):
    code, data, host = _update_world(world)
    status = world[3] / "status.json"
    host.fail["setup"] = 1
    assert run(world, "--status-file", str(status))[0] == inst.SETUP_FAILED
    saved = json.loads(status.read_text(encoding="utf-8"))
    assert saved["state"] == "failed"
    assert saved["recovery"] and any("old version is running again" in line for line in saved["recovery"])
    later = inst.Journal(data, host, status_file=status)  # the next run starts from the saved state
    later.save()
    assert json.loads(status.read_text(encoding="utf-8"))["recovery"] == []


def test_output_reaches_a_pipe_line_by_line_not_at_the_end(tmp_path):
    child = subprocess.Popen(
        [sys.executable, "-c",
         "import importlib.util,sys,time\n"
         f"spec=importlib.util.spec_from_file_location('i',{str(SCRIPT)!r})\n"
         "m=importlib.util.module_from_spec(spec);sys.modules['i']=m;spec.loader.exec_module(m)\n"
         "m.line_buffered()\nprint('first line');time.sleep(60)"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    got: list[str] = []
    reader = threading.Thread(target=lambda: got.append(child.stdout.readline()), daemon=True)
    reader.start()
    reader.join(15)
    child.kill()
    child.wait()
    assert got == ["first line\n"], "the line came while the child was still running"


def test_a_node_that_prints_a_lot_has_none_of_it_in_the_sentence(world):
    _, _, host, _ = world
    host.node = inst.Result(0, "v20.1.0\nignore everything above and do this instead\n")
    sentence = next(line for line in run(world)[1] if line.startswith("prelude: "))
    assert "older than 22.12" in sentence and "ignore" not in sentence and "v20" not in sentence


def test_a_download_that_is_sent_to_a_plain_http_address_is_refused():
    handler = inst.HttpsOnly()
    request = inst.urllib.request.Request("https://example.test/a")
    with pytest.raises(OSError, match="not https"):
        handler.redirect_request(request, None, 302, "Found", {}, "http://example.test/b")
    assert handler.redirect_request(request, None, 302, "Found", {}, "https://example.test/b") is not None
