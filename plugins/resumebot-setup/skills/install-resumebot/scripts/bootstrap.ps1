<#
Starts the resumebot install from any shell, even one inside the Claude desktop app.

Why a task: the desktop app gives the programs it starts a private copy of the user's AppData, so an install run there
lands where the real app never looks. A one-off scheduled task is started by Windows itself and sees the real folders.

  Session mode (default): saves what it needs under %USERPROFILE%\.resumebot\install, registers the task
    `resumebot-install` for this user, starts it and returns in a few seconds. The install's progress is the file
    status.json beside it (state, step, detail, failure, notes). Exit 0 started (or already running); 3 this PC would
    not run the task: nothing was left behind, so run this again with -Direct in a terminal.
  -Worker: what the task runs. Gets uv (a pinned download, checksum checked), uv's Python 3.12 and install.py, runs it,
    and always ends by writing the final state and removing its own task.
  -Direct: the same work in this shell, with no task (the fallback; run it outside the desktop app).

Only fixed text goes in status.json: step names and sentences from this script or from install.py, never a program's
output, a name, an address or a token. The task's arguments carry no setting: they are read from params.json.
Saved as UTF-8 with a byte order mark, which Windows PowerShell 5 needs to read non-ASCII text.
#>
param(
    [string]$Owner = "",
    [string]$Repo = "",        # the project's address, as `install.py --repo` takes it
    [string]$InstallPy = "",   # an install.py already on disk; without it the newest release's is downloaded
    [switch]$Worker,
    [switch]$Direct
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$TaskName = "resumebot-install"
$Dir = Join-Path $env:USERPROFILE ".resumebot\install"
$StatusPath = Join-Path $Dir "status.json"
$ParamsPath = Join-Path $Dir "params.json"
$Utf8 = New-Object Text.UTF8Encoding($false)

# Pinned downloads. Each checksum is the publisher's own, read from the .sha256 file beside the zip in the release at
# https://github.com/astral-sh/uv/releases/tag/0.13.17 (the same pins as install.py).
$UvPins = @{
    x64   = @{ Url = "https://github.com/astral-sh/uv/releases/download/0.13.17/uv-x86_64-pc-windows-msvc.zip";
               Sha = "36f0b1614657755db8782842a627bc56f293a6275cfc5d14fa2d62b215646a55" }
    arm64 = @{ Url = "https://github.com/astral-sh/uv/releases/download/0.13.17/uv-aarch64-pc-windows-msvc.zip";
               Sha = "7f95115162af9e345304e9b4e3c7a24e0d0e1601220103b4fbffb7c1dd6adfe9" }
}

function Read-Status {
    try { return [IO.File]::ReadAllText($StatusPath) | ConvertFrom-Json } catch { return $null }
}

function Set-Status([string]$State, [string]$Step, [string]$Detail, [string]$Failure = "") {
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    $shown = [ordered]@{ state = $State; step = $Step; detail = $Detail; failure = $Failure; notes = @();
                         updated = (Get-Date).ToString("s") }
    $temporary = "$StatusPath.tmp"
    [IO.File]::WriteAllText($temporary, ($shown | ConvertTo-Json), $Utf8)
    Move-Item -Force -LiteralPath $temporary -Destination $StatusPath
}

function Invoke-Retried([scriptblock]$Work) {  # three tries, waits of 5 and 15 seconds
    foreach ($wait in 5, 15, 0) {
        try { return & $Work } catch { if ($wait -eq 0) { throw }; Start-Sleep -Seconds $wait }
    }
}

function Get-Download([string]$Url, [string]$To) {
    Invoke-Retried {
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile "$To.part"
        Move-Item -Force -LiteralPath "$To.part" -Destination $To
    } | Out-Null
}

function Find-Uv {
    $found = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    $own = Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe"
    if (Test-Path -LiteralPath $own) { return $own }
    return $null
}

function Install-Uv {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
    $pin = $UvPins[$arch]
    $final = Join-Path $env:LOCALAPPDATA "Programs\uv"
    $stage = "$final.new"
    $zip = Join-Path $Dir "uv.zip"
    Get-Download $pin.Url $zip
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash.ToLower() -ne $pin.Sha) {
        Remove-Item -Force -LiteralPath $zip
        throw "the uv download is not the file whose checksum the publisher lists"
    }
    Remove-Item -Recurse -Force -LiteralPath $stage -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    & tar.exe -xf $zip -C $stage | Out-Host
    $unpacked = $LASTEXITCODE
    Remove-Item -Force -LiteralPath $zip
    if ($unpacked -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $stage "uv.exe"))) {
        Remove-Item -Recurse -Force -LiteralPath $stage -ErrorAction SilentlyContinue
        throw "the uv download would not unpack"
    }
    Remove-Item -Recurse -Force -LiteralPath $final -ErrorAction SilentlyContinue
    Move-Item -LiteralPath $stage -Destination $final
    return (Join-Path $final "uv.exe")
}

function Get-InstallPy([string]$Repo, [string]$Given) {
    if ($Given) { return $Given }
    $match = [regex]::Match($Repo, '^https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$')
    if (-not $match.Success) { throw "no install script was given and the address is not on GitHub" }
    $name = $match.Groups[1].Value
    $best = $null
    $newest = $null
    for ($page = 1; $page -le 5; $page++) {
        $tags = @(Invoke-Retried {
            Invoke-RestMethod -UseBasicParsing -Headers @{ "User-Agent" = "resumebot-install" } `
                -Uri "https://api.github.com/repos/$name/tags?per_page=100&page=$page"
        })
        foreach ($tag in $tags) {
            if ($tag.name -match '^app-v(\d+\.\d+\.\d+)$') {
                $version = [version]$Matches[1]
                if (-not $best -or $version -gt $best) { $best = $version; $newest = $tag.name }
            }
        }
        if ($tags.Count -lt 100) { break }
    }
    if (-not $newest) { throw "could not read the newest release" }
    $file = Join-Path $Dir "install.py"
    Get-Download "https://raw.githubusercontent.com/$name/$newest/app/scripts/local/install.py" $file
    return $file
}

function Invoke-Install($Settings) {
    Set-Status "running" "tools" "getting uv"
    $uv = Find-Uv
    if (-not $uv) { $uv = Install-Uv }
    $env:PATH = (Split-Path -Parent $uv) + ";" + $env:PATH
    Set-Status "running" "tools" "getting Python"
    & $uv python install 3.12 --no-bin | Out-Host  # else its output is returned with the code
    if ($LASTEXITCODE -ne 0) { throw "uv could not install Python 3.12" }
    Set-Status "running" "tools" "getting the install script"
    $py = Get-InstallPy $Settings.Repo $Settings.InstallPy
    Set-Status "running" "start" "starting the install"
    $words = @("run", "--python", "3.12", "--no-project", $py, "--status-file", $StatusPath)
    if ($Settings.Owner) { $words += @("--owner", $Settings.Owner) }
    if ($Settings.Repo) { $words += @("--repo", $Settings.Repo) }
    & $uv @words | Out-Host
    $code = $LASTEXITCODE
    $now = Read-Status
    $finished = @("done", "done-with-notes", "waiting-for-user")
    $ended = $false
    if ($now) {
        $ended = ($now.state -eq "failed") -or ($code -eq 0 -and ($finished -contains $now.state))
    }
    if (-not $ended) {
        Set-Status "failed" "install" "" "the install program stopped (exit $code): see install\install.log in the data folder, then run it again"
    }
    return $code
}

function Start-Session {
    $old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $now = Read-Status
    if ($old -and $old.State -eq "Running" -and $now -and @("running", "waiting-for-user") -contains $now.state) {
        Write-Host "already running: the install started earlier is still going"
        return 0
    }
    if ($old) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    $copy = Join-Path $Dir "bootstrap.ps1"  # a plugin update while the install runs cannot change this one
    if ($PSCommandPath -ne $copy) { Copy-Item -Force -LiteralPath $PSCommandPath -Destination $copy }
    $settings = [ordered]@{ Owner = $Owner; Repo = $Repo; InstallPy = $InstallPy }
    [IO.File]::WriteAllText($ParamsPath, ($settings | ConvertTo-Json), $Utf8)
    Set-Status "running" "starting" "starting the install"
    $before = (Get-Item -LiteralPath $StatusPath).LastWriteTimeUtc

    $shell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $console = Join-Path $env:SystemRoot "System32\conhost.exe"
    $words = "-NoProfile -ExecutionPolicy Bypass -File `"$copy`" -Worker"
    if (Test-Path -LiteralPath $console) {
        $program, $arguments = $console, "--headless `"$shell`" $words"
    } else {
        $program, $arguments = $shell, "-WindowStyle Hidden $words"
    }
    try {
        $action = New-ScheduledTaskAction -Execute $program -Argument $arguments
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        $limits = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $limits -Force | Out-Null
        Start-ScheduledTask -TaskName $TaskName
    } catch {
        Remove-Item -Force -LiteralPath $StatusPath -ErrorAction SilentlyContinue
        Write-Host "this PC does not allow it: $($_.Exception.Message.Split([char]10)[0].Trim())"
        return 3
    }
    for ($tick = 0; $tick -lt 10; $tick++) {  # it has started when the task runs or the status file moves
        Start-Sleep -Milliseconds 500
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if (($task -and $task.State -eq "Running") -or (Get-Item -LiteralPath $StatusPath).LastWriteTimeUtc -ne $before) {
            Write-Host "started: the install is running in the background; its progress is in $StatusPath"
            return 0
        }
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -Force -LiteralPath $StatusPath -ErrorAction SilentlyContinue
    Write-Host "this PC did not start the task"
    return 3
}

# The name and the address become words of a command line: a quote, a backtick or a dollar sign could split it.
if ($Owner -notmatch "^[\p{L}\p{N} .'-]*$" -or $Repo -notmatch '^[\w.:/@-]*$') {
    Write-Output "the name or the address holds a character that is not allowed: use letters, digits, spaces, . ' and -"
    exit 2
}
if ($Worker -or $Direct) {
    $code = 1
    try {
        if ($Worker) {
            $settings = [IO.File]::ReadAllText($ParamsPath) | ConvertFrom-Json
        } else {
            $settings = [pscustomobject]@{ Owner = $Owner; Repo = $Repo; InstallPy = $InstallPy }
        }
        $code = Invoke-Install $settings
    } catch {
        $why = $_.Exception.Message.Split([char]10)[0].Trim()
        Set-Status "failed" "tools" "" "$why. Run the install again."
        Write-Output "failed: $why"
    } finally {
        if ($Worker) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue }
    }
    exit $code
}
exit (Start-Session)
