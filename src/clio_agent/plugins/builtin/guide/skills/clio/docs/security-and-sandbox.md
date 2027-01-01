---
title: "Security, permissions, and the OS sandbox"
description: "Control what CLIO may read, write, execute, and reach on the network, backed by OS-level write confinement on Windows, Linux, and macOS."
source: https://clio.iowarp.ai/docs/security-and-sandbox/
---

# Security, permissions, and the OS sandbox

Control what CLIO may read, write, execute, and reach on the network, backed by OS-level write confinement on Windows, Linux, and macOS.

CLIO enforces two layers of protection on every action: **approval policies** (deciding whether a write, command, or network request runs or asks you first) and an **OS-level write-confinement sandbox** that physically blocks agent-spawned commands from writing outside your workspace and approved folders.

## Confirmation policies and decision order

Provably read-only tools inside permitted folders run without interrupting you. Every write, command execution, or external call is checked in this order:

1. **Execution mode:** In **Plan** and **Deep research**, write tools are refused (Plan mode may still write Markdown plan files).
2. **Explicit rules:** Declarative `allow`, `deny`, or `ask` rules configured in **Settings → Permissions**. `deny` always wins.
3. **Tool defaults:** A plugin or deployment can declare a default `deny` or `ask` on sensitive tools.
4. **Confirmation policy:** Chosen in the composer per session:
   - **Ask first** — Prompts before every write, command, or external action.
   - **Workspace edits** — Allows edits inside the workspace folder without prompting; asks before shell commands and external access.
   - **AI review / SPOTTER review** — Uses a reviewer to screen risky actions before running.
   - **Bypass checks** — Runs approved tools immediately inside the OS sandbox (web/literature first-time provider consent and explicit `deny` rules still apply). A new plugin the agent uses is accepted too, and recorded; the setting `trust.unattended` can refuse that (`refuse`) or ask you (`ask`). Leaving the sandbox or the workspace still asks.

When CLIO asks for approval, you can choose **Approve once**, **Decline** (optionally with a comment explaining what to do instead), or, from the arrow beside **Approve once**, **Approve for this conversation** or **Approve for this workspace**. **Approve once** covers that one call, so the next command asks again. **Approve for this conversation** covers the same tool for the rest of the conversation, also when an agent it started uses it. For an action on a file, both of the longer answers cover that folder and its subfolders.

![Permission request card asking to allow access to a specific folder with Allow once, Allow for session, Allow for workspace, and Deny actions](plugin-asset://guide/captures/security-network-approval-50.webp)
*Permission cards explain the exact action and folder scope before anything runs.*

## OS-level write-confinement sandbox

Every shell command and local script CLIO spawns runs inside an OS-enforced sandbox that confines writes to the active workspace, workspace scratch/cache directories, and folders you explicitly grant:

| Platform | Sandbox backend | Setup |
| --- | --- | --- |
| **Linux** | Bubblewrap (`bwrap`) / Landlock | Automatic when `bwrap` or Linux Landlock is available |
| **macOS** | Apple Seatbelt (`sandbox-exec`) | Automatic out of the box |
| **Windows** | Windows restricted-token / AppContainer fence | One-time UAC setup via `clio sandbox setup` |

Run `clio sandbox status` (or `clio-agent doctor`) to check which backend is active on your machine. On Windows, run `clio sandbox setup` once from an administrator prompt to provision the native write fence.

### Read rules and stored-secret protection

What tools and sandboxed commands may read is controlled by `fs_read` rules in **Settings → Permissions**:

- **Read anywhere** (`*`) is allowed by default so scientific tools can inspect system libraries, Python environments, and datasets on your machine. Turn it off by adding a Block rule on `*` to restrict reads strictly to permitted workspace folders.
- **Stored secrets are always blocked** (`:stored_secrets`): CLIO stores API keys, provider tokens, connected storage credentials, and MCP sign-in tokens inside its protected secret vault (`storage-auth`), and blocks agent-spawned commands and file tools from reading it.
- **CLIO asks before the agent reads CLIO's own files** (`:clio_folders`): its settings, conversations and logs. The question names the file, and you can decline or approve it for this conversation or this workspace. Approving lets the agent read that file, not change it. Installed plugins, caches and a workspace's own files are read without asking. To be asked less or more, change the rule in **Settings → Permissions**.
- **CLIO asks before the agent reads your own keys and sign-ins** (`:sign_ins`): SSH keys, what Git signs in with, `.netrc`, cloud, package and database sign-ins, saved passwords and browser profiles. `~/.ssh/config`, `known_hosts` and public keys are read without asking. When a command fails for want of one, such as `git push` to your own Git server, CLIO asks for that file, and after your yes the command works. Your yes is for the agent and for servers you declared yourself. A plugin never gets these files. The one exception is a plugin's server whose card says it signs in to other machines with your SSH keys. GitHub needs none of this.

An administrator can set `sandbox.strict_reads` in a managed policy. Commands and tools then read only the folders they are permitted.

![Settings Permissions showing allowed workspace folders and read/write access rules](plugin-asset://guide/captures/security-sandbox-100.webp)
*Manage granted folders, read/write rules, and network permissions in Settings → Permissions.*

![Blocked action notice showing a write attempt outside permitted workspace roots stopped by the sandbox](plugin-asset://guide/captures/permissions-sandbox-100.webp)
*Writes outside permitted folders are blocked and surfaced clearly with the reason.*

## Network access and approvals

Outbound web searches, page fetches, and browser navigation ask once per new host or search provider before sending data off your computer, and remember your choice for the session or workspace. Remote compute relays apply their own host-level network fence — see [Approvals, limits, and network fence](docs/compute/approvals-and-limits.md).

## Who can use the running backend

The backend answers only with its access key, on your own computer too. A command or plugin in the sandbox cannot read the key, so it cannot approve its own requests.

- **The desktop app, `clio --web` and Python scripts** get the key by themselves.
- **A browser you open by hand** asks for a link. Run `clio-agent web-link` in a terminal and open what it prints. A link works once, for five minutes.
- **Your own HTTP clients** send `Authorization: Bearer <key>`. Set the key yourself with `CLIO_GACT_BEARER_TOKEN` before you start the backend.

## Where your data stays and what can leave your machine

CLIO runs locally on `127.0.0.1` (port `17800` by default) and includes no usage telemetry or analytics. Sessions, files, memory, and artifacts remain in your configuration folder and each workspace's `.clio` folder. Data leaves your machine only when you send prompts to a cloud model provider (local models such as LM Studio or Ollama stay entirely local), use an enabled network tool or connected data source, or allow daily update checks (`CLIO_NO_UPDATE_CHECK=1` disables CLI update checks). Saved sign-ins leave only when you choose **Share with a machine?**, as a scoped, time-limited copy you can take back; see [Sign-ins and other machines](docs/credentials.md). See the public [Privacy Policy](https://clio.iowarp.ai/privacy/) and [Terms of Service](https://clio.iowarp.ai/terms/).

## Next steps

- [Approvals and limits on remote compute](docs/compute/approvals-and-limits.md): How Secure vs Open profiles and spending limits work on clusters.
- [Sign-ins and other machines](docs/credentials.md): See how the credential vault stores sign-ins and shares scoped copies with remote machines.
- [Hooks and context injections](docs/hooks-and-injections.md): Add deterministic pre-tool checks or custom policies.
