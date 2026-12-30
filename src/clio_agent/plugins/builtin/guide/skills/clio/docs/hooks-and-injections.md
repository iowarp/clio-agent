---
title: "Hooks and context injections"
description: "Run deterministic scripts on lifecycle events and dynamically inject workspace context into agent turns."
source: https://clio.iowarp.ai/docs/hooks-and-injections/
---

# Hooks and context injections

Run deterministic scripts on lifecycle events and dynamically inject workspace context into agent turns.

CLIO exposes two extension points for labs and power users who want deterministic guardrails or automatic workspace context on every turn: **hooks** and **context injections**.

## Lifecycle hooks

A **hook** is a command or script that CLIO runs at defined lifecycle points:

| Event | When it fires | Typical use |
| --- | --- | --- |
| `SessionStart` / `SessionEnd` | When a session opens or closes | Load environment metadata, archive logs |
| `UserPromptSubmit` / `UserPromptExpansion` | Before a prompt reaches the model | Validate or enrich user requests |
| `PreToolUse` | Before a tool executes | Block forbidden paths, enforce lab naming/safety rules |
| `PostToolUse` | After a tool returns | Run a linter, record an audit entry, check outputs |
| `PreCompact` | Before long history is compacted | Preserve critical state |
| `Stop` / `SubagentStop` | When a turn or subagent finishes | Verify deliverables or trigger notifications |

A `PreToolUse` hook can approve, deny (with a message returned to the agent), or defer a tool call to you for interactive approval. This page is about programs CLIO starts for an event, configured in your workspace's `.clio/hooks.json` or in a plugin's `hooks/hooks.json`. A hook written in Python, with a question of its own or a change to a call, is a [behavior of a plugin](docs/plugins/behaviors.md).

## Context injections

**Injections** let core CLIO and installed plugins attach structured, up-to-date context to an agent's prompt without hardcoding prose into system instructions — for example active workspace files, connected cluster profiles, or available flows.

A plugin file declares one as a [reminder](docs/plugins/commands-and-skills.md#reminders). A plugin package can have them in `ai.iowarp.clio/injections`. Both are sandboxed Jinja templates, so a text appears only when it is relevant to the current turn.

## Next steps

- [Security and the OS sandbox](docs/security-and-sandbox.md): Combine hooks with declarative permission rules and write confinement.
- [Add a behavior](docs/plugins/behaviors.md): Write a hook in Python, in a plugin: ask first, refuse, change or add.
