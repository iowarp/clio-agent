<#
.SYNOPSIS
  Hosted Windows runner orchestrator for iowarp/clio-agent#1437 through real
  packaged CLIO Desktop WebView2 + real Windows OpenSSH + disposable loopback SSH server.

.DESCRIPTION
  Validates builder schema 1 `artifact-manifest.json` from `clio-windows-candidate-bundle`:
  - Requires exact `pins.clio_agent.commit` and `pins.gact_tui.commit`.
  - Verifies `artifacts.nsis_installer.{file,sha256,size_bytes}`,
    `artifacts.runtime_archive.{file,sha256,size_bytes}`, and
    `artifacts.pack_manifest.{file,sha256,content}` against files on disk and pack metadata.
  - Stages the verified archive as exact `pack.asset` under `CLIO_INSTALL_DOWNLOADS`
    before silent NSIS install, and rejects any network fallback.
  Does not deploy, modify global machine settings, or touch user SSH profiles.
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
  [string]$CandidateDesktopExe,

  [Parameter(Mandatory = $true)]
  [string]$EvidenceDir,

  [Parameter(Mandatory = $false)]
  [string]$WorkRoot = $(if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP 'issue-1437-desktop' } else { throw 'Pass -WorkRoot when RUNNER_TEMP is unset' }),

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

function Start-DeElevatedProcess {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string]$WorkingDirectory
  )
  # WebView2 Runtime 150+ ignores WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS when the host
  # process runs elevated (High Integrity, default on GitHub windows-latest runners).
  # De-elevating clio-desktop.exe to Medium Integrity (S-1-16-8192) via Win32 SAFER +
  # CreateProcessAsUserW matches normal non-elevated Windows users with zero HKLM or
  # global machine changes.
  $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
  $principal = New-Object Security.Principal.WindowsPrincipal($identity)
  if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    return Start-Process -FilePath $FilePath -WorkingDirectory $WorkingDirectory -PassThru
  }

  if (-not ('ClioDeElevatedLauncher' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class ClioDeElevatedLauncher {
    private const uint SAFER_SCOPEID_USER = 2;
    private const uint SAFER_LEVELID_NORMALUSER = 0x20000;
    private const uint SAFER_LEVEL_OPEN = 1;
    private const int TokenIntegrityLevel = 25;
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
    private struct STARTUPINFOW {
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
    private static extern bool ConvertStringSidToSidW(string StringSid, out IntPtr Sid);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetTokenInformation(IntPtr TokenHandle, int TokenInformationClass, ref TOKEN_MANDATORY_LABEL TokenInformation, int TokenInformationLength);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessAsUserW(
        IntPtr hToken,
        string lpApplicationName,
        string lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string lpCurrentDirectory,
        ref STARTUPINFOW lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation
    );

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr LocalFree(IntPtr hMem);

    public static int LaunchMediumIntegrity(string filePath, string workingDirectory) {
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
            if (!ConvertStringSidToSidW("S-1-16-8192", out pSid)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "ConvertStringSidToSidW failed");
            }
            var tml = new TOKEN_MANDATORY_LABEL {
                Label = new SID_AND_ATTRIBUTES {
                    Sid = pSid,
                    Attributes = SE_GROUP_INTEGRITY
                }
            };
            if (!SetTokenInformation(hToken, TokenIntegrityLevel, ref tml, Marshal.SizeOf(typeof(TOKEN_MANDATORY_LABEL)))) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "SetTokenInformation(TokenIntegrityLevel) failed");
            }
            var si = new STARTUPINFOW { cb = Marshal.SizeOf(typeof(STARTUPINFOW)) };
            PROCESS_INFORMATION pi;
            string cmdLine = "\"" + filePath + "\"";
            if (!CreateProcessAsUserW(hToken, filePath, cmdLine, IntPtr.Zero, IntPtr.Zero, false, 0, IntPtr.Zero, workingDirectory, ref si, out pi)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateProcessAsUserW failed");
            }
            int pid = pi.dwProcessId;
            if (pi.hThread != IntPtr.Zero) CloseHandle(pi.hThread);
            if (pi.hProcess != IntPtr.Zero) CloseHandle(pi.hProcess);
            return pid;
        } finally {
            if (pSid != IntPtr.Zero) LocalFree(pSid);
            if (hToken != IntPtr.Zero) CloseHandle(hToken);
            if (hLevel != IntPtr.Zero) SaferCloseLevel(hLevel);
        }
    }
}
'@
  }

  $childPid = [ClioDeElevatedLauncher]::LaunchMediumIntegrity($FilePath, $WorkingDirectory)
  Write-Host "Launched $FilePath at Medium Integrity (PID $childPid)"
  return [System.Diagnostics.Process]::GetProcessById($childPid)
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
if (-not (Test-Path -LiteralPath $desktopExe -PathType Leaf)) { throw "Missing $desktopExe" }
if (-not (Test-Path -LiteralPath $installedPackManifest -PathType Leaf)) { throw "Missing $installedPackManifest" }

# Verify installed pack manifest matches the bundle manifest exactly right after NSIS.
# Silent NSIS (/S) installs clio-desktop.exe + gact-runtime.pack.json; the runtime archive
# is unpacked on first launch of clio-desktop.exe (or --prepare-runtime), so runtime.json,
# pack.sha256, and boot/install logs are verified once Desktop completes first-launch startup.
$installedPackSha = (Get-FileHash -LiteralPath $installedPackManifest -Algorithm SHA256).Hash.ToLowerInvariant()
if ($installedPackSha -ne $packInfo.Sha256) {
  throw "Installed gact-runtime.pack.json SHA-256 ($installedPackSha) differs from bundle pack_manifest ($($packInfo.Sha256))"
}

# Verify system OpenSSH client is available (never installs or modifies sshd).
$sshCmd = Get-Command ssh -ErrorAction Stop
Write-Host "Using real OpenSSH client: $($sshCmd.Source)"

# Snapshot per-user ~/.ssh files so teardown removes our synthetic loopback entry cleanly.
$userSshDir = Join-Path $env:USERPROFILE '.ssh'
$knownHostsPath = Join-Path $userSshDir 'known_hosts'
$clioSshConfigPath = Join-Path $userSshDir 'clio\config'
$knownHostsExisted = Test-Path -LiteralPath $knownHostsPath -PathType Leaf
$clioSshConfigBefore = if (Test-Path -LiteralPath $clioSshConfigPath -PathType Leaf) {
  Get-Content -LiteralPath $clioSshConfigPath -Raw -Encoding utf8
} else {
  $null
}

$sshReadyFile = Join-Path $WorkRoot 'ssh-server-ready.json'
$sshEventsFile = Join-Path $EvidenceDir 'loopback-ssh-events.jsonl'
$sshServerLog = Join-Path $EvidenceDir 'loopback-ssh-server.log'
$desktopLog = Join-Path $EvidenceDir 'desktop.log'
$desktopErrLog = Join-Path $EvidenceDir 'desktop.err.log'

$sshProc = $null
$desktopProc = $null
$sshPort = 0

try {
  # 1. Start disposable user-space loopback SSH server.
  $sshScript = Join-Path $PSScriptRoot 'loopback_ssh_server.py'
  $sshProc = Start-Process -FilePath 'uv' `
    -ArgumentList @('run', '--no-project', '--python', '3.14', '--with', 'asyncssh', $sshScript, '--ready-file', $sshReadyFile, '--events-file', $sshEventsFile) `
    -RedirectStandardOutput $sshServerLog `
    -RedirectStandardError (Join-Path $EvidenceDir 'loopback-ssh-server.err.log') `
    -WindowStyle Hidden -PassThru

  $deadline = (Get-Date).AddSeconds(60)
  while (-not (Test-Path -LiteralPath $sshReadyFile -PathType Leaf)) {
    if ($sshProc.HasExited) { throw "Loopback SSH server exited early ($($sshProc.ExitCode))" }
    if ((Get-Date) -gt $deadline) { throw 'Timed out waiting for loopback SSH server' }
    Start-Sleep -Milliseconds 150
  }
  $sshReady = Get-Content -LiteralPath $sshReadyFile -Raw -Encoding utf8 | ConvertFrom-Json
  $sshPort = [int]$sshReady.port
  Write-Host "Disposable loopback SSH server listening on 127.0.0.1:$sshPort"

  # Helper to launch installed clio-desktop.exe, wait for CDP, run the driver in the requested mode, then stop Desktop cleanly.
  function Invoke-DesktopProofPhase {
    param(
      [Parameter(Mandatory = $true)][string]$PhaseMode,
      [Parameter(Mandatory = $true)][string]$ProfileTag
    )
    $cdpPort = Get-FreePortBlock -Count 1
    $corePort = Get-FreePortBlock -Count 5
    $stateDir = Join-Path $WorkRoot "core-supervision-$ProfileTag"
    $webviewProfile = Join-Path $WorkRoot "webview2-profile-$ProfileTag"
    New-Item -ItemType Directory -Path $stateDir, $webviewProfile -Force | Out-Null

    $desktopEnv = [ordered]@{
      CLIO_INSTALL_DOWNLOADS                = $downloadsDir
      CLIO_INSTALL_LOG                      = $runtimeInstallLog
      CLIO_AGENT_HOME                       = (Join-Path $installDir 'data\clio-agent')
      CLIO_DESKTOP_HOME                     = (Join-Path $WorkRoot "desktop-state-$ProfileTag")
      CLIO_RUNTIME_STATE_DIR                = $stateDir
      CLIO_ARC_CTE_DIR                      = (Join-Path $WorkRoot "cte-$ProfileTag")
      CLIO_CORE_PORT                        = [string]$corePort
      CLIO_ARC_CTE_FILE_CAPACITY            = '64MB'
      CLIO_ARC_CTE_RAM_CAPACITY             = '64MB'
      CLIO_ENV_FILE_LOADED                  = '1'
      CLIO_GACT_URL                         = 'http://127.0.0.1:9'
      WEBVIEW2_USER_DATA_FOLDER             = $webviewProfile
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$cdpPort"
    }
    $savedEnv = @{}
    foreach ($entry in [System.Environment]::GetEnvironmentVariables().GetEnumerator()) {
      $k = [string]$entry.Key
      if ($k -like 'CLIO_*' -or $k -like 'GACT_*' -or $k -like 'WEBVIEW2_*') {
        $savedEnv[$k] = [string]$entry.Value
      }
    }
    foreach ($k in $desktopEnv.Keys) {
      if (-not $savedEnv.ContainsKey($k)) { $savedEnv[$k] = $null }
    }

    $phaseProc = $null
    try {
      foreach ($k in @($savedEnv.Keys)) {
        if ($k -like 'CLIO_*' -or $k -like 'GACT_*') {
          [System.Environment]::SetEnvironmentVariable($k, $null, 'Process')
        }
      }
      foreach ($k in $desktopEnv.Keys) {
        [System.Environment]::SetEnvironmentVariable($k, $desktopEnv[$k], 'Process')
      }
      $phaseProc = Start-DeElevatedProcess -FilePath $desktopExe -WorkingDirectory $WorkRoot
      $script:desktopProc = $phaseProc
    } finally {
      foreach ($k in $savedEnv.Keys) {
        [System.Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process')
      }
    }

    try {
      $cdpUrl = "http://127.0.0.1:$cdpPort"
      $cdpDeadline = (Get-Date).AddSeconds(60)
      $cdpReady = $false
      while ((Get-Date) -lt $cdpDeadline) {
        if ($phaseProc.HasExited) { throw "clio-desktop.exe ($PhaseMode) exited early ($($phaseProc.ExitCode))" }
        try {
          $ver = Invoke-RestMethod -Uri "$cdpUrl/json/version" -TimeoutSec 2
          if ($ver.webSocketDebuggerUrl) { $cdpReady = $true; break }
        } catch {
          Start-Sleep -Milliseconds 250
        }
      }
      if (-not $cdpReady) {
        throw "WebView2 ($PhaseMode) did not expose CDP at $cdpUrl within 60s"
      }
      Write-Host "[$PhaseMode] WebView2 CDP ready at $cdpUrl"

      $driverScript = Join-Path $PSScriptRoot 'issue_1437_conpty_fix_driver.mjs'
      & node $driverScript `
        --mode $PhaseMode `
        --cdp-url $cdpUrl `
        --ssh-port ([string]$sshPort) `
        --events-file $sshEventsFile `
        --out-dir $EvidenceDir
      if ($LASTEXITCODE -ne 0) {
        throw "Desktop #1437 driver ($PhaseMode) failed with exit code $LASTEXITCODE"
      }
    } finally {
      if ($phaseProc -and -not $phaseProc.HasExited) {
        Stop-ProcessTreeByPid -RootPid $phaseProc.Id
      }
      $phaseCorePidFile = Join-Path $stateDir 'clio-runtime.pid'
      if (Test-Path -LiteralPath $phaseCorePidFile -PathType Leaf) {
        $txt = (Get-Content -LiteralPath $phaseCorePidFile -Raw -Encoding utf8).Trim()
        $cpid = 0
        if ([int]::TryParse(($txt -split '\s+')[0], [ref]$cpid)) {
          Stop-ProcessTreeByPid -RootPid $cpid
        }
      }
      Start-Sleep -Seconds 2
      $script:desktopProc = $null
    }
  }

  # 2A. Phase 1 (BEFORE): Run shipped baseline clio-desktop.exe (e2b1fe1c1) and confirm ConPTY ESC[6n hang.
  $baselineExeSha = (Get-FileHash -LiteralPath $desktopExe -Algorithm SHA256).Hash.ToLowerInvariant()
  Write-Host "=== PHASE 1 (BEFORE): Shipped baseline clio-desktop.exe (sha256=$baselineExeSha) ==="
  Invoke-DesktopProofPhase -PhaseMode 'baseline' -ProfileTag 'baseline'

  # Preserve Phase 1's first-launch backend-boot.log before Phase 2 overwrites it with
  # "The bundled CLIO runtime is already prepared."
  $phase1BootLogEvidence = Join-Path $EvidenceDir 'backend-boot-phase1-baseline.log'
  $phase1BootRoots = @($installDir, (Join-Path $WorkRoot 'desktop-state-baseline'), $env:LOCALAPPDATA) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Container) }
  $phase1BootLogs = @(
    @(
      foreach ($root in $phase1BootRoots) {
        Get-ChildItem -LiteralPath $root -Recurse -Filter 'backend-boot.log' -ErrorAction SilentlyContinue
      }
    ) | Sort-Object LastWriteTimeUtc -Descending | Select-Object -ExpandProperty FullName -Unique
  )
  if ($phase1BootLogs.Count -gt 0) {
    Copy-Item -LiteralPath $phase1BootLogs[0] -Destination $phase1BootLogEvidence -Force
  }

  # 2B. Swap ONLY clio-desktop.exe with candidate build (5323b4ea9 atop e2b1fe1c1 + exact shipped web-dist).
  if (-not (Test-Path -LiteralPath $CandidateDesktopExe -PathType Leaf)) {
    throw "Missing CandidateDesktopExe at $CandidateDesktopExe"
  }
  $swapped = $false
  for ($attempt = 1; $attempt -le 15; $attempt++) {
    try {
      Copy-Item -LiteralPath $CandidateDesktopExe -Destination $desktopExe -Force
      $swapped = $true
      break
    } catch {
      Write-Host "Waiting to overwrite clio-desktop.exe (attempt $attempt): $_"
      Start-Sleep -Seconds 1
    }
  }
  if (-not $swapped) {
    throw "Failed to overwrite $desktopExe with $CandidateDesktopExe"
  }
  $candidateExeSha = (Get-FileHash -LiteralPath $desktopExe -Algorithm SHA256).Hash.ToLowerInvariant()
  Write-Host "=== PHASE 2 (AFTER): Candidate clio-desktop.exe (sha256=$candidateExeSha) ==="

  # 2C. Phase 2 (AFTER): Run all 6 real OpenSSH scenarios on exact same runner/runtime/loopback SSH server.
  Invoke-DesktopProofPhase -PhaseMode 'candidate' -ProfileTag 'candidate'

  # 4. Verify post-launch installed runtime, pack.sha256 receipt, local CLIO_INSTALL_DOWNLOADS
  #    origin marker, and zero network fallback across install/boot logs.
  $installedRuntimeLog = Join-Path $installDir 'data\runtime-install.log'
  if ((Test-Path -LiteralPath $installedRuntimeLog -PathType Leaf) -and -not (Test-Path -LiteralPath $runtimeInstallLog -PathType Leaf)) {
    Copy-Item -LiteralPath $installedRuntimeLog -Destination $runtimeInstallLog -Force
  }
  $bootLogEvidence = Join-Path $EvidenceDir 'backend-boot.log'
  $bootSearchRoots = @($installDir, (Join-Path $WorkRoot 'desktop-state-baseline'), (Join-Path $WorkRoot 'desktop-state-candidate'), $env:LOCALAPPDATA) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Container) }
  $discoveredBootLogs = @(
    @(
      foreach ($root in $bootSearchRoots) {
        Get-ChildItem -LiteralPath $root -Recurse -Filter 'backend-boot.log' -ErrorAction SilentlyContinue
      }
    ) | Sort-Object LastWriteTimeUtc -Descending | Select-Object -ExpandProperty FullName -Unique
  )
  if ($discoveredBootLogs.Count -gt 0) {
    Copy-Item -LiteralPath $discoveredBootLogs[0] -Destination $bootLogEvidence -Force
  }

  $receiptCandidates = @(
    (Join-Path $installDir 'data\bundled-runtime\pack.sha256')
  )
  if ($env:LOCALAPPDATA -and (Test-Path -LiteralPath $env:LOCALAPPDATA -PathType Container)) {
    $receiptCandidates += @(Get-ChildItem -LiteralPath $env:LOCALAPPDATA -Recurse -Filter 'pack.sha256' -ErrorAction SilentlyContinue | Where-Object { $_.FullName -like '*bundled-runtime\pack.sha256' } | Sort-Object LastWriteTimeUtc -Descending | Select-Object -ExpandProperty FullName)
  }
  $installedPackReceipt = $receiptCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
  if (-not $installedPackReceipt) {
    throw "Missing bundled-runtime/pack.sha256 receipt after Desktop first-launch startup (checked $($receiptCandidates -join ', '))"
  }
  $bundledRuntimeRoot = Split-Path -Parent $installedPackReceipt
  $runtimeManifest = Join-Path $bundledRuntimeRoot 'gact-runtime\runtime.json'
  if (-not (Test-Path -LiteralPath $runtimeManifest -PathType Leaf)) {
    throw "Missing installed runtime.json at $runtimeManifest after Desktop first-launch startup"
  }
  $receiptSha = (Get-Content -LiteralPath $installedPackReceipt -Raw -Encoding utf8).Trim().ToLowerInvariant()
  if ($receiptSha -ne $archiveInfo.Sha256) {
    throw "Installed runtime pack.sha256 receipt ($receiptSha) differs from verified runtime_archive ($($archiveInfo.Sha256))"
  }

  $logCandidates = @(
    @($installedRuntimeLog, $runtimeInstallLog, $phase1BootLogEvidence, $bootLogEvidence) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) }
  )
  if ($logCandidates.Count -eq 0) {
    throw 'Missing runtime-install.log and backend-boot.log after Desktop first-launch startup; cannot prove local CLIO_INSTALL_DOWNLOADS origin without network fallback'
  }
  $combinedInstallLog = ($logCandidates | ForEach-Object { Get-Content -LiteralPath $_ -Raw -Encoding utf8 }) -join "`n"
  foreach ($forbidden in @(
    'trying the release download instead.',
    'Downloading and unpacking the CLIO runtime...',
    'download the CLIO runtime from'
  )) {
    if ($combinedInstallLog.Contains($forbidden)) {
      throw "Rejected network fallback during runtime install: found '$forbidden' in install/boot log"
    }
  }
  if (-not $combinedInstallLog.Contains('Unpacking the CLIO runtime while it downloads...')) {
    throw 'Expected local CLIO_INSTALL_DOWNLOADS unpack marker ("Unpacking the CLIO runtime while it downloads...") in runtime-install.log or backend-boot.log'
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
    installed_pack_receipt = $installedPackReceipt
    installed_runtime_manifest = $runtimeManifest
    verified_logs = $logCandidates
    baseline_desktop_exe_sha256 = $baselineExeSha
    candidate_desktop_exe_sha256 = $candidateExeSha
    local_origin_marker_verified = $true
    network_fallback_detected = $false
  } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $EvidenceDir 'manifest-verification.json') -Encoding utf8

  # 5. Assert Test Connection did NOT save any SSH profile to ~/.ssh/clio/config.
  $clioSshConfigAfter = if (Test-Path -LiteralPath $clioSshConfigPath -PathType Leaf) {
    Get-Content -LiteralPath $clioSshConfigPath -Raw -Encoding utf8
  } else {
    $null
  }
  if ($clioSshConfigAfter -ne $clioSshConfigBefore) {
    throw 'Unexpected modification to ~/.ssh/clio/config during Test Connection proof'
  }
} finally {
  # Snapshot OpenSSH binary + live clio/ssh/conhost process tree before stopping Desktop.
  try {
    $snapLines = New-Object System.Collections.Generic.List[string]
    $snapLines.Add("=== Get-Command ssh -All ===")
    foreach ($c in @(Get-Command ssh -All -ErrorAction SilentlyContinue)) {
      $snapLines.Add("$($c.CommandType) $($c.Source)")
    }
    $snapLines.Add("=== ssh -V ===")
    $sshVerOut = (& ssh -V 2>&1) -join "`n"
    $snapLines.Add($sshVerOut)
    $snapLines.Add("=== Live Win32_Process (clio|ssh|conhost|OpenConsole) ===")
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
      Where-Object { $_.Name -match 'clio|ssh|conhost|OpenConsole|msedgewebview2' } |
      Sort-Object ProcessId
    foreach ($p in $procs) {
      $snapLines.Add("PID=$($p.ProcessId) PPID=$($p.ParentProcessId) Name=$($p.Name) Cmd=$($p.CommandLine)")
    }
    $snapLines.Add("=== NetTCPConnection (sshPort=$sshPort or ssh.exe) ===")
    $sshPids = @($procs | Where-Object { $_.Name -ieq 'ssh.exe' } | ForEach-Object { $_.ProcessId })
    if ($sshProc) { $sshPids += $sshProc.Id }
    $conns = Get-NetTCPConnection -ErrorAction SilentlyContinue |
      Where-Object { $_.LocalPort -eq $sshPort -or $_.RemotePort -eq $sshPort -or ($sshPids -contains $_.OwningProcess) }
    foreach ($tc in $conns) {
      $snapLines.Add("PID=$($tc.OwningProcess) State=$($tc.State) Local=$($tc.LocalAddress):$($tc.LocalPort) Remote=$($tc.RemoteAddress):$($tc.RemotePort)")
    }
    $snapLines.Add("=== ~/.ssh contents ===")
    $userSshDir = Join-Path $env:USERPROFILE '.ssh'
    if (Test-Path -LiteralPath $userSshDir) {
      foreach ($f in @(Get-ChildItem -LiteralPath $userSshDir -ErrorAction SilentlyContinue)) {
        $snapLines.Add("$($f.Name) ($($f.Length) bytes)")
      }
      $cfgPath = Join-Path $userSshDir 'config'
      if (Test-Path -LiteralPath $cfgPath) {
        $snapLines.Add("--- ~/.ssh/config ---")
        $snapLines.Add((Get-Content -LiteralPath $cfgPath -Raw -ErrorAction SilentlyContinue))
      }
    }
    Set-Content -LiteralPath (Join-Path $EvidenceDir 'process-snapshot.txt') -Value $snapLines -Encoding utf8
  } catch { }
  # Best-effort copy of backend-boot.log / runtime-install.log even if the driver failed mid-boot.
  try {
    $fallbackInstallLog = Join-Path $installDir 'data\runtime-install.log'
    if ((Test-Path -LiteralPath $fallbackInstallLog -PathType Leaf) -and -not (Test-Path -LiteralPath $runtimeInstallLog -PathType Leaf)) {
      Copy-Item -LiteralPath $fallbackInstallLog -Destination $runtimeInstallLog -Force -ErrorAction SilentlyContinue
    }
    $fallbackBootEvidence = Join-Path $EvidenceDir 'backend-boot.log'
    if (-not (Test-Path -LiteralPath $fallbackBootEvidence -PathType Leaf)) {
      $bootRoots = @($installDir, (Join-Path $WorkRoot 'desktop-state-baseline'), (Join-Path $WorkRoot 'desktop-state-candidate'), $env:LOCALAPPDATA) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Container) }
      $foundBoot = @(foreach ($r in $bootRoots) { Get-ChildItem -LiteralPath $r -Recurse -Filter 'backend-boot.log' -ErrorAction SilentlyContinue }) | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
      if ($foundBoot) {
        Copy-Item -LiteralPath $foundBoot.FullName -Destination $fallbackBootEvidence -Force -ErrorAction SilentlyContinue
      }
    }
  } catch { }
  if ($desktopProc -and -not $desktopProc.HasExited) {
    Stop-ProcessTreeByPid -RootPid $desktopProc.Id
  }
  # Also stop this run's detached clio-core daemon if recorded in our private state dir.
  $corePidFile = Join-Path $WorkRoot 'core-supervision\clio-runtime.pid'
  if (Test-Path -LiteralPath $corePidFile -PathType Leaf) {
    $corePidText = (Get-Content -LiteralPath $corePidFile -Raw -Encoding utf8).Trim()
    $corePid = 0
    if ([int]::TryParse(($corePidText -split '\s+')[0], [ref]$corePid)) {
      Stop-ProcessTreeByPid -RootPid $corePid
    }
  }
  if ($sshProc -and -not $sshProc.HasExited) {
    Stop-ProcessTreeByPid -RootPid $sshProc.Id
  }
  # Strip only our synthetic [127.0.0.1]:$sshPort known_hosts line so zero runner residue remains.
  if ($sshPort -gt 0 -and (Test-Path -LiteralPath $knownHostsPath -PathType Leaf)) {
    $needle = "[127.0.0.1]:$sshPort "
    $kept = @(Get-Content -LiteralPath $knownHostsPath -Encoding utf8 | Where-Object { -not $_.StartsWith($needle) })
    if (-not $knownHostsExisted -and $kept.Count -eq 0) {
      Remove-Item -LiteralPath $knownHostsPath -Force -ErrorAction SilentlyContinue
    } else {
      Set-Content -LiteralPath $knownHostsPath -Value $kept -Encoding utf8
    }
  }
}
