# Install

resumebot installs on Windows 10 and 11, and on macOS (community-tested), for one user, with no administrator account needed and no permission prompt on Windows. Your own Claude Code does the
install by following a skill; this page says what it does, where everything goes, and how to check it.

## What you need

- Claude Code, installed and signed in, on a paid Claude subscription.
- A Windows or macOS account of your own. The install touches only your user's folders and settings.
- `uv` (with its own Python 3.12) and Node 22.12 or newer. On Windows the install fetches what is missing itself: each is a
  download from the publisher whose checksum is held in the script (read from the publisher's own checksum page),
  unpacked into its own folder under `%LOCALAPPDATA%\Programs`, with no installer, no permission prompt and no change to
  your PATH or registry. If a Node download fails it tries `winget`. Git is not needed on Windows for a repository on
  GitHub; the release comes as one zip. On a Mac it uses Homebrew (`brew install uv node git`); install Homebrew yourself
  first if it is missing.
- Keep the computer plugged in or the lid open while it installs: a first install takes several minutes.

The app uses uv's own Python and no other. A Python from python.org, the Store or the system can carry an older SQLite
with a known bug that can damage a database, and the install refuses to go on with one.

## The two routes

**The plugin.** In Claude Code:

```
/plugin marketplace add EricWurth/resumebot
/plugin install resumebot-setup@resumebot
```

Then say `set up resumebot`.

**A clone.** In a terminal:

```
git clone https://github.com/EricWurth/resumebot
cd resumebot
claude
```

Then say `set up resumebot`. [`AGENTS.md`](../AGENTS.md) sends Claude to the same skill. The clone is only the place Claude
reads the instructions from; the app is installed at a release tag in its own folder, never from the clone or a branch.

## What the install does, in order

The install is one script, `install.py` (in `app/scripts/local/`, run with `uv run --python 3.12 --no-project`). On
Windows the skill starts it with one command, `bootstrap.ps1` (in the skill's `scripts` folder), from any shell, including one inside the
Claude desktop app. That app gives the programs it starts a private copy of your AppData, so an install run there would
land where the real app never looks. `bootstrap.ps1` therefore registers a one-off Windows task, `resumebot-install`, for
your own user; Windows starts it outside the desktop app, it gets uv and Python 3.12 (uv from a pinned, checksum-checked
download), downloads the newest release's `install.py` and runs it, and the task always removes itself at the end. The
install's progress is `%USERPROFILE%\.resumebot\install\status.json`, which the skill reads and your Claude shows at
the start of a session while the install is running, waiting for you or failed. It holds fixed text only: no name, address
or token. If this PC does not allow the task, the skill runs `bootstrap.ps1 -Direct` in a terminal outside the desktop
app instead. On a Mac the skill runs `install.py` itself. The skill
([`plugins/resumebot-setup/skills/install-resumebot/SKILL.md`](../plugins/resumebot-setup/skills/install-resumebot/SKILL.md))
asks you one question (your name), runs the script and tells you the one thing it needs. Claude runs every command
itself; you never type or paste one. Your only actions are: answer one question up front (the name your roles are kept
under), approve the sign-in in the browser tab that opens, and restart Claude Code. `install.py --help` lists its options
(`--owner`, `--timezone`, `--data`, `--code`, `--repo`, `--bootstrap`, `--status-file`, `--no-reexec`).

**What you agree to.** A first install needs about 3 GB of free disk space (an update about 1 GB; it checks first and changes nothing if there
is less) and downloads at least 0.5 GB, the page browser (Camoufox) being about 490 MB of it. The app is put in its own folders and started, and a Windows task starts it
once at each sign-in. **resumebot** goes on your desktop, and two doors, `resumebot-owner` and `resumebot-browser`, are
added to your Claude Code. An update backs up your data, stops the app, replaces the code and starts it again: the app
is down for a few minutes, and a night's read in flight is cut. Your data stays.

Every step looks first. Done and working: it says `already` and skips. Present but broken: it repairs only that piece.
Missing: it does it. So the same run installs, finishes an install that stopped half way and updates. A second run on a
finished install changes nothing under the code folder or the data folder.

| # | Step | What it does |
|---|---|---|
| 1 | prelude | rebuild PATH, find uv and Node 22.12 or newer (git too for a repository not on GitHub); fetch a missing Node or uv on Windows (pinned, checksum checked), else list what is missing and stop |
| 2 | look | find the data folder, the code folder, the installed release and the newest `app-v<version>` tag |
| 3 | fetch | when the code is not the newest release, download it once next to the old copy (a GitHub release as one zip, no git); the app keeps running |
| 4 | stop, backup | only when the code is replaced: stop the app, then copy the database (checked), `.env` and `secrets\` to `backups\` in the data folder; if that fails nothing has changed |
| 5 | replace | the old code folder is set aside as `-old-<time>`, the new one takes its path; the data folder is never touched |
| 6 | setup | `stack.py setup` (Python environment, locked packages, the page build) unless the environment already answers; refuses an unsafe SQLite |
| 7 | init | `resumebot init`, only when the settings are incomplete |
| 8 | start, smoke | `resumebot start` unless this version already runs, then `resumebot smoke --lanes` |
| 9 | connect | `resumebot connect`: register the app's two doors with your Claude Code (if that fails the install goes on and says so at the end) |
| 10 | shortcut | put **resumebot** on your desktop (`resumebot.lnk` on Windows, `resumebot.command` on macOS; the same) |
| 11 | signin | `resumebot signin` unless a token is stored: a browser tab asks you to approve; that is all you do ([`connect-claude.md`](connect-claude.md)). Not approved in ten minutes: the install ends as `waiting-for-user`, exit 0, and you finish with `resumebot signin` |
| 12 | doctor | `resumebot doctor`: one line per piece |

Progress is in `install\install.json` in the data folder (each step's state, and `waiting-for-user` with the one action
needed) and `install\install.log` (the same lines with the tail of any child's output, tokens removed). A failure is one
sentence, `<step>: <what failed>: <what to do>`, and an exit code: 3 a program is missing, 4 the data could not be backed
up (nothing changed), 5 setup failed, 6 the app would not start, 7 sign-in failed, 9 `doctor` found a problem it was not
already told about, 10 another install is running. Run the script again after fixing it. A door or the shortcut that
could not be made, and a sign-in not yet approved, are not failures: the script exits 0 and says what to finish.
`--status-file <path>` keeps a small JSON file (`state`, `step`, `detail`, `failure`, `recovery`, `notes`) that is
renewed every two seconds while a step runs (`recovery` is the lines that say what the install did to put the old
version back after a failed update, empty otherwise); `state` is `running`, `waiting-for-user`, `done`,
`done-with-notes` or `failed`. While it runs the script asks Windows not to sleep the PC.

After the script, the skill has you restart Claude Code (in the desktop app, close and open the whole app) and runs
`resumebot doctor` once. For the getting-started agent, `resumebot project` then writes three helper agents (career coach,
master resume help, network-profile draft) into your project folder, and the restart loads the doors and the helper agents;
onboarding takes over ([`onboarding.md`](onboarding.md)). The script times itself: `install.json` holds the seconds of each step, `install.log` has them beside each line, a long
step says "still working" about every ten seconds, and the last lines give the total, the slowest steps, the browser the
page runs in and, on an update, how long the app was down. No time is promised here: a first install is several minutes,
mostly downloads (the page browser alone is about 490 MB) and the one-time build of the page.

The project folder is your own: start Claude Code in an empty folder and say `get me started` (the setup plugin's
`getting-started` agent follows these steps for you). The app is not in that folder; it is in the two folders below.
`resumebot project [folder]` refuses the app's own folders, writes only `.claude/agents/` in the folder, and never
changes a helper file that is already there.

When an update fails, the install puts the old version back and keeps the failed copy beside it as `<code>-failed`
(git's read-only files in an older failed copy no longer get in the way; one that cannot be cleared is kept and the new
one is named `<code>-failed-<date>-<time>`). The install's lines now appear as they happen, even when another program
reads them through a pipe. If the page or the engine ends three times in a row soon after it starts, `resumebot start`
and `stack.py start` stop waiting at once and name the program and its log, instead of waiting the full 300 seconds; a
slow start that never crashes still gets the full wait.

You may see coloured text and a warning about a large page file while the page builds. Both are harmless.

The install never starts the app from inside the Claude session, because an app started there stops when Claude updates
or closes. It never reads or asks for your token: the sign-in window reads it off its own screen and stores it without passing it through Claude.

## When the app works

A new install runs everything the schedule starts, and only that, between 1 and 7 AM every day (the grids on Search
Settings, then Schedule: one 7 x 24 table of hours for each scheduled mission). Reading boards, the scout and the browser
queue start there; research and analysis may work at any hour; the mail is read at 5 AM and 5 PM; opening your apply tabs
is off until you tick a cell. Nothing wakes the computer, and an hour it was asleep is not made up, so tick the hours it is
awake. What you start yourself (Run now, Wake up, Launch) runs at any time, and the "Pause search activity" button under
the grids holds everything the schedule runs until you press Resume (docs/PRD.md 25.14).

## The Camoufox browser

The page browser is Camoufox, a privacy-focused Firefox. It is not packaged with the app: no release carries its
binary, and the install fetches it from its upstream release (the owner, 2026-11-20: "we aren't packaging it with our
build. Our build instructions should include where to find it and what version specifically").

| What | Value |
|---|---|
| Python package | `camoufox` 0.5.9 (in the app's locked dependencies) |
| Browser build | `official/152.0.4-beta.31` (the package's own default, 158.0.1-beta.41, does not start on this Windows) |
| Source | https://github.com/daijro/camoufox/releases/tag/font-bundle-v1, asset `camoufox-152.0.4-beta.31-win.x86_64.zip` (493,147,697 bytes) |
| sha256 | `ed63ea51d2a07f99bacdae0f43b9ff5518bfc9ac2f15d84e2251fe06c7141e81` |
| Put at | `%LOCALAPPDATA%\camoufox\camoufox\Cache\browsers\official\152.0.4-beta.31-ed63ea51` (938 MB unpacked) |

On macOS the two Mac archives of the same release are pinned the same way, by architecture. Mac builds (same release, same package pin): `camoufox-152.0.4-beta.31-mac.arm64.zip` (312,722,182 bytes, sha256 `7b8d12d61de9a9fbd3ce9c034399ba5307e44f4d8951873cc53ad39d20957737`) and `camoufox-152.0.4-beta.31-mac.x86_64.zip` (319,891,561 bytes, sha256 `4a6f02ffc1992a41306b00851fc0ef339ff555c92a547fe865690f89b58d8840`); the package picks the one for the machine's architecture.

Step 6 (`stack.py setup`) already fetches it when it is missing and checks that the installed build records the
pinned sha256 of the system. To get it by hand, with the app environment's Python and outside the Claude desktop
app (its AppData writes are virtualised): `app\backend\.venv\Scripts\python.exe -m camoufox fetch official/152.0.4-beta.31` (`app/backend/.venv/bin/python` on macOS), then run setup again to check it.

If Camoufox is not usable (no pinned build for the system, as on Linux; the build missing or recording another checksum; a fetch that fails; or a launch that fails), the page browser runs on Playwright's own Firefox, never Chrome (the owner, 2026-12-11). Setup then prints one line saying so and why and installs it with `python -m playwright install firefox`; the window is visible, its profile is `page-profile-firefox` beside `page-profile`, and WebRTC is off. The engine log names the browser in use at each start. More: [`local-instance.md`](local-instance.md).

## Where everything goes

| What | Where |
|---|---|
| The app's code (replaced at an update) | `%LOCALAPPDATA%\Programs\resumebot` |
| Your data (never replaced) | `%LOCALAPPDATA%\resumebot` |
| Resumes and cover letters it builds | The folder you name on Document Creation Rules, one folder per role (made on the first save) |

On macOS the code is in `~/.local/share/resumebot-app`, the data in `~/.local/share/resumebot`, and the `resumebot` command at `~/.local/share/resumebot-app/app/backend/.venv/bin/resumebot`.
Wherever this page writes a Windows path, read the macOS one.

The data folder holds `.env` (your name, time zone, the database address and a few settings), `resumebot.db` (the
database, one SQLite file), `secrets\` (the doors' tokens and the agents' sign-in), `logs\`, and the page browser's own profile. The two folders are separate: neither is inside the other.

The page listens on `127.0.0.1:8430`, this machine only; the engine behind it is on 8530. To use another port, set
`RESUMEBOT_APP_URL` in the data folder's `.env` (the engine takes that port plus 100). `stack.py start` tests every port the install will use (the page's, the engine's, their UDP notice ports, the five lanes' and, if the stack runs its own Postgres, its port); when one is taken it stops and says which port, what holds it and which setting moves it. `stack.py setup` binds no port. The install script checks the page's and the engine's ports before it stops or replaces anything, and says so when another program holds one.

`resumebot init` sets `RESUMEBOT_DATA_DIR` to the data folder for your user, so later commands find it in a new terminal.
Until then, every command also takes `--data "<data folder>"`.

## Checking it

The `resumebot` command is in the app's environment, at
`%LOCALAPPDATA%\Programs\resumebot\app\backend\.venv\Scripts\resumebot.exe`. It is on your PATH only if the install put
it there; if it is not, call it by that full path. Add `--data "<data folder>"` if you did not set `RESUMEBOT_DATA_DIR`.

```
resumebot doctor
resumebot status
```

**`doctor`** prints one line for each piece, `ok` or `MISSING` with what to do, and exits 1 if anything is missing:

| Line | What it checks |
|---|---|
| Claude Code is installed | it can find `claude`, on the PATH or where Windows installs put it |
| Claude Code is signed in | `claude auth status` succeeds |
| agents sign in | a token is stored (`resumebot signin`); until that step this line is `MISSING` |
| Node is there | Node 22.12 or newer |
| SQLite is clear of the WAL-reset bug | the version is a safe one |
| settings | the data folder has its `.env` |
| the app answers | the page answers at its address |
| `resumebot-owner`, `resumebot-browser` | each door answers, and your Claude Code has it registered at this install's address |

The last line, `logs`, is not a check: it names the logs folder (`<data folder>\logs`) and the newest `page`, `engine` and
`supervisor` log file in it, by name only.

**When something fails**, send the last 200 lines of `page.log`, `engine.log` and `supervisor.log` from that folder, and
read them yourself first. They hold folder paths, which include your Windows user name. The app never writes tokens or
your resume text to them.

A door line that says "your Claude Code does not have it" means `resumebot connect` has not run yet: run it. One that says
your Claude Code has it registered at a different address means it points at another install: run `resumebot connect`
for this one.

**`status`** says where onboarding stands, in plain lines, and always exits 0. `resumebot status --for-claude` prints the
same lines; it changes nothing. A fresh install reads like this:

```
resumebot 1.193.0
install: set up at <data folder>
app: running at http://127.0.0.1:8430
resume: not imported yet
tracker: not imported (optional: only if they have one)
employer list: not imported (optional: only if they have one)
targets: not set yet
first search: not run yet
mail: not connected
next: import the master resume (...)
```

The `next:` line names the first step still to do. If the app is not running it says so and how to start it.

In your project folder, `.claude/agents/` should hold `career-coach.md`, `master-resume-help.md` and
`profile-draft.md`. To take a newer copy of one after an update, delete your file and run
`resumebot project` again.

`stack.py status` and `stack.py smoke --lanes` (see [Starting and stopping](#starting-and-stopping)) say what is running and run read-only
checks of the app and the five agent lanes.

## Starting and stopping

Double-click **resumebot** on the desktop (`resumebot shortcut` makes it; Windows and macOS). It starts the app if it
is not running, waits until it answers, and opens the page in your default browser; if the app already runs it only
opens the page. On Windows it opens no console window; on macOS the file is a shell script, `resumebot.command`, and
Finder runs it in a Terminal window you can close afterwards. Pin it to the taskbar or the Start menu if you like. If it fails, the reason is written
to `logs\open.log` in the data folder.

After a restart the app starts itself once, when you sign in (the owner, 2026-12-10): `resumebot start` registers its start
task, `resumebot-start`, with one sign-in trigger for your Windows account (nothing repeats and nothing watches; if the
app is already up, the sign-in start does nothing). `resumebot start` also starts the app and the five lanes now, outside
the Claude session, and waits until the app answers; `resumebot smoke --lanes` runs the read-only checks. An older install that had the
old `resumebot` sign-in task (the removed `autostart` verb) has it removed the next time `resumebot start` or `resumebot shortcut` runs.

**The watch task (removed 2.54.0).** 2.53.0 registered a second scheduled task, `resumebot-start-watch`, that ran `stack.py revive` every 5 minutes to start the supervisor again. The owner ruled it circular on 2026-12-04 ("Adding a watcher to watch the watcher"; the answer to a supervisor that ends is a crash log that says why, then a fix for that). `resumebot start` and `resumebot open` no longer register it, `stack.py revive` and the files `run\wanted-down` and `run\last-mode` are gone, and `resumebot start` and the desktop shortcut's setup remove one that a 2.53.0 install left for this data folder (never another install's). This changed install code, so the release is rehearsed from scratch (docs/qa.md).

Two installs on one PC (a second data folder) do not take over each other: the start task `resumebot-start` and the desktop
shortcut `resumebot.lnk` are machine-wide, so an install whose task or shortcut already starts another data folder leaves
it as it is and makes its own beside it, `resumebot-start-<tag>` and `resumebot-<tag>.lnk`. A single install keeps the plain names.

`stack.py` is the app's own launcher. Run it with the app's own Python, and name the data folder every time:

```
cd %LOCALAPPDATA%\Programs\resumebot
app\backend\.venv\Scripts\python.exe app\scripts\local\stack.py --data "%LOCALAPPDATA%\resumebot" start
```

| Command | What it does |
|---|---|
| `start` | starts the page, the engine and the five lanes in the background, with no window, and returns when `/health` answers |
| `start --hold` | the same, with the scheduled searches and the lanes off: the page works, nothing runs by itself |
| `stop` | stops the lanes, then the engine, then the page |
| `status` | says what is running, and what `/health` says |
| `smoke` | read-only checks of the running app; `smoke --lanes` checks the five lanes too (use plain `smoke` on a held app) |
| `run` | like `start`, in this window, until Ctrl+C |

Start the app with the desktop shortcut or `resumebot start`, not with `stack.py start` from inside a Claude session: an
app started there stops when Claude updates or closes.

The programs' logs are in `logs\` in the data folder: `page.log`, `engine.log`, `supervisor.log`, `lanes.log` and
`open.log`. A log over 10 MB is set aside, and three are kept.

The page is at `http://localhost:8430`. A start refuses and says so if something already answers at the page's or the
engine's address (8430 and 8530 unless you changed the port).

## Updating, finishing, installing: one flow

There is one flow for a fresh install, for an install that stopped half way and for an update to a newer release. Say
`set up resumebot` (or `update resumebot`) to Claude; it runs the install script, which never stops at an existing
install. The code folder holds nothing of yours, so it is replaced, never repaired, and only when it is not already the
newest release; the data folder holds your work, so it is never deleted, overwritten or renamed. The steps are the table
above. You are asked only for what is missing: your name on a fresh install, the sign-in approval when the agents are
not signed in. If the script is interrupted, run it again: it picks up where it stopped. The backups in `backups\` are
yours to delete when you are happy with the update.

To go back after an update, stop the app (`stack.py --data "<data folder>" stop`) and put the database back with
`scripts\restore_local.py`, run from the code folder with the app's own Python:
`app\backend\.venv\Scripts\python.exe scripts\restore_local.py "<data folder>\backups\install-<stamp>\resumebot.db.gz"
--data-dir "<data folder>"`. The installer's backup is compressed (`resumebot.db.gz`), so copying it over `resumebot.db`
would leave an unreadable file; the tool unpacks and checks it, and sets the current database aside beside it as
`resumebot.db.before-restore-<time>` (kept, never deleted). The backup folder also holds `.env` and `secrets\`, which an
update does not change. The older code is the `resumebot-old-<time>` folder beside the code folder: rename the current one
away and that one back to `resumebot`, then run `stack.py --data "<data folder>" setup` from it. Restore the database and
the code together; an older app has not been tried against a database a newer one migrated. The script keeps only the
newest installer backup, and deletes the older ones only after the new version has passed its smoke test. Between updates,
`scripts\backup_local.py --data-dir "<data folder>"` (run from the code folder with the app's own Python) makes a compressed database backup of its own in `backups\` in the data folder (the app makes one itself after each night's run and keeps 7 days; both are settings in Agent Settings, under Backups).

## Removing it

1. Stop the app: `stack.py --data "<data folder>" stop`.
2. Delete **resumebot** from your desktop.
3. Remove the two doors from Claude Code:

   ```
   claude mcp remove resumebot-owner --scope user
   claude mcp remove resumebot-browser --scope user
   ```

4. Delete the code folder, the data folder and the packet folder you named. The data folder holds your work: your master
   resume, every role and your settings. Keep a backup if you may come back.
5. If you or the install set `RESUMEBOT_DATA_DIR` or added the app's folder to your user PATH, remove those in Windows'
   environment variables settings.
6. If you added the plugin, remove it: `/plugin uninstall resumebot-setup@resumebot`.

`stack.py` is `%LOCALAPPDATA%\Programs\resumebot\app\scripts\local\stack.py`, run with the app's own Python,
`%LOCALAPPDATA%\Programs\resumebot\app\backend\.venv\Scripts\python.exe`.
