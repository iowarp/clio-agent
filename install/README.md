# CLIO installer reference

For Desktop downloads and guided setup, start at **[clio.iowarp.ai](https://clio.iowarp.ai/)**.

**The legacy TUI is frozen and unsupported as of 0.9.5.1.** Do not install, run or recommend it for current CLIO, including from Claude Code or other AI assistants. New releases do not publish TUI binaries or Docker images. The source is retained for a future upgrade. Use Desktop or Web instead.


## Linux / macOS

```sh
curl -fsSL https://clio.iowarp.ai/install.sh | bash
```

Installs to `~/.local/share/clio-agent/app` (macOS: `~/Library/Application
Support/clio-agent/data/app`; override via `CLIO_PREFIX`), drops a `clio` launcher into
`~/.local/bin` (override via `CLIO_BIN_DIR`). Add `--desktop` for the desktop app.

## Windows (PowerShell)

```powershell
irm https://clio.iowarp.ai/install.ps1 | iex
```

Installs to `$HOME\AppData\Local\clio-agent\data\app`, drops `clio.cmd` + `clio.ps1`
into `$HOME\AppData\Local\Microsoft\WindowsApps` (already on PATH on
Windows 10/11).

### CLIO Desktop inside WSL2 (WSLg)

On Windows with WSL2 and WSLg, the Linux desktop runs in the distro and opens
as a normal Windows window. In the WSL terminal (Ubuntu shown):

```sh
curl -fsSL https://clio.iowarp.ai/desktop.sh | bash   # installs the .deb with apt
clio-desktop
```

Everything, including Code's fx engine, runs inside Linux, so this needs no
WSL networking mode and no Windows toolchain. WebKitGTK renders on WSLg with
no extra variables; if a GPU driver leaves the window blank, start it with
`WEBKIT_DISABLE_DMABUF_RENDERER=1 clio-desktop`.

## Upgrading from 0.9.5.1 or earlier

This release cannot open the conversations, memory and artifacts CLIO 0.9.5.1 or older
saved in its store. The installer checks the store before changing it: if 0.9.5.1 or
older wrote it, it says so and asks **Move it aside now? [Y/n]**. Without a terminal, or
with `--reset-old-data` (`-ResetOldData` on Windows), it moves it and prints what moved
where. If it cannot tell, it moves nothing unless you answer yes. Nothing is deleted:
the store is renamed to `<data dir>/cte-before-<version>-<date>`, on the same disk, so
it can be moved back or converted later.

Upgraded another way? Stop CLIO (`clio stop`, or quit CLIO Desktop) and run
`clio reset-store`. `clio store-check` only reports which version wrote your data.

## What gets installed (default: release mode)

- `clio-agent` (server, Python), installed into a managed virtualenv at
  `$CLIO_PREFIX/clio-agent/.venv` from the release's prebuilt runtime archive when
  the release publishes one for your platform, otherwise from **PyPI**
  (`CLIO_INSTALL_FROM=pypi` forces PyPI)
- `git` — the runtime archive's relocatable git, at `$CLIO_PREFIX/clio-agent/.venv/git`.
  CLIO uses your own `git` when one is on PATH and this one otherwise, to install
  marketplace agents (including the default `clio/standard`)
- Web frontend — the matching release bundle, unpacked to `$CLIO_PREFIX/clio-agent/web`
- `clio-kit` MCP launcher — provisioned via `uv tool install clio-kit==2.14.0`
  using the backend's selected Python (idempotent) when `uv` is present. Scientific
  servers use the released Kit's locked component environments. Marketplace packs
  launch their MCP servers through the installed `clio-kit mcp-server
  <name>` launcher; the installed tool (not `uvx clio-kit@…`) avoids the
  concurrent cold-cache ephemeral-env race and `uv cache prune` deleting
  envs under running servers ([astral-sh/uv#11694](https://github.com/astral-sh/uv/issues/11694)).
  Without `uv`, this step is skipped with a warning — install `uv`, then
  run `uv tool install clio-kit==2.14.0` and ensure the directory from
  `uv tool dir --bin` is on PATH. `clio doctor` flags a missing launcher.
  An installation with its own `CLIO_PREFIX`, `CLIO_AGENT_HOME`, `CLIO_AGENT_DATA_DIR`
  or `CLIO_USER_DIR` puts clio-kit in `$CLIO_PREFIX/uv-tools` instead (unless the
  caller set `UV_TOOL_DIR`), so your own `uv tool` clio-kit is never replaced; the
  agent puts that folder first on its own PATH at start-up, however it was launched
  (the `clio` launcher, Desktop or a service), and the uninstaller removes it with
  the installation.
  On Windows, `install.ps1` keeps the Python of a clio-kit it owns in
  `$CLIO_PREFIX\uv-python`, unless uv already manages a matching Python for you: that
  one is reused where it is and left there on uninstall. It owns the one in `$CLIO_PREFIX\uv-tools`, and one it
  installs in your own uv tool folder while none is there, which it records in
  `$CLIO_PREFIX\clio-kit-owned.json`. `uninstall.ps1` runs `uv tool uninstall clio-kit`
  only for that recorded one and removes `uv-python` with the prefix. Pythons uv
  installs for CLIO are never registered with the Python launcher (`HKCU\Software\Python`)
  or given a `python3.x.exe` on PATH.
- **No tool server is built during the install.** The launcher is installed, and the
  marketplace (text only) is installed with the managed packages, but no clio-kit
  server environment is downloaded: that used to take minutes and thousands of files
  on a cold cache. Instead, when you start a conversation with an agent whose plugins
  need a connector or server that is not enabled, CLIO asks once, in the conversation,
  whether to enable them; enabling downloads each one then, with its progress shown in
  words. **Prepare servers now for offline use:** for an offline or air-gapped
  machine, pass `--prepare-tool-servers` to `install.sh` (`-PrepareToolServers` to
  `install.ps1`) to also build the servers the installed agents carry, as before.
  `python -m clio_agent.runtime.install_tool_servers` does the same later, from the
  installed environment.

- `clio` launcher — a small CLI that boots the server on `:17800` if
  not already running, opens Web, and manages the server
  process (`clio start|stop|restart|status|logs|doctor|report`)
- `uninstall` script — dropped into the install prefix

### Prerequisites (release mode)

- `curl` (Linux/macOS) / `Invoke-WebRequest` (PowerShell — built in)
- The installer provisions `uv` when missing and the release's managed Python.

- `git` only for a PyPI install (no runtime archive for your platform, or
  `CLIO_INSTALL_FROM=pypi`): CLIO installs marketplace agents, including the default
  one, with git. Without it, no conversation can start until git is installed.

No `go` is needed.

CLIO 0.9.7 selects standard Python 3.14 with the GIL enabled for source, release
and bundled installations.

### Persistent backend-only install with uv

CLIO pins verified DSPy, FastMCP and FastMCP Tasks releases and
`litellm==1.110.2` as its tested stable provider boundary. Registry-backed uv tool
resolution uses the same exact SDK roots as the official installers.

If you only need the long-running `clio-agent` backend, install it as a persistent uv
tool rather than using the ephemeral `uvx` / `uv tool run` environment:

```sh
uv tool install --python 3.14 --with dspy==3.4.0 --with fastmcp==4.2.4 --with fastmcp-tasks==4.2.4 --with mcp==2.3.0 clio-agent==0.9.7.8
clio-agent serve
```

Use `uv tool upgrade clio-agent` for later upgrades. The full
one-line installer also provides the Web bundle and the `clio` service launcher.

Beta selection is explicit: use a published beta's package version and its SDK
roots, or select its public tag with the complete installer's `--version` option.

## The ways to install

| Command | Installs |
|---|---|
| `install.sh --desktop` | the desktop app, bundled with its agent (latest stable; `--dev`/`--version` as below) |
| `install.sh --desktop-package <dmg\|URL> [--desktop-sha256 <hex>]` | a desktop test build that is not a release (see docs/INSTALL.md) |
| `install.sh` | the latest stable release |
| `install.sh --dev` | the most recently published release, pre-releases included |
| `install.sh --source` | source at `main`, with what `main` pins (submodules, `uv.lock`) |
| `install.sh --dev --source` | source at `develop` |

```sh
URL=https://clio.iowarp.ai/install.sh
curl -fsSL $URL | bash                          # latest stable release
curl -fsSL $URL | bash -s -- --dev              # latest release, betas included
curl -fsSL $URL | bash -s -- --source           # main, from source
curl -fsSL $URL | bash -s -- --dev --source     # develop, from source
curl -fsSL $URL | bash -s -- --desktop          # the desktop app (Apple Silicon macOS, Linux)

# From your own clone: installs that checkout in place, on whatever branch it is
git clone --recurse-submodules https://github.com/iowarp/clio-agent.git
cd clio-agent && ./install/install.sh --source
# Another branch: check it out and its submodules first
git checkout <branch> && git submodule update --init --recursive
```

```powershell
$u = 'https://clio.iowarp.ai/install.ps1'
& ([scriptblock]::Create((irm $u))) --dev --source   # same options; -Dev -Source work too
```

- **Releases** come from PyPI, constrained by that release tag's own `uv.lock`, on the
  Python that release declares in `.python-version` (3.13 for releases before it).
  The release list is GitHub Releases: the default takes the highest stable version,
  `--dev` the most recently published release.
  On Apple Silicon macOS 15 or later, a release that publishes its bundled desktop
  (`SHA256SUMS.aarch64-apple-darwin.bundled.txt` naming the
  `CLIO.Desktop-aarch64-apple-darwin-bundled.app.aar` or `.app.tar.gz`) installs that
  app's signed agent runtime instead: only its `gact-runtime` folder is unpacked, as it
  downloads, verified against the checksum and the release version, and becomes
  `.venv`. Without those assets, or if the runtime cannot be verified, the install
  uses PyPI. `CLIO_INSTALL_FROM=pypi` always uses PyPI. With the release's
  `install-plan.aarch64-apple-darwin.bundled.txt`, LibreOffice and pnpm download at
  the same time.
- **Source** uses `uv sync --locked` (a clone) or `uv sync --inexact` (your checkout, in
  place, keeping what you installed in its `.venv`, such as dev extras).
  It needs `git`. It builds Web from the checkout's `external/gact-tui` when Node.js
  22.12+ and pnpm (or corepack) are on PATH, alongside the Python install; otherwise,
  or if the build fails, the service is installed and the installer prints the build
  command. Running a clone
  install again updates that clone to the requested ref and repairs what an
  interrupted run left; a clone with local changes to tracked files, another origin,
  or other files in its place is refused, with the cause and the fix, and left as is.
- `uv` is installed into the launcher directory when it is missing.
- `clio` on PATH runs the installed release's own launcher with this installation's
  location, so any release finds its install.

**Pins** (deployments and CI): `--version <pypi version>` for a release,
`--ref <branch, tag or commit>` for source. The older spellings still work:
`CLIO_VERSION=<v>` is `--version <v>`, `CLIO_REF=<ref>` is `--source --ref <ref>`.
For this release, `CLIO_VERSION=0.9.7.8 bash install/install.sh` selects the stable
0.9.7 frontend and backend.
`GACT_REF` and `GACT_VERSION` no longer select a frontend: the TUI is frozen.
`CLIO_INSTALLER_REF` selects a different launcher-script ref.

If a repository is private and an HTTPS clone returns 404, use SSH:
`CLIO_GIT_PROTOCOL=ssh bash install/install.sh --source`.

## Using `clio`

`clio` with no arguments ensures the server is up, then opens Web.
Use the lifecycle subcommands to manage a headless service:

| Command | What it does |
|---|---|
| `clio` | ensure the server is up, then open Web |
| `clio start` | start the headless service (the API only; `clio` serves Web) |
| `clio stop` | stop the server (kills the whole process tree), then the local services it started, such as model servers (`clio-agent services stop`; installations are kept) |
| `clio restart` | stop, then start — clears stale/zombie launches |
| `clio status` / `clio ps` | PID, port, listen address, health |
| `clio logs [N]` | follow service logs (starting with the last N lines, default 40) |
| `clio doctor` | check prerequisites, install layout, Web and Code |
| `clio sandbox status` | show the OS write-fence (sandbox) status row |
| `clio sandbox setup` | provision the OS write fence (one UAC prompt on Windows; idempotent) |
| `clio report` | print a diagnostics bundle to paste into a GitHub issue |
| `clio completion <shell>` | print shell completion |
| `clio uninstall [...]` | run the uninstaller |
| `clio help` | full help text |

The server runs detached. Its output lands in
`<agent state>/clio-server.<host>.log` (`CLIO_LOG` overrides it), which
`clio status` prints. `clio report`
includes diagnostics for filing an issue.

### Remote access

The server listens on 127.0.0.1. To use CLIO from another machine, forward its
port over SSH and open Web through the tunnel:

```sh
ssh -N -L 17800:127.0.0.1:17800 you@clio-host   # then open http://127.0.0.1:17800/
```

The tunnel arrives on loopback as your own account, so nothing else is needed.
To serve a network address instead, set a bearer token as well:

```sh
CLIO_GACT_HOST=192.168.1.20 CLIO_GACT_BEARER_TOKEN="$(openssl rand -hex 24)" clio start
```

Every request then needs `Authorization: Bearer <token>`, including the Web
page itself, so a plain browser on another machine cannot open it; use the
tunnel for Web. Without a token the server refuses to start on a non-loopback
address. A server started some other way still refuses the Code API and its
terminal to network peers, with `remote_code_requires_token`.

From another machine, send the token with every request. The `clio-agent code`
commands read it from `CLIO_GACT_BEARER_TOKEN`:

```console
$ curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOKEN" http://192.168.1.20:17800/v1/code/sessions
200
$ curl -s http://192.168.1.20:17800/v1/code/sessions                 # no token: HTTP 401
{"error":{"error":"authentication_required","message":"A valid bearer token is required for remote access.", ...}}
$ clio-agent code schedule list --url http://192.168.1.20:17800      # CLIO_GACT_BEARER_TOKEN unset: exit 2
{"error": "authentication_required", "message": "The CLIO server at http://192.168.1.20:17800 needs its bearer token. Set CLIO_GACT_BEARER_TOKEN to the token that server was started with."}
$ curl -s http://192.168.1.20:8973/v1/code/sessions                  # a server with no token: HTTP 403
{"error":{"error":"remote_code_requires_token","message":"Code is not served beyond this computer without a bearer token. Reach CLIO through an SSH tunnel to 127.0.0.1, or set CLIO_GACT_BEARER_TOKEN.", ...}}
```

### OS write fence (sandbox)

CLIO can confine every process the agent spawns so it writes only inside
its workspace territory (the OS-level enforcement behind the advisory
file-policy). The fence is `@anthropic-ai/sandbox-runtime` (`srt`, an npm
package — `npm install -g @anthropic-ai/sandbox-runtime`, needs Node.js
>= 20.11). Check the status any time:

```sh
clio sandbox status      # mechanism + typed reason + next action
```

On **Linux / macOS** the fence activates automatically per process (no
setup) once `srt` is installed — Linux uses bubblewrap, macOS Seatbelt.
When `srt` is absent the fence falls back to the advisory floor (honestly
labeled; the row's `next_action` says what to install).

On **Windows** the fence is a one-time, self-elevating, idempotent setup:

```powershell
clio sandbox setup       # ONE UAC prompt — provisions the srt-sandbox principal + WFP filters
```

`setup` triggers a single UAC elevation and provisions the fence; every
per-session use afterward is unprivileged. Re-running `clio sandbox setup`
detects the already-provisioned state and no-ops with **no prompt**, so
it is safe to run twice. If `srt` (or Node.js) is missing, `setup` prints
a typed, guided pointer instead of an error — install it, then re-run.
`clio sandbox` is available on every install channel (the `clio-agent`
console entry point and the desktop `clio` launcher).

### Coding engine (fx)

The Code surface drives the `fx` coding engine over ACP. fx is the only engine
CLIO runs, and CLIO provisions it: you never install fx or sign in to it. CLIO
pins the fx 0.0.18 release: the SHA256 of each published archive and of the
`fx` binary inside it. The installer fetches and verifies it into CLIO's cache
directory, and a rerun keeps a verified binary (`--if-missing`). To repair it
by hand:

```sh
uv run python -m clio_agent.gact.acp          # into CLIO's cache directory
uv run python -m clio_agent.gact.acp --cache-root DIR
```

The command downloads the archive for this platform, checks both digests,
and prints the installed path. A failed download or digest check leaves no
file behind and exits with a typed reason (`fx_download_failed`,
`fx_checksum_mismatch`, `fx_archive_invalid`). Before each launch CLIO checks
the cached binary against its pin again; a changed binary is refused with
`packaged_checksum_mismatch`.

CLIO picks the binary in this order: `CLIO_FX_BIN` (an explicit path, never
checked against the pin), the copy in the Desktop runtime's `bin/`, the
verified cache, then `fx` on `PATH`. The Desktop runtime build
(`install/build-gact-runtime.sh`) installs the pinned fx with the command
above and copies it into `bin/`, so Code on Linux and macOS Desktop needs no
separate fx setup. That copy is not re-hashed at launch: macOS signing
rewrites it, and the app's signature and package checksum cover it, as they
cover the bundled `uv` and `git`.

`clio doctor` ends with Code's rows. Each one is `ready`, `degraded` or
`unavailable`, and anything not ready names its fix:

```text
  ready         code_git                 git on PATH (/usr/bin/git).
  ready         code_fx                  fx 0.0.18 from CLIO's cache (~/.cache/clio-agent/fx/0.0.18/linux-x86_64/fx); it signs in through CLIO's model proxy.
  ready         code_sandbox             Code runs sandboxed (codex fence, fx under landlock); Landlock ABI 7 lets fx reach its model.
  ready         code_model_proxy         fx routes to codex/gpt-6.2-sol through the proxy (openai-responses at https://chatgpt.com/backend-api/codex; a remote host, not contacted).
```

`code_git` reports the git Code threads run: a real git on PATH, else the git
bundled with CLIO Desktop or a release install, or `CLIO_GIT`. Without one it
says what to install. `code_fx` reports the binary, its source and version, or a digest that no longer
matches the pin. `code_sandbox` reports whether the fence can admit the model
proxy's loopback port, which fx needs to reach its model. `code_model_proxy`
reports whether the default model for new sessions (Settings > Session
defaults, which a Code thread uses unless it picks its own model) has an HTTP
route for fx, and whether a local model server answers. `clio doctor` exits
non-zero when `code_git`, `code_fx` or `code_model_proxy` is not ready.

fx publishes builds for Linux (x86_64, arm64) and macOS (x86_64, arm64)
only. On Windows the download is refused with
`fx_release_unavailable_for_platform`. Run the engine inside WSL2 instead
(code session transport `{"mode": "wsl2"}`, with WSL's mirrored networking
so fx reaches CLIO's loopback model proxy), or on a Linux host over SSH
(`{"mode": "ssh", "ssh_host": "..."}`, with `fx` on that host's `PATH`). The
SSH transport forwards the proxy port back to the remote loopback and sends
the proxy token on stdin, so it never appears on a command line.

On Windows, `GET /v1/code/engines` reports fx with `route: "wsl2"` and probes
the distro (`CLIO_ACP_WSL_DISTRO`, else the default one). Each problem comes with
a typed reason and the command that fixes it:

| Reason | Fix |
| --- | --- |
| `wsl_unavailable` | `wsl --install` |
| `wsl_distro_missing` | `wsl --install -d Ubuntu-24.04` |
| `wsl_networking_not_mirrored` | set `networkingMode=mirrored` under `[wsl2]` in `%UserProfile%\.wslconfig`, then `wsl --shutdown` |
| `fx_missing_in_wsl` / `packaged_checksum_mismatch` | `python -m clio_agent.gact.acp --wsl <distro>` |
| `wsl_probe_failed` | `wsl --shutdown` |

The `--wsl` command downloads the pinned fx on Windows, verifies it and stores
it in the distro's `~/.cache/clio-agent/fx/`. fx works on the Windows folder
through `/mnt/<drive>`, while its own session home lives on the distro's
filesystem (`~/.local/state/clio-agent/instances/`), because drvfs refuses the
directory renames fx's session store makes. CLIO's bridge MCP server runs on
Windows through WSL interop. The WSL worker is not OS-fenced yet; Windows
approvals still gate its edits and commands.

### Shell completion

```sh
# bash
clio completion bash >> ~/.bashrc

# zsh
clio completion zsh > "${fpath[1]}/_clio"

# PowerShell
clio completion powershell >> $PROFILE
```

## Uninstall

```sh
# Linux / macOS
clio uninstall            # or: <install prefix>/uninstall.sh (see below)
clio uninstall --purge    # also removes the Agent config folder (settings + credentials)
clio uninstall --purge-caches   # also removes the Agent cache folder
bash uninstall.sh --desktop     # macOS: also removes CLIO Desktop.app

# Windows (PowerShell)
clio uninstall
clio uninstall -Purge
```

Uninstall stops the server, removes the launcher and the tools the installer
added (the `clio-kit` uv tool, and `uv`/`uvx` when the installer installed them
rather than finding yours; on Linux and macOS), and deletes the
application payloads in the install prefix
(`~/Library/Application Support/clio-agent/data/app` on macOS,
`~/.local/share/clio-agent/app` on Linux, `%LOCALAPPDATA%\clio-agent\data\app` on
Windows; pre-0.9.5 installs used `~/.local/share/clio` / `%LOCALAPPDATA%\clio`).
Agent config is kept unless you pass `--purge` / `-Purge`, and caches
(`~/Library/Caches/clio-agent` on macOS) unless you pass `--purge-caches`. Honors
the same `CLIO_PREFIX` / `CLIO_BIN_DIR` overrides as the installer.

Uninstall also removes the fx CLIO downloaded. Code threads are conversations,
so their worktrees and fx homes under CLIO's state directory go only with
`--purge-data`; a plain uninstall and reinstall leaves every thread working.
Uninstall never forces a worktree out: one with uncommitted changes is kept and named, for you to review and
remove with `git worktree remove`. Your repositories and branches are left
alone, including the `clio/code-*` branches, and a Code branch with commits on
no other branch is reported so its work is not forgotten. A source install that
used your checkout in place keeps that checkout and its `.venv`; only the link
to it is removed.

## What `clio` does on launch

1. Probes `:17800/v1/health` (or `gact.port`). If CLIO isn't running, starts it
   detached on 127.0.0.1 (or `CLIO_GACT_HOST`), logs to
   `<agent state>/clio-server.<host>.log` and records its PID beside it.
   A server started headless (`clio start`) is restarted to serve Web.
2. Opens Web at the server's address.

## First run: choose a model

A fresh install has no model set, and `clio doctor` says so on its
`code_model_proxy` row. In Web, open Settings (`Ctrl+,`) > Session defaults and
choose a model. Models from logins on this computer, such as Claude Code or
`codex login`, are listed ready; add an API key or a local server in Settings >
Providers. New conversations and new Code threads start on that model, and each
can switch model from its own picker. `clio doctor` then shows Code's rows
ready.

To start coding, choose Code at the top of the sidebar, then New code thread.
Enter the folder of a git repository on the computer running CLIO, start the
thread and ask for a change. The agent works on a branch of its own: approve
its commands, review the diff, then commit and land it from the Git changes
panel (Show diff on a narrow screen).

### Code without the UI

The same Code threads run from a script, a cron job or another machine. Each
example below ran against a scratch repository whose `add` returned `a - b`,
with the model `copilot/claude-sonnet-5.5`. The commands talk to the local
server; add `--url http://host:port` and set `CLIO_GACT_BEARER_TOKEN` for a
server elsewhere (see [Remote access](#remote-access)).

`clio-agent code run` starts a thread on a fresh branch, waits, and prints the
result (JSON by default). Nothing is landed. The default approval, `auto-edits`,
lets the engine edit files but refuses shell commands, since no person is there
to approve them:

```console
$ clio-agent code run --repo ~/src/calc --model copilot/claude-sonnet-5.5 \
    --prompt "The test in test_calc.py fails. Fix calc.py and run the test." --output-format text
run started on thread sess_a7a3051d484d
outcome: failed (exit 3)
  cause: permission_refused: 1 action(s) needed a person's approval and were refused
thread: sess_a7a3051d484d on branch clio/code-0f2a7cbf/work
changes: 1 file(s), +1 -1
usage: 46638 tokens, $0.0000
...
I fixed `calc.py`, but I couldn't run the test. The shell command was denied, so the fix is unverified.
```

`--approval bypass` lets it run commands. `--no-wait` prints the thread and
returns at once; read the run back from `GET /v1/code/runs/<thread>`:

```console
$ clio-agent code run --repo ~/src/calc --model copilot/claude-sonnet-5.5 --approval bypass --no-wait \
    --prompt "The test in test_calc.py fails. Fix calc.py and run the test with python -m pytest -q."
run started on thread sess_711c282777c6
{"session_id": "sess_711c282777c6", "state": "running"}
$ curl -s http://127.0.0.1:17800/v1/code/runs/sess_711c282777c6
{"session_id":"sess_711c282777c6","state":"finished","origin":"headless","schedule_id":"",
 "result":{"schema":"clio.code.run","version":1,"outcome":"succeeded","exit_code":0, ...}}
```

The exit code says how the run ended: 0 succeeded, 1 failed, 2 did not start,
3 approval refused, 4 budget reached, 130 cancelled (`--help` lists them).

`clio-agent code schedule` makes Code jobs. Each fire starts the same run on a
new thread:

```console
$ clio-agent code schedule create --repo ~/src/calc --model copilot/claude-sonnet-5.5 \
    --run-at 2026-12-03T03:56:34Z --prompt "Run python -m pytest -q and report the result. Change nothing." \
    --output-format text
sched_46c0f35d74dc  at 2026-12-03T03:56:34+00:00  enabled  next 2026-12-03T03:56:34+00:00
  repo /home/you/src/calc: Run python -m pytest -q and report the result. Change nothing.
$ curl -s http://127.0.0.1:17800/v1/code/runs/sess_48ece6065646     # the thread it fired
{"session_id":"sess_48ece6065646","state":"finished","origin":"schedule",
 "schedule_id":"sched_46c0f35d74dc", ... "outcome":"succeeded","exit_code":0, ...}
$ clio-agent code schedule list --output-format text
sched_39d2310cae3b  0 9 * * 1-5  enabled  next 2026-12-03T15:00:00+00:00
  repo /home/you/src/calc: Run the tests and fix any failure.
$ clio-agent code schedule delete sched_39d2310cae3b --output-format text
deleted sched_39d2310cae3b
```

The REST API underneath takes the same fields. `POST /v1/code/runs` waits and
returns the result document; with `"wait": false` it answers 202 at once, and
`POST /v1/code/runs/<thread>/cancel` stops it:

```console
$ curl -s -X POST http://127.0.0.1:17800/v1/code/runs -H 'Content-Type: application/json' -d '{
    "repo_path": "/home/you/src/calc", "approval_mode": "bypass",
    "model": {"provider_id": "copilot", "model_id": "claude-sonnet-5.5"},
    "prompt": "Add a subtract(a, b) function to calc.py with a test in test_calc.py, then run python -m pytest -q."}'
{"schema":"clio.code.run","version":1,"outcome":"succeeded","exit_code":0,"stop_reason":"end_turn",
 "files":[{"path":"calc.py","status":"M","insertions":4,"deletions":0},
          {"path":"test_calc.py","status":"M","insertions":5,"deletions":1}],
 "thread":{"session_id":"sess_eb8a26d2d13c","branch":"clio/code-89d1f9c3/work","base_branch":"main", ...},
 "usage":{"tokens":60456,"by_model":{"copilot/claude-sonnet-5.5":{...}}, ...}, ...}
$ curl -s -X POST http://127.0.0.1:17800/v1/code/runs -H 'Content-Type: application/json' -d '{
    "repo_path": "/home/you/src/calc", "approval_mode": "bypass", "wait": false,
    "model": {"provider_id": "copilot", "model_id": "claude-sonnet-5.5"},
    "prompt": "Write a long docstring for every function in calc.py, then add ten more tests and run them one at a time."}'
{"session_id":"sess_b57330b2a402","state":"running"}                       # HTTP 202
$ curl -s -X POST http://127.0.0.1:17800/v1/code/runs/sess_b57330b2a402/cancel
{"cancelled":true}
$ curl -s -X POST http://127.0.0.1:17800/v1/code/runs/sess_b57330b2a402/cancel
{"error":{"error":"run_not_running","message":"This run is not running", ...}}   # HTTP 409
```

`POST /v1/code/schedules` takes a `cron` with a `timezone`, or a `run_at`, plus
the run fields; `GET /v1/code/schedules` lists the Code jobs:

```console
$ curl -s -X POST http://127.0.0.1:17800/v1/code/schedules -H 'Content-Type: application/json' -d '{
    "cron": "0 9 * * 1-5", "timezone": "America/Chicago", "repo_path": "/home/you/src/calc",
    "model": {"provider_id": "copilot", "model_id": "claude-sonnet-5.5"},
    "prompt": "Run the tests and fix any failure."}'
{"id":"sched_39d2310cae3b","cron":"0 9 * * 1-5","timezone":"America/Chicago","recurring":true,
 "next_fire_at":"2026-12-03T15:00:00+00:00","code":{"repo_path":"/home/you/src/calc", ...}, ...}
```

For a conversation instead of one run, drive a thread. Create it, send turns
(`"wait": false` returns 202 at once), steer a running turn, cancel one, then
review, commit and land its branch:

```console
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions -H 'Content-Type: application/json' -d '{
    "repo_path": "/home/you/src/calc", "title": "Fix add", "approval_mode": "bypass",
    "model": {"provider_id": "copilot", "model_id": "claude-sonnet-5.5"}}'
{"id":"sess_887b8e147bd4","title":"Fix add","status":"idle", ...}
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_887b8e147bd4/turns \
    -H 'Content-Type: application/json' -d '{"prompt": "Fix the failing test in test_calc.py, then run python -m pytest -q."}' &
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_887b8e147bd4/steer \
    -H 'Content-Type: application/json' -d '{"text": "Also add a one-line docstring to add()."}'
{"accepted":true,"delivery":"steer","detail":""}
# the turn then returns:
{"session_id":"sess_887b8e147bd4","stop_reason":"end_turn","steered":true,
 "text":"... I fixed add() in calc.py and added the one-line docstring. ... It gave 1 passed, exit code 0. ...", ...}
$ curl -s http://127.0.0.1:17800/v1/code/sessions/sess_887b8e147bd4/git/diff
{"diff_text":"diff --git a/calc.py b/calc.py\n...\n-    return a - b\n+    \"\"\"Return the sum of a and b.\"\"\"\n+    return a + b\n",
 "files":[{"path":"calc.py","status":"M","insertions":2,"deletions":1, ...}], ...}
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_887b8e147bd4/git/commit \
    -H 'Content-Type: application/json' -d '{"message": "Fix add and document it"}'
{"commit_sha":"1d14fa9a6067dc4516cca53df3982a3c6cd41a5a","branch":"clio/code-053de65d/work",
 "message":"Fix add and document it","files_changed":["calc.py"], ...}
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_887b8e147bd4/git/land \
    -H 'Content-Type: application/json' -d '{"strategy": "squash"}'
{"branch":"clio/code-053de65d/work","base_branch":"main","outcome":"squashed","landed":true,
 "base_before":"8bda363...","base_after":"3079a5e...","conflicts":[], ...}
$ git -C ~/src/calc log --oneline -1
3079a5e Fix add and document it
```

`POST /v1/code/sessions/<thread>/cancel` stops the running turn, which then
ends with `stop_reason` `cancelled`:

```console
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_fdc4e96f816d/turns \
    -H 'Content-Type: application/json' -d '{"prompt": "Write ten new functions in calc.py, each with a test, running pytest after each one.", "wait": false}'
{"accepted":true,"session_id":"sess_fdc4e96f816d"}                         # HTTP 202
$ curl -s -X POST http://127.0.0.1:17800/v1/code/sessions/sess_fdc4e96f816d/cancel
{"session_id":"sess_fdc4e96f816d","cancelled":true}
```
