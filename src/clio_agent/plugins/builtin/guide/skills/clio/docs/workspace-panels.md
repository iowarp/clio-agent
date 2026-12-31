---
title: "Your workspace: conversation, data and results"
description: "Find your files, open a result beside the conversation and keep track of work that needs you."
source: https://clio.iowarp.ai/docs/workspace-panels/
---

# Your workspace: conversation, data and results

Find your files, open a result beside the conversation and keep track of work that needs you.

The conversation explains the work. The right-hand area lets you inspect its
files, ongoing operations, context, and results without leaving the conversation.
Start with the compact **Data** and **Work** summaries, then open full details
when you need more room.

![CLIO workspace in 50% split view with left sidebar collapsed, showing the conversation and mode switcher beside the workbench](plugin-asset://guide/captures/workspace-modes-50.webp)
*Collapse the left pocket to give your conversation and workbench the full width. Switch between Science and Chat modes from the top bar.*

![CLIO workbench maximized to 100% canvas width displaying the Hurricane Helene 2024 dashboard](plugin-asset://guide/captures/workspace-workbench-100.webp)
*Maximize the workbench to 100% when reading dense dashboards, figures, or tables; restore the 50% split whenever you want to write a follow-up.*

## The compact summaries

| Summary | Use it to find |
| --- | --- |
| Data | Context usage, connected sources, files, changes, and outputs associated with the conversation. |
| Work | Open questions, child agents, tool calls, background tasks, and current todos where available. Open the full Work view for the work inventory and long-running controls. |

Expand a section to inspect its items. Tool calls start collapsed. Your section
choices are remembered for the conversation, so reopening the summary restores
the sections you chose. Pending and in-progress todos stay visible; **Show
completed** opens their history.

Use **Open full details** to inspect the conversation's evidence in a larger
panel, or **Open Work view** for the full work inventory. Opening a larger panel
can temporarily make room by hiding the compact column. Closing it restores the
previous column layout and disclosure choices.

## What CLIO opens for you

When you ask to see a file, a page or a result, CLIO opens it in a tab marked
**by CLIO**, and the conversation says **Opened**, its name and **for you**.
While you are using the workbench, the tab opens behind the one you are in: click
it, or its name in the conversation, when you are ready. With the workbench closed
it opens in front.

CLIO also looks at files, 3D models and plugin tabs to check its own work. It does
that in the background, so your open tab stays where it is. The conversation shows
**Look at view** with the name and **in the background**.

## The full detail views

The **Observability** tab contains four views:

| View | The question it helps answer |
| --- | --- |
| Evidence | What operations, sources, files, changes, and outputs were recorded? |
| Timeline | In what order did operations and interactions happen? |
| Gantt | Which operations overlapped, and how long did recorded work take? |
| Context | What context and files are available to the selected agent, and how much of its context window is used? |

These are views of recorded work. Missing timing or context information is not
proof that no work occurred; some connected services provide less detail.

![Observability tab with Evidence, Timeline, Gantt and Context navigation above registered bike-station artifacts](plugin-asset://guide/captures/first-session-50.webp)
*Choose Evidence to find registered outputs. Its navigation also opens Timeline, Gantt and Context. Expand Artifacts, search or filter the list, then select the file you want to inspect.*

Open a file or artifact to read it in its own tab. Where available, **Lineage**
shows declared input and output relationships. See [Check answers and sources](https://clio.iowarp.ai/docs/evidence/)
for the difference between a recorded relationship and a verified conclusion.

![CLIO left navigation pocket expanded showing workspaces, sessions, search, activity, infrastructure, and settings](plugin-asset://guide/captures/workspace-pocket-open-ref.webp)
*Expand the left pocket whenever you need to switch workspaces, jump to another session, or open Infrastructure and Settings.*

## Work is a separate tab

The full **Work** tab holds the work inventory: open questions, todos, goals,
loops, and schedules. Use it to answer a question, inspect limits, stop active
controls, or review previous work. It is separate from the Gantt timing view.

![Work selected beside Observability, with open questions and the current todo list](plugin-asset://guide/captures/subagents-activity-50.webp)
*The full Work tab keeps the same questions and checklist accessible when you open the larger panel. Observability remains a separate tab beside it.*

For background task status and child agents, start with the compact Work summary
or Evidence. Open a child's conversation to inspect its assignment and returned
work. “Turn ended” tells you the child stopped; its result tells you what it
accomplished.

## Other tabs open from what you select

Files, reports, dashboards, source browsers, changes, child conversations, and
terminals can open as separate tabs when you select the corresponding item.
The available tabs depend on the workspace and the connected service.

Selecting a file opens a preview; it does not by itself attach that file to a
new message. Use [attachments or references](https://clio.iowarp.ai/docs/files/) to give CLIO file
context. Reading a tool result or switching detail views does not start a new
agent operation.

![morning-findings.md open in its own tab beside Observability and Work, with Preview, Versions and Lineage controls](plugin-asset://guide/captures/first-session-100.webp)
*Selecting morning-findings.md opens its preview in a new tab. Preview reads the document; Versions and Lineage inspect its history and declared relationships. The Work and Observability tabs remain available.*

## Ask CLIO how to use CLIO

CLIO ships with the documentation for your installed version inside the built-in `guide` plugin, so you can ask in any conversation — `"How do I restrict file writes?"`, `"Which plugins are active here?"`, or `"How do I export a dashboard?"` — and get version-accurate answers and links even offline.

- [Follow work in progress](docs/following-work.md): Distinguish execution, checklist status, and returned evidence.
- [Answering questions](docs/commands.md#answering-questions-from-the-agent): Find and answer the questions still open in this conversation.
- [Open and edit documents](docs/working-with-files.md): Preview, edit, and reference documents in the workspace.
