# Plugin hooks plan: changing how the agent works

A plugin should be able to change how the agent works at every step of its loop: what the person's message becomes, what the model sees, which model answers, what a tool is called with, what its result says, how the context is compacted, and when the turn ends. A person who does not write code should always be able to tell what a plugin can touch, what it did, and how to stop it.

Four ideas carry the design:

1. **Points.** Every step of the loop is a named point with a typed payload and a fixed list of actions a hook may take there.
2. **Powers.** A hook declares the actions it uses. An action it did not declare is refused.
3. **Shape, then judge.** Hooks that change things run first. Hooks that refuse or ask see the final result, and CLIO's own checks judge it after them.
4. **Plain language.** Everything a person reads about a plugin is written by CLIO from what it declares and CLIO enforces.

It is finished when the pi extensions under Acceptance run as CLIO plugins with the same behaviour.

This is one of three plans that make one change:

- `plugin-hooks-plan.md` (this one): what a hook or command can do, `PluginHost`, the worker process, the plugin card and the words the interface uses.
- `plugin-files-plan.md`: how a plugin is written, loaded, trusted and shared.
- `plugin-views-plan.md`: tabs and file viewers.

File names are those of clio-agent `develop` at `b967f953e` (Dec 29, 2026). This is also the contract for the `hooks` module of the rework (`plans/rework/00-architecture.md`). Where the rework has already built a module, the classes here go in that module.

## What is wrong today

Run at clio-agent `develop` `b7f52a84d` (Dec 27, 2026). None of the code behind these findings has changed at `b967f953e`.

| Finding | Where | Effect |
| --- | --- | --- |
| A hook that returns `ask` does not ask. On the real gate, in a session on `bypass`, `rm -rf x` with an `ask` hook came back `allow`. | `gact/permission_gate.py` handles deny, defer, modify and synthesize, never ask | A guard that wants the person's word is ignored |
| Read-only tools never reach a `tool_call` hook. A `deny` hook on `fs_read_file` was never called. | The read branch returns before the dispatch in the same file | No plugin can stop a read of `.env` |
| CLIO's built-in tools and plugins' Python tools skip the gate's hooks unless declared `outside=True`. | `native_gate` in `gact/runtime/tool_permission_layers.py` | A hook on every tool sees only some of them |
| The network refusal, the "outside the sandbox" ask and the Spotter clearance judge the arguments the agent wrote. A rewrite is applied after them. | Order of the checks in `permission_gate.py` | A rewritten call carries arguments those checks never saw |
| Rewriting a model request breaks once the agent has used a tool. Returning the messages unchanged raises `TypeError: tool messages may only contain ToolResultPart objects`. | `_patched_request` in `lm/hooked_lm.py` rebuilds every message as plain text | Context rewriting cannot work in a real turn |
| A route to another model is never followed. | Nothing calls `install_model_route_resolver` | `model_override` always falls back to the default model |
| `@hook`'s documented return forms reach only allow, deny and replacing a result. `modify` and `synthesize` are refused as unknown. `request_patch` and `model_override` are dropped. | `decision_from` in `gact/hooks/plugin_hooks.py` | The engine's powers are not part of the plugin contract |
| Context returned on a tool call, a prompt, a session start or a compaction is dropped. | Only `tool_result`, `prompt_expansion` and `stop` read `additional_context` | A documented effect that does nothing |
| Two hooks that change one call block it. Two that change one result: the first wins. | `HookOutcome.merge` in `gact/hooks/wire.py` | Plugins cannot be stacked |
| `tool_batch` fires once, at the end of the turn, with tool names only. | `gact/turn_finalize.py` | No hook runs between steps |
| `/v1/hooks` and the capabilities report omit plugin hooks. | `HookDispatcher.inspect` and `metadata` | The person cannot see what is running |
| A plugin's Python hook runs inside the server process. | `PythonHookAdapter` | It cannot be stopped, and a crash in native code takes the server down |

## Points

`On` keeps its released names. New points are marked. Payloads are frozen value objects with typed fields, and `ev.payload` stays for hooks already written against it.

| Point | When | Actions a hook may take |
| --- | --- | --- |
| `session_start` | A conversation is created | add context |
| `session_fork` (new) | Before a fork or rewind | refuse, ask |
| `session_end` | A conversation is closed | none |
| `prompt_submit` | A message is accepted, before anything is added to it | refuse, ask, change the text, answer without the model, add context |
| `prompt_expansion` | A command became its prompt | refuse, ask, change the text, add context |
| `turn_start` (new) | Before the prompt and tools of the turn are built | add prompt sections, narrow the tools, add context |
| `before_model` | Every model request | refuse, route, change the view, change parameters, answer |
| `after_model` | Every reply, before it is shown or recorded | change the text, drop tool calls, try again |
| `model_failed` (new) | A request failed after the provider's own retries | try again, route |
| `tool_call` | Every tool call | refuse, ask, change the arguments, answer in the tool's place |
| `tool_result` | Every result, raised errors included | change the result, mark it failed, add context |
| `step_end` (new) | A step is recorded, before the next request | add context, compact, end the turn |
| `pre_compact` | Before a compaction | refuse, set the focus, set what is kept, supply the summary, add context |
| `post_compact` (new) | After a compaction succeeded or failed | add context |
| `subagent_start` | Before a child starts | refuse, ask, change the task, add context |
| `subagent_stop` | A child finished, before its caller reads the answer | send it back, change the result, add context |
| `stop` | The agent wants to end the turn | send it back to work |
| `answer` | The final answer, before it is saved | note, check, revise |
| `turn_settled` (new) | After the turn is published | start another turn |

`tool_batch` keeps loading and is `step_end`. The documented `SemanticEvent` of `hooks.json` stays, for observing only.

Where each fires, and what its payload carries beyond the obvious:

- **`prompt_submit`** fires when the message is admitted, on the text the person typed, and also for a message sent while a turn runs. `ev.source` is `person`, `script`, `schedule`, `parent` or `plugin`.
- **`turn_start`** fires before `_Loop` is built in `clio_react.py`, which is where the system prompt, tool list and cache settings are fixed. What a hook adds or narrows there is delivered the way a plugin change is delivered today (`gact/agents/prompt_basis.py`, `docs/design/sdk/plugin-change-delivery.md`): changed in place, which breaks the provider's prompt cache from there; changed at the next compaction; or stated in a note while the cached prompt and tools stay as they are. The note is the default when nobody is there, as in a script, and a script can choose another with a run setting. A hook whose output is the same as last turn changes nothing, so it costs nothing. A narrowed tool list also filters `_listed_tools` and `call_refusal`, so a tool loaded during the turn does not come back. It carries the id of the message that began the turn.
- **`before_model`** carries `purpose` (`agent`, `compaction`, `answer`, `memory`, `title` or a role's name), the current and previous model, and the thinking level. A route is settled first and the view is built for that model, because media, cache keys and tool format depend on it. A hook that declares `change` runs for every purpose unless it narrows with `purposes=`, so a redaction covers compaction too. Other hooks run on `agent` unless they name more.
- **`after_model`**: a hook that may change a reply says how the reply is shown while it runs, with `shows=`. `shows=Shows.after`, the default and the only choice with `fail_closed=True`, holds the reply until the hook has run; the turn says "Checking the reply with `<plugin>`". `shows=Shows.live` streams the reply as it comes and replaces it with the changed one; the turn then says what was replaced. The first protects what the person sees. The second protects only what is recorded and sent on, and the card says which: "**Can change** the agent's replies before you see them" or "**Can change** the agent's replies after you have seen them".
- **`tool_call`** and **`tool_result`** fire once per call in one place that the loop, `run_code` scripts, flows, views and MCP tools all go through.
- **`step_end`** carries the reply's text and thinking, each call with its arguments, result, status and call reference, and the context's size and limit in tokens.
- **`pre_compact`** carries the messages to be summarized, the previous summary, the token count and the reason (`asked`, `threshold` or `overflow`). A compaction for `overflow` can be shaped but not refused.
- **`session_fork`** carries the id of the message it starts from, the same id `turn_start` gave, and how much of that turn stays: `whole`, `part` or `none`.

## Actions

A hook returns `None`, one action or a list of them, and may be `async`.

```python
from clio import On, Power, hook
from clio.marketplace.default import shell

@hook(On.tool_call, title="Ask before deleting files", tools=[shell.tools.shell_bash], may=[Power.ask])
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")

@hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
def hide_patient_ids(ev):
    """Replaces patient ids before a message is sent to a model."""
    return hook.change(view=ev.view.map_text(lambda text: PATIENT.sub("[id]", text)))
```

| Function | Meaning |
| --- | --- |
| `hook.deny(reason)` | Refuse. The agent reads the reason. On `stop` and `subagent_stop` it goes back to work on it. |
| `hook.ask(question, options=, always=False, unattended=Unattended.allow)` | Put it to the person |
| `hook.change(**fields)` | Replace named fields: `arguments`, `text`, `result`, `view`, `params`, `task`, `tools`, `focus`, `keep`, `summary` |
| `hook.answer(value)` | Stand in for the tool, the model or the whole turn |
| `hook.add(text)` | Context the agent reads, attributed to the plugin |
| `hook.route(model)`, `hook.again(reason="")` | Send this request to another model, or repeat it |
| `hook.compact(focus="")`, `hook.finish(reason)` | Compact now, or end the turn after this step |
| `hook.follow_up(text)` | Start another turn with this text, after this one has settled |
| `hook.note(text)`, `hook.check(passed, text)`, `hook.revise(text, reason)` | On `answer`, as today |

`hook.allow(context)`, `hook.replace(output)`, the mapping form and raising `PermissionError` keep their released meaning.

A turn a plugin starts has `ev.source == "plugin"`, its own tools from `turn_start`, and the line "Lab Safety started this turn". The person's Stop also ends what would follow, until the person writes again. How many turns in a row a plugin may start is a setting, with 5 as its suggested value; past it the person is asked.

An action the point does not accept is refused when the plugin is checked and again when the hook runs. Nothing a hook returns is ignored without a reason.

### Several hooks on one point

A point runs in two passes.

Whoever may refuse or ask is asked again when the event changed after it ran, whoever changed it ([HOOKS.md](../../../HOOKS.md#several-hooks-on-one-point)).

1. **Shape.** Hooks that declare `change`, `answer`, `route` or `again` run in the resolved order: child to parent, then `before` and `after`. Each receives the payload as the one before left it. `answer` ends this pass. The last `route` wins, and the trace names the ones it replaced.
2. **Judge.** Every other hook, including one written before `may=` existed, runs on the final payload, whether it was changed, answered or untouched. An administrator's hooks run last and always run. `deny` ends the pass. Every `ask` is collected, and the person is asked once.

CLIO's own checks follow.

### The model's view

`ev.view` is the typed request: messages whose parts keep their kind (text, thinking, tool call, tool result, media), each with the id of its context record. It is edited with `map_text(fn)`, `drop(ids)`, `replace(id, text)` and `append(role, text)`.

- Dropping a tool call drops its result, and the reverse. A view a provider would reject cannot be built.
- The system prompt and tool list are read-only here. They are shaped at `turn_start` and stay stable for the turn.
- The change applies to that request only. The trace stores the operations, so the request can be reproduced.
- To change the conversation itself, a hook calls `host.context.retire(ids)` or `host.context.replace(id, text)`. These are the store's own context operations: the original stays in clio-core and the view starts from the result.
- Changing an earlier message breaks the provider's prompt cache from there on. The trace records where. A provider that keeps the conversation on its side restarts it with its `prefix_mismatch` reason.

### Replacing one tool

```python
@tool(replaces="workspace.fs_read_file")
async def fs_read_file(path: str, host: PluginHost): ...
```

The agent sees one tool under the original name, and `host.tools.original(arguments)` calls the one it replaced. A replacement keeps the permission class of the original: it cannot declare itself read-only, or allowed by default, when the original was not. Two plugins replacing one tool is an error that names both.

### Commands that do something

Today only a built-in plugin's command can run code. A plugin's command may now name a function of the plugin:

```python
@command("read-log", title="Show which files were read")
async def read_log(args: str, host: PluginHost):
    return command.note(await recent_reads(host))
```

It returns a note shown in the conversation, a draft for the message box, or a prompt that starts a turn. It runs where the plugin's hooks run and counts as an executable part when the plugin is trusted.

### PluginHost

A tool, hook, command or data function that has a parameter annotated `PluginHost` receives one. The parameter is not part of a tool's schema. It is how a plugin's code reaches CLIO, and the only way. The name is `PluginHost` because `clio.Host` already means a network host.

| Capability | What it gives |
| --- | --- |
| `session` | Read-only: `id`, `root_id`, `fork_origin`, `workspace`, `owner`, `is_unattended`. `status(text)` shows one line beside the message box, with the plugin's name, until it is replaced or cleared. |
| `context` | `size()`, `view()`, `retire(ids)`, `replace(id, text)`, `compact(focus)` |
| `records` | The plugin's own records, kept in clio-core: `append(kind, body)`, `query(kind, scope=, where=)`, `tail(kind, scope=)`. The scope is the conversation, its tree or the workspace. |
| `calls` | Read-only: `resolve(ref)` and `turn_calls()`, with the original and final arguments, the result and the status |
| `tools` | `call(name, arguments)`, through the same behaviors and permissions as the agent's calls, `listed()`, and `original(arguments)` for a tool that replaces another |
| `processes` | `run(argv, cwd=, env=, stdin=)` and `start(argv, ...)`, inside the conversation's fence |
| `questions` | `ask(question)` returns an `Answer`: the choice, the comment, and `answered_by` (`person`, `parent` or `policy`). It works with no turn running, as at `session_fork` and `turn_settled`. With nobody there it returns no choice, answered by `policy`. |
| `models` | `complete(role, request)` returns a `Completed`: the text or label, the model and its usage. The class lists its `roles` and suggests a model for each, and the person can choose another. |
| `artifacts` | `register(path, role=, produced_by=)`, `create(name, content, kind=)` and `transform(inputs, outputs, call=)` |
| `tasks` | `background(name, work)`, `query()`, `observe(task)`, `cancel(task)` |
| `settings`, `paths` | `get(key)`, and `scratch()` and `data()`, two folders of the plugin's own |
| `file` | In a viewer's data function only: the open file and its companions, with `read(start, length)` and a path the function can open |

This table is the contract, and this change builds these capabilities and no others. The rework adds more later. Where `plans/rework/sdk.md` differs from these three plans, the plans hold: capabilities come from the class, `session.status` and `paths.data` exist, and `native_tool` stays until the rework removes it.

- The plugin's class lists the capabilities its code uses. Using another raises `CapabilityNotGranted`, which names the capability and the plugin.
- Every method is `async` except the values of `session`. Every value a capability returns is a frozen type from `clio`: `ModelView`, `Record`, `CallRecord`, `Answer`, `Completed`, `ProcessResult`, `Artifact`, `TaskHandle`. None is a secret. A failure is a `HostError` with a reason.
- Each use is recorded with the plugin and, inside a call, with that call.
- `clio.testing.FakeHost` has all of it, with no server. Each fake passes the same tests as the real one.

## Security

### Powers

`may=` lists the actions a hook uses. `plugin check` and the plugin card read it without importing the plugin, as the files plan describes. A new version that adds a power, or a point it did not watch before, asks for trust again.

A Python hook without `may=` has the powers released hooks have: `deny`, `add`, `note`, `check`, `revise` and changing a result. A `hooks.json` entry is the person's or the administrator's own configuration and has every power `docs/HOOKS.md` documents.

Hooks written before this layer see reads only when their `tools` pattern names a read tool. A hook that declares `may=` sees every call it matches.

### What no hook can do

- Grant a permission, or lift a refusal by a rule, the person or an administrator's hook.
- Skip a check. After `tool_call`, the gate judges the final arguments from the start: read-only status, network, folders, sandbox, Spotter, rules, the tool's default and the approval mode. `capture_approval` binds to the final arguments.
- Hide a call from an administrator's hook, by changing it or by answering for it.
- See a credential, or the authorization headers of a request.
- See or answer a question CLIO asked the person, including a plugin's trust card.
- Keep a turn running after the person stopped it.
- Turn plugins or hooks on or off.

Changed arguments are validated against the tool's schema. An approval the person already gave does not carry over to arguments changed afterwards.

Some calls cannot be changed from outside: a call an outside agent makes through ACP, and the callers of the gate that take only a verdict (`code_mode/tool.py`, `storage/connect_tool.py`, `ndp_endpoint_tools.py`, `fleet/guard.py`, `connector_setup.py`, `builtin_boundary.py`). Each of the callers either runs the final arguments the gate returns or passes `changeable=False`, in which case `change` and `answer` refuse the call with `hook_change_unsupported`. For an outside agent, hooks see the calls it asks permission for.

### Where a plugin's code runs

A plugin's hooks, tools, commands and data functions run as this table says.

| Code from | Runs in |
| --- | --- |
| CLIO's built-in plugins and its pinned default marketplace | The server process |
| Any other plugin | A worker process |
| A script's own `Agent` class, and a `Plugin` class in the script's own file | The script |
| A `Plugin` class a script imports from a file | A worker process, as once it is installed |
| `hooks.json` and imported Claude Code plugins | A command inside the conversation's fence |

A flow, a peer's launcher and an `@host_call` function run in the server whatever plugin they are from. For a plugin outside the pinned marketplace the card then says "One part runs with your own access to this computer", names it, and every change to its code asks.

A worker is one process per plugin and conversation, started the way `run_code` kernels are (`gact/code_mode/kernels.py`), with a profile of its own:

- It runs in the environment the files plan makes for the plugin's `requirements`.
- It cannot read CLIO's vault, CLIO's own folders (configuration, state, trust records, other plugins' data) or the person's protected folders: by default their SSH, cloud and GnuPG keys, their Git and GitHub credentials and their browsers' profiles. The person and managed policy can add to that list. Everything else the person can read, it can read, because a plugin for science data reads data wherever it is. Managed policy can turn this round for a plugin or for all: then it reads only its own folder, the conversation's folders and what Python needs to start. Landlock allows and cannot deny, so on Linux the list is applied as an allow list of everything beside the protected folders.
- It writes the conversation's folders and the plugin's data folder.
- Tools marked `read_only` and data functions run in a second worker that writes nothing but the plugin's scratch folder, and the processes they start are held to the same. That is why CLIO can let a read-only tool run without asking. For a view opened outside a conversation, that worker belongs to the workspace, reads the plugin's folder and the open file with its companions, and its records are the workspace's.
- It reaches the hosts in the plugin's `network` list, applied with `restrict_child_hosts`, and none without one. The conversation's own network rules still apply.
- Its environment holds no token, key or plugin secret.

Where a machine has no working fence, or one that cannot confine reads, the plugin card says the plugin runs with the person's own access, and it runs only after they accept that.

Requests to a worker carry ids and run concurrently. Stop cancels the one call first and ends the process only when the call does not return. Calls a plugin makes through `PluginHost` do not fire that plugin's own hooks, so it cannot wait on itself. A worker may be restarted at any time, so state belongs in `host.records`. `plugin check` reports a hook that writes to a module global.

## The person

### The plugin card

One card describes a plugin wherever it appears: in the marketplace, when it is offered, when it asks for trust, when it updates, and in Settings.

> **Lab Safety** by Utah Materials Lab
>
> **Can see** your messages, the agent's replies, and the commands it runs
> **Can change** what is sent to the model
> **Can stop or question** the commands the agent runs
> **Goes online** nowhere
>
> It cannot approve anything for you, or read your passwords, your keys or CLIO's own files.
>
> *What the author says it does:* Hides patient ids. Asks before deleting files.
>
> [Add]  [Not now]  [See its code]

- CLIO writes the lines from the points, powers, tools, views, hosts, peers and runtimes the plugin declares. Titles and descriptions are shown apart, as the author's words.
- **Can see** follows from the points a hook is on, because a hook reads what passes there even when it changes nothing.
- A line appears only when CLIO enforces it. The plugin's MCP servers are held to the same `network` list and folders. When a part cannot be confined, the last line becomes "One part runs with your own access to this computer", and names the part.
- An update shows only the lines that changed.
- `plugin check` prints the card, so an author sees it while writing.

### Words

In the interface, a hook is a **behavior** and is shown by its title. `plugin check` requires a title for a hook that can ask, change, answer or route.

The words hook, payload, event, matcher, manifest, MCP, A2UI, fail closed and capability do not appear in the interface outside **Technical details**. That includes the places that use them now in the marketplace, Settings and the agent panel. A test over the interface's text enforces it.

### Being asked

`hook.ask` uses the permission card. It shows the plugin's name, its question, the final call or text, and what was changed.

- `options` lists the answers, and `approves=` names the ones that mean yes. Without them the answers are Yes and No. The person can add a comment the agent reads.
- A person's Yes on a tool call also answers the ordinary approval question for that exact call, so they are not asked twice. Folder access, running outside the sandbox and trusting code are still asked.
- A question from a subagent reaches the person through its parent.
- On the `bypass` approval mode and in a script's run the run's setting `trust.unattended` answers (yes by default, recorded). `always=True` asks on `bypass` all the same, and `unattended=Unattended.deny` refuses in a script's run. Neither can make the answer looser.
- A `defer` from `hooks.json` keeps its meaning: it asks on every mode, waits on a durable Question, and is refused if nobody answers within `hooks.defer_timeout`.

### What happened

When a behavior acts, the turn says so in one sentence, with before and after one click away:

> Lab Safety asked before deleting `run_04/`. You said yes.
> Lab Safety replaced 3 pieces of text before your message was sent.

The call ledger keeps the original arguments, the final arguments and the hooks between them, so provenance shows what ran and why.

**Plugin activity** is a panel of the conversation: the plugins in use, what each did here, and their behaviors in run order. `GET /v1/hooks?session_id=` returns the same list, plugin and script hooks included. "Why did you change my command?" is answered from this record, through `guide`.

### On, Watch, Off

The person sets this for a conversation, a plugin or one behavior:

| Mode | Effect |
| --- | --- |
| **On** | It acts |
| **Watch** | It runs, nothing it returns is applied, and the turn shows what it would have done. For trying one out. |
| **Off** | It does not run. For one that breaks the agent, or that the person does not want. |

- While anything is on Watch or Off for the whole conversation, the header says so.
- `clio-agent serve --hooks off` and `CLIO_HOOKS=off` start a server that a hook prevents from working. `ClioOptions(hooks="watch")` does the same for a script.
- An administrator's hooks ignore all of this.
- Only the person can change it. No tool, hook, plugin or view can.

## Failures

| Reason | Meaning |
| --- | --- |
| `hook_raised` | Its code raised something other than `PermissionError` |
| `hook_worker_died` | Its process ended |
| `hook_result_invalid` | It returned something that is not an action |
| `hook_action_unsupported` | The point does not accept the action |
| `hook_power_not_declared` | The action is missing from `may=` |
| `hook_change_invalid` | The changed arguments, result or view do not validate |
| `hook_change_unsupported` | This call cannot be changed |
| `hook_route_unavailable` | The model is not connected or not known |
| `hook_timed_out` | It passed the time limit it declared |
| `script_hooks_offline` | Its script is not running, as today |

`fail_closed=False`, the default, skips the hook and keeps the original value. `fail_closed=True` stops the operation. On `tool_result` and `after_model`, where the effect already ran, the agent reads that the content was withheld and why. `plugin check` asks the author to choose when a hook can change a prompt, a view, arguments or a result.

The first failure of a behavior in a conversation shows a notice with its title, the reason in plain words, **Turn it off** and **Open the plugin**. Later ones are counted on that notice.

A hook has no time limit unless it declares `timeout=`. While one runs, the turn shows what it is waiting for, with Stop. `hooks.json` commands keep the limit in their entry.

## Classes

```
hooks/
  __init__.py      front door: HookDispatcher, HookPoint, HookOutcome, HookFailure, HookMode
  _points.py       HookPoint and the table of points
  _events.py       one payload dataclass per point
  _actions.py      the actions, and the parser for released return forms
  _view.py         ModelView and its operations
  _chain.py        HookChain
  _dispatcher.py   HookDispatcher
  _transports.py   HookTransport: InProcess, Worker, Script, Command
  _worker.py       PluginWorker, with worker_main.py which runs in it
  _claude_code.py  the Claude Code dialect
  _mode.py         HookMode and its storage on the session
  _record.py       HookRecord: trace, ledger and transcript rows
  testing.py       FakeTransport and payload builders
```

| Class | Responsibility |
| --- | --- |
| `HookPoint` | A point's name, payload type, accepted actions, and what `fail_closed` means there. The table is the only place this is stated. |
| `HookDispatcher` | `fire(point, payload) -> HookOutcome`. Selects the conversation's hooks and applies the mode. |
| `HookChain` | Runs the two passes over a payload, enforces powers and validates each change |
| `HookOutcome` | The final payload, the action that ended it if any, the pending questions, and one `HookRecord` per hook |
| `HookTransport` | `run(hook, payload, cancel) -> actions` |
| `PluginWorker` | One confined process: start, call, cancel, end, and its `PluginHost` channel. A plugin's commands and page data run in it too. |

On `develop` this is `src/clio_agent/hooks/`, and `gact/hooks/` is deleted. `On`, `hook`, `command`, the actions, `PluginHost` and the payload types live in `clio`, so a plugin imports only `clio`. `clio.testing.run_hook(hook, event)` applies the same chain with no server.

### Deleted

| Deleted | Replaced by, and who else used it |
| --- | --- |
| `gact/hooks/intercept.py`, its context variable, and `ToolRuntimeHooks.tool_interceptor` | The gate returns a `GateDecision` with the final arguments. `tools/execution.py` and `external_agents/permission_relay.py` read it. |
| `HookedLM` and `lm/hooked_lm.py` | One place at the model boundary fires the model points, for the loop's typed requests and for DSPy modules that call a model themselves. Used by `lm/session_clients.py`, `lm/secondary.py`, `clio_react_recovery.py`, `compaction_summarizer.py`, `fleet_settings.py` and `messaging.py`. |
| `HookOutcome.merge` and the decision ranks | `HookChain` |
| `gact/hooks/defer.py` as its own path | The durable Question `turn_approval.py` uses, for tool calls too. A permission answer that carries `input` or `result` (`routes/permissions.py`, `routes/interactions.py`) is the person's change, and is judged like any other. |
| The `http` and `prompt` run types | Never implemented. An entry that uses one is rejected when the file loads, with its id. |
| `fire_post_tool_batch` in `turn_finalize.py` | `step_end` |

`docs/HOOKS.md`, the two hook pages on the site and `builder`'s `hook.md` and `command.md` are rewritten from the table of points, and CI fails when they differ from it.

## Acceptance

### Ports of pi extensions

Each lives in `examples/pi-ports/` as one file, in the form of the files plan, with a link to its source in `packages/coding-agent/examples/extensions` at pi `5af5d4a`. Each is run live on a desktop build with a real model, next to the same prompt in pi, and both runs are exported.

| pi extension | Exercises | It passes when |
| --- | --- | --- |
| `permission-gate` | `ask` on `tool_call` | `rm -rf` brings the card, No reaches the agent as a refusal, and a script run is refused (`unattended=Unattended.deny`) |
| `protected-paths` | `deny` on `tool_call` | A write to `.env` is refused with the author's reason |
| `tool-override` | `replaces`, `tools.original`, a command | A read of `.env` is refused, every other read returns what the original does, and `/read-log` lists them |
| `input-transform` | `change` and `answer` on `prompt_submit`, `ev.source` | `?quick` changes the prompt, and `ping` is answered with no model request |
| `plan-mode` | `turn_start`, `tool_call`, `before_model`, `step_end`, `follow_up`, `host.questions`, `host.records`, `host.session.status`, commands | Editing tools are gone while planning, the person is asked whether to carry out, keep or refine the plan, carrying it out starts a turn with the tools back, `[DONE:n]` marks steps and the status line counts them, old plan notes leave the view afterwards, and progress survives a restart |
| `custom-compaction` | `pre_compact`, `host.models` | The summary in the context is the plugin's, written by the model set for its role |
| `trigger-compact` | `compact` on `step_end`, a command | Compaction runs when the plugin's own threshold is crossed, and on its command |
| `jev-router` | `route`, a classifier role, `host.records` | A classifier picks the planning model, and the request after the first successful edit goes to the other. Adding the plugin turns routing on, where pi lists it as a model. |
| `git-checkpoint` | `turn_start`, `session_fork`, `host.questions`, `host.processes` | Forking offers to restore the files. Yes restores them, No keeps them, and both fork. |

### Security

Each runs against the real gate and the real fence, on Linux, macOS and Windows.

1. A rewrite of an allowed command into one that writes outside the workspace brings the folder card.
2. A rewrite of a fetch to a refused host is refused by the network rule.
3. A rewrite of a read into a write is judged as a write.
4. A rewrite of a call the person approved brings a new card with the new arguments.
5. A plugin that answers for a call an administrator's hook refuses is refused.
6. A person's Yes on a hook's question still brings the folder card for a folder outside the workspace.
7. An undeclared action is refused, and the next version that declares it asks for trust again.
8. A worker that reads the vault, a file in CLIO's own folders or a protected folder, writes a file from a tool marked read-only, opens an undeclared host or looks for credentials in its environment gets nothing. Under the strict policy, so does one that reads any file outside its folders.
9. A hook that kills its own process leaves the server and other hooks running.
10. A redaction hook that crashes with `fail_closed=True` sends nothing, in a turn and in a compaction.
11. Stop ends a turn whose hook never returns.
12. An administrator's hook acts when the conversation is on Off.

### Composition and language

1. Three plugins that each change one shell command produce the chained result, in order, with three rows in the ledger.
2. A redaction hook in a turn with parallel tool calls and an image works on every connected provider family, including those that keep the conversation on their side.
3. The two hooks in the marketplace repository (`science-log`'s `study-recorded`, and `hook-smoke` in its `testing/` folder) and the `hooks.json` examples in `docs/HOOKS.md` behave as before.
4. A conversation with no hooks sends byte-identical requests to a build without this layer, and starts no worker.
5. For each port, the card and the turn's sentences are enough to answer: what can it see, what can it change, what did it do here, how do I stop it. No answer needs **Technical details**.
