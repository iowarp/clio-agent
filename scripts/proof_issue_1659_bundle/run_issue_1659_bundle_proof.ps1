<#
.SYNOPSIS
  Hosted Windows runner orchestrator for the Activity backlog proof using the
  verified candidate bundle (exact shipped gact-runtime + exact shipped artifacts.web_dist,
  no rebuild).

.DESCRIPTION
  Validates builder schema 1 `artifact-manifest.json`:
  - Requires exact `pins.clio_agent.commit` and `pins.gact_tui.commit`.
  - Verifies `artifacts.runtime_archive.{file,sha256,size_bytes}`,
    `artifacts.pack_manifest.{file,sha256,content}`, and
    `artifacts.web_dist.{file,sha256,size_bytes,file_count,extract_root}`
    (`extract_root` must equal `web-dist`) on disk.
  - Extracts `artifacts.web_dist` (with zip-slip rejection) and requires `web-dist/index.html`.
  - Extracts `artifacts.runtime_archive` (*.tar.zst, with path-traversal rejection) and
    launches the exact shipped runtime described by `gact-runtime/runtime.json` against a
    local scripted OpenAI server — zero rebuild of Web or runtime.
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
  [string]$WorkRoot = $(if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP 'issue-1659-bundle' } else { throw 'Pass -WorkRoot when RUNNER_TEMP is unset' }),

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

function Expand-SafeZip {
  param(
    [string]$ZipPath,
    [string]$DestDir,
    [string]$RequiredRoot = ''
  )
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  if (Test-Path -LiteralPath $DestDir) {
    Remove-Item -LiteralPath $DestDir -Recurse -Force
  }
  New-Item -ItemType Directory -Path $DestDir -Force | Out-Null
  $destFull = [System.IO.Path]::GetFullPath($DestDir)
  $prefix = if ($destFull.EndsWith([System.IO.Path]::DirectorySeparatorChar)) { $destFull } else { $destFull + [System.IO.Path]::DirectorySeparatorChar }
  $extractedFileCount = 0
  $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
  try {
    foreach ($entry in $archive.Entries) {
      $normName = $entry.FullName.Replace('\', '/')
      if (-not [string]::IsNullOrEmpty($RequiredRoot)) {
        $rootPrefix = "$RequiredRoot/"
        if ($normName -ne $RequiredRoot -and -not $normName.StartsWith($rootPrefix, [System.StringComparison]::Ordinal)) {
          throw "ZIP entry '$($entry.FullName)' is outside required extract_root '$RequiredRoot'"
        }
      }
      $target = [System.IO.Path]::GetFullPath((Join-Path $destFull $entry.FullName))
      if (-not $target.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "ZIP entry escapes destination directory: '$($entry.FullName)'"
      }
      if ($entry.FullName.EndsWith('/') -or $entry.FullName.EndsWith('\')) {
        New-Item -ItemType Directory -Path $target -Force | Out-Null
      } else {
        $parent = Split-Path -Parent $target
        if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
        $extractedFileCount += 1
      }
    }
  } finally {
    $archive.Dispose()
  }
  return $extractedFileCount
}

function Get-FreePortBlock {
  param([int]$Count = 1)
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

# 2. Validate runtime_archive, pack_manifest, and web_dist files, sizes, hashes, and pack metadata.
if ($null -eq $manifest.artifacts) {
  throw 'artifact-manifest.json is missing artifacts object'
}
$archiveInfo = Assert-ArtifactEntry -Entry $manifest.artifacts.runtime_archive -RootFull $bundleRootFull -Label 'runtime_archive' -RequireSize $true
$packInfo = Assert-ArtifactEntry -Entry $manifest.artifacts.pack_manifest -RootFull $bundleRootFull -Label 'pack_manifest' -RequireSize $false
$webDistEntry = $manifest.artifacts.web_dist
$webDistInfo = Assert-ArtifactEntry -Entry $webDistEntry -RootFull $bundleRootFull -Label 'web_dist' -RequireSize $true

if ($null -eq $webDistEntry.extract_root -or ([string]$webDistEntry.extract_root) -cne 'web-dist') {
  throw "artifacts.web_dist.extract_root must equal 'web-dist' (got '$($webDistEntry.extract_root)')"
}
$webExtractRoot = [string]$webDistEntry.extract_root

if ($null -eq $webDistEntry.file_count) {
  throw 'artifact-manifest.json is missing artifacts.web_dist.file_count'
}
$expectedWebFileCount = 0
if (-not [int]::TryParse(([string]$webDistEntry.file_count), [ref]$expectedWebFileCount) -or $expectedWebFileCount -le 0) {
  throw "artifacts.web_dist.file_count must be a positive integer (got '$($webDistEntry.file_count)')"
}

$packDisk = Get-Content -LiteralPath $packInfo.Path -Raw -Encoding utf8 | ConvertFrom-Json
$packContentRaw = $manifest.artifacts.pack_manifest.content
if ($null -eq $packContentRaw) {
  throw 'artifact-manifest.json is missing artifacts.pack_manifest.content'
}
$packEmbedded = if ($packContentRaw -is [string]) { $packContentRaw | ConvertFrom-Json } else { $packContentRaw }

$diskProps = @($packDisk.PSObject.Properties | ForEach-Object { $_.Name })
$embProps = @($packEmbedded.PSObject.Properties | ForEach-Object { $_.Name })
$allPackFields = @($diskProps + $embProps | Select-Object -Unique)
if ($allPackFields.Count -eq 0) { throw 'pack_manifest has no fields' }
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

if ([int]$packDisk.schema -ne 1) { throw "Unsupported pack_manifest schema '$($packDisk.schema)'" }
if ([string]$packDisk.archive -ne 'gact-runtime.tar.zst') { throw "Unexpected pack_manifest.archive '$($packDisk.archive)'" }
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

# 3. Extract verified web_dist ZIP (no rebuild) and require extract_root=web-dist, file_count, and web-dist/index.html.
$webExtractDir = Join-Path $WorkRoot 'web-dist-extracted'
$zipExtractedFileCount = Expand-SafeZip -ZipPath $webDistInfo.Path -DestDir $webExtractDir -RequiredRoot $webExtractRoot
if ($zipExtractedFileCount -ne $expectedWebFileCount) {
  throw "artifacts.web_dist file_count mismatch in ZIP: expected $expectedWebFileCount files, extracted $zipExtractedFileCount"
}
$webDistRoot = Join-Path $webExtractDir $webExtractRoot
$diskExtractedFileCount = @(Get-ChildItem -LiteralPath $webDistRoot -Recurse -File -ErrorAction Stop).Count
if ($diskExtractedFileCount -ne $expectedWebFileCount) {
  throw "artifacts.web_dist file_count mismatch on disk under ${webDistRoot}: expected $expectedWebFileCount, found $diskExtractedFileCount"
}
$webIndexPath = Join-Path $webDistRoot 'index.html'
if (-not (Test-Path -LiteralPath $webIndexPath -PathType Leaf)) {
  throw "Extracted artifacts.web_dist is missing required web-dist/index.html at $webIndexPath"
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
      runtime_archive = @{ file = $archiveInfo.File; sha256 = $archiveInfo.Sha256; size_bytes = $archiveInfo.SizeBytes }
      pack_manifest = @{ file = $packInfo.File; sha256 = $packInfo.Sha256; asset = $packAsset }
      web_dist = @{
        file = $webDistInfo.File
        sha256 = $webDistInfo.Sha256
        size_bytes = $webDistInfo.SizeBytes
        file_count = $expectedWebFileCount
        extract_root = $webExtractRoot
        index_html = $webIndexPath
      }
    }
  } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'manifest-verification.json') -Encoding utf8
  Write-Host "Activity backlog preflight passed; verified $expectedWebFileCount files under $webExtractRoot/ with web-dist/index.html at $webIndexPath"
  exit 0
}

# 4. Extract verified runtime_archive (*.tar.zst, no rebuild) and read gact-runtime/runtime.json.
$runtimeExtractDir = Join-Path $WorkRoot 'unpacked-runtime'
if (Test-Path -LiteralPath $runtimeExtractDir) {
  Remove-Item -LiteralPath $runtimeExtractDir -Recurse -Force
}
New-Item -ItemType Directory -Path $runtimeExtractDir -Force | Out-Null

$unpackPy = Join-Path $WorkRoot 'unpack_runtime.py'
@'
import pathlib, sys, tarfile, zstandard

archive = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2]).resolve()
dest.mkdir(parents=True, exist_ok=True)
with archive.open("rb") as fh:
    dctx = zstandard.ZstdDecompressor()
    with dctx.stream_reader(fh) as reader:
        with tarfile.open(fileobj=reader, mode="r|*") as tf:
            for member in tf:
                target = (dest / member.name).resolve()
                if target != dest and dest not in target.parents:
                    raise SystemExit(f"Path traversal in runtime archive: {member.name}")
                tf.extract(member, dest, filter="data")
'@ | Set-Content -LiteralPath $unpackPy -Encoding utf8

& uv run --no-project --with zstandard python $unpackPy $archiveInfo.Path $runtimeExtractDir
if ($LASTEXITCODE -ne 0) {
  throw "Failed to unpack verified runtime_archive ($($archiveInfo.Path)) with exit code $LASTEXITCODE"
}

$gactRuntimeDir = Join-Path $runtimeExtractDir 'gact-runtime'
$runtimeManifestPath = Join-Path $gactRuntimeDir 'runtime.json'
if (-not (Test-Path -LiteralPath $runtimeManifestPath -PathType Leaf)) {
  throw "Unpacked runtime_archive missing gact-runtime/runtime.json at $runtimeManifestPath"
}
$rtManifest = Get-Content -LiteralPath $runtimeManifestPath -Raw -Encoding utf8 | ConvertFrom-Json
if ([int]$rtManifest.schema -ne 1) {
  throw "Unsupported gact-runtime/runtime.json schema '$($rtManifest.schema)'"
}
$execItems = @($rtManifest.exec)
if ($execItems.Count -eq 0) {
  throw 'gact-runtime/runtime.json has empty exec array'
}
$execBin = [string]$execItems[0]
if (-not [System.IO.Path]::IsPathRooted($execBin)) {
  $execBin = Join-Path $gactRuntimeDir $execBin
}
if (-not (Test-Path -LiteralPath $execBin -PathType Leaf)) {
  throw "gact-runtime/runtime.json exec[0] not found at $execBin"
}

@{
  schema = 1
  verified_pins = @{
    clio_agent = $manifestAgentSha
    gact_tui = $manifestGactSha
  }
  verified_artifacts = @{
    runtime_archive = @{ file = $archiveInfo.File; sha256 = $archiveInfo.Sha256; size_bytes = $archiveInfo.SizeBytes }
    pack_manifest = @{ file = $packInfo.File; sha256 = $packInfo.Sha256; asset = $packAsset }
    web_dist = @{
      file = $webDistInfo.File
      sha256 = $webDistInfo.Sha256
      size_bytes = $webDistInfo.SizeBytes
      file_count = $expectedWebFileCount
      extract_root = $webExtractRoot
    }
  }
  shipped_runtime_exec = $execBin
  shipped_web_index = $webIndexPath
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'manifest-verification.json') -Encoding utf8

$modelReadyFile = Join-Path $WorkRoot 'scripted-model-ready.json'
$modelLog = Join-Path $EvidenceDir 'scripted-model.log'
$modelErr = Join-Path $EvidenceDir 'scripted-model.err.log'
$agentLog = Join-Path $EvidenceDir 'shipped-agent.log'
$agentErr = Join-Path $EvidenceDir 'shipped-agent.err.log'
$workspaceRoot = Join-Path $WorkRoot 'proof-workspace'
New-Item -ItemType Directory -Path $workspaceRoot -Force | Out-Null

$modelProc = $null
$agentProc = $null

try {
  # 5. Start local stdlib scripted OpenAI server.
  $modelScript = Join-Path $PSScriptRoot 'scripted_1659_model.py'
  $journalFile = Join-Path $EvidenceDir 'model-journal.json'
  $modelProc = Start-Process -FilePath 'uv' `
    -ArgumentList @('run', '--no-project', 'python', $modelScript, '--ready-file', $modelReadyFile, '--journal-file', $journalFile) `
    -RedirectStandardOutput $modelLog `
    -RedirectStandardError $modelErr `
    -WindowStyle Hidden -PassThru

  $deadline = (Get-Date).AddSeconds(45)
  while (-not (Test-Path -LiteralPath $modelReadyFile -PathType Leaf)) {
    if ($modelProc.HasExited) { throw "Scripted model server exited early ($($modelProc.ExitCode))" }
    if ((Get-Date) -gt $deadline) { throw 'Timed out waiting for scripted model server' }
    Start-Sleep -Milliseconds 150
  }
  $modelReady = Get-Content -LiteralPath $modelReadyFile -Raw -Encoding utf8 | ConvertFrom-Json
  $modelPort = [int]$modelReady.port
  Write-Host "Scripted model server ready on 127.0.0.1:$modelPort"

  # 6. Start exact shipped clio-agent from gact-runtime/runtime.json with isolated state.
  # Uses Start-Process OS-handle file redirection (deadlock-free, no pipe buffer stalls).
  $agentPort = Get-FreePortBlock -Count 1
  $corePort = Get-FreePortBlock -Count 5
  $authToken = "clio-proof-$([guid]::NewGuid().ToString('N'))"
  $agentHome = Join-Path $WorkRoot 'clio-agent-home'
  $stateDir = Join-Path $WorkRoot 'runtime-state'
  $cteDir = Join-Path $WorkRoot 'cte'
  $xdgConfig = Join-Path $WorkRoot 'xdg\config'
  $xdgData = Join-Path $WorkRoot 'xdg\data'
  $xdgState = Join-Path $WorkRoot 'xdg\state'
  $xdgCache = Join-Path $WorkRoot 'xdg\cache'
  New-Item -ItemType Directory -Path $agentHome, $stateDir, $cteDir, $xdgConfig, $xdgData, $xdgState, $xdgCache -Force | Out-Null

  $agentArgs = @()
  if ($execItems.Count -gt 1) {
    # Strip --no-agent from runtime.json's Desktop default argv so the scripted LM provider
    # (CLIO_LM_PROVIDER=lm_studio) runs real session turns to generate succeeded/failed tasks.
    $agentArgs += @($execItems[1..($execItems.Count - 1)] | Where-Object { $_ -ne '--no-agent' })
  }
  $agentArgs += @('--host', '127.0.0.1', '--port', [string]$agentPort)

  $agentEnv = [ordered]@{}
  if ($null -ne $rtManifest.env) {
    foreach ($prop in $rtManifest.env.PSObject.Properties) {
      $agentEnv[$prop.Name] = [string]$prop.Value
    }
  }
  $agentEnv['GACT_BUNDLED_RUNTIME_DIR'] = $gactRuntimeDir
  $agentEnv['CLIO_AGENT_HOME'] = $agentHome
  $agentEnv['CLIO_RUNTIME_STATE_DIR'] = $stateDir
  $agentEnv['CLIO_ARC_CTE_DIR'] = $cteDir
  $agentEnv['CLIO_ARC_CTE_FILE_CAPACITY'] = '256MB'
  $agentEnv['CLIO_CORE_PORT'] = [string]$corePort
  $agentEnv['CLIO_AUTH_TOKEN'] = $authToken
  $agentEnv['CLIO_GACT_CONTRACT'] = '0.2'
  $agentEnv['CLIO_DESKTOP_BOOT_HEARTBEAT'] = '1'
  $agentEnv['PYTHONUNBUFFERED'] = '1'
  $agentEnv['PYTHONDONTWRITEBYTECODE'] = '1'
  $agentEnv['XDG_CONFIG_HOME'] = $xdgConfig
  $agentEnv['XDG_DATA_HOME'] = $xdgData
  $agentEnv['XDG_STATE_HOME'] = $xdgState
  $agentEnv['XDG_CACHE_HOME'] = $xdgCache
  $agentEnv['CLIO_LM_PROVIDER'] = 'lm_studio'
  $agentEnv['CLIO_LM_API_BASE'] = "http://127.0.0.1:$modelPort/v1"
  $agentEnv['CLIO_LM_API_KEY'] = 'clio-scripted-local'
  $agentEnv['CLIO_LM_MODEL'] = 'clio-scripted'

  $savedEnv = @{}
  foreach ($entry in [System.Environment]::GetEnvironmentVariables().GetEnumerator()) {
    $k = [string]$entry.Key
    if ($k -like 'CLIO_*' -or $k -like 'GACT_*' -or $k -like 'XDG_*') {
      $savedEnv[$k] = [string]$entry.Value
    }
  }
  foreach ($k in $agentEnv.Keys) {
    if (-not $savedEnv.ContainsKey($k)) { $savedEnv[$k] = $null }
  }
  try {
    foreach ($k in @($savedEnv.Keys)) {
      if ($k -like 'CLIO_*' -or $k -like 'GACT_*') {
        [System.Environment]::SetEnvironmentVariable($k, $null, 'Process')
      }
    }
    foreach ($k in $agentEnv.Keys) {
      [System.Environment]::SetEnvironmentVariable($k, $agentEnv[$k], 'Process')
    }
    $agentProc = Start-Process -FilePath $execBin `
      -ArgumentList $agentArgs `
      -WorkingDirectory $gactRuntimeDir `
      -RedirectStandardOutput $agentLog `
      -RedirectStandardError $agentErr `
      -WindowStyle Hidden -PassThru
  } finally {
    foreach ($k in $savedEnv.Keys) {
      [System.Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process')
    }
  }

  $healthUrl = "http://127.0.0.1:$agentPort/v1/health"
  $agentDeadline = (Get-Date).AddSeconds(240)
  $ready = $false
  while ((Get-Date) -lt $agentDeadline) {
    if ($agentProc.HasExited) {
      throw "Shipped clio-agent exited early ($($agentProc.ExitCode))"
    }
    try {
      $h = Invoke-RestMethod -Uri $healthUrl -Headers @{ Authorization = "Bearer $authToken" } -TimeoutSec 5
      if ($h -and $h.boot -and $h.boot.marks -and ($h.boot.marks.PSObject.Properties.Name -contains 'task_runtime_ready')) {
        $ready = $true
        break
      }
    } catch { }
    Start-Sleep -Milliseconds 750
  }
  if (-not $ready) {
    throw "Shipped clio-agent did not reach task_runtime_ready within 240s at $healthUrl"
  }
  Write-Host "Shipped clio-agent ready on http://127.0.0.1:$agentPort"

  # 7. Run Playwright Activity backlog driver against exact unpacked web-dist/index.html.
  $env:CLIO_AGENT_URL = "http://127.0.0.1:$agentPort"
  $env:CLIO_AUTH_TOKEN = $authToken
  $env:CLIO_WEB_DIST_DIR = $webDistRoot
  $env:CLIO_PROOF_WORKSPACE_ROOT = $workspaceRoot
  $env:CLIO_EVIDENCE_DIR = $EvidenceDir
  $env:EXPECTED_CLIO_AGENT_COMMIT = $ExpectedClioAgentCommit
  $env:EXPECTED_GACT_TUI_COMMIT = $ExpectedGactTuiCommit

  $driverScript = Join-Path $PSScriptRoot 'issue_1659_bundle_driver.mjs'
  & node $driverScript
  if ($LASTEXITCODE -ne 0) {
    throw "issue_1659_bundle_driver.mjs failed with exit code $LASTEXITCODE"
  }
} finally {
  if ($agentProc -and -not $agentProc.HasExited) {
    Stop-ProcessTreeByPid -RootPid $agentProc.Id
  }
  if ($modelProc -and -not $modelProc.HasExited) {
    Stop-ProcessTreeByPid -RootPid $modelProc.Id
  }
}
