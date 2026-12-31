---
title: "Hooks and context injections"
description: "Run deterministic scripts on lifecycle events and dynamically inject workspace context into agent turns."
source: https://clio.iowarp.ai/docs/hooks-and-injections/
---

# Hooks and context injections

Run deterministic scripts on lifecycle events and dynamically inject workspace context into agent turns.

CLIO exposes two extension points for labs and power users who want deterministic guardrails or automatic workspace context on every turn: **hooks** and **context injections**.

## Lifecycle hooks

A **hook** is a program that CLIO starts at a moment of the agent's work. It reads what is about to happen as JSON and can answer:

| Event | When it fires | What the program can answer |
|---|---|---|
| `SessionStart` | A conversation is created | `additionalContext` |
| `SessionFork` | Before a fork or rewind | `deny`, `ask` |
| `SessionEnd` | A conversation is closed | Nothing: it looks on |
| `UserPromptSubmit` | A message is accepted, before anything is added to it | `deny`, `ask`, `defer`, `additionalContext` |
| `UserPromptExpansion` | A command became its prompt | `deny`, `ask`, `additionalContext` |
| `TurnStart` | Before the prompt and tools of the turn are built | `additionalContext` |
| `BeforeModel` | Every model request | `deny`, `synthesize` with `llm_response`, `modify` with `model_override`, `modify` with `request_patch` |
| `AfterModel` | Every reply, before it is shown or recorded | `llm_response` |
| `ModelFailed` | A request failed after the provider's own retries | Nothing: it looks on |
| `PreToolUse` | Every tool call | `deny`, `ask`, `defer`, `modify` with `input`, `synthesize` with `result` |
| `PostToolUse` | Every result, raised errors included | `deny`, which the agent reads as an objection, `updatedToolOutput`, `additionalContext` |
| `StepEnd` | A step is recorded, before the next request | `additionalContext` |
| `PreCompact` | Before a compaction | `deny`, `additionalContext` |
| `PostCompact` | After a compaction succeeded or failed | `additionalContext` |
| `SubagentStart` | Before a child starts | `deny`, `ask`, `additionalContext` |
| `SubagentStop` | A child finished, before its caller reads the answer | `deny`, which sends the subagent back, `updatedToolOutput`, `additionalContext` |
| `Stop` | The agent wants to end the turn | `deny`, which sends the agent back to work, `defer` |
| `Answer` | The final answer, before it is saved | `updatedAnswer`, `note`, `check` |
| `TurnSettled` | After the turn is published | Nothing: it looks on |

`deny` refuses, and the agent reads the reason. `ask` puts a question to you. `defer` holds the work until somebody answers, from any client. `modify` replaces what the event carries, and `synthesize` answers in its place.

You configure these programs in your workspace's `.clio/hooks.json`, or a plugin brings them in its `hooks/hooks.json`. An entry names the events, the tools it is for and the program:

```json title=".clio/hooks.json"
{
  "hooks": [
    {
      "id": "secret-scanner",
      "on": ["PreToolUse"],
      "match": { "tool": "fs_write_file" },
      "run": { "type": "command", "command": "/usr/bin/python3", "args": ["/opt/hooks/scan.py"] },
      "failClosed": true
    }
  ]
}
```

The program runs in the conversation's sandbox. When it exits with 0, CLIO reads its answer from what it printed, such as `{"decision": "deny", "reason": "The file holds a key."}`. When it exits with 2, that is a refusal, with what it wrote to its error output as the reason. With `failClosed`, a program that fails stops what it was asked about. The [full description](https://github.com/iowarp/clio-agent/blob/develop/docs/HOOKS.md) has every field of the event and the answer.

A hook written in Python, with a question of its own or a change to a call, is a [behavior of a plugin](docs/plugins/behaviors.md).

## Context injections

**Injections** let core CLIO and installed plugins attach structured, up-to-date context to an agent's prompt without hardcoding prose into system instructions — for example active workspace files, connected cluster profiles, or available flows.

A plugin file declares one as a [reminder](docs/plugins/commands-and-skills.md#reminders). A plugin package can have them in `ai.iowarp.clio/injections`. Both are sandboxed Jinja templates, so a text appears only when it is relevant to the current turn.

## Next steps

- [Security and the OS sandbox](docs/security-and-sandbox.md): Combine hooks with declarative permission rules and write confinement.
- [Add a behavior](docs/plugins/behaviors.md): Write a hook in Python, in a plugin: ask first, refuse, change or add.
