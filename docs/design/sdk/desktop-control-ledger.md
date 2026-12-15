# Desktop control in CLIO: ledger

This ledger holds the decisions and acceptance evidence for [the desktop control plan](desktop-control-plan.md).
Decisions follow the plan's prefixes. The `DA` rows come from the person's messages of
15 December 2026, quoted in the appendix. Status words are those of
[the acceptance ledger](acceptance-ledger.md): `passed (live)`, `tests only`, `static`, `done`,
`open`, `blocked`. A row that belongs to another phase reads `open (Linux phase)`,
`open (macOS phase)` or `open (Smart App Control)`.

## Header

| Repository | Branch | Base |
| --- | --- | --- |
| clio-agent | `claude/desktop-control-plan-d18773` | `8110abac3`, the head of `develop` on 15 Dec 2026. The plan as received named `85c3915f`, which this head contains |
| gact-tui | `claude/desktop-control-plan-d18773` | `d583776b4`, the head of `develop`. The plan as received named `0f3539c`. clio-agent `develop` pins `2872554b7` |
| clio-agent-marketplace | `claude/desktop-control-plan-d18773` | `2c8c8c8`, the head of `develop`. The plan as received named `7a159d9`. clio-agent `develop` pins `1b4f141` (v0.11.1) |
| JaimeCernuda/Hybrid-Computer-Use | `claude/desktop-control-plan-d18773` | `3dce91a`, the head of `main`, identical to `microsoft/Hybrid-Computer-Use` `main`. No tags, one workflow (`ci.yml`), no Actions secrets |
| trycua/cua | read only | tag `cua-driver-rs-v0.76.3`, commit `c41cbc0c629bcf7eafea959a6ed4919b9717eecf` |

## The machine

The Windows phase runs on the person's own machine.

| What | Version or source | Note |
| --- | --- | --- |
| Windows | Windows 11 Home 10.0.26300 | The signed-in desktop is the one the drivers act on |
| Smart App Control | Off (`Get-MpComputerStatus`) | DL1 can run here. DL2 cannot |
| Build tools | Go, .NET SDK, Python 3.14, uv, Node, GitHub CLI | PowerShell 7 (`pwsh`) is not installed; the fork's Windows build runs on GitHub's runner |
| Applications to drive | Excel (Office 16) and Notepad are present. LibreOffice and 3D Slicer are not | 3D Slicer is installed for the user for DQ20 and removed afterwards |
| The person's CLIO | The installed desktop app is running, with its relay | Left alone. The stack under test uses its own ports and `CLIO_USER_DIR` |
| WSL and Docker Desktop | Present | Not used (DA1) |
| The session's shell | Sees a private copy of `%LOCALAPPDATA%` and `HKCU` | The stack and every install start from a terminal of the person's own session |

## Decisions from the person's messages

| ID | Decision | Source | Where | Status |
| --- | --- | --- | --- | --- |
| DA1 | **The work runs on Windows, natively.** No WSL, and so no container for the no-desktop rows | Message 2 | Plan: Phases, What the session installs, Qualification | done |
| DA2 | **The session answers CLIO's cards itself during qualification**, or runs under `bypass`, as it chooses | Message 3 | Qualification rows name which | open |
| DA3 | **The Linux team runs the Linux phase.** The session writes and tests the Linux code and leaves those rows open under their name | Message 3 | Plan: Phases | done |
| DA4 | **The release goes out before the Apple secrets exist.** They are not a gate | Message 3 | Plan: FR9, Done 2 | done |

## Findings

Read on 15 December 2026, before any code changed.

| ID | Finding | Status |
| --- | --- | --- |
| DN1 | **`cua-driver-rs-v0.75.4` cannot be installed.** It is a tag with no published release: `releases/download/cua-driver-rs-v0.75.4/SHA256SUMS` returns 404, and so does `v0.76.4`. `v0.76.3` returns 200. The installer downloads from `releases/download/<tag>/`. GitHub marks every driver release as a prerelease, and `_install-rust.sh` says the tag's form decides the channel | Plan corrected: Base, Current state, Defaults |
| DN2 | **A draft release cannot be installed from**, since its assets need a GitHub sign-in. FR9 as received left the release a draft until the secrets exist | Plan corrected: FR9 |
| DN3 | **A script run cannot use a desktop driver today.** `connector_outside._ask` returns without asking when the run is unattended ("nobody to ask: the server stays fenced"), and `connector_setup.wait_for_card` has no script-run case | Plan corrected: HS6, DQ18 |
| DN4 | **The offer card returns only changed values.** `conversationAnswer` in gact-tui's `lib/connector-draft.ts` builds the answer from `draftValues`, so a value shown filled in and left alone is not sent | Plan corrected: HS3 |
| DN5 | **There is no declared list of default offers.** `plugin_offer._ordered` computes it and cuts it at `plugins.offer_listed` (20) | Plan corrected: DP3 |
| DN6 | **The suite has no tests for these areas.** `d9f22b06c` (13 Dec 2026) cut it to the contract keep set | New tests guard boundaries and journeys only |
| DN7 | **`plans/mcp-apps-surfaces-plan.md` is `docs/design/sdk/mcp-apps-surfaces-plan.md`** | Plan corrected: Contract |
| DN8 | **The site does not document `requires` or `outside_sandbox`** on a connector entry (`site/src/content/docs/docs/sdk/connectors.mdx`) | Added with `desktop` under Done 6 |
| DN9 | **A Windows SSH target's probe prints one capability line and GPU lines only**, and the POSIX capability line is found by its count of `\|` | HS1 prints its own prefixed lines |

## Decisions

| ID | Decision | Where | Evidence | Status |
| --- | --- | --- | --- | --- |
| FR1 to FR9 | The fork's releases | | | open |
| DC1 to DC5 | The driver connectors | | | open |
| DP1 to DP6 | The plugins and their skills | | | open |
| HS1 | A desktop fact on every target. Wire: `facts.desktop` is `{kind, reachable}`, or null where the target was not probed | | | open |
| HS2 | A connector can say which desktop sessions it works on. Wire: the row carries `desktop` and, where it cannot be used, `unavailable: {reason, desktop}`. The offer's typed result is `connector_not_available_on_this_computer` | | | open |
| HS3 | An offer can carry values. Wire: a need row on the card carries `offered` | | | open |
| HS4 | A top-level `oneOf` reaches every model | | | open |
| HS5 | A typed result when the system refuses a binary. Wire: `error.code` is `blocked_by_system_policy` | | | open |
| HS6 | A script run uses what a person already allowed. Wire: the offer's typed result is `unattended_no_person` | | | open |

Defaults taken, as the plan lists them: all as written, with the four rows the plan gained on 15 December 2026.

## Qualification

| ID | Phase | Commands and handles | Screenshots read | Result |
| --- | --- | --- | --- | --- |
| DQ1 to DQ6 | Windows (GitHub's runners) | | | open |
| DQ7 | Windows for the local card; Linux for the SSH target | | | open |
| DQ8 | Linux | | | open (Linux phase) |
| DQ9 to DQ11 | Windows | | | open |
| DQ12 | Linux | | | open (Linux phase) |
| DQ13 | Windows | | | open |
| DQ14 to DQ26 | Windows, then Linux as written | | | open |
| DL1, DL3, DL4, DL5 | Windows | | | open |
| DL2 | Windows with Smart App Control on | | | open (Smart App Control) |
| DL6 to DL9 | macOS | | | open (macOS phase) |
| DL10 | Linux | | | open (Linux phase) |

## Appendix: the person's messages

### Message 1

> take a look at this and lets /plan

### Message 2

Asked where the implementation and the Linux qualification should run:

> here on windows, not wsl

### Message 3

Asked what a script run may do, how the no-desktop rows should run, and when to push the release tag:

> you approve everuythiogn on clio yes, or you put it on bypàss mode and let it run your choice

> the linux team will run the linux phase dont worry

> you can start the windows release, and ill put the apple secrets, but that is not a gate
