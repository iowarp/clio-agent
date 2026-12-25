param(
  [Parameter(Mandatory = $true)]
  [string]$BundleDir,
  [Parameter(Mandatory = $true)]
  [string]$AgentSrcDir,
  [Parameter(Mandatory = $true)]
  [string]$DesktopExe,
  [Parameter(Mandatory = $true)]
  [string]$EvidenceDir,
  [string]$PlaywrightCoreDir = $env:PLAYWRIGHT_CORE_DIR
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

$deElevSource = @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class MediumIntegrityLauncher {
    private const uint SAFER_SCOPEID_USER = 2;
    private const uint SAFER_LEVELID_NORMALUSER = 0x20000;
    private const uint SAFER_LEVEL_OPEN = 1;
    private const uint TokenIntegrityLevel = 25;
    private const uint SE_GROUP_INTEGRITY = 0x00000020;

    [StructLayout(LayoutKind.Sequential)]
    private struct SID_AND_ATTRIBUTES {
        public IntPtr Sid;
        public uint Attributes;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct TOKEN_MANDATORY_LABEL {
        public SID_AND_ATTRIBUTES Label;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public int dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION {
        public IntPtr hProcess;
        public IntPtr hThread;
        public int dwProcessId;
        public int dwThreadId;
    }

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SaferCreateLevel(uint dwScopeId, uint dwLevelId, uint OpenFlags, out IntPtr pLevelHandle, IntPtr lpReserved);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SaferComputeTokenFromLevel(IntPtr LevelHandle, IntPtr InAccessToken, out IntPtr OutAccessToken, uint dwFlags, IntPtr lpReserved);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SaferCloseLevel(IntPtr hLevelHandle);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool ConvertStringSidToSid(string StringSid, out IntPtr Sid);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetTokenInformation(IntPtr TokenHandle, uint TokenInformationClass, ref TOKEN_MANDATORY_LABEL TokenInformation, int TokenInformationLength);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessAsUser(
        IntPtr hToken,
        string lpApplicationName,
        string lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string lpCurrentDirectory,
        ref STARTUPINFO lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr hMem);

    public static int LaunchCommandLine(string commandLine, string workingDirectory) {
        IntPtr hLevel = IntPtr.Zero;
        IntPtr hToken = IntPtr.Zero;
        IntPtr pSid = IntPtr.Zero;
        try {
            if (!SaferCreateLevel(SAFER_SCOPEID_USER, SAFER_LEVELID_NORMALUSER, SAFER_LEVEL_OPEN, out hLevel, IntPtr.Zero)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "SaferCreateLevel failed");
            }
            if (!SaferComputeTokenFromLevel(hLevel, IntPtr.Zero, out hToken, 0, IntPtr.Zero)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "SaferComputeTokenFromLevel failed");
            }
            if (!ConvertStringSidToSid("S-1-16-8192", out pSid)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "ConvertStringSidToSid failed");
            }
            TOKEN_MANDATORY_LABEL tml = new TOKEN_MANDATORY_LABEL();
            tml.Label.Sid = pSid;
            tml.Label.Attributes = SE_GROUP_INTEGRITY;
            if (!SetTokenInformation(hToken, TokenIntegrityLevel, ref tml, Marshal.SizeOf(typeof(TOKEN_MANDATORY_LABEL)))) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "SetTokenInformation(Medium) failed");
            }

            STARTUPINFO si = new STARTUPINFO();
            si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            PROCESS_INFORMATION pi;
            if (!CreateProcessAsUser(hToken, null, commandLine, IntPtr.Zero, IntPtr.Zero, false, 0, IntPtr.Zero, workingDirectory, ref si, out pi)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateProcessAsUser failed");
            }
            int pid = pi.dwProcessId;
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            return pid;
        } finally {
            if (pSid != IntPtr.Zero) LocalFree(pSid);
            if (hToken != IntPtr.Zero) CloseHandle(hToken);
            if (hLevel != IntPtr.Zero) SaferCloseLevel(hLevel);
        }
    }
}
'@
if (-not ('MediumIntegrityLauncher' -as [type])) {
  Add-Type -TypeDefinition $deElevSource -Language CSharp
}

$manifestPath = Join-Path $BundleDir 'artifact-manifest.json'
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
  throw "Missing artifact-manifest.json in $BundleDir"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8 | ConvertFrom-Json
$runtimeEntry = $manifest.artifacts.runtime_archive
$runtimeArchive = Join-Path $BundleDir ([string]$runtimeEntry.file)
Assert-Sha256 -Path $runtimeArchive -Expected ([string]$runtimeEntry.sha256) -Label 'runtime_archive'

$agentSrcResolved = (Resolve-Path -LiteralPath $AgentSrcDir).Path
$desktopExeResolved = (Resolve-Path -LiteralPath $DesktopExe).Path
if (-not (Test-Path -LiteralPath (Join-Path $agentSrcResolved 'clio_agent\__init__.py') -PathType Leaf)) {
  throw "Invalid AgentSrcDir: $agentSrcResolved"
}

New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
$workRoot = Join-Path $env:RUNNER_TEMP ('ssh-1437-pair-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$runtimeExtractDir = Join-Path $workRoot 'runtime-extract'
$agentHome = Join-Path $workRoot 'clio-agent-home'
$stateDir = Join-Path $workRoot 'runtime-state'
$cteDir = Join-Path $workRoot 'cte'
$xdgConfig = Join-Path $workRoot 'xdg\config'
$xdgData = Join-Path $workRoot 'xdg\data'
$xdgState = Join-Path $workRoot 'xdg\state'
$xdgCache = Join-Path $workRoot 'xdg\cache'
$wv2UserData = Join-Path $workRoot 'webview2-data'
New-Item -ItemType Directory -Path $runtimeExtractDir, $agentHome, $stateDir, $cteDir, $xdgConfig, $xdgData, $xdgState, $xdgCache, $wv2UserData -Force | Out-Null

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

$sshExe = 'C:\Windows\System32\OpenSSH\ssh.exe'
if (-not (Test-Path -LiteralPath $sshExe -PathType Leaf)) { $sshExe = (Get-Command ssh.exe -ErrorAction Stop).Source }
Write-Host "Real Windows OpenSSH client: $sshExe"

$overlayScript = Join-Path $PSScriptRoot 'run_agent_overlay.py'
$sshServerScript = Join-Path $PSScriptRoot 'loopback_ssh_server.py'
$driverScript = Join-Path $PSScriptRoot 'issue_1437_conpty_fix_driver.mjs'

$agentPort = Get-FreePortBlock -Count 1
$corePort = Get-FreePortBlock -Count 5
$cdpPort = Get-FreePortBlock -Count 1
$authToken = "clio-ssh-$([guid]::NewGuid().ToString('N'))"
$passToken = "synth-pass-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
$mfaStep1 = "synth-mfa1-$([guid]::NewGuid().ToString('N').Substring(0, 6))"
$mfaStep2 = "synth-mfa2-$([guid]::NewGuid().ToString('N').Substring(0, 6))"

$agentStdout = Join-Path $EvidenceDir 'agent-70936568b-stdout.log'
$agentStderr = Join-Path $EvidenceDir 'agent-70936568b-stderr.log'
$sshReadyFile = Join-Path $workRoot 'loopback-ssh-ready.json'
$sshEventsFile = Join-Path $EvidenceDir 'loopback-ssh-events.jsonl'
$sshStdout = Join-Path $EvidenceDir 'loopback-ssh-stdout.log'
$sshStderr = Join-Path $EvidenceDir 'loopback-ssh-stderr.log'

$sshConfigPath = Join-Path $env:USERPROFILE '.ssh\clio\config'
$hadClioConfigBefore = Test-Path -LiteralPath $sshConfigPath -PathType Leaf
$clioConfigHashBefore = if ($hadClioConfigBefore) { (Get-FileHash -LiteralPath $sshConfigPath -Algorithm SHA256).Hash } else { $null }

$sshProc = $null
$agentPid = 0
$desktopPid = 0

try {
  $sshProc = Start-Process -FilePath 'uv' `
    -ArgumentList @('run', '--no-project', '--with', 'asyncssh', 'python', $sshServerScript,
      '--ready-file', $sshReadyFile, '--events-file', $sshEventsFile,
      '--pass-token', $passToken, '--mfa-step1', $mfaStep1, '--mfa-step2', $mfaStep2) `
    -RedirectStandardOutput $sshStdout `
    -RedirectStandardError $sshStderr `
    -WindowStyle Hidden -PassThru

  $sshDeadline = (Get-Date).AddSeconds(90)
  while (-not (Test-Path -LiteralPath $sshReadyFile -PathType Leaf)) {
    if ($sshProc.HasExited) { throw "Loopback SSH server exited early ($($sshProc.ExitCode))" }
    if ((Get-Date) -gt $sshDeadline) { throw 'Timed out waiting for loopback SSH server' }
    Start-Sleep -Milliseconds 200
  }
  $sshPort = [int](Get-Content -LiteralPath $sshReadyFile -Raw -Encoding utf8 | ConvertFrom-Json).port
  Write-Host "Loopback SSH ready on 127.0.0.1:$sshPort"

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
  $agentEnv['CLIO_GACT_CORS_ORIGINS'] = 'http://tauri.localhost,https://tauri.localhost,tauri://localhost'
  $agentEnv['CLIO_DESKTOP_BOOT_HEARTBEAT'] = '1'
  $agentEnv['PYTHONUNBUFFERED'] = '1'
  $agentEnv['PYTHONDONTWRITEBYTECODE'] = '1'
  $agentEnv['XDG_CONFIG_HOME'] = $xdgConfig
  $agentEnv['XDG_DATA_HOME'] = $xdgData
  $agentEnv['XDG_STATE_HOME'] = $xdgState
  $agentEnv['XDG_CACHE_HOME'] = $xdgCache
  $agentEnv['CLIO_OVERLAY_STDOUT_LOG'] = $agentStdout
  $agentEnv['CLIO_OVERLAY_STDERR_LOG'] = $agentStderr

  foreach ($k in $agentEnv.Keys) {
    [System.Environment]::SetEnvironmentVariable($k, $agentEnv[$k], 'Process')
  }
  $agentCmd = "`"$execBin`" -B `"$overlayScript`" --no-agent --host 127.0.0.1 --port $agentPort"
  $agentPid = [MediumIntegrityLauncher]::LaunchCommandLine($agentCmd, $gactRuntimeDir)
  Write-Host "Launched Agent 70936568b at Medium Integrity (PID $agentPid) on 127.0.0.1:$agentPort"

  $credFile = Join-Path $stateDir "gact-servers\$agentPort.json"
  $healthUrl = "http://127.0.0.1:$agentPort/v1/health"
  $agentDeadline = (Get-Date).AddSeconds(240)
  $agentReady = $false
  while ((Get-Date) -lt $agentDeadline) {
    if (-not (Get-Process -Id $agentPid -ErrorAction SilentlyContinue)) {
      throw "Agent 70936568b (PID $agentPid) exited prematurely"
    }
    try {
      $resp = Invoke-WebRequest -Uri $healthUrl -Headers @{ Authorization = "Bearer $authToken" } -UseBasicParsing -TimeoutSec 3
      if ($resp.StatusCode -eq 200 -and (Test-Path -LiteralPath $credFile -PathType Leaf)) {
        $agentReady = $true
        break
      }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $agentReady) { throw "Agent 70936568b did not become ready with credential file $credFile" }

  $agentLogText = Get-Content -LiteralPath $agentStdout -Raw -Encoding utf8
  if ($agentLogText -notmatch 'VERIFIED_CLIO_AGENT_SOURCE=') {
    throw 'Missing VERIFIED_CLIO_AGENT_SOURCE line in Agent 70936568b stdout'
  }
  Write-Host ($agentLogText -split "`n" | Where-Object { $_ -match 'VERIFIED_CLIO_AGENT_SOURCE=' } | Select-Object -First 1)

  $env:CLIO_GACT_URL = "http://127.0.0.1:$agentPort"
  $env:WEBVIEW2_USER_DATA_FOLDER = $wv2UserData
  $env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$cdpPort"
  $env:PLAYWRIGHT_CORE_DIR = $PlaywrightCoreDir

  $desktopDir = Split-Path -Parent $desktopExeResolved
  # lib.rs requires a clio-agent.exe path before calling sup.start(launcher),
  # whose first step is try_attach_existing() on CLIO_GACT_URL. Placing a
  # non-runnable sentinel here satisfies locate_launcher() while failing closed
  # if attach ever fell through to spawning a sidecar.
  $launcherSentinel = Join-Path $desktopDir 'clio-agent.exe'
  if (-not (Test-Path -LiteralPath $launcherSentinel -PathType Leaf)) {
    [System.IO.File]::WriteAllText($launcherSentinel, 'attach-only-sentinel-do-not-execute')
  }

  $desktopCmd = "`"$desktopExeResolved`""
  $desktopPid = [MediumIntegrityLauncher]::LaunchCommandLine($desktopCmd, $desktopDir)
  Write-Host "Launched clio-desktop.exe (b0c5f84c7) at Medium Integrity (PID $desktopPid, CDP=$cdpPort, CLIO_GACT_URL=$($env:CLIO_GACT_URL))"

  $cdpDeadline = (Get-Date).AddSeconds(90)
  $cdpReady = $false
  while ((Get-Date) -lt $cdpDeadline) {
    if (-not (Get-Process -Id $desktopPid -ErrorAction SilentlyContinue)) {
      throw "clio-desktop.exe (PID $desktopPid) exited before CDP became ready"
    }
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:$cdpPort/json" -UseBasicParsing -TimeoutSec 2
      if ($r.StatusCode -eq 200) { $cdpReady = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $cdpReady) { throw "WebView2 CDP did not become ready on port $cdpPort" }

  Write-Host "Running #1437 Test Connection live proof against Desktop/Web b0c5f84c7 + Agent 70936568b..."
  & node $driverScript `
    --mode candidate `
    --cdp-url "http://127.0.0.1:$cdpPort" `
    --ssh-port "$sshPort" `
    --events-file $sshEventsFile `
    --out-dir $EvidenceDir `
    --pass-token $passToken `
    --mfa-step1 $mfaStep1 `
    --mfa-step2 $mfaStep2
  if ($LASTEXITCODE -ne 0) {
    throw "issue_1437_conpty_fix_driver.mjs failed ($LASTEXITCODE)"
  }

  $hasClioConfigAfter = Test-Path -LiteralPath $sshConfigPath -PathType Leaf
  $clioConfigHashAfter = if ($hasClioConfigAfter) { (Get-FileHash -LiteralPath $sshConfigPath -Algorithm SHA256).Hash } else { $null }
  if ($hadClioConfigBefore -ne $hasClioConfigAfter -or $clioConfigHashBefore -ne $clioConfigHashAfter) {
    throw "Unexpected mutation of $sshConfigPath during Test Connection!"
  }

  @{
    gactTuiCommit = 'b0c5f84c759e34d77181a5ef926f2bfa3ddb6cc6'
    clioAgentCommit = '70936568badf1a340d0d670aec0144d28002846e'
    desktopExeSha256 = (Get-FileHash -LiteralPath $desktopExeResolved -Algorithm SHA256).Hash.ToLowerInvariant()
    desktopAttachUrl = $env:CLIO_GACT_URL
    openSshClient = $sshExe
    clioSshConfigUntouched = $true
    completedAt = (Get-Date).ToString('o')
  } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'pair-summary.json') -Encoding utf8
  Write-Host 'PAIR_1437_PROOF_OK'
} finally {
  if ($desktopPid -gt 0) { Stop-ProcessTreeByPid -RootPid $desktopPid }
  if ($agentPid -gt 0) { Stop-ProcessTreeByPid -RootPid $agentPid }
  if ($sshProc -and -not $sshProc.HasExited) { Stop-ProcessTreeByPid -RootPid $sshProc.Id }
  Start-Sleep -Milliseconds 500
  if (Test-Path -LiteralPath $workRoot) { Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue }
}
