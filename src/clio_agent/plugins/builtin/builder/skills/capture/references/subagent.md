# Subagent

Work handed to a specialist with its own instructions: a reviewer, a checker, a reader. It runs
as its own conversation with its own prompt and plugins, and returns a report. Load
`examples/lab-checks/plugin.py`.

| Field of `Subagent(...)` | Meaning |
| --- | --- |
| first | How it is started: `spawn_agent_task(agent="<id>")`, `ctx.call("<id>")` |
| `prompt` | Its instructions as text, or `PromptFile("prompts/reviewer.md")` |
| `description` | When to use it and what to give it; the delegating agent reads this |
| `plugins` | Plugins it carries besides `core` and its own plugin |
| `tools` | Optional: the only tools it may call besides `core`'s. Each comes from its plugins |
| `prefers` | `Prefers(role="...")` for a role of the person's Fleet settings, or a model |
| `effects` | `Effects.read`: it only reads |

Write its prompt as you would brief a capable colleague: what to look at, what to report, in
what form, and what not to do.
