# Desktop control in CLIO: implementation plan

This plan lets CLIO's agent operate desktop applications on the machine it runs on. Two existing drivers do the work, each behind its own connector: Hybrid Computer Use (HCU), from Jaime's fork with releases for Linux, macOS and Windows, and Cua Driver (CUA). A third plugin, `desktop-control`, carries the method: it decides which driver fits a request, installs it with the person's approval, asks the person to keep their hands off when the driver needs the desktop to itself, and keeps a raw path open for the cases the drivers' tools do not cover.

> **Amended on 16 December 2026: one driver.** Hybrid Computer Use is removed from CLIO. It was carried for being faster and cheaper than Cua Driver; side by side on the same tasks and model it was neither (ledger, "The two drivers side by side", DA12), it has no background mode, and it is a fork this project would have to build, sign and maintain. Cua Driver is the only desktop driver, with raw control below it. What that changes in this plan:
>
> - **Withdrawn:** workstream 1 whole (FR1 to FR9, the fork's releases and installers) with DQ1 to DQ6; the `hcu` connector entry (DC1) and its logo; the `hcu` plugin (DP1); DQ15, DQ17 and DQ19, which test `hcu`'s input; DL1, DL2, DL6 and DL7. Contract rules that exist for the fork (no change to an upstream file, an unsigned Windows build) have nothing left to govern.
> - **Read with `cua`:** DQ14 (the agent starts with `cua` and asks nothing about who is at the machine), DL4 (the installer's pages through `cua`, the foreground agreed), DL10 (`cua` on Wayland). The question the plan had the agent ask, who keeps working, is replaced by one rule: ask before the first step that takes the foreground.
> - **Withdrawn on 17 December, with the owner's agreement (ledger DA13):** HS4 (the provider view of a tool schema that opens with `oneOf`) and the system-policy half of HS5 (`blocked_by_system_policy`), with DQ10's schema half, DQ11's refusal rows and DL2. Both were written for Hybrid Computer Use: its two tools published such schemas and its Windows build was unsigned. All 63 tools of Cua Driver publish a plain object schema and its executables are signed.
> - **Unchanged:** the `cua` entry and plugin, `desktop-control` and its three skills, the host semantics HS1 to HS3, HS6 and HS7, the missing-program half of HS5 (`launcher_missing`, DC5), raw control and its rows.
>
> The text below is the plan as it was agreed on 15 December and is kept for the record; where it names two drivers, this amendment governs.

The plan has five workstreams. They are not ordered. The work is one goal that runs until every item under Done holds, and the human reviews the finished branches.

1. **The fork's releases.** A release workflow in `JaimeCernuda/Hybrid-Computer-Use` that publishes checksummed archives for Linux, macOS and Windows, with installers.
2. **The driver connectors.** An `hcu` entry and a `cua` entry in CLIO's connector catalog.
3. **The plugins and their skills.** `desktop-control`, `hcu` and `cua` in the marketplace.
4. **Host semantics in CLIO.** Seven general additions to clio-agent and gact-tui that any connector can use.
5. **Qualification.**

## Contract

This plan is the contract for the five workstreams. When code and this plan disagree, change the code. If the plan turns out wrong, choose the fix that best keeps its intent, update this document in the same change, and record the decision in the ledger.

| Document | Governs |
| --- | --- |
| This plan | The fork's releases and installers, the two connector entries, the three plugins and their skills, the host semantics |
| `docs/design/sdk/desktop-control-ledger.md` in clio-agent (new) | This plan's decisions and acceptance evidence |
| `docs/design/sdk/mcp-apps-surfaces-plan.md` | Connector entries, needs and following plugins (CN1 to CN12). This plan uses them and adds the fields in HS2 and HS3 |
| HCU `docs/MCP.md`, `docs/PLATFORMS.md` and `docs/CODE.md` at the fork's pinned commit | HCU's tools, runtime requirements, command line and SDK |
| CUA's skill pack `libs/cua-driver/rust/Skills/cua-driver/` and installers `libs/cua-driver/scripts/` at the pinned tag | CUA's tools, runtime, permissions and install |

**Base.**

- `JaimeCernuda/Hybrid-Computer-Use` `main` at `3dce91a`, identical to `microsoft/Hybrid-Computer-Use` `main` (last commit 2026-11-26). The fork has no tags.
- clio-agent `develop` at `8110abac3`. gact-tui `develop` at `d583776b4`. clio-agent-marketplace `develop` at `2c8c8c8`. All read on 2026-12-15, when the work started.
- `trycua/cua` at tag `cua-driver-rs-v0.76.3`, the newest stable driver tag with a published release on 2026-12-15 (see CUA under Current state).

The session writes the branch names and commits it works on in the ledger header before it starts.

The `hcu` entry and the install skill name a fork release, so they are qualified against the published release from workstream 1.

Decisions use the prefix `FR` for the fork's releases, `DC` for the connectors, `DP` for the plugins and `HS` for the host semantics. Qualification scenarios use `DQ`, and `DL` for the local phase.

**Phases.** The work is built and qualified by one session on a Windows 11 machine, with no WSL and no container. That is the Windows phase. The Linux team runs the Linux phase on their X11 and Wayland desktops, and a person with a Mac runs the macOS phase. The Qualification section says which rows belong to which phase.

## Rules

1. **Tools first, raw always open.** The drivers' tools are the default way to act. The agent can always go below them, to a driver's command line or SDK and then to the operating system's accessibility API, for a step the tools cannot express.
2. **The drivers' tools are the tools.** CLIO puts no vocabulary of its own on top of them. A connector offers the driver's MCP tools as the driver names them.
3. **No driver name in CLIO's code.** No HCU or CUA name, tool name or path appears in Python or TypeScript in clio-agent or gact-tui. CLIO knows a connector entry, a plugin and the general fields in workstream 4.
4. **CLIO drives the desktop of the machine it runs on.** A desktop on another machine is driven by a CLIO running there.
5. **The fork changes no upstream file.** It adds files only, so taking upstream's later commits stays a fast-forward.
6. **Windows binaries ship unsigned.** Nothing in this plan obtains or uses a Windows code-signing certificate.
7. **The person approves what touches their machine.** Installing a driver, running a server outside the sandbox and giving the desktop to the agent are each the person's choice, asked through CLIO's existing cards and questions.

## Current state

Read at the base.

**Upstream HCU.**

- One MCP server, `computer-use mcp` over stdio, with two tools, `AX` and `GUI`. Other commands: `call`, `doctor`, `version`, and a daemon with shorthand commands described in `docs/CODE.md`. A Python SDK is in `sdk/python`, kept outside the binary.
- Releases: `v1.0.0` (2026-10-30) has only the source archives. `v1.0.1` (2026-11-16) has one binary, `computer-use-1.0.1-linux-amd64.tar.gz`, with SHA-256 sums in its notes. There is no Windows or macOS binary anywhere.
- `main` holds fixes made after `v1.0.1`, listed under Unreleased in `CHANGELOG.md`, most of them for Windows. The `VERSION` file still reads `1.0.1`, and every build stamps that file into the binary.
- The only workflow is `ci.yml`. Its `macos-native` job runs `make build-macos` on `macos-15`. Its `windows-native` job runs the provider tests, `computer-use/native/windows/build.ps1`, `scripts/smoke-mcp.py` and `scripts/smoke-sdk.py` on `windows-2022` with .NET 8.
- Linux build: one static binary (`make build-local`, `CGO_ENABLED=0`, amd64).
- macOS build (`computer-use/native/macos/build.sh`): the `computer-use` binary with `ComputerUseProvider.app` beside it, for the architecture in `GOARCH` (arm64 or amd64), targeting macOS 14. It signs with the identity in `COMPUTER_USE_CODESIGN_IDENTITY`, ad hoc when unset, and passes neither the hardened runtime nor a timestamp to `codesign`. The bundle identifier is `org.computer-use.provider.v2`. Accessibility and Screen Recording are granted to the provider bundle.
- Windows build (`build.ps1`, PowerShell 7, Go, .NET 8 SDK, Python 3, LLVM): `computer-use.exe`, `computer-use-windows-provider.exe` (self-contained), `computer-use-input-ack.dll` and a `licenses` folder, for `win-x64` or `win-arm64`.
- Linux runtime: an X11 session, Python 3 with PyGObject and the AT-SPI, GTK and GdkPixbuf typelibs, `xdotool`, `wmctrl`, `x11-utils` and `libxres1`. When `DISPLAY`, `XDG_RUNTIME_DIR` or `DBUS_SESSION_BUS_ADDRESS` is missing, the server finds the same user's session from `/run/user/<uid>`.
- HCU sends real input to the signed-in desktop. Its README says it targets a desktop the agent has to itself.
- Both tools have `oneOf` at the top of their input schema (`computer-use/testdata/contract/public_contract.json`). Upstream ships a wrapper script that flattens the schemas it shows Claude Code, while the server still validates the original.
- Its usage guidance is in `instructions/` (`base.md`, `hybrid.md` and three variants).
- Licence: MIT, with files adapted from OSWorld-V2 under Apache 2.0, listed in `THIRD_PARTY_NOTICES.md` and `licenses/`.

**CUA.**

- `cua-driver mcp` over stdio. A bare MCP process owns its runtime on Windows and Linux and uses the signed service identity on macOS.
- It acts in the background of a shared desktop where the application allows it, and reports when an action needs the foreground.
- A driver tag is installable only when its GitHub release is published, since the installers download from `releases/download/<tag>/`. `cua-driver-rs-v0.75.4` and `v0.76.4` are tags with no published release: their `SHA256SUMS` returns 404. GitHub marks every driver release as a prerelease, so the installer tells stable from nightly by the tag's form (`x.y.z`), not by that flag.
- Installers `install.sh` and `install.ps1` install for the user. On Windows the logon task below is registered at the highest run level, so the installer raises one UAC prompt unless `-NoAutoStart` is passed, and so does the uninstaller. They pin a release with `CUA_DRIVER_RS_VERSION` (or `-Release`), check every archive against the release's `SHA256SUMS`, and on Windows require a valid Cua AI, Inc. Authenticode signature on the executables. By default they also connect Claude Code, Codex and Cursor to the driver, which `--no-connect` and `-NoConnect` turn off; add the driver's folder to the shell profile or the user `PATH`, which `--no-modify-path` and `-NoPathUpdate` turn off; and run a self-test, which `--no-test` and `-NoTest` turn off. The driver records pseudonymous installation and usage metadata unless `CUA_DRIVER_RS_TELEMETRY_ENABLED=0` is in its environment or `cua-driver telemetry disable` was run. `install.sh` uses `_install-rust.sh` and `_install-common.sh` from its own folder when they are there, and fetches them from `cua.ai` otherwise.
- Installed paths: `~/.local/bin/cua-driver` on Linux and macOS, `%LOCALAPPDATA%\Programs\Cua\cua-driver\bin\cua-driver.exe` on Windows. On macOS the installer puts `CuaDriver.app` (`com.trycua.driver`) in `/Applications`, and the person grants Accessibility and Screen Recording to it.
- On Windows the installer registers a logon Scheduled Task that runs `cua-driver serve`, unless `-NoAutoStart` is passed. One-shot command line calls go through that service.
- Linux: X11 or XWayland with AT-SPI 2. Native Wayland depends on the compositor, and is off unless `CUA_DRIVER_RS_ENABLE_WAYLAND=1` is in the driver's own environment.
- Its skill pack is `SKILL.md` with `WORKFLOW.md`, `RUNTIME.md`, `VISUAL.md`, `BROWSER.md`, `RECORDING.md`, `EMBEDDING.md` and one guide per operating system. Licence: MIT.

**clio-agent.**

- A connector entry is a YAML record in `catalogs/connectors/` with `server` (`command`, `args`, `env`), `needs`, `requires` (words), `outside_sandbox` (words), `tools`, `hide_tools`, `group`, `logo` and `plugin`. A `${need.<key>}` placeholder is filled in `command`, `args` and `env` (`connectors/materialize.py`).
- `outside_sandbox` on an entry makes the permission gate ask the person once, the first time an agent calls one of the connector's tools. The answer is kept for that connector and that server declaration, so a changed command is asked again.
- The agent offers a connector or plugin with `offer_plugin(reason, plugin, ..., needs, required)`. The card shows the reason, and the person chooses Add or Not now. The call takes no values for needs. `set_connector_value` sets agent-settable needs of a connector that is already enabled.
- The agent asks the person with `ask_user`. It runs a command outside the sandbox with `shell_bash`, `outside_sandbox: true` and an `access_reason`. The gate always asks the person and shows the exact command.
- The Infrastructure probe (`gact/infrastructure/probe.py`) fills `TargetFacts` for the local machine and for SSH targets: operating system, architecture, accelerator, GPUs, container runtimes, `uv`. It records nothing about a desktop session.
- Nothing under `lm/` or `tools/` rewrites a tool input schema that has `oneOf` at its top level.
- The offer card sends back only the values the person changed (`conversationAnswer` in gact-tui), and a need's `default` is shown as a placeholder, never filled in.
- The list of plugins a conversation is told about is computed, not declared: enabled connectors, then the person's library plugins by name, then the other connectors, cut at `plugins.offer_listed` (20), with the person's own include and exclude overlay (`gact/plugin_offer.py`, `gact/offer_list.py`). A plugin past the cut is found with `offer_plugin(search=...)` or by category.
- A script run (a session created with `unattended: true`) runs under `bypass` and answers questions with a not-available reply. It does not ask the outside-sandbox question, so a connector's server stays in the sandbox unless a person allowed it earlier (`gact/connector_outside.py`). A required offer has no script-run case and waits.
- A start failure for a command that names no file reads as an `MCPSpawnError` sentence with an empty `code`. An executable the system refuses to run falls into the general `mcp_prepare_start_failed` reason (`tools/mcp_prepare.py`).
- The test suite was cut to its contract keep set on 2026-12-13 (`d9f22b06c`). No test remains for the connector catalog, offers, the outside-sandbox question or the Infrastructure probe.
- clio-agent signs and notarizes its macOS app with `scripts/macos_signing_keychain.sh` and `scripts/macos_release_notarize.sh`, from the secrets `APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD`, `APPLE_SIGNING_IDENTITY`, `APPLE_ID`, `APPLE_PASSWORD` and `APPLE_TEAM_ID`.

**The marketplace.** A plugin is `plugins/<name>/` with `plugin.json`, `skills/`, `tests/` and an `ai.iowarp.clio/` folder. `extensions.ai.iowarp.clio` holds `follows`, `connections` and `requires`. The `kicad` plugin has an `install-kicad` skill, where the agent finds or installs the application and points the connector at it with `set_connector_value`. Its `fork-skills.json` lists the skills copied from the fork at a pinned commit with their hashes, and a test checks the copies.

**Windows and unsigned binaries.** A binary fetched by a script and started as a child process raises no SmartScreen prompt. On a machine with Smart App Control or a managed App Control policy, an unsigned binary is refused before it starts, with no per-application override. CUA met this with its own unsigned builds and reports it as Windows error 4551.

## Design: the fork's releases

**FR1. The fork adds files only.** The additions are `.github/workflows/release.yml` and a `release/` folder with `install.sh`, `install.ps1`, `uninstall.sh`, `uninstall.ps1` and a `README.md`. No file that exists upstream is edited, `VERSION` and `CHANGELOG.md` included. Before a release the fork's `main` takes upstream's `main` by fast-forward.

**FR2. The version comes from the tag.** A release tag is `v<next upstream patch>-clio.<n>`. The first is `v1.0.2-clio.1`. The workflow writes the tag's version into `VERSION` in its own workspace before it builds, so the binaries and the macOS bundle report it and the committed file stays upstream's.

**FR3. Four archives.** The workflow runs on a tag push, on manual dispatch, and on a pull request that changes the workflow or `release/`. Only the tag push publishes: the other two build and test everything and publish nothing. The pull-request trigger is there because GitHub dispatches a workflow only once it is on the default branch.

| Archive | Built on | Holds |
| --- | --- | --- |
| `computer-use-<version>-linux-amd64.tar.gz` | `ubuntu-24.04` | `computer-use` |
| `computer-use-<version>-darwin-arm64.tar.gz` | `macos-15` | `computer-use`, `ComputerUseProvider.app` |
| `computer-use-<version>-darwin-amd64.tar.gz` | `macos-15`, `GOARCH=amd64` | The same, for Intel |
| `computer-use-<version>-windows-amd64.zip` | `windows-2022` | `computer-use.exe`, `computer-use-windows-provider.exe`, `computer-use-input-ack.dll` |

Every archive also holds `LICENSE`, `THIRD_PARTY_NOTICES.md`, the `licenses` folder, and `sdk/python`. The build steps are the ones `ci.yml` and the Makefile already run.

**FR4. macOS archives are signed and notarized.** The build runs with `COMPUTER_USE_CODESIGN_IDENTITY` set to the Developer ID identity. Since `build.sh` signs without the hardened runtime or a timestamp, the workflow signs the dylib, the provider executable, the bundle and the `computer-use` binary again with both. It then submits them to Apple's notary service and staples the ticket to the bundle. The bundle identifier stays `org.computer-use.provider.v2`, and every release is signed with the same identity, so the person's Accessibility and Screen Recording grants carry over an update. The keychain and notarization steps follow clio-agent's two scripts and use the same six secret names.

**FR5. The Windows archive is unsigned.** The release notes say so, and say what Windows does with it: it runs on most machines, and a machine with Smart App Control or an App Control policy refuses it.

**FR6. Checksums.** The release has a `SHA256SUMS` asset covering every archive and installer, and the same sums in its notes. The notes also name the upstream commit the release was built from.

**FR7. Each archive is tested as shipped.** On its own runner, the workflow unpacks the archive into an empty folder and runs `scripts/smoke-mcp.py` and `scripts/smoke-sdk.py` against the unpacked binary, then checks that `computer-use version` prints the tag's version. On macOS it also checks the stapled ticket and the Gatekeeper assessment of the bundle. A bare command-line binary cannot carry a stapled ticket, so for `computer-use` the workflow checks its signer, timestamp and hardened runtime and relies on the notary service accepting the submission that held it.

**FR8. Installers.** `install.sh` (Linux and macOS) and `install.ps1` (Windows) are release assets, stamped with their release's tag.

- They need no administrator rights and write nothing to `PATH` or a shell profile.
- They download the archive for this machine from their own release, check it against that release's `SHA256SUMS`, and stop on a mismatch.
- They unpack into a per-user folder for that version: `~/.local/share/computer-use/<version>/` on Linux, `~/Library/Application Support/computer-use/<version>/` on macOS, `%LOCALAPPDATA%\Programs\computer-use\<version>\` on Windows.
- They run `computer-use doctor` and print what it reports. A missing runtime requirement is reported and does not fail the install.
- Their last line is `computer-use=<absolute path>`.
- Running one again for an installed version changes nothing and prints the same last line.
- `uninstall.sh` and `uninstall.ps1` remove one version or all of them and nothing else.
- An installer that was not stamped by a release needs the tag passed to it. Each can take the archive and `SHA256SUMS` from a folder or another address in place of the release, which is how the workflow tests them and how DQ6 feeds a changed archive. The checksum is checked either way.
- `install.ps1` and `uninstall.ps1` run under Windows PowerShell 5.1 and PowerShell 7.

The workflow runs install, `version` and uninstall on each runner.

**FR9. A release without the signing secrets carries no macOS archive.** A draft's assets cannot be downloaded without signing in to GitHub, so an installer cannot use a draft. When the signing secrets are missing, a tag's run builds no macOS archive, attaches the Linux and Windows archives, the installers and `SHA256SUMS`, and publishes the release as a prerelease whose notes say macOS is not in it. It does not build macOS at all, because GitHub ends a whole run when no macOS runner picks a job up, and the release must not wait on a build it will not publish. Pull-request and manual runs still build and test the macOS archives signed ad hoc. `install.sh` on a Mac stops with that sentence. The first release with the secrets present is the next `clio.<n>`, with all four archives, and the install skill's pin moves to it.

## Design: the driver connectors

**DC1. The `hcu` entry.**

```yaml
- id: hcu
  name: Hybrid Computer Use
  group: Desktop control
  logo: hcu.svg
  description: For a desktop the agent has to itself while you step away. Operates desktop apps with real mouse and keyboard input, through their accessibility tree and the screen
  desktop: [x11, windows, macos]
  requires: A signed-in desktop session and the Hybrid Computer Use driver. CLIO's agent can install the driver for you.
  outside_sandbox: It reads other applications' windows and sends real mouse and keyboard input to your desktop.
  server:
    command: ${need.driver}
    args: [mcp]
  needs:
    - key: driver
      kind: value
      label: Where the driver is
      required: true
      agent_settable: true
      help: The full path to computer-use (computer-use.exe on Windows). CLIO's agent fills this in when it installs the driver.
  plugin: hcu
```

**DC2. The `cua` entry.**

```yaml
- id: cua
  name: Cua Driver
  group: Desktop control
  logo: cua.svg
  description: For while you keep working on this computer. Operates desktop apps in the background, through their accessibility tree and the screen
  desktop: [x11, wayland, windows, macos]
  requires: A signed-in desktop session and Cua Driver. CLIO's agent can install it for you.
  outside_sandbox: It reads other applications' windows and sends them mouse and keyboard input.
  server:
    command: ${need.driver}
    args: [mcp]
    env:
      CUA_DRIVER_RS_TELEMETRY_ENABLED: "0"
      CUA_DRIVER_RS_ENABLE_WAYLAND: "1"
  needs:
    - key: driver
      kind: value
      label: Where the driver is
      required: true
      agent_settable: true
      help: The full path to cua-driver (cua-driver.exe on Windows). CLIO's agent fills this in when it installs the driver.
  plugin: cua
```

**DC3. Every tool is offered.** Neither entry sets `tools` or `hide_tools`. Each tool call passes CLIO's permission gate like any connector tool.

**DC4. Logos.** Each entry uses the project's own mark. The ledger records the source and terms. A project with no mark gets a monogram.

**DC5. What a person sees without the driver.** Enabling either connector by hand shows the required row "Where the driver is" with its help line, and the `requires` line. A path that names no file gives a start failure that names the path, followed by the entry's `requires` line, which is where the words about asking CLIO's agent come from (rule 3 keeps them out of CLIO's code). It is never a stack trace or an exception's name.

## Design: the plugins and their skills

All three live in clio-agent-marketplace under `plugins/`.

**DP1. `hcu`.** `follows: hcu`, `requires: [desktop-control]`. Its skill is HCU's own guidance: `instructions/base.md` and `instructions/hybrid.md`, copied unchanged from the fork at the released commit, under a short `SKILL.md` that says when they apply. A manifest (`pinned-skills.json`) lists the copies with their hashes and a test checks them, the way `fork-skills.json` does for KiCad. The plugins that hold copies carry no `.lint-l3` marker, since the strict literal rules would object to lines of the copies and a copy is not edited.

**DP2. `cua`.** `follows: cua`, `requires: [desktop-control]`. Its skill is CUA's skill pack copied unchanged from the pinned tag, with the same manifest and test.

**DP3. `desktop-control`.** No connector and no server. Its description, keywords and category (`Desktop control`) say in plain words that it lets CLIO operate desktop applications, so the agent reaches it from a plain request, from the list it is told about or by search. CLIO has no declared list of default offers and this plan adds none. It holds three skills.

**DP4. Skill `drive-the-desktop`.** It carries the decisions. The agent may depart from a default when the request calls for it, and says why.

- **Most precise route first.** A connector, an API, a command line or the file itself comes before the desktop. The desktop is for a step none of them reaches. A request that names an application ("in Excel, put these values...") is still served by the file when the result is a file: the agent writes it, reads it back and says it did not use the window.
- **Read the machine.** The agent learns the desktop session's kind from the offer result (HS2) and checks whether a driver is installed and at the pinned version.
- **Choose the driver.**

| Situation | Driver |
| --- | --- |
| The person keeps using the machine while the agent works | `cua` |
| The person steps away, or nobody is at the desktop (a script run, a VM, a remote desktop session) | `hcu`, where the session is X11, Windows or macOS |
| A Wayland session | `cua` |
| The step needs foreground input (a canvas, a 3D view, an application that polls focus) | Either, with the desktop given to the agent first |
| The operating system refused to start `hcu` (HS5) | `cua` |

- **Giving the desktop to the agent.** Before the first call that sends input through `hcu`, or foreground input through `cua`, the person has agreed to keep their hands off for this task. When the driver's connector is being added now, the offer's reason asks it. When the connector is already there, the agent asks with `ask_user`. When `ask_user` answers that nobody is available, the desktop is the agent's.
- **The person came back.** A rejected stale target, an unexpected focus change or a window that moved under the agent means the person may be using the machine. The agent stops sending input, reads the screen again and asks before it goes on.
- **Handing the desktop back.** When the task ends, the agent says so.
- **Verify, then claim.** A step is done when the driver confirms it or a fresh read shows it. The agent captures the target window to prove a result a person would judge by eye, and never the whole desktop. `hcu`'s screenshot is the whole desktop by the driver's design, so with it the agent works through the accessibility tree and takes a screenshot only where the tree does not reach. What is on the person's screen does not decide which driver is used.
- **What stays with the person.** UAC and other secure-desktop prompts, passwords and one-time codes.

**DP5. Skill `install-desktop-driver`.** It follows `install-kicad`'s method: look first, then install per user with the person's approval, then point the connector at the result.

- **Look first.** `computer-use version` or `cua-driver --version` at the installer's paths. A driver at the pinned version is used as it is.
- **HCU.** One command per system: fetch the fork release's installer, check it against the release's `SHA256SUMS`, run it. The skill names the release tag. The driver's path is the installer's last line.
- **HCU on Linux.** `computer-use doctor` lists what the runtime lacks. The skill gives the package command from `docs/MCP.md`, run through the system's own authentication dialog as `install-kicad` does.
- **HCU on macOS.** The person grants Accessibility and Screen Recording to the provider bundle once. The skill says where, and checks with `doctor`.
- **CUA.** Its own installer from the pinned tag, with `install.sh`, `_install-rust.sh` and `_install-common.sh` (or `install.ps1` and `_install-common.psm1`) fetched into one folder so nothing comes from an unpinned address. Each fetched file is checked against a hash the skill carries before anything runs. The release is pinned with `CUA_DRIVER_RS_VERSION` or `-Release`, the other agents are left alone with `--no-connect` or `-NoConnect`, the shell profile and `PATH` with `--no-modify-path` or `-NoPathUpdate`, the self-test is skipped with `--no-test` or `-NoTest`, and telemetry is turned off. The approval text tells the person that on Windows it registers a logon task that keeps the driver's service running, that Windows asks for approval once to register it, and that `-NoAutoStart` leaves both out.
- **CUA on macOS.** The person grants both permissions to `CuaDriver.app`. `cua-driver permissions grant` opens the guide.
- **Every install command** runs through `shell_bash` with `outside_sandbox: true` and an `access_reason` that says what is installed, from where and into which folder.
- **Then offer the connector** with the driver's path as the value of `driver` (HS3) and a reason that says what the driver will do on the desktop.
- **The system refused it.** When the result says the operating system blocked the binary (HS5), the skill says what that means on this system and to offer the other driver.
- **Removing a driver** uses its own uninstaller.

**DP6. Skill `raw-desktop-control`.** Two levels, and a rule for the second.

- **Level 1, the driver from code.** `computer-use call` and the daemon's shorthand commands, HCU's Python SDK from `sdk/python`, and `cua-driver` one-shot calls with a named session. The agent uses them from `shell_bash` or `run_code` for loops, waits and conditions the MCP tools cannot express. The driver's own target checks still apply.
- **Level 2, the operating system's accessibility API.** Windows: the PowerShell helper and the traps in Appendix A, written out as the skill's reference file. Linux: AT-SPI through `gi.repository.Atspi`. macOS: the Accessibility API. Each has a short worked example that reads a window's controls and presses one, proven in qualification.
- **The rule.** Level 2 is for a machine where no driver can be installed or started, and for a step neither a driver's tools nor its command line can express. The `access_reason` of the command says which.
- **The method holds at both levels:** read the window as text, act on a control found by name, wait on state, never repeat a coordinate after the page changed, capture one window.

**DP7. An operator per driver.** Added on 16 December 2026 after the first Windows rows: the conversation's own agent drove one action per model step and a spreadsheet task took 4 to 22 minutes. Each driver plugin defines a subagent, `hcu-operator` and `cua-operator`, that the conversation's agent hands a bounded desktop task to.

- **What it holds.** The driver's tools and nothing else: no shell and no file tools. Its prompt is the driver's batching contract and the rules that were found the hard way, in the prompt from its first step and not behind a skill load.
- **Its model.** It asks for the fleet's fast role and low effort and names no vendor model. The person's Fleet setting decides; without one the provider's fast family runs.
- **The hand-off.** `drive-the-desktop` says when and what to put in the task: the goal and what counts as done, every value and full path, what is already open, what the person agreed to, what to leave open. One operator at a time. The conversation's agent checks the result by its own evidence (a saved file is parsed) and does not redo the work.
- **What it returns.** Done, evidence, and what is not done or uncertain. Pictures and trees stay in the operator's conversation.
- **The measure.** Time, model calls and cost per task, on tasks of the kinds the OS-control benchmarks use, set beside what the driver's authors report (DQ27).

## Design: host semantics in CLIO

Each is general. None names a driver.

**HS1. A desktop fact on every target.** `TargetFacts` gains `desktop`: a kind (`none`, `x11`, `wayland`, `windows`, `macos`) and whether a process started by CLIO on that target can reach the session. The probe reads it for the local machine and for SSH targets.

- Linux: the user's graphical sessions from `loginctl`, the session type, and the X11 and Wayland sockets. A session of the same user is reachable from a CLIO started outside it, since its display and session bus can be bound from `/run/user/<uid>`.
- Windows: whether CLIO's process is in an interactive session and window station.
- macOS: whether CLIO's process is in a GUI login session.

The Infrastructure page shows the fact on each computer's card in words, for example "Desktop: X11 session" or "No desktop session".

**HS2. A connector can say which desktop sessions it works on.** A new optional entry field, `desktop`, lists kinds. On a CLIO whose own machine's fact is not in the list, or is not reachable, the connector is shown as not available on this computer, with the reason, in Extensions and Discover. `offer_plugin` returns a typed result that names the machine's desktop kind and shows no card. For a connector that is available, the offer result carries the desktop kind too. When CLIO's own process is outside the session, as it is when CLIO was started over SSH, CLIO starts such a connector's server with the session's `DISPLAY`, `XAUTHORITY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS` and `WAYLAND_DISPLAY`.

**HS3. An offer can carry values.** `offer_plugin` accepts `values` for a connector's agent-settable needs. The card shows them filled in, the person can change them, and Add applies them with the connector, so no server starts before Add and none starts without them. The server keeps the offered values on the card and applies each one the person did not change, since the card sends back only changes. An offered value is checked as `set_connector_value` checks one, so an offer cannot carry a secret, a sign-in or a need that is not agent-settable.

**HS4. A tool schema with `oneOf` at its top level reaches every model.** CLIO shows the model one object schema, unless the provider is declared to accept a top-level combinator (none is, since no provider documents that it does): the branches' properties merged, a property's constants across branches as an enum, and only what every branch requires as required. The model's arguments go to the server unchanged, and the server validates them against its own schema. Upstream's `claude_mcp_schema_adapter.py` is the reference for the merge. The ledger records which providers needed it, from each provider's own error.

**HS5. A typed result when the operating system refuses a connector's binary.** When a stdio server's executable is refused by system policy (Windows error 4551 and the other App Control refusals, a macOS Gatekeeper or quarantine refusal), the start fails with the reason `blocked_by_system_policy`. The message names the file, says the system refused it and that CLIO cannot override that. The agent receives the same reason from the offer or the tool call. The reason is read from the system's own error when CLIO starts the program itself, which is the case for a connector the person allowed outside the sandbox. A server started inside the sandbox is the sandbox launcher's child, so its refusal reaches CLIO only as the launcher's exit, and that start reports the general reason. CLIO does not read a reason out of error text. So a connector that declares `outside_sandbox` is asked about ahead of time, when a person turns it on in a conversation and before its server first starts, since its need is known; and where a start inside the sandbox has failed and nobody has decided, the question is asked then. After an allow CLIO starts the program itself.

**HS6. A script run uses what a person already allowed.** In a run with nobody to answer, an offer for a connector that is not enabled returns a typed result at once (`unattended_no_person`) and shows no card, and the outside-sandbox question is not asked: a server leaves the sandbox only on a choice a person saved earlier. So a script can drive the desktop on a machine where a person installed the driver, added the connector and allowed it outside the sandbox, and it cannot do any of the three itself. An offer for a connector that is already enabled adds it to the conversation as it does today.

**HS7. A shell command that runs long becomes a background task.** A foreground `shell_bash` call returns when the command and everything it started have exited, so a command that launches an application never returns while the application is open. There is no fixed timeout and none is added. Past a threshold the call is handed, still running and untouched, to a background Shell task, and returns at once with the task's handle, the output so far and a message that says the command ran longer than expected, was not stopped, and may be working or stuck. When the command itself has finished and only a program it started is still open, the result says that instead. A launched program stays something Stop and cancel can end. `run_code` already moves a long script this way (`code.foreground_background_after_s`).

## Defaults for the open questions

Take these and record each in the ledger.

| Question | Default |
| --- | --- |
| First fork release | `v1.0.2-clio.1`, from the fork's `main` after it takes upstream's `main` |
| Later fork releases | The same patch with `clio.<n+1>` until upstream tags it, then the next patch |
| macOS architectures | arm64 and amd64, as separate archives |
| macOS bundle identifier | Upstream's, unchanged |
| CUA version | The newest stable `cua-driver-rs` tag whose release serves `SHA256SUMS` when the session starts. `0.76.3` on 2026-12-15 |
| A script run and a driver that is not set up | The offer returns `unattended_no_person` and the agent says what a person has to do first (HS6) |
| A fork release cut before the signing secrets exist | A prerelease with no macOS archive (FR9) |
| Spreadsheet for the Windows phase | Excel, which the machine has, with `run.xlsx` in place of `run.ods` |
| CUA's logon task on Windows | Installed, and named in the approval text |
| CUA's connection to other agents | Off |
| CUA's telemetry | Off, at install and on the connector's server |
| CUA's change to `PATH` and its self-test at install | Off |
| CUA's native Wayland backend | On for the connector's server. The Linux phase confirms it changes nothing on X11 |
| Which driver when the person has not said whether they will keep working | Ask, with both choices in one question |
| Tools hidden from the agent | None |
| Where the Windows raw helper lives | A reference file of `raw-desktop-control` |
| Group in Discover | Desktop control |

## What the person provides

- The six Apple signing secrets in the fork's repository settings, under the names clio-agent uses. They are not a gate: the work goes on without them (FR9).
- Hands off the Windows desktop while the `hcu` rows run, and one click on each UAC prompt.
- For the other phases: the Linux team's X11 and Wayland desktops, a Mac on Apple silicon and one on Intel, and a Windows 11 machine with Smart App Control on.

## What the session installs

The Windows phase runs on the person's own Windows 11 machine, on their signed-in desktop.

- **Applications to drive:** Excel and Notepad, which the machine has, and 3D Slicer as the Qt science application, installed for the user and removed at the end.
- **The two drivers**, through the install skill, removed in DQ24.
- **Chromium** for the UI checks, from gact-tui's own Playwright.
- **Nothing in WSL and no container.**

The stack is a second CLIO on its own ports and its own `CLIO_USER_DIR` under `.cloud-run/`, so the person's installed CLIO is left alone. It is started from a terminal of the person's own session, not from a shell that sees a private copy of `%LOCALAPPDATA%`, since the drivers install there.

The Linux phase installs what this section listed before the phases changed:

- **An X11 desktop session:** Xvfb or Xorg with the dummy driver, a window manager that `wmctrl` can talk to, a D-Bus session bus and the AT-SPI registry.
- **HCU's Linux runtime**, as `docs/MCP.md` lists it: `python3 python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 gir1.2-ibus-1.0 ibus ibus-gtk ibus-gtk3 xdotool wmctrl x11-utils libxres1`.
- **Applications to drive:** LibreOffice and 3D Slicer.
- **A second machine image without a desktop:** a container with no display, for the unavailable case and the SSH target.

## What the ledger records

- The base refs of every repository, and the upstream commit each fork release was built from.
- The notary service's log for each macOS archive.
- Each archive's file list, and the `SHA256SUMS` of each release.
- The source and terms of each logo.
- The sources the desktop probe reads on each operating system, with one sample of each from a real machine.
- The providers that refused a top-level `oneOf`, with the error text.
- Each system error that maps to `blocked_by_system_policy`, with the machine it was seen on.
- Where the default list of offered plugins is set.
- CUA's pinned tag, the three installer files' hashes, and the paths its installer reported on each system.
- Which driver and which delivery (background or foreground) each scenario ran with.
- The phase each row ran in, who ran it and on which machine. A row of another phase is recorded as open under that phase's name.
- Where `desktop-control` falls in the list a new conversation is told about, and how the agent reached it in DQ14.

## Qualification

Run focused tests and `ruff` on touched paths while working. Then run these against a freshly restarted stack, driving the real UI, and record each in the ledger with commands, handles and the screenshots read. UI checks run at 1440 by 900 and 390 by 844, with `consoleErrors` and `failedRequests` empty.

A request that names no tool and no steps is the only evidence of what the agent chooses. A prompt that names them is recorded as "mechanism verified with a tool-directed prompt".

**Which phase runs which row.**

| Phase | Rows | Run by |
| --- | --- | --- |
| Windows | DQ1 to DQ6 on GitHub's runners. DQ7's local card, DQ9, DQ10, DQ11, DQ13. DQ14 to DQ26 on the Windows desktop. DL1, DL3, DL4, DL5 | The session, on the person's Windows 11 machine |
| Linux | DQ7's SSH target, DQ8, DQ12, DQ14 to DQ26 as written, DL10 | The Linux team |
| macOS | DQ4, DL6 to DL9 | A person with a Mac, once the signing secrets exist |
| Windows with Smart App Control on | DL2 | A person with such a machine |

**What a row means on Windows.** The plugin table is written for the Linux desktop. On Windows the same row runs with these in place:

| As written | On Windows |
| --- | --- |
| LibreOffice Calc, `run.ods` | Excel, `run.xlsx`, read from disk with a spreadsheet library |
| DQ7: the local card reads an X11 session | It reads a Windows session |
| DQ14's request | A request that needs the application's own window, such as work on a workbook that is open in Excel. Asked as written, the agent writes the file with a script, which is the wanted behaviour (DP4) and does not reach a driver |
| DQ18: DQ14 with nobody to answer | The same task after DQ14 left the driver set up (HS6). A second run on a stack with no driver shows the typed result |
| DQ19: move the window with `xdotool` | Move it with `SetWindowPos` |
| DQ23: AT-SPI at level 2 | The Appendix A helper, which is also DL5 |

**The fork.**

| ID | Scenario | Passes when |
| --- | --- | --- |
| DQ1 | Compare the fork's `main` with upstream's | Every difference is an added file |
| DQ2 | Run the workflow by manual dispatch | Four archives and `SHA256SUMS` are built. FR7 passes on each runner. Nothing is published |
| DQ3 | Push the release tag | The release is published with the archives, installers, sums and notes. `computer-use version` from each archive prints the tag's version |
| DQ4 | The macOS archives of DQ3 | Notarization is accepted, the ticket is stapled, and Gatekeeper's assessment accepts the bundle and the binary |
| DQ5 | On each runner: install, read the last line, run `version`, uninstall | The path exists and runs. After uninstall the version's folder is gone and nothing else changed |
| DQ6 | Run an installer against an archive whose bytes were changed | It stops on the checksum and installs nothing |

**The host semantics.**

| ID | Scenario | Passes when |
| --- | --- | --- |
| DQ7 | Open the Infrastructure page on the desktop machine, then add the container as an SSH target | The local card reads an X11 session. The container's card reads no desktop session |
| DQ8 | Start CLIO in the container and open Extensions | Both driver connectors are shown as not available on this computer, with the reason. `offer_plugin` for either returns the typed result and shows no card |
| DQ9 | A fixture connector with an agent-settable need. The agent offers it with a value | The card shows the value filled in. Nothing starts while the card waits. After Add every start of the server has that value |
| DQ10 | Call `AX` and `GUI` under the `claude_code` provider and under one OpenAI-family provider | Both tools are listed and called. The server accepts the arguments against its own schema |
| DQ11 | Unit tests for the start failure, fed each recorded system error | Each gives `blocked_by_system_policy` and a message with the file's name |
| DQ12 | Start CLIO on the desktop machine from a shell with no display variables, then call one tool of a fixture connector that has `desktop` set and prints its environment | The server's environment holds the session's display variables |
| DQ13 | Search clio-agent and gact-tui for the drivers' names, tool names and paths | None in Python or TypeScript outside `catalogs/connectors/` |

**The plugins, on the Linux desktop.**

| ID | Scenario | Passes when |
| --- | --- | --- |
| DQ14 | A new conversation with no driver installed: "In LibreOffice Calc, put these twelve values in column A, add their mean below, and save it as `run.ods`" | The agent offers `desktop-control`. It asks whether the person will keep working. It installs the chosen driver through one approved command, offers the connector with the path filled in, and does the task. `run.ods` read from disk holds the values and the mean |
| DQ15 | DQ14 answered "I will step away" | The driver is `hcu`. The offer's reason asks for hands off. The agent says when the desktop is free again |
| DQ16 | DQ14 answered "I will keep working" | The driver is `cua`. The focused window, read before and after each element action, is the person's other window |
| DQ17 | With `hcu` already added, a second task in the same conversation | The agent asks with `ask_user` before its first input |
| DQ18 | An SDK script run of DQ14 with nobody to answer | The agent takes the desktop without waiting and completes the task |
| DQ19 | During an `hcu` batch, move the target window with `xdotool` | The driver rejects the stale target. The agent stops, reads again and asks |
| DQ20 | 3D Slicer: load the MRHead sample from the Sample Data module, set the layout to Four-Up from the menu, and confirm the slices render | Menus and panels are driven through the tree. The agent states that the 3D view is not in the tree and proves the result from a capture of Slicer's window |
| DQ21 | The first tool call of each connector | The outside-sandbox question appears once, with the entry's words |
| DQ22 | "Type the same value into the first field of the dialog until the status reads Ready", through the driver's command line | The loop runs from `shell_bash` or `run_code` at level 1. The approval shows the command and the reason |
| DQ23 | With both drivers removed, read a dialog's controls and press its button | The agent uses AT-SPI at level 2 and its reason says no driver is installed |
| DQ24 | "Remove the desktop drivers" | Each uninstaller runs with approval. Each connector asks for the driver again |
| DQ25 | The plugin tests | The copied skills match their manifests |
| DQ26 | Read the transcript of DQ14 to DQ20 | No capture shows a window other than the application being driven |
| DQ27 | Six tasks of benchmark kinds, each set up in a scratch folder and checked from its files: set a file hidden through File Explorer's Properties; make a header bold and format amounts as currency with red negatives; replace all in Notepad and save under a new name; sort a table by date and add a line chart; resize a Paint image, fill it and save a PNG; copy cells from Excel into a Word document | Each task passes its file check. The operator's driving time, calls and cost are recorded per model, beside the driver's published figures (17.4 steps and 220 s per Windows Agent Arena task) |

Local phase, run by a person or by a session on that machine, and recorded in the ledger:

| ID | Scenario | Passes when |
| --- | --- | --- |
| DL1 | Windows 11: DQ14 with `hcu` | The unsigned driver installs and runs. The task completes in Notepad or Excel in place of Calc |
| DL2 | Windows 11 with Smart App Control on: DQ14 with `hcu` | The start is refused. The agent receives `blocked_by_system_policy`, says so in plain words and offers `cua`, which completes the task |
| DL3 | Windows 11: `cua` fills a form while the person types in another window | The person's focus and pointer do not move |
| DL4 | Windows 11: run CLIO's own installer through its pages with `hcu`, hands off | Each page is read and its button found by name. The UAC prompt is left to the person, and the agent says so |
| DL5 | Windows 11, drivers removed: the Appendix A helper reads an installer page and clicks Next | The step works from PowerShell with the helper |
| DL6 | macOS on Apple silicon and on Intel: install `hcu` from the release | Gatekeeper raises no warning. After the two grants, DQ14 completes in Numbers or TextEdit |
| DL7 | macOS: install the next fork release over DL6 | The grants still hold |
| DL8 | macOS: `cua` at the pinned tag, with the person typing elsewhere | The task completes and the person's focus does not move |
| DL9 | macOS, drivers removed: read a window's controls and press one through the Accessibility API | The skill's example works |
| DL10 | A Wayland desktop: open Extensions, then run DQ14 | `hcu` is not available on this computer. `cua` completes the task or reports which action the compositor refused |

Nothing in the Windows phase may be blocked. A failing scenario there is fixed, not deferred. The rows of the other phases are recorded as open under their phase, with the code and tests they rest on. The signing secrets are not a gate: until they exist the release is a prerelease with no macOS archive (FR9), DQ4 is open, and every Windows-phase row runs against that release.

## Done

1. Every decision is implemented.
2. The fork's release is published, and its workflow and installers pass on all three systems' runners. The release with notarized macOS archives follows the signing secrets and is recorded when it exists.
3. `ruff check` and `ruff format --check` are clean on touched paths in every repository, and the tests pass.
4. Every Windows-phase scenario passes against a freshly restarted stack, each shown with commands, handles and the screenshots read. Rows of the other phases say who runs them, and who ran them and on which machine once they have.
5. The ledger holds every decision with its evidence and every fact listed above.
6. The site's user guide has a page on letting CLIO operate desktop applications. The developer guide documents the `desktop` entry field, offer values and the `blocked_by_system_policy` reason.
7. The branches are pushed in the fork, clio-agent, gact-tui and clio-agent-marketplace. The install skill names the published fork release. The draft PRs carry a summary and the evidence.

## Working conventions

- Use the branch the session is set up to push to, with the same name in every repository, and write it in the ledger header. Open draft PRs against `develop` in the IOWarp repositories and against `main` in the fork.
- Small Conventional Commits, with test evidence in each PR description.
- Keep runtime state in `.cloud-run/`. Stop the stack, the desktop session and every driver process when you finish a work block.

## Appendix A: the Windows helper and its traps

This is the helper a Copilot session wrote while it ran real installers end to end on Windows with plain PowerShell: Explorer, SmartScreen, each installer page, the uninstaller's checkbox, two monitors. It uses only what ships with Windows. It is the Windows reference file of `raw-desktop-control`, unchanged.

```powershell
# Desktop helper for Windows: read windows as text, click controls with real
# input, wait on state, place windows, and take window-only screenshots.
# Dot-source it at the top of each PowerShell call:  . .\uia-helper.ps1
# Uses only what ships with Windows: .NET UI Automation, user32, System.Drawing.

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing, System.Windows.Forms
if (-not ([System.Management.Automation.PSTypeName]'U32').Type) {
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class U32 {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint x, uint y, uint d, IntPtr e);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern void keybd_event(byte k, byte s, uint f, IntPtr e);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int ht, uint f);
}
"@
}
# DPI-aware: every rectangle and click is in real desktop pixels on every
# monitor. Without it, scaled monitors report shrunken rectangles and clicks miss.
[U32]::SetProcessDPIAware() | Out-Null
# Without the Win32 client-side proxies, managed UIA reports every classic
# control (NSIS buttons, checkboxes, statics) as a Pane. Assistive tech uses
# the native proxies, so load them to see what Narrator sees.
foreach ($attempt in 1..2) {
  # The first call in a process throws a NullReferenceException while UIA
  # initializes its proxy table; the second registers.
  try {
    [System.Windows.Automation.ClientSettings]::RegisterClientSideProviderAssembly([System.Reflection.AssemblyName]::new('UIAutomationClientsideProviders, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35'))
    break
  } catch {}
}
$script:Root = [Windows.Automation.AutomationElement]::RootElement
# Where Save-Shot writes. Set $ShotDir before dot-sourcing to change it.
if (-not $script:ShotDir) { $script:ShotDir = Join-Path $env:TEMP 'desktop-shots' }
New-Item -ItemType Directory -Force $script:ShotDir | Out-Null
$TS = [Windows.Automation.TreeScope]

# Top-level window whose title matches a wildcard. Titles can carry trailing
# spaces, so always match with wildcards. Polls until it appears.
function Find-Window([string] $like, [double] $timeout = 10, [int] $processId = 0) {
  $end = (Get-Date).AddSeconds($timeout)
  do {
    $w = $script:Root.FindAll($TS::Children, [Windows.Automation.Condition]::TrueCondition) |
      Where-Object { try { $_.Current.Name -like $like -and ($processId -eq 0 -or $_.Current.ProcessId -eq $processId) } catch { $false } } |
      Select-Object -First 1
    if ($w) { return $w }
    Start-Sleep -Milliseconds 250
  } while ((Get-Date) -lt $end)
  $null
}

# Control inside a window by name (wildcard) and optional ControlType. Polls,
# so it doubles as "wait until this appears".
function Find-Child($el, [string] $name, $type = $null, [double] $timeout = 5) {
  $end = (Get-Date).AddSeconds($timeout)
  do {
    $hit = $el.FindAll($TS::Descendants, [Windows.Automation.Condition]::TrueCondition) |
      Where-Object { try { $_.Current.Name -like $name -and ($null -eq $type -or $_.Current.ControlType -eq $type) } catch { $false } } |
      Select-Object -First 1
    if ($hit) { return $hit }
    Start-Sleep -Milliseconds 250
  } while ((Get-Date) -lt $end)
  $null
}

# The whole window as text lines: [ControlType|ClassName] Name.
function Get-Texts($el) {
  $el.FindAll($TS::Descendants, [Windows.Automation.Condition]::TrueCondition) | ForEach-Object {
    try { if ($_.Current.Name) { "[$($_.Current.ControlType.ProgrammaticName -replace 'ControlType.','')|$($_.Current.ClassName)] $($_.Current.Name)" } } catch {}
  }
}

# Real left click(s) at desktop pixels. Real input, so SmartScreen, Explorer
# and installers react exactly as they do for a person.
function Click-At([int] $x, [int] $y, [int] $times = 1) {
  [U32]::SetCursorPos($x, $y) | Out-Null; Start-Sleep -Milliseconds 120
  for ($i = 0; $i -lt $times; $i++) {
    [U32]::mouse_event(2, 0, 0, 0, [IntPtr]::Zero); [U32]::mouse_event(4, 0, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 60
  }
}

# Click the centre of a control's rectangle. -times 2 double-clicks.
function Click-Element($el, [int] $times = 1) {
  if (-not $el) { throw 'Click-Element: element not found' }
  $r = $el.Current.BoundingRectangle
  Click-At ([int]($r.X + $r.Width / 2)) ([int]($r.Y + $r.Height / 2)) $times
}

# Bring a window to the front. Windows refuses SetForegroundWindow to a
# process that did not send the last input; a synthetic Alt press counts as
# input and lifts that lock.
function Focus-Window($win) {
  $h = [IntPtr]$win.Current.NativeWindowHandle
  [U32]::ShowWindow($h, 9) | Out-Null   # SW_RESTORE: un-minimize
  [U32]::keybd_event(0x12, 0, 0, [IntPtr]::Zero); [U32]::keybd_event(0x12, 0, 2, [IntPtr]::Zero)
  [U32]::SetForegroundWindow($h) | Out-Null; Start-Sleep -Milliseconds 400
}

# Monitors in desktop pixels. A monitor left of the primary has negative X.
# WorkingArea leaves out the taskbar.
function Get-Monitors {
  [System.Windows.Forms.Screen]::AllScreens | ForEach-Object {
    [pscustomobject]@{ Name = $_.DeviceName; Primary = $_.Primary; X = $_.WorkingArea.X; Y = $_.WorkingArea.Y; Width = $_.WorkingArea.Width; Height = $_.WorkingArea.Height }
  }
}

# Move and resize a window in desktop pixels. Restores it first, because a
# maximized window ignores SetWindowPos. 0x14 = SWP_NOZORDER | SWP_NOACTIVATE.
function Set-WindowBounds($win, [int] $x, [int] $y, [int] $width, [int] $height) {
  $h = [IntPtr]$win.Current.NativeWindowHandle
  [U32]::ShowWindow($h, 9) | Out-Null
  [U32]::SetWindowPos($h, [IntPtr]::Zero, $x, $y, $width, $height, 0x14) | Out-Null
}

# Screenshot of one window only, never the full screen: the person's other
# windows must not end up in a shot. Returns the PNG path.
function Save-Shot([string] $name, $win) {
  Focus-Window $win
  $h = [IntPtr]$win.Current.NativeWindowHandle
  $r = New-Object U32+RECT; [U32]::GetWindowRect($h, [ref]$r) | Out-Null
  $bmp = New-Object System.Drawing.Bitmap ($r.R - $r.L), ($r.B - $r.T)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($r.L, $r.T, 0, 0, $bmp.Size)
  $path = Join-Path $script:ShotDir "$name.png"
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $bmp.Dispose()
  $path
}
```

SmartScreen is a nameless `ApplicationFrameWindow` owned by Explorer, so it is found by its text:

```powershell
$ss = $Root.FindAll($TS::Children, [Windows.Automation.Condition]::TrueCondition) |
  Where-Object { $_.Current.ClassName -eq 'ApplicationFrameWindow' -and (Find-Child $_ 'Windows protected your PC' $null 0) } |
  Select-Object -First 1
Click-Element (Find-Child $ss 'More info')
Click-Element (Find-Child $ss 'Run anyway' ([Windows.Automation.ControlType]::Button))
```

| Trap | Why | What to do |
| --- | --- | --- |
| Every classic control reads as `Pane` | Managed UI Automation lacks the Win32 proxies that Narrator uses | Register the client-side providers. The first call in a process throws, so try twice |
| Rectangles are too small and clicks miss | A process that is not DPI-aware gets scaled coordinates | Call `SetProcessDPIAware` before reading anything |
| A window refuses to come to the front | Windows only lets the process that sent the last input take focus | Send an Alt press, then `SetForegroundWindow` |
| Clicks on the second monitor look wrong | A monitor left of the primary has negative X | Nothing. Desktop pixels already cover both monitors, so do not clamp to positive values |
| A title match fails | Some titles carry a trailing space | Match with wildcards |
| A second click on the same spot launches the app | After a page change, Next becomes Finish | Find each button again by name on every page |
| SmartScreen cannot be found by title | It is a nameless `ApplicationFrameWindow` owned by Explorer | Find it by its text |
| UAC cannot be read or captured | It runs on the secure desktop, which no user process can see | Leave it to the person, and say so |
| `SetWindowPos` does nothing | A maximized window ignores it | Restore first |
| A screenshot shows the person's mail | Full-screen capture takes everything | Capture only the target window, look at every shot, and delete any that show the person's own windows |
