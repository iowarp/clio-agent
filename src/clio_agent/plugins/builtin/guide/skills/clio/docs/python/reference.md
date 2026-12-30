---
title: "Reference"
description: "Every public name of the Python module clio, with its arguments, grouped as the pages of this category are."
source: https://clio.iowarp.ai/docs/python/reference/
---

# Reference

Every public name of the Python module clio, with its arguments, grouped as the pages of this category are.

Everything here is imported from `clio` unless its section says otherwise. Each section links to the page that explains its names.

Needs CLIO newer than 0.9.7.8.

## Agents

The agents and plugins CLIO ships are in `clio.marketplace.default`: `from clio.marketplace.default import StandardAgent, hdf5`. Explained in [Define an agent](docs/python/define-an-agent.md).

### `Agent`

The base class of every agent. A subclass is an agent, and an instance is that agent with settings.

Attributes that say what the agent is. Only a class can set them:

| Attribute | Meaning |
|---|---|
| `id` | Its address; default: the class name in kebab case |
| `name` | What it is called; default: the class name |
| `role` | What it is told it is; default: the docstring's first sentence |
| `description` | Shown where a person picks an agent; default: the docstring |
| `version` | Its version; default: `0.0.0` |
| `flow` | What each message runs; default: `react`, the agent's own loop |
| `plugins` | Added to what the parent class carries |
| `without` | Dropped from what the parent class carries |
| `requires` | What it needs of a model (`Requires`) |
| `prefers` | What it would like of a model (`Prefers`) |
| `hooks` | Functions called as the agent works (`@hook`) |
| `instructions` | What the agent's work means, added to its prompt |
| `mcp` | MCP servers of its own (`McpServer`) |
| `peers` | External agents it can delegate to, such as ClioCoder |
| `skills` | Skills of its own (`Skill`), or an imported skill folder |
| `subagents` | Subagents of its own (`Subagent`) |
| `tools` | Functions the agent can call (`@tool`) |

Settings that say how it runs. A class, an instance or a run can give them:

| Setting | Meaning |
|---|---|
| `model` | The model the agent runs on |
| `workspace` | The folder the run works in |
| `timeout` | The most seconds a run may take |
| `banner` | Whether the start-up banner is printed |
| `on` | Where CLIO runs |
| `attended` | The functions that answer the agent (Attended) |
| `approval` | What an attended run asks about (Approval) |
| `configure` | Inputs of the agent's plugins, by calling each: [ase(orca=...)] |
| `context` | When the conversation is compacted (Context) |
| `data` | Data the workspace must have (data.folder(...), data.s3(...), ...) |
| `effort` | How hard the model thinks (Effort) |
| `fast_model` | The model of CLIO's helper work |
| `max_turns` | The most model steps a run may take |
| `max_budget_usd` | The most a run may spend |
| `memory` | Whether the run uses long-term memory |
| `metadata` | Free metadata kept with the session |
| `mode` | Edit or plan (Mode) |
| `output_schema` | The type of result.output |
| `output_retries` | How often the agent may correct an output that does not match |
| `sampling` | How the model picks its words (Sampling) |
| `sandbox` | What commands may write, see and reach (Sandbox, or True or False) |
| `subagent_models` | The model of each subagent, by subagent |
| `title` | The session's title |
| `tool_policy` | Which tools the agent may call, and how (ToolPolicy) |
| `traceparent` | The caller's trace (W3C traceparent) the run's spans go under |
| `turn_timeout` | The most seconds a turn may go without progress |
| `unattended_trust` | What may be trusted with nobody there (UnattendedTrust) |

Methods, on the class and on an instance:

- `run(prompt: str | BaseModel, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, **settings)`: Do `prompt` in a new conversation, wait, and return the `RunResult`.
- `stream(prompt: str | BaseModel, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, **settings)`: The same, as an iterator of events that ends with the result (`RunStream`).
- `session(*, id: str | None = None, **settings)`: One conversation for several runs (`AgentSession`); `id` continues an earlier one.
- `close()`: Let go of the agent's conversations, stopping a run that is going, and remove its scratch folder.
- `arun(prompt: str | BaseModel, **kwargs)`: `run`, awaited. Cancelling the task cancels the run.
- `astream(prompt: str | BaseModel, **kwargs)`: `stream`, for `async for`.
- `asession(**kwargs)`: `session`: `async with await Triage().asession() as chat`.
- `spec()`: What the agent is made of (`AgentSpec`). On the class only.

### `Requires`

```py
Requires(
    tool_calling: bool = False,
    vision: bool = False,
    context_tokens: int = 0,
    output_tokens: int = 0,
)
```

What a model must support for the agent. What is left out requires nothing.

| Argument | Meaning |
|---|---|
| `tool_calling` | It can call tools. |
| `vision` | It takes images. |
| `context_tokens` | Its context window holds at least so many tokens. |
| `output_tokens` | It can write at least so many tokens. |

### `Prefers`

```py
Prefers(
    model: str = "",
    provider: str = "",
    effort: Effort | None = None,
    role: str = "",
)
```

What the agent would like of a model. It guides the choice and never stops a run.

| Argument | Meaning |
|---|---|
| `model` | A model id. |
| `provider` | A provider id. |
| `effort` | How hard it thinks, as `Effort` names it. |
| `role` | A role whose model is chosen in CLIO's settings, such as `explore`. |

### `AgentSpec`

What an agent is made of, as data: `Triage.spec()`. Its `plugins` lists each plugin with the class that added it.

| Attribute | Meaning |
|---|---|
| `dropped` | What a class dropped with `without`. |

Also: `id`, `version`, `name`, `role`, `description`, `flow`, `plugins`, `layers`, `requires`, `prefers`, `source`.

## External agents

A peer uses the ordinary agent run and session methods. Its trusted plugin supplies the transport. `from clio.marketplace.default import ClioCoder` selects the coding peer. Explained in [Define an agent](docs/python/define-an-agent.md).

### `ExternalAgent`

```py
ExternalAgent(**settings)
```

A peer: an agent outside CLIO's own loop, run and continued like an Agent.

| Argument | Meaning |
|---|---|
| `__derived_subagent__` | Whether `subagent` is the id because no class wrote one. |

### `AcpExternalAgent`

```py
AcpExternalAgent(**settings)
```

A peer that is a program on CLIO's machine, spoken to over ACP.

| Argument | Meaning |
|---|---|
| `command` | The program: its name on CLIO's `PATH`, or its path there. |
| `env` | The names of the variables it is given beside the basic ones (`PATH`, the account's folders, language, temp, proxy), such as `("NOTEBOOK_KEY",)`. It inherits no other. A script's come from the script's environment; a plugin's are secrets the person gives. |

### `A2aExternalAgent`

```py
A2aExternalAgent(**settings)
```

A peer at an address, spoken to over A2A.

| Argument | Meaning |
|---|---|
| `card` | The address of its agent card, or of the server that has one at the usual place. |
| `auth` | The bearer token it takes. It goes with each session, never with the definition. |
| `required_skills` | The ids of skills its agent card must list. |

### `PeerProtocol`

How CLIO talks to a peer. The base class of the peer sets it.

One of `PeerProtocol.acp`, `PeerProtocol.a2a`.

### `PeerWorkspace`

Where a peer works.

One of `PeerWorkspace.cwd`, `PeerWorkspace.worktree`.

### `CodeTask`

```py
CodeTask(
    *,
    task: typing.Annotated[str, MinLen(min_length=1)],
    title: str = "",
    repo_path: str = "",
    branch_name: str = "",
    base_ref: str | None = None,
    approval_mode: clio.settings.Approval | None = None,
    instructions: str = "",
    files: list[str] = ...,
    context: list[str] = ...,
    constraints: list[str] = ...,
    acceptance: list[str] = ...,
)
```

An assignment for a coding peer, done in a Git worktree on a branch of its own.

| Argument | Meaning |
|---|---|
| `task` | What to do. |
| `title` | The conversation's title. |
| `repo_path` | The repository, which must be the workspace's own. Default: that one. |
| `branch_name` | The last part of the new branch's name. Default: a name made up for it. |
| `base_ref` | The branch or commit to start from. Default: the one checked out. |
| `approval_mode` | Narrows what the run allows, such as `Approval.ask` in an unattended run. To allow more, give `approval=` to the run. |
| `instructions` | More to follow, added to `task`. |
| `files` | The files it is about. |
| `context` | What the peer should know. |
| `constraints` | What it must keep to. |
| `acceptance` | Commands that must pass, which the peer is told to run as written. |

### `CodeReport`

What a coding peer did, as CLIO saw it: its commands and Git, not the peer's own claim.

| Attribute | Meaning |
|---|---|
| `status` | How the peer's turn ended. |
| `session_id` | The peer's conversation. |
| `link` | A Markdown link that opens the conversation in the app. |
| `reply` | What the peer answered. |
| `title` | The conversation's title. |
| `message` | Why the turn failed; empty when it did not. |
| `approval_mode` | What the conversation asked about, or `bypass` when nobody was asked. |
| `requests` | The latest messages the peer was sent, each cut to 600 characters. |
| `repo_root` | The repository it was started from. |
| `worktree_path` | The folder of its worktree, on the server's machine. |
| `branch` | The branch its changes are on. |
| `base_branch` | The branch it started from. |
| `base_commit` | The commit it started from. |
| `head_commit` | The latest commit of its branch. |
| `files` | The files that changed since the start, committed or not; at most 60. |
| `files_total` | How many files changed, those left out of `files` too. |
| `additions` | How many lines were added in all of them. |
| `deletions` | How many lines were removed in all of them. |
| `diff` | The changes as a unified diff. |
| `diff_truncated` | Whether `diff` was cut because it is long. |
| `changes_unavailable` | Why Git could not be read, so that the files and commits are missing; else empty. |
| `commits` | The commits made since the start; at most 20. |
| `commands` | The latest commands the peer ran; at most 12. |
| `acceptance` | The commands the task asked to pass. Read `commands` for whether they ran. |

### `CodeFile`

A file a coding peer changed, as Git sees it in the peer's worktree.

| Attribute | Meaning |
|---|---|
| `path` | Where it is, from the top of the repository. |
| `status` | What happened to it. |
| `additions` | How many lines were added. |
| `deletions` | How many lines were removed. |

### `CodeCommand`

A command a coding peer ran. Without an exit code it is not known to have worked.

| Attribute | Meaning |
|---|---|
| `command` | The command, as it was run. |
| `status` | How far the peer got with it. |
| `exit_code` | Its exit code, or `None` when the peer gave none. |
| `output` | The end of what it printed. |

### `CommandStatus`

How far a peer got with a command. `completed` does not say it succeeded.

One of `CommandStatus.pending`, `CommandStatus.in_progress`, `CommandStatus.completed`, `CommandStatus.failed`.

### `CodeCommit`

A commit a coding peer made.

| Attribute | Meaning |
|---|---|
| `sha` | Its full hash. |
| `subject` | The first line of its message. |

## Plugins and marketplaces

Explained in [Plugins and marketplaces](docs/python/plugins-and-marketplaces.md).

### `Marketplace`

```py
Marketplace(source: str, *, ref: str = "", commit: str = "", name: str = "")
```

A marketplace in a git repository, or in a folder with `path`.

| Argument | Meaning |
|---|---|
| `source` | The repository: `"github.com/acme/lab-plugins"` or any git URL. |
| `ref` | The branch or tag to use. Default: the repository's own default branch. |
| `commit` | The exact commit to use. |
| `name` | The name to install it under. Default: the one it gives itself. Another version of a marketplace the person already has needs a name of its own, or it takes that one's place. |

- `path(folder: str | os.PathLike[str], *, name: str = "")`: The marketplace in `folder`, read now; a relative path starts at the script's folder. A folder that is a single plugin counts.
- `plugin(plugin_id: str)`: The plugin `plugin_id` of this marketplace, for `plugins`.
- `agent(agent_id: str)`: The agent `agent_id` this marketplace ships, to run as an agent class.

### `Url`

```py
Url(address: str)
```

An `http` or `https` address, for a plugin's input: `Url("http://ha.local:8123")`.

### `PluginRef`

```py
PluginRef(id: str, range: str = "", marketplace: str = "")
```

A plugin by its id, with an optional version range and marketplace. `PluginRef.parse` reads the text form, such as `my-market/notes@^2`.

| Argument | Meaning |
|---|---|
| `id` | The plugin's id. |
| `range` | `^2`, `~2.1`, `>=2.1,<3`; empty for any version. |
| `marketplace` | The marketplace's name; empty for any. |

## What a script brings

Tools and hooks have [a page of their own](docs/python/tools-and-hooks.md). Explained in [Bring your own](docs/python/bring-your-own.md).

### `Skill`

A skill folder, or a skill written in place. A folder is read when it is used, so an edit reaches the next run.

- `dir(path: str | os.PathLike[str])`: The skill in the folder `path`. A relative path starts at the folder of the file it is written in, or, on a `Plugin` class, at the folder of the plugin.
- `text(name: str, description: str, text: str)`: A skill with no folder: `text` is what the agent reads when it loads it.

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

### `Transport`

How CLIO talks to a server that runs at a URL.

One of `Transport.streamable_http`, `Transport.sse`.

### `PluginRoot`

The folder that holds what an `McpServer` ships with `files`: `PluginRoot / "stats_server/main.py"`.

### `PluginData`

A folder of the agent's own that stays between runs: `PluginData / "cache"`.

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

### `Effects`

What a subagent's tools may do.

One of `Effects.read`.

### `Derive`

Where a subagent's plugins come from when it names none.

One of `Derive.caller`.

### `tool`

```py
tool(
    function: Callable[..., Any] | None = None,
    *,
    name: str = "",
    description: str = "",
    title: str = "",
    read_only: bool | None = None,
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
    timeout: float | None = None,
    replaces = "",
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

### `Callers`

Who may call a tool.

One of `Callers.direct`, `Callers.code`, `Callers.both`.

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

Makes a function a hook on an event, one of `HOOK_EVENTS`. The function returns nothing, or one of `hook.allow(context)`, `hook.deny(reason)` and `hook.replace(output)`.

| Argument | Meaning |
|---|---|
| `event` | When it is called, one of `HOOK_EVENTS`. |
| `id` | Its name, when it is not the function's. |
| `before` | Hooks that this one goes before, by id. |
| `after` | Hooks that this one goes after, by id. |
| `tools` | A regular expression: only calls of tools whose whole name matches. |
| `fail_closed` | `True`: an exception in it, or a script that has ended, refuses. |

### `On`

The moments a hook can run at, for `hook`: `@hook(On.tool_call)`.

One of `On.session_start`, `On.session_fork`, `On.session_end`, `On.prompt_submit`, `On.prompt_expansion`, `On.turn_start`, `On.before_model`, `On.after_model`, `On.model_failed`, `On.tool_call`, `On.tool_result`, `On.step_end`, `On.tool_batch`, `On.pre_compact`, `On.post_compact`, `On.subagent_start`, `On.subagent_stop`, `On.stop`, `On.answer`, `On.turn_settled`.

### `HookEvent`

What a hook is given.

Attributes: `event`, `session_id`, `turn_id`, `cwd`, `tool_name`, `tool_input`, `prompt`, `payload`, `answer`.

- `.tool`: The full name of the tool called, such as `shell_bash`; empty for none.
- `.args`: The arguments of the tool call.
- `.result`: What the tool returned, for a `tool_result` hook.

### `HOOK_EVENTS`

The events a hook can be on. A script's hooks take all but `session_start` and `session_end`.

`tool_call`, `tool_result`, `tool_batch`, `prompt_submit`, `prompt_expansion`, `stop`, `answer`, `session_start`, `session_end`, `subagent_start`, `subagent_stop`, `pre_compact`, `before_model`, `after_model`, `session_fork`, `turn_start`, `model_failed`, `step_end`, `post_compact`, `turn_settled`.

### `Power`

What a hook may do, for `may=`: `@hook(On.tool_call, may=[Power.ask])`.

One of `Power.deny`, `Power.ask`, `Power.change`, `Power.answer`, `Power.add`, `Power.route`, `Power.again`, `Power.compact`, `Power.finish`, `Power.follow_up`, `Power.note`, `Power.check`, `Power.revise`.

### `Shows`

How a reply is shown while a hook that may change it has not run yet.

One of `Shows.after`, `Shows.live`.

### `Purpose`

What a request to a model is for. A plugin's own role is named by its text.

One of `Purpose.agent`, `Purpose.compaction`, `Purpose.answer`, `Purpose.memory`, `Purpose.title`.

### `Unattended`

What a behavior wants of its question where nobody can be reached, as in a script.

One of `Unattended.allow`, `Unattended.deny`.

### `ModelView`

```py
ModelView(
    messages: tuple[ViewMessage, ...],
    system: str = "",
    tools: tuple[ViewTool, ...] = (),
    changes: tuple[ViewChange, ...] = (),
)
```

What the model is about to read, which a `before_model` hook may change.

| Argument | Meaning |
|---|---|
| `messages` | The messages, the oldest first. |
| `system` | The system prompt. |
| `tools` | The tools the model is offered. |
| `changes` | The operations that made this view from the one CLIO built, in order. |

### `command`

Makes a function a command of a plugin, which a person runs by its name.

### `PluginHost`

```py
PluginHost(*args, **kwargs)
```

What a plugin's code can use of CLIO: one attribute per capability its class lists.

### `Capability`

What a plugin's code can use of CLIO, for `capabilities` on its class.

One of `Capability.session`, `Capability.context`, `Capability.records`, `Capability.calls`, `Capability.tools`, `Capability.processes`, `Capability.questions`, `Capability.models`, `Capability.artifacts`, `Capability.tasks`, `Capability.settings`, `Capability.paths`, `Capability.web`, `Capability.file`.

## Models

Explained in [Models and keys](docs/python/models-and-keys.md).

### `Provider`

```py
Provider(
    id: str,
    model: str,
    api_key: str | Secret | None = None,
    api_base: str | None = None,
)
```

The base of every provider class. Use the class of your provider, or `Provider.parse` for text from a command line.

| Argument | Meaning |
|---|---|
| `id` | CLIO provider id: `claude_code` (the signed-in Claude CLI), `anthropic`, `openai`, `openrouter`, `lm_studio`, `ollama`, ... as CLIO's provider picker lists them. |
| `model` | The provider's model id, e.g. `claude-sonnet-5-5`. |
| `api_key` | The key, as text or a `Secret`. Default: the provider's own variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...) already in the environment. Never printed. |
| `api_base` | Endpoint override, for a self-hosted or proxied endpoint. |

- `parse(text: str, *, api_key: str | Secret | None = None, api_base: str | None = None)`: The provider class for `"<provider id>/<model>"`, as a command line gives it.

### `PROVIDER_CLASSES`

Every provider class, by its provider id.

| Class | Provider id | Key | Takes besides the model |
|---|---|---|---|
| `LMStudio` | `lm_studio` | None | `api_base` |
| `Ollama` | `ollama` | None | `api_base` |
| `LlamaCpp` | `llama_cpp` | None | `api_base` |
| `OpenAI` | `openai` | `OPENAI_API_KEY` | `api_key`, `api_base` |
| `Anthropic` | `anthropic` | `ANTHROPIC_API_KEY` | `api_key`, `api_base` |
| `AzureOpenAI` | `azure_openai` | `AZURE_API_KEY` | `api_key`, `api_base` |
| `Gemini` | `gemini` | `GOOGLE_API_KEY` | `api_key`, `api_base` |
| `VertexAI` | `vertex_ai` | Google's application default credentials | `api_base` |
| `Bedrock` | `bedrock` | The machine's AWS credentials | `api_base` |
| `NvidiaNIM` | `nvidia_nim` | `NVIDIA_NIM_API_KEY` | `api_key`, `api_base` |
| `OpenRouter` | `openrouter` | `OPENROUTER_API_KEY` | `api_key`, `api_base` |
| `Inception` | `inception` | `INCEPTION_API_KEY` | `api_key`, `api_base` |
| `AmSCGateway` | `amsc_mag` | `AMSC_TOKEN` | `api_key`, `api_base` |
| `Codex` | `codex` | A sign-in | None |
| `ClaudeCode` | `claude_code` | A sign-in | None |
| `GitHubCopilot` | `copilot` | A sign-in | None |
| `ALCFSophia` | `argonne_sophia` | A sign-in | None |
| `ALCFMetis` | `argonne_metis` | A sign-in | None |
| `ALCFMinerva` | `argonne_minerva` | A sign-in | None |
| `ALCFTara` | `argonne_tara` | A sign-in | None |
| `VLLM` | `vllm` | None | `api_base` |

### `Effort`

How hard the model thinks before it answers.

One of `Effort.off`, `Effort.minimal`, `Effort.low`, `Effort.medium`, `Effort.high`, `Effort.xhigh`, `Effort.max`, `Effort.ultra`.

### `Sampling`

```py
Sampling(
    temperature: float | None = None,
    top_p: float | None = None,
    top_k: int | None = None,
    min_p: float | None = None,
    presence_penalty: float | None = None,
    frequency_penalty: float | None = None,
    repetition_penalty: float | None = None,
    seed: int | None = None,
    max_tokens: int | None = None,
)
```

How the model picks its words. What is left out stays as the server has it.

| Argument | Meaning |
|---|---|
| `temperature` | Higher is more varied. |
| `top_p` | Choose among the likeliest words that add up to this share. |
| `top_k` | Choose among this many words. |
| `min_p` | Leave out words less likely than this share of the likeliest. |
| `presence_penalty` | Against words that were used at all. |
| `frequency_penalty` | Against words by how often they were used. |
| `repetition_penalty` | Against repetition, as local servers take it. |
| `seed` | The same seed asks for the same choices. |
| `max_tokens` | The most tokens in one reply. |

### `Main`

The agent's own model, whatever a run makes it. For `subagent_models`.

## Running

Explained in [Run](docs/python/run.md).

### `AgentSession`

One conversation of an agent, from `Triage.session(...)`. Use it in a `with` block: leaving the block stops a run that is still going.

- `run(prompt: str | BaseModel, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, **settings)`: Run `prompt` in this session and return its result.
- `stream(prompt: str | BaseModel, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, **settings)`: `run`, as an iterator of the run's typed events that ends with the result.
- `start(prompt: str | BaseModel, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, **settings)`: Start `prompt` and return at once; `result()` on what it returns waits.
- `steer(text: str)`: Add `text` to the turn that is running; the agent reads it at its next step.
- `cancel(*, keep_children: bool = False)`: Stop what this session is running, whoever started it; idle, it does nothing.
- `change(**settings)`: Change settings of this session, for the rest of the conversation.
- `.settings`: Every setting's value now, and who gave it. Asks the server.
- `.tasks`: The subagents and background work of the session so far, as they are now.
- `rewind(to: str)`: Drop every message after the message `to` (`result.message_id` of a run).
- `retry(*, timeout: float | None = None)`: Run the session's last turn again, from the same message, and return its result.
- `retrying(*, timeout: float | None = None)`: `retry` as a stream of the turn's events, ending with its result.
- `fork(title: str | None = None)`: A new session that continues from here on its own, with the same settings.
- `compact()`: Summarize the conversation so far now, to free the context window. Returns the server's record of it.
- `export(mode: "transcript" | "effects" | "full" = "full")`: The session as a file: a ZIP archive for `full` and `effects`, an HTML page for `transcript`.
- `schedule(prompt: str, *, cron: str | None = None, at: datetime | str | None = None, after: timedelta | float | None = None, timezone: str | None = None)`: Send a prompt to the conversation later: once, or on a schedule.
- `close()`: Let go of the session, cancelling a run that is still in flight.

### `RunStream`

The events of a run, from `stream(...)`. Iterate it once; the last item is the `RunResult`.

- `cancel(*, keep_children: bool = False)`: Stop the run on the server (from this loop or any thread).
- `finish()`: Read the stream to its end and return the result; Ctrl-C cancels the run.
- `close()`: Stop following the run and release its connection. The run goes on.

### `RunHandle`

A run under way, from `chat.start(...)`.

- `done()`: Whether the run has ended, so `result` returns at once.
- `result(timeout: float | None = None)`: Wait for the run and return its result.
- `cancel(*, keep_children: bool = False)`: Stop the run on the server; `result` then returns it as `cancelled`.

### `Scratch`

```py
Scratch()
```

A new empty folder as the workspace, for one agent instance.

### `Context`

```py
Context(auto_compact: bool | None = None, compact_at: float | None = None)
```

When a conversation is compacted, which puts a summary in place of its older messages to free the model's context window.

| Argument | Meaning |
|---|---|
| `auto_compact` | Compact by itself as the context window fills. Unset: the server's setting. |
| `compact_at` | How full the window is when it does, from 0 to 1. |

### `SettingValue`

A setting's value and who gave it: `run`, `instance`, `class:<name>`, `session`, `server`, or `default` for what the script's side fills in.

Attributes: `value`, `source`.

### `AsyncRunSession`

The conversation for async code, from `await Triage().asession()`: the same methods, awaited.

### `AsyncRunStream`

`RunStream` for async code, from `Triage.astream(...)`: use `async for`.

### `AsyncRunHandle`

`RunHandle` for async code.

## Events

What a stream yields. Each is a `StreamEvent`, with its own attributes beside `type`, `occurred_at` and `payload`, the event as the server sent it. An event with no class of its own arrives as a plain `StreamEvent`. Explained in [Run](docs/python/run.md#follow-a-run).

| Event | When | Attributes |
|---|---|---|
| `MessagePartDelta` | The agent writes: more of its text, or of its thinking | `part_id`, `text_append` |
| `MessagePartCompleted` | A part of the message is finished; `final_text` is all of it | `part_id`, `final_text` |
| `MessagePartAdded` | A new part of the message begins: text, thinking or a tool call | `message_id`, `part` |
| `MessagePartUpdated` | A part was replaced by another version of it | `message_id`, `part` |
| `MessageCreated` | A message begins, yours or the agent's | `message` |
| `MessageCompleted` | The agent's message is finished | `message_id`, `stop_reason`, `error_info` |
| `MessageDeleted` | A message was removed | `message_id` |
| `MessageCanvas` | A diffusion model shows its whole answer so far, in place of the one before | `message_id`, `step`, `shape`, `text` |
| `ToolCallStarted` | The agent calls a tool | `tool`, `call_id` |
| `ToolCallProgress` | A running call reports progress or writes output | `tool`, `call_id`, `progress`, `total`, `message`, `output_append` |
| `ToolCallCompleted` | A call ended; `ok` says whether it worked | `tool`, `call_id`, `ok` |
| `TaskStarted` | A subagent starts | `handle`, `label`, `child_session_id` |
| `TaskSettled` | A subagent ended; `status` says how | `status`, `handle`, `label`, `child_session_id` |
| `TaskUpdated` | Something about a subagent or background work changed | `handle`, `kind`, `owner_session_id` |
| `FileDiffApplied` | The agent changed a file with a file tool | `change`, `path`, `diff` |
| `FileDiffReverted` | A change was undone | `deleted`, `change`, `path`, `diff` |
| `UserQuestionCreated` | The agent asks a question | `question` |
| `UserQuestionUpdated` | A question changed. The base of the other question events | `question` |
| `UserQuestionAnswered` | A question was answered | `question` |
| `UserQuestionCancelled` | A question was withdrawn | `question` |
| `UserQuestionExpired` | Nobody answered a question in time | `question` |
| `PermissionRequested` | The agent asks for permission | `permission` |
| `PermissionResolved` | A permission was given or refused, with or without asking | `permission_id`, `action` |
| `SessionStatusChanged` | The conversation starts or stops working | `status`, `prev_status` |
| `SessionUpdated` | Something about the conversation changed, such as its title |  |
| `SessionSnapshot` | How the conversation is as the stream begins | `status` |
| `SessionCleared` | The conversation's messages were removed | `session_id` |
| `TurnRetryRequested` | Someone asked for a turn to run again | `attempt_id`, `source_message_id`, `status` |
| `McpServerError` | An MCP server failed | `server_id`, `name`, `error` |
| `McpServerReconnected` | An MCP server answers again | `server_id`, `name`, `tools` |
| `LMProviderFailed` | The server could not switch to a model provider | `provider_id`, `model`, `error`, `message` |
| `ServerConnected` | The stream is open | `server_version` |
| `ServerHeartbeat` | Nothing happened, and the server is there |  |
| `StreamEvent` | Any event; the base of the others |  |
| `EventStream` | Not an event: the events of one conversation, whoever runs it, from `client.sessions.events(session_id)` |  |

## Answering the agent

Explained in [Answer the agent yourself](docs/python/answer-the-agent.md).

### `Attended`

```py
Attended(
    *,
    question: Callable[[AskedQuestion], str | UserQuestionOption | Deny],
    permission: Callable[[AskedPermission], Allow | Deny],
    input: Callable[[AskedInput], Mapping[str, Any] | Allow | Deny] | None = None,
    timeout: float = 60.0,
)
```

The functions that answer an agent during a run, instead of a person.

| Argument | Meaning |
|---|---|
| `question` | Answers the agent's question with text or one of its options. An external agent's question that asks for one value is one too. |
| `permission` | Answers a permission request with `Allow` or `Deny`. |
| `input` | Answers a tool's or an external agent's form of several fields, a link to open, or a connector's set-up. Without it they are declined. |
| `timeout` | Seconds a function may take before it counts as a refusal. |

### `Approval`

What an attended run asks its script about.

One of `Approval.ask`, `Approval.auto_edits`, `Approval.ai_review`.

### `Allow`

```py
Allow(for_session: bool = False)
```

Let the agent do what it asked.

| Argument | Meaning |
|---|---|
| `for_session` | Also allow the same for the rest of the conversation. |

### `Deny`

```py
Deny(reason: str = "")
```

Refuse what the agent asked. The agent reads `reason`.

| Argument | Meaning |
|---|---|
| `reason` | What the agent reads. |

### `AskedQuestion`

A question the agent asks. Answer with text, or with one of `options`.

| Attribute | Meaning |
|---|---|
| `prompt` | The question. |
| `options` | The choices offered, each with a `label`, `value` and `description`. |
| `allow_text` | Whether an answer may be text that is none of `options`. |
| `session_id` | The session whose agent asks: the run's own, or a subagent's. |

### `AskedPermission`

Something the agent may only do with permission. Answer `Allow` or `Deny`.

| Attribute | Meaning |
|---|---|
| `tool` | The tool's full name, such as `fs_write_file` or `shell_bash`. |
| `summary` | What it wants, in a line. |
| `path` | The file or folder it is about, as the agent named it; empty when it is about none. |
| `host` | The host it wants to reach; empty when it is about none. |
| `input` | The arguments of the tool call, such as a command's `command`. |
| `session_id` | The conversation whose agent asks: the run's own, or a subagent's. |

### `AskedInput`

A tool's own form, a link it wants opened, or a connector to add or set up.

| Attribute | Meaning |
|---|---|
| `fields` | What is asked for, each with a `name` and what the tool or connector says of it. |

Also: `kind`, `title`, `prompt`, `url`, `tool`, `session_id`.

### `InputKind`

What an `AskedInput` asks for: a tool's form, a page to open, a connector's set-up.

One of `InputKind.form`, `InputKind.url`, `InputKind.connector`.

### `UserQuestionOption`

A choice the agent offers with a question.

Attributes: `label`, `value`, `description`, `recommended`.

## Serving

Explained in [Serve an agent to others](docs/python/serve.md).

### `A2A`

```py
A2A(
    *,
    port: int,
    host: str = "127.0.0.1",
    token: Secret | str | None = None,
    open: bool = False,
    name: str = "",
    description: str = "",
    skills: Sequence[A2ASkill] = (),
    public_url: str = "",
)
```

Serve an agent over A2A, at an address with an agent card.

| Argument | Meaning |
|---|---|
| `port` | The port to listen on; `0` takes a free one (`serving.url` says which). |
| `host` | The address to listen on. Default: this machine only. |
| `token` | What every request must carry as its bearer token. |
| `open` | Answer anyone who reaches the address, without a token. |
| `name` | The card's name. Default: the agent's. |
| `description` | What the card says of the agent. Default: the agent's docstring. |
| `skills` | What the card says the agent can do. Default: one skill, the agent itself. |
| `public_url` | The address callers use, when it is not this one (behind a proxy). |

### `A2ASkill`

```py
A2ASkill(
    id: str,
    description: str,
    name: str = "",
    tags: tuple[str, ...] = (),
    examples: tuple[str, ...] = (),
)
```

Something the agent can do, as its card lists it for a caller that chooses an agent.

| Argument | Meaning |
|---|---|
| `id` | Its id, which a caller may require. |
| `description` | What it does, for whoever decides to call the agent. |
| `name` | Its name. Default: the id. |
| `tags` | Words to find it by. Default: the id. |
| `examples` | Messages it is for. |

### `ACP`

```py
ACP()
```

Serve an agent over ACP, on this process's stdin and stdout.

### `Serving`

```py
Serving(server: _Server)
```

An agent being served. As a context manager, it stops serving when the block ends.

### `ask_caller`

```py
ask_caller(request)
```

In `Attended(...)` of a served agent: this is asked of the caller, not the script.

## Results

Explained in [Results](docs/python/results.md).

### `RunResult`

What a run returns (and what a stream ends with).

| Attribute | Meaning |
|---|---|
| `status` | How it ended. |
| `text` | The agent's final answer: what it wrote after its last step, without what it said on the way there (`transcript_text` has that too). |
| `session_id` | The conversation, which can be opened in CLIO or continued. |
| `error` | Why the run failed or was cancelled (`ErrorInfo`), else `None`. |
| `trusted` | The plugins trusted for the run. |
| `approved` | What a tool or an offer asked and got its declared answer: each question and its answer. |
| `refused` | What needed a person, or the script's functions refused: `what`, `why`, `reason` and `session_id`. |
| `unattended_answers` | What was trusted or refused with nobody there: `answer`, `about`, `subject`, `question`, `plugin`, `hook`, `reason`, `session_id` and `times`. |
| `usage` | Tokens and cost (`Usage`). |
| `message_id` | The completed message's ID, for `chat.rewind(to=...)`. If a Stop hook elicits a duplicate answer, `text` returns the original and this ID stays with the final message. |
| `transcript_text` | Everything the agent wrote in the final message: what it said before and between its tool calls, then the answer. |
| `duration_s` | How long the run took, from when CLIO was ready to its end. |
| `trace_id` | The trace the server exported the run in, at the telemetry collector: the caller's own when the run was given one. Empty when the server exports none. |
| `settings` | Every setting the run had, with its value and where it came from. |

- `.output`: The typed result: a value of the run's `output_schema`.
- `raise_for_status()`: Raise `RunFailed` unless the run completed; else return this result.
- `.artifacts`: Every artifact of the session's tree, newest first (fetched when first read).
- `.changes`: The files the run changed, its subagents' included, oldest change first (fetched when first read).
- `.tasks`: The subagents and background work the run started (fetched when first read).
- `trace(scope: str | None = None, limit: int = 500)`: The session's newest `limit` trace events (at most 2000), oldest first.
- `provenance()`: The session tree's execution provenance: what ran, on what, with what.
- `context_frames()`: What the model was given on each of the session's turns (the newest 200).

### `Status`

How a run ended.

One of `Status.completed`, `Status.input_required`, `Status.auth_required`, `Status.failed`, `Status.cancelled`.

### `ErrorInfo`

Why a run failed, in `result.error`, or why the server refused a request.

| Attribute | Meaning |
|---|---|
| `message` | What went wrong, for a person. |
| `details` | More, by key. It depends on the code. |
| `recoverable` | Whether trying again can work. |
| `retry_after_s` | Seconds to wait before that, when the server knows. |

- `.code`: The kind of error, such as `run_limit_reached`. Test for this one.

### `Artifact`

A file the session registered as an artifact, at its latest version.

Attributes: `path`, `artifact_id`, `version`, `name`, `workspace_id`, `media_type`.

- `read_bytes()`: The artifact's bytes, checked by the server against the recorded version.
- `save(folder_or_path: str | os.PathLike[str])`: Download the artifact to a folder (under its own name) or to a file path.

### `Change`

One change the run's agents made to a file, whichever tool or command made it.

| Attribute | Meaning |
|---|---|
| `kind` | What happened to the file. |
| `diff` | The change as a unified diff; empty for a binary or large file, and for a file whose content the server did not keep. |
| `session_id` | The session whose agent made it (a subagent's, or the run's own). |
| `detected_by` | How the server saw it: `content_hash`, or `metadata_hash` (size and modification time) for a file too large to hash. |
| `tool` | The tool whose call made it, such as `fs_edit_file` or `shell_bash`. |
| `status` | `applied`, or `reverted` once undone. |
| `undo_unavailable_reason` | Why the server can not undo it, when it can not. |

Also: `id`, `path`, `lines_added`, `lines_removed`.

- `revert()`: Undo this change: put back what the file held, or delete a file it created.

### `ChangeKind`

What happened to a file.

One of `ChangeKind.created`, `ChangeKind.modified`, `ChangeKind.deleted`, `ChangeKind.renamed`.

### `RunTask`

A subagent, or background work such as a shell command, a run started.

| Attribute | Meaning |
|---|---|
| `kind` | What it is, such as `TaskKind.subagent`. |
| `status` | How far it is, or how it ended. |
| `session_id` | The session it runs in: a subagent's own, or the one that started the work. |
| `activity` | What an active task is doing, e.g. `waiting_for_input` when a peer needs a reply. |

Also: `label`, `handle`, `created_at`.

- `result()`: What the task returned: a subagent's answer as text, else the task's own value.
- `cancel()`: Stop the task.
- `pause()`: Hold a subagent before its next step; commands it started go on.
- `resume()`: Let a paused subagent go on.

### `TaskKind`

What a task is.

One of `TaskKind.shell`, `TaskKind.download`, `TaskKind.indexing`, `TaskKind.code`, `TaskKind.mcp`, `TaskKind.session`, `TaskKind.subagent`, `TaskKind.question`.

### `TaskStatus`

How far a task is, or how it ended.

One of `TaskStatus.accepted`, `TaskStatus.queued`, `TaskStatus.running`, `TaskStatus.working`, `TaskStatus.active`, `TaskStatus.input_required`, `TaskStatus.paused`, `TaskStatus.completed`, `TaskStatus.failed`, `TaskStatus.cancelled`, `TaskStatus.interrupted`, `TaskStatus.task_state_uncertain`, `TaskStatus.unknown`.

### `Usage`

Tokens and cost of a run, its subagents included. It is a dict of the server's numbers, with these as attributes.

- `.cost_usd`: What the run cost, or `None` when no turn had a known cost.
- `.tokens_input`: Tokens the models read.
- `.tokens_output`: Tokens the models wrote.
- `.tokens_cached`: Input tokens the provider read from its cache.
- `.turns`: Times an agent took up a message.
- `.sessions`: How many sessions the tree has: this one and each subagent's.
- `.by_model`: The same numbers per model, by `provider/model`.

### `TraceEvent`

One event of a run's trace.

| Attribute | Meaning |
|---|---|
| `raw` | The whole event, as the server recorded it. |

Also: `type`, `at`, `summary`, `status`, `session_id`, `turn_id`, `payload`.

## Tools, sandbox and network

Explained in [Settings](docs/python/settings.md).

### `ToolPolicy`

```py
ToolPolicy(
    model: All | list of tools | None = ...,
    code: All | list of tools | None = ...,
    deny: list of tools = (),
)
```

Who may call which tool.

| Argument | Meaning |
|---|---|
| `model` | Tools the model may call: `All`, `All.except_(...)`, a list, or `None` for none. |
| `code` | Tools the model's code may call, the same way. |
| `deny` | Tools nobody may call. |
| `covers_every_tool` | Whether `model` or `code` was given, so that the policy covers every tool. |

### `All`

Every tool the agent has. `All.except_(...)` leaves some out.

- `except_(*tools: Tool)`: Every tool but `tools`.

### `Mode`

What a run may do: `edit` works, `plan` reads and proposes, changing nothing.

One of `Mode.edit`, `Mode.plan`.

### `Sandbox`

```py
Sandbox(
    *,
    write: Iterable[str | os.PathLike[str]] | None = None,
    env: Iterable[str] | None = None,
    network: Network | None = None,
)
```

What a run's commands may write, see and reach.

| Argument | Meaning |
|---|---|
| `write` | Folders to write besides the workspace, as full paths or from `~`, on the server's machine. They hold for shell commands, the scripts the agent writes and the file tools, and are created when they do not exist. |
| `env` | The variables of the server's environment its commands and scripts see, by name or pattern (`"SLURM_*"`), besides the basic ones such as `PATH` and `HOME`. Without it they see all but CLIO's own credentials and the model providers' keys. These are names: a value is never sent. |
| `network` | The hosts the run may reach (`Network`). |

### `Network`

```py
Network(*, allow: Iterable[Host | str])
```

The hosts a run may reach, and no others.

- `allow(*hosts: Host | str)`: Only `hosts`.
- `none()`: No host at all.

### `Host`

```py
Host(name: str, port: int | None = None)
```

A host the run may reach.

| Argument | Meaning |
|---|---|
| `name` | Its name or address, without `https://`. `*.example.org` is every host below `example.org`, and not that one. |
| `port` | Only this port. Default: any. |

### `UnattendedTrust`

What becomes of a question of trust when nobody is there to answer it.

One of `UnattendedTrust.accept`, `UnattendedTrust.refuse`, `UnattendedTrust.ask`.

## Data sources

`from clio import data`, then `data.folder(...)` and its siblings. Each returns a `DataSource`, for the `data` setting. Explained in [Data and compute](docs/python/data-and-compute.md).

### `folder`

```py
folder(path: str | os.PathLike[str], *, label: str | None = None, access: Access = ...)
```

A folder of the machine CLIO runs on. `~` is your home folder when that is this one.

### `s3`

```py
s3(
    url: str,
    *,
    region: str | None = None,
    endpoint: str | None = None,
    access_key: Secret | None = None,
    secret_key: Secret | None = None,
    profile: str | None = None,
    label: str | None = None,
)
```

A bucket, or a folder of one: `s3://bucket/folder`. Always read only.

### `sftp`

```py
sftp(
    target: str,
    *,
    profile: str | None = None,
    password: Secret | None = None,
    private_key: Secret | None = None,
    passphrase: Secret | None = None,
    label: str | None = None,
    access: Access = ...,
)
```

A folder on another machine over SSH: `polaris:/lus/grand/runs`.

### `github`

```py
github(
    url: str,
    *,
    ref: str | None = None,
    label: str | None = None,
    access: Access = ...,
)
```

A GitHub repository, at a branch, a tag or a commit.

### `globus`

```py
globus(
    collection: str,
    path: str = "/",
    *,
    label: str | None = None,
    access: Access = ...,
)
```

A folder of a Globus collection, by the collection's id. Needs the Globus sign-in.

### `drive`

```py
drive(folder: str, *, label: str | None = None, access: Access = ...)
```

A Google Drive folder, by its address or id. Needs the Google Drive sign-in.

### `ndp`

```py
ndp(
    dataset: str,
    resources: Sequence[str],
    *,
    endpoint: str = "",
    label: str | None = None,
)
```

Resources of a dataset in the National Data Platform's catalog.

### `obsidian`

```py
obsidian(vault: str | os.PathLike[str], *, label: str | None = None)
```

An Obsidian vault: its folder on the machine CLIO runs on.

### `DataSource`

One source, as `folder`, `s3` and their siblings make it.

| Attribute | Meaning |
|---|---|
| `provider` | What it is, as the server names it. |
| `root` | Where it is, as its provider names it. |
| `label` | What people and agents see. |
| `access` | What the agent may do with it (`Access`); read only unless said. |
| `configuration` | The provider's own settings. |
| `credentials` | Its keys, each a `Secret`. |
| `resources` | For `ndp`: the resources of the dataset, by name or id. |

### `Access`

What an agent may do with an attached data source.

One of `Access.read_only`, `Access.working_copy`, `Access.write_enabled`.

## Where CLIO runs

Import `Local`, `Remote` and `Ssh` from `clio.deploy`. The others are in `clio` too. Explained in [Where CLIO runs](docs/python/where-clio-runs.md).

### `connect`

```py
connect(
    on: Local | Remote | None = None,
    *,
    workspace: str | os.PathLike[str] = ".",
    banner: bool = True,
    server_env: Mapping[str, str] | None = None,
)
```

Attach to the server `on` names, or start it, and return an open client.

| Argument | Meaning |
|---|---|
| `on` | Where CLIO runs. Default: what `clio.use` set, else `Local()`. |
| `workspace` | The folder the client's runs work in, on the server's machine. Default: the one the script runs from. |
| `banner` | Print the connection line to stderr, once per server however many clients and agents this process has. |
| `server_env` | Environment for a server this call starts (a model provider's key, for example). Ignored when the server already runs: `client.connection.started` says which happened. |

### `use`

```py
use(on: Local | Remote)
```

Make `on` the server every agent in this process runs on by default.

### `Local`

```py
Local(
    port: int | None = None,
    home: str | None = None,
    isolated: bool = False,
    own_vault: bool = False,
    in_process: bool = False,
    launch: bool = True,
    settings: Mapping[str, Any] = ...,
    telemetry: Telemetry | None = None,
    linger: float | None = None,
)
```

A CLIO server on this machine.

| Argument | Meaning |
|---|---|
| `port` | The port to attach to or start on. Default: CLIO's configured port, or a free one for a server with a home of its own. |
| `home` | The folder the server keeps its settings, sessions and plugins in. Default: the person's own CLIO home. |
| `isolated` | Give the server a fresh home in a temporary folder, removed at close. |
| `own_vault` | With `home` or `isolated`: start with an empty vault of keys and sign-ins instead of reading the person's. |
| `in_process` | Run the server inside this process: no second process and no port. |
| `launch` | Start a server when none is running. `False` only attaches. |
| `settings` | Config values for the server this starts, by key, such as `{"limits.lm_call_s": 3600}`. They win over the person's `config.yaml`, which is not changed, and lose to an operator's managed locks. |
| `telemetry` | Where the server this starts sends its spans and metrics. |
| `linger` | Seconds the server this starts stays up after its last client leaves, so the next script attaches to it at once. |

### `Remote`

```py
Remote(
    target: str | Ssh,
    token: Secret | str | None = None,
    port: int = 17800,
    install_root: str = "~/.clio",
    keep: bool = False,
)
```

A CLIO server on another machine: one that runs at a URL, or one reached over SSH.

| Argument | Meaning |
|---|---|
| `target` | Its URL, such as `"https://clio.lab.example"`, or an `Ssh` machine. |
| `token` | Its bearer token. Default: `CLIO_GACT_BEARER_TOKEN`. Not used for a server started over SSH, which gets one of its own. |
| `port` | With `Ssh`: the server's port on that machine's loopback. |
| `install_root` | With `Ssh`: the folder CLIO is installed in there. |
| `keep` | With `Ssh`: leave a server this script started running. |

### `Ssh`

```py
Ssh(
    host: str,
    user: str | None = None,
    port: int | None = None,
    jump: str | None = None,
)
```

A machine reached with the person's own OpenSSH.

| Argument | Meaning |
|---|---|
| `host` | A `Host` of `~/.ssh/config`, or a host name. |
| `user` | The account there. Default: what `~/.ssh/config` says. |
| `port` | The machine's SSH port. Default: what `~/.ssh/config` says. |
| `jump` | A host to go through, as `ssh -J` takes it: `"user@gateway:22"`. |

### `Telemetry`

```py
Telemetry(endpoint: str, headers: Mapping[str, str | Secret] = ...)
```

Send a server's OpenTelemetry spans and metrics to a collector (OTLP over HTTP).

| Argument | Meaning |
|---|---|
| `endpoint` | The collector's URL, such as `"https://otel.example.org"`. |
| `headers` | Sent with every export; a value may be a `Secret`. |

## Secrets and set-up

Explained in [Set-up, secrets and CI](docs/python/setup-and-secrets.md).

### `Secret`

```py
Secret(value: str)
```

A value that is never shown.

- `env(name: str)`: The secret in the environment variable `name`, read when it is used.
- `vault(name: str)`: The secret saved as `name` in CLIO's vault on this machine.
- `file(path: str | os.PathLike[str])`: The text of the file at `path`, without the space around it.
- `reveal()`: The value itself.

### `check`

```py
check(agent: type[Agent] | Agent, **settings)
```

What `agent` lacks to run on this machine; empty when it can.

| Argument | Meaning |
|---|---|
| `agent` | An agent class or instance. |
| `settings` | As for `run`. |

### `setup`

```py
setup(
    agent: type[Agent] | Agent,
    *,
    on_prompt: Callable[[Question], str | Secret | None] | None = None,
    **settings,
)
```

Ask for everything `agent` lacks, save it, and return what is still missing.

| Argument | Meaning |
|---|---|
| `agent` | An agent class or instance. |
| `on_prompt` | Called with each `Question`; returns the answer, or `None` to skip it. Without it the questions are asked in the terminal. |
| `settings` | As for `run`. |

### `Missing`

One thing a script lacks.

| Attribute | Meaning |
|---|---|
| `kind` | What it belongs to. |
| `name` | Which one. |
| `lacks` | What it lacks. |
| `fix` | How to give it, where `clio-agent setup` cannot ask for it. |
| `secret` | What is asked for is hidden while it is typed. |
| `variable` | The environment variable that can give it. |

### `MissingKind`

What a script lacks something for.

One of `MissingKind.model`, `MissingKind.plugin`, `MissingKind.server`, `MissingKind.peer`, `MissingKind.data`.

### `Question`

What `setup` asks `on_prompt` for.

| Attribute | Meaning |
|---|---|
| `item` | What it is for. |
| `text` | What to say to the person. |
| `secret` | Hide what they type. |
| `url` | The page to open, for a sign-in. |
| `code` | The code to type there, for a sign-in on another device. The answer is then not used: the sign-in is watched. |

## The client of a server

An agent connects by itself. These are for the rest of a server. Explained in [Manage a server](docs/python/manage-a-server.md).

### `ClioClient`

```py
ClioClient(
    options: ClioOptions | None = None,
    *,
    timeout: float = 30.0,
    stream_read_timeout: float = 60.0,
    retries: int = 0,
    transport: httpx.BaseTransport | None = None,
    on: Local | Remote | None = None,
    server_env: Mapping[str, str] | None = None,
)
```

A client of one CLIO server. `clio.connect()` makes one.

| Argument | Meaning |
|---|---|
| `options` | Settings for the whole client. Default: CLIO on this machine. |
| `timeout` | The most seconds an ordinary request may take. |
| `retries` | How often a request that only reads is sent again when the connection broke. |
| `transport` | For tests: serves the requests in place of a server. |
| `on` | Where CLIO runs, as for `clio.connect`. |
| `server_env` | Environment for a server this client starts; not used when one already runs. |
| `stream_read_timeout` | Seconds without a sign of life after which a stream is dead. |

- `run(prompt: str, *, files: Sequence[str | os.PathLike[str]] | None = None, images: Sequence[str | os.PathLike[str]] | None = None, timeout: float | None = None, traceparent: str | None = None, **settings: Unpack[SessionSettings])`: Run an agent on `prompt` in a new session and wait for it to finish.
- `session(*, id: str | None = None, agent: str | type[Agent] | None = None, model: str | Provider | None = None, max_turns: int | None = None, max_budget_usd: float | None = None, mode: "edit" | "plan" | None = None, conversation: "science" | "coding" | None = None, title: str = "", metadata: dict[str, Any] | None = None, memory: bool | None = None, effort: Effort | None = None, context: Context | None = None, flow: dict[str, Any] | None = None)`: A new session for several runs, or `id`: continue a session a script made earlier. What is not given takes the server's default.
- `request(method: str, path: str, *, json: Any | None = None, params: Mapping[str, Any] | None = None, content: bytes | None = None, headers: Mapping[str, str] | None = None, timeout: float | None = None)`: Send a request to any route of the server, with this client's sign-in, retries and typed errors. The arguments are those of `request`.
- `close()`: Let go of the server (stopping one this client started when it was the last one attached) and release the connection pool.

### `ClioOptions`

```py
ClioOptions(
    url: str = "",
    token: str | Secret | None = None,
    launch: bool = True,
    workspace: str = ".",
    agent: str | type[Agent] | None = None,
    model: str | None = None,
    max_turns: int | None = None,
    max_budget_usd: float | None = None,
    banner: bool = True,
    provider: Provider | None = None,
)
```

The settings of a `ClioClient` made without `clio.connect()`.

| Argument | Meaning |
|---|---|
| `url` | The server's address. Default: CLIO on this machine. |
| `token` | The server's token. Default: the one this machine has for it, else the variable `CLIO_GACT_BEARER_TOKEN`. |
| `launch` | Start a server on this machine when none answers. |
| `workspace` | The folder that runs work in. Default: the current one. |
| `agent` | An agent class, or the id of an agent the server has. |
| `model` | The model as text: `<provider>/<model>`. |
| `max_turns` | The most model steps a run may take, subagents included. |
| `max_budget_usd` | The most a run may spend, subagents included. |
| `banner` | Print what is about to run, to stderr. |
| `provider` | The model as a provider class. `model` wins over it. |

### `AsyncClioClient`

`ClioClient` for async code: the same methods, awaited.

### `RunSession`

A conversation from `client.session(...)`. It has the methods of `AgentSession` except `change` and `settings`.

### `Action`

What a permission rule does with a call it matches.

One of `Action.allow`, `Action.ask`, `Action.deny`.

### `TaskOrder`

The order `client.tasks.query` gives tasks in.

One of `TaskOrder.oldest`, `TaskOrder.newest`, `TaskOrder.finished`.

### `LandStrategy`

How a peer's branch is put on another one.

One of `LandStrategy.squash`, `LandStrategy.ff_only`, `LandStrategy.auto`.

### `LandOutcome`

What landing a branch did.

One of `LandOutcome.squashed`, `LandOutcome.fast_forward`, `LandOutcome.merged`, `LandOutcome.up_to_date`, `LandOutcome.conflicts`, `LandOutcome.not_fast_forward`.

### `Landing`

```py
Landing(
    *,
    landed: bool = False,
    outcome: clio_agent.client.api.peers.LandOutcome = ...,
    source_branch: str = "",
    target_branch: str = "",
    base_before: str = "",
    base_after: str = "",
    commits: list[clio_agent.client.api.peers.PeerCommit] = ...,
    conflicts: list[str] = ...,
    messages: list[str] = ...,
    updated_checkout: str = "",
    **extra_data,
)
```

What `land` did. Nothing changed unless `landed` is true.

| Argument | Meaning |
|---|---|
| `base_before` | The commit the target was at, and is at now. |
| `conflicts` | The files both changed, when `outcome` is `conflicts`, and what git said. |
| `updated_checkout` | The checkout of the target that has the change now, a path on the server. |

### `PeerSource`

Where a peer comes from.

One of `PeerSource.plugin`, `PeerSource.person`, `PeerSource.script`.

### `PeerCard`

```py
PeerCard(
    *,
    name: str = "",
    description: str = "",
    version: str = "",
    provider: clio_agent.client.api.peers.PeerProvider | None = None,
    skills: list[clio_agent.client.api.peers.PeerSkill] = ...,
    fetched_at: str = "",
    card_url: str = "",
    documentation_url: str = "",
    icon_url: str = "",
    protocol: clio_agent.client.api.peers.PeerInterface | None = None,
    interfaces: list[clio_agent.client.api.peers.PeerInterface] = ...,
    capabilities: clio_agent.client.api.peers.PeerCapabilities = ...,
    input_modes: list[str] = ...,
    output_modes: list[str] = ...,
    auth: clio_agent.client.api.peers.PeerAuth = ...,
    signed: bool = False,
    usable: bool = False,
    problems: list[clio_agent.client.api.peers.PeerProblem] = ...,
    **extra_data,
)
```

An agent's card, read now (`check`), and whether CLIO can call the agent.

| Argument | Meaning |
|---|---|
| `card_url` | Where it was found. |
| `protocol` | What CLIO would call; `None` when it can call nothing the card offers. |
| `signed` | Whether the card carries signatures. CLIO does not verify them. |
| `problems` | Why it is not usable. |

### `StoredPeerCard`

```py
StoredPeerCard(
    *,
    name: str = "",
    description: str = "",
    version: str = "",
    provider: clio_agent.client.api.peers.PeerProvider | None = None,
    skills: list[clio_agent.client.api.peers.PeerSkill] = ...,
    fetched_at: str = "",
    **extra_data,
)
```

What an agent said of itself when a peer was added, or last refreshed.

| Argument | Meaning |
|---|---|
| `fetched_at` | When it was read, in ISO 8601; empty for a card that is not stored. |

### `PeerSkill`

```py
PeerSkill(
    *,
    id: str,
    name: str = "",
    description: str = "",
    tags: list[str] = ...,
    examples: list[str] = ...,
    input_modes: list[str] = ...,
    output_modes: list[str] = ...,
    **extra_data,
)
```

A skill an agent's card lists.

| Argument | Meaning |
|---|---|
| `id` | What `required_skills` takes. |
| `examples` | Requests it is good for, in the agent's words. |

### `PeerProblem`

```py
PeerProblem(*, code: str, message: str = "", **extra_data)
```

Why CLIO cannot call an agent, and what to do about it.

| Argument | Meaning |
|---|---|
| `code` | Such as `a2a_token_required` or `a2a_binding_unsupported`. |

### `PeerAuth`

```py
PeerAuth(
    *,
    required: bool = False,
    schemes: list[str] = ...,
    supported: bool = True,
    token_given: bool = False,
    **extra_data,
)
```

What an agent needs to be called.

| Argument | Meaning |
|---|---|
| `schemes` | Such as `bearer`, `basic`, `api_key`, `oauth2`, `openid` or `mtls`. |
| `supported` | Whether CLIO can give what is required. |

### `PeerInterface`

```py
PeerInterface(
    *,
    binding: str = "",
    version: str = "",
    url: str = "",
    usable: bool = True,
    **extra_data,
)
```

An address an agent answers at.

| Argument | Meaning |
|---|---|
| `binding` | `JSONRPC`, `HTTP+JSON` or `GRPC`. |
| `version` | The version of the A2A protocol spoken there. |
| `usable` | Whether CLIO can call it. |

### `PeerTextSource`

Who says the title or description of a peer that a person added.

One of `PeerTextSource.person`, `PeerTextSource.card`.

## What the client returns

Records of the server. One may carry more fields than its class names: they are in `model_extra`. Explained in [Manage a server](docs/python/manage-a-server.md).

| Record | What it is | Fields |
|---|---|---|
| `AgentInfo` | An agent the server has | `id`, `source`, `name`, `title`, `description`, `parent_id`, `tier`, `specialization`, `keywords`, `tools`, `skills`, `commands`, `enabled`, `metadata` |
| `Session` | A conversation | `id`, `workspace_id`, `parent_session_id`, `title`, `status`, `created_at`, `updated_at`, `message_count`, `model`, `agent`, `tokens_input`, `tokens_output`, `cost_usd`, `mode`, `edit_mode`, `archived`, `metadata` |
| `Message` | A message of a conversation; `message.text()` is what it says | `id`, `session_id`, `turn_id`, `role`, `created_at`, `updated_at`, `parts`, `tokens`, `cost_usd`, `stop_reason`, `error_info`, `metadata` |
| `Part` | A part of a message: text, thinking, a tool call or its result | `id`, `type`, `agent_id`, `text`, `metadata`, `call_id`, `tool_name`, `thought`, `input`, `content`, `is_error`, `cached`, `duration_ms`, `app_instance_id`, `resource_uri`, `source_server`, `data_ref`, `mime_type`, `height`, `review_id`, `artifact_id`, `artifact_version`, `artifact_sha256`, `review_text`, `anchor`, `selected_agent`, `rationale`, `execution_path`, `source`, `trigger`, `compaction_id`, `code`, `summary`, `auto`, `compacted_message_ids` |
| `Tokens` | The tokens of a message | `input`, `output`, `cache_read`, `cache_write` |
| `Workspace` | A folder that agents work in | `id`, `name`, `root_path`, `storage_root`, `created_at`, `updated_at`, `config`, `metadata` |
| `Tool` | A tool the server has | `id`, `name`, `description`, `server_id`, `source`, `owner`, `tags`, `visible_to`, `input_schema`, `output_schema` |
| `PostMessageAck` | The receipt of a message sent | `message_id`, `accepted_at`, `task_handle`, `state`, `idempotent_replay` |
| `PermissionRequest` | Something an agent asked permission for | `id`, `session_id`, `tool_call`, `summary`, `created_at`, `status`, `action`, `resolved_at`, `reason` |
| `PermissionList` | Permission requests, newest first | `permissions`, `metadata` |
| `UserQuestion` | A question an agent asked | `id`, `session_id`, `owner_session_id`, `attended_session_id`, `prompt`, `status`, `kind`, `options`, `allow_freeform`, `created_at`, `updated_at`, `expires_at`, `source`, `turn_id`, `attempt_id`, `answer`, `selected_options`, `answer_metadata`, `answer_input`, `metadata` |
| `ArtifactReview` | A comment on an artifact | `id`, `session_id`, `workspace_id`, `artifact_id`, `artifact_name`, `artifact_version`, `artifact_sha256`, `anchor`, `text`, `status`, `native`, `message_id`, `created_at`, `error` |
| `DocumentManifest` | A document an agent made, and how it can be shown | `artifact_id`, `workspace_id`, `name`, `version`, `sha256`, `mime_type`, `profile`, `content_url`, `anchors`, `native_open`, `rendition_formats`, `missing_characters`, `omitted`, `provenance` |
| `DocumentWorkingCopy` | A document under edit | `id`, `session_id`, `workspace_id`, `artifact_name`, `base_artifact_id`, `head_artifact_id`, `base_version`, `head_version`, `base_sha256`, `last_sha256`, `path`, `writable`, `auto_checkpoint`, `status`, `conflict_head_artifact_id`, `error` |
| `DocumentAnchor` | The place in a document that a comment is about | `profile`, `exact`, `prefix`, `suffix`, `source_path`, `start`, `end`, `page_index`, `quads`, `selector`, `stable_id`, `sheet`, `cell_range`, `slide_id`, `shape_id`, `native_comment_id`, `rect`, `natural_width`, `natural_height`, `crop_asset`, `tag`, `text_excerpt`, `html_excerpt`, `src`, `viewport_width`, `source` |
| `Health` | Whether the server works | `healthy`, `uptime_s`, `overall_status`, `integrations` |
| `Integration` | One part of the server, and whether it works | `name`, `status`, `detail`, `summary`, `config_source`, `next_action`, `endpoint`, `required` |
| `Capabilities` | What the server can do, and its versions | `contract_version`, `backend`, `capabilities`, `transports`, `auth`, `extensions` |
| `Metrics` | Numbers of the server since it started | `uptime_s`, `sessions`, `messages`, `tokens`, `cost`, `latencies` |
| `MetricsSessions` | Its conversations | `total`, `active`, `by_status` |
| `MetricsMessages` | Its messages | `total`, `by_role` |
| `MetricsTokens` | Its tokens | `input_total`, `output_total`, `cache_read_total`, `cache_write_total` |
| `MetricsCost` | Its cost | `total_usd`, `by_provider` |
| `MetricsLatencyStat` | How long something takes | `count`, `p50_ms`, `p95_ms`, `max_ms` |
| `LMProvider` | The model the server uses when nobody names one | `configured`, `provider_id`, `provider`, `api_base`, `model`, `temperature`, `max_tokens`, `context_length`, `chosen_context`, `context_window`, `is_reasoning`, `native_tool_calling`, `thinking_budget`, `transport`, `state`, `status_message`, `error`, `operation_id`, `provider_options`, `presets` |
| `LMProviderPreset` | A provider the server knows, and how to reach it | `id`, `provider_id`, `label`, `provider`, `litellm_prefix`, `api_base`, `suggested_model`, `requires_api_key`, `auth_method`, `is_authenticated`, `description`, `status`, `status_message`, `configuration_fields`, `supports_runtime_sizing`, `managed_service_id` |
| `ModelUse` | The model a run uses, and whether the script or the server named it | `provider_id`, `model_id`, `source`, `key` |
| `SessionsAPI` | The class of `client.sessions` |  |
| `MessagesAPI` | The class of `client.messages` |  |
| `WorkspacesAPI` | The class of `client.workspaces` |  |
| `PermissionsAPI` | The class of `client.permissions`: requests that wait for an answer |  |
| `DocumentsAPI` | The class of `client.documents`: reviews and working copies of documents |  |
| `ResourcesAPI` | The class of `client.resources`: files uploaded to a workspace |  |

## Errors

Explained in [Errors](docs/python/errors.md).

| Error | Raised when | A kind of |
|---|---|---|
| `ClioSDKError` | The base of every error below, except those that are a `ValueError` | `Exception` |
| `ServerSetupError` | Something was missing or wrong before the run; nothing ran | `ClioSDKError` |
| `SetupRequired` | Keys, sign-ins or secrets are missing; `.missing` lists them | `ServerSetupError` |
| `MissingSetting` | Only inputs of the agent's plugins are missing | `SetupRequired` |
| `MissingModel` | Neither the script nor the server names a model | `ServerSetupError` |
| `ModelNotReachable` | The server cannot use the model | `ServerSetupError` |
| `ProviderNotAllowed` | The organization's policy does not allow the model's provider | `ModelNotReachable` |
| `ProviderNotConfigured` | Another name of `MissingModel` | `ServerSetupError` |
| `AgentNotAvailable` | The server cannot run the agent; the message lists why | `ServerSetupError` |
| `MarketplaceNotInstalled` | A marketplace could not be installed, or lacks the plugin named | `ServerSetupError` |
| `DataSourceUnavailable` | A data source could not be attached or read | `ServerSetupError` |
| `SecretNotDelivered` | A workflow's step needs a secret that its server cannot be given | `ServerSetupError` |
| `SessionAttended` | The conversation was started in the app, where a person answers | `ServerSetupError` |
| `SettingRefused` | The server does not have a launch setting the script asks for | `ServerSetupError` |
| `ServerUnavailable` | No CLIO server answers, or it refused the token | `ServerSetupError` |
| `ServerStartFailed` | A server could not be started | `ServerSetupError` |
| `VersionMismatch` | The script and the server are different CLIO versions | `ServerSetupError` |
| `SshUnavailable` | The machine cannot be reached with `ssh`; `.reason` says why | `ServerUnavailable` |
| `ServerClaimFailed` | The port on the other machine is taken | `ServerSetupError` |
| `AgentDefinitionError` | An agent class is wrong | `ValueError` |
| `PluginDefinitionError` | A plugin class is wrong | `ValueError` |
| `ProviderParseError` | `Provider.parse` could not read its text | `ValueError`, `ArgumentTypeError` |
| `SecretUnavailable` | A `Secret` names something that is not there | `ClioSDKError` |
| `RunFailed` | `result.raise_for_status()` on a run that did not complete | `ClioSDKError` |
| `OutputUnavailable` | `result.output` on a run that has none | `ClioSDKError` |
| `ResultUnavailable` | Part of a result is read after the connection closed, or too early | `ClioSDKError` |
| `RunInFlight` | A conversation is asked to run while it runs | `ClioSDKError` |
| `NothingRunning` | `steer()` on a conversation that is not running | `ClioSDKError` |
| `SteeringRefused` | A peer takes no message while it works; `.reason` says why | `ClioSDKError` |
| `RetryRefused` | The server did not run a turn again; `.reason` says why | `ClioSDKError` |
| `UploadFailed` | A file could not be given to the run | `ClioSDKError` |
| `ModelCannotSeeImages` | Images were given to a model that takes none | `UnsupportedError` |
| `ClioConnectionError` | The server did not answer, or the connection broke | `ClioSDKError` |
| `ClioAPIError` | The server refused a request; the base of those below | `ClioSDKError` |
| `NotFoundError` | There is no such thing on the server | `ClioAPIError` |
| `InvalidRequestError` | The server does not accept a value | `ClioAPIError` |
| `ConflictError` | Something is busy, or changed meanwhile | `ClioAPIError` |
| `PermissionDeniedError` | A rule, or the server's sign-in, refuses it | `ClioAPIError` |
| `UnsupportedError` | The server cannot do this | `ClioAPIError` |
| `ServiceUnavailableError` | A part of the server is not there now | `ClioAPIError` |
| `InternalServerError` | The server failed | `ClioAPIError` |
| `WorkflowError` | A workflow cannot run as written | `ValueError` |

## For plugin authors

`clio` also holds what a plugin is written with. A script that runs agents needs none of it. Explained in [SDK reference](docs/sdk/reference.md).

### `Plugin`

What a plugin brings, as attributes of a class. Its id comes from the class name and its description from the docstring. An attribute that is not in these tables is an error, unless its name starts with an underscore.

What it brings:

| Attribute | Meaning |
|---|---|
| `network` | The hosts its code and pages reach: `["api.example.org"]` |
| `capabilities` | What its code uses of `PluginHost` (`Capability`) |
| `requirements` | The Python packages it needs: `["pymatgen>=2026.1"]` |
| `runtimes` | The programs its tools run on, which CLIO installs (`Runtime`) |
| `catalogs` | Folders with A2UI catalogs |
| `commands` | Functions a person runs by typing a name, such as `/read-log` |
| `flows` | `Flow` classes an agent can run on |
| `hooks` | Functions called as the agent works (`@hook`) |
| `instructions` | What the agent's work means, added to its prompt |
| `mcp` | MCP servers of its own (`McpServer`) |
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

### `RoleKind`

What the model of a role gives back.

One of `RoleKind.text`, `RoleKind.classifier`.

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

### `Connection`

A connection a person can save in CLIO, whose token or key a request can carry.

One of `Connection.ndp`, `Connection.globus`, `Connection.github`, `Connection.google_drive`, `Connection.dropbox`, `Connection.box`, `Connection.argonne`, `Connection.anthropic`, `Connection.openai`, `Connection.gemini`, `Connection.openrouter`, `Connection.mercury`.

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

### `view_data`

```py
view_data(name: str)
```

Declare a function a page reads by `name`: `async def study(request: dict, host: PluginHost)`.

### `Runtime`

A program CLIO installs, for `runtimes` on a plugin's class.

One of `Runtime.chromium`, `Runtime.tectonic`, `Runtime.documents`, `Runtime.ripgrep`, `Runtime.github_cli`.

### `Platform`

A system a plugin runs on, for `platforms` on its class.

One of `Platform.linux`, `Platform.darwin`, `Platform.windows`.

| Name | What it is |
|---|---|
| `Pack` | A plugin that only names other plugins |
| `PromptFile` | A prompt read from a file of the plugin |
| `native_tool` | Claims a tool CLIO has for the plugin that brings it |
| `host_call` | The server's side of a call from code the agent runs |
| `Flow` | What a message runs, in place of the agent's own loop |
| `Workflow` | Steps, each done by an agent, and which step waits for which |
| `Step` | One step of a workflow |
