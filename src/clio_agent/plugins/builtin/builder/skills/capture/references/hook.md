# Behavior

Something CLIO does by itself at a moment of the work: refuse, ask first, add, change, check. A
rule that must hold ("never write to raw/", "ask me before sudo") is a behavior; advice is
`instructions`. Load `examples/ask_first.py`.

```text
@hook(On.tool_call, title="Ask before deleting files", tools=[shell.tools.shell_bash],
      may=[Power.ask], fail_closed=True)
def confirm_delete(ev):
    """What it does, for the person."""
```

- `may` lists the powers it uses. The card shows them, and an action it does not list is
  refused.
- `tools` limits it to some tools: a tool of a marketplace
  (`from clio.marketplace.default import shell, workspace`), a name, or a regular expression
  over the whole name (`r"fs_(write|edit)_file"`). Make it exactly as wide as the rule: one that
  asks too often gets in the way every day.
- `fail_closed=True` when a mistake in the code must stop the call rather than let it go on.
- It may be `async`, and take `host: PluginHost`. `None` lets things be.

It returns `hook.ask(question)`, `hook.ask(question, options=["Once", "No"], approves=["Once"])`,
`hook.deny(reason)` (the agent reads the reason: say what to do instead), `hook.change(...)`,
`hook.answer(value)`, `hook.add(text)`, `hook.note(text)`, `hook.check(passed, text)`,
`hook.revise(text, reason)`, `hook.finish(reason)`, `hook.follow_up(text)`, `hook.again(reason)`,
`hook.route("provider/model")` or `hook.compact()`, and each needs the power of its name.

| `On.` | When | Powers there |
| --- | --- | --- |
| `session_start` | A conversation is created | `add` |
| `session_fork` | Before a fork or rewind | `deny`, `ask` |
| `session_end` | A conversation is closed | it only looks |
| `prompt_submit` | A message is accepted, before anything is added to it | `deny`, `ask`, `change`, `answer`, `add` |
| `prompt_expansion` | A command became its prompt | `deny`, `ask`, `change`, `add` |
| `turn_start` | Before the prompt and tools of the turn are built | `change`, `add` |
| `before_model` | Every model request | `deny`, `change`, `answer`, `route` |
| `after_model` | Every reply, before it is shown or recorded | `change`, `again` |
| `model_failed` | A request failed after the provider's own retries | `route`, `again` |
| `tool_call` | Every tool call | `deny`, `ask`, `change`, `answer` |
| `tool_result` | Every result, raised errors included | `change`, `add` |
| `step_end` | A step is recorded, before the next request | `add`, `compact`, `finish` |
| `pre_compact` | Before a compaction | `deny`, `change`, `add` |
| `post_compact` | After a compaction succeeded or failed | `add` |
| `subagent_start` | Before a child starts | `deny`, `ask`, `change`, `add` |
| `subagent_stop` | A child finished, before its caller reads the answer | `deny`, `change`, `add` |
| `stop` | The agent wants to end the turn | `deny` |
| `answer` | The final answer, before it is saved | `note`, `check`, `revise` |
| `turn_settled` | After the turn is published | `follow_up` |

The event `ev` has `ev.tool` and `ev.arguments` on `tool_call`, with `ev.result` and
`ev.is_error` on `tool_result`; `ev.text` on `prompt_submit` and `after_model`; `ev.answer` on
`answer` and `stop`; `ev.view` on `before_model`. `hook.change` names what it replaces:
`arguments=`, `result=`, `text=`, `tools=`, `view=ev.view.map_text(lambda text: ...)`. A behavior that hides something from the model is on
`before_model`, which is every request.

The names of file tools: `fs_read_file`, `fs_write_file`, `fs_edit_file`, whose path is
`ev.arguments["path"]`. Commands are `shell_bash`, with `ev.arguments["command"]`; a rule
about files that a command could also break needs both.
