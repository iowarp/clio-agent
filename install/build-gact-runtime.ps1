#requires -Version 5.1
<#
.SYNOPSIS
  Build the PORTABLE embedded clio-agent runtime for the bundled CLIO
  Desktop installer variant (Windows). macOS/Linux: build-gact-runtime.sh.

.DESCRIPTION
  Replaces gact-tui's retired build-clio-runtime.ps1 (#909): that script
  built a `uv venv --relocatable`, whose python.exe is a shim loading the
  BUILD HOST's base interpreter from pyvenv.cfg `home` -- so the shipped
  runtime could never start on a fresh machine. This script instead ships
  the interpreter itself: uv's python-build-standalone distribution is
  copied INTO the runtime and the clio-agent wheel is installed directly
  into it (no venv, no pyvenv.cfg, no build-host paths on the exec path).

  The runtime self-describes via a generic manifest (<out>\runtime.json,
  iowarp/gact-tui#311) so the desktop launcher needs zero knowledge of
  what's inside:
    {"schema": 1, "exec": ["python/python.exe", "-I", "-B", "-m", "clio_agent.gact", "--no-agent"]}

  Console-script exes are DELETED after install: they embed absolute
  build paths and break on relocation -- `-m clio_agent.gact` is the only
  supported entry. The build proves portability on the real object: the
  finished tree is copied to a temp location and booted from there.

.PARAMETER Out
  Output directory for the runtime tree (required). clio-bundles.yml
  passes the gact-tui submodule's src-tauri\gact-runtime.

.PARAMETER Ref
  clio-agent git ref to install. Defaults to $env:CLIO_REF or "develop".

.PARAMETER Source
  Local clio-agent checkout to install from instead of the git ref (CI
  passes its own workspace so the runtime is built from EXACTLY the
  released tree). Defaults to $env:CLIO_AGENT_SOURCE. It must have built
  tools\document-helper, which the wheel carries.

.PARAMETER PythonVersion
  Python minor version. Defaults to $env:CLIO_RUNTIME_PYTHON or "3.14" (standard GIL build).
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory)][string] $Out,
  [string] $Ref = $(if ($env:CLIO_REF) { $env:CLIO_REF } else { 'develop' }),
  [string] $Source = $env:CLIO_AGENT_SOURCE,
  [string] $PythonVersion = $(if ($env:CLIO_RUNTIME_PYTHON) { $env:CLIO_RUNTIME_PYTHON } else { '3.14' })
)

$ErrorActionPreference = 'Stop'

# Copy, never hardlink, every file uv installs into the runtime. uv's default on Windows
# hardlinks from its cache, so each installed file has a link count above one, and tar.exe
# (pack-gact-runtime.ps1) then writes any file it sees under the same file ID as a hardlink
# entry. The desktop setup's unpacker (gact-tui runtime_unpack.rs) refuses links, so one
# such entry (pywin32's pythonwin/pywin/Demos/ocx/demoutils.py) stopped every packaged
# Windows start. build_document_env.py already copies for the same reason.
$env:UV_LINK_MODE = 'copy'

function Get-DirSizeMB([string] $path) {
  if (-not (Test-Path $path)) { return 0 }
  $sum = (Get-ChildItem -LiteralPath $path -Recurse -File -ErrorAction SilentlyContinue |
            Measure-Object -Property Length -Sum).Sum
  if (-not $sum) { return 0 }
  return [math]::Round($sum / 1MB, 1)
}

# Invoke-Native: stream output, gate purely on exit code (uv writes
# progress to stderr, which PS 5.1 would otherwise promote to an error).
function Invoke-Native {
  param([Parameter(Mandatory)][string] $Exe, [string[]] $Args)
  $prev = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    & $Exe @Args 2>&1 | ForEach-Object { "$_" }
  } finally {
    $ErrorActionPreference = $prev
  }
  if ($LASTEXITCODE -ne 0) {
    throw "$Exe $($Args -join ' ') failed (exit $LASTEXITCODE)"
  }
}

$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
  Write-Error "build-gact-runtime: 'uv' is required but not found on PATH."
  exit 1
}
Write-Host "[build-gact-runtime] uv: $($uv.Source) ($((& $uv.Source --version) 2>$null))"

# Always rebuild from clean so a stale tree can't leak into the bundle.
if (Test-Path $Out) {
  Write-Host "[build-gact-runtime] removing existing $Out before rebuild"
  Remove-Item -LiteralPath $Out -Recurse -Force
}
New-Item -ItemType Directory -Path $Out -Force | Out-Null
$Out = (Resolve-Path $Out).Path

# --- 1. interpreter: python-build-standalone, copied INTO the runtime ---
$staging = Join-Path $Out '.uv-python-staging'
Write-Host "[build-gact-runtime] installing standalone CPython $PythonVersion"
Invoke-Native -Exe $uv.Source -Args @('python', 'install', $PythonVersion, '--install-dir', $staging)
# The staging dir holds the real versioned dist plus a bare-minor alias
# (cpython-<minor>-... junction -> cpython-<patch>-...). Copy the real one.
$dist = Get-ChildItem -LiteralPath $staging -Directory |
  Where-Object { $_.Name -match ('^cpython-' + [regex]::Escape($PythonVersion) + '\.\d') } |
  Select-Object -First 1
if (-not $dist) { throw "build-gact-runtime: no cpython dist under $staging" }
Copy-Item -LiteralPath $dist.FullName -Destination (Join-Path $Out 'python') -Recurse
Remove-Item -LiteralPath $staging -Recurse -Force

# Our copy is a private distribution now, not uv's managed install --
# drop the PEP 668 marker so `uv pip install --python` targets it.
Get-ChildItem -LiteralPath (Join-Path $Out 'python') -Recurse -Depth 2 -Filter 'EXTERNALLY-MANAGED' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }

$pyBinRel = 'python/python.exe'
$pyBin = Join-Path $Out 'python\python.exe'
if (-not (Test-Path $pyBin)) { throw "build-gact-runtime: $pyBinRel missing in dist" }

# --- 2. install clio-agent + the portable science launcher -------------
# $checkout always ends up a local clio-agent tree with its OWN pyproject.toml
# + uv.lock -- $Source directly, or a fresh clone of $Ref otherwise -- so step
# 2b can export that EXACT lock as a constraint file. Without this, the
# `uv pip install $spec ...` below is an unlocked resolve against whatever is
# on PyPI at build time: the incident this fixes shipped iowarp-core 2.2.1 in
# a bundle while uv.lock (and CI) were still on 2.1.0.
$cleanupCheckout = $null
if ($Source) {
  if (-not (Test-Path (Join-Path $Source 'pyproject.toml'))) {
    throw "build-gact-runtime: Source=$Source is not a clio-agent checkout"
  }
  $checkout = (Resolve-Path $Source).Path
  $spec = $checkout
} else {
  $checkout = Join-Path ([System.IO.Path]::GetTempPath()) ("clio-agent-ref-checkout-" + [System.IO.Path]::GetRandomFileName())
  $cleanupCheckout = $checkout
  Write-Host "[build-gact-runtime] cloning clio-agent@$Ref to export its lock"
  Invoke-Native -Exe 'git' -Args @('clone', '--quiet', '--depth', '1', '--branch', $Ref, 'https://github.com/iowarp/clio-agent.git', $checkout)
  $spec = $checkout
}

# --- 2b. export uv.lock as a constraint so the resolve below cannot drift ---
# $BundleExtras is THE bundle's install set, defined once: the export below and
# the install after it both use it, so the constraint file covers every package
# the install can pull in (an extra missing from the export resolves unpinned --
# how pytz drifted off the lock). Everything the bundle ships beyond base deps
# lives in the `desktop` extra of pyproject.toml, never as a pin in this script:
# a separate pin is resolved against the lock only at build time, which is how a
# hardcoded clio-kit==2.10.6 (click>=8.3.3) broke against the locked click.
# scripts/check_bundle_matches_lock.py BUNDLE_EXTRAS must equal this list
# (tests/test_scripts/test_check_bundle_matches_lock.py enforces it).
$BundleExtras = @('argonne', 'copilot', 'desktop', 'flowcept')
$constraints = Join-Path $Out '.lock-constraints.txt'
Write-Host "[build-gact-runtime] exporting $checkout\uv.lock (extras: $($BundleExtras -join ',')) as an install constraint"
$exportArgs = @('export', '--project', $checkout, '--frozen', '--no-hashes', '--no-emit-project', '-o', $constraints)
foreach ($extra in $BundleExtras) { $exportArgs += @('--extra', $extra) }
Invoke-Native -Exe $uv.Source -Args $exportArgs | Select-Object -Last 5
if (-not (Test-Path $constraints) -or (Get-Item $constraints).Length -eq 0) {
  throw 'build-gact-runtime: uv export produced no constraints'
}

$bundleSpec = "$spec[$($BundleExtras -join ',')]"
Write-Host "[build-gact-runtime] installing: $bundleSpec (locked)"
Invoke-Native -Exe $uv.Source -Args @('pip', 'install', '--python', $pyBin, '--constraint', $constraints, $bundleSpec)

Remove-Item -LiteralPath $constraints -Force -ErrorAction SilentlyContinue

# check_bundle_matches_lock.py is the automated proof this constraint actually
# took effect (release-time backstop, not a substitute for it) -- run from the
# CI workflow right after this script, against $checkout's uv.lock (the exact
# tree this runtime was built from -- $env:GITHUB_WORKSPACE\uv.lock in CI).

# clio-kit materializes each locked MCP server with uv on first use. Ship uv
# beside the relocatable runtime instead of requiring a fresh desktop user to
# install developer tooling or discover PATH configuration.
$runtimeBin = Join-Path $Out 'bin'
New-Item -ItemType Directory -Path $runtimeBin -Force | Out-Null
Copy-Item -LiteralPath $uv.Source -Destination (Join-Path $runtimeBin 'uv.exe') -Force
# uvx.exe is uv's shim that runs the sibling uv as `uv tool run`; a renamed uv
# copy still behaves as plain uv.
$uvx = Join-Path (Split-Path -Parent $uv.Source) 'uvx.exe'
if (-not (Test-Path -LiteralPath $uvx -PathType Leaf)) { throw "uvx.exe shim missing beside $($uv.Source)" }
Copy-Item -LiteralPath $uvx -Destination (Join-Path $runtimeBin 'uvx.exe') -Force

# CLIO installs marketplace plugins with git, which a fresh Windows machine does
# not have. Ship Git for Windows' MinGit (relocatable by design; entry point
# git\cmd\git.exe), which clio_agent/runtime/git_executable.py falls back to when
# the machine has no git of its own. Git Credential Manager stays (about 28 MB
# unpacked, 11 MB compressed) so private repositories can still sign in; only
# Scalar and the updater stub are removed.
$mingitVersion = '2.56.0.4'
$mingitTag = 'v2.56.0.windows.4'
if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') {
  $mingitAsset = "MinGit-$mingitVersion-arm64.zip"
  $mingitSha256 = '70f7649f78088c1db1d2f3571ca46a04d5bef06e4e9d56d8ed7f9829e8c6c4db'
} else {
  $mingitAsset = "MinGit-$mingitVersion-64-bit.zip"
  $mingitSha256 = 'e3bf78351fe777fba47ddee5950082f8a98bb0f02604fdc7ba3ee2cb68ffa877'
}
$gitRoot = Join-Path $Out 'git'
$mingitZip = Join-Path ([System.IO.Path]::GetTempPath()) $mingitAsset
Write-Host "[build-gact-runtime] downloading $mingitAsset"
Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/git-for-windows/git/releases/download/$mingitTag/$mingitAsset" -OutFile $mingitZip
$mingitActual = (Get-FileHash -LiteralPath $mingitZip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($mingitActual -ne $mingitSha256) {
  throw "build-gact-runtime: $mingitAsset checksum $mingitActual, expected $mingitSha256"
}
Expand-Archive -LiteralPath $mingitZip -DestinationPath $gitRoot -Force
Remove-Item -LiteralPath $mingitZip -Force
foreach ($mingwBin in @('ucrt64\bin', 'clangarm64\bin', 'mingw64\bin')) {
  $dir = Join-Path $gitRoot $mingwBin
  if (-not (Test-Path -LiteralPath $dir)) { continue }
  foreach ($name in @('scalar.exe', 'git-update-git-for-windows')) {
    Remove-Item -LiteralPath (Join-Path $dir $name) -Force -ErrorAction SilentlyContinue
  }
}
Remove-Item -LiteralPath (Join-Path $gitRoot 'cmd\scalar.exe') -Force -ErrorAction SilentlyContinue
$bundledGit = Join-Path $gitRoot 'cmd\git.exe'
if (-not (Test-Path -LiteralPath $bundledGit)) {
  throw "build-gact-runtime: MinGit has no cmd\git.exe"
}
# MinGit's own system config is kept: credential.helper=manager and its include
# of an installed Git for Windows' system config still apply. MinGit has no
# git-lfs, so its required LFS filter would fail every LFS checkout; the Windows
# certificate store (Schannel) lets enterprise roots work.
$mingitConfig = Join-Path $gitRoot 'etc\gitconfig'
Invoke-Native -Exe $bundledGit -Args @('config', '--file', $mingitConfig, '--remove-section', 'filter.lfs')
Invoke-Native -Exe $bundledGit -Args @('config', '--file', $mingitConfig, 'http.sslBackend', 'schannel')
$helper = (& $bundledGit config --file $mingitConfig --get credential.helper)
if ($LASTEXITCODE -ne 0 -or $helper -ne 'manager') {
  throw "build-gact-runtime: MinGit's credential.helper is '$helper', expected 'manager'"
}
Invoke-Native -Exe $bundledGit -Args @('--version')
Write-Host "[build-gact-runtime] bundled git: $(Get-DirSizeMB $gitRoot) MB"

$sizeBefore = Get-DirSizeMB $Out
Write-Host "[build-gact-runtime] size before prune: $sizeBefore MB"

# --- 3. prune -----------------------------------------------------------
$pyRoot = Join-Path $Out 'python'
Get-ChildItem -LiteralPath $pyRoot -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
Get-ChildItem -LiteralPath $pyRoot -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue |
  ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }

$sitePkgs = Join-Path $pyRoot 'Lib\site-packages'
if (Test-Path $sitePkgs) {
  # in-package tests/ trees in vendored deps (clio_agent ships none)
  Get-ChildItem -LiteralPath $sitePkgs -Directory -ErrorAction SilentlyContinue | ForEach-Object {
    foreach ($t in @('tests', 'test')) {
      $td = Join-Path $_.FullName $t
      if (Test-Path $td) { Remove-Item -LiteralPath $td -Recurse -Force -ErrorAction SilentlyContinue }
    }
  }
  # Files no run of CLIO reads (about 1,100 in 0.9.5.1): every one is another file
  # to write, scan for malware and sign on install. Nested test suites (numpy's
  # alone is about 490), the C/C++ headers for compiling against numpy or pyarrow,
  # and the stdlib's IDLE and turtle demos. Same list in build-gact-runtime.sh.
  # Type stubs (.pyi) stay: globus_sdk reads its own at import, and griffe
  # merges them into FastMCP tool docs.
  Get-ChildItem -LiteralPath $sitePkgs -Recurse -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @('tests', 'test') -and $_.Parent.FullName -ne $sitePkgs -and $_.Parent.Parent.FullName -ne $sitePkgs } |
    Sort-Object { $_.FullName.Length } |
    ForEach-Object { if (Test-Path -LiteralPath $_.FullName) { Remove-Item -LiteralPath $_.FullName -Recurse -Force } }
  # litellm\proxy\_experimental\out is the litellm proxy's web dashboard (708 files); CLIO
  # calls litellm as a library and never serves it.
  foreach ($unread in @('pyarrow\include', 'numpy\_core\include', '..\idlelib', '..\turtledemo', 'litellm\proxy\_experimental\out')) {
    $unreadDir = Join-Path $sitePkgs $unread
    if (Test-Path -LiteralPath $unreadDir) { Remove-Item -LiteralPath $unreadDir -Recurse -Force }
  }
  # *.dist-info/RECORD is KEPT: the desktop upgrades this runtime in place
  # with `uv pip install`, and without RECORD uv cannot uninstall the old
  # version -- stale modules and duplicate metadata survive the upgrade.

  # Installer-hostile filenames (NSIS aborts on parens/brackets -- the
  # litellm benchmark-data lesson from the 0.7.0 gact-tui release).
  $benchDir = Join-Path $sitePkgs 'litellm\proxy\guardrails\guardrail_hooks\litellm_content_filter\guardrail_benchmarks'
  if (Test-Path -LiteralPath $benchDir) {
    Remove-Item -LiteralPath $benchDir -Recurse -Force -ErrorAction SilentlyContinue
  }
  # Import and static libraries (.lib) are read only when linking a program, never when one
  # runs (198 MB in 0.9.5.1, most of it iowarp_core's). Python's own python\libs is kept.
  Get-ChildItem -LiteralPath $sitePkgs -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -eq '.lib' } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
  # Google's discovery documents for every Google API (107 MB in 0.9.5.1): CLIO builds
  # only the Drive v3 client (gact/storage/drive_filesystem.py), read from this cache.
  $discovery = Join-Path $sitePkgs 'googleapiclient\discovery_cache\documents'
  if (Test-Path -LiteralPath $discovery) {
    Get-ChildItem -LiteralPath $discovery -File | Where-Object { $_.Name -ne 'drive.v3.json' } |
      ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
    if (-not (Test-Path -LiteralPath (Join-Path $discovery 'drive.v3.json'))) {
      throw 'build-gact-runtime: googleapiclient has no drive.v3.json to keep'
    }
  }
  Get-ChildItem -LiteralPath $pyRoot -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '[()\[\]]' } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
  $offenders = @(Get-ChildItem -LiteralPath $pyRoot -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '[()\[\]]' })
  if ($offenders.Count -gt 0) {
    $offenders | ForEach-Object { Write-Host "  installer-hostile: $($_.FullName)" }
    throw "build-gact-runtime: $($offenders.Count) installer-hostile filenames remain after prune"
  }
  # The runtime's interpreter ignores the person's user site-packages (see the file).
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'clio-isolate-user-site.pth') -Destination $sitePkgs
}

# Console-script exes embed the absolute build path -- relocation traps.
# Rebuild the coding agent's entry below with a launcher-relative interpreter.
$scriptsDir = Join-Path $pyRoot 'Scripts'
if (Test-Path $scriptsDir) {
  Get-ChildItem -LiteralPath $scriptsDir -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notmatch '^python' } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
}
# setuptools' launcher stubs and distlib's GUI stubs under site-packages are dead
# weight because console scripts are deleted and ``-m`` is the GACT entry. Keep
# real packaged runtimes: the Codex SDK provider executable, iowarp-core's native
# daemon/tools, and distlib's console launchers (t64.exe, t64-arm.exe), which
# runtime/fence_ssh.py builds the fenced shell's ssh.exe/scp.exe/sftp.exe from.
# Without them the fence has only .cmd shims, and cmd.exe refuses any ssh command
# line over 8191 characters (a relay script). Removing clio-run.exe (clio_run.exe before 2.5) leaves imports
# healthy but silently forces ARC to degrade when the first agent is built.
# Playwright's node.exe is fetched, hash-checked, the first time the agent opens a browser
# (gact/browser/driver.py), the same step as macOS and Linux. Staged before the sweep below,
# which used to delete node.exe and leave Windows bundles with no browser driver at all.
if (Test-Path $sitePkgs) {
  & $pyBin -I -B (Join-Path $PSScriptRoot 'stage_playwright_node.py') $sitePkgs
  if ($LASTEXITCODE -ne 0) { throw 'build-gact-runtime: staging Playwright''s Node.js failed' }
  # pip, C/Cython build sources and dist-info markers, the same on every OS.
  & $pyBin -I -B (Join-Path $PSScriptRoot 'prune_runtime.py') $sitePkgs
  if ($LASTEXITCODE -ne 0) { throw 'build-gact-runtime: pruning unread runtime files failed' }
}
if (Test-Path $sitePkgs) {
  $codexCli = Join-Path $sitePkgs 'codex_cli_bin\bin\codex.exe'
  $iowarpCoreBin = Join-Path $sitePkgs 'iowarp_core\bin'
  $distlibDir = Join-Path $sitePkgs 'distlib'
  Get-ChildItem -LiteralPath $sitePkgs -Recurse -File -Filter '*.exe' -ErrorAction SilentlyContinue |
    Where-Object {
      $_.FullName -ne $codexCli -and
      -not $_.FullName.StartsWith($iowarpCoreBin, [System.StringComparison]::OrdinalIgnoreCase) -and
      -not ($_.DirectoryName -eq $distlibDir -and $_.Name -match '^t(32|64|64-arm)\.exe$')
    } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
  if (-not (Test-Path -LiteralPath $codexCli)) {
    throw 'build-gact-runtime: packaged Codex provider executable is missing'
  }
  # Strip pruned companion binaries (codex-exec-server, codex-code-mode-host, duplicate rg)
  # from dist-info RECORD to match build-gact-runtime.sh.
  Get-ChildItem -LiteralPath $sitePkgs -Directory -Filter 'openai_codex_cli_bin-*.dist-info' -ErrorAction SilentlyContinue |
    ForEach-Object {
      $rec = Join-Path $_.FullName 'RECORD'
      if (Test-Path -LiteralPath $rec) {
        $kept = Get-Content -LiteralPath $rec | Where-Object { $_ -notmatch '^codex_cli_bin/bin/(codex-(exec-server|code-mode-host)|rg)\.exe,' }
        [System.IO.File]::WriteAllLines($rec, [string[]]$kept, (New-Object System.Text.UTF8Encoding $false))
      }
    }
  $fenceLauncher = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 't64-arm.exe' } else { 't64.exe' }
  if (-not (Test-Path -LiteralPath (Join-Path $distlibDir $fenceLauncher))) {
    throw "build-gact-runtime: distlib's $fenceLauncher (the fenced shell's ssh launcher) is missing"
  }
  $coderLauncher = @'
import sysconfig
from distlib.scripts import ScriptMaker
from importlib.metadata import distribution

entry, = distribution('clio-agent').entry_points.select(group='console_scripts', name='clio-coder')
maker = ScriptMaker(None, sysconfig.get_path('scripts'))
maker.executable = r'<launcher_dir>\..\python.exe'
maker.variants = {''}
maker.make(f'{entry.name} = {entry.value}', {'interpreter_args': ['-I', '-B']})
'@
  Invoke-Native -Exe $pyBin -Args @('-I', '-B', '-c', $coderLauncher)
  # iowarp-core 2.5 ships the daemon as clio-run.exe; earlier releases as clio_run.exe.
  $clioCoreLauncher = @('clio-run.exe', 'clio_run.exe') |
    ForEach-Object { Join-Path $iowarpCoreBin $_ } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
  if (-not $clioCoreLauncher) {
    throw 'build-gact-runtime: packaged clio-core launcher is missing'
  }
}

# Stage the pinned GitHub Copilot runtime inside the archive so first Copilot turns
# never wait 60+ s to download github-copilot-*-win32-x64.tgz at first use.
Write-Host "[build-gact-runtime] staging bundled GitHub Copilot runtime"
$copilotStage = Join-Path $Out 'copilot-runtime'
$prevCopilotDir = $env:COPILOT_CLI_EXTRACT_DIR
$env:COPILOT_CLI_EXTRACT_DIR = $copilotStage
try {
  Invoke-Native -Exe $pyBin -Args @('-I', '-B', '-m', 'copilot', 'download-runtime')
} finally {
  $env:COPILOT_CLI_EXTRACT_DIR = $prevCopilotDir
}
Invoke-Native -Exe $pyBin -Args @('-I', '-B', '-c', 'from clio_agent.providers.copilot.runtime import staged_runtime_path; p = staged_runtime_path(); assert p, "bundled copilot-runtime not detected"; print(f"[build-gact-runtime] bundled copilot runtime OK: {p}")')

# Always pre-lay the locked Python document environment and hoisted Node packages inside
# the runtime archive so fresh installs adopt them in <0.1 s instead of running uv+pnpm
# (~80 s) during install or first use.
Write-Host "[build-gact-runtime] preparing locked document wheels"
$wheelBuilder = Join-Path $checkout 'install/build_document_wheels.py'
$documentStack = Join-Path $pyRoot 'Lib/site-packages/clio_agent/runtime/document_stack'
Invoke-Native -Exe $pyBin -Args @('-I', '-B', $wheelBuilder, '--stack', $documentStack, '--out', (Join-Path $Out 'document-wheels'), '--uv', $uv.Source)

Write-Host "[build-gact-runtime] laying out the document environment and Node packages"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'build_document_env.py'), '--runtime', $Out, '--uv', $uv.Source, '--drop-wheels')
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'prune_documents.py'), '--runtime', $Out)

# The Python Codex wheel contains only codex.exe. Ship the matching, verified
# protected-execution helpers too; installation must not depend on an anonymous
# GitHub API request that can be rate limited on a user's network.
Write-Host "[build-gact-runtime] preparing matching Windows execution helpers"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', '-c', 'from clio_agent.runtime.codex_windows_helpers import ensure_bundled_codex_windows_helpers; print(ensure_bundled_codex_windows_helpers())')

# The pinned default marketplace, installed here once: an install adopts this store
# instead of fetching, reading and importing ~3,500 files on the person's machine
# (clio_agent/plugins/prebuilt.py; the same step on every OS).
Write-Host "[build-gact-runtime] installing the default marketplace"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', '-m', 'clio_agent.plugins.prebuilt', 'build', '--out', (Join-Path $Out 'marketplace'))

# The Python packages of plugins people open files with, so their first use needs no network
# (clio_agent/plugins/bundled_packages.py). It reads the marketplace installed above.
Write-Host "[build-gact-runtime] preparing the wheels of the plugins that work without a network"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'build_plugin_wheels.py'), 'build', '--runtime', $Out)
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'build_plugin_npm.py'), '--runtime', $Out)

# --- 4. generic runtime manifest ----------------------------------------
# env reaches every child the server starts from this runtime: a helper that runs
# the bundled python without -B would otherwise write .pyc into the install.
$manifest = @{
  schema = 1
  exec = @($pyBinRel, '-I', '-B', '-m', 'clio_agent.gact', '--no-agent')
  env = @{ PYTHONDONTWRITEBYTECODE = '1' }
} | ConvertTo-Json -Compress -Depth 4
[System.IO.File]::WriteAllText((Join-Path $Out 'runtime.json'), $manifest + "`n")
Write-Host "[build-gact-runtime] manifest: $manifest"

# Prepare the real launch's bytecode in the release image, not on the user's
# first launch: the startup graph, the first-party packages, the standard
# library, and every module a real boot of this image imports (--launch-path
# boots it, so it runs after runtime.json exists). Compiling all of
# site-packages is both wasteful and invalid: some optional provider paths
# exceed Windows' legacy path limit.
Write-Host "[build-gact-runtime] compiling portable startup bytecode"
$precompiler = Join-Path $checkout 'install/precompile_runtime.py'
Invoke-Native -Exe $pyBin -Args @('-I', '-B', $precompiler, '--python-root', $pyRoot, '--stdlib', '--launch-path')
$compiled = @(Get-ChildItem -LiteralPath $pyRoot -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue).Count
if ($compiled -eq 0) {
  throw 'build-gact-runtime: bytecode preparation produced no .pyc files'
}
Write-Host "[build-gact-runtime] prepared $compiled bytecode files"

# Move heavy non-chat-path site-packages into optional/site-extras.tar BEFORE
# zip_site_packages.py so deferred packages (e.g. pandas) stay whole
# inside site-extras.tar rather than being split across clio-mixed.zip and
# site-extras/. bundled_archives.py extracts site-extras in the background (and
# on demand via _clio_site_extras if imported early).
Write-Host "[build-gact-runtime] packing non-chat site-packages into optional/site-extras.tar"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'pack_site_extras.py'), '--runtime', $Out)

# Prebuild trusted navigation-page plugin environments AFTER pack_site_extras.py and
# BEFORE zip_site_packages.py + trim_runtime.py: deduplication only relies on packages
# permanently resident in foreground runtime/python/Lib/site-packages, and zipping
# compacts each prebuilt plugin env into one clio-pure.zip for <0.2 s adoption.
Write-Host "[build-gact-runtime] prebuilding trusted navigation-page plugin environments"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'build_plugin_envs.py'), '--runtime', $Out, '--uv', $uv.Source)

$pluginEnvSites = @()
$pluginEnvsRoot = Join-Path $Out 'plugin-envs'
if (Test-Path -LiteralPath $pluginEnvsRoot) {
  $pluginEnvSites = @(
    Get-ChildItem -LiteralPath $pluginEnvsRoot -Directory -ErrorAction SilentlyContinue |
      ForEach-Object { Join-Path $_.FullName 'Lib\site-packages' }
  )
}
$allSiteDirs = @($sitePkgs, (Join-Path $Out 'documents\python\Lib\site-packages')) + $pluginEnvSites

# Pure-Python distributions import from one zip (with bytecode) instead of about
# 10,000 separate files; native and path-reading packages stay extracted.
foreach ($site in $allSiteDirs) {
  if (-not (Test-Path -LiteralPath $site)) { continue }
  Write-Host "[build-gact-runtime] zipping pure-Python packages in $site"
  Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'zip_site_packages.py'), '--site-packages', $site)
}
# The standard library's pure-Python modules import from python314.zip, one file
# instead of about 1,100 (the same step on every OS).
Write-Host "[build-gact-runtime] zipping the standard library"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'zip_stdlib.py'))

# Trim *.dist-info to what importlib.metadata reads (METADATA, entry_points.txt,
# top_level.txt; keeping RECORD for clio_agent only) and prune non-runtime stubs/docs.
foreach ($site in $allSiteDirs) {
  if (-not (Test-Path -LiteralPath $site)) { continue }
  Write-Host "[build-gact-runtime] trimming dist-info and non-runtime stubs in $site"
  Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'trim_runtime.py'), '--site-packages', $site)
}

# Keep the precompiled startup bytecode (.pyc) produced by precompile_runtime.py so
# cold first-launch under `python -I -B` loads bytecode directly instead of re-parsing
# every extracted .py module from source.

# Verify pre-laid document trees survived build-time precompile boots intact.
foreach ($docTree in @('documents\python\clio-prelaid.json', 'documents\node_modules\clio-prelaid.json')) {
  if (-not (Test-Path -LiteralPath (Join-Path $Out $docTree))) {
    throw "build-gact-runtime: pre-laid document tree missing ($docTree)"
  }
}

# Pack optional trees (git, documents) into single uncompressed tar bundles
# under optional/*.tar so install copy moves a handful of files instead of
# thousands while keeping copilot-runtime ready in the foreground for first chat.
Write-Host "[build-gact-runtime] packing optional runtime bundles"
Invoke-Native -Exe $pyBin -Args @('-I', '-B', (Join-Path $PSScriptRoot 'pack_optional_bundles.py'), '--runtime', $Out)

$sizeAfter = Get-DirSizeMB $Out
Write-Host "[build-gact-runtime] size after prune:  $sizeAfter MB (was $sizeBefore MB)"

# The one-shot upgrade repair writes a fingerprint marker next to Python.
# Prepare it in the built image so fresh Windows installs skip the 2,400+ file
# cold bytecode scan on first launch (matching build-gact-runtime.sh).
Write-Host "[build-gact-runtime] preparing bundled bytecode marker"
$markerScript = Join-Path ([System.IO.Path]::GetTempPath()) ("clio-bytecode-marker-" + [System.IO.Path]::GetRandomFileName() + ".py")
[System.IO.File]::WriteAllText($markerScript, @'
import sys
from pathlib import Path
from clio_agent.gact.runtime_bytecode_repair import repair_bundled_runtime_bytecode

report = repair_bundled_runtime_bytecode()
if report is not None and (report.errors or report.ambiguous_metadata):
    raise SystemExit("build-gact-runtime: bundled bytecode verification failed")
if not (Path(sys.prefix) / ".clio-bytecode-verified").is_file():
    raise SystemExit("build-gact-runtime: bundled bytecode marker was not prepared")
'@)
try {
  Invoke-Native -Exe $pyBin -Args @('-I', '-B', $markerScript)
} finally {
  Remove-Item -LiteralPath $markerScript -Force -ErrorAction SilentlyContinue
}

# --- 5. portability proof on the real object ----------------------------
# A venv would leave a pyvenv.cfg pinning the build host's interpreter;
# assert the failure mode is structurally absent, then boot the runtime
# FROM A RELOCATED COPY -- the invariant the old script never proved.
# documents\python is the relocatable document venv; prepare rewrites its home.
$venvCfg = @(Get-ChildItem -LiteralPath (Join-Path $Out 'python') -Recurse -Filter 'pyvenv.cfg' -ErrorAction SilentlyContinue)
if ($venvCfg.Count -gt 0) {
  throw "build-gact-runtime: pyvenv.cfg found -- runtime is venv-shaped, not portable"
}
function New-ExclusiveSmokeDir {
  param(
    [Parameter(Mandatory)][string] $Parent,
    [Parameter(Mandatory)][string] $Prefix
  )
  for ($alloc = 1; $alloc -le 16; $alloc++) {
    $candidate = Join-Path $Parent ("$Prefix-$PID-" + [System.Guid]::NewGuid().ToString('N'))
    try {
      New-Item -ItemType Directory -Path $candidate -ErrorAction Stop | Out-Null
      return $candidate
    } catch [System.IO.IOException] {
      if ($alloc -eq 16 -or -not (Test-Path -LiteralPath $candidate)) { throw }
    }
  }
  throw "build-gact-runtime: failed to allocate unique smoke directory ($Prefix) under $Parent"
}
function Remove-OwnedDirWithRetry {
  param(
    [Parameter(Mandatory)][string] $Path
  )
  if (-not (Test-Path -LiteralPath $Path)) { return $null }
  $removed = $false
  for ($attempt = 1; $attempt -le 10; $attempt++) {
    try {
      Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
      $removed = $true
      break
    } catch {
      if ($attempt -eq 10) {
        return "failed to remove ${Path}: $($_.Exception.Message)"
      }
      Start-Sleep -Milliseconds 500
    }
  }
  if ($removed -and (Test-Path -LiteralPath $Path)) {
    return "directory still present after removal: $Path"
  }
  return $null
}
$reloc = $null
$relocError = $null
try {
  $reloc = New-ExclusiveSmokeDir -Parent ([System.IO.Path]::GetTempPath()) -Prefix 'gact-runtime-relocated'
  foreach ($entry in @(Get-ChildItem -LiteralPath $Out -Force)) {
    Copy-Item -LiteralPath $entry.FullName -Destination $reloc -Recurse -Force
  }
  $relocPy = Join-Path $reloc 'python\python.exe'
  Write-Host "[build-gact-runtime] sanity (relocated): $relocPy -m clio_agent.gact --help"
  Invoke-Native -Exe $relocPy -Args @('-I', '-B', '-m', 'clio_agent.gact', '--help') | Out-Null
  Invoke-Native -Exe (Join-Path $reloc 'python\Scripts\clio-coder.exe') -Args @('acp', '--help') | Out-Null
  Invoke-Native -Exe $relocPy -Args @('-I', '-B', '-c', 'from clio_kit import cli; cli()', '--help') | Out-Null
  $relocUv = Join-Path $reloc 'bin\uv.exe'
  Invoke-Native -Exe $relocUv -Args @('--version') | Out-Null
  # The bundled git must work through CLIO's resolver with no git on PATH.
  Write-Host "[build-gact-runtime] sanity (relocated): bundled git ls-remote without git on PATH"
  $gitProbe = @'
from clio_agent.runtime.git_executable import resolve_git, run_git
git = resolve_git()
if git.source != "bundled":
    raise SystemExit(f"build-gact-runtime: resolver chose {git.source} git {git.path}")
run_git(["ls-remote", "https://github.com/iowarp/clio-agent-marketplace.git", "HEAD"],
        check=True, capture_output=True, timeout=120)
print(f"[build-gact-runtime] bundled git OK: {git.path}")
'@
  # A script file, not -c: Windows PowerShell 5.1 mangles quotes in native arguments.
  $gitProbeFile = Join-Path ([System.IO.Path]::GetTempPath()) ("clio-git-probe-" + [System.IO.Path]::GetRandomFileName() + ".py")
  [System.IO.File]::WriteAllText($gitProbeFile, $gitProbe)
  $previousPath = $env:PATH
  $previousGitExecPath = $env:GIT_EXEC_PATH
  try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    Remove-Item Env:GIT_EXEC_PATH -ErrorAction SilentlyContinue
    Invoke-Native -Exe $relocPy -Args @('-I', '-B', $gitProbeFile)
  } finally {
    $env:PATH = $previousPath
    if ($null -ne $previousGitExecPath) { $env:GIT_EXEC_PATH = $previousGitExecPath }
    Remove-Item -LiteralPath $gitProbeFile -Force -ErrorAction SilentlyContinue
  }
  # Imports and /v1/capabilities do not initialize ARC under --no-agent. Prove
  # the relocated image can launch clio-core and select the intended tiered
  # backend instead of degrading to LocalFS after installation.
  $relocCoreLauncher = @('clio-run.exe', 'clio_run.exe') |
    ForEach-Object { Join-Path $reloc "python\Lib\site-packages\iowarp_core\bin\$_" } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
  if (-not $relocCoreLauncher) {
    throw 'build-gact-runtime: relocated clio-core launcher is missing'
  }
  $previousUserDir = $env:CLIO_USER_DIR
  $previousFileCapacity = $env:CLIO_ARC_CTE_FILE_CAPACITY
  # The smoke proves the RELOCATED IMAGE can init clio-core; where its user
  # state lands is irrelevant to that, so keep it OFF the temp volume holding
  # the relocated copy (the build just wrote two ~1 GB trees there) and beside
  # $Out instead -- outside $Out so it can never reach the bundle. The file
  # tier is deliberately tiny because ARC's preflight demands
  # capacity + a 1 GiB free-space reserve on that volume, and a gigabyte-scale
  # request on a build volume buys nothing this gate is trying to prove: any
  # shortfall surfaces as a LOUD degrade to LocalFS indistinguishable from the
  # prune casualty the gate exists to catch.
  $smokeParent = [System.IO.Path]::GetDirectoryName($Out)
  $smokeUser = $null
  $previousAgentHome = $env:CLIO_AGENT_HOME
  $previousRuntimeStateDir = $env:CLIO_RUNTIME_STATE_DIR
  $previousCorePort = $env:CLIO_CORE_PORT
  $arcSmokeError = $null
  try {
    $smokeUser = New-ExclusiveSmokeDir -Parent $smokeParent -Prefix 'gact-runtime-arc-smoke'
    $env:CLIO_AGENT_HOME = $smokeUser
    $env:CLIO_USER_DIR = $smokeUser
    $env:CLIO_ARC_CTE_FILE_CAPACITY = '64MB'
    # Hermetic by explicit selection, not by degrade: the spawn lock, pidfile,
    # client registry and daemon log default to the host-global ~/.clio, which
    # on a build machine means sharing a daemon (and a log) with whatever else
    # runs there. Point them at the smoke's own directory so this proves the
    # RELOCATED IMAGE, and so the daemon log lands where the failure path looks.
    $env:CLIO_RUNTIME_STATE_DIR = (Join-Path $smokeUser 'runtime-state')
    # Private state also needs a private RPC endpoint: otherwise a developer's
    # running daemon on 9413 is mistaken for an unversioned smoke-owned daemon.
    # clio-core binds five adjacent endpoints. Probe the complete block below
    # OS ephemeral ranges so outgoing connections cannot take a neighbor.
    $env:CLIO_CORE_PORT = [string](Invoke-Native -Exe $relocPy -Args @('-I', '-B', (Join-Path $checkout 'install/arc_smoke.py'), '--reserve-core-port'))
    New-Item -ItemType Directory -Path $env:CLIO_RUNTIME_STATE_DIR -ErrorAction Stop | Out-Null
    # Diagnostic only: never fail the build because free space could not be read.
    $smokeFree = 'unknown'
    try {
      $smokeFree = "$([math]::Round((New-Object System.IO.DriveInfo((Get-Item $smokeUser).Root)).AvailableFreeSpace / 1GB, 2)) GB"
    } catch { }
    Write-Host "[build-gact-runtime] sanity (relocated ARC): initialize clio-core store (user dir $smokeUser, free $smokeFree)"
    # NOT swallowed: on a degrade the helper prints the typed reason, the stack
    # from a wrapper-free re-run, and the daemon log. That output IS the gate's
    # diagnostic value, and piping it away once already cost a release cycle.
    Invoke-Native -Exe $relocPy -Args @('-I', '-B', (Join-Path $checkout 'install/arc_smoke.py'))
  } catch {
    $arcSmokeError = $_
  } finally {
    $arcCleanupErr = if ($smokeUser) { Remove-OwnedDirWithRetry -Path $smokeUser } else { $null }
    if ($null -eq $previousRuntimeStateDir) {
      Remove-Item Env:CLIO_RUNTIME_STATE_DIR -ErrorAction SilentlyContinue
    } else { $env:CLIO_RUNTIME_STATE_DIR = $previousRuntimeStateDir }
    if ($null -eq $previousCorePort) { Remove-Item Env:CLIO_CORE_PORT -ErrorAction SilentlyContinue }
    else { $env:CLIO_CORE_PORT = $previousCorePort }
    if ($null -eq $previousUserDir) { Remove-Item Env:CLIO_USER_DIR -ErrorAction SilentlyContinue }
    else { $env:CLIO_USER_DIR = $previousUserDir }
    if ($null -eq $previousAgentHome) { Remove-Item Env:CLIO_AGENT_HOME -ErrorAction SilentlyContinue }
    else { $env:CLIO_AGENT_HOME = $previousAgentHome }
    if ($null -eq $previousFileCapacity) {
      Remove-Item Env:CLIO_ARC_CTE_FILE_CAPACITY -ErrorAction SilentlyContinue
    } else { $env:CLIO_ARC_CTE_FILE_CAPACITY = $previousFileCapacity }
    if ($null -ne $arcSmokeError) {
      if ($arcCleanupErr) {
        Write-Warning "[build-gact-runtime] cleanup warning after ARC smoke failure: $arcCleanupErr"
      }
    } elseif ($arcCleanupErr) {
      throw "build-gact-runtime: relocated ARC smoke cleanup left locked artifacts: $arcCleanupErr"
    }
  }
  if ($null -ne $arcSmokeError) {
    throw $arcSmokeError
  }
  # --help only proves imports; BOOT the relocated copy and poll the API --
  # the only automated proof a prune casualty or loader problem would fail.
  # Run in an isolated home/state/port and stop via CLIO's managed shutdown
  # route so owned clio-core daemons, helpers, locks, and listeners retire
  # cleanly on both normal and failed/early boots.
  $bootBudget = 300
  if ($env:CLIO_RUNTIME_BOOT_GATE_SECONDS) { $bootBudget = [int]$env:CLIO_RUNTIME_BOOT_GATE_SECONDS }
  $bootSmoke = $null
  $bootError = $null
  try {
    $bootSmoke = New-ExclusiveSmokeDir -Parent $smokeParent -Prefix 'gact-runtime-boot-smoke'
    Invoke-Native -Exe $relocPy -Args @(
      '-I', '-B', (Join-Path $checkout 'install/relocated_boot_smoke.py'),
      '--runtime', $reloc,
      '--state-dir', $bootSmoke,
      '--budget', "$bootBudget"
    )
  } catch {
    $bootError = $_
  } finally {
    $bootCleanupErr = if ($bootSmoke) { Remove-OwnedDirWithRetry -Path $bootSmoke } else { $null }
    if ($null -ne $bootError) {
      if ($bootCleanupErr) {
        Write-Warning "[build-gact-runtime] cleanup warning after boot failure: $bootCleanupErr"
      }
    } elseif ($bootCleanupErr) {
      throw "build-gact-runtime: relocated boot cleanup left locked artifacts: $bootCleanupErr"
    }
  }
  if ($null -ne $bootError) {
    throw $bootError
  }
} catch {
  $relocError = $_
} finally {
  $relocCleanupErr = if ($reloc) { Remove-OwnedDirWithRetry -Path $reloc } else { $null }
  if ($null -ne $relocError) {
    if ($relocCleanupErr) {
      Write-Warning "[build-gact-runtime] cleanup warning after relocated proof failure: $relocCleanupErr"
    }
  } elseif ($relocCleanupErr) {
    throw "build-gact-runtime: relocated runtime cleanup left locked artifacts: $relocCleanupErr"
  }
}
if ($null -ne $relocError) {
  throw $relocError
}

if ($cleanupCheckout) {
  $cleanupRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
  $cleanupTarget = [System.IO.Path]::GetFullPath($cleanupCheckout)
  if (-not $cleanupTarget.StartsWith((Join-Path $cleanupRoot 'clio-agent-ref-checkout-'))) {
    throw "build-gact-runtime: unexpected temporary checkout cleanup target $cleanupTarget"
  }
  Remove-Item -LiteralPath $cleanupTarget -Recurse -Force
}

Write-Host "[build-gact-runtime] OK - portable runtime ready at $Out ($sizeAfter MB)"
