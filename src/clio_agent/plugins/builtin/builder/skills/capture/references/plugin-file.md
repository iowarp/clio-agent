# The plugin file

`plugin.py` holds one class. It lists what the plugin brings; everything else in the file is
free Python.

```text
class LabChecks(Plugin):          # its id is lab-checks
    """One sentence: what it does for the person."""     shown on its card
    title = "Lab checks"          # when the class name does not read well
    tools = [...]                 # and the other lists below
```

| List | Holds | Reference |
| --- | --- | --- |
| `tabs`, `viewers`, `data` | `Tab`, `Viewer`, `@view_data` functions | `view.md` |
| `mentions` | `Mention(...)`: what `@` can name | `mention.md` |
| `tools` | `@tool` functions | `tool.md` |
| `hooks` | `@hook` functions: behaviors | `hook.md` |
| `commands` | `@command` functions | `command.md` |
| `skills` | `Skill.dir("skills/x")`, `Skill.text(name, description, text)` | `skill.md` |
| `instructions` | Text in every request | `instructions.md` |
| `reminders` | `Reminder(name, On.turn_start, text)` | `instructions.md` |
| `subagents`, `flows` | `Subagent(...)`, `Flow` classes | `subagent.md`, `flow.md` |
| `mcp` | `McpServer.http(...)`, `McpServer.stdio(...)` | `app.md`, `connection.md` |
| `settings` | `Setting("limit", "Most rows", 20)`, read with `await host.settings.get("limit")` | |
| `roles`, `sign_ins`, `network`, `capabilities`, `requirements`, `npm_requirements`, `runtimes` | What its code reaches | `access.md` |
| `requires` | Plugins it needs: `["pdf"]`, or `from clio.marketplace.default import pdf` and `[pdf]` | |

## The class is read, not run

- A value in a list is written out: a literal, a call such as `Tab(...)`, or a name the file
  binds once to one of these or to a decorated function. No loops, conditions, comprehensions
  or helper functions there, nor in the arguments of a decorator.
- Every decorated function is in its list, defined at the top level, once.
- A word of a fixed set is a name: `Power.ask`, `On.tool_call`, `Capability.records`,
  `Action.allow`. Its text is refused.
- An attribute the class does not know is a mistake. One of your own starts with `_`.
- Paths start at the folder of `plugin.py`. Its own modules are imported with `from .x import y`.

## What its code can use

The standard library, `requirements`, `clio` and its own files. All it does with CLIO goes
through a parameter annotated `PluginHost`, whose name is up to you and which is no argument of
the tool. Nothing kept in a module's variables lasts: state goes in `host.records`.

```text
await host.records.append("note", {"text": text})        # this conversation's; never edited
page = await host.records.query("note")                  # in the order written: record.body
await host.records.query("note", scope=RecordScope.workspace)      # from clio.host; what agents
                                                         # share: `references/records.md`
await host.calls.query(tool="shell_bash")                # .arguments, .result of each call
await host.artifacts.query(kind="figure"); await host.artifacts.read(row.ref)
await host.tools.call("fs_read_file", {...})             # asks as the agent's own call would
await host.questions.ask("Which one?", options=["a", "b"])
await host.models.complete("summary", text)              # a role of the class; .text
await host.web.request(url, sign_in="tracker")           # .status, .json(), .text
host.session.workspace; await host.paths.data()          # a folder of its own that stays
```

`capabilities` lists each one used (`[Capability.records]`); a missing one is a finding. A data
function reads its plugin's own records and the open file without listing them. List `records`
and nothing wider for a plugin that keeps things of its own: `calls`, `context`, `tasks`,
`artifacts` and `session` let it read the conversation, and the card says so.
