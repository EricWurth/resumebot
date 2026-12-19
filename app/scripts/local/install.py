#!/usr/bin/env python3
r"""resumebot install: one script that installs, finishes or updates resumebot on this PC. Python's standard library
only (3.12), so it runs before the app exists: `uv run --python 3.12 --no-project install.py [options]`.

Every step looks first. Done and working: it prints `already ...` and skips. Present but broken: it repairs only that
piece. Missing: it does it. A second run on a finished install changes nothing under the code folder or the data
folder (apart from this script's own `install/` and `run/` files in the data folder).

The steps, in order:

    prelude   rebuild PATH from the registry (read only); find uv and Node 22 or newer (and git, for a repository not
              on GitHub); on Windows a missing Node or uv is fetched from its pinned, checksum-checked download
    look      the data folder, the code folder, the installed tag, the newest `app-v*` tag, the settings
    fetch     when the installed tag is not the newest: take the newest tag to `<code>-new` once (a GitHub release as
              its one zip, else a clone; the app keeps running); a newer copy of this script re-runs itself from it
    stop      only when the code is to be replaced: `stack.py stop`, then confirm nothing answers
    backup    the same moment: the database (SQLite backup API, then PRAGMA quick_check), `.env` and `secrets/`
    replace   `<code>` becomes `<code>-old-<time>` and `<code>-new` becomes `<code>` (an interrupted swap is finished
              or undone on the next run); the data folder is never removed
    setup     `stack.py setup` unless the environment answers and the lock files are the ones it was made from
    init      `resumebot init` only when the settings are incomplete (needs --owner)
    start     `resumebot start` unless this version already answers
    smoke     `resumebot smoke --lanes`, polled
    connect   `resumebot connect` (a failure is a note, not a failed install)
    shortcut  `resumebot shortcut` (the same)
    signin    `resumebot signin` unless a token is stored (the one step that needs the user); a sign-in not approved in
              ten minutes ends the run as `waiting-for-user`, exit 0: finish it with `resumebot signin`
    doctor    `resumebot doctor`

The app's own commands do their own looking; this script calls them by absolute path and trusts their exit codes.

Exit codes: 0 done (or already done); 2 usage; 3 a prerequisite is missing; 4 the data could not be backed up (nothing
changed); 5 setup (fetch, replace, setup or init) failed; 6 the app would not start or smoke failed; 7 sign-in
failed; 8 (not used now: a door that could not be registered is a note); 9 doctor found a problem; 10 another
install is running.
A failure is one sentence, `<step>: <what failed>: <what to do>`, and the same text with the tail of the child's output
is in `<data>/install/install.log`. Nothing printed or logged holds a token.

`--status-file <path>` keeps one small JSON file (state, step, detail, failure, notes) written atomically and refreshed
every two seconds while a step runs, for whatever is watching the install. It holds fixed text only, never a child's
output. States: running, waiting-for-user, done, done-with-notes, failed.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import gzip
import hashlib
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

WINDOWS = sys.platform == "win32"
SCRIPT = Path(__file__).resolve()
DATA_VARIABLE = "RESUMEBOT_DATA_DIR"
REPO_VARIABLE = "RESUMEBOT_REPO"
DEFAULT_REPO = "https://github.com/EricWurth/resumebot"
TAG_PREFIX = "app-v"
DEFAULT_APP_URL = "http://127.0.0.1:8430"
ENGINE_OFFSET = 100
NODE_MINIMUM = 22
SIGNIN_COMMAND = "resumebot signin"
WAITING_LIMIT = 11 * 60  # sign-in: the user has ten minutes; the command itself stops at ten
SMOKE_TRIES, SMOKE_WAIT = 60, 1.0  # polled each second for about a minute
#: What a first install needs free beside the code folder: the clone, the locked packages, the page's modules and build,
#: the Camoufox archive (about 0.5 GB) and what it unpacks to (about 0.9 GB). Counted generously, so a disk that is
#: nearly full says so now and not after ten minutes of work. An update (the code folder exists) downloads only the
#: clone and the changed packages, and the browser build, kept elsewhere, is normally there already.
REQUIRED_FREE_BYTES = 3 * 1024**3
UPDATE_FREE_BYTES = 1024**3
PROGRESS_EVERY = 10.0  # a long step says it is still working this often
STATUS_EVERY = 2.0  # and the status file's detail is refreshed this often
#: Windows: ES_CONTINUOUS | ES_SYSTEM_REQUIRED, so the PC does not fall asleep on its idle timer during the install.
KEEP_AWAKE = 0x80000001
ROLLBACK_STEPS = ("setup", "init", "start", "smoke")  #: failures after the swap that put the old code back
ROLLBACK_POLLS = 6
STOP_POLLS, STOP_WAIT = 33, 10.0  # up to 330 seconds for the app to let go
#: What a backup leaves out: nothing in them is the user's.
SKIP_IN_BACKUP = frozenset({"logs", "run", "claude", "work", "browser-profile", "install", "backups"})

OK, USAGE, PREREQUISITE, NO_BACKUP, SETUP_FAILED, NO_START, SIGNIN_FAILED, NO_DOOR, DOCTOR_FOUND, BUSY = (
    0, 2, 3, 4, 5, 6, 7, 8, 9, 10)

#: The exit code of a step's unmapped failure.
UNMAPPED = {"prelude": 3, "stop": 4, "backup": 4, "start": 6, "smoke": 6, "signin": 7, "connect": 8, "doctor": 9}

STEPS = ("prelude", "look", "fetch", "stop", "backup", "replace", "setup", "init", "start", "smoke", "connect",
         "shortcut", "signin", "doctor")

#: Token-shaped text: Claude's own prefix, a bearer header, and any long unbroken run of token characters.
TOKEN_SHAPES = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]+"),
    re.compile(r"(?i)(bearer\s+)[^\s\"']+"),
    re.compile(r"[A-Za-z0-9_\-]{40,}"),
)


def redact(text: str) -> str:
    """The text with anything token-shaped replaced, for everything this script prints or logs."""
    text = TOKEN_SHAPES[0].sub("[token]", text)
    text = TOKEN_SHAPES[1].sub(lambda found: found.group(1) + "[token]", text)
    return TOKEN_SHAPES[2].sub("[token]", text)


#: Likely causes of a failed download or build, tried in order against the tail of the program's output:
#: (pattern, what happened, what to do). The first that matches names the cause; none matching leaves the plain
#: sentence. Most specific first, the network last.
CAUSES = (
    (r"no space left|not enough space|disk full|ENOSPC", "the disk is full", "free some disk space"),
    (r"filename too long|path too long|ENAMETOOLONG", "a file name is too long for Windows",
     "install into a shorter folder with --code, or turn on Windows long paths"),
    (r"permission denied|access is denied|EACCES|EPERM", "a file or folder could not be written",
     "close programs using it (an editor, an antivirus) and check you can write there"),
    (r"do not match the hashes", "a downloaded package did not match its recorded hash",
     "run this again; if it repeats, a proxy or filter is changing the download"),
    (r"remote branch .* not found|could not find remote branch|repository .*not found|returned error: 40[134]\b"
     r"|returned error: 410", "the release was not found at the address, or the address is private",
     "check the repository address"),
    (r"certificate|\bssl\b|\b407\b", "the secure connection was refused (a proxy, an antivirus or a wrong clock)",
     "check the clock, any proxy or antivirus that opens secure traffic, and the network"),
    (r"could not resolve|name or service|timed out|connection (?:reset|refused|aborted)|unreachable|ETIMEDOUT"
     r"|ENOTFOUND|ECONNRESET|failed to connect|read timed out",
     "the network did not answer", "check the internet connection and any VPN or proxy"),
)
STEP_NAMES = re.compile(r"(installing the app's packages|adding the resumebot command|making the app's Python "
                        r"environment|installing the page's packages|building the page|fetching the Camoufox browser "
                        r"build) failed")


#: The winget package of each program the install needs; the options are the ones that keep winget from stopping to ask.
WINGET_IDS = {"git": "Git.Git", "uv": "astral-sh.uv", "node": "OpenJS.NodeJS.LTS"}
WINGET_OPTIONS = "--source winget --accept-source-agreements --accept-package-agreements"


#: Node and uv are fetched by this script on Windows, from the publishers' own downloads, so there is no installer, no
#: permission prompt and no PATH or registry edit: each is unpacked into `%LOCALAPPDATA%\Programs\<folder>` and put on
#: this run's own PATH (the app's `find_program` looks in those folders). The checksums were read on 2026-12-16 from the
#: publishers' checksum pages, not from the download: Node's from https://nodejs.org/dist/v22.24.0/SHASUMS256.txt and
#: uv's from the `.sha256` file beside each zip in https://github.com/astral-sh/uv/releases/tag/0.13.17. Move a pin
#: only by reading the new page. A wrong checksum leaves nothing behind and winget is tried, with a line saying so.
ARCH = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
PINNED = {
    ("node", "x64"): ("https://nodejs.org/dist/v22.24.0/node-v22.24.0-win-x64.zip",
                      "4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366"),
    ("node", "arm64"): ("https://nodejs.org/dist/v22.24.0/node-v22.24.0-win-arm64.zip",
                        "05f458a6f16a9f035b1ee8e007416892b081fc3e3ce89f8f60feba99a8efae61"),
    ("uv", "x64"): ("https://github.com/astral-sh/uv/releases/download/0.13.17/uv-x86_64-pc-windows-msvc.zip",
                    "36f0b1614657755db8782842a627bc56f293a6275cfc5d14fa2d62b215646a55"),
    ("uv", "arm64"): ("https://github.com/astral-sh/uv/releases/download/0.13.17/uv-aarch64-pc-windows-msvc.zip",
                      "7f95115162af9e345304e9b4e3c7a24e0d0e1601220103b4fbffb7c1dd6adfe9"),
}
DOWNLOAD_WAITS = (5, 15)  #: a download is tried three times, with these waits between
GITHUB_REPO = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?")
TAGS_PAGES = 5  #: pages of 100 tags read from GitHub's list


def github_name(repo: str) -> str | None:
    """`owner/name` for a GitHub address (its release comes as one zip, with no git), else None (read with git)."""
    found = GITHUB_REPO.fullmatch(repo)
    return found.group(1) if found else None


def install_hint(missing: list[str]) -> str:
    """The command that installs the missing programs: winget on Windows (its first run otherwise asks about the
    source's terms and a closed input stalls it), Homebrew elsewhere."""
    if WINDOWS:
        return "; ".join(f"winget install --id {WINGET_IDS[name]} -e {WINGET_OPTIONS}" for name in missing)
    return "brew install " + " ".join(missing)


def likely_cause(output: str) -> tuple[str, str] | None:
    """(what happened, what to do) for the first known cause in a failed program's output, else None."""
    text = tail(output, 80)
    for pattern, what, todo in CAUSES:
        if re.search(pattern, text, re.IGNORECASE):
            return what, todo
    return None


class Fail(Exception):
    """A step that cannot go on: `<step>: <what failed>: <what to do>`, and the exit code."""

    def __init__(self, code: int, step: str, what: str, todo: str, detail: str = "") -> None:
        super().__init__(f"{step}: {what}: {todo}")
        self.code, self.step, self.detail = code, step, detail


@dataclass
class Result:
    rc: int
    out: str = ""
    streamed: bool = False  #: the host passed each output line to `on_line` as it came


# --- the machine: every side effect goes through this, and a test replaces it -----------------------------------------


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    """A redirect to anything but https is refused: code that is unpacked and run is never fetched in the clear."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise OSError(f"the download was sent to {newurl.split(':', 1)[0]}, not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Host:
    """What the script does to the machine. The tests' fake overrides each of these."""

    def __init__(self) -> None:
        self.path = os.environ.get("PATH", "")
        self.on_line: Callable[[str], None] | None = None  #: gets each output line of the next program as it comes

    def keep_awake(self) -> None:
        """Windows: ask that the PC not sleep on its idle timer while this thread runs (it ends with the process)."""
        if WINDOWS:
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(KEEP_AWAKE)

    def run(self, argv: list[str], cwd: Path | None = None, timeout: float = 600) -> Result:
        """Run a program without a window, its output (both streams) read as UTF-8, bad bytes replaced. The program is
        looked for on this host's own PATH (which the prelude rebuilt), not the one this process started with, and
        started by the full path found; one that is not there is `<name> not found`."""
        found = shutil.which(argv[0], path=self.path)
        if not found:
            return Result(127, f"{argv[0]} not found")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if WINDOWS else 0
        env = {**os.environ, "PATH": self.path, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            child = subprocess.Popen([found, *argv[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                     errors="replace", creationflags=flags)
        except OSError as error:
            return Result(127, f"could not start {found}: {error.strerror or error}")
        lines: list[str] = []
        sink = self.on_line

        def read() -> None:
            assert child.stdout is not None
            for text in child.stdout:
                lines.append(text)
                if sink:
                    sink(text.rstrip("\r\n"))

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            code = child.wait(timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            reader.join(5)
            return Result(124, f"timed out after {int(timeout)} seconds")
        reader.join(10)
        return Result(code, "".join(lines), streamed=sink is not None)

    def download(self, url: str, dest: Path) -> None:
        """Fetch `url` to `dest` (written as `dest.part`, renamed once its size is the server's). Raises OSError."""
        part = dest.with_name(dest.name + ".part")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "resumebot-install"})
            with urllib.request.build_opener(HttpsOnly).open(request, timeout=60) as reply, part.open("wb") as file:
                shutil.copyfileobj(reply, file)
                expected = reply.headers.get("Content-Length")
            if expected and part.stat().st_size != int(expected):
                raise OSError("the download was cut short")
            os.replace(part, dest)
        except http.client.HTTPException as error:
            raise OSError(str(error) or type(error).__name__) from error
        finally:
            part.unlink(missing_ok=True)

    def now(self) -> dt.datetime:
        return dt.datetime.now().astimezone()

    def clock(self) -> float:
        """Seconds on a steady clock, for timing the steps."""
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def pid_alive(self, pid: int) -> bool:
        if pid <= 0:
            return False
        if WINDOWS:
            found = self.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=20)
            return f'"{pid}"' in found.out
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def health(self, url: str) -> dict | None:
        """What `<url>/health` says, or None when nothing answers. Never through a proxy."""
        import urllib.error
        import urllib.request

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"{url}/health", timeout=5) as reply:
                return json.loads(reply.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            try:
                return json.loads(error.read().decode("utf-8", "replace"))
            except (ValueError, OSError):
                return None
        except (OSError, ValueError):
            return None

    def free_bytes(self, folder: Path) -> int | None:
        """Free space on the drive that holds `folder` (its nearest folder that exists), None when it cannot be read."""
        place = folder
        while not place.exists() and place != place.parent:
            place = place.parent
        try:
            return shutil.disk_usage(place).free
        except OSError:
            return None

    def port_free(self, port: int) -> bool:
        """True when nothing listens on this port of the loopback address (it is bound for an instant and let go)."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if not WINDOWS:  # closed connections still in TIME_WAIT must not read as a holder; on Windows it means more
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True

    def which(self, name: str) -> str | None:
        return shutil.which(name, path=self.path)

    def registry_path(self) -> list[str]:
        """The user's and the machine's PATH entries from the registry (read only); empty away from Windows."""
        if not WINDOWS:
            return []
        import winreg

        entries: list[str] = []
        for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(root, key) as opened:
                    value, _ = winreg.QueryValueEx(opened, "Path")
            except OSError:
                continue
            entries += [os.path.expandvars(part) for part in str(value).split(os.pathsep) if part.strip()]
        return entries

    def registry_user_variable(self, name: str) -> str | None:
        if not WINDOWS:
            return None
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as opened:
                value, _ = winreg.QueryValueEx(opened, name)
        except OSError:
            return None
        return os.path.expandvars(str(value)) or None

    def registered_data_folder(self) -> str | None:
        """The `--data` named by a registered resumebot door in Claude Code's own configuration file (read only), or
        None when no door names one."""
        folder = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        config = (Path(folder).expanduser() if folder else Path.home()) / ".claude.json"
        try:
            servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers") or {}
        except (OSError, ValueError, AttributeError):
            return None
        for name, entry in servers.items():
            words = entry.get("args") if isinstance(entry, dict) else None
            if str(name).startswith("resumebot") and isinstance(words, list) and "--data" in words[:-1]:
                return str(words[words.index("--data") + 1]) or None
        return None


# --- paths ------------------------------------------------------------------------------------------------------------


def local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def tool_folder(name: str) -> Path:
    """Where this script unpacks Node or uv on Windows (the folders the app's `find_program` also searches)."""
    return local_app_data() / "Programs" / ("nodejs" if name == "node" else name)


def unpack(archive: Path, target: Path, strip: bool) -> None:
    """Unpack a zip into `target` by way of `<target>.new` and a rename, so a bad one leaves nothing. A name that is
    absolute, holds a drive or goes up with `..` refuses the whole archive before anything is written. `strip` drops the
    one folder every entry sits in."""
    staging = target.with_name(target.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    try:
        with zipfile.ZipFile(archive) as zipped:
            for info in zipped.infolist():
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ":" in name or ".." in name.split("/"):
                    raise ValueError(f"the archive holds {info.filename}, outside its own folder")
            for info in zipped.infolist():
                parts = [part for part in info.filename.replace("\\", "/").split("/")[1 if strip else 0:] if part]
                if not parts:
                    continue
                path = staging.joinpath(*parts)
                if info.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(info) as source, path.open("wb") as out:
                    shutil.copyfileobj(source, out)
                if info.external_attr >> 16 & 0o111:  # a script keeps the right to run
                    path.chmod(path.stat().st_mode | 0o111)
        shutil.rmtree(target, ignore_errors=True)
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def shown_command(words: list) -> str:
    """A command as the user can paste it: a word with a space is quoted, and PowerShell calls a quoted program by &."""
    if not WINDOWS:
        return shlex.join(str(word) for word in words)
    shown = [f'"{word}"' if " " in str(word) else str(word) for word in words]
    return " ".join(["&", *shown] if shown[0].startswith('"') else shown)


def default_data_folder() -> Path:
    if WINDOWS:
        return local_app_data() / "resumebot"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "resumebot"


def default_code_folder() -> Path:
    if WINDOWS:
        return local_app_data() / "Programs" / "resumebot"
    return Path.home() / ".local" / "share" / "resumebot-app"


def venv_python(code: Path) -> Path:
    return code / "app" / "backend" / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def venv_home_is_real(code: Path) -> bool:
    """False when the environment's `home` (its pyvenv.cfg) has a link in it, such as uv's junction (the 2026-11-25
    finding: every file access through it leaves kernel memory that is never freed)."""
    try:
        text = (venv_python(code).parent.parent / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return True
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "home" and value.strip():
            home = value.strip()
            return os.path.normcase(os.path.realpath(home)) == os.path.normcase(os.path.normpath(home))
    return True


def resumebot_program(code: Path) -> Path:
    return code / "app" / "backend" / ".venv" / ("Scripts/resumebot.exe" if WINDOWS else "bin/resumebot")


def stack_script(code: Path) -> Path:
    return code / "app" / "scripts" / "local" / "stack.py"


def installed_script(code: Path) -> Path:
    return code / "app" / "scripts" / "local" / "install.py"


def inside(path: Path, folder: Path) -> bool:
    """True when `path` is `folder` or lies under it (resolved, case folded on Windows)."""
    def norm(value: Path) -> str:
        text = os.path.normcase(str(value.resolve()))
        return text.rstrip("\\/")

    one, two = norm(path), norm(folder)
    return one == two or one.startswith(two + os.sep)


def assert_apart(code: Path, data: Path) -> None:
    """The code folder and the data folder never contain each other: replacing the one can never touch the other."""
    if inside(code, data) or inside(data, code):
        raise Fail(USAGE, "look", f"the code folder {code} and the data folder {data} lie inside each other",
                   "name two separate folders with --code and --data")


def safe_remove(path: Path, code: Path, data: Path) -> None:
    """Delete one folder this script made (`<code>-new`, never anything else). The data folder, or any folder holding
    it or lying in it, is refused whatever is asked."""
    allowed = path.name == code.name + "-new" and path.parent == code.parent
    if not allowed or inside(path, data) or inside(data, path):
        raise Fail(SETUP_FAILED, "replace", f"refused to remove {path}",
                   "this script only clears its own <code>-new folder")

    clear_tree(path)


def clear_tree(path: Path, ignore_errors: bool = False) -> None:
    """Delete a folder, read-only files included (git keeps its objects read-only; Windows will not delete those)."""
    def writable(function: Callable[..., object], target: str, _error: object) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    try:
        shutil.rmtree(path, onexc=writable) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=writable)
    except OSError:
        if not ignore_errors:
            raise


# --- the script's own state: log, status file, lock -------------------------------------------------------------------


class Journal:
    """`<data>/install/install.log` (everything, redacted), `install.json` (each step's state, written atomically) and
    the printed lines."""

    def __init__(self, data: Path, host: Host, out: Callable[[str], None] = print,
                 status_file: Path | None = None) -> None:
        self.folder = data / "install"
        self.host, self.out, self.status_file = host, out, status_file
        self.began: dict[str, float] = {}
        self.current_step, self.detail, self.failure = "", "", ""
        self.notes: list[str] = []  #: what needs the user's attention, though the install went through
        self.write = threading.Lock()  #: the status file is written by the main thread and the ticker
        self.current = host.clock()
        self.state: dict = {"steps": {}, "state": "running"}
        try:
            self.state = json.loads((self.folder / "install.json").read_text(encoding="utf-8"))
            self.state["steps"] = {}
            self.state["state"] = "running"
            self.state.pop("action", None)
            self.state.pop("failure", None)
            self.state.pop("recovery", None)
        except (OSError, ValueError):
            pass

    @property
    def log_path(self) -> Path:
        return self.folder / "install.log"

    def log(self, text: str) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            stamp = self.host.now().isoformat(timespec="seconds")
            with self.log_path.open("a", encoding="utf-8", errors="replace") as file:
                file.write(f"{stamp} {redact(text)}\n")
        except OSError:
            pass

    def say(self, text: str) -> None:
        text = redact(text)
        self.out(text)
        self.log(text)

    def save(self) -> None:
        self.state["updated"] = self.host.now().isoformat(timespec="seconds")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            target = self.folder / "install.json"
            temporary = target.with_name("install.json.tmp")
            temporary.write_text(json.dumps(self.state, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(temporary, target)
        except OSError:
            pass
        self.publish()

    def publish(self) -> None:
        """The status file, if one was asked for: whole or not replaced (written beside itself, then moved over). Only
        fixed text goes in it: step names and sentences this script wrote, never a program's own output."""
        if self.status_file is None:
            return
        shown = {"state": self.state.get("state", "running"), "step": self.current_step, "detail": self.detail,
                 "failure": self.failure, "recovery": self.state.get("recovery") or [], "notes": self.notes,
                 "updated": self.host.now().isoformat(timespec="seconds")}
        try:
            with self.write:
                self.status_file.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.status_file.with_name(self.status_file.name + ".tmp")
                temporary.write_text(json.dumps(shown, indent=2), encoding="utf-8")
                os.replace(temporary, self.status_file)
        except OSError:
            pass

    def working(self, text: str) -> None:
        """What the running step is doing now, for the status file only."""
        self.detail = text
        self.publish()

    def begin(self, name: str) -> None:
        """A step starts: its seconds are counted from now."""
        self.began[name] = self.current = self.host.clock()
        self.current_step, self.detail = name, ""
        self.publish()

    def step(self, name: str, state: str, text: str) -> None:
        """Record and print one step's outcome: `done`, `already`, `skipped` or `failed`, with the seconds it took
        (in the status file and the log; the printed line stays as it was)."""
        seconds = round(max(0.0, self.host.clock() - self.began.get(name, self.current)), 1)
        self.detail = redact(text)
        self.state["steps"][name] = {"state": state, "text": redact(text), "seconds": seconds}
        self.save()
        line = redact(f"[{name}] {text}")
        self.out(line)
        self.log(f"{line} ({seconds}s)")

    def waiting(self, action: str) -> None:
        self.state["state"], self.state["action"] = "waiting-for-user", action
        self.save()
        self.say(f"[signin] waiting for you: {action}")

    def resume(self) -> None:
        self.state["state"] = "running"
        self.state.pop("action", None)
        self.save()


class Lock:
    """`<data>/run/install.lock`, created exclusively and holding this process's id. A lock whose process is gone is
    stale and is taken over; a live one refuses the second run (exit 10)."""

    def __init__(self, data: Path, host: Host) -> None:
        self.path = data / "run" / "install.lock"
        self.host = host
        self.held = False

    def take(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding="utf-8").strip())
                except (OSError, ValueError):
                    pid = 0
                if pid and pid != os.getpid() and self.host.pid_alive(pid):
                    raise Fail(BUSY, "lock", f"an install is already running (pid {pid})",
                               "wait for it to finish, then run this again") from None
                self.path.unlink(missing_ok=True)  # stale: its process is gone
                continue
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(str(os.getpid()))
            self.held = True
            return
        raise Fail(BUSY, "lock", "could not take the install lock", f"delete {self.path} if no install is running")

    def release(self) -> None:
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False


# --- the run ----------------------------------------------------------------------------------------------------------


def node_is_new_enough(version: tuple[int, ...]) -> bool:
    """The page's build tools need 22.12 or newer on the 22 line (22 stays the documented major), or 23 and up. The
    launcher (`stack.py`) also accepts 20.19, so nothing this accepts is refused when the app starts."""
    major, minor = (*version, 0, 0)[:2]
    return (major == NODE_MINIMUM and minor >= 12) or major > NODE_MINIMUM


def tag_version(tag: str) -> tuple[int, ...] | None:
    found = re.fullmatch(re.escape(TAG_PREFIX) + r"(\d+(?:\.\d+)*)", tag)
    return tuple(int(part) for part in found.group(1).split(".")) if found else None


def read_env(path: Path) -> dict[str, str]:
    """The KEY=value lines of the settings file, read as `stack.py` reads them (a byte order mark and a comment after
    a value dropped, `export ` and one pair of quotes allowed). A file that cannot be read gives no settings."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return values
    for line in text.splitlines():
        found = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if found:
            quoted = re.match(r"^([\"'])(.*?)\1\s*(?:#.*)?$", found.group(2))
            values[found.group(1)] = quoted.group(2) if quoted else re.sub(r"\s+#.*$", "", found.group(2))
    return values


INSTALL_BACKUP = re.compile(r"install-\d{8}-\d{6}")


def compress_copy(copy: Path) -> Path:
    """The checked database copy, gzipped beside itself as `<name>.gz` (as the app's own backups are), read back to its
    end to prove the file is whole, and the plain copy removed. Raises OSError when the gzip does not read back."""
    packed = copy.with_name(copy.name + ".gz")
    with copy.open("rb") as raw, gzip.open(packed, "wb", compresslevel=6) as out:
        shutil.copyfileobj(raw, out)
    try:
        with gzip.open(packed, "rb") as back:
            while back.read(1 << 20):
                pass
    except (OSError, EOFError) as error:
        packed.unlink(missing_ok=True)
        raise OSError("the compressed copy could not be read back") from error
    copy.unlink()
    return packed


def _plain_size(file: Path) -> int:
    """A database file's size as a plain copy: a gzip's own trailer says how big it was before packing, so a packed
    and a plain backup of one database compare equal."""
    if file.suffix != ".gz":
        return file.stat().st_size
    try:
        with file.open("rb") as packed:
            packed.seek(-4, os.SEEK_END)
            return int.from_bytes(packed.read(4), "little")
    except OSError:
        return file.stat().st_size


def _database_size(folder: Path) -> int:
    return sum(_plain_size(f) for f in folder.iterdir() if f.is_file() and f.name.startswith("resumebot.db"))


def prune_install_backups(kept: Path) -> list[str]:
    """Only the newest installer backup stays: the other `install-<stamp>` folders beside `kept` are deleted once
    `kept` is whole, and only when its database is at least half the size of the one it replaces. Nothing that is not
    an installer backup by name (a nightly or update backup, any other file) is touched, and `kept` never is."""
    if not kept.is_dir():
        return []
    size = _database_size(kept)
    gone = []
    for old in kept.parent.iterdir():
        if old == kept or not old.is_dir() or not INSTALL_BACKUP.fullmatch(old.name):
            continue
        if size * 2 < _database_size(old):
            continue
        clear_tree(old, ignore_errors=True)
        gone.append(old.name)
    return gone


def read_mark(database: Path) -> tuple | None:
    """What the database says about its schema: the migrations it holds and SQLite's schema counter, read through a
    read-only connection so that nothing is written. None when there is no file or it cannot be read."""
    try:
        with contextlib.closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                versions = tuple(row[0] for row in db.execute("SELECT version_num FROM alembic_version"))
            except sqlite3.Error:
                versions = ()
            return versions, db.execute("PRAGMA schema_version").fetchone()[0]
    except sqlite3.Error:
        return None


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


class Install:
    def __init__(self, args: argparse.Namespace, host: Host, out: Callable[[str], None] = print) -> None:
        self.args, self.host = args, host
        # the data folder: --data, then the variable, then the registered doors' --data, then the default
        variable = os.environ.get(DATA_VARIABLE, "").strip() or (host.registry_user_variable(DATA_VARIABLE) or "")
        self.data = Path(args.data or variable or host.registered_data_folder() or default_data_folder()).expanduser()
        self.code = Path(args.code or default_code_folder()).expanduser()
        self.repo = args.repo or os.environ.get(REPO_VARIABLE) or DEFAULT_REPO
        self.bootstrap = (Path(args.bootstrap).expanduser() if args.bootstrap
                          else local_app_data() / "resumebot-bootstrap")
        self.journal = Journal(self.data, host, out, Path(args.status_file).expanduser() if args.status_file else None)
        self.pending_signin = False
        self.lock = Lock(self.data, host)
        self.newest: str | None = None
        self.installed: str | None = None
        self.stopped = False
        self.was_running = False  #: the old app answered when the update began
        self.mark: tuple | None = None  #: what the database said about its schema while the old app was stopped
        self.old: Path | None = None  #: where the old code is kept once it is swapped out
        self.backed_up = False
        self.new_backup: Path | None = None
        self.replacing = False
        self.began = host.clock()
        self.down_since: float | None = None
        self.down_seconds: float | None = None

    # -- helpers --

    @property
    def new_folder(self) -> Path:
        return self.code.with_name(self.code.name + "-new")

    @property
    def env(self) -> dict[str, str]:
        return read_env(self.data / ".env")

    @property
    def app_url(self) -> str:
        return (self.env.get("RESUMEBOT_APP_URL") or DEFAULT_APP_URL).rstrip("/")

    @property
    def engine_url(self) -> str:
        found = re.fullmatch(r"(.*:)(\d+)", self.app_url)
        return f"{found.group(1)}{int(found.group(2)) + ENGINE_OFFSET}" if found else self.app_url

    def child(self, step: str, argv: list[str], cwd: Path | None = None, timeout: float = 900) -> Result:
        """Run a program and log it; the output goes to the log, redacted, and is not printed."""
        self.journal.log(f"run {' '.join(str(part) for part in argv)}")
        # the output goes to the log as it comes, so a hang shows what it was doing; the sign-in's does not (a code or
        # an address that the redaction cannot know is a secret), and keeps its tail logged at the end as before
        self.host.on_line = None if step == "signin" else self.journal.log
        try:
            with self.progress(step):
                done = self.host.run([str(part) for part in argv], cwd=cwd, timeout=timeout)
        finally:
            self.host.on_line = None
        self.journal.log(f"exit {done.rc}" + ("" if done.streamed else f"\n{tail(done.out, 60)}"))
        return done

    @contextlib.contextmanager
    def progress(self, step: str):
        """While a program runs, the status file's detail is renewed every `STATUS_EVERY` seconds and one line every
        `PROGRESS_EVERY` seconds says the step is still working."""
        finished = threading.Event()
        began = self.host.clock()
        wait = min(STATUS_EVERY, PROGRESS_EVERY)
        every, ticks = max(1, round(PROGRESS_EVERY / wait)), 0

        def tick() -> None:
            nonlocal ticks
            while not finished.wait(wait):
                ticks += 1
                spent = format_seconds(self.host.clock() - began)
                self.journal.working(f"{step}: {spent}")
                if ticks % every == 0:
                    self.journal.say(f"[{step}] still working: {spent} so far")

        thread = threading.Thread(target=tick, daemon=True)
        thread.start()
        try:
            yield
        finally:
            finished.set()
            thread.join(2)

    def app_command(self, *words: str, timeout: float = 900) -> Result:
        return self.child(words[0], [resumebot_program(self.code), *words, "--data", self.data], timeout=timeout)

    def stack(self, *words: str, timeout: float = 900) -> Result:
        python = venv_python(self.code)
        if not python.exists():
            python = Path(sys.executable)
        return self.child(words[0], [python, stack_script(self.code), "--data", self.data, *words], cwd=self.code,
                          timeout=timeout)

    def installed_tag(self) -> str | None:
        if not (self.code / ".git").exists():  # a release that came as a zip says its version in its settings
            try:
                text = (self.code / "app" / "backend" / "app" / "settings.py").read_text(encoding="utf-8")
            except OSError:
                return None
            found = re.search(r'^VERSION = "(\d+(?:\.\d+)*)"', text, re.MULTILINE)
            return TAG_PREFIX + found.group(1) if found else None
        found = self.host.run(["git", "-C", str(self.code), "describe", "--tags", "--exact-match",
                               "--match", TAG_PREFIX + "*"], timeout=60)
        text = found.out.strip()
        return text if found.rc == 0 and tag_version(text) else None

    def get(self, url: str, dest: Path) -> None:
        """`Host.download`, tried three times with waits of five and fifteen seconds (not again for a 403 or 404)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        for wait in (*DOWNLOAD_WAITS, None):
            try:
                self.host.download(url, dest)
                return
            except OSError as error:
                if wait is None or getattr(error, "code", 0) in (403, 404):
                    raise
                self.host.sleep(wait)

    def merge_path(self) -> None:
        """The registry's PATH entries, then this process's, each once (a program installed a minute ago is found)."""
        merged: list[str] = []
        for part in [*self.host.registry_path(), *self.host.path.split(os.pathsep)]:
            if part and part.lower() not in (seen.lower() for seen in merged):
                merged.append(part)
        self.host.path = os.pathsep.join(merged)

    def fetch_tool(self, name: str) -> None:
        """Windows: Node or uv from its pinned download into its folder, and onto this run's PATH. Raises OSError (or
        ValueError, BadZipFile) saying why not; a wrong checksum or a bad archive leaves nothing behind."""
        url, checksum = PINNED[(name, ARCH)]
        archive = self.bootstrap / url.rsplit("/", 1)[1]
        try:
            self.get(url, archive)
            if file_hash(archive) != checksum:
                raise OSError("what came down is not the file whose checksum the publisher lists")
            unpack(archive, tool_folder(name), strip=name == "node")
        finally:
            archive.unlink(missing_ok=True)
        self.host.path = os.pathsep.join([str(tool_folder(name)), self.host.path])

    def settings_complete(self) -> bool:
        if not resumebot_program(self.code).exists():
            return False
        if not self.env.get("JOBSEARCH_OWNER"):
            return False
        found = self.child("look", [resumebot_program(self.code), "status", "--for-claude", "--data", self.data],
                           timeout=120)
        # `status` says "not set up" for a missing settings file and "not finished" for an init a stop cut short
        return found.rc == 0 and "not set up" not in found.out and "not finished" not in found.out

    # -- the steps --

    def prelude(self) -> None:
        self.merge_path()
        wanted = ("uv", "node") if github_name(self.repo) else ("git", "uv", "node")  # git reads other repositories
        missing = [name for name in wanted if not self.host.which(name)]
        for name in [name for name in missing if WINDOWS and name != "git"]:
            try:
                self.fetch_tool(name)
                self.journal.say(f"[prelude] fetched {name} into {tool_folder(name)}")
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                self.journal.say(f"[prelude] could not fetch {name} ({error}); trying winget")
                self.host.run(["winget", "install", "--id", WINGET_IDS[name], "-e", *WINGET_OPTIONS.split()],
                              timeout=900)
                self.merge_path()
        missing = [name for name in wanted if not self.host.which(name)]
        if missing:
            raise Fail(PREREQUISITE, "prelude", f"{', '.join(missing)} not found",
                       f"install {', '.join(missing)} ({install_hint(missing)}), then run this again")
        ran = self.host.run(["node", "--version"], timeout=30)
        said = ran.out.strip()
        self.journal.log(f"node --version: {tail(said, 5)}")
        found = re.match(r"v?(\d+)(?:\.(\d+))?", said)
        if ran.rc != 0 or not found:
            raise Fail(PREREQUISITE, "prelude", "node would not run",
                       f"reinstall Node {NODE_MINIMUM}.12 or newer, then run this again")
        if not node_is_new_enough((int(found.group(1)), int(found.group(2) or 0))):
            raise Fail(PREREQUISITE, "prelude", f"Node is older than {NODE_MINIMUM}.12",
                       f"install Node {NODE_MINIMUM}.12 or newer, then run this again")
        self.journal.step("prelude", "done", "uv and Node are there")

    def recover(self) -> None:
        """Finish or undo a swap that a kill left half done: the code folder missing with `-old-` folders beside it."""
        if self.code.exists():
            return
        olds = sorted(self.code.parent.glob(self.code.name + "-old-*"))
        if (self.new_folder / ".install-ready").exists():
            os.replace(self.new_folder, self.code)
            (self.code / ".install-ready").unlink(missing_ok=True)  # the marker is for the swap only
            self.journal.say("[look] finished an interrupted replace: the new code is in place")
        elif olds:
            os.replace(olds[-1], self.code)
            self.journal.say(f"[look] undid an interrupted replace: {olds[-1].name} is back")

    def tag_names(self) -> tuple[list[str], str]:
        """The repository's tag names, and what a failed read said: from GitHub's tags list for a GitHub address (no
        git needed), else, or when GitHub will not say, from `git ls-remote`."""
        name, listed = github_name(self.repo), self.bootstrap / "tags.json"
        if name:
            found: list[str] = []
            try:
                for page in range(1, TAGS_PAGES + 1):
                    self.get(f"https://api.github.com/repos/{name}/tags?per_page=100&page={page}", listed)
                    entries = json.loads(listed.read_text(encoding="utf-8"))
                    found += [entry["name"] for entry in entries]
                    if len(entries) < 100:
                        return found, ""
            except (OSError, ValueError, TypeError, KeyError):
                pass  # rate limited or unreadable: git, if there is any, is asked next
            finally:
                listed.unlink(missing_ok=True)
        if not self.host.which("git"):
            return [], "the list of releases could not be read and git is not installed"
        done = self.host.run(["git", "ls-remote", "--tags", "--refs", self.repo, TAG_PREFIX + "*"], timeout=120)
        return (re.findall(r"refs/tags/(\S+)", done.out) if done.rc == 0 else []), done.out

    def look(self) -> None:
        self.recover()
        self.installed = self.installed_tag()
        names, output = self.tag_names()
        tags = [(tag_version(name), name) for name in names]
        tags = [pair for pair in tags if pair[0]]
        if not tags:
            cause = likely_cause(output)
            raise Fail(SETUP_FAILED, "look", "could not read the newest release from the repository"
                       + (f" ({cause[0]})" if cause else ""),
                       (cause[1] if cause else "check the internet connection") + ", then run this again", output)
        self.newest = max(tags)[1]
        self.check_room()
        if not self.code.exists():  # an installed app may be what holds its ports: that is checked once it is stopped
            self.check_ports()
        self.journal.state["tag"] = self.installed
        self.journal.say(f"[look] data folder {self.data}")
        self.journal.say(f"[look] code folder {self.code}: installed {self.installed or 'none'}, newest {self.newest}")
        self.journal.step("look", "done", "looked")

    def check_room(self) -> None:
        """Before anything changes: enough free space for the download and the build beside the code folder (more for a
        first install, which also fetches the browser build), and for the backup's copy of the database beside the data
        folder. Skipped when the code is already the newest release."""
        if self.installed == self.newest:
            return
        free = self.host.free_bytes(self.code.parent)
        needed = UPDATE_FREE_BYTES if self.code.exists() else REQUIRED_FREE_BYTES
        if free is not None and free < needed:
            raise Fail(SETUP_FAILED, "look", f"only {free / 1024**3:.1f} GB is free beside {self.code}, and the "
                       f"{'update' if self.code.exists() else 'install'} needs about {needed // 1024**3} GB",
                       "free some disk space, or give --code a folder on a bigger drive, then run this again; "
                       "nothing was changed")
        database = self.data / "resumebot.db"
        try:
            size = database.stat().st_size
        except OSError:
            return
        free = self.host.free_bytes(self.data)
        if free is not None and free < size * 2 + (100 << 20):
            raise Fail(SETUP_FAILED, "look", f"only {free / 1024**3:.1f} GB is free beside {self.data}, and the backup "
                       f"of your database needs about {(size * 2 + (100 << 20)) / 1024**3:.1f} GB",
                       "free some disk space, then run this again; nothing was changed")

    def check_ports(self) -> None:
        """The page's and the engine's ports must be the app's own or free. Run where nothing of this app can hold them
        (a first install, or after the old app is stopped): a port held then belongs to another program and would stop
        the new app from starting at the end."""
        for url in (self.app_url, self.engine_url):
            found = re.fullmatch(r".*:(\d+)", url)
            if not found or self.host.health(url):
                continue  # not a port we can read, or the app itself answers on it
            port = int(found.group(1))
            if not self.host.port_free(port):
                after = ("the old app was stopped and its code and data are as they were" if self.stopped
                         else "nothing was changed")
                raise Fail(PREREQUISITE, "stop" if self.stopped else "look",
                           f"port {port} is held by another program, so the app could not start at {url}",
                           f"close that program, or set RESUMEBOT_APP_URL in {self.data / '.env'} to another port, "
                           f"then run this again; {after}")

    def fetch(self) -> None:
        if self.installed == self.newest:
            self.journal.step("fetch", "already", f"already at {self.newest}: nothing to download")
            self.reexec(installed_script(self.code))
            return
        ready = self.new_folder / ".install-ready"
        if not (ready.exists() and ready.read_text(encoding="utf-8").strip() == self.newest):  # else: taken already
            if self.new_folder.exists():
                safe_remove(self.new_folder, self.code, self.data)  # cleared first: a kill may have left it half made
            done = self.download_release()
            if done.rc != 0 or not stack_script(self.new_folder).exists():
                cause = likely_cause(done.out)
                raise Fail(SETUP_FAILED, "fetch", f"could not download {self.newest}"
                           + (f" ({cause[0]})" if cause else ""),
                           (cause[1] if cause else "check the internet connection") + ", then run this again", done.out)
        (self.new_folder / ".install-ready").write_text(self.newest or "", encoding="utf-8")
        self.replacing = True
        self.journal.step("fetch", "done", f"downloaded {self.newest} to {self.new_folder.name}")
        inside_code = inside(SCRIPT, self.code)
        self.reexec(installed_script(self.new_folder), force=inside_code)

    def download_release(self) -> Result:
        """The newest tag into `<code>-new`: the tag's one zip for a GitHub address, else a shallow clone."""
        name = github_name(self.repo)
        if not name:
            return self.child("fetch", ["git", "clone", "--depth", "1", "--branch", self.newest, self.repo,
                                        self.new_folder], timeout=900)
        archive = self.bootstrap / f"{self.newest}.zip"
        try:
            with self.progress("fetch"):
                self.get(f"https://github.com/{name}/archive/refs/tags/{self.newest}.zip", archive)
                unpack(archive, self.new_folder, strip=True)
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            return Result(1, str(error))
        finally:
            archive.unlink(missing_ok=True)
        return Result(0, "")

    def reexec(self, newest_copy: Path, force: bool = False) -> None:
        """Hand over to the newest tag's copy of this script (copied out of the folders it may replace)."""
        if self.args.no_reexec or not newest_copy.exists():
            return
        if file_hash(newest_copy) == file_hash(SCRIPT) and not force:
            return
        self.bootstrap.mkdir(parents=True, exist_ok=True)
        copy = self.bootstrap / "install.py"
        shutil.copyfile(newest_copy if file_hash(newest_copy) != file_hash(SCRIPT) else SCRIPT, copy)
        self.journal.say("[fetch] a newer copy of this script is taking over")
        self.lock.release()
        words = [sys.executable, str(copy), *self.args.argv, "--no-reexec"]
        done = self.host.run(words, timeout=6 * 3600)
        for line in done.out.splitlines():
            self.journal.out(redact(line))
        raise Handover(done.rc)

    def stop(self) -> None:
        if not self.replacing:
            self.journal.step("stop", "already", "already as it should be: the code is current, so nothing is stopped")
            return
        if not self.code.exists():
            self.journal.step("stop", "skipped", "nothing installed yet: nothing to stop")
            return
        self.down_since = self.host.clock()  # the app is down from here until smoke passes
        self.was_running = bool(self.host.health(self.app_url) or self.host.health(self.engine_url))
        self.stopped = bool(self.was_running)  # the stop may have taken parts down: a failure below starts it again
        asked = self.stack("stop", timeout=400)
        for _ in range(STOP_POLLS):
            if not self.host.health(self.app_url) and not self.host.health(self.engine_url):
                self.stopped = True
                self.mark = read_mark(self.data / "resumebot.db")
                self.journal.step("stop", "done", "stopped: nothing answers")
                self.check_ports()
                return
            self.host.sleep(STOP_WAIT)
        raise Fail(NO_BACKUP, "backup", f"the app still answers at {self.app_url}, so the data cannot be copied safely",
                   "close resumebot, then run this again", asked.out)

    def backup(self) -> None:
        database = self.data / "resumebot.db"
        if not self.replacing:
            self.journal.step("backup", "already", "already safe: the code is current, so nothing is replaced")
            return
        if not self.code.exists() or not (database.exists() or (self.data / ".env").exists()):
            self.journal.step("backup", "skipped", "nothing to back up")
            return
        if self.backed_up:
            self.journal.step("backup", "already", "already backed up in this run")
            return
        if self.host.health(self.app_url) or self.host.health(self.engine_url):
            raise Fail(NO_BACKUP, "backup", f"the app still answers at {self.app_url}",
                       "close resumebot, then run this again; nothing was changed")
        stamp = self.host.now().strftime("%Y%m%d-%H%M%S")
        final = self.data / "backups" / f"install-{stamp}"
        target = final.with_name(final.name + ".partial")
        try:
            shutil.rmtree(target, ignore_errors=True)
            target.mkdir(parents=True)
            if database.exists():
                with contextlib.closing(sqlite3.connect(database)) as source, \
                        contextlib.closing(sqlite3.connect(target / database.name)) as copy:
                    source.backup(copy)
                    checked = copy.execute("PRAGMA quick_check").fetchone()
                if not checked or checked[0] != "ok":
                    raise OSError("the copy did not pass PRAGMA quick_check")
                compress_copy(target / database.name)
            for entry in self.data.iterdir():
                if (entry.name in SKIP_IN_BACKUP or entry.name == database.name
                        or entry.name.startswith(database.name + "-")):
                    continue
                if entry.is_dir() and entry.name == "secrets":
                    shutil.copytree(entry, target / entry.name)
                elif entry.is_file() and entry.name == ".env":
                    shutil.copy2(entry, target / entry.name)
            os.replace(target, final)
        except (OSError, sqlite3.Error, shutil.Error) as error:
            shutil.rmtree(target, ignore_errors=True)
            raise Fail(NO_BACKUP, "backup", f"the data could not be copied ({type(error).__name__})",
                       "free some disk space or close programs holding the data folder, then run this again; "
                       "nothing was changed") from error
        self.backed_up = True
        self.new_backup = final  # the older installer backups go only once the smoke test has passed
        self.journal.state["backup"] = str(final)
        self.journal.step("backup", "done", f"backed up the data to {final}")

    def replace(self) -> None:
        if not self.replacing:
            self.journal.step("replace", "already", f"already at {self.installed}")
            return
        old = None
        try:
            if self.code.exists():
                old = self.code.with_name(f"{self.code.name}-old-{self.host.now().strftime('%Y%m%d-%H%M%S')}")
                os.replace(self.code, old)
            self.code.parent.mkdir(parents=True, exist_ok=True)
            os.replace(self.new_folder, self.code)
        except OSError as error:
            if old is not None and old.exists() and not self.code.exists():
                os.replace(old, self.code)
            raise Fail(SETUP_FAILED, "replace", f"could not swap the code folder ({error.strerror or error})",
                       "close programs using the code folder, then run this again; "
                       "the old code was put back") from error
        (self.code / ".install-ready").unlink(missing_ok=True)
        self.old = old
        self.installed = self.newest
        kept = f", the old code is kept as {old.name}" if old else ""
        self.journal.step("replace", "done", f"now {self.newest}{kept}")

    def lock_hash(self) -> str:
        parts = (self.code / "app" / "backend" / "requirements.lock",
                 self.code / "app" / "frontend" / "package-lock.json")
        digest = hashlib.sha256("".join(file_hash(part) for part in parts).encode()).hexdigest()
        return f"{digest[:16]}:{self.installed}"

    def environment_works(self) -> bool:
        python = venv_python(self.code)
        if not python.exists() or not resumebot_program(self.code).exists():
            return False
        if not venv_home_is_real(self.code):  # made through uv's junction: made again from the real folder
            return False
        probe = self.host.run([str(python), "-c", "import pip, sqlite3, sys; print(sqlite3.sqlite_version)"],
                              timeout=60)
        return probe.rc == 0

    def setup(self) -> None:
        if self.environment_works() and self.journal.state.get("setup_hash") == self.lock_hash():
            self.journal.step("setup", "already", "the Python environment and the page are already set up")
            return
        words = ["setup"]
        works = self.environment_works()
        if works and self.journal.state.get("page_hash") == self.lock_hash():
            words.append("--no-page")  # only the environment is broken: leave the built page alone
        if not works:  # missing or half made: uv's Python builds it (the venv's own python.exe cannot delete its venv)
            find = ["uv", "python", "find", "--managed-python", "3.12"]
            found = self.host.run(find, timeout=60)
            if found.rc != 0 or not found.out.strip():  # --no-bin: no links in the user's folders, no PATH to change
                self.child("setup", ["uv", "python", "install", "3.12", "--no-bin"], timeout=900)
                found = self.host.run(find, timeout=60)
            python = found.out.strip().splitlines()[0] if found.rc == 0 and found.out.strip() else ""
            python = os.path.realpath(python) if python else python  # not through uv's junction (2026-11-25)
            if not python:
                raise Fail(SETUP_FAILED, "setup", "uv could not find Python 3.12",
                           "run `uv python install 3.12`, then run this again", found.out)
            done = self.child("setup", [python, stack_script(self.code), "--data", self.data, *words], cwd=self.code,
                              timeout=3600)
        else:
            done = self.stack(*words, timeout=3600)
        if done.rc != 0 or not self.environment_works():
            cause, named = likely_cause(done.out), STEP_NAMES.search(done.out)
            what = "building the Python environment or the page failed"
            if named or cause:
                what = f"{named.group(1) if named else 'building'} failed" + (f" ({cause[0]})" if cause else "")
            raise Fail(SETUP_FAILED, "setup", what,
                       f"{cause[1]}, then run this again (details: {self.journal.log_path})" if cause
                       else f"read {self.journal.log_path}, fix what it names, then run this again", done.out)
        self.journal.state["setup_hash"] = self.journal.state["page_hash"] = self.lock_hash()
        self.journal.step("setup", "done", "set up the Python environment and the page")

    def init(self) -> None:
        if self.settings_complete():
            self.journal.step("init", "already", "already complete: the settings are there")
            return
        if not self.args.owner:
            raise Fail(USAGE, "init", "the settings are incomplete and no owner name was given",
                       "run this again with --owner \"Your Name\"")
        words = ["init", "--owner", self.args.owner]
        if self.args.timezone:
            words += ["--timezone", self.args.timezone]
        done = self.app_command(*words)
        if done.rc != 0:
            raise Fail(SETUP_FAILED, "init", "writing the settings failed", f"read {self.journal.log_path}", done.out)
        self.journal.step("init", "done", "wrote the settings")

    def running_this_version(self) -> bool:
        page, engine = self.host.health(self.app_url), self.host.health(self.engine_url)
        wanted = ".".join(str(part) for part in (tag_version(self.installed or "") or ()))
        return bool(page and engine and page.get("status") == "ok" and engine.get("status") == "ok"
                    and page.get("version") == wanted)

    def start(self) -> None:
        if self.running_this_version():
            self.journal.step("start", "already", "already running this version")
            return
        if self.host.health(self.app_url) or self.host.health(self.engine_url):
            self.stack("stop", timeout=400)  # half up, or an older version: stop first
        done = self.app_command("start", timeout=900)
        if done.rc != 0:
            raise Fail(NO_START, "start", "the app did not start",
                       f"read {self.data / 'logs'} and {self.journal.log_path}", done.out)
        self.journal.step("start", "done", f"started at {self.app_url}")

    def smoke(self) -> None:
        done = Result(1)
        for attempt in range(SMOKE_TRIES):
            done = self.app_command("smoke", "--lanes", timeout=300)
            if done.rc == 0:
                if self.down_since is not None:
                    self.down_seconds = round(self.host.clock() - self.down_since, 1)
                self.journal.step("smoke", "done", "the app and its five lanes answer")
                if self.new_backup is not None:
                    for name in prune_install_backups(self.new_backup):
                        self.journal.log(f"removed the older installer backup {name}")
                return
            if attempt + 1 < SMOKE_TRIES:
                self.host.sleep(SMOKE_WAIT)
        failing = next((line for line in done.out.splitlines() if "FAIL" in line), "a check failed")
        raise Fail(NO_START, "smoke", f"the app is up but a check failed ({failing.strip()})",
                   f"read {self.data / 'logs'} and {self.journal.log_path}", done.out)

    def roll_back(self, step: str) -> list[str]:
        """After a failed update: put the old version back by itself when that is safe, else keep everything and say
        what to run. The database is never restored or overwritten here: only the code folders are renamed, and only
        while the database still says what it said before the swap (the new engine, which migrates it, may not have
        changed it). Lines for the user; none when nothing was stopped (a first install, or a failure before the
        stop)."""
        try:
            return self.put_back(step)
        except Exception as error:  # the failure being reported is the one that matters
            self.journal.log(f"rollback: {type(error).__name__}: {error}")
            return [f"could not check whether the old version can be put back ({type(error).__name__}); "
                    f"read {self.journal.log_path}"]

    def put_back(self, step: str) -> list[str]:
        if not self.stopped:
            return []
        saved = f"your data from before the update is in {self.new_backup}" if self.new_backup else ""
        if self.old is None:  # the old code never left its folder: it only has to run again
            if not self.was_running:
                return []
            self.app_command("start", timeout=900)
            back = bool(self.host.health(self.app_url))
            return ["the old version is running again" if back
                    else "the old version was stopped and did not start again: run `resumebot start`"]
        if step not in ROLLBACK_STEPS:
            return []
        old, code = self.old, self.code
        self.stack("stop", timeout=400)
        for _ in range(ROLLBACK_POLLS):
            if not self.host.health(self.app_url) and not self.host.health(self.engine_url):
                break
            self.host.sleep(STOP_WAIT)
        else:
            return [f"the new version still answers at {self.app_url}, so the old one was not put back: close "
                    f"resumebot, then rename {code.name} to {code.name}-failed and {old.name} to {code.name}"
                    + (f"; {saved}" if saved else "")]
        database = self.data / "resumebot.db"
        now = read_mark(database)
        if now != self.mark or (now is None and database.exists()):  # an unreadable mark is not "unchanged"
            dump = self.new_backup / "resumebot.db.gz" if self.new_backup else None
            restore = shown_command([venv_python(code), code / "scripts" / "restore_local.py", dump or "",
                                     "--data-dir", self.data])
            return ["the update changed the database, so nothing was put back by itself and the app is stopped",
                    f"the old code is {old}" + (f"; {saved}" if saved else ""),
                    f"to go back: run `{restore}`, "
                    f"then rename {code.name} to {code.name}-failed and {old.name} to {code.name}"
                    if dump and dump.exists() else f"the old code is {old}; no database backup was made"]
        failed = code.with_name(code.name + "-failed")  # one failed copy is kept, to look at
        try:
            clear_tree(failed, ignore_errors=True)
            if failed.exists():  # an earlier failed copy that will not go: keep it and name this one apart
                failed = code.with_name(f"{code.name}-failed-{self.host.now().strftime('%Y%m%d-%H%M%S')}")
            os.replace(code, failed)
            os.replace(old, code)
        except OSError as error:
            if not code.exists() and failed.exists():
                with contextlib.suppress(OSError):
                    os.replace(failed, code)
            return [f"could not put the old version back ({error.strerror or error}); nothing was deleted: close "
                    f"programs using the code folder, then rename {code.name} to {failed.name} and {old.name} to "
                    f"{code.name}" + (f"; {saved}" if saved else "")]
        self.installed = None
        lines = [f"the update failed, so the old version is back in {code.name} (the failed one is {failed.name})"
                 + (f"; {saved}" if saved else "")]
        if not self.environment_works():
            lines.append("the old version's environment did not pass its check: run `resumebot doctor`")
        elif self.was_running:
            self.app_command("start", timeout=900)
            lines.append("the old version is running again" if self.host.health(self.app_url)
                         else "it did not start again: run `resumebot start`")
        return lines

    def signin(self) -> None:
        token = self.data / "secrets" / "claude-oauth-token"
        try:
            stored = token.stat().st_size > 0
        except OSError:
            stored = False
        if stored:
            done = self.app_command("signin", timeout=120)  # the command itself skips a good token
            if done.rc == 0:
                self.journal.step("signin", "already", "already signed in")
                return
        self.journal.waiting("approve the sign-in in the browser tab that opened")
        done = self.app_command("signin", timeout=WAITING_LIMIT)
        if done.rc != 0 and (done.rc == 124 or "timed out after 10 minutes" in done.out):
            # not approved in time: everything else is installed, so this is waiting, not failed
            self.pending_signin = True
            self.journal.state["action"] = f"finish with `{SIGNIN_COMMAND}`"
            self.journal.step("signin", "waiting", f"not approved yet: finish with `{SIGNIN_COMMAND}`")
            return
        self.journal.resume()
        if done.rc != 0:
            raise Fail(SIGNIN_FAILED, "signin", "the agents' sign-in did not finish",
                       "run this again and approve the sign-in in the browser tab within ten minutes", done.out)
        self.journal.step("signin", "done", "signed in")

    def attention(self, step: str, what: str, todo: str) -> None:
        """A step that failed without making the install unusable: a note, not a failed install."""
        self.journal.notes.append(f"needs attention: {step}: {what}: {todo}")
        self.journal.step(step, "needs-attention", f"{what}: {todo}")

    def connect(self) -> None:
        done = self.app_command("connect", timeout=300)
        if done.rc != 0:
            self.attention("connect", "could not register the doors with Claude Code",
                           "make sure Claude Code is installed and signed in, then run `resumebot connect`")
            return
        already = "already" in done.out.lower()
        self.journal.step("connect", "already" if already else "done",
                          "the doors are already registered" if already else "registered the doors")

    def shortcut(self) -> None:
        done = self.app_command("shortcut", timeout=120)
        if done.rc != 0:
            self.attention("shortcut", "could not put the shortcut on the desktop", "run `resumebot shortcut`")
            return
        already = "already" in done.out.lower()
        self.journal.step("shortcut", "already" if already else "done",
                          "the shortcut is already on your desktop" if already else "the shortcut is on your desktop")

    def closing(self) -> list[str]:
        """The lines before the last one: the whole run's seconds and its slowest steps, and on an update how long the
        app was down. Recorded in the status file too."""
        total = round(self.host.clock() - self.began, 1)
        self.journal.state["total_seconds"] = total
        steps = self.journal.state["steps"]
        slowest = sorted(((entry.get("seconds", 0), name) for name, entry in steps.items()), reverse=True)[:3]
        slow = ", ".join(f"{name} {format_seconds(seconds)}" for seconds, name in slowest if seconds >= 1)
        lines = [f"took {format_seconds(total)}" + (f"; slowest steps: {slow}" if slow else "")]
        browser = self.page_browser()
        if browser:
            self.journal.state["page_browser"] = browser
            lines.append(f"page browser: {browser}")
        if self.down_seconds is not None:
            self.journal.state["down_seconds"] = self.down_seconds
            lines.append(f"the app was down for {format_seconds(self.down_seconds)} while it was updated")
        return lines

    def page_browser(self) -> str | None:
        """Which browser `stack.py setup` ended on (`run/page-browser`): `Camoufox`, or `Firefox, not Camoufox (why)`;
        None when setup recorded none."""
        try:
            lines = (self.data / "run" / "page-browser").read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        if not lines:
            return None
        if lines[0].strip() == "camoufox":
            return "Camoufox"
        why = f" ({lines[1].strip()})" if len(lines) > 1 and lines[1].strip() else ""
        return f"Firefox, not Camoufox{why}"

    def doctor(self) -> None:
        done = self.app_command("doctor", timeout=300)
        for line in done.out.splitlines():
            self.journal.say(f"[doctor] {line}")
        missing = [line for line in done.out.splitlines() if line.startswith("MISSING")]
        if done.rc != 0 and (not missing or not all(self.explained(line) for line in missing)):
            raise Fail(DOCTOR_FOUND, "doctor", "the check found something missing",
                       "do what the MISSING lines say", done.out)
        self.journal.step("doctor", "done", "ok" if done.rc == 0 else "ok, apart from what is noted above")

    def explained(self, line: str) -> bool:
        """A MISSING line of the doctor that this run already named: the sign-in that is still waiting, or what a
        failed connect or shortcut leaves (Claude Code, the doors, the shortcut)."""
        what = re.match(r"MISSING\s+(.*?):", line)
        name = what.group(1) if what else ""
        if self.pending_signin and name == "agents sign in":
            return True
        noted = {note.split(": ")[1] for note in self.journal.notes}
        return ((("connect" in noted) and (name.startswith("Claude Code") or name.startswith("resumebot-")))
                or (("shortcut" in noted) and name == "desktop shortcut"))


class Handover(Exception):
    """A newer copy of this script ran the install; its exit code is ours."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def format_seconds(seconds: float) -> str:
    """`42s`, `3m05s`, `1h02m`."""
    whole = int(round(seconds))
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m{whole % 60:02d}s"
    return f"{whole // 3600}h{whole % 3600 // 60:02d}m"


def tail(text: str, lines: int) -> str:
    return "\n".join(text.splitlines()[-lines:])


def parser() -> argparse.ArgumentParser:
    ask = argparse.ArgumentParser(
        prog="install.py",
        description="Install, finish or update resumebot; every step looks first and skips what is already done.")
    ask.add_argument("--owner", help="the name the roles are kept under (only needed when the settings are missing)")
    ask.add_argument("--timezone", help="an IANA zone such as America/New_York (default: this machine's)")
    ask.add_argument("--data", help=f"the data folder (default {DATA_VARIABLE}, else the user's own folder)")
    ask.add_argument("--code", help="the code folder (default %%LOCALAPPDATA%%\\Programs\\resumebot)")
    ask.add_argument("--repo", help=f"where to download from (default {REPO_VARIABLE}, else the project's repository)")
    ask.add_argument("--bootstrap", help="where a newer copy of this script is kept while it runs")
    ask.add_argument("--status-file", help="keep a small JSON file here saying what the install is doing now")
    ask.add_argument("--no-reexec", action="store_true", help="do not hand over to a newer copy of this script")
    return ask


def line_buffered() -> None:
    """A pipe is block-buffered, so every line would arrive at the end: send each line as it is printed."""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.reconfigure(line_buffering=True)  # type: ignore[union-attr]


def main(argv: list[str] | None = None, host: Host | None = None, out: Callable[[str], None] = print) -> int:
    line_buffered()
    words = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser().parse_args(words)
    except SystemExit as stop:
        return USAGE if stop.code not in (0, None) else OK
    args.argv = words
    host = host or Host()
    install = Install(args, host, out)
    current = "start-up"
    host.keep_awake()
    try:
        assert_apart(install.code, install.data)
        install.data.mkdir(parents=True, exist_ok=True)
        install.lock.take()
        for name in STEPS:
            current = name
            install.journal.begin(name)
            getattr(install, name)()
        if install.pending_signin:
            install.journal.state["state"] = "waiting-for-user"
        else:
            install.journal.state["state"] = "done-with-notes" if install.journal.notes else "done"
        for line in install.closing():
            install.journal.say(line)
        for note in install.journal.notes:
            install.journal.say(note)
        install.journal.save()
        install.journal.say("resumebot is installed and answering at " + install.app_url
                            + (f"; finish the sign-in with `{SIGNIN_COMMAND}`" if install.pending_signin else ""))
        return OK
    except Handover as other:
        return other.code
    except Fail as problem:
        undone = install.roll_back(problem.step)
        install.journal.state["recovery"] = [redact(line) for line in undone]
        install.journal.state["state"] = "failed"
        install.journal.state["failure"] = install.journal.failure = redact(str(problem))
        install.journal.step(problem.step, "failed", str(problem)) if problem.step in STEPS else install.journal.save()
        install.journal.log(tail(problem.detail, 40))
        out(redact(str(problem)))
        for line in undone:
            out(redact(line))
        out(f"details: {install.journal.log_path}")
        return problem.code
    except BaseException as error:  # also an interrupt: the old app must not be left stopped and "running" forever
        code = UNMAPPED.get(current, SETUP_FAILED)
        problem = Fail(code, current, f"it stopped on an unexpected {type(error).__name__}",
                       f"read {install.journal.log_path} and run this again, or report the log",
                       traceback.format_exc())
        undone = install.roll_back(current)
        install.journal.state["recovery"] = [redact(line) for line in undone]
        install.journal.state["state"] = "failed"
        install.journal.state["failure"] = install.journal.failure = redact(str(problem))
        try:
            install.journal.step(current, "failed", str(problem)) if current in STEPS else install.journal.save()
        except Exception:
            pass
        for report in (lambda: install.journal.log(problem.detail), lambda: out(redact(str(problem))),
                       *(lambda line=line: out(redact(line)) for line in undone),
                       lambda: out(f"details: {install.journal.log_path}")):
            try:  # the data folder itself may have failed: the log and the screen are best effort
                report()
            except Exception:
                pass
        return code
    finally:
        install.lock.release()


if __name__ == "__main__":
    sys.exit(main())
