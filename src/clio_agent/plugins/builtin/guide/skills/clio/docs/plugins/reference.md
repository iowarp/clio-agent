---
title: "Plugin reference"
description: "Every attribute of a plugin class, every decorator and value, the moments and powers of behaviors, what a plugin's code can call, the lines of its card and the findings of plugin check."
source: https://clio.iowarp.ai/docs/plugins/reference/
---

# Plugin reference

Every attribute of a plugin class, every decorator and value, the moments and powers of behaviors, what a plugin's code can call, the lines of its card and the findings of plugin check.

What is imported comes from `clio` unless a section says otherwise. The pages before this one explain each part with an example.

## The class

A class that inherits from `Plugin`. An attribute that is in neither table is a mistake, unless its name starts with `_`.

What it brings:

| Attribute | Meaning |
|---|---|
| `network` | The hosts its code and pages reach: `["api.example.org"]` |
| `capabilities` | What its code uses of `PluginHost` (`Capability`) |
| `requirements` | The Python packages it needs: `["pymatgen>=2026.1"]` |
| `npm_requirements` | The npm packages its pages and Node.js programs import: `["katex@0.16.11"]` |
| `runtimes` | The programs its tools run on, which CLIO installs (`Runtime`) |
| `catalogs` | Folders with A2UI catalogs |
| `commands` | Functions a person runs by typing a name, such as `/read-log` |
| `flows` | `Flow` classes an agent can run on |
| `hooks` | Functions called as the agent works (`@hook`) |
| `instructions` | What the agent's work means, added to its prompt |
| `mcp` | MCP servers of its own (`McpServer`) |
| `mentions` | What `@` can name in the message box (`Mention`) |
| `peers` | External agents it can delegate to, such as ClioCoder |
| `reminders` | Texts the agent is given at a moment of its work |
| `sign_ins` | Sign-ins CLIO adds to its requests, which its code never sees (`SignIn`) |
| `skills` | Skills of its own (`Skill`), or an imported skill folder |
| `subagents` | Subagents of its own (`Subagent`) |
| `tools` | Functions the agent can call (`@tool`) |
| `roles` | The models its code calls, by name: `{"summary": Role("Writes the summary")}` |
| `settings` | Values the person can set (`Setting`) |
| `tabs` | Pages beside the conversation (`Tab`) |
| `viewers` | Pages that open files (`Viewer`) |
| `data` | Functions a page reads (`@view_data`) |

What it is:

| Attribute | Meaning |
|---|---|
| `id` | Its address; default: the class name in kebab case |
| `title` | What a person calls it; default: the words of the class name |
| `version` | Its version, needed only to share it |
| `author` | Whom it is by |
| `license` | Its license, such as `MIT` |
| `homepage` | The address of its page |
| `keywords` | Words a person may search for |
| `category` | The kind of work it is for |
| `platforms` | The systems it runs on (`Platform`); default: all |
| `requires` | Plugins it needs, by id or imported from a marketplace module |
| `members` | The plugins a `Pack` holds |
| `model` | What it needs of a model (`Requires`) |
| `prefers` | What it would like of a model (`Prefers`) |

## Decorators

### `tool`

```py
tool(
    function: Callable[..., Any] | None = None,
    *,
    name: str = "",
    description: str = "",
    title: str = "",
    read_only: bool | None = None,
    bookkeeping: bool = False,
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
    timeout: float | None = None,
    replaces = "",
    subject: str = "",
)
```

Makes a function a tool of the agent. Usable bare (`@tool`) or with options.

| Argument | Meaning |
|---|---|
| `name` | Its name, when it is not the function's. |
| `description` | What the agent reads, when it is not the docstring. |
| `title` | What the app shows for a call. |
| `read_only` | `True`: it changes nothing. `False`: it changes files, which a plugin's card then says. |
| `defer` | `True`: the agent is told only its name, and looks up the rest. |
| `callers` | `direct`, `code` or `both`: who may call it. |
| `permission` | `allow`, `ask` or `deny`: the default for it. |
| `timeout` | The most seconds one call may take. |
| `replaces` | In a plugin: the tool this one runs in place of, such as `workspace.tools.fs_read_file`. |

### `hook`

```py
hook(
    event: On,
    *,
    id: str = "",
    before: str | list[str] | tuple[str, ...] | None = None,
    after: str | list[str] | tuple[str, ...] | None = None,
    tools = "",
    fail_closed: bool | None = None,
    title: str = "",
    may: Power | Iterable[Power] | None = None,
    timeout: float | None = None,
    purposes: str | Iterable[str] | None = None,
    shows: Shows | None = None,
)
```

Makes a function a hook on an event, one of `HOOK_EVENTS`. The function returns nothing to let the event go on, or an action such as `hook.deny(reason)`, `hook.add(text)` or `hook.replace(output)`.

| Argument | Meaning |
|---|---|
| `event` | When it is called, one of `HOOK_EVENTS`. |
| `id` | Its name, when it is not the function's. |
| `before` | Hooks that this one goes before, by id. |
| `after` | Hooks that this one goes after, by id. |
| `title` | What it is called where a person sees it. |
| `may` | The powers it uses, as names: `[Power.ask]`. Anything else it returns is refused. |
| `tools` | Only calls of these: tools, as in `[shell.tools.shell_bash]`, or a regular expression over their whole names. |
| `purposes` | Only requests to the model for these, by `Purpose` or the name of a role. |
| `shows` | How a reply is shown until a hook that may change it has run (`Shows`). |
| `timeout` | The most seconds it may take. |
| `fail_closed` | `True`: an exception in it, or a script that has ended, refuses. |

### `command`

```py
command(name: str, *, title: str = "", arguments: str = "")
```

Makes a function a command: `/name` runs it. `title` is what it does, in the list of commands, and `arguments` hints at what may follow the name. The function takes that text, and a `PluginHost` when it asks for one.

| Return | What it does |
|---|---|
| `command.prompt(text: str)` | Start a turn with `text`. |
| `command.note(text: str)` | Show `text` in the conversation. |
| `command.draft(text: str)` | Put `text` in the message box, for the person to send. |

### `view_data`

```py
view_data(name: str)
```

Declare a function a page reads by `name`: `async def study(request: dict, host: PluginHost)`.

### What a behavior returns

`None` lets the event go on as it is.

| Return | What it does |
|---|---|
| `hook.ask(question: str, options: Iterable[str] = (), *, approves: str \| Iterable[str] = (), always: bool = False, unattended: Unattended = ...)` | Ask the person first. Without `options` the answers are Yes and No. `approves` names the options that mean yes. `always` asks in the approval mode that approves everything too. `unattended=Unattended.deny` refuses where nobody can be reached, as in a script's run; without it the run's setting answers there. |
| `hook.deny(reason: str)` | Refuse it. The agent reads `reason`; for `stop` it goes back to work on it. |
| `hook.change(**fields)` | Replace what the event carries, by name (`ChangeField`). `arguments` of a tool call; `text` of a message, a command's prompt or a reply; `result` and `failed` of a tool call; `view` and `params` of a request; the `calls` of a reply that stay, by their ids; a subagent's `task`; the `tools` a turn has; `focus`, `keep` and `summary` of a compaction. |
| `hook.answer(value)` | Answer in place of the tool, of the model, or of the whole turn. |
| `hook.add(text: str, *, section: str = "")` | Give the agent `text` to read, with the plugin's name. On `turn_start`, `section` makes it a section of the prompt under that heading. |
| `hook.route(model)` | Send this request to another model: `provider/model`, or a model of `clio`. |
| `hook.again(reason: str = "")` | Repeat the request, with `reason` for the model to read. |
| `hook.compact(focus: str = "")` | Compact the conversation before the next request. |
| `hook.finish(reason: str)` | End the turn after this step. The person reads `reason`. |
| `hook.follow_up(text: str)` | Start another turn with `text`, after this one has settled. |
| `hook.note(text: str)` | Show a line under the final answer. |
| `hook.check(passed: bool, text: str = "")` | Show a passed or failed check under the final answer. |
| `hook.revise(text: str, reason: str = "")` | Give a new final answer. The first one stays readable, with `reason`. |

## Moments of a behavior

The first argument of `@hook`. `may` lists the powers the behavior uses, and it can use no other. Every event has `session_id`, `turn_id` and `cwd`, the folder the conversation works in.

| Moment | When | Powers | What `hook.change` takes | With `fail_closed`, when it fails | In the event, beside the rest |
|---|---|---|---|---|---|
| `On.session_start` | Once, when the conversation is created | `add` |  | Nothing: it goes on | `workspace_id`, `parent_session_id`, `agent`, `mode` |
| `On.session_fork` | Before anything is copied or taken back; no turn runs | `deny`, `ask` |  | It does not happen | `kind`, `message_id`, `keeps` |
| `On.session_end` | Once, after it was removed | it only looks |  |  | `workspace_id` |
| `On.prompt_submit` | When the message is admitted, also while a turn runs, on the text as typed | `deny`, `ask`, `change`, `answer`, `add` | `text` | It does not happen | `text`, `source`, `during_turn` |
| `On.prompt_expansion` | When a typed command is admitted, on the prompt it became | `deny`, `ask`, `change`, `add` | `text` | It does not happen | `text`, `command_name`, `command_args` |
| `On.turn_start` | Once a turn, before its system prompt and tool list are fixed | `change`, `add` | `tools` | It does not happen | `text`, `message_id`, `source`, `tools` |
| `On.before_model` | For each request, of every purpose, once its model is settled | `deny`, `change`, `answer`, `route` | `view`, `params` | It does not happen | `view`, `purpose`, `model`, `previous_model`, `effort`, `params` |
| `On.after_model` | For each reply, one that a hook gave included | `change`, `again` | `text`, `calls` | The content is withheld | `text`, `thinking`, `calls`, `purpose`, `model`, `synthetic`, `view`, `params` |
| `On.model_failed` | For each request that gave no reply | `route`, `again` |  | Nothing: it goes on | `purpose`, `model`, `reason`, `message`, `attempts` |
| `On.tool_call` | Once per call, before any check, wherever the call comes from | `deny`, `ask`, `change`, `answer` | `arguments` | It does not happen | `tool`, `arguments`, `call`, `read_only`, `destructive`, `open_world`, `origin`, `changeable` |
| `On.tool_result` | Once per call that ran or was answered, before the agent reads the result | `change`, `add` | `result`, `failed` | The content is withheld | `tool`, `arguments`, `call`, `read_only`, `destructive`, `open_world`, `origin`, `output`, `is_error`, `synthetic` |
| `On.step_end` | After each reply and its calls | `add`, `compact`, `finish` |  | Nothing: it goes on | `text`, `thinking`, `calls`, `context` |
| `On.pre_compact` | Before the summary is written; one for overflow cannot be refused | `deny`, `change`, `add` | `focus`, `keep`, `summary` | It does not happen | `messages`, `previous_summary`, `tokens`, `reason`, `focus`, `keep`, `summary` |
| `On.post_compact` | Once a compaction ended | `add` |  | Nothing: it goes on | `reason`, `error`, `summary`, `before`, `after` |
| `On.subagent_start` | Before the subagent is admitted | `deny`, `ask`, `change`, `add` | `task` | It does not happen | `subagent`, `task`, `task_id` |
| `On.subagent_stop` | Once a subagent ended, before its answer is delivered | `deny`, `change`, `add` | `result` | The content is withheld | `subagent`, `task`, `task_id`, `output`, `status`, `sent_back` |
| `On.stop` | When a turn is about to end; not when the person stopped it | `deny` |  | Nothing: it goes on | `answer`, `agent_ref`, `message`, `sent_back` |
| `On.answer` | Once a turn, on the answer it settled on | `note`, `check`, `revise` |  | Nothing: it goes on | `answer`, `agent_id`, `agent_ref` |
| `On.turn_settled` | Once a turn, after everything about it is saved and shown | `follow_up` |  | Nothing: it goes on | `answer`, `status`, `source`, `plugin_turns` |

## Values of the lists

### `Tab`

```py
Tab(
    id: str,
    *,
    title: str,
    icon: str = "",
    page: str = "",
    resource: str = "",
    server: str = "",
    titles: Mapping[str, str] = ...,
    navigation: bool = False,
    links: Sequence[str] = (),
    sources: Mapping[str, DataSpec] = ...,
)
```

A tab beside the conversation, or the plugin's page in the left bar.

| Argument | Meaning |
|---|---|
| `id` | Its name in the plugin: lowercase letters, digits and `-`, at most 32. |
| `title` | What the tab says, at most 40 characters. |
| `icon` | The name of an icon. |
| `page` | An HTML file, from the plugin's folder. |
| `resource` | The address of an MCP server's own view, in place of a page. |
| `server` | The server that has `resource`; not needed when the plugin has one. |
| `titles` | The title in other languages, such as `{"es": "Estructuras"}`. |
| `navigation` | `True`: it is the plugin's page in the left bar, not a tab. A plugin has one. |
| `links` | The schemes of the plugin's own links. `[Run 3](bench://run-3)` in a message or a file opens the tab with `run-3` as the place to show (`clio/focus`): `["bench"]`. |
| `sources` | The rows of a chart or table by the scheme of its `dataUri`, each given by a data function of the plugin: `{"bench": bench_rows}`. The function gets `{"uri": "bench://runs"}` and returns a list of rows. A view that shows them reads them again when they change. |

### `Viewer`

```py
Viewer(
    id: str,
    *,
    title: str,
    files: Sequence[str],
    page: str,
    companions: Sequence[str] = (),
    edits: bool = False,
    icon: str = "",
    titles: Mapping[str, str] = ...,
    default: bool = False,
)
```

A page that opens files.

| Argument | Meaning |
|---|---|
| `id` | Its name in the plugin: lowercase letters, digits and `-`, at most 32. |
| `title` | Its name under **Open with**, at most 40 characters. |
| `files` | The names of the files it opens, as patterns: `["*.cif"]`. |
| `page` | An HTML file, from the plugin's folder. |
| `companions` | The files beside the open one that it reads too, as patterns. |
| `edits` | `True`: it can change the file, which the person saves. |
| `icon` | The name of an icon. |
| `titles` | The title in other languages, such as `{"es": "Cristal"}`. |
| `default` | `True`: it asks to open its files before the person picks a viewer. CLIO heeds that from its own plugins; any other is under **Open with** until picked. |

### `ViewBytes`

```py
ViewBytes(
    content: bytes,
    media_type: str = "application/octet-stream",
    *,
    start: int = 0,
    size: int | None = None,
)
```

Bytes a data function returns with their type, or a part of something larger.

| Argument | Meaning |
|---|---|
| `content` | The bytes. |
| `media_type` | What they are, such as `image/png`. |
| `start` | Where they start in the whole. |
| `size` | The size of the whole, when they are a part of it. |

### `Mention`

```py
Mention(
    id: str,
    *,
    title: str,
    find: DataSpec,
    describe: DataSpec,
    files: Sequence[str] = (),
    icon: str = "",
    titles: Mapping[str, str] = ...,
)
```

A kind of thing `@` can name, or the places inside a type of file.

| Argument | Meaning |
|---|---|
| `id` | Its name in the plugin: lowercase letters, digits and `-`, at most 32. |
| `title` | What the group in the menu says, at most 40 characters. |
| `find` | The data function that lists what fits the typed text. |
| `describe` | The data function that says what the picked one is. |
| `files` | The names of the files it finds places in, as patterns: `["*.h5"]`. |
| `icon` | The name of an icon. |
| `titles` | The title in other languages, such as `{"es": "Ejecuciones"}`. |

### `Skill`

A skill folder, or a skill written in place. A folder is read when it is used, so an edit reaches the next run.

- `dir(path: str | os.PathLike[str])`: The skill in the folder `path`. A relative path starts at the folder of the file it is written in, or, on a `Plugin` class, at the folder of the plugin.
- `text(name: str, description: str, text: str)`: A skill with no folder: `text` is what the agent reads when it loads it.

### `Reminder`

```py
Reminder(name: str, event: On | str, text: str)
```

Text the agent is given at a moment of its work.

| Argument | Meaning |
|---|---|
| `name` | Its name in the plugin: lowercase letters, digits, `-` and `_`. |
| `event` | When: `On.turn_start`, before the first request of a turn, or `On.tool_result`, with every tool's result. The name of a reminder CLIO itself gives, such as `"plan_stale"`, sends the text along with that one. |
| `text` | What the agent reads, as a template. |

### `Setting`

```py
Setting(
    name: str,
    title: str,
    default: bool | int | float | str,
    *,
    description: str = "",
)
```

A value the person can set, read with `host.settings.get(name)`.

| Argument | Meaning |
|---|---|
| `name` | What the code reads it by: letters, digits, `_` and `-`. |
| `title` | Its name in Settings, at most 40 characters. |
| `default` | Its value until the person changes it: text, a number, true or false. It says which of these the setting takes. |
| `description` | A sentence under the title. |

### `Role`

```py
Role(
    description: str,
    *,
    title: str = "",
    prefers: Prefers | None = None,
    kind: RoleKind = ...,
)
```

A model the plugin's code calls with `host.models.complete`.

| Argument | Meaning |
|---|---|
| `description` | What it is for, for the person who picks its model. |
| `title` | Its name in Settings; without one, its name in `roles`. |
| `prefers` | The model it works well with (`Prefers`). |
| `kind` | `RoleKind.classifier` for one that answers with a label. |

### `SignIn`

```py
SignIn(
    name: str,
    *,
    hosts: Sequence[str],
    connection: Connection | None = None,
    title: str = "",
    description: str = "",
    header: str = "Authorization",
    scheme: str = "Bearer",
)
```

A sign-in for `host.web.request(..., sign_in=name)`.

| Argument | Meaning |
|---|---|
| `name` | What the code names it by: letters, digits, `_` and `-`. |
| `hosts` | The only hosts it is sent to, such as `api.example.org`. They need not be in `network` too. With a `connection`, they are hosts of its service. |
| `connection` | The person's saved connection it uses (`Connection`). Without one it is a secret the person gives this plugin. |
| `title` | For a secret of the plugin's own, what the person is asked for, such as `Tracker API key`. At most 40 characters. |
| `description` | A sentence under the title, such as where to get the key. |
| `header` | The header that carries it. |
| `scheme` | The word before it in the header; empty for none. |

### `Subagent`

```py
Subagent(
    id: str,
    prompt: PromptFile | str = "",
    plugins: list[Any] = ...,
    description: str = "",
    tools: list[str] | None = None,
    prefers: Prefers | None = None,
    flow: str = "react",
    max_iters: int = 0,
    structured_outputs: dict[str, Any] = ...,
    internal: bool = False,
    derive: Derive | None = None,
    effects: Effects | None = None,
)
```

A helper with a prompt and plugins of its own, which the agent starts when its `description` fits the work.

| Argument | Meaning |
|---|---|
| `id` | Its name: lowercase letters, digits and `-`. |
| `prompt` | What it is told to do and be. |
| `plugins` | The plugins it carries, imported or by id. |
| `description` | What it is for. The agent reads this to decide when to use it. |
| `tools` | The only tools it may call. Default: all that its plugins bring. |
| `prefers` | The model or effort it would like (`Prefers`). |
| `flow` | What it runs. Default: the agent's own loop. |
| `max_iters` | The most steps it may take; `0` for no limit of its own. |
| `structured_outputs` | The fields of a typed answer, each with its type. |
| `internal` | For a plugin's own use. Leave it out in a script. |
| `derive` | `caller`: it carries what the agent that starts it carries. |
| `effects` | `read`: it can read and not change anything. |

### `PromptFile`

```py
PromptFile(path: str)
```

A prompt read from a file of the plugin: `PromptFile("prompts/reviewer.md")`

### `McpServer`

One MCP server; make it with `stdio` or `http`.

| Attribute | Meaning |
|---|---|
| `values` | `env` of a program, `headers` of a server on the web. |

Also: `name`, `transport`, `command`, `args`, `url`, `files`, `tools`, `optional`, `start_timeout`, `timeout`.

- `stdio(name: str, command: str | PluginPath, args: Sequence[str | PluginPath | os.PathLike[str]] = (), *, env: Mapping[str, str | PluginPath | Secret] | None = None, files: Sequence[str | os.PathLike[str]] = (), tools: Sequence[str] | None = None, optional: bool = False, start_timeout: float | None = None, timeout: float | None = None)`: A server CLIO starts as a program and talks to over its standard streams.

| Argument | Meaning |
|---|---|
| `name` | Its name: lowercase letters, digits and `-`. |
| `command` | The program: a name on the `PATH` of the machine CLIO runs on, or a file it ships, `PluginRoot / "bin/server"`. |
| `args` | Its arguments. `PluginRoot` and `PluginData` may be in them; a `Secret` may not. |
| `env` | Its environment. A value may be a `Secret`. |
| `files` | Folders and files to ship with it, found under `PluginRoot` by their own names. A relative path starts at the script's folder. |
| `tools` | Offer the agent only these tools of the server. Default: all. |
| `optional` | `True`: when it does not start, the agent is told that it is missing and works without it. Otherwise the run fails before the model is asked anything. |
| `start_timeout` | The most seconds a run waits for it to start. |
| `timeout` | The most seconds one call of its tools may take. |

- `http(name: str, url: str, *, headers: Mapping[str, str | Secret] | None = None, transport: Transport = ..., tools: Sequence[str] | None = None, optional: bool = False, start_timeout: float | None = None, timeout: float | None = None)`: A server that already runs somewhere, by its URL.

| Argument | Meaning |
|---|---|
| `name` | Its name: lowercase letters, digits and `-`. |
| `url` | Its address, `https` unless it is on the machine CLIO runs on. |
| `headers` | Sent with every request. A value may be a `Secret`, which then is the whole value: `Secret("Bearer " + token)`. |
| `transport` | `Transport.sse` for a server that only speaks the older protocol. |
| `tools` | See `stdio`, as for the arguments after it. |
| `optional` | See `stdio`. |
| `start_timeout` | See `stdio`. |
| `timeout` | See `stdio`. |

### `Pack`

```py
Pack(
    id: str | None = None,
    members: list[str] | None = None,
    *,
    version: str | None = None,
    requires: list[str] | None = None,
)
```

A plugin that only names other plugins

### `native_tool`

```py
native_tool(
    name: str,
    *,
    title: str = "",
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
)
```

Claims a tool CLIO has for the plugin that brings it. The options are those of `tool`.

### `host_call`

```py
host_call(name: str)
```

The server's side of a call from code the agent runs. `name` is the whole reserved name, such as `__stream_write__`. See [Script bindings](docs/plugins/package.md#script-bindings).

## Fixed words

Each is written as a name, such as `Power.ask`. Its text (`"ask"`) is refused.

### `Power`

What a hook may do, for `may=`: `@hook(On.tool_call, may=[Power.ask])`.

| Name | Meaning |
|---|---|
| `Power.deny` | Refuse, or send the agent back to work. |
| `Power.ask` | Put a question to the person. |
| `Power.change` | Replace what the event carries. |
| `Power.answer` | Answer in place of the tool, the model or the whole turn. |
| `Power.add` | Add text the agent reads. |
| `Power.route` | Send the request to another model. |
| `Power.again` | Repeat the request. |
| `Power.compact` | Compact the conversation now. |
| `Power.finish` | End the turn after this step. |
| `Power.follow_up` | Start another turn after this one. |
| `Power.note` | Show a line under the final answer. |
| `Power.check` | Show a passed or failed check under the final answer. |
| `Power.revise` | Give a revised final answer. |

### `Capability`

What a plugin uses of CLIO, for `capabilities` on its class.

| Name | Meaning |
|---|---|
| `Capability.session` | Which conversation this is, its plan, and the plugin's status line. |
| `Capability.context` | The conversation as the model reads it. |
| `Capability.records` | The plugin's own records, in the context engine (clio-core). |
| `Capability.calls` | The tool calls of the conversation and of its subagents. |
| `Capability.tools` | Calling a tool. |
| `Capability.processes` | Running a program. |
| `Capability.questions` | Asking the person. |
| `Capability.models` | Asking a model. |
| `Capability.artifacts` | Artifacts. |
| `Capability.tasks` | Tasks. |
| `Capability.settings` | The plugin's settings. |
| `Capability.paths` | The plugin's own folders. |
| `Capability.web` | Requests to the hosts the plugin declares, with the person's sign-in when it needs one. |
| `Capability.file` | The file a viewer has open. |
| `Capability.live_connections` | In a page: live audio, video and data connections (WebRTC). They go to any computer: no browser can hold them to `network`. |
| `Capability.microphone` | In a page: the person's microphone. |
| `Capability.camera` | In a page: the person's camera. |
| `Capability.answer` | In a page: the agent's answer in the conversation, as it is written. |
| `Capability.thinking` | In a page: the agent's visible thinking, beside its answer. |
| `Capability.send_messages` | In a page: send what the person said to CLIO as their message, when they stop talking. |
| `Capability.save_changes` | In a viewer's page: save what the person changes in it without them pressing Save. |

### `Connection`

A connection a person can save in CLIO, whose token or key a request can carry.

One of `Connection.ndp`, `Connection.globus`, `Connection.github`, `Connection.google_drive`, `Connection.dropbox`, `Connection.box`, `Connection.argonne`, `Connection.anthropic`, `Connection.openai`, `Connection.gemini`, `Connection.openrouter`, `Connection.mercury`.

### `Runtime`

A program CLIO installs, for `runtimes` on a plugin's class.

| Name | Meaning |
|---|---|
| `Runtime.chromium` | The browser CLIO drives. |
| `Runtime.tectonic` | Makes PDFs from LaTeX. |
| `Runtime.documents` | Reads, makes and converts documents. |
| `Runtime.ripgrep` | Searches files. |
| `Runtime.github_cli` | The `gh` program. |

### `Platform`

A system a plugin runs on, for `platforms` on its class.

| Name | Meaning |
|---|---|
| `Platform.linux` | Linux. |
| `Platform.darwin` | macOS. |
| `Platform.windows` | Windows. |

### `RoleKind`

What the model of a role gives back.

| Name | Meaning |
|---|---|
| `RoleKind.text` | Text. |
| `RoleKind.classifier` | One label of a fixed set. |

### `Shows`

How a reply is shown while a hook that may change it has not run yet.

| Name | Meaning |
|---|---|
| `Shows.after` | Held back until the hook has run. |
| `Shows.live` | Shown as it comes, and replaced by the changed one. |

### `Purpose`

What a request to a model is for. A plugin's own role is named by its text.

| Name | Meaning |
|---|---|
| `Purpose.agent` | The agent's own work. |
| `Purpose.compaction` | Compaction. |
| `Purpose.answer` | The turn's typed answer. |
| `Purpose.memory` | Memory. |
| `Purpose.title` | Title. |

### `Unattended`

What a behavior wants of its question where nobody can be reached, as in a script.

| Name | Meaning |
|---|---|
| `Unattended.allow` | Nothing of its own: the run's setting answers. |
| `Unattended.deny` | It is refused, also where the run accepts what nobody was asked. |

### `Callers`

Who may call a tool.

| Name | Meaning |
|---|---|
| `Callers.direct` | The agent, as a tool call. |
| `Callers.code` | Code the agent writes. |
| `Callers.both` | Both. |

## PluginHost

A function with a parameter annotated `PluginHost` is given one. Each part is there when `capabilities` on the class lists it.

### `host.session`

Which conversation this is. Its values are plain attributes.

| Value | What it is |
|---|---|
| `id` | The conversation; empty in a view opened outside one |
| `root_id` | The conversation at the top of the tree this one belongs to |
| `parent_id` | The conversation that started this subagent; empty for one a person started |
| `fork_origin` | The conversation this one was forked from; empty when it was not |
| `workspace` | The folder of the workspace |
| `workspace_id` | The workspace |
| `owner` | The person whose conversation it is |
| `agent` | The agent, as `plugin/agent` |
| `is_unattended` | Nobody is there to answer a question, as in a script |
| `plugin_source` | How this plugin came to the conversation |
| `mode` | The mode of the conversation, such as `science` or `coding` |
| `folder` | The folder the conversation works in: its own, or the workspace's |

| Call, with `await` | What it does |
|---|---|
| `status(text: str)` | Show one line beside the message box, with the plugin's name; empty clears it. |
| `plan()` | The conversation's plan, if it has one. |
| `turn()` | The turn that runs, or the last one; `None` before the first. |
| `rewound_at()` | When the person last rewound or cleared this conversation; empty when never. |
| `about(conversation: str)` | What a conversation is: one of this tree, or one that holds records of the plugin. |
| `flows()` | The flows the conversation's agent has, of every plugin; not the agent's own loop. |

### `host.context`

The conversation as the model reads it. The original always stays in clio-core.

| Call, with `await` | What it does |
|---|---|
| `size()` | How full it is. |
| `view()` | What the next request would hold, without a hook's changes. |
| `retire(ids: Sequence[str])` | Take these records out of the context from now on. |
| `replace(id: str, text: str)` | Put `text` in place of one record from now on. |
| `compact(focus: str = "")` | Compact the conversation, before the next request when a turn runs. |

### `host.records`

The plugin's own records, kept with the conversation that wrote them.

| Call, with `await` | What it does |
|---|---|
| `append(kind: str, body: Mapping[str, Any], *, links: Sequence[RecordLink] = (), group: str = "", key: str = "", revision: str = "")` | Write one record in this conversation (`NewRecord` says what each part is). |
| `append_all(records: Sequence[NewRecord], *, revision: str = "")` | Write all of them or none. A link and a `group` may name one before it by its `key`. |
| `query(kind: str \| Sequence[str] = (), *, scope: RecordScope = ..., group: str = "", conversation: str = "", where: Mapping[str, Any] \| None = None, links_to: str = "", after: str = "", limit: int = 0, undone: bool = False)` | Records of `kind` (all kinds without one), the oldest first. |
| `tail(kind: str \| Sequence[str] = (), *, scope: RecordScope = ..., group: str = "", limit: int = 1)` | The last `limit` records, the oldest of them first. |
| `get(id: str)` | One record, wherever in the workspace it was written. |
| `groups(kind: str = "", *, scope: RecordScope = ..., conversation: str = "")` | The groups with a record in `scope`, or in one conversation, the oldest first. |

A data function can call `query`, `tail`, `get`, `groups`.

### `host.calls`

The tool calls of this conversation and of the subagents under it. Read-only.

| Call, with `await` | What it does |
|---|---|
| `resolve(ref: str)` | One call by its reference, or by its id for one of this conversation. |
| `field(ref: str, path: str)` | One value inside the result of a call: `readings.0.value` or `/readings/0/value`. |
| `turn_calls()` | The calls of this turn, in order. |
| `query(*, since: str = "", tool: str = "", conversation: str = "")` | This conversation's calls in order, from `since` (ISO 8601 text) on. |
| `view_rows(view: str, *, conversation: str = "")` | What the calls gave for `view`, the newest of each `group` and `key`. |

A data function can call `resolve`, `field`, `turn_calls`, `query`, `view_rows`.

### `host.tools`

The tools of the conversation, called as the agent calls them.

| Call, with `await` | What it does |
|---|---|
| `call(name: str, arguments: Mapping[str, Any] \| None = None)` | Call a tool. The same behaviors and permissions apply as to the agent's calls. |
| `listed()` | The tools the conversation has now. |
| `original(arguments: Mapping[str, Any])` | In a tool with `replaces=`: call the tool it replaces, and give its result. |

### `host.processes`

Programs, inside the conversation's sandbox and without a credential around them.

| Call, with `await` | What it does |
|---|---|
| `run(argv: Sequence[str], *, cwd: str = "", env: Mapping[str, str] \| None = None, stdin: str = "", timeout: float \| None = None)` | Run a program to its end. `env` is added to a clean environment. |
| `start(argv: Sequence[str], *, cwd: str = "", env: Mapping[str, str] \| None = None, stdin: str = "")` | Start a program and go on. |

### `host.questions`

Questions to the person. They work with no turn running too.

| Call, with `await` | What it does |
|---|---|
| `ask(question: str, *, options: Sequence[str] = (), approves: Sequence[str] = (), always: bool = False, unattended: Unattended \| None = None, about: Sequence[str] = (), key: str = "")` | Ask, and wait for the answer. The first five mean what they mean in `hook.ask`. |

### `host.models`

The models of the roles the plugin's class lists.

| Call, with `await` | What it does |
|---|---|
| `complete(role: str, request: str \| CompletionRequest)` | Ask the model the person has for `role`. `before_model` hooks see the request. |

### `host.artifacts`

The artifacts of the workspace.

| Call, with `await` | What it does |
|---|---|
| `register(path: str, *, role: str = "", produced_by: str = "")` | Keep a file as an artifact: a new version when the path is known already. |
| `create(name: str, content: str \| bytes, *, kind: str = "")` | Write `content` to a file of the workspace and register it. |
| `create_table(name: str, rows: Sequence[Mapping[str, Any]])` | Write `rows` to a data file of the workspace and register it: `runs.parquet` or `runs.csv`, by the name's ending. A column whose values are not all numbers, or all true or false, is text. |
| `transform(inputs: Sequence[str], outputs: Sequence[str], *, call: str = "")` | Record that `outputs` were made from `inputs`: references or paths. |
| `get(ref: str)` | An artifact by its reference, id or path: the last version without a number. |
| `query(*, kind: str = "", path: str = "", conversation: str = "")` | The last versions of the workspace's artifacts, the oldest first. |
| `read(ref: str)` | The bytes of a version, checked against what was recorded. |

A data function can call `get`, `query`, `read`.

### `host.tasks`

Work that goes on beside the turn, of this conversation and its subagents.

| Call, with `await` | What it does |
|---|---|
| `background(name: str, work: Callable[[], Awaitable[Any]])` | Run `work` beside the turn. It goes on when the call that started it returns. |
| `progress(text: str)` | In the work of `background`: say what it is doing. Views that follow see it. |
| `start_subagent(subagent: str, task: str, *, with_messages: bool = False)` | Give `task` to one of the plugin's own subagents. `result` is its answer. |
| `query(*, sort: TaskSort \| None = None, running: bool = False, conversation: str = "")` | The tasks, the oldest first; with `running` only those that have not ended. |
| `observe(task: str \| TaskHandle)` | How a task is now. |
| `wait(task: str \| TaskHandle, timeout: float \| None = None)` | Wait until it ended, or until `timeout` seconds have passed. |
| `cancel(task: str \| TaskHandle)` | Stop it. |

A data function can call `query`, `observe`.

### `host.settings`

The settings the plugin's class lists.

| Call, with `await` | What it does |
|---|---|
| `get(key: str)` | What the person chose, else the setting's own default. |

A data function can call `get`.

### `host.paths`

Two folders of the plugin's own. Both exist when they are returned.

| Call, with `await` | What it does |
|---|---|
| `scratch()` | For files that are only needed for a while. They go with the conversation. A data function of a view opened outside one has a folder of the workspace's. |
| `data()` | For files that stay, for every conversation of the person. |

A data function can call `scratch`.

### `host.web`

Requests to the hosts of `network` and `sign_ins`, and to those the person added.

| Call, with `await` | What it does |
|---|---|
| `request(url: str, *, method: str = "GET", headers: Mapping[str, str] \| None = None, body: str \| bytes = b"", sign_in: str = "", timeout: float \| None = None)` | Send a request and give the whole answer. |

A data function can call `request` when the class lists the capability.

### `host.file`

The file a viewer has open, and the companions it declared. For data functions.

| Call, with `await` | What it does |
|---|---|
| `info()` | The file. |
| `companions()` | The files that belong to it. |
| `read(start: int = 0, length: int \| None = None, *, name: str = "")` | `length` bytes from `start`, to the end without one; `name` for a companion. |
| `path(name: str = "")` | A path this function can open for reading, on the machine it runs on. |
| `linked(target: str, *, beside: Path \| None = None, ask: bool = True)` | The path of a file that an open one names, such as an HDF5 external link's. |

A data function can call `info`, `companions`, `read`, `path`, `linked`.

### `HostError`

What every failed call raises, from `clio.host`. `reason` is one of these:

| Reason | Meaning |
|---|---|
| `HostReason.capability_not_granted` | Capability not granted. |
| `HostReason.read_only` | A data function or a read-only tool asked for something that changes state. |
| `HostReason.method_not_allowed` | Code that only reads sent something other than `GET` or `HEAD`, and the person did not allow it. |
| `HostReason.no_conversation` | There is no conversation, as in a view opened outside one. |
| `HostReason.stopped` | The turn, or the conversation, was stopped. |
| `HostReason.invalid` | A value given is not one the method takes. The message says which. |
| `HostReason.record_unknown` | Record unknown. |
| `HostReason.records_changed` | The group changed after it was read. Read it again. |
| `HostReason.scope_unavailable` | The scope has no conversation, or not this one. |
| `HostReason.call_unknown` | Call unknown. |
| `HostReason.call_outside` | The call is another branch's: neither this conversation nor its subagents made it. |
| `HostReason.call_running` | Call running. |
| `HostReason.field_unknown` | The call's result has no such field, or is not data. |
| `HostReason.tool_unknown` | Tool unknown. |
| `HostReason.tool_refused` | A rule, a behavior or the person refused the call. |
| `HostReason.tool_failed` | Tool failed. |
| `HostReason.process_not_started` | Process not started. |
| `HostReason.process_timed_out` | Process timed out. |
| `HostReason.role_unknown` | Role unknown. |
| `HostReason.model_unavailable` | Model unavailable. |
| `HostReason.model_failed` | Model failed. |
| `HostReason.artifact_unknown` | Artifact unknown. |
| `HostReason.path_outside` | The path is outside the folders the plugin may use. |
| `HostReason.task_unknown` | Task unknown. |
| `HostReason.subagent_unknown` | Subagent unknown. |
| `HostReason.setting_unknown` | Setting unknown. |
| `HostReason.context_unknown` | Context unknown. |
| `HostReason.compaction_failed` | Compaction failed. |
| `HostReason.file_unavailable` | File unavailable. |
| `HostReason.too_large` | More of a file than one read gives. Read it in parts. |
| `HostReason.host_not_allowed` | The plugin does not declare the host and the person did not add it, or it is CLIO itself. |
| `HostReason.sign_in_unknown` | The plugin's class lists no sign-in with this name, or not for this host. |
| `HostReason.sign_in_missing` | The person was asked for the sign-in and did not give it, or nobody was there to ask. |
| `HostReason.request_failed` | Request failed. |

## Lines of the card

In the order the card has them. `clio-agent plugin check --json` gives each with its `kind`.

| Kind | Its heading in the app | What puts it there | What it says |
|---|---|---|---|
| `sees` | Can see | The moment of a hook (`On.tool_call` sees the tool calls), `data`, a viewer | Can see. |
| `changes` | Can change, Can also | `Power.change`, `Power.answer`, `Power.add` and the other powers in `may` | Can change, add to, answer for or start. |
| `stops` | Can stop, Can ask you about | `Power.deny` and `Power.ask` in `may` | Can stop or question. |
| `online` | Connects to | `network`, and the address of an MCP server | Goes online to. |
| `runs` | Runs without asking | `read_only=True` or `permission=Action.allow` on a tool | A tool that runs without asking. |
| `replaces` | Replaces | `replaces=` on a tool | A tool in place of another. |
| `starts` | Starts | `McpServer.stdio`, and a command of `hooks/hooks.json` | A program that is started on this computer. |
| `hands_work` | Hands work to | `peers` | Hands work to an agent outside CLIO. |
| `secret` | Uses | `Secret.env` in the `env` or `headers` of an MCP server | Uses a secret of the person's. |
| `identity` | Uses | `${CLIO_SSH_AGENT:-}` or `${CLIO_KERBEROS_TICKET:-}` in the `env` of an MCP server | Signs in to other machines as the person. |
| `connection` | Uses | `connections` in `plugin.json` | Uses a connection the person has saved. |
| `sign_in` | Uses | `sign_ins` | Sends one of the two along with requests of its code, which never has it. |
| `installs` | Installs | `requirements` | Installs a Python package. |
| `installs_npm` | Installs | `npm_requirements` | Installs an npm package, for its pages and its Node.js programs. |
| `downloads` | Downloads | `runtimes` | Downloads a program. |
| `requires` | Needs, Contains | `requires`, and `members` of a pack | Needs another plugin, or holds it. |
| `uses` | Works with CLIO to | `capabilities` | Uses a part of CLIO from its code, and the context engine (clio-core) where its data is. |
| `behavior` | What its author says it does | `title=` and the docstring of a hook | One behavior, with the author's words and every fact about it. |
| `view` | Shows you | `tabs` and `viewers` | Adds a tab, a page or a viewer. |
| `names` | Adds | `mentions` | Adds to what @ can name in the message box. |
| `adds` | Adds | Every part no other line names, such as a skill, a command or a setting | Adds any other part. |
| `own_access` | Your own access | A flow, a peer's launcher or a `host_call` function; every part where this computer has no sandbox that can confine a plugin | Runs with the person's own access to this computer. |
| `shares_sandbox` | Your own access | On Windows without its newer sandbox, a server or hook command whose program runs in no container of its own, such as Git or a `.cmd` file. While it runs, the agent's commands can read what the plugin keeps in its data folder | Runs in the sandbox of the agent's commands, not in one of its own. |
| `project` | Comes with | The place of the file: `.clio-agent/shared/plugins/` of a workspace | Arrived with the files of a project. |

## Findings

`clio-agent plugin check`, the card and `make_plugin` give the same ones, with the file and the line.

| Code | What is wrong | What to do |
|---|---|---|
| `plugin_attribute_unknown` | The class has an attribute no part uses. | Correct the spelling. A name of your own starts with `_`. |
| `plugin_part_not_listed` | A decorated function is in no list. | Add the function to its list on the class, such as `tools = [list_runs]`. |
| `plugin_part_wrong_kind` | A list or folder holds another kind of part, such as a hook in `tools`. | Move it to the list of its kind: a `@hook` function goes in `hooks`. |
| `plugin_not_readable` | A value cannot be read without running the file. | Write the value out: a literal, a call such as `Tab(...)`, or a name bound once. No loop, condition or helper function. |
| `plugin_class_missing` | The file holds no `Plugin` class. | Write one class that inherits from `Plugin`, in `plugin.py` or the one file. |
| `plugin_class_several` | The file holds more than one `Plugin` class. | Keep one `Plugin` class. The other needs a file of its own. |
| `plugin_id_taken` | Another plugin has this id. | Rename the class, or give it another `id`. |
| `plugin_import_failed` | The accepted file raised while it was imported. | Correct the line the message names: the file raised an error when it was loaded. |
| `plugin_part_missing` | A listed function was not there after the import, or is another kind of part. | Define the function, or put the file, where the class says it is. |
| `plugin_names_credential` | The plugin uses a file that looks like a credential, which no package holds. | Take the file out of the plugin. Use `SignIn`, or `Secret.env` for a server. |
| `plugin_path_outside` | A path or link leaves the plugin's folder. | Copy the file into the plugin's folder, and write its path from there. |
| `requirements_failed` | A package the plugin needs could not be installed. | Name a package that exists, with a version that does: of Python, one with a wheel for your system. A plugin package without its `npm-lock.json` is exported again. |
| `manifest_out_of_date` | A package's manifest differs from its class. | Export the plugin again. Do not edit what the export wrote. |
| `capability_not_listed` | The code uses `host.<name>` and `capabilities` does not list it. | Add the capability: `capabilities = [Capability.records]`. |
| `part_needs_own_module` | A flow, launcher or `@host_call` function shares a module with other parts, or its module imports the plugin's packages. | Move the flow, launcher or `host_call` function to a module of its own beside `plugin.py`, without the plugin's packages. |
| `part_needs_installing` | A script listed a part that cannot run in a script. | Install the plugin in CLIO, or leave this part out of the script. |
| `plugin_variable_undeclared` | A server's configuration has a `${NAME}` that is no secret or setting of the plugin's. | Write a secret as `Secret.env("NAME")` in `env` or `headers`. For another value, list a `Setting` called `NAME`. |
| `hook_failure_unsaid` | A behavior may refuse, and does not say what its own failure does. | Write `fail_closed=True` or `fail_closed=False`: [what each does](docs/plugins/behaviors.md#when-the-behavior-fails). |
| `hook_failure_stops_nothing` | A behavior has `fail_closed=True` where there is nothing to stop. | Leave `fail_closed` out. |
| `manifest_key_unknown` | `plugin.json` has a key this CLIO does not know. | Correct the key, or update CLIO when it is from a newer version. |
| `manifest_invalid` | `plugin.json` has a value that is not valid. | Correct the value the message names in `plugin.json`, `mcp.json` or `hooks/hooks.json`. |
| `page_script_inline` | A script is inside the page, or an element has `onclick`. Neither ever runs. | Put the code in a file: `<script type="module" src="page.js">`. |
| `page_file_missing` | The page loads a file that is not in its folder. | Correct the path, counted from the page, or add the file to the page's folder. |
| `page_import_unresolved` | A script imports a package by its name, and the class does not state it. | Add it to [`npm_requirements`](docs/plugins/packages-and-programs.md#npm-packages) with its version. Import the kit from `./@clio/view-kit.js`. |
| `page_host_not_listed` | A warning: the page loads from a host the class does not list, so the person will be asked. | Add the host to `network`, or put the file beside the page. |
| `plugin_name_differs` | The name given to `make_plugin` is not the plugin's id. | Name the class for it: `BeamNotes` is `beam-notes`. |
