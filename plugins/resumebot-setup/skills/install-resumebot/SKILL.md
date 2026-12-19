---
name: install-resumebot
description: Install the resumebot app on this computer, finish an install that stopped half way, or update it to the newest release, and connect it to this Claude Code. Use when the user says "set up resumebot", "install resumebot", "update resumebot", "connect resumebot", or when the session-start status says resumebot is not installed, not set up or not running.
---

# Set up resumebot (install it, finish it, or update it, and connect it)

One script does the whole install: `install.py`, kept in the app's repository at the newest release tag. It looks before
every step and skips what already works, so the same run does a fresh install, finishes one that stopped half way and
updates an old one. It backs up the data before it replaces the code, never deletes the data folder, registers the two
doors with this Claude Code, puts **resumebot** on the desktop and ends with the app's own check. **You run every
command yourself and never give the user a command to type or paste.** Never print a token or a password.
Never stop at "already installed": run it; it says what is already done.

## What the user does

Ask one question, in one message that also says the plan (this is the only thing the user is asked before it starts):

> I will install resumebot on this computer. Your roles are kept under your name: what name should I use? (Skip the
> question when this is an update: it keeps the name.) It needs about 3 GB of free disk space (an update about 1 GB) and
> takes about 4 minutes; most of that is downloads, including a 490 MB page browser. It puts the app in its own folders,
> registers a Windows task that starts it each time you sign in, puts **resumebot** on your desktop and adds two doors
> to this Claude Code. Keep the computer plugged in or the lid open while it runs. At the end you approve one sign-in in
> a browser tab and restart Claude Code.

An update (the app is installed) backs up the data first, stops the app, replaces the code and starts it again: say that
the app is down for a few minutes and a night's read in flight is cut. Their data stays. Default the name from `git config
user.name` if that gives one, and offer it. The name goes into a command line, so it may hold only letters, digits,
spaces, `.`, `'` and `-`: ask for a plainer one otherwise. The answer is the go-ahead.

Then only these things are left for the user: approve the sign-in (only if the agents are not signed in yet), and
**restart Claude Code** at the end. To start the app later, double-click **resumebot** on the desktop.

| What | Where (Windows; macOS in brackets) |
|---|---|
| The app's code | `%LOCALAPPDATA%\Programs\resumebot` [`~/.local/share/resumebot-app`] |
| The user's data | the user variable `RESUMEBOT_DATA_DIR` if set, else `%LOCALAPPDATA%\resumebot` [`~/.local/share/resumebot`] |
| The install's progress file | `%USERPROFILE%\.resumebot\install\status.json` |

## 1. The repository address

Find it, in this order, and call it `$REPO` (skip a step whose program is not installed):

1. **The folder Claude was started in,** if it is a git clone whose origin serves resumebot (it has `AGENTS.md` and
   `plugins/resumebot-setup`): the output of `git remote get-url origin` there. If `git ls-remote --tags --refs "<that
   address>" 'app-v*'` lists no tag, go on to 2.
2. **The marketplace this plugin came from:** `claude plugin marketplace list`, the source of the one holding
   `resumebot-setup` (`owner/repo` means `https://github.com/owner/repo`); else `~/.claude/plugins/known_marketplaces.json`.
3. Only if both fail, ask the user.

On Windows pass only an `https://github.com/<owner>/<name>` address as `$REPO`: turn an origin in SSH form (user, host,
then `:owner/name.git`) into that form first.

## 2. Windows: one command, then watch

Run this once, from any shell (the desktop app's too). It returns in a few seconds; `<skill folder>` is this skill's own
folder (the one that holds this file), and `<name>` may be left out on an update:

```
powershell -NoProfile -ExecutionPolicy Bypass -File "<skill folder>\scripts\bootstrap.ps1" -Repo "<repo address>" -Owner "<name>"
```

Exit 2 means the name or address was refused (see the name rule above): ask again.

It starts the install as a Windows task of the user's own, outside the desktop app (the app gives what it starts a
private copy of AppData, so an install run inside it would land where the real app never looks), and the task removes
itself at the end. Exit 0 says it started (or is already running). **Exit 3 means this PC would not run the task**
(its first line says why): say so in one sentence, then run the same command with `-Direct` added in the terminal panel
(`run_in_terminal`), outside the desktop app, and watch it the same way.

Then read `%USERPROFILE%\.resumebot\install\status.json` about every 8 seconds, with the longest timeout the tools
allow, until the install has ended (see the list below). It has `state`, `step`, `detail` (what the step is doing, renewed every few
seconds), `failure`, `recovery` and `notes`. Say one short line each time `step` or the meaning of `detail`
changes, never the same thing twice, and nothing secret: the file holds fixed text only, and you never read
`secrets/claude-oauth-token`,
never ask for a token and never let the user paste one into this chat. A first install is several minutes; the
install's own log is `install/install.log` in the data folder.

- **`running`:** keep watching.
- **`waiting-for-user`, step `signin`:** the install is still going, so keep watching. Tell the user one sentence:
  approve the sign-in in the browser tab that opened.
- **`waiting-for-user`, any other step:** the install has ended, installed with only the sign-in left (the ten minutes
  passed, or the tab was never approved): say "finish it with `resumebot signin`" and run `<code folder>\app\backend\.venv\Scripts\resumebot.exe signin --data
  "<data folder>"` yourself in the terminal panel when they are ready. If the user says no tab opened and gives a code
  from the page, run the same with `--code <code>`. Go on to step 4.
- **`done` or `done-with-notes`:** `notes` are lines of the form `needs attention: ...` (a door or the shortcut could not
  be made); say them in plain words. Go on to step 4.
- **`failed`:** `failure` is one sentence of the form `<step>: <what failed>: <what to do>`. Say it in plain words, do
  what it says, and run the command again: every step looks first, so a second run picks up where the first stopped.
  After a failed update the install puts the old version back by itself when that is safe and says so in `recovery`
  (a list of lines; `failure` is the sentence about what failed); tell the user what `recovery` says, and about
  their backup.

If the data folder `%LOCALAPPDATA%\resumebot` does not exist but `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Local\resumebot`
does, say once that an earlier install went into a private copy the app cannot see, that this one makes a new one in the
real place, and that the old copy can be deleted when they are happy.

## 3. macOS: the script itself

There is no task and no bootstrap on a Mac. Check each prerequisite, install only what is missing (say what you install),
and never pipe a downloaded script into a shell: Claude Code (`claude --version`), Homebrew (`brew --version`; if
missing say "Install Homebrew from brew.sh, then I will carry on." and wait), then `brew install git uv node` for
what `git --version`, `uv --version` and `node --version` do not find, and `uv python install 3.12 --upgrade --no-bin`
(run it every time: the newest build carries the newest SQLite). Never use a Python from python.org or the system for the
app: its SQLite may carry a known bug. A program just installed may not be on this shell's PATH yet; call it by its full
path (the script rebuilds its own PATH).

Print the newest tag (the highest version number, not the latest by date; it exits with an error when there is none):

```
PY=$(uv python find --managed-python 3.12)
"$PY" -c "import re,subprocess,sys; out=subprocess.run(['git','ls-remote','--tags','--refs',sys.argv[1],'app-v*'],capture_output=True,text=True).stdout; tags=re.findall(r'refs/tags/(app-v[0-9.]+)\s',out); print(max(tags,key=lambda t:[int(n) for n in t[5:].split('.')]))" "$REPO"
```

If the download fails, or no `app-v*` tag exists, say "Git could not download resumebot. Check the repository address and
your network, or ask whoever gave you the address, then tell me and I will try again." and stop. Ask for no password or
token. Otherwise put that tag's copy of the script in a folder of its own, outside the code folder (the script replaces
the code folder), then run it in the background with the longest timeout the tool allows (`<TAG>` is the tag printed
above):

```
BOOT="$HOME/.local/share/resumebot_fetch"
rm -rf "$BOOT/src"
git clone --depth 1 --branch <TAG> "$REPO" "$BOOT/src"
uv run --python 3.12 --no-project "$BOOT/src/app/scripts/local/install.py" --owner "<name>" --status-file "$BOOT/status.json"
```

Read `$BOOT/status.json` the way step 2 says (the states and the lines are the same), leave `--owner` off on an update,
and say the script's last lines to the user: the total time, the slowest steps and the browser the page runs in. `--help`
lists the other options (`--data`, `--code`, `--timezone`, `--repo`, `--bootstrap`, `--no-reexec`); pass none unless the
user asks. Exit 3 is a missing program (install it), 4 a data backup that did not work (nothing was changed), 10
another install already running (wait for it). Do not work around a failure by running the app's own commands one by one.

## 4. Finish

Tell the user to **restart Claude Code**, strictly after the install has ended: not while `state` is `running`, and not
while it is `waiting-for-user` at step `signin` (a restart while the sign-in is still being approved ends the install). In the desktop app, say that the whole app, not only the conversation,
must be closed and opened again, because the doors load when it starts. (When the `getting-started` agent runs this
skill, do not say so: the agent says it after it has written the helper agents into the project.)

After the restart, run once `<code folder>/app/backend/.venv/Scripts/resumebot.exe doctor` (macOS
`~/.local/share/resumebot-app/app/backend/.venv/bin/resumebot doctor`). It prints one line per piece, `ok` or `MISSING`
with what to do; say what any MISSING line asks. The script ran the same check before, so this one mostly proves the
restarted Claude Code sees the doors.

Then say one line: what the script did ("updated to <version>; your data was backed up and kept") and what is left. When
the `getting-started` agent runs this skill, return to it after `done`: it writes the helper agents, asks for the restart
and does the hand-over. Otherwise hand over to `resumebot-setup:onboarding` and say in one sentence what its first step
is.

Backups (in `backups/` in the data folder) and an `-old-` code folder the script set aside can be deleted once the user is
happy. The script keeps only the newest installer backup, and deletes the older ones only after the new version has passed
its smoke test. **To go back after an update (ask the user first):** stop the app, then put the database back with the
backup tool, never by copying a file over `resumebot.db`: the installer's backup is `backups/install-<stamp>/` holding
`resumebot.db.gz` (compressed), `.env` and `secrets/`. Run from the code folder with the app environment's own Python:
`app/backend/.venv/Scripts/python.exe scripts/restore_local.py "<data folder>/backups/install-<stamp>/resumebot.db.gz"
--data-dir "<data folder>"`. It refuses while the app answers and sets the current database aside as
`resumebot.db.before-restore-<time>` instead of deleting it. The older code is the folder beside the code folder named like it
with `-old-<time>` added: to run it again, rename the current code folder away and rename that one back, then run
`app/scripts/local/stack.py --data "<data folder>" setup` from it. Restore the database and the code together: an older app
has not been tried against a database a newer one migrated. The data folder holds the user's work: delete it only if they
ask.
