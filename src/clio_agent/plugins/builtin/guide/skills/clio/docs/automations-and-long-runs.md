---
title: "Automations and long runs"
description: "Run multi-step background goals, scheduled check-ins, and unattended scripts, and monitor active work from the Activity view."
source: https://clio.iowarp.ai/docs/automations-and-long-runs/
---

# Automations and long runs

Run multi-step background goals, scheduled check-ins, and unattended scripts, and monitor active work from the Activity view.

CLIO can keep working after you close the tab or move on to another conversation — running long simulations, checking back on a schedule, or executing approved scripts in the background.

## Background runs and the Activity view

Whenever a conversation starts a subagent, a multi-step workflow, a remote cluster job, or a scheduled task, it appears in **Activity** in the left rail.

- **Active & waiting:** See every running job and any task paused on your approval or question across all workspaces.
- **Pause, resume, or cancel:** Open any run from **Activity** or the conversation's right-panel **Activity** tab to inspect its steps, send a follow-up instruction, or stop it cleanly.
- **Restart recovery:** Run state and step outputs are persisted on disk so you can inspect completed steps or resume after restarting CLIO.

![Background goal status showing completed iterations, next check-in schedule, and controls to pause or stop](plugin-asset://guide/captures/automations-panel-50.webp)
*Follow multi-step background work and scheduled check-ins without blocking your active conversation.*

## Scheduled automations

Open **Settings → Automations** (or the **Automations** tab in the right rail) to schedule recurring runs in a workspace — for example checking new arXiv preprints each morning, polling a remote simulation queue, or regenerating a weekly summary dashboard.

Each automation records:

- its schedule (interval or calendar cadence),
- the prompt and agent it runs with,
- its run history and latest output, and
- controls to run immediately, pause, or delete the schedule.

## Scripts and background commands

When an analysis needs a long-running local command (for example a solver sweep or data conversion), CLIO runs it as a background process under the workspace's [sandbox and confirmation policy](docs/security-and-sandbox.md).

| Confirmation policy | How background scripts are handled |
| --- | --- |
| **Ask first** | Prompts before running the script, showing the exact command and working directory. |
| **Workspace edits**, **AI review**, **SPOTTER review** | Runs once covered by the workspace approval rule. |
| **Bypass checks** | Runs immediately inside the OS write fence. |

You can watch stdout/stderr live in the **Terminal** tab, inspect exit codes, or terminate a runaway process at any time.

## Execution limits

To cap how far autonomous runs can go in a workspace, open **Settings → Execution and history**:

- **Subagent concurrency & fork limits:** Cap parallel child sessions and forks per task (`0` = unlimited).
- **Workflow growth limits:** Cap how many steps an editor/critic may add and how many editing rounds a workflow may take.

## Next steps

- [Subagents and parallel work](docs/subagents.md): Delegate tasks to specialist or read-only child agents.
- [Watch something live](https://clio.iowarp.ai/docs/live-sources/): Follow streaming instruments, logs, and live dashboards.
