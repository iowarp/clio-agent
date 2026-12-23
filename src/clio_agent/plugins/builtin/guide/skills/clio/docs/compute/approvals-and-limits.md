---
title: "Job approvals and resource guardrails"
description: "Control what the agent can run on remote endpoints, set node-hour spending limits, review JARVIS packages, and troubleshoot relay connections."
source: https://clio.iowarp.ai/docs/compute/approvals-and-limits/
---

# Job approvals and resource guardrails

Control what the agent can run on remote endpoints, set node-hour spending limits, review JARVIS packages, and troubleshoot relay connections.

Every remote endpoint has two independent safeguards: CLIO's per-tool approval card in the conversation, and the endpoint's own **Security** and **Spending** rules on the **Compute** page.

## Secure vs. Open endpoints

| Action | Secure (`guarded`) | Open (`open`) |
| --- | --- | --- |
| `run` a script or command | Refused — must run as a reviewed JARVIS package | Runs (subject to spending rule) |
| `run` a JARVIS package | Runs once you review its digest on this endpoint | Runs |
| `exec` | Read-only commands only (`ls`, `cat`, `squeue`, `sinfo`, `spack find`, etc.); state-changing commands require an approved plan | Any command |
| `files` overwrite or delete | Asks first | Asks first |

New endpoints default to **Secure**. Use **Secure** on shared national-lab allocations; use **Open** on personal workstations or lab clusters where ad-hoc scripts are expected.

## Conversation approvals and sign-ins

`describe` is read-only and runs without interruption. Before the agent calls a tool that changes remote state (`exec`, `files`, `run`, or `serve`), CLIO shows an approval card with **Allow once**, **This session**, **This workspace**, or **Deny**, plus **Technical details** with the exact arguments.

![Approval card asking to allow access to an external host with Allow once, This session, This workspace, and Deny choices](plugin-asset://guide/captures/security-network-approval-50.webp)
*CLIO pauses and asks for explicit approval before reaching a new external host or running state-changing remote operations.*

![Settings Permissions showing domain-scoped network and compute access rules with priority and allow status](plugin-asset://guide/captures/permissions-sandbox-100.webp)
*Manage persistent domain and compute-site access rules under Settings → Permissions.*

When an endpoint requires interactive sign-in (SSH MFA, Globus, TACC) or a package review, the prompt appears directly in the conversation or Compute dialog. Reviews are pinned to each package's file digest and stored under `guard/reviews/<endpoint>/` in the relay state directory; modifying a package invalidates the prior review.

Model keys and data-source sign-ins stay in CLIO's credential vault on your computer. To use them on an endpoint, open **Settings ? Security**, **Providers** or **Data sources** and choose **Share with a machine?**: CLIO sends a scoped, time-limited copy through relay's `vault` channel into a private vault folder on that machine, renews rotating tokens from this computer, and removes the copy when you choose **Take back** or the share ends. `clio-relay asks sign-out` forgets only relay's own endpoint login. See [Sign-ins and other machines](docs/credentials.md).

## Spending thresholds

Each endpoint's **Spending** column controls when job submission pauses for confirmation:

| Compute page | CLI (`--spend`) | Behavior |
| --- | --- | --- |
| **Ask every time** | `always` | Prompts before every submitted job |
| **Ask above a limit** | `<number>` | Prompts when `nodes × walltime` exceeds the node-hour threshold, or when no walltime is specified |
| **Always allow** | `never` | Submits without a spending prompt (conversation tool approvals still apply) |

## Network fence

CLIO's shipped **relay-sites** permission rule allows the relay to reach every saved endpoint and its configured SSH jump hosts. Private IP addresses not listed on an endpoint prompt for approval first. See [Sandbox, permissions, and security](docs/security-and-sandbox.md).

## CLI reference (`clio-relay`)

The CLI edits the same endpoints as the **Compute** page:

| Command | Purpose |
| --- | --- |
| `clio-relay site list` / `show <site>` | List saved endpoints or inspect protocol assignments |
| `clio-relay site catalog` | List built-in facility definitions |
| `clio-relay site add-from-catalog <id>` | Add a catalog facility |
| `clio-relay site add <id> --adapter <name> --policy guarded\|open --spend always\|never\|<N>` | Add a custom endpoint |
| `clio-relay site switch <id> <adapter>` | Switch primary protocol while keeping prior settings |
| `clio-relay site clean <id>` | Remove the relay deployment on a remote site (asks first) |
| `clio-relay describe [site]` | Print live scheduler, partition, and storage facts |
| `clio-relay cancel <operation>` | Cancel a running job or forwarded service |
| `clio-relay connect <handle>` | Forward a running service's ports to your machine |
| `clio-relay asks` | Inspect and answer pending sign-in or review prompts |
| `clio-relay vault where\|list\|release <site>` | Show, list (metadata only) or release CLIO credentials shared with a site |
| `clio-relay shutdown --site <id>` / `--all` | Stop idle relay helper processes (submitted jobs keep running) |

## Troubleshooting

- **Endpoint shows `Unavailable`:** Check VPN connectivity and test `ssh <alias>` in a terminal. Click **Test** on the row to see the exact failure message.
- **Job rejected with `policy_refused`:** The endpoint is set to **Secure** and the agent tried a shell command outside the read-only allowlist. Either let the agent package the step as a JARVIS package or switch the endpoint to **Open** if appropriate.
- **Sign-in expired:** Open the row menu on the **Compute** page and choose **Connect** to refresh SSH, Globus, or TACC credentials.

## Next steps

- [Connecting remote machines](docs/compute/overview.md): Install the relay plugin and manage endpoints on the Compute page.
- [Sandbox, permissions, and security](docs/security-and-sandbox.md): Local OS write confinement and network rules.
