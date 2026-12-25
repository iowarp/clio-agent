param(
  [Parameter(Mandatory = $true)]
  [string]$BundleDir,
  [Parameter(Mandatory = $true)]
  [string]$AgentSrcDir,
  [Parameter(Mandatory = $true)]
  [string]$WebDistDir,
  [Parameter(Mandatory = $true)]
  [string]$EvidenceDir,
  [string]$PlaywrightPackageDir = $env:PLAYWRIGHT_PACKAGE_DIR
)

$ErrorActionPreference = 'Stop'

function Get-FreePortBlock {
  param([int]$Count = 1)
  for ($attempt = 0; $attempt -lt 60; $attempt++) {
    $base = Get-Random -Minimum 22000 -Maximum 46000
    $listeners = @()
    $ok = $true
    try {
      for ($i = 0; $i -lt $Count; $i++) {
        $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $base + $i)
        $l.Start()
        $listeners += $l
      }
    } catch {
      $ok = $false
    } finally {
      foreach ($l in $listeners) { try { $l.Stop() } catch {} }
    }
    if ($ok) { return $base }
  }
  throw "Unable to find $Count contiguous free TCP ports"
}

function Stop-ProcessTreeByPid {
  param([int]$RootPid)
  if ($RootPid -le 0) { return }
  $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $RootPid" -ErrorAction SilentlyContinue)
  foreach ($c in $children) {
    Stop-ProcessTreeByPid -RootPid ([int]$c.ProcessId)
  }
  Stop-Process -Id $RootPid -Force -ErrorAction SilentlyContinue
}

function Assert-Sha256 {
  param([string]$Path, [string]$Expected, [string]$Label)
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    throw "Missing $Label at $Path"
  }
  $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actual -ne $Expected.ToLowerInvariant()) {
    throw "$Label SHA256 mismatch: expected $Expected, got $actual"
  }
}

$manifestPath = Join-Path $BundleDir 'artifact-manifest.json'
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
  throw "Missing artifact-manifest.json in $BundleDir"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8 | ConvertFrom-Json
$runtimeEntry = $manifest.artifacts.runtime_archive
$runtimeArchive = Join-Path $BundleDir ([string]$runtimeEntry.file)
Assert-Sha256 -Path $runtimeArchive -Expected ([string]$runtimeEntry.sha256) -Label 'runtime_archive'
if ((Get-Item -LiteralPath $runtimeArchive).Length -ne [int64]$runtimeEntry.size_bytes) {
  throw 'runtime_archive size mismatch'
}

$agentSrcResolved = (Resolve-Path -LiteralPath $AgentSrcDir).Path
$webDistResolved = (Resolve-Path -LiteralPath $WebDistDir).Path
if (-not (Test-Path -LiteralPath (Join-Path $agentSrcResolved 'clio_agent\__init__.py') -PathType Leaf)) {
  throw "Invalid AgentSrcDir: $agentSrcResolved"
}
if (-not (Test-Path -LiteralPath (Join-Path $webDistResolved 'index.html') -PathType Leaf)) {
  throw "Invalid WebDistDir: $webDistResolved"
}

New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
$workRoot = Join-Path $env:RUNNER_TEMP ('activity-pair-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$runtimeExtractDir = Join-Path $workRoot 'runtime-extract'
$agentHome = Join-Path $workRoot 'clio-agent-home'
$stateDir = Join-Path $workRoot 'runtime-state'
$cteDir = Join-Path $workRoot 'cte'
$workspaceRoot = Join-Path $workRoot 'proof-workspace'
$xdgConfig = Join-Path $workRoot 'xdg\config'
$xdgData = Join-Path $workRoot 'xdg\data'
$xdgState = Join-Path $workRoot 'xdg\state'
$xdgCache = Join-Path $workRoot 'xdg\cache'
New-Item -ItemType Directory -Path $runtimeExtractDir, $agentHome, $stateDir, $cteDir, $workspaceRoot, $xdgConfig, $xdgData, $xdgState, $xdgCache -Force | Out-Null

$unpackPy = Join-Path $workRoot 'unpack_runtime.py'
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

& uv run --no-project --with zstandard python $unpackPy $runtimeArchive $runtimeExtractDir
if ($LASTEXITCODE -ne 0) { throw "Failed to unpack runtime_archive ($LASTEXITCODE)" }

$gactRuntimeDir = Join-Path $runtimeExtractDir 'gact-runtime'
$rtManifest = Get-Content -LiteralPath (Join-Path $gactRuntimeDir 'runtime.json') -Raw -Encoding utf8 | ConvertFrom-Json
$execItems = @($rtManifest.exec)
$execBin = [string]$execItems[0]
if (-not [System.IO.Path]::IsPathRooted($execBin)) { $execBin = Join-Path $gactRuntimeDir $execBin }
if (-not (Test-Path -LiteralPath $execBin -PathType Leaf)) { throw "Missing runtime python at $execBin" }

$modelReadyFile = Join-Path $workRoot 'scripted-model-ready.json'
$modelLog = Join-Path $EvidenceDir 'scripted-model.log'
$modelErr = Join-Path $EvidenceDir 'scripted-model.err.log'
$agentLog = Join-Path $EvidenceDir 'agent-70936568b.log'
$agentErr = Join-Path $EvidenceDir 'agent-70936568b.err.log'

$modelProc = $null
$agentProc = $null

try {
  $modelScript = Join-Path $PSScriptRoot 'scripted_openai_server.py'
  $overlayScript = Join-Path $PSScriptRoot 'run_agent_overlay.py'
  $driverScript = Join-Path $PSScriptRoot 'activity_pair_driver.mjs'

  $modelProc = Start-Process -FilePath 'uv' `
    -ArgumentList @('run', '--no-project', 'python', $modelScript, '--ready-file', $modelReadyFile) `
    -RedirectStandardOutput $modelLog `
    -RedirectStandardError $modelErr `
    -WindowStyle Hidden -PassThru

  $deadline = (Get-Date).AddSeconds(45)
  while (-not (Test-Path -LiteralPath $modelReadyFile -PathType Leaf)) {
    if ($modelProc.HasExited) { throw "Scripted model server exited early ($($modelProc.ExitCode))" }
    if ((Get-Date) -gt $deadline) { throw 'Timed out waiting for scripted model server' }
    Start-Sleep -Milliseconds 150
  }
  $modelPort = [int](Get-Content -LiteralPath $modelReadyFile -Raw -Encoding utf8 | ConvertFrom-Json).port
  Write-Host "Scripted model server ready on 127.0.0.1:$modelPort"

  $agentPort = Get-FreePortBlock -Count 1
  $corePort = Get-FreePortBlock -Count 5
  $authToken = "clio-pair-$([guid]::NewGuid().ToString('N'))"

  $agentEnv = [ordered]@{}
  if ($null -ne $rtManifest.env) {
    foreach ($prop in $rtManifest.env.PSObject.Properties) {
      $agentEnv[$prop.Name] = [string]$prop.Value
    }
  }
  $agentEnv['CLIO_AGENT_SRC_DIR'] = $agentSrcResolved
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
  foreach ($k in $agentEnv.Keys) {
    $savedEnv[$k] = [System.Environment]::GetEnvironmentVariable($k, 'Process')
  }
  try {
    foreach ($k in $agentEnv.Keys) {
      [System.Environment]::SetEnvironmentVariable($k, $agentEnv[$k], 'Process')
    }
    $agentProc = Start-Process -FilePath $execBin `
      -ArgumentList @('-B', $overlayScript, '--host', '127.0.0.1', '--port', "$agentPort") `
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
    if ($agentProc.HasExited) { throw "Agent 70936568b exited early ($($agentProc.ExitCode))" }
    try {
      $h = Invoke-RestMethod -Uri $healthUrl -Headers @{ Authorization = "Bearer $authToken" } -TimeoutSec 5
      if ($h -and $h.boot -and $h.boot.marks -and ($h.boot.marks.PSObject.Properties.Name -contains 'task_runtime_ready')) {
        $ready = $true
        break
      }
    } catch {}
    Start-Sleep -Milliseconds 750
  }
  if (-not $ready) { throw 'Agent 70936568b did not reach task_runtime_ready within 240s' }

  $logText = Get-Content -LiteralPath $agentLog -Raw -Encoding utf8
  if ($logText -notmatch 'VERIFIED_CLIO_AGENT_SOURCE=') {
    throw 'Missing VERIFIED_CLIO_AGENT_SOURCE line in Agent 70936568b log'
  }
  Write-Host ($logText -split "`n" | Where-Object { $_ -match 'VERIFIED_CLIO_AGENT_SOURCE=' } | Select-Object -First 1)

  $env:CLIO_AGENT_URL = "http://127.0.0.1:$agentPort"
  $env:CLIO_AUTH_TOKEN = $authToken
  $env:CLIO_WEB_DIST_DIR = $webDistResolved
  $env:CLIO_PROOF_WORKSPACE_ROOT = $workspaceRoot
  $env:EVIDENCE_DIR = $EvidenceDir
  if ($PlaywrightPackageDir) { $env:PLAYWRIGHT_PACKAGE_DIR = $PlaywrightPackageDir }

  & node $driverScript
  if ($LASTEXITCODE -ne 0) { throw "activity_pair_driver.mjs failed ($LASTEXITCODE)" }
} finally {
  if ($agentProc -and -not $agentProc.HasExited) { Stop-ProcessTreeByPid -RootPid $agentProc.Id }
  if ($modelProc -and -not $modelProc.HasExited) { Stop-ProcessTreeByPid -RootPid $modelProc.Id }
  Start-Sleep -Milliseconds 500
  if (Test-Path -LiteralPath $workRoot) { Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue }
}
