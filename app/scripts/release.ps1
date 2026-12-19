<#
One release of the app: bump and tag the release branch, then update the live instance in place.
(The owner, 2026-12-13, "yes" to a release script in the repository; CLAUDE.md, Releasing, is the rulebook.)

  powershell -NoProfile -ExecutionPolicy Bypass -Command "& app\scripts\release.ps1 -Version 3.6.0 `
      -MergedBranches feat/360-a,fix/360-b -DryRun"

Every machine path comes from a parameter or an environment variable (RESUMEBOT_APP_DIR, RESUMEBOT_DATA_DIR,
RESUMEBOT_REPO, RESUMEBOT_BASH); none is written in this file. -DryRun prints the numbered plan and runs nothing.
#>
param(
    [Parameter(Mandatory)][string]$Version,
    [string]$Branch = '',
    [string[]]$MergedBranches = @(),
    [string]$Repo = $env:RESUMEBOT_REPO,
    [string]$AppDir = $env:RESUMEBOT_APP_DIR,
    [string]$DataDir = $env:RESUMEBOT_DATA_DIR,
    [int]$PagePort = 8430,
    [int]$EnginePort = 8530,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
# Run with -File, "a,b" arrives as one string: it is the same list of branches.
$MergedBranches = @($MergedBranches | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
if (-not $Branch) { $Branch = "release/$Version" }
if (-not $Repo) { $Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path }
$Bash = if ($env:RESUMEBOT_BASH) { $env:RESUMEBOT_BASH } else { Join-Path $env:ProgramFiles 'Git\bin\bash.exe' }
$Worktree = Join-Path $Repo ".claude\worktrees\release-$Version"
# The app environment's Python, never `py -3`: py's SQLite is older than the 3.51.3 the project requires
# (app/backend/app/setup_cli.py, sqlite_is_safe, says why), and a backup or a setup made with it is not safe.
$AppPython = if ($AppDir) { Join-Path $AppDir 'app\backend\.venv\Scripts\python.exe' } else { '' }
$Stack = if ($AppDir) { Join-Path $AppDir 'app\scripts\local\stack.py' } else { '' }
$Backup = if ($AppDir) { Join-Path $AppDir 'scripts\backup_local.py' } else { '' }

function Step($what) { Write-Host "`n=== $what ===" -ForegroundColor Cyan }
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

function Invoke-Backup($python, $script, $data) {
    & $python $script --data-dir $data
    # 2 or more means no usable backup was made. Rollback is the backup, so nothing may change without one.
    if ($LASTEXITCODE -ge 2) { throw 'No backup was made: stopping before anything changes' }
}

function Remove-Worktree($w) {
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    # Unlink junctions first: removing a worktree that holds one stops halfway and leaves a gutted copy (Windows).
    if (Test-Path $w) {
        foreach ($j in (cmd /c "dir /AL /S /B `"$($w.Replace('/', '\'))`"" 2>$null)) { if ($j) { cmd /c rmdir "`"$j`"" } }
    }
    git -C $Repo -c core.longpaths=true worktree remove --force $w 2>$null
    if (Test-Path $w) { Remove-Item -Recurse -Force $w -ErrorAction SilentlyContinue }
    $ErrorActionPreference = $prev
}

function Invoke-Door($action) {
    # The owner's door, in place of any ad-hoc SQL on the live file. The header never reaches the output. Windows
    # PowerShell 5 drops the double quotes of an argument: the code goes in a file and the header in the environment.
    $code = @'
import json, os, sys, urllib.request
url, action = sys.argv[1], sys.argv[2]
h = json.loads(os.environ.pop("RELEASE_DOOR_HEADER"))
h.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
def post(body, sid=None):
    hh = dict(h)
    if sid: hh["mcp-session-id"] = sid
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hh, method="POST")
    with urllib.request.urlopen(req, timeout=600) as r:
        text = r.read().decode("utf-8", "replace"); sid = r.headers.get("mcp-session-id") or sid
    if text.lstrip().startswith("{"): return json.loads(text), sid
    last = None
    for line in text.splitlines():
        if line.startswith("data:"): last = json.loads(line[5:].strip())
    return last, sid
_, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "release", "version": "1"}}})
post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
res, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "act.read", "arguments": {"action": action}}}, sid)
for c in ((res or {}).get("result") or {}).get("content", []):
    if c.get("type") == "text": print(c["text"]); break
'@
    $file = Join-Path ([System.IO.Path]::GetTempPath()) "release-door-$PID.py"
    try {
        [System.IO.File]::WriteAllText($file, $code)
        $env:RELEASE_DOOR_HEADER = (& $AppPython $Stack owner-header) -join ''
        & $AppPython -I $file "http://127.0.0.1:$PagePort/mcp-owner/" $action
        Check "door read $action"
    } finally {
        $env:RELEASE_DOOR_HEADER = $null
        Remove-Item $file -ErrorAction SilentlyContinue
    }
}

# The plan: [name, action]. -DryRun prints the names; a real run runs the actions in this order.
$Plan = @(
    @('Check the release branch holds main, and the tag is new', {
        git -C $Repo fetch origin --tags; Check 'fetch'
        git -C $Repo merge-base --is-ancestor 'origin/main' "origin/$Branch"; Check 'release branch lacks main'
        if (git -C $Repo tag --list "app-v$Version") { throw "tag app-v$Version exists already" }
    }),
    @('Release: add a throwaway worktree of the branch', {
        git -C $Repo worktree add --detach $Worktree "origin/$Branch"; Check 'worktree'
    }),
    @('Release: bump the version in the worktree', {
        Push-Location $Worktree
        try { & $Bash app/scripts/bump-version.sh $Version; Check 'bump' } finally { Pop-Location }
    }),
    @('Release: commit the bump', {
        git -C $Worktree commit -am "release: bump the app to $Version" -m ('Co-Authored-By: Claude Opus 5.5 <noreply' + '@' + 'anthropic.com>'); Check 'commit'
    }),
    @('Release: push to main', { git -C $Worktree push origin HEAD:main; Check 'push main' }),
    @('Release: tag and push the tag', {
        git -C $Worktree tag "app-v$Version"; Check 'tag'
        git -C $Worktree push origin "app-v$Version"; Check 'push tag'
    }),
    @('Release: remove the worktree', { Remove-Worktree $Worktree; git -C $Repo worktree prune }),
    @('Release: delete the merged branches', {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        foreach ($b in (@($Branch) + $MergedBranches)) {
            git -C $Repo push origin --delete $b 2>$null
            $wl = git -C $Repo worktree list --porcelain | Out-String
            foreach ($blk in ($wl -split "(\r?\n){2}")) {
                if ($blk -match "branch refs/heads/$([regex]::Escape($b))\s*$" -and $blk -match 'worktree (.+)') {
                    $path = ($Matches[1]).Trim()
                    if ($path -like '*\.claude\worktrees\*' -or $path -like '*/.claude/worktrees/*') { Remove-Worktree $path }
                }
            }
            $null = git -C $Repo rev-parse --verify --quiet "refs/heads/$b"
            if ($LASTEXITCODE -eq 0) { git -C $Repo branch -D $b 2>$null | Out-Null }
        }
        git -C $Repo worktree prune
        $ErrorActionPreference = $prev; $global:LASTEXITCODE = 0
    }),
    @('Update: back up the database (exit 2 or more stops everything)', { Invoke-Backup $AppPython $Backup $DataDir }),
    @('Update: stop the app', { & $AppPython $Stack stop; Check 'stop' }),
    @("Update: fetch and check out app-v$Version, detached", {
        git -C $AppDir fetch origin --tags; Check 'fetch'
        git -C $AppDir checkout --detach "app-v$Version"; Check 'checkout'
        git -C $AppDir log --oneline -1
    }),
    @('Update: set up (locked dependencies and the page build)', {
        # uv's managed Python 3.12, not `py -3` (see $AppPython above).
        $uvpy = (& uv python find --managed-python 3.12 | Select-Object -First 1)
        if (-not $uvpy) { throw 'uv has no managed Python 3.12' }
        & ([System.IO.Path]::GetFullPath($uvpy)) $Stack setup; Check 'setup'
    }),
    @('Update: start the app through its scheduled task', {
        # Outside Claude's process tree: a Claude app update ends the children Claude started (2026-12-07).
        Start-ScheduledTask -TaskName resumebot-start
        $up = $false
        foreach ($i in 1..180) {
            Start-Sleep -Seconds 5
            try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "http://127.0.0.1:$PagePort/health").StatusCode -eq 200) { $up = $true; break } } catch {}
        }
        if (-not $up) { throw "the app did not answer /health on $PagePort within 15 minutes of the start" }
    }),
    @('Update: smoke test with the lanes', { & $AppPython $Stack smoke --lanes; Check 'smoke' }),
    @("Update: look at the live data through the owner's door (health, data.rules; report only)", {
        Invoke-Door 'health'
        Invoke-Door 'data.rules'
    })
)

function Invoke-Release {
    Write-Host "Release $Version from $Branch (engine port $EnginePort, page port $PagePort)"
    Write-Host "Branches deleted after the push: $((@($Branch) + $MergedBranches) -join '; ')"
    if ($DryRun) {
        Write-Host 'DRY RUN: the plan, nothing is run'
        for ($i = 0; $i -lt $Plan.Count; $i++) { Write-Host ("{0}. {1}" -f ($i + 1), $Plan[$i][0]) }
        return
    }
    foreach ($p in @(@('AppDir', $AppDir), @('DataDir', $DataDir))) { if (-not $p[1]) { throw "$($p[0]) is not set (parameter or environment variable)" } }
    $env:PYTHONUTF8 = '1'
    for ($i = 0; $i -lt $Plan.Count; $i++) {
        Step ("{0}. {1}" -f ($i + 1), $Plan[$i][0])
        & $Plan[$i][1]
    }
    Write-Host "RELEASED AND UPDATED: $Version running at http://localhost:$PagePort" -ForegroundColor Green
}

# Dot-sourcing (the test does) defines the functions and runs nothing.
if ($MyInvocation.InvocationName -ne '.') { Invoke-Release }
