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
- `fail_closed=True` when a mistake in the code must count, at the points below, rather than let
  the work go on. One that may `deny` says `True` or `False`. `timeout=5` is the most seconds one run may take; without it there is no limit.
- It may be `async`, and take `host: PluginHost`. `None` lets things be.

It returns `hook.ask(question)`, `hook.ask(question, options=["Once", "No"], approves=["Once"])`,
`hook.deny(reason)` (the agent reads the reason: say what to do instead), `hook.change(...)`,
`hook.answer(value)`, `hook.add(text)`, `hook.note(text)`, `hook.check(passed, text)`,
`hook.revise(text, reason)`, `hook.finish(reason)`, `hook.follow_up(text)`, `hook.again(reason)`,
`hook.route("provider/model")` or `hook.compact()`, and each needs the power of its name.

<!-- hooks: builder -->

| `On.` | When | Powers | `hook.change` | In `ev` |
|---|---|---|---|---|
| `session_start` | A conversation is created | `add` |  | `workspace_id`, `parent_session_id`, `agent`, `mode` |
| `session_fork` | Before a fork or rewind | `deny`, `ask` |  | `kind`, `message_id`, `keeps` |
| `session_end` | A conversation is closed | it only looks |  | `workspace_id` |
| `prompt_submit` | A message is accepted, before anything is added to it | `deny`, `ask`, `change`, `answer`, `add` | `text` | `text`, `source`, `during_turn` |
| `prompt_expansion` | A command became its prompt | `deny`, `ask`, `change`, `add` | `text` | `text`, `command_name`, `command_args` |
| `turn_start` | Before the prompt and tools of the turn are built | `change`, `add` | `tools` | `text`, `message_id`, `source`, `tools` |
| `before_model` | Every model request | `deny`, `change`, `answer`, `route` | `view`, `params` | `view`, `purpose`, `model`, `previous_model`, `effort`, `params` |
| `after_model` | Every reply, before it is shown or recorded | `change`, `again` | `text`, `calls` | `text`, `thinking`, `calls`, `purpose`, `model`, `synthetic`, `view`, `params` |
| `model_failed` | A request failed after the provider's own retries | `route`, `again` |  | `purpose`, `model`, `reason`, `message`, `attempts` |
| `tool_call` | Every tool call | `deny`, `ask`, `change`, `answer` | `arguments` | `tool`, `arguments`, `call`, `read_only`, `destructive`, `open_world`, `origin`, `changeable` |
| `tool_result` | Every result, raised errors included | `change`, `add` | `result`, `failed` | `tool`, `arguments`, `call`, `read_only`, `destructive`, `open_world`, `origin`, `output`, `is_error`, `synthetic` |
| `step_end` | A step is recorded, before the next request | `add`, `compact`, `finish` |  | `text`, `thinking`, `calls`, `context` |
| `pre_compact` | Before a compaction | `deny`, `change`, `add` | `focus`, `keep`, `summary` | `messages`, `previous_summary`, `tokens`, `reason`, `focus`, `keep`, `summary` |
| `post_compact` | After a compaction succeeded or failed | `add` |  | `reason`, `error`, `summary`, `before`, `after` |
| `subagent_start` | Before a child starts | `deny`, `ask`, `change`, `add` | `task` | `subagent`, `task`, `task_id` |
| `subagent_stop` | A child finished, before its caller reads the answer | `deny`, `change`, `add` | `result` | `subagent`, `task`, `task_id`, `output`, `status`, `sent_back` |
| `stop` | The agent wants to end the turn | `deny` |  | `answer`, `agent_ref`, `message`, `sent_back` |
| `answer` | The final answer, before it is saved | `note`, `check`, `revise` |  | `answer`, `agent_id`, `agent_ref` |
| `turn_settled` | After the turn is published | `follow_up` |  | `answer`, `status`, `source`, `plugin_turns` |

<!-- /hooks -->

Every event also has `ev.session_id`, `ev.turn_id` and `ev.cwd`. `hook.change` replaces by name:

<!-- hooks: changes -->

- `arguments=`: The arguments of a tool call.
- `text=`: The text of a message, a command's prompt or a model's reply.
- `result=`: The result of a tool call, or the answer of a subagent.
- `failed=`: `True` marks a tool call as failed.
- `view=`: What the model sees (`ModelView`).
- `params=`: The settings of the request, such as `temperature`.
- `calls=`: The ids of the tool calls of a reply that stay; the others are dropped.
- `task=`: A subagent's task.
- `tools=`: The names of the tools the turn has; the others are left out.
- `focus=`: What a compaction's summary should be about.
- `keep=`: The ids of the records a compaction keeps word for word.
- `summary=`: The summary itself, in place of one a model writes.

<!-- /hooks -->

`hook.change(view=ev.view.map_text(lambda text: ...))` hides something from the model: that is on
`before_model`, which is every request. On `turn_start`, `hook.add(text, section="House rules")`
makes a section of the prompt. State between two runs goes in `host.records`: a variable of the
module does not last.

What a behavior with `fail_closed=True` does when it fails:

<!-- hooks: failing -->

- What was asked about does not happen: `session_fork`, `prompt_submit`, `prompt_expansion`, `turn_start`, `before_model`, `tool_call`, `pre_compact`, `subagent_start`.
- It has happened already, so the agent reads that the content was withheld: `after_model`, `tool_result`, `subagent_stop`.
- There is nothing to stop, and the work goes on: `session_start`, `model_failed`, `step_end`, `post_compact`, `stop`, `answer`, `turn_settled`.

<!-- /hooks -->

The names of file tools: `fs_read_file`, `fs_write_file`, `fs_edit_file`, whose path is
`ev.arguments["path"]`. Commands are `shell_bash`, with `ev.arguments["command"]`; a rule
about files that a command could also break needs both.
