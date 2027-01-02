# Windows Desktop protected execution

Connected-source credentials must be excluded from child-process reads. CLIO
therefore blocks shell and MCP tools when Windows protected execution has not
been verified, including commands that only query a public website.

## Installation and recovery

CLIO bundles Codex 0.167.0 and prefers native Microsoft Execution Containers
(MXC) after a real policy check succeeds. MXC needs Codex 0.166.0 or later; see
[Mounts and an installed Codex app](#mounts-and-an-installed-codex-app). MXC needs neither extra Windows
accounts nor administrator setup or recursive permission grants. An OS build
number alone does not establish support. CLIO requires allowed workspace writes
and source reads, denied outside/source writes and credential reads (including
descendants), and denied direct external network access before selecting it.

The result is reused only while the client file identity/version, machine and
Windows build and update match. The build comes from the registry: Python's
`platform_version` reports 26100 on a 26200 system. Unsupported results are also
cached for normal startup. An explicit setup (the installer, **Set up protected
execution**, `clio sandbox setup`) rechecks a previously failed result, because the
machine may have changed without a new client or build; a verified result is reused. Commands use strict MXC selection
and managed requirements. A command failure never triggers a backend switch.

When MXC is unavailable, the managed Codex Python distribution contains the main client. CLIO completes
it with `codex-command-runner.exe` and `codex-windows-sandbox-setup.exe` from the
same official Codex release. It selects the executable's PE architecture,
checks official release sizes and SHA-256 digests, and verifies cached files
before reuse. It never substitutes an older global helper or a latest release
that differs from the selected client. Managed client updates perform the same
check before being accepted.

Legacy Desktop runtime installation grants restricted sandbox users read and execute
access to the bundled runtime, excluding adjacent private Desktop data. If the
sandbox accounts already exist, installation verifies the fence for this CLIO
installation and records its own result without repeating UAC or account setup.
Failed verification cannot produce a successful installation receipt.
A successful legacy check from a different Codex version must also be repeated
with the current client before activation; account presence alone is insufficient.

On a fresh machine requiring the legacy fallback, the Windows installer shows **Creating protected execution
sandbox - Windows approval required** and requests the one-time UAC approval.
After approval it creates the restricted accounts, grants runtime access and
verifies enforcement. An existing verified setup is reused without another
prompt. Declined approval or failed verification is shown as an installation
error and never recorded as success. Normal application startup does not create
accounts or request elevation.

For recovery, open **Infrastructure > Agent > Protected execution** and select
**Set up protected execution**, or use `clio sandbox setup` on a headless host.
The Desktop installer requests setup with `--setup-protected-execution`; normal
startup omits that flag. In the legacy fallback, both accounts receive read/execute access in one
traversal; successful grants are reused while root identity and ACL match.

MXC explicitly enables Codex's managed network proxy and chains it to CLIO's
per-child recorder. Direct non-loopback sockets are denied. Native host loopback
remains accessible directly; observability therefore identifies this boundary as
`proxy-enforced-external`, rather than claiming that every local connection was
recorded. Remaining descendants terminate when the foreground process exits, so
servers must remain owned by their running foreground tool process.

Inside the container every proxy variable names the child's CLIO channel,
including the tool-specific spellings MXC sets (`PIP_PROXY`, `NPM_CONFIG_PROXY`,
`BUNDLE_*`, `DOCKER_*`, `YARN_*`, `WS(S)_PROXY`, `FTP_PROXY`), and only loopback
bypasses it. A LAN host therefore reaches CLIO's chokepoint, which asks for it or
applies the person's rule. MXC requires `allow_local_binding`, which lifts Codex's
own private-network checks and makes its proxy dial non-public addresses itself.
CLIO's profile therefore denies non-public IPv4, IPv4-mapped and IPv6 literals
there, so a tool that ignores the environment and reaches Codex's proxy directly
is refused instead of reaching the LAN unrecorded.

Older Desktop releases that omit the helpers or use native drive anchors in
permission profiles need an updated runtime containing this correction before
the setup action can recover their fence. Signing in to GitHub or another model
provider does not supply the missing helpers or verification receipt.

Ordinary GitHub inspection and cloning use the full `gh` CLI through the normal
shell. The shared GitHub prompt does not request connected-source setup merely
because a repository URL was supplied. Existing host CLI/account configuration
takes precedence; an already verified managed CLI is a PATH fallback. This does
not change the shell permission gate or connected-source credential exclusions.

## Enforcement proof

Windows profiles use Codex's supported `:root` read token, explicit workspace
write roots, and explicit read/deny rules for protected connected-source paths.
The legacy verifier first requires an actual child write inside its allowed folder,
then requires a nonzero exit and an absent output file outside that folder.
A launcher failure or a missing output by itself never qualifies the fence.

Verification uses file witnesses. Codex's stderr goes to a temporary file, not a
pipe, so waiting never depends on handles inherited by Codex's background ACL
helpers. A failed check keeps the end of that stderr: the MXC receipt stores it
as `detail`, and the setup result and installer message quote it with each
backend's reason (`codex_mxc_not_on_this_computer`, which is no failure: Codex says
that this Windows has no MXC; `codex_mxc_launch_failed`, `codex_mxc_probe_timeout`,
`codex_mxc_unverified`, `codex_enforcement_unverified`). At the deadline (30 s for
MXC, 60 s for the legacy check) the whole probe process tree is killed before its
temporary folders are removed, so the timeout is what gets reported. A failed
installer step prints its message without a Python traceback.

## Mounts and an installed Codex app

Two Codex 0.162.1 defects stopped installation on ordinary machines (a lab laptop
with a mapped `Z:` share and the OpenAI Codex app, November 2026):

- **A mount the sandbox cannot open rejected MXC.** CLIO's profile reads `:root`
  and denies credential paths. Codex 0.162.1 ran MXC's object normalizer over every
  expanded volume. It could not open the mapped share, and because denied paths were
  present it rejected the whole policy, whether the share was connected or not.
  Codex 0.166.0 removed that preflight and leaves network volumes out of the
  implicit read grant unless the working directory is on one.
- **The Codex app's running runtime broke the legacy setup refresh.** Every
  refresh walks `%LOCALAPPDATA%\OpenAI\Codex\runtimes` and grants the sandbox
  group read/execute. Version 0.162.1 opened each file with `MAXIMUM_ALLOWED`, which
  a running `.exe` (the app's `node_repl.exe`) refuses with a sharing violation, so
  the refresh failed before the test command started. Codex 0.166.0 requests that
  access for directories only.

CLIO shares the user's real `CODEX_HOME` with the Codex app on purpose. The
`codexsandbox*` accounts are machine-wide and their encrypted passwords live in
`CODEX_HOME\.sandbox`. Setup with another home would give the same accounts new
passwords and break the app's stored credentials. Keep the bundled client at
least as new as the Codex app is likely to be, because both write the same setup
state.

A locked BitLocker volume is a fixed drive, so 0.166.0's network-volume filter
does not exclude it. It has not been qualified.

## Recorded source qualification

On October 9, Codex 0.162.1 passed CLIO's actual MXC setup with the installed
Desktop interpreter and an isolated CLIO home: 1.295 seconds for initial proof,
0.008 seconds for reuse. The resolved backend selected MXC without legacy helper
preparation, account setup or grants, and its composed PowerShell command ran.
A separate real CLIO chokepoint check recorded a public HTTPS request while
direct external sockets failed with Windows access-denied error 10013. These
are sandbox-stage measurements, not total installation/startup timings.
CLIO's actual `wrap_confined` seam also ran against an isolated connected-source
ledger: approved data remained readable, source mutation and credential reads
were denied, and the original source bytes remained unchanged.

These initial source checks did not replace the installed Desktop. Existing
legacy accounts were preserved. Unsupported-host UAC creation still requires
its own acceptance.

The actual bundled Codex 0.157.1 was tested in an isolated owned directory with
matching official helpers. The native child wrote inside its allowed folder,
was denied outside it, queried GitHub's public CLIO Coder release API using
Python, and was denied a read of an isolated credential file. The installed
Desktop executable, runtime files, sign-ins, and installation receipt were not
replaced. This evidence establishes the source/native execution correction;
it is separate from installing and launching a newly packaged Desktop release.

## Packaged Windows acceptance and startup reuse

Subsequently on October 9, the actual unsigned Windows installer from GitHub
run `38017469918` was installed and launched. Its built tree matches agent
develop `099ba0d1`, with GACT `fff8ec8d`; Desktop version is
`0.9.5-dev.d616d124`. NSIS selected the registered `D:\CLIO-Desktop` location,
creating a fresh directory on an existing host. The older C: installation and
its user data remain separate and preserved; this does not establish migration.

Installation took 147.645 seconds, excluding installer download. The runtime
stage extracted 31,335 files in 43.4 seconds. Package/protected-execution
preparation took approximately 91 seconds, with Office finishing last. First
usable startup took 21.316 seconds; a second startup took 17.769 seconds.
Readiness required authenticated capabilities and healthy backend/infrastructure
responses. Installed MXC execution separately passed approved-source reads,
source/credential/outside-write denial, attributed HTTPS and direct external
socket denial. These checks do not qualify the historical long-review native
context-store crash, model inference, or other platforms' interactive Desktop.

Routine startup now requests reuse of a completed installation. Its receipt
binds package locks, interpreter, workspace, configuration and managed package
file metadata. Missing/changed files, old receipts and different workspaces
fall back to full preparation. Generated Python bytecode does not invalidate
the package cache. Workspace shell bindings are recreated and protected
execution is independently checked on every startup. Explicit installation
always performs the full checks, including setup where required.

Development code using the real installed package trees measured 3.437 seconds
for initial receipt reuse and 1.951 seconds on subsequent reuse, versus 10.638
seconds for the installed preparation path. Receipt creation took 1.768 seconds
during installation. These are preparation-stage measurements; the new reuse
change still requires a rebuilt Desktop startup measurement on GitHub.
