# CLIO launcher + server lifecycle manager (Windows / PowerShell).
#
# `clio` with no arguments boots the clio-agent server (if not already
# up) and opens Web. The legacy TUI is frozen and unsupported. The subcommands
# manage the backing server without hunting PIDs.
#
#   clio                 ensure server is up, then open Web
#   clio web | --web     ensure server is up, then open the web UI in a browser
#   clio start           start the server without opening a browser
#   clio stop            stop the server and the local services it started (e.g. model servers)
#   clio restart         stop then start
#   clio status | ps     PID / port / health
#   clio logs [N]        tail server logs
#   clio doctor          check prerequisites and install layout
#   clio sandbox status  show the OS write-fence (sandbox) status row
#   clio sandbox setup   provision the OS write fence (one UAC prompt; idempotent re-run no-ops)
#   clio code run --repo R --prompt P [...]  run one prompt headless on a new Code
#                        thread and print its JSON result (`clio code run --help`)
#   clio store-check     say whether your data was written by CLIO 0.9.5.1 or older
#   clio reset-store [--yes]  move that data aside, unchanged (never deleted); CLIO starts empty
#   clio report          print a diagnostics bundle for GitHub issues
#   clio completion SH   print shell completion (powershell)
#   clio uninstall [...] run the uninstaller
#   clio help            this text
#
# Environment overrides:
#   CLIO_PREFIX   install root      (default: $HOME\AppData\Local\clio)
#   CLIO_PORT     server port       (default: gact.port in config.yaml, else 17800)
#   CLIO_GACT_HOST server bind address (default: 127.0.0.1)
#   CLIO_BIN_DIR  launcher location (default: ...\WindowsApps)
param(
    [Parameter(Position = 0)]
    [string]$Command = "",
    [Parameter(ValueFromRemainingArguments = $true)]
    $Rest
)

$ErrorActionPreference = 'Stop'
# `clio code ...` prints only the CLI result on stdout; launcher status lines go to stderr.
$script:LogToStderr = ($Command -eq 'code')

function Say  ($m) { if ($script:LogToStderr) { [Console]::Error.WriteLine("==> $m") } else { Write-Host "==> $m" -ForegroundColor Green } }
function Warn ($m) { if ($script:LogToStderr) { [Console]::Error.WriteLine("!! $m") } else { Write-Host "!! $m" -ForegroundColor Yellow } }
function Err  ($m) { if ($script:LogToStderr) { [Console]::Error.WriteLine("xx $m") } else { Write-Host "xx $m" -ForegroundColor Red } }

# ---------- resolved paths --------------------------------------------
if ($env:CLIO_PREFIX) { $Prefix = $env:CLIO_PREFIX } else { $Prefix = Join-Path $(if ($env:CLIO_AGENT_DATA_DIR) { $env:CLIO_AGENT_DATA_DIR } elseif ($env:CLIO_AGENT_HOME) { Join-Path $env:CLIO_AGENT_HOME 'data' } elseif ($env:CLIO_USER_DIR) { Join-Path $env:CLIO_USER_DIR 'data' } else { Join-Path $env:LOCALAPPDATA 'clio-agent\data' }) 'app' }
# Continue a pre-namespace installation until it is explicitly migrated.
$LegacyPrefix = Join-Path $env:LOCALAPPDATA 'clio'
if (-not $env:CLIO_PREFIX -and -not $env:CLIO_AGENT_HOME -and -not $env:CLIO_AGENT_DATA_DIR -and -not $env:CLIO_USER_DIR -and -not (Test-Path -LiteralPath (Join-Path $Prefix 'clio-agent\.venv')) -and (Test-Path -LiteralPath (Join-Path $LegacyPrefix 'clio-agent\.venv'))) { $Prefix = $LegacyPrefix }
if ($env:CLIO_PORT)   { $Port   = [int]$env:CLIO_PORT } else { $Port = 17800 }
if ($env:CLIO_BIN_DIR){ $BinDir = $env:CLIO_BIN_DIR } else { $BinDir = Join-Path $HOME 'AppData\Local\Microsoft\WindowsApps' }
# Agent data stays with the selected install. The clio-core daemon does NOT: there
# is exactly one per machine (host-global ~/.clio state, fixed ports, one CTE
# config), shared by every CLIO, so the launcher never scopes its identity.
$LegacySessions = Join-Path $Prefix 'clio-agent\.clio\agent\sessions.json'
if (-not $env:CLIO_SESSIONS_PATH -and (Test-Path -LiteralPath $LegacySessions)) { $env:CLIO_SESSIONS_PATH = $LegacySessions }
$env:PATH = "$BinDir;$env:PATH"
# A scoped installation keeps its clio-kit in its own uv tool folders (install.ps1).
$KitTools = Join-Path $Prefix 'uv-tools'
if (Test-Path -LiteralPath (Join-Path $KitTools 'bin\clio-kit.exe')) {
    $env:UV_TOOL_DIR = $KitTools
    $env:UV_TOOL_BIN_DIR = Join-Path $KitTools 'bin'
    $env:PATH = "$env:UV_TOOL_BIN_DIR;$env:PATH"
}

$AgentPython = Join-Path $Prefix 'clio-agent\.venv\Scripts\python.exe'
$ClioState = $Prefix
# The server's working directory seeds the default workspace on its first start, where
# the agent writes its output: the user's workspace folder, as Desktop uses, never the
# installed app, which an upgrade replaces. An installation that still keeps its ARC in
# the app's working directory (before migrate-paths) keeps starting there.
$ServerCwd = Join-Path $Prefix 'clio-agent'
if (Test-Path -LiteralPath $AgentPython) {
    # One interpreter start for state dir, data dir, and configured port (gact.port
    # in config.yaml, else CLIO_PORT, else 17800), matching install/clio on POSIX.
    # Windows PowerShell 5.1 turns any native stderr into a terminating error under
    # 'Stop', so capture stderr under 'Continue' so a bad gact.port cannot break commands.
    $probePy = @'
import sys
from clio_agent.paths import user_state_dir, user_data_dir
print(user_state_dir())
print(user_data_dir())
try:
    from clio_agent.server_port import configured_port
    print(configured_port())
except ImportError:
    print('')
except ValueError as exc:
    print(f'!! {exc}; using CLIO_PORT or 17800', file=sys.stderr)
    print('')
'@
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $ProbeOut = @(& $AgentPython -I -B -c $probePy 2>&1) } finally { $ErrorActionPreference = $SavedPreference }
    if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve Agent state directory' }
    $StdOutLines = @($ProbeOut | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] })
    $StdErrLines = @($ProbeOut | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] })
    foreach ($line in $StdErrLines) {
        $text = "$line".Trim()
        if ($text) {
            if ($script:LogToStderr) { [Console]::Error.WriteLine($text) }
            else { Write-Host $text -ForegroundColor Yellow }
        }
    }
    if ($StdOutLines.Count -lt 2) { throw 'Cannot resolve Agent state directory' }
    $ClioState = "$($StdOutLines[0])".Trim()
    New-Item -ItemType Directory -Path $ClioState -Force | Out-Null
    if (-not (Test-Path -LiteralPath (Join-Path $ServerCwd '.clio\agent\arc'))) {
        $ServerCwd = Join-Path "$($StdOutLines[1])".Trim() 'workspace'
    }
    $ParsedPort = 0
    if ($StdOutLines.Count -ge 3 -and [int]::TryParse("$($StdOutLines[2])".Trim(), [ref]$ParsedPort)) {
        $Port = $ParsedPort
    }
}
$PidFile   = Join-Path $ClioState 'clio-server.pid'
$ServerLog = Join-Path $ClioState 'clio-server.log'
$ServerErr = Join-Path $ClioState 'clio-server.err.log'
$GactLog   = Join-Path $ClioState 'gact-stderr.log'
$ServerBin = Join-Path $Prefix 'clio-agent\.venv\Scripts\clio-agent.exe'
$WebDir    = Join-Path $Prefix 'clio-agent\web'
$BindHost = if ($env:CLIO_GACT_HOST) { $env:CLIO_GACT_HOST.Trim('[', ']') } else { '127.0.0.1' }
if ([Uri]::CheckHostName($BindHost) -eq [UriHostNameType]::Unknown) {
    throw 'CLIO_GACT_HOST must be a hostname or IP address'
}
if ($BindHost -in @('0.0.0.0', 'localhost')) {
    $ProbeHost = '127.0.0.1'
} elseif ($BindHost -eq '::') {
    $ProbeHost = '[::1]'
} elseif ($BindHost.Contains(':')) {
    $ProbeHost = "[$BindHost]"
} else {
    $ProbeHost = $BindHost
}
$ProbeHeaders = @{}
if ($ProbeHost -notin @('127.0.0.1', '[::1]') -and $env:CLIO_GACT_BEARER_TOKEN) {
    $ProbeHeaders['Authorization'] = "Bearer $($env:CLIO_GACT_BEARER_TOKEN)"
}
$ServerUrl = "http://${ProbeHost}:$Port"

# Test-Health returns $true when the server answers /v1/health.
# CLIO returns 503 for a reachable server whose dependencies still need
# user configuration, such as first-run LM provider selection. Treat that
# as "server is up" so the UI can surface and resolve the configuration.
# Retry once with a 5s timeout so a brief event-loop stall on a busy server
# does not report "not responding".
function Test-Health {
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        try {
            $r = Invoke-WebRequest -Uri "$ServerUrl/v1/health" -Headers $ProbeHeaders -UseBasicParsing -TimeoutSec 5
            if ($r.StatusCode -eq 200 -or $r.StatusCode -eq 503) { return $true }
        } catch {
            $status = $null
            if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
                $status = $_.Exception.Response.StatusCode.value__
            }
            if ($status -eq 503) { return $true }
        }
        if ($attempt -eq 1) { Start-Sleep -Milliseconds 200 }
    }
    return $false
}

# Test-ServingWeb returns $true when the running server is serving the web
# SPA at "/" (the web mount is only wired when CLIO_WEB_DIR was set at
# server startup). Used to decide whether an already-running server needs a
# restart to pick up the web bundle.
function Test-ServingWeb {
    try {
        $r = Invoke-WebRequest -Uri "$ServerUrl/" -Headers $ProbeHeaders -UseBasicParsing -TimeoutSec 1
        return ($r.Content -match '(?i)<html|<!doctype html')
    } catch {
        return $false
    }
}

# Open-Url launches the default browser (best-effort, non-blocking).
function Open-Url ($url) {
    try { Start-Process $url | Out-Null } catch { Warn "open $url in your browser" }
}

# Get-ServerPid returns a live server PID (validated pidfile, or the
# listener on the port) or $null.
function Get-ServerPid {
    if (Test-Path $PidFile) {
        $p = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($p) {
            $p = $p.Trim()
            if ($p -and (Get-Process -Id $p -ErrorAction SilentlyContinue)) {
                return [int]$p
            }
        }
    }
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return $null
}

function Start-Server {
    if (Test-Health) {
        Say "CLIO server already running on :$Port"
        return $true
    }
    # A pidfile with no healthy server is a stale/zombie launch - drop it.
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    if (-not (Test-Path $ServerBin)) {
        Err "server binary not found: $ServerBin"
        Err "is CLIO installed? run the installer or set CLIO_PREFIX."
        return $false
    }
    Say "Starting CLIO server on :$Port (log: $ServerLog)"
    # Launch through a hidden cmd wrapper that does its own '>' / '2>'
    # file redirection. Start-Process -RedirectStandard* would set
    # bInheritHandles=TRUE and leak the caller's stdout pipe into the
    # detached server, so a scripted/piped `clio start` would hang
    # forever waiting on a pipe the server keeps open. cmd-level
    # redirection avoids that: the server inherits only the log files.
    # The doubled outer quotes are the classic `cmd /c "..."` form so
    # cmd strips exactly one pair and parses the inner quotes itself.
    $inner = '""{0}" serve --host "{1}" --port {2} > "{3}" 2> "{4}""' -f $ServerBin, $BindHost, $Port, $ServerLog, $ServerErr
    # CLIO_PORT is the HTTP API setting here, but clio-core also recognizes
    # that generic environment variable for its native RPC listener. Do not
    # let the runtime inherit it; --port already carries the API value.
    $inheritedClioPort = $env:CLIO_PORT
    Remove-Item Env:CLIO_PORT -ErrorAction SilentlyContinue
    # Every server this launcher starts serves the installed Web bundle, so a later
    # `clio web` finds it serving and never restarts it (a restart ends running turns).
    if (-not $env:CLIO_WEB_DIR -and (Test-Path (Join-Path $WebDir 'index.html'))) {
        $env:CLIO_WEB_DIR = $WebDir
    }
    New-Item -ItemType Directory -Path $ServerCwd -Force | Out-Null
    try {
        $proc = Start-Process -FilePath $env:ComSpec `
            -ArgumentList '/c', $inner `
            -WorkingDirectory $ServerCwd `
            -WindowStyle Hidden -PassThru
    } finally {
        if ($null -ne $inheritedClioPort) { $env:CLIO_PORT = $inheritedClioPort }
    }
    Set-Content -Path $PidFile -Value $proc.Id -Encoding ascii
    # First-run startup is slow (ARC/LSM init + MCP server spawn) and can take
    # 30-60s; only fail after a generous window so a healthy-but-slow start
    # isn't reported as a failure (the server keeps coming up in the background
    # anyway). Mirrors install/clio (bash): 180 * 0.5s = ~90s.
    for ($i = 0; $i -lt 180; $i++) {
        if (Test-Health) { Say "  healthy (pid $($proc.Id))"; return $true }
        Start-Sleep -Milliseconds 500
    }
    Err "server did not become healthy in ~90s - check $ServerLog / $ServerErr"
    return $false
}

# Stop-LocalServices stops the supervised services (e.g. model servers) this CLIO
# started on this computer. Their workers deliberately leave the server's process
# tree, so killing the server leaves them running and holding the Agent's Python
# open. Runs after the server is gone so it cannot restart them; installations
# are kept and start again when you start them. Failures only warn.
function Stop-LocalServices {
    if (-not (Test-Path -LiteralPath $AgentPython)) { return }
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $Output = @()
    $Code = 0
    try {
        Push-Location -LiteralPath (Join-Path $Prefix 'clio-agent')
        try {
            $Output = @(& $AgentPython -I -m clio_agent.gact.infrastructure.local_services stop 2>&1)
            $Code = $LASTEXITCODE
        } finally { Pop-Location }
    } catch {
        $Output = @("$_")
        $Code = 1
    } finally { $ErrorActionPreference = $SavedPreference }
    # An install from before this command existed has nothing to call.
    if ("$Output" -match "No module named .?clio_agent") { return }
    foreach ($Line in $Output) {
        if ($Line -is [System.Management.Automation.ErrorRecord]) { Warn "  $Line" }
        elseif ("$Line".Trim()) { Say "  $Line" }
    }
    if ($Code -ne 0) { Warn "  some CLIO services may still be running (see above)" }
}

function Stop-Server {
    $p = Get-ServerPid
    if (-not $p) {
        Say "no CLIO server running"
        Remove-Item $PidFile -ErrorAction SilentlyContinue
        # A service can outlive a server that crashed or was killed elsewhere.
        Stop-LocalServices
        return
    }
    Say "Stopping CLIO server (pid $p)"
    # taskkill /T kills the whole tree - clio-agent serve spawns python
    # children, and a bare Stop-Process would orphan them (the zombie
    # state that holds the log file open and blocks the next start).
    # Through cmd, as in uninstall.ps1: a tree member that already exited makes
    # taskkill write to stderr, which ErrorActionPreference=Stop would turn into
    # a terminating error whenever stderr is redirected, aborting stop/restart.
    & cmd /d /c "taskkill /PID $p /T /F >nul 2>nul"
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-Process -Id $p -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 250
    }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    Say "  stopped"
    Stop-LocalServices
}

function Get-Status {
    $p = Get-ServerPid
    if (Test-Health) { $h = "healthy" } else { $h = "not responding" }
    Write-Host "prefix:  $Prefix"
    Write-Host "port:    $Port"
    if ($p) { Write-Host "pid:     $p" } else { Write-Host "pid:     (none)" }
    Write-Host "health:  $h"
    Write-Host "server:  $ServerLog"
    Write-Host "stderr:  $ServerErr"
    Write-Host "gact:    $GactLog"
}

function Show-Logs ($n) {
    if (-not $n) { $n = 40 }
    $files = @($ServerLog, $ServerErr, $GactLog) | Where-Object { Test-Path $_ }
    if ($files.Count -eq 0) {
        Warn "no logs yet (server hasn't run, or different CLIO_PREFIX)"
        return
    }
    Get-Content -Path $files -Tail $n -Wait
}

function Invoke-Doctor {
    $bad = 0
    Write-Host "CLIO doctor"
    Write-Host "  prefix:       $Prefix"
    if (Test-Path $ServerBin) { Write-Host "  server bin:   ok" } else { Write-Host "  server bin:   MISSING"; $bad = 1 }
    Write-Host "  frontend:     Web / Desktop (legacy TUI frozen and unsupported)"
    if (Test-Health) { Write-Host "  port ${Port}:    server healthy" } else { Write-Host "  port ${Port}:    free / no server" }
    $launcher = Join-Path $BinDir 'clio.cmd'
    if (Test-Path $launcher) { Write-Host "  launcher:     $launcher" } else { Write-Host "  launcher:     not in $BinDir" }
    return $bad
}

# Invoke-Report prints a diagnostics bundle suitable for pasting into a
# GitHub issue: versions, environment, health, and the tail of every
# log. Goes to stdout so it can be piped or redirected.
function Invoke-Report {
    Write-Host "==== CLIO bug report ===="
    Write-Host "date:       $(Get-Date -Format o)"
    Write-Host "os:         $([System.Environment]::OSVersion.VersionString)"
    Write-Host "powershell: $($PSVersionTable.PSVersion)"
    Write-Host "prefix:     $Prefix"
    Write-Host "port:       $Port"
    Write-Host "frontend:   Web / Desktop; legacy TUI frozen and unsupported"
    $pyproj = Join-Path $Prefix 'clio-agent\pyproject.toml'
    if (Test-Path $pyproj) {
        $verLine = (Get-Content $pyproj | Where-Object { $_ -match '^version\s*=' } | Select-Object -First 1)
        Write-Host "clio-agent: $verLine"
    }
    if (Test-Health) { Write-Host "health:     healthy" } else { Write-Host "health:     not responding" }
    foreach ($lf in @($ServerLog, $ServerErr, $GactLog)) {
        Write-Host ""
        Write-Host "---- $lf (last 40 lines) ----"
        if (Test-Path $lf) { Get-Content $lf -Tail 40 } else { Write-Host "(none)" }
    }
    Write-Host ""
    Write-Host "==== end report ===="
}

function Write-Completion ($shell) {
    switch ($shell) {
        'powershell' {
@'
Register-ArgumentCompleter -CommandName clio -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    @('web','start','stop','restart','status','ps','logs','code','sandbox','store-check','reset-store','doctor','report','completion','uninstall','help') |
        Where-Object { $_ -like "$wordToComplete*" } |
        ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
}
'@
        }
        default {
            Err "usage: clio completion powershell"
            return
        }
    }
}

# Show-Usage prints the leading comment block as the help text. Reads
# until the first non-comment line so it stays correct as the header
# grows.
function Show-Usage {
    foreach ($line in (Get-Content $PSCommandPath | Select-Object -Skip 1)) {
        if ($line -notmatch '^#') { break }
        $line -replace '^# ?', ''
    }
}

# ---------- dispatch --------------------------------------------------
if (-not $Rest) { $Rest = @() }

# PowerShell's -File binder routes a leading "--web"/"-web" into $Rest rather
# than the positional $Command (tokens starting with '-' aren't bound
# positionally). The bash launcher accepts both `web` and `--web`, so the
# clio.cmd shim forwards `--web` here - normalize it back to the `web` command.
if ($Command -eq "" -and $Rest.Count -gt 0 -and ($Rest[0] -eq "--web" -or $Rest[0] -eq "-web")) {
    $Command = "web"
    if ($Rest.Count -gt 1) { $Rest = $Rest[1..($Rest.Count - 1)] } else { $Rest = @() }
}
if ($Command -eq "" -and $Rest.Count -gt 0 -and $Rest[0] -in @("--tui", "-tui")) {
    $Command = "tui"
}

switch ($Command) {
    { $_ -in @("attach", "tui", "--tui") } {
        Err "The TUI is frozen and unsupported in CLIO 0.9.5.1. Use CLIO Desktop or clio web."
        exit 2
    }
    { $_ -eq "" -or $_ -eq "web" -or $_ -eq "--web" } {
        if (-not (Test-Path (Join-Path $WebDir 'index.html')) -and -not $env:CLIO_WEB_DIR) {
            Err "web bundle not found at $WebDir"
            Err "reinstall CLIO with the web bundle, or set CLIO_WEB_DIR to a built web dist"
            exit 1
        }
        if (-not $env:CLIO_WEB_DIR) { $env:CLIO_WEB_DIR = $WebDir }
        # The web mount is wired at server startup. Servers this launcher starts always
        # serve the installed bundle, so only a server started elsewhere is restarted.
        if ((Test-Health) -and -not (Test-ServingWeb)) {
            Say "restarting server in web mode"
            Stop-Server
        }
        if (-not (Start-Server)) { exit 1 }
        $url = "$ServerUrl/"
        Say "CLIO web UI: $url"
        Open-Url $url
        exit 0
    }
    "start"   { if (Start-Server) { exit 0 } else { exit 1 } }
    "stop"    { Stop-Server; exit 0 }
    "restart" { Stop-Server; if (Start-Server) { exit 0 } else { exit 1 } }
    { $_ -eq "status" -or $_ -eq "ps" } { Get-Status; exit 0 }
    "logs"    { Show-Logs $Rest[0]; exit 0 }
    "sandbox" {
        # Passthrough to the installed clio-agent CLI's `sandbox` verb (setup/status). On
        # Windows `clio sandbox setup` self-elevates once (one UAC) to provision the write fence.
        if (-not (Test-Path $ServerBin)) { Err "server binary not found: $ServerBin"; exit 1 }
        & $ServerBin sandbox @Rest
        exit $LASTEXITCODE
    }
    "code" {
        # Passthrough to the installed clio-agent CLI's `code` verb against this server; the
        # run's own exit code (documented in `clio code run --help`) is the launcher's.
        if (-not (Test-Path $ServerBin)) { Err "server binary not found: $ServerBin"; exit 1 }
        foreach ($arg in $Rest) {
            if ($arg -ceq '--') { break }
            if ($arg -ceq '--url' -or $arg -clike '--url=*') {
                & $ServerBin code @Rest
                exit $LASTEXITCODE
            }
        }
        if (-not (Start-Server)) { exit 1 }
        if ($Rest.Count -gt 0 -and $Rest[0] -in @('run', 'schedule')) {
            $Rest = @($Rest) + @('--url', $ServerUrl)
        }
        & $ServerBin code @Rest
        exit $LASTEXITCODE
    }
    { $_ -eq "store-check" -or $_ -eq "reset-store" } {
        # Passthrough to the installed clio-agent CLI: data an older CLIO wrote, found and
        # moved aside (it refuses while CLIO runs; `clio stop` first).
        if (-not (Test-Path $ServerBin)) { Err "server binary not found: $ServerBin"; exit 1 }
        & $ServerBin $Command @Rest
        exit $LASTEXITCODE
    }
    "doctor"  { exit (Invoke-Doctor) }
    "report"  { Invoke-Report; exit 0 }
    "completion" { Write-Completion $Rest[0]; exit 0 }
    "uninstall" {
        $un = Join-Path $Prefix 'uninstall.ps1'
        if (-not (Test-Path $un)) { $un = Join-Path $Prefix 'clio-agent\install\uninstall.ps1' }
        if (Test-Path $un) {
            & powershell -NoProfile -ExecutionPolicy Bypass -File $un @Rest
            exit $LASTEXITCODE
        }
        Err "uninstaller not found (looked in $Prefix and the clio-agent checkout)"
        exit 1
    }
    { $_ -eq "help" -or $_ -eq "-h" -or $_ -eq "--help" } { Show-Usage; exit 0 }
    default {
        Err "unknown command: $Command"
        Show-Usage
        exit 2
    }
}
