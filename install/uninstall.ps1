# CLIO uninstaller (Windows / PowerShell).
#
# Undoes install.ps1: stops the server, removes the launcher, and
# removes known application payloads, with a clio-kit install.ps1 installed in the
# user's uv tool folder (clio-kit-owned.json). Pass -Purge to also remove Agent
# configuration. Data, state, caches, and other products are retained unless
# their scope is named, as in uninstall.sh.
#
#   Flags:
#     -Yes          skip the confirmation prompt (non-interactive)
#     -Purge        also remove Agent configuration (including stored credentials)
#     -PurgeCaches  also remove the Agent cache root (document runtime, tool
#                   caches; default %LOCALAPPDATA%\clio-agent\cache). It is rebuilt
#                   on the next launch.
#     -PurgeData    also remove the Agent data and state roots: conversations,
#                   workspaces, memory, the clio-core store, service environments
#                   and a source install's clone. This cannot be undone. Kept while
#                   a clio-core daemon is running.
#
#   Remove everything:  -Purge -PurgeCaches -PurgeData
#   CLIO Desktop is removed from Settings > Apps (its own uninstaller).
#
#   Environment overrides (must match the install):
#     CLIO_PREFIX   install root      (default: $HOME\AppData\Local\clio)
#     CLIO_PORT     server port       (default: gact.port in config.yaml, else 17800)
#     CLIO_BIN_DIR  launcher location (default: ...\WindowsApps)
#
# Self-relaunch: the uninstaller copies itself to a temp file and
# re-execs from there (-Relaunched) so it can delete its own original
# location (the clio-agent checkout lives inside CLIO_PREFIX).
param(
    [switch]$Yes,
    [switch]$Purge,
    [switch]$PurgeCaches,
    [switch]$PurgeData,
    [switch]$Relaunched
)

$ErrorActionPreference = 'Stop'

if ($env:CLIO_PREFIX)  { $Prefix = $env:CLIO_PREFIX } else { $Prefix = Join-Path $(if ($env:CLIO_AGENT_DATA_DIR) { $env:CLIO_AGENT_DATA_DIR } elseif ($env:CLIO_AGENT_HOME) { Join-Path $env:CLIO_AGENT_HOME 'data' } elseif ($env:CLIO_USER_DIR) { Join-Path $env:CLIO_USER_DIR 'data' } else { Join-Path $env:LOCALAPPDATA 'clio-agent\data' }) 'app' }
# Continue a pre-namespace installation until it is explicitly migrated.
$LegacyPrefix = Join-Path $env:LOCALAPPDATA 'clio'
if (-not $env:CLIO_PREFIX -and -not $env:CLIO_AGENT_HOME -and -not $env:CLIO_AGENT_DATA_DIR -and -not $env:CLIO_USER_DIR -and -not (Test-Path -LiteralPath (Join-Path $Prefix 'clio-agent\.venv')) -and (Test-Path -LiteralPath (Join-Path $LegacyPrefix 'clio-agent\.venv'))) { $Prefix = $LegacyPrefix }
if ($env:CLIO_PORT)    { $Port   = [int]$env:CLIO_PORT } else { $Port = 17800 }
if ($env:CLIO_BIN_DIR) { $BinDir = $env:CLIO_BIN_DIR } else { $BinDir = Join-Path $HOME 'AppData\Local\Microsoft\WindowsApps' }

# The native Agent roots, as clio_agent.paths resolves them without an installed Agent.
function Get-AgentRoot([string]$Role) {
    $direct = [Environment]::GetEnvironmentVariable("CLIO_AGENT_$($Role.ToUpper())_DIR")
    if ($direct) { return $direct }
    if ($env:CLIO_AGENT_HOME) { return Join-Path $env:CLIO_AGENT_HOME $Role }
    if ($env:CLIO_USER_DIR) { if ($Role -eq 'config') { return $env:CLIO_USER_DIR }; return Join-Path $env:CLIO_USER_DIR $Role }
    if ($Role -eq 'config') { return Join-Path $env:APPDATA 'clio-agent\config' }
    return Join-Path $env:LOCALAPPDATA "clio-agent\$Role"
}
$ClioState   = $Prefix
$ClioConfig  = Get-AgentRoot 'config'
$ClioCache   = Get-AgentRoot 'cache'
$ClioData    = Get-AgentRoot 'data'
$DataState   = Get-AgentRoot 'state'
$HostState   = Join-Path $env:LOCALAPPDATA 'clio-agent\state'
$AgentPython = Join-Path $Prefix 'clio-agent\.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $AgentPython) {
    # Windows PowerShell 5.1 turns native stderr into a terminating error under 'Stop',
    # even with 2>$null. A damaged agent (an interrupted install, a removed package) must
    # fall back to the default roots rather than make the uninstaller unusable.
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
    $ResolvedState = & $AgentPython -c 'from clio_agent.paths import user_state_dir; print(user_state_dir())' 2>$null
    if ($LASTEXITCODE -eq 0 -and $ResolvedState) { $ClioState = $ResolvedState.Trim() }
    $ResolvedConfig = & $AgentPython -c 'from clio_agent.paths import user_config_dir; print(user_config_dir())' 2>$null
    if ($LASTEXITCODE -eq 0 -and $ResolvedConfig) { $ClioConfig = $ResolvedConfig.Trim() }
    if ($PurgeCaches -or $PurgeData) {
        $Resolved = & $AgentPython -c 'from clio_agent.paths import host_state_dir, user_cache_dir, user_data_dir, user_state_dir; print(user_cache_dir()); print(user_data_dir()); print(user_state_dir()); print(host_state_dir())' 2>$null
        if ($LASTEXITCODE -eq 0 -and @($Resolved).Count -eq 4) {
            $ClioCache, $ClioData, $DataState, $HostState = @($Resolved | ForEach-Object { $_.Trim() })
        }
    }
    $ResolvedPort = & $AgentPython -m clio_agent.server_port 2>$null
    } finally { $ErrorActionPreference = $SavedPreference }
    $ParsedPort = 0
    if ($LASTEXITCODE -eq 0 -and [int]::TryParse("$ResolvedPort".Trim(), [ref]$ParsedPort)) { $Port = $ParsedPort }
}
$PidFile = Join-Path $ClioState 'clio-server.pid'
if (-not (Test-Path -LiteralPath $PidFile)) { $PidFile = Join-Path $Prefix 'clio-server.pid' }
$LauncherCmd = Join-Path $BinDir 'clio.cmd'
$LauncherPs1 = Join-Path $BinDir 'clio.ps1'

if ($Purge) {
    $ResolvedConfig = [IO.Path]::GetFullPath($ClioConfig).TrimEnd('\', '/')
    if ($ResolvedConfig -notmatch '[\\/]clio-agent([\\/]config)?$') {
        throw "Refusing to purge a custom config root: $ResolvedConfig. Remove its contents explicitly after review."
    }
}
if ($PurgeCaches) {
    $ClioCache = [IO.Path]::GetFullPath($ClioCache).TrimEnd('\', '/')
    if ($ClioCache -notmatch '[\\/]clio-agent([\\/]cache)?$') {
        throw "Refusing to purge a custom cache root: $ClioCache. Remove its contents explicitly after review."
    }
}
$PurgeDataDirs = @()
if ($PurgeData) {
    foreach ($dir in @($ClioData, $DataState)) {
        $full = [IO.Path]::GetFullPath($dir).TrimEnd('\', '/')
        if ($full -notmatch '[\\/]clio-agent([\\/](data|state))?$') {
            throw "Refusing to purge a custom data or state root: $full. Remove it explicitly after review."
        }
        if ($PurgeDataDirs -notcontains $full) { $PurgeDataDirs += $full }
    }
}

function Say  ($m) { Write-Host "==> $m" -ForegroundColor Green }
function Warn ($m) { Write-Host "!! $m"  -ForegroundColor Yellow }

# Remove-ClioTree PATH: take a tree out of use by renaming it, and delete it after the
# uninstall in one hidden process (Start-ClioTreeRemoval). Deleting an installed
# runtime's tens of thousands of files under real-time scanning takes 30-40 s even with
# cmd's rd. A tree that cannot be renamed (a file in use) is deleted now with rd, which
# is about 2.5x faster than Remove-Item -Recurse, removes read-only files and does not
# follow junctions. Whatever rd leaves goes to Remove-Item, so a failure still surfaces
# unless -Soft.
$script:Doomed = New-Object System.Collections.Generic.List[string]
$script:EmptyAfterRemoval = New-Object System.Collections.Generic.List[string]
function LongPath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full.StartsWith('\\?\')) { return $full }
    if ($full.StartsWith('\\')) { return "\\?\UNC\$($full.Substring(2))" }
    return "\\?\$full"
}
function Remove-ClioTree([string]$Path, [switch]$Soft) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    if (Test-Path -LiteralPath $Path -PathType Container) {
        $doomed = "$Path.removing-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
        try { [IO.Directory]::Move($Path, $doomed); $script:Doomed.Add($doomed); return } catch { }
        & (Join-Path $env:SystemRoot 'System32\cmd.exe') /d /c "rd /s /q `"$(LongPath $Path)`" 2>nul"
    }
    if (Test-Path -LiteralPath $Path) {
        if ($Soft) { Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue }
        else { Remove-Item -LiteralPath $Path -Recurse -Force }
    }
}
# Start-ClioTreeRemoval: delete the renamed trees in one hidden process. A tree renamed
# inside another one moved with it, so only trees still at their names are passed. A
# clio-agent folder left holding nothing but these trees goes after them.
function Start-ClioTreeRemoval {
    $trees = @($script:Doomed | Where-Object { Test-Path -LiteralPath $_ })
    if (-not $trees.Count) {
        foreach ($dir in $script:EmptyAfterRemoval) { Remove-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue }
        return
    }
    $steps = @($trees | ForEach-Object { "rd /s /q `"$(LongPath $_)`"" })
    $parents = @($trees | ForEach-Object { Split-Path -Parent $_ } | Sort-Object -Unique)
    foreach ($parent in $parents) {
        if ((Split-Path -Leaf $parent) -ne 'clio-agent') { continue }
        $kept = @(Get-ChildItem -LiteralPath $parent -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch '\.removing-[0-9a-f]{8}$' })
        if (-not $kept.Count) { $steps += "rd `"$(LongPath $parent)`"" }
    }
    # Non-recursive: a folder that gained a file meanwhile is kept.
    foreach ($dir in $script:EmptyAfterRemoval) { $steps += "rd `"$(LongPath $dir)`"" }
    $deleter = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\cmd.exe') -ArgumentList '/d', '/c', ("(" + ($steps -join ' & ') + ") 2>nul") -WindowStyle Hidden -PassThru
    Say "Deleting the removed folders' files in the background (pid $($deleter.Id))"
}

# Every process in the trees rooted at ROOTS, from one process snapshot. A child must
# start after its parent, so a reused parent PID does not adopt unrelated processes.
function Get-ClioProcessTree([int[]]$Roots, $Snapshot) {
    $byPid = @{}
    foreach ($p in $Snapshot) { $byPid[[int]$p.ProcessId] = $p }
    $tree = @{}
    $queue = New-Object System.Collections.Generic.Queue[int]
    foreach ($r in $Roots) { if ($r -and -not $tree.ContainsKey($r)) { $tree[$r] = $true; $queue.Enqueue($r) } }
    while ($queue.Count -gt 0) {
        $parent = $queue.Dequeue()
        $parentStart = if ($byPid.ContainsKey($parent)) { $byPid[$parent].CreationDate } else { $null }
        foreach ($p in $Snapshot) {
            $id = [int]$p.ProcessId
            if ([int]$p.ParentProcessId -ne $parent -or $tree.ContainsKey($id)) { continue }
            if ($parentStart -and $p.CreationDate -and $p.CreationDate -lt $parentStart) { continue }
            $tree[$id] = $true
            $queue.Enqueue($id)
        }
    }
    return @($tree.Keys)
}

# clio-core on Windows backs its shared memory with files: about 3 GB per runtime
# (port-keyed chi_* segments) plus per-process clio_<pid>_* and clio-<pid>-shm-* files,
# in the folder its spawner recorded in clio-runtime.version (memfd_dir; CLIO 0.9.7.4 and
# later keep it with the runtime state) or, from an older CLIO, %TEMP%\clio_<user>.
# A runtime that is killed rather than stopped leaves them all.
# Remove only those of processes this uninstall stopped, or of this computer's recorded
# CLIO runtime once it is gone. A file still mapped by a live process cannot be deleted.
function Remove-CoreSegments([int[]]$Gone) {
    $goneSet = @{}
    foreach ($id in $Gone) { if ($id) { $goneSet[[int]$id] = $true } }
    $stateDirs = @()
    if ($env:CLIO_RUNTIME_STATE_DIR) { $stateDirs += $env:CLIO_RUNTIME_STATE_DIR }
    $stateDirs += @(Get-ChildItem -Path (Join-Path $HostState 'core-hosts\*') -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $segDirs = @(Get-ChildItem -Path (Join-Path ([IO.Path]::GetTempPath()) 'clio_*') -Directory -ErrorAction SilentlyContinue)
    foreach ($dir in $stateDirs) {
        $first = "$(Get-Content -LiteralPath (Join-Path $dir 'clio-runtime.pid') -ErrorAction SilentlyContinue | Select-Object -First 1)".Trim().Split()[0]
        $recorded = 0
        if ([int]::TryParse("$first", [ref]$recorded) -and $recorded -and -not (Get-Process -Id $recorded -ErrorAction SilentlyContinue)) { $goneSet[$recorded] = $true }
        $memfd = ''
        try { $memfd = "$((Get-Content -LiteralPath (Join-Path $dir 'clio-runtime.version') -Raw -ErrorAction Stop | ConvertFrom-Json).memfd_dir)" } catch { }
        if ($memfd -and (Test-Path -LiteralPath $memfd -PathType Container) -and -not ($segDirs | Where-Object { $_.FullName -eq $memfd })) { $segDirs += Get-Item -LiteralPath $memfd }
    }
    if ($goneSet.Count -eq 0) { return }
    $removed = 0
    $bytes = [long]0
    foreach ($segDir in $segDirs) {
        $doomed = @()
        foreach ($record in @(Get-ChildItem -LiteralPath $segDir.FullName -Filter 'chi_runtime_pid_*' -File -ErrorAction SilentlyContinue)) {
            if ($record.Name -notmatch '^chi_runtime_pid_(.+)_(\d+)$') { continue }
            $owner = $Matches[1]; $port = $Matches[2]
            $runtimePid = 0
            if (-not [int]::TryParse("$(Get-Content -LiteralPath $record.FullName -ErrorAction SilentlyContinue | Select-Object -First 1)".Trim(), [ref]$runtimePid)) { continue }
            if (-not $goneSet.ContainsKey($runtimePid)) { continue }
            $doomed += @(Get-ChildItem -LiteralPath $segDir.FullName -File -ErrorAction SilentlyContinue | Where-Object {
                $_.Name -match ('^chi_[a-z_]+_' + [regex]::Escape($owner) + '_' + $port + '$') -or $_.Name -eq "clio_$port.ipc"
            })
        }
        $doomed += @(Get-ChildItem -LiteralPath $segDir.FullName -File -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -match '^clio(?:_rambdev)?[-_](\d+)[-_]' -and $goneSet.ContainsKey([int]$Matches[1])
        })
        foreach ($f in $doomed) {
            $size = $f.Length
            Remove-Item -LiteralPath $f.FullName -Force -ErrorAction SilentlyContinue
            if (-not (Test-Path -LiteralPath $f.FullName)) { $removed++; $bytes += $size }
        }
    }
    if ($removed) { Say ("Removed {0} clio-core memory files ({1:N1} GB)" -f $removed, ($bytes / 1GB)) }
}

# Remove-ClioEntries: take CLIO's access entries off folders that are not CLIO's. The sandbox's
# receipt lists them (clio_agent.runtime.windows_entries). Programs in CLIO's containers and the
# sandbox accounts read these folders by them; the folders stay.
function Remove-ClioEntries {
    $receipt = Join-Path $ClioConfig 'sandbox\codex-windows-provisioned.json'
    if (-not (Test-Path -LiteralPath $receipt)) { return }
    try { $entries = @((Get-Content -LiteralPath $receipt -Raw -Encoding UTF8 | ConvertFrom-Json).entries | Where-Object { $_ }) }
    catch { Warn "The list of access entries cannot be read ($receipt): $_"; return }
    $icacls = Join-Path $env:SystemRoot 'System32\icacls.exe'
    $left = 0
    foreach ($entry in $entries) {
        if (-not (Test-Path -LiteralPath $entry.path)) { continue }
        foreach ($trustee in @($entry.trustees | Where-Object { $_ })) {
            # Files below may have entries of their own, as Python's packages do.
            $below = @(if ($entry.below) { '/T'; '/C' })
            & $icacls $entry.path '/remove:g' $trustee @below '/Q' | Out-Null
            if ($LASTEXITCODE -ne 0) { $left++ }
        }
        if ($entry.shielded) {
            & $icacls $entry.path '/inheritance:e' '/Q' | Out-Null
            if ($LASTEXITCODE -ne 0) { $left++ }
        }
    }
    if ($entries.Count) { Say "Removed CLIO's access entries from your folders" }
    if ($left) { Warn "$left access entries could not be removed; they are listed in $receipt" }
    else {
        # Kept configuration must not say that they are still there.
        $said = Get-Content -LiteralPath $receipt -Raw -Encoding UTF8 | ConvertFrom-Json
        $said.entries = @()
        [IO.File]::WriteAllText($receipt, ($said | ConvertTo-Json -Depth 6))
    }
}

# ---- self-relaunch from temp so we can delete our own location ------
if (-not $Relaunched) {
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("clio-uninstall-" + ([guid]::NewGuid().ToString('N')) + ".ps1")
    Copy-Item -Path $PSCommandPath -Destination $tmp -Force
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $tmp, '-Relaunched')
    if ($Yes)   { $argList += '-Yes' }
    if ($Purge) { $argList += '-Purge' }
    if ($PurgeCaches) { $argList += '-PurgeCaches' }
    if ($PurgeData) { $argList += '-PurgeData' }
    & powershell @argList
    $code = $LASTEXITCODE
    Remove-Item $tmp -ErrorAction SilentlyContinue
    exit $code
}

# ---- plan ------------------------------------------------------------
Write-Host ""
Write-Host "CLIO uninstall - the following will be removed:"
Write-Host "  application payloads in: $Prefix (unknown files retained)"
Write-Host "  launcher:        $LauncherCmd"
Write-Host "  launcher:        $LauncherPs1"
if (Test-Path -LiteralPath (Join-Path $Prefix 'clio-kit-owned.json')) {
    Write-Host "  clio-kit:        the uv tool this installation installed (clio-kit-owned.json)"
}
if ($Purge) {
    Write-Host "  clio config:     $ClioConfig  (will be removed)"
} else {
    Write-Host "  clio config:     $ClioConfig  (kept; pass -Purge to remove)"
}
if ($PurgeCaches) {
    Write-Host "  clio caches:     $ClioCache  (-PurgeCaches)"
} else {
    Write-Host "  clio caches:     $ClioCache  (kept; pass -PurgeCaches to remove)"
}
if ($PurgeData) {
    foreach ($dir in $PurgeDataDirs) { Write-Host "  clio data:       $dir  (-PurgeData: conversations, workspaces, memory)" }
} else {
    Write-Host "  clio data:       $ClioData  (kept; pass -PurgeData to remove)"
}
Write-Host ""

if (-not $Yes) {
    $ans = Read-Host "Proceed? [y/N]"
    if ($ans -ne 'y' -and $ans -ne 'Y') { Warn "aborted"; exit 1 }
}

# ---- stop the server -------------------------------------------------
# A recorded PID can be reused and the port can belong to another program (a dev
# server, another CLIO install), so only a process of this installation is stopped:
# it, or an ancestor started before it, runs from or names this install's prefix.
$Snapshot = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
$PrefixKey = [IO.Path]::GetFullPath($Prefix).TrimEnd('\', '/').ToLowerInvariant() + '\'
function Test-InstallProcess([int]$Id) {
    $byPid = @{}
    foreach ($p in $Snapshot) { $byPid[[int]$p.ProcessId] = $p }
    $proc = $byPid[$Id]
    for ($depth = 0; $proc -and $depth -lt 8; $depth++) {
        foreach ($text in @($proc.ExecutablePath, $proc.CommandLine)) {
            if ($text -and $text.ToLowerInvariant().Replace('/', '\').Contains($PrefixKey)) { return $true }
        }
        $parent = $byPid[[int]$proc.ParentProcessId]
        if (-not $parent -or ($proc.CreationDate -and $parent.CreationDate -and $parent.CreationDate -gt $proc.CreationDate)) { break }
        $proc = $parent
    }
    return $false
}
function Get-ProcessLabel([int]$Id) {
    $proc = $Snapshot | Where-Object { [int]$_.ProcessId -eq $Id } | Select-Object -First 1
    if ($proc -and $proc.ExecutablePath) { return "$($proc.Name), $($proc.ExecutablePath)" }
    if ($proc) { return $proc.Name }
    return 'unknown'
}
$serverPid = $null
if (Test-Path $PidFile) {
    $p = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($p) {
        $p = $p.Trim()
        if ($p -and (Get-Process -Id $p -ErrorAction SilentlyContinue)) {
            if (Test-InstallProcess ([int]$p)) { $serverPid = [int]$p }
            else { Warn "The recorded server pid $p is now another program ($(Get-ProcessLabel ([int]$p))); leaving it running" }
        }
    }
}
if (-not $serverPid) {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $owner = [int]$conn.OwningProcess
        if (Test-InstallProcess $owner) { $serverPid = $owner }
        else { Warn "Port $Port is held by pid $owner ($(Get-ProcessLabel $owner)), which is not part of this installation; leaving it running" }
    }
}
# Sweep any leftover server processes started from this prefix (zombies
# that never registered a pidfile - exactly the state install.ps1 hit).
# Exclude this uninstaller and its own ancestor chain so launching
# ``uninstall.ps1`` from inside ``$Prefix`` never kills itself.
$selfByPid = @{}
foreach ($proc in $Snapshot) { $selfByPid[[int]$proc.ProcessId] = $proc }
$selfAncestors = @{}
$cur = [int]$PID
for ($d = 0; $cur -and -not $selfAncestors.ContainsKey($cur) -and $d -lt 16; $d++) {
    $selfAncestors[$cur] = $true
    $pObj = $selfByPid[$cur]
    $cur = if ($pObj) { [int]$pObj.ParentProcessId } else { 0 }
}
$escaped = [regex]::Escape($Prefix)
$leftovers = @($Snapshot | Where-Object {
    -not $selfAncestors.ContainsKey([int]$_.ProcessId) -and
    $_.CommandLine -and $_.CommandLine -match 'clio-agent(-gact)?' -and $_.CommandLine -match $escaped
} | ForEach-Object { [int]$_.ProcessId })
$Stopped = @(Get-ClioProcessTree (@($serverPid) + $leftovers) $Snapshot)
if ($serverPid) {
    Say "Stopping CLIO server (pid $serverPid)"
    & cmd /d /c "taskkill /PID $serverPid /T /F >nul 2>nul"
    Start-Sleep -Milliseconds 500
} else {
    Say "No running CLIO server found"
}
foreach ($leftover in $leftovers) {
    if (-not (Get-Process -Id $leftover -ErrorAction SilentlyContinue)) { continue }
    Say "Killing leftover process (pid $leftover)"
    & cmd /d /c "taskkill /PID $leftover /T /F >nul 2>nul"
}
for ($i = 0; $i -lt 20; $i++) {
    if (-not @($Stopped | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })) { break }
    Start-Sleep -Milliseconds 250
}
Remove-CoreSegments $Stopped

# ---- clio-kit ----------------------------------------------------------
# install.ps1 records a clio-kit it installed in the user's uv tool folder while none was
# there (clio-kit-owned.json); only that one is uninstalled. A clio-kit it did not install
# is left alone, and so is the prefix's uv-python while any clio-kit still runs on it.
$KitRecord = Join-Path $Prefix 'clio-kit-owned.json'
$KitPython = Join-Path $Prefix 'uv-python'
$UvExe = (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $UvExe -and (Test-Path -LiteralPath (Join-Path $BinDir 'uv.exe'))) { $UvExe = Join-Path $BinDir 'uv.exe' }
function Invoke-ClioUvTool([hashtable]$ToolEnv, [string[]]$Arguments, [switch]$Quiet) {
    $saved = @{}
    foreach ($name in $ToolEnv.Keys) { $saved[$name] = [Environment]::GetEnvironmentVariable($name); [Environment]::SetEnvironmentVariable($name, $ToolEnv[$name]) }
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Quiet) { return @(& $UvExe @Arguments 2>$null | ForEach-Object { "$_" }) }
        return @(& $UvExe @Arguments 2>&1 | ForEach-Object { "$_" })
    } finally {
        $ErrorActionPreference = $SavedPreference
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    }
}
$KitRecorded = $null
if (Test-Path -LiteralPath $KitRecord) {
    try { $KitRecorded = Get-Content -Raw -LiteralPath $KitRecord | ConvertFrom-Json } catch { $KitRecorded = $null }
}
if ($KitRecorded -and $KitRecorded.tool_dir -and (Test-Path -LiteralPath (Join-Path $KitRecorded.tool_dir 'clio-kit'))) {
    if ($UvExe) {
        Say "Removing clio-kit, which this installation installed in $($KitRecorded.tool_dir)"
        $toolEnv = @{ UV_TOOL_DIR = $KitRecorded.tool_dir }
        if ($KitRecorded.bin_dir) { $toolEnv.UV_TOOL_BIN_DIR = $KitRecorded.bin_dir }
        $out = Invoke-ClioUvTool $toolEnv @('tool', 'uninstall', 'clio-kit')
        if (Test-Path -LiteralPath (Join-Path $KitRecorded.tool_dir 'clio-kit')) { Warn "clio-kit could not be removed: $($out -join ' ')" }
    } else {
        Warn "uv was not found, so clio-kit in $($KitRecorded.tool_dir) was kept"
    }
}
# Every clio-kit environment uv still has in the user's tool folder, or the recorded one.
# The prefix's own uv-tools goes with the prefix.
$KitPythonUsed = $false
$KitDirs = @()
if ($KitRecorded -and $KitRecorded.tool_dir) { $KitDirs += $KitRecorded.tool_dir }
if ($env:UV_TOOL_DIR) { $KitDirs += $env:UV_TOOL_DIR }
elseif ($UvExe) { $KitDirs += @(Invoke-ClioUvTool @{} @('tool', 'dir') -Quiet | Select-Object -First 1) }
$KitDirs += Join-Path $env:APPDATA 'uv\tools'
$KitPythonKey = [IO.Path]::GetFullPath($KitPython).TrimEnd('\') + '\'
$PrefixToolsKey = [IO.Path]::GetFullPath((Join-Path $Prefix 'uv-tools')).TrimEnd('\') + '\'
foreach ($dir in @($KitDirs | Where-Object { $_ } | ForEach-Object { "$_".Trim() } | Sort-Object -Unique)) {
    try {
        if (([IO.Path]::GetFullPath($dir).TrimEnd('\') + '\').StartsWith($PrefixToolsKey, [StringComparison]::OrdinalIgnoreCase)) { continue }
        $cfg = Join-Path $dir 'clio-kit\pyvenv.cfg'
        if (-not (Test-Path -LiteralPath $cfg)) { continue }
        $kitHome = "$(Get-Content -LiteralPath $cfg -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1)" -replace '^\s*home\s*=\s*', ''
        if ($kitHome -and ([IO.Path]::GetFullPath($kitHome.Trim()).TrimEnd('\') + '\').StartsWith($KitPythonKey, [StringComparison]::OrdinalIgnoreCase)) { $KitPythonUsed = $true }
    } catch { }
}
if ($KitPythonUsed) { Warn "Kept $KitPython and ${KitRecord}, since a clio-kit still runs on that Python" }

# ---- purge OS keyring entries before removing the installed runtime --
if ($Purge -and (Test-Path -LiteralPath $AgentPython)) {
    Say "Purging stored credentials for this CLIO home"
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $AgentPython -c 'from clio_agent.ui.auth_cli import run_auth_cli; raise SystemExit(run_auth_cli(["purge-home", "--yes"]))' 2>$null
    } finally { $ErrorActionPreference = $SavedPreference }
}

# ---- access entries on the person's folders ---------------------------
Remove-ClioEntries

# ---- remove files ----------------------------------------------------
foreach ($f in @($LauncherCmd, $LauncherPs1)) {
    if (Test-Path $f) { Say "Removing $f"; Remove-Item $f -Force -ErrorAction SilentlyContinue }
}
if (Test-Path $Prefix) {
    Say "Removing installed application payloads in $Prefix"
    $ResolvedPrefix = [IO.Path]::GetFullPath($Prefix)
    $Owned = @('clio-agent\.venv', 'clio-agent\web', 'uv-tools', 'gact.exe', 'uninstall.ps1', 'libexec\clio.ps1', 'libexec\clio.cmd', '_staging')
    if (-not $KitPythonUsed) { $Owned += @('uv-python', 'clio-kit-owned.json') }
    foreach ($relative in $Owned) {
        $OwnedPath = [IO.Path]::GetFullPath((Join-Path $ResolvedPrefix $relative))
        if (-not $OwnedPath.StartsWith($ResolvedPrefix + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid application path' }
        Remove-ClioTree $OwnedPath -Soft
    }
    $LibExecDir = Join-Path $ResolvedPrefix 'libexec'
    if ((Test-Path -LiteralPath $LibExecDir) -and -not (Get-ChildItem -LiteralPath $LibExecDir -Force -ErrorAction SilentlyContinue)) {
        Remove-Item -LiteralPath $LibExecDir -Force -ErrorAction SilentlyContinue
    }
    # What remains besides the folders the background deleter is removing (a clio-agent
    # folder holding only those goes with them).
    $Retained = @(Get-ChildItem -LiteralPath $ResolvedPrefix -Force -ErrorAction SilentlyContinue | Where-Object {
        if ($_.Name -match '\.removing-[0-9a-f]{8}$') { return $false }
        if ($_.PSIsContainer -and $_.Name -eq 'clio-agent') {
            return [bool]@(Get-ChildItem -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch '\.removing-[0-9a-f]{8}$' }).Count
        }
        return $true
    })
    if ($Retained.Count) {
        Warn "Retained user data and unknown files in ${Prefix}: $(($Retained | ForEach-Object { $_.Name }) -join ', ')"
    } elseif (Test-Path -LiteralPath $ResolvedPrefix) {
        $script:EmptyAfterRemoval.Add($ResolvedPrefix)
    }
}
# A live clio-core daemon still has the store open; its pid is recorded per host.
function Get-CoreDaemonPid {
    foreach ($pidFile in @(Get-ChildItem -Path (Join-Path $HostState 'core-hosts\*\clio-runtime.pid') -File -ErrorAction SilentlyContinue)) {
        $first = "$(Get-Content -LiteralPath $pidFile.FullName -ErrorAction SilentlyContinue | Select-Object -First 1)".Trim().Split()[0]
        $corePid = 0
        if ([int]::TryParse("$first", [ref]$corePid) -and (Get-Process -Id $corePid -ErrorAction SilentlyContinue)) { return $corePid }
    }
    return $null
}
if ($Purge) {
    if (Test-Path -LiteralPath $ResolvedConfig) { Say "Removing $ResolvedConfig"; Remove-ClioTree $ResolvedConfig }
    # gact owns its own configuration; retain it.
}
if ($PurgeData) {
    $corePid = Get-CoreDaemonPid
    if ($corePid) {
        Warn "The clio-core daemon (pid $corePid) is running; kept $($PurgeDataDirs -join ', ')."
    } else {
        foreach ($dir in $PurgeDataDirs) {
            if (Test-Path -LiteralPath $dir) {
                Say "Removing $dir"
                Remove-ClioTree $dir
                $parent = Split-Path -Parent $dir
                if ((Split-Path -Leaf $parent) -eq 'clio-agent' -and -not (Get-ChildItem -LiteralPath $parent -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue }
            }
        }
    }
}
# Folders older versions kept a document converter in. Nothing reads them any more, so they
# go with the application, whether or not the caches do.
foreach ($name in 'document-office', 'document-office-profiles', 'lo', 'office-fontconfig') {
    $old = Join-Path $ClioCache $name
    if (Test-Path -LiteralPath $old) {
        Say "Removing $old"
        Remove-ClioTree $old
    }
}
if ($PurgeCaches -and (Test-Path -LiteralPath $ClioCache)) {
    Say "Removing $ClioCache"
    Remove-ClioTree $ClioCache
}
Start-ClioTreeRemoval

Say "CLIO uninstalled."
if (-not $Purge -and (Test-Path $ClioConfig)) {
    Write-Host "  Agent config kept ($ClioConfig) - re-run with -Purge to remove"
}
if (-not $PurgeCaches -and (Test-Path -LiteralPath $ClioCache)) {
    Write-Host "  Agent caches kept ($ClioCache) - re-run with -PurgeCaches to remove"
}
exit 0
