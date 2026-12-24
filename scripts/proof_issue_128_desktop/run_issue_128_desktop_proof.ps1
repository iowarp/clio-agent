<#
.SYNOPSIS
  Hosted Windows proof for gact-tui #128: the Git-backed Marketplace journey on the
  exact installed CLIO Desktop (real WebView2 over CDP, its managed clio-agent and the
  bundled runtime's git/ssh), against a synthetic marketplace on a loopback git daemon.

.DESCRIPTION
  The bundle verification, CLIO_INSTALL_DOWNLOADS staging, silent NSIS install and
  no-network-fallback checks are reused verbatim from session 2bcab7e6's
  proof-issue-1437-desktop-prep (run_issue_1437_desktop_proof.ps1):
  Validates builder schema 1 `artifact-manifest.json` from `clio-windows-candidate-bundle`:
  - Requires exact `pins.clio_agent.commit` and `pins.gact_tui.commit`.
  - Verifies `artifacts.nsis_installer.{file,sha256,size_bytes}`,
    `artifacts.runtime_archive.{file,sha256,size_bytes}`, and
    `artifacts.pack_manifest.{file,sha256,content}` against files on disk and pack metadata.
  - Stages the verified archive as exact `pack.asset` under `CLIO_INSTALL_DOWNLOADS`
    before silent NSIS install, and rejects any network fallback.
  Then launches the installed Desktop three times with one isolated home and profile,
  with a real UI Quit (Ctrl+W, then the close prompt's Quit) between launches:
  refusals incl. unreachable SSH, clean reopen, pinned install, trust, provenance,
  Reload while pinned, Follow branch, restart persistence, uninstall, and removal
  persisting over a second restart. Synthetic disposable data only.
  Does not deploy or touch user SSH profiles. On the ephemeral hosted runner only, it
  sets (and clears) an HKLM WebView2 policy scoped to clio-desktop.exe for CDP.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)]
  [string]$BundleDir,

  [Parameter(Mandatory = $true)]
  [string]$ExpectedClioAgentCommit,

  [Parameter(Mandatory = $true)]
  [string]$ExpectedGactTuiCommit,

  [Parameter(Mandatory = $true)]
  [string]$EvidenceDir,

  [Parameter(Mandatory = $false)]
  [string]$WorkRoot = $(if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP 'issue-128-desktop' } else { throw 'Pass -WorkRoot when RUNNER_TEMP is unset' }),

  # gact-tui web/src/locales/el/messages.po at the pinned commit, for the one Greek view.
  [Parameter(Mandatory = $false)]
  [string]$ElPo = '',

  [Parameter(Mandatory = $false)]
  [switch]$PreflightOnly
)

$ErrorActionPreference = 'Stop'

function Assert-HexString {
  param([string]$Value, [int]$Length, [string]$Label)
  if ([string]::IsNullOrWhiteSpace($Value) -or $Value -notmatch "^[0-9a-fA-F]{$Length}$") {
    throw "$Label must be a $Length-character hex string (got '$Value')"
  }
  return $Value.ToLowerInvariant()
}

function Resolve-SafeBundleFile {
  param([string]$RootFull, [string]$RelativeFile, [string]$Label)
  if ([string]::IsNullOrWhiteSpace($RelativeFile)) {
    throw "Manifest entry '$Label' is missing .file"
  }
  if ([System.IO.Path]::IsPathRooted($RelativeFile)) {
    throw "Manifest entry '$Label' .file must be relative (got '$RelativeFile')"
  }
  $combined = [System.IO.Path]::GetFullPath((Join-Path $RootFull $RelativeFile))
  $prefix = if ($RootFull.EndsWith([System.IO.Path]::DirectorySeparatorChar)) { $RootFull } else { $RootFull + [System.IO.Path]::DirectorySeparatorChar }
  if (-not $combined.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Manifest entry '$Label' .file escapes BundleDir: '$RelativeFile'"
  }
  if (-not (Test-Path -LiteralPath $combined -PathType Leaf)) {
    throw "Manifest entry '$Label' file not found at $combined"
  }
  return $combined
}

function Assert-ArtifactEntry {
  param([object]$Entry, [string]$RootFull, [string]$Label, [bool]$RequireSize = $true)
  if ($null -eq $Entry) { throw "artifact-manifest.json is missing artifacts.$Label" }
  $path = Resolve-SafeBundleFile -RootFull $RootFull -RelativeFile ([string]$Entry.file) -Label "artifacts.$Label"
  $expectedSha = Assert-HexString -Value ([string]$Entry.sha256) -Length 64 -Label "artifacts.$Label.sha256"
  $actualSize = (Get-Item -LiteralPath $path).Length
  if ($RequireSize -or $null -ne $Entry.size_bytes) {
    if ($null -eq $Entry.size_bytes) {
      throw "artifact-manifest.json is missing artifacts.$Label.size_bytes"
    }
    $expectedSize = [int64]$Entry.size_bytes
    if ($expectedSize -le 0) {
      throw "artifacts.$Label.size_bytes must be > 0 (got $expectedSize)"
    }
    if ($actualSize -ne $expectedSize) {
      throw "Size mismatch for artifacts.$Label ($path): expected $expectedSize bytes, got $actualSize"
    }
  }
  $actualSha = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actualSha -ne $expectedSha) {
    throw "SHA-256 mismatch for artifacts.$Label ($path): expected $expectedSha, got $actualSha"
  }
  return [pscustomobject]@{
    Path = $path
    File = [string]$Entry.file
    Sha256 = $actualSha
    SizeBytes = $actualSize
  }
}

function Get-FreePortBlock {
  param([int]$Count = 5)
  for ($attempt = 0; $attempt -lt 64; $attempt += 1) {
    $base = Get-Random -Minimum 24000 -Maximum 58000
    $listeners = @()
    $ok = $true
    try {
      for ($offset = 0; $offset -lt $Count; $offset += 1) {
        $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $base + $offset)
        $l.Start()
        $listeners += $l
      }
    } catch {
      $ok = $false
    } finally {
      foreach ($l in $listeners) { $l.Stop() }
    }
    if ($ok) { return $base }
  }
  throw "Could not reserve a contiguous $Count-port loopback block"
}

function Stop-ProcessTreeByPid {
  param([int]$RootPid)
  if ($RootPid -le 0) { return }
  $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $RootPid" -ErrorAction SilentlyContinue)
  foreach ($child in $children) {
    Stop-ProcessTreeByPid -RootPid ([int]$child.ProcessId)
  }
  Stop-Process -Id $RootPid -Force -ErrorAction SilentlyContinue
}

$expectedAgentSha = Assert-HexString -Value $ExpectedClioAgentCommit -Length 40 -Label 'ExpectedClioAgentCommit'
$expectedGactSha = Assert-HexString -Value $ExpectedGactTuiCommit -Length 40 -Label 'ExpectedGactTuiCommit'

New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
New-Item -ItemType Directory -Path $WorkRoot -Force | Out-Null

$bundleRootFull = (Resolve-Path -LiteralPath $BundleDir).Path
$manifestPath = Join-Path $bundleRootFull 'artifact-manifest.json'
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
  throw "Missing artifact-manifest.json in $bundleRootFull"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8 | ConvertFrom-Json

# 1. Validate builder schema 1 and exact product pins.
if ([int]$manifest.schema -ne 1) {
  throw "Unsupported artifact-manifest.json schema '$($manifest.schema)' (expected 1)"
}
if ($null -eq $manifest.pins -or $null -eq $manifest.pins.clio_agent -or $null -eq $manifest.pins.gact_tui) {
  throw 'artifact-manifest.json is missing pins.clio_agent or pins.gact_tui'
}
$manifestAgentSha = Assert-HexString -Value ([string]$manifest.pins.clio_agent.commit) -Length 40 -Label 'pins.clio_agent.commit'
$manifestGactSha = Assert-HexString -Value ([string]$manifest.pins.gact_tui.commit) -Length 40 -Label 'pins.gact_tui.commit'
if ($manifestAgentSha -ne $expectedAgentSha) {
  throw "clio_agent pin mismatch: expected $expectedAgentSha, manifest has $manifestAgentSha"
}
if ($manifestGactSha -ne $expectedGactSha) {
  throw "gact_tui pin mismatch: expected $expectedGactSha, manifest has $manifestGactSha"
}

# 2. Validate nsis_installer, runtime_archive, and pack_manifest files, sizes, hashes, and pack metadata.
if ($null -eq $manifest.artifacts) {
  throw 'artifact-manifest.json is missing artifacts object'
}
$nsisInfo = Assert-ArtifactEntry -Entry $manifest.artifacts.nsis_installer -RootFull $bundleRootFull -Label 'nsis_installer' -RequireSize $true
$archiveInfo = Assert-ArtifactEntry -Entry $manifest.artifacts.runtime_archive -RootFull $bundleRootFull -Label 'runtime_archive' -RequireSize $true
$packInfo = Assert-ArtifactEntry -Entry $manifest.artifacts.pack_manifest -RootFull $bundleRootFull -Label 'pack_manifest' -RequireSize $false

$packDisk = Get-Content -LiteralPath $packInfo.Path -Raw -Encoding utf8 | ConvertFrom-Json
$packContentRaw = $manifest.artifacts.pack_manifest.content
if ($null -eq $packContentRaw) {
  throw 'artifact-manifest.json is missing artifacts.pack_manifest.content'
}
$packEmbedded = if ($packContentRaw -is [string]) {
  $packContentRaw | ConvertFrom-Json
} else {
  $packContentRaw
}

# Cross-check disk pack manifest against embedded manifest content across all fields.
$diskProps = @($packDisk.PSObject.Properties | ForEach-Object { $_.Name })
$embProps = @($packEmbedded.PSObject.Properties | ForEach-Object { $_.Name })
$allPackFields = @($diskProps + $embProps | Select-Object -Unique)
if ($allPackFields.Count -eq 0) {
  throw 'pack_manifest has no fields'
}
foreach ($field in $allPackFields) {
  $diskHas = $diskProps -contains $field
  $embHas = $embProps -contains $field
  if ($diskHas -ne $embHas) {
    throw "pack_manifest field presence mismatch for '$field' (file=$diskHas, manifest.content=$embHas)"
  }
  $diskJson = ($packDisk.$field | ConvertTo-Json -Depth 10 -Compress)
  $embJson = ($packEmbedded.$field | ConvertTo-Json -Depth 10 -Compress)
  if ($diskJson -ne $embJson) {
    throw "pack_manifest mismatch on field '$field': file has $diskJson, manifest.content has $embJson"
  }
}

if ([int]$packDisk.schema -ne 1) {
  throw "Unsupported pack_manifest schema '$($packDisk.schema)' (expected 1)"
}
if ([string]$packDisk.archive -ne 'gact-runtime.tar.zst') {
  throw "Unexpected pack_manifest.archive '$($packDisk.archive)' (expected 'gact-runtime.tar.zst')"
}
$packSha = Assert-HexString -Value ([string]$packDisk.sha256) -Length 64 -Label 'pack_manifest.sha256'
if ($packSha -ne $archiveInfo.Sha256) {
  throw "pack_manifest.sha256 ($packSha) does not match runtime_archive.sha256 ($($archiveInfo.Sha256))"
}
$packBytes = [int64]$packDisk.archive_bytes
if ($packBytes -le 0 -or $packBytes -ne $archiveInfo.SizeBytes) {
  throw "pack_manifest.archive_bytes ($packBytes) does not match runtime_archive.size_bytes ($($archiveInfo.SizeBytes))"
}
$packAsset = [string]$packDisk.asset
if ([string]::IsNullOrWhiteSpace($packAsset) -or $packAsset.StartsWith('.') -or $packAsset -notmatch '^[A-Za-z0-9._+-]+$') {
  throw "Invalid pack_manifest.asset filename: '$packAsset'"
}
if (-not [string]::IsNullOrWhiteSpace([string]$packDisk.source_commit)) {
  $packCommit = ([string]$packDisk.source_commit).Trim().ToLowerInvariant()
  if (-not $expectedAgentSha.StartsWith($packCommit, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "pack_manifest.source_commit ($packCommit) does not match expected clio_agent commit ($expectedAgentSha)"
  }
}

# 3. Stage the verified runtime archive as exact pack.asset under CLIO_INSTALL_DOWNLOADS before NSIS.
$downloadsDir = Join-Path $WorkRoot 'clio-downloads'
if (Test-Path -LiteralPath $downloadsDir) {
  Remove-Item -LiteralPath $downloadsDir -Recurse -Force
}
New-Item -ItemType Directory -Path $downloadsDir -Force | Out-Null
$stagedArchivePath = Join-Path $downloadsDir $packAsset
Copy-Item -LiteralPath $archiveInfo.Path -Destination $stagedArchivePath -Force

$stagedSize = (Get-Item -LiteralPath $stagedArchivePath).Length
$stagedSha = (Get-FileHash -LiteralPath $stagedArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($stagedSize -ne $archiveInfo.SizeBytes -or $stagedSha -ne $archiveInfo.Sha256) {
  throw "Staged CLIO_INSTALL_DOWNLOADS archive integrity check failed at $stagedArchivePath"
}

if ($PreflightOnly) {
  @{
    schema = 1
    preflight_only = $true
    verified_pins = @{
      clio_agent = $manifestAgentSha
      gact_tui = $manifestGactSha
    }
    verified_artifacts = @{
      nsis_installer = @{ file = $nsisInfo.File; sha256 = $nsisInfo.Sha256; size_bytes = $nsisInfo.SizeBytes }
      runtime_archive = @{ file = $archiveInfo.File; sha256 = $archiveInfo.Sha256; size_bytes = $archiveInfo.SizeBytes }
      pack_manifest = @{ file = $packInfo.File; sha256 = $packInfo.Sha256; asset = $packAsset }
    }
    staged_download_asset = $packAsset
    staged_download_path = $stagedArchivePath
  } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'manifest-verification.json') -Encoding utf8
  Write-Host "Preflight validation passed; staged CLIO_INSTALL_DOWNLOADS\$packAsset"
  exit 0
}

$installDir = Join-Path $WorkRoot 'clio-installed'
$runtimeInstallLog = Join-Path $EvidenceDir 'runtime-install.log'
if (Test-Path -LiteralPath $runtimeInstallLog) {
  Remove-Item -LiteralPath $runtimeInstallLog -Force
}
$env:CLIO_INSTALL_DOWNLOADS = $downloadsDir
$env:CLIO_INSTALL_LOG = $runtimeInstallLog

Write-Host "Installing verified CLIO Desktop ($($nsisInfo.File)) silently into $installDir with CLIO_INSTALL_DOWNLOADS\$packAsset ..."
$installer = Start-Process -FilePath $nsisInfo.Path -ArgumentList @('/S', "/D=$installDir") -WindowStyle Hidden -PassThru
if (-not $installer.WaitForExit(1200000)) {
  Stop-ProcessTreeByPid -RootPid $installer.Id
  throw 'NSIS installer timed out after 20 minutes'
}
if ($installer.ExitCode -ne 0) {
  throw "NSIS installer failed with exit code $($installer.ExitCode)"
}

$desktopExe = Join-Path $installDir 'clio-desktop.exe'
$installedPackManifest = Join-Path $installDir 'gact-runtime.pack.json'
$installedPackReceipt = Join-Path $installDir 'data\bundled-runtime\pack.sha256'
$installedRuntimeLog = Join-Path $installDir 'data\runtime-install.log'
$runtimeManifest = Join-Path $installDir 'data\bundled-runtime\gact-runtime\runtime.json'
if (-not (Test-Path -LiteralPath $desktopExe -PathType Leaf)) { throw "Missing $desktopExe" }
Write-Host "NSIS install finished; the runtime unpacks on the first Desktop launch from CLIO_INSTALL_DOWNLOADS."

# The installer only lays down Desktop; its first launch unpacks the staged runtime.
# Wait for that unpack (bounded), then verify it came from the verified archive only.
function Assert-InstalledRuntime {
  param([object]$Desktop, [int]$TimeoutSeconds = 900)
  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  while (-not ((Test-Path -LiteralPath $runtimeManifest -PathType Leaf) -and (Test-Path -LiteralPath $installedPackReceipt -PathType Leaf))) {
    if ($Desktop.Proc.HasExited) { throw "Desktop exited ($($Desktop.Proc.ExitCode)) before the runtime was unpacked" }
    if ((Get-Date) -gt $deadline) { throw "The runtime was not unpacked within ${TimeoutSeconds}s of the first launch" }
    Start-Sleep -Seconds 2
  }
  Start-Sleep -Seconds 2
  if (-not (Test-Path -LiteralPath $installedPackManifest -PathType Leaf)) { throw "Missing $installedPackManifest" }
  if ((Test-Path -LiteralPath $installedRuntimeLog -PathType Leaf) -and -not (Test-Path -LiteralPath $runtimeInstallLog -PathType Leaf)) {
    Copy-Item -LiteralPath $installedRuntimeLog -Destination $runtimeInstallLog -Force
  }

  # Verify installed pack manifest and receipt match the bundle manifest exactly.
  $installedPackSha = (Get-FileHash -LiteralPath $installedPackManifest -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($installedPackSha -ne $packInfo.Sha256) {
    throw "Installed gact-runtime.pack.json SHA-256 ($installedPackSha) differs from bundle pack_manifest ($($packInfo.Sha256))"
  }
  $receiptSha = (Get-Content -LiteralPath $installedPackReceipt -Raw -Encoding utf8).Trim().ToLowerInvariant()
  if ($receiptSha -ne $archiveInfo.Sha256) {
    throw "Installed runtime pack.sha256 receipt ($receiptSha) differs from verified runtime_archive ($($archiveInfo.Sha256))"
  }

  # Reject any network fallback during runtime unpack (runtime_pack.rs PackOrigin::Url strings).
  # A file log exists only in --prepare-runtime mode; an ordinary first launch reports unpack
  # progress in its window, so the pack.sha256 receipt (= verified archive SHA) is the proof.
  $logCandidates = @(@($installedRuntimeLog, $runtimeInstallLog) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
  $installLogStatus = 'not_written_on_ordinary_launch'
  if ($logCandidates.Count -gt 0) {
    $combinedInstallLog = ($logCandidates | ForEach-Object { Get-Content -LiteralPath $_ -Raw -Encoding utf8 }) -join "`n"
    foreach ($forbidden in @(
      'trying the release download instead.',
      'Downloading and unpacking the CLIO runtime...',
      'download the CLIO runtime from'
    )) {
      if ($combinedInstallLog.Contains($forbidden)) {
        throw "Rejected network fallback during runtime install: found '$forbidden' in runtime-install.log"
      }
    }
    $installLogStatus = if ($combinedInstallLog.Contains('Unpacking the CLIO runtime while it downloads...')) { 'local_download_marker' } else { 'no_unpack_lines' }
  }

  @{
    schema = 1
    verified_pins = @{
      clio_agent = $manifestAgentSha
      gact_tui = $manifestGactSha
    }
    verified_artifacts = @{
      nsis_installer = @{ file = $nsisInfo.File; sha256 = $nsisInfo.Sha256; size_bytes = $nsisInfo.SizeBytes }
      runtime_archive = @{ file = $archiveInfo.File; sha256 = $archiveInfo.Sha256; size_bytes = $archiveInfo.SizeBytes }
      pack_manifest = @{ file = $packInfo.File; sha256 = $packInfo.Sha256; asset = $packAsset }
    }
    staged_download_asset = $packAsset
    runtime_unpacked_on_first_launch = $true
    runtime_receipt_matches_verified_archive = $true
    install_log = $installLogStatus
    network_fallback_detected = $false
  } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'manifest-verification.json') -Encoding utf8
  Write-Host "Runtime unpacked; receipt matches the verified archive (install log: $installLogStatus)."
}

# ---------------------------------------------------------------------------
# gact-tui #128: the Git-backed Marketplace journey on the installed Desktop.
# ---------------------------------------------------------------------------

function Get-DescendantProcesses {
  param([int]$RootPid)
  $found = @()
  $queue = [System.Collections.Generic.Queue[int]]::new()
  $queue.Enqueue($RootPid)
  while ($queue.Count -gt 0) {
    $parent = $queue.Dequeue()
    foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $parent" -ErrorAction SilentlyContinue)) {
      $found += [pscustomobject]@{ pid = [int]$child.ProcessId; name = [string]$child.Name }
      $queue.Enqueue([int]$child.ProcessId)
    }
  }
  return $found
}

function Get-CorePid {
  $pidFile = Join-Path $WorkRoot 'core-supervision\clio-runtime.pid'
  if (-not (Test-Path -LiteralPath $pidFile -PathType Leaf)) { return 0 }
  $value = 0
  [void][int]::TryParse((((Get-Content -LiteralPath $pidFile -Raw -Encoding utf8).Trim()) -split '\s+')[0], [ref]$value)
  return $value
}

function Test-ProcessAlive {
  param([int]$ProcessId)
  return $ProcessId -gt 0 -and $null -ne (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Invoke-Driver {
  param([string]$Phase, [string]$CdpUrl = '')
  $driverArgs = @(
    $driverScript,
    '--phase', $Phase,
    '--out-dir', $EvidenceDir,
    '--state-file', $stateFile,
    '--repo-dir', $repoDir,
    '--git-port', [string]$gitPort,
    '--name', $repoName
  )
  if ($CdpUrl) { $driverArgs += @('--cdp-url', $CdpUrl) }
  if ($ElPo -and (Test-Path -LiteralPath $ElPo -PathType Leaf)) { $driverArgs += @('--el-po', $ElPo) }
  & node @driverArgs
  if ($LASTEXITCODE -ne 0) { throw "Desktop #128 driver phase '$Phase' failed with exit code $LASTEXITCODE" }
}

function Set-HostedWebView2CdpPolicy {
  param([int]$Port)
  # WebView2 >= 150 ignores WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS for elevated processes,
  # and hosted runners are elevated. On the ephemeral runner only, scope an HKLM policy
  # to clio-desktop.exe (same approach as the builder's own upgrade proof).
  if ($env:GITHUB_ACTIONS -ne 'true') { return }
  New-Item -Path $script:Wv2PolicyKey -Force | Out-Null
  New-ItemProperty -Path $script:Wv2PolicyKey -Name 'clio-desktop.exe' -PropertyType String -Force `
    -Value "--remote-debugging-port=$Port --remote-allow-origins=*" | Out-Null
}
function Clear-HostedWebView2CdpPolicy {
  if ($env:GITHUB_ACTIONS -ne 'true') { return }
  Remove-ItemProperty -Path $script:Wv2PolicyKey -Name 'clio-desktop.exe' -ErrorAction SilentlyContinue
}
$script:Wv2PolicyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments'

function Start-Desktop {
  param([int]$Launch, [int]$CdpTimeoutSeconds = 120)
  $cdpPort = Get-FreePortBlock -Count 1
  $env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$cdpPort --remote-allow-origins=*"
  Set-HostedWebView2CdpPolicy -Port $cdpPort
  $proc = Start-Process -FilePath $desktopExe -WorkingDirectory $WorkRoot -PassThru `
    -RedirectStandardOutput (Join-Path $EvidenceDir "desktop-$Launch.log") `
    -RedirectStandardError (Join-Path $EvidenceDir "desktop-$Launch.err.log")
  [void]$proc.Handle
  $cdpUrl = "http://127.0.0.1:$cdpPort"
  $deadline = (Get-Date).AddSeconds($CdpTimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) { throw "clio-desktop.exe launch $Launch exited early ($($proc.ExitCode))" }
    try {
      $ver = Invoke-RestMethod -Uri "$cdpUrl/json/version" -TimeoutSec 2
      if ($ver.webSocketDebuggerUrl) {
        Write-Host "Launch ${Launch}: WebView2 CDP ready at $cdpUrl (pid $($proc.Id))"
        return [pscustomobject]@{ Proc = $proc; CdpUrl = $cdpUrl; Launch = $Launch }
      }
    } catch {
      Start-Sleep -Milliseconds 250
    }
  }
  throw "Launch ${Launch}: WebView2 did not expose CDP at $cdpUrl within ${CdpTimeoutSeconds}s"
}

# Quit through the close prompt's Quit button, then wait for Desktop and everything it
# started to end on their own. Nothing is force-stopped before the grace period ends.
function Stop-DesktopThroughUi {
  param([object]$Desktop)
  $tree = @(Get-DescendantProcesses -RootPid $Desktop.Proc.Id)
  $corePid = Get-CorePid
  $started = Get-Date
  Invoke-Driver -Phase 'quit' -CdpUrl $Desktop.CdpUrl
  $exited = $Desktop.Proc.WaitForExit(120000)
  $exitSeconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
  $survivors = @()
  if ($exited) {
    $graceEnd = (Get-Date).AddSeconds(60)
    do {
      $survivors = @($tree | Where-Object { $_.pid -ne $corePid -and (Test-ProcessAlive $_.pid) })
      if ($survivors.Count -eq 0) { break }
      Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $graceEnd)
  }
  $record = [ordered]@{
    launch = $Desktop.Launch
    desktop_exited = $exited
    desktop_exit_code = if ($exited) { $Desktop.Proc.ExitCode } else { $null }
    seconds_to_exit = $exitSeconds
    started_processes = $tree
    survivors_after_60s = $survivors
    core_pid = $corePid
    core_alive_after_quit = Test-ProcessAlive $corePid
  }
  $script:quits += [pscustomobject]$record
  $record | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $EvidenceDir "quit-$($Desktop.Launch).json") -Encoding utf8
  if (-not $exited) {
    Stop-ProcessTreeByPid -RootPid $Desktop.Proc.Id
    throw "Launch $($Desktop.Launch): Desktop did not exit within 120s of the UI Quit"
  }
  # A survivor would hold this home's ports or files and spoil the relaunch; record it,
  # end it by PID, and fail the run at the end unless survivors are explicitly allowed.
  foreach ($survivor in $survivors) { Stop-ProcessTreeByPid -RootPid $survivor.pid }
  Write-Host "Launch $($Desktop.Launch): Desktop exited after the UI Quit in ${exitSeconds}s; survivors: $($survivors.Count); core alive: $($record.core_alive_after_quit)"
}

$repoName = 'mkt-git-desktop'
$gitRoot = Join-Path $WorkRoot 'git-sources'
$repoDir = Join-Path $gitRoot $repoName
$stateFile = Join-Path $WorkRoot 'journey-state.json'
$driverScript = Join-Path $PSScriptRoot 'issue_128_desktop_driver.mjs'
$gitPort = 0
$gitDaemon = $null
$desktop = $null
$script:quits = @()
$summary = [ordered]@{ schema = 1; artifact_pins = @{ clio_agent = $manifestAgentSha; gact_tui = $manifestGactSha }; phases = [ordered]@{} }

# The person's Desktop environment: this install's own home and state, nothing inherited.
foreach ($name in @([System.Environment]::GetEnvironmentVariables().Keys)) {
  if ([string]$name -like 'CLIO_*' -or [string]$name -like 'GACT_*') {
    Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
  }
}
$corePort = Get-FreePortBlock -Count 5
$webviewProfile = Join-Path $WorkRoot 'webview2-profile'
New-Item -ItemType Directory -Path (Join-Path $WorkRoot 'core-supervision'), $webviewProfile -Force | Out-Null
$env:CLIO_AGENT_HOME = Join-Path $installDir 'data\clio-agent'
$env:CLIO_DESKTOP_HOME = Join-Path $WorkRoot 'desktop-state'
$env:CLIO_RUNTIME_STATE_DIR = Join-Path $WorkRoot 'core-supervision'
$env:CLIO_ARC_CTE_DIR = Join-Path $WorkRoot 'cte'
$env:CLIO_CORE_PORT = [string]$corePort
$env:CLIO_ARC_CTE_FILE_CAPACITY = '64MB'
$env:CLIO_ARC_CTE_RAM_CAPACITY = '64MB'
$env:CLIO_ENV_FILE_LOADED = '1'
$env:CLIO_GACT_URL = 'http://127.0.0.1:9'
$env:WEBVIEW2_USER_DATA_FOLDER = $webviewProfile
# The first launch unpacks the runtime from the verified staged archive only.
$env:CLIO_INSTALL_DOWNLOADS = $downloadsDir
$env:CLIO_INSTALL_LOG = $runtimeInstallLog
try {
  # 1. A synthetic Git marketplace on a loopback git daemon (Git for Windows on the runner).
  New-Item -ItemType Directory -Path $gitRoot -Force | Out-Null
  Invoke-Driver -Phase 'seed'
  $gitPort = Get-FreePortBlock -Count 1
  $gitDaemon = Start-Process -FilePath 'git' -PassThru -WindowStyle Hidden `
    -ArgumentList @('daemon', '--export-all', '--reuseaddr', "--base-path=$gitRoot", '--listen=127.0.0.1', "--port=$gitPort", '--verbose', $gitRoot) `
    -RedirectStandardOutput (Join-Path $EvidenceDir 'git-daemon.log') `
    -RedirectStandardError (Join-Path $EvidenceDir 'git-daemon.err.log')
  Write-Host "Synthetic marketplace served at git://127.0.0.1:$gitPort/$repoName"

  # 2. First launch: refusals, reopen, install, trust, provenance, pinned reload, follow.
  $desktop = Start-Desktop -Launch 1 -CdpTimeoutSeconds 900
  Assert-InstalledRuntime -Desktop $desktop
  $summary.runtime_unpacked_from_verified_archive = $true
  Invoke-Driver -Phase 'pre' -CdpUrl $desktop.CdpUrl
  $summary.phases.pre = 'passed'
  Stop-DesktopThroughUi -Desktop $desktop

  # 3. Second launch with the same profile and home: it survived; then uninstall.
  $desktop = Start-Desktop -Launch 2
  Invoke-Driver -Phase 'post' -CdpUrl $desktop.CdpUrl
  $summary.phases.post = 'passed'
  # Same launch, separate from the Marketplace: Greek delete of one synthetic agent.
  Invoke-Driver -Phase 'agentdel' -CdpUrl $desktop.CdpUrl
  $summary.phases.agentdel = 'passed'
  $observations = Get-Content -LiteralPath (Join-Path $EvidenceDir 'observations.json') -Raw | ConvertFrom-Json
  $summary.agent_delete_el = $observations.'agentdel.verdict'
  Write-Host "Greek agent delete: $($summary.agent_delete_el.result) ($(@($summary.agent_delete_el.reasons) -join '; '))"
  Stop-DesktopThroughUi -Desktop $desktop

  # 4. Third launch: the removal persisted.
  $desktop = Start-Desktop -Launch 3
  Invoke-Driver -Phase 'final' -CdpUrl $desktop.CdpUrl
  $summary.phases.final = 'passed'
  Stop-DesktopThroughUi -Desktop $desktop
  $desktop = $null

  $unclean = @($script:quits | Where-Object { $_.survivors_after_60s.Count -gt 0 })
  $summary.quits_clean = $unclean.Count -eq 0
  if ($unclean.Count -gt 0) {
    throw "UI Quit left processes running after launch(es) $(@($unclean | ForEach-Object { $_.launch }) -join ', ') (see quit-*.json)"
  }
} finally {
  $summary.quits = $script:quits
  $summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'summary.json') -Encoding utf8
  if ($desktop -and -not $desktop.Proc.HasExited) {
    Stop-ProcessTreeByPid -RootPid $desktop.Proc.Id
  }
  $corePid = Get-CorePid
  if (Test-ProcessAlive $corePid) { Stop-ProcessTreeByPid -RootPid $corePid }
  if ($gitDaemon -and -not $gitDaemon.HasExited) {
    Stop-ProcessTreeByPid -RootPid $gitDaemon.Id
  }
  if (Test-Path -LiteralPath $stateFile -PathType Leaf) {
    Copy-Item -LiteralPath $stateFile -Destination (Join-Path $EvidenceDir 'journey-state.json') -Force
  }
  Clear-HostedWebView2CdpPolicy
}
