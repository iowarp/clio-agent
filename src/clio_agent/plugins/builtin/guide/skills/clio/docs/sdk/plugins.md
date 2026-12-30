---
title: "Plugin reference"
description: "Every file a CLIO plugin may contain, the fields each accepts, and the rules CLIO checks when it loads and resolves a plugin."
source: https://clio.iowarp.ai/docs/sdk/plugins/
---

# Plugin reference

Every file a CLIO plugin may contain, the fields each accepts, and the rules CLIO checks when it loads and resolves a plugin.

A plugin is a folder in the [Agent Plugins 1.0.0](https://agent-plugins.org/specification) format. The portable parts, `plugin.json`, `skills/` and `mcp.json`, are readable by any client that supports the format. Everything specific to CLIO is under `ai.iowarp.clio/`.

```text
pdf/
  plugin.json manifest
  mcp.json tool servers
  skills/
    work-with-pdfs/
      SKILL.md
  ai.iowarp.clio/
    plugin.py identity and requirements
    tools/ Python tools
    hooks/ hook functions
    subagents/ defined subagents
    flows/ flows
    commands/ slash commands
    prompt/ fragments and prompt files
    a2ui/ interactive catalogs
```

Every folder is optional. Python under `ai.iowarp.clio/` is imported only once its marketplace is trusted. The folder is imported as a private package, so a plugin's modules can import each other with relative imports (`from ..audit import Audit`).

## plugin.json

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
  "name": "spectroscopy",
  "version": "0.1.0",
  "description": "Find peaks in spectra, review them, and report.",
  "author": {"name": "Spectroscopy Lab"},
  "license": "BSD-3-Clause",
  "keywords": ["spectroscopy"],
  "extensions": {"ai.iowarp.clio": {"requires": ["workspace"]}}
}
```

The manifest accepts only the format's ten fields: `$schema`, `name`, `version`, `description`, `author`, `homepage`, `repository`, `license`, `keywords` and `extensions`. Another field is ignored with a warning. `$schema` must be the URL above. `name` is the plugin's id: 1 to 64 characters of lowercase letters, digits, `-` and `.`, starting and ending with a letter or digit.

`extensions["ai.iowarp.clio"]` holds CLIO's fields. Any other field there fails the load.

| Field | Meaning |
|---|---|
| `kind` | `plugin`, the default, or `pack`. |
| `requires` | Plugins this one cannot work without, as [plugin references](docs/sdk/agents.md#plugin-references): `["shell"]`, `["pdf@^1"]`. |
| `members` | A pack's members. Required for a pack. |
| `model` | Model requirements: `tool_calling`, `vision`, `context_tokens`, `output_tokens`. |
| `prefers` | Model preferences: `model`, `provider`, `effort`. They guide the choice and never block. |
| `connections` | Saved MCP connections the plugin uses, mapping a tool namespace to a connection name on the CLIO host: `{"home": "home-assistant"}`. See [Extensions](https://clio.iowarp.ai/docs/extensions/). |
| `follows` | A [connector](https://clio.iowarp.ai/docs/connectors/) id. While that connector is enabled, the plugin is offered under **Connectors** in a conversation's plugin picker and in the agent editor, and the person adds it where it is needed; enabling the connector adds it nowhere. A conversation that has it drops it, with the reason `connector_off`, while the connector is off. It must also bind the connector in `connections`: `{"paraview": "paraview"}`. See [Connectors and apps](docs/sdk/connectors.md#a-plugin-that-follows-a-connector). |
| `catalogs` | Ids of built-in interactive catalogs the plugin brings. |
| `workflow_state` | The typed `workflow_state` vocabulary the plugin's agents and subagents return. At most one resolved plugin may declare one. |
| `defer` | `true` or `false`: the default for every tool and server of the plugin that does not say otherwise. `true` lists them by name only until the agent loads them with `search_tools`. See [Tools loaded when needed](docs/automations-and-long-runs.md#scripts-and-background-commands). |
| `servers` | Settings for the plugin's MCP servers, by server name. See [Server settings](#server-settings). |
| `kernel_bindings` | Python bound into `run_code` scripts under a name. See [Script bindings](#script-bindings). |

## plugin.py

`ai.iowarp.clio/plugin.py` declares one `Plugin` or `Pack`, as a class or an instance. It holds identity and requirements only. When both files state the id, version, kind, `requires` or `members`, they must agree (`plugin_declaration_conflict`).

```python
from clio import Pack, Plugin, Requires

class Spectroscopy(Plugin):
    id = "spectroscopy"
    version = "0.1.0"
    requires = ["workspace"]
    model = Requires(context_tokens=64_000)

# In another plugin: a pack, whose only content is its members.
documents = Pack("documents", ["pdf", "docx", "xlsx", "pptx", "latex", "opendocument"])
```

## Packs and requirements

A **pack** is a plugin whose only content is membership: `kind: "pack"` and a non-empty `members` list. A pack with skills, servers, tools, hooks, subagents or flows is refused (`pack_invalid`). Membership is removable: a person can remove one member and keep the rest.

A **requirement** is not removable on its own. Removing a plugin from a conversation also removes every plugin that requires it, and the app shows which ones leave before anything changes. `core` can never be removed.

**Model requirements** add up. A conversation's model must meet the requirements of its agent and of every resolved plugin, so removing a plugin can relax them. When the chosen model falls short, sending is refused with the unmet requirements, the plugins that need them, and the models that meet them.

## Tools

`ai.iowarp.clio/tools/*.py` contributes Python tools:

```python
from clio import tool

@tool(read_only=True)
def find_peaks(path: str, min_height: float = 0.0) -> dict:
    """Find the local maxima in a two-column CSV spectrum (x, intensity)."""
```

`@tool` works bare or with options: `name` (defaults to the function's name), `description` (defaults to the docstring), `read_only`, and the three settings below. The arguments' names, types and defaults become the tool's parameters. The function may be ordinary or `async`. A flow calls a tool by name with a mapping of its arguments, and reads the value it returned as `result.value`.

A plugin can also claim one of CLIO's built-in tools by name, which is how CLIO's own plugins bring them:

```python
from clio import native_tool

shell_bash = native_tool("shell_bash")
```

Both forms take three settings, the plugin's defaults for the tool:

- `defer=True` lists the tool by name only until the agent loads it with `search_tools`; `defer=False` keeps it listed.
- `callers`: `"direct"` (the agent calls it; scripts cannot), `"code"` (only `run_code` scripts call it, and its description stays out of the prompt) or `"both"`.
- `permission`: `"allow"`, `"ask"` or `"deny"`. The person's rules override it, and it overrides the confirmation policy. `"deny"` hides the tool from the agent.

```python
send_report = native_tool("send_report", permission="ask")

@tool(read_only=True, callers="code")
def list_spectra(folder: str) -> list[str]:
    """List the spectrum files in a folder."""
```

An unknown value fails the load. A deployment's `tools.callers` and `tools.permissions` settings override the plugin's, and a person can change each tool in the plugin's **Tools** tab; see [Choose what CLIO may do](docs/security-and-sandbox.md).

Claiming a name CLIO does not have is an error (`native_tool_unknown`). Tool names are shared by every plugin in a conversation: two plugins that bring the same name cannot be used together (`tool_collision`). To use a built-in tool in your plugin, require the plugin that already brings it (`"requires": ["shell"]`) instead of claiming it again. [What's available](docs/sdk/available.md) lists which plugin brings each tool.

## Tool servers

`mcp.json` declares MCP servers. It holds exactly `$schema` (`https://agent-plugins.org/schemas/1.0.0/mcp.schema.json`) and `mcpServers`:

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
  "mcpServers": {
    "spectra": {
      "type": "stdio",
      "command": "uvx",
      "args": ["spectra-mcp", "--cache", "${PLUGIN_DATA}/cache"]
    }
  }
}
```

| Type | Fields |
|---|---|
| `stdio` | `command`: a bare program name, or a `./` path inside the plugin. `args`, `env`, and `cwd`: a `./` path, `${PLUGIN_ROOT}` or `${PLUGIN_DATA}`. |
| `streamable-http`, `sse` | `url`: `https`, or `http` only on `localhost`, `127.0.0.1` or `::1`. `headers`. |

`${PLUGIN_ROOT}` is the installed plugin's folder and `${PLUGIN_DATA}` a folder that persists for the plugin across updates. Both are expanded in `args`, `env` and `cwd` and set in the server's environment; `env` may not set them.

Any other `${NAME}` in `env` or `headers` is a secret of the person's. They give it once, where CLIO shows the plugin, and it reaches only the servers of this plugin that name it. Until then the server does not start (`needs_secret`); `${NAME:-text}` lets it start without one. For a value that is not secret, list a setting (`settings` in the manifest) called `NAME`, which may also be used in `args`, `cwd` and `url`. To sign in to other machines as the person, name their SSH agent with `"SSH_AUTH_SOCK": "${CLIO_SSH_AGENT:-}"` or their Kerberos ticket with `"KRB5CCNAME": "${CLIO_KERBEROS_TICKET:-}"` in `env`; the plugin's card says so. A name that is none of these is refused as `plugin_variable_undeclared`. CLIO's own environment is never read for a plugin, and its servers do not inherit it.

Servers start the first time one of their tools is used, in the conversation's workspace. A server's tools are named after the server, for example `web_fetch` from a server named `web`. An invalid entry is skipped with `mcp_server_invalid`. Two plugins declaring the same server name cannot be used together (`mcp_server_collision`).

### Server settings

`extensions["ai.iowarp.clio"].servers` sets, for each MCP server the plugin declares:

| Field | Meaning |
|---|---|
| `defer` | `true` lists the server's tools by name only until the agent loads them; `false` keeps them listed. Unset, a server is deferred when its tool descriptions are larger than a small share of the model's context. |
| `description` | What the server is for, shown beside its tool names while they are deferred. Without it, the server's own MCP instructions are used, or the plugin's description when the plugin has one server. `plugin check` warns (`deferred_server_undescribed`) when a server has neither. |
| `callers`, `permission` | Defaults for all of the server's tools, with the values above. |
| `tools` | Per tool, by the server's own tool name: `callers` and `permission` only. |

```json
"extensions": {"ai.iowarp.clio": {"servers": {"spectra": {
  "defer": true,
  "description": "Spectrum files: list, read and fit.",
  "tools": {"delete_spectrum": {"permission": "ask"}}
}}}}
```

## Skills

`skills/<name>/SKILL.md` is a skill in the Agent Skills format:

```markdown
---
name: peak-fitting
description: How to choose a peak-height threshold and judge whether a peak is noise.
---

# Peak fitting
...
```

`name` must equal the folder's name: lowercase letters, digits and single hyphens, up to 64 characters. `description` is 1 to 1024 characters. A skill that breaks these rules is skipped with a `skill_invalid` warning. Only the names and descriptions of a conversation's skills are in the prompt; the agent loads a skill's text when it needs it. Files next to `SKILL.md`, such as references and scripts, travel with it. Two plugins providing the same skill name cannot be used together (`skill_collision`).

## Prompt fragments

A Markdown file under `ai.iowarp.clio/prompt/` with a `section` in its frontmatter is a fragment of the agent's prompt:

```markdown
---
id: shell.prefer-gh
section: capabilities
when: {tools: [shell_bash]}
---
For GitHub work, use the GitHub CLI (`gh`) through the shell.
```

| Field | Rule |
|---|---|
| `id` | Starts with `<plugin id>.`. Lets a person's agent drop or replace the fragment. |
| `section` | `capabilities` or `domain`. `guidelines` and `rendering` belong to `core`. |
| `when` | Optional. `tools`: the fragment applies when a resolved tool has that name or starts with `<entry>_`. `plugins`: it applies when every listed plugin is resolved. |

The prompt has five sections, always in this order: the agent's identity (`You are {name}, {role}.`), guidelines, rendering, capabilities and domain. Within a section, fragments follow the plugins' resolution order, then file order. Templating is limited to `{{agent.id}}`, `{{agent.name}}`, `{{agent.role}}` and `{{env.NAME}}`, the value of the plugin's own setting `NAME`. A name that is no setting of the plugin is refused as `plugin_variable_undeclared`. No part of CLIO's environment reaches a prompt.

Write fragments that stand alone and carry only what the model cannot infer from tool descriptions and skills. Describe what a capability does; never claim it is the only way to do something, since a competing plugin may sit beside yours. A fragment above about 150 tokens produces a `fragment_budget` warning.

A Markdown file under `prompt/` without a `section` is a plain prompt file, used by a subagent's `PromptFile`.

## Hooks

`ai.iowarp.clio/hooks/*.py` declares hooks with `@hook`:

```python
from clio import hook

@hook("tool_call", tools=r"fs_write_file|fs_edit_file")
def protect_raw_data(ev):
    path = "/" + str((ev.tool_input or {}).get("filepath", "")).replace("\\", "/")
    if "/data/raw/" in path:
        return {"decision": "deny", "reason": "data/raw/ holds the instrument's original files."}
    return None
```

`@hook(event, *, id="", before=None, after=None, tools="", fail_closed=False)`:

- `event` is one of the events below.
- `tools` is a regular expression that must match a tool's whole name, for the tool events.
- `id` defaults to the function's name. The full id is `<plugin>.<id>`.
- `before` and `after` order this hook relative to other hook ids. A name without a dot means a hook of the same plugin.
- `fail_closed=True` makes a crash or a timeout in this hook refuse the action, on events that can refuse.

| SDK event | Runs | Can refuse |
|---|---|---|
| `tool_call` | Before a tool runs | Yes |
| `tool_result` | After a tool returns | No |
| `tool_batch` | After a round of tool calls | No |
| `prompt_submit` | When the person sends a message | Yes |
| `stop` | When the agent finishes | Limited |
| `answer` | When the turn's answer is settled | No |
| `session_start`, `session_end` | At the start and end of a conversation | No |
| `subagent_start`, `subagent_stop` | At the start and end of a child conversation | No |
| `pre_compact` | Before the conversation is compacted | No |
| `before_model` | Before each request to the model | Yes |
| `after_model` | After each model response | No |

The function receives a `HookEvent` with `event`, `session_id`, `turn_id`, `cwd`, `tool_name`, `tool_input`, `prompt`, `payload` and `answer`. It returns:

- `None` to allow;
- a mapping with `decision` (`allow` or `deny`), `reason` and `additional_context`, which reaches the agent;
- for `answer`, a mapping with `note` (a line under the answer), `check` (`{"passed": bool, "text": str}`) or `answer` (a revised answer, shown as a revision with `reason`; the original stays one click away).

Raising `PermissionError` denies with its message. Any other exception is reported as a hook failure, which refuses the action only with `fail_closed`. A hook has 30 seconds.

A conversation's hooks run child to parent: the plugins an agent subclass or a person adds run before those its parent carried. `before` and `after` then adjust the order, and a cycle stops resolution (`hook_cycle`). Plugin hooks run before the hooks in your `hooks.json` files; see [Hooks and automation](https://clio.iowarp.ai/docs/hooks/).

## Subagents

`ai.iowarp.clio/subagents/*.py` defines specialists:

```python
from clio import PromptFile, Subagent

peak_reviewer = Subagent(
    "peak-reviewer",
    prompt=PromptFile("prompt/peak_reviewer.md"),
    description="Checks found peaks against the raw spectra and says which ones are noise.",
    plugins=["workspace"],
    tools=["fs_read_file", "find_peaks"],
)
```

| Field | Meaning |
|---|---|
| `id` | The subagent's id, which flows, workflows and the delegating agent use. |
| `prompt` | A `PromptFile` relative to `ai.iowarp.clio/`, or the prompt as text. A missing file is `prompt_file_missing`. |
| `description` | When to use it. The delegating agent reads this. |
| `plugins` | The plugins it carries, besides `core` and the plugin that defines it. |
| `tools` | Optional. The only tools it may call, besides `core`'s. Each must come from its plugins (`subagent_tool_unavailable`). |
| `prefers` | A `Prefers` for its model. |
| `flow` | Its flow. The default is `react`. |
| `max_iters` | The most steps of its loop; 0 uses CLIO's default. |
| `structured_outputs` | Typed outputs, such as `{"workflow_state": True}` for a subagent that returns the plugin's `workflow_state`. |
| `internal` | `True` for a subagent only the plugin's own code starts; no agent is offered it. |

A subagent arrives and leaves with its plugin. It runs as its own conversation, composed like the main prompt with its prompt in the identity section, and its plugins cannot be changed while it runs. For a general helper started with only a task, use the `delegation` plugin's `spawn_agent_task` instead of defining a subagent.

## Commands and catalogs

`ai.iowarp.clio/commands/*.md` become slash commands in conversations whose agent resolves the plugin. `ai.iowarp.clio/a2ui/<id>/catalog.json` declares an interactive catalog: the components the conversation can render. The catalogs a conversation resolves decide what it can display and feed the rendering section of its prompt. See [Interactive views and controls](docs/widgets.md).

## Flows

`ai.iowarp.clio/flows/*.py` holds `Flow` classes. See [Write a flow](docs/sdk/flows.md).

## Script bindings

A plugin can bind plain Python into every `run_code` script under a name, so a script
writes `await stream.open("printer")` instead of raw tool calls. CLIO's built-in
`streaming` plugin declares its `stream` binding this way:

```json
"extensions": {"ai.iowarp.clio": {"kernel_bindings": {
  "stream": {
    "source": "ai.iowarp.clio/kernel/stream.py",
    "requires": ["open_stream"],
    "host": "ai.iowarp.clio/host/stream.py"
  }
}}}
```

- `source` is a file under `ai.iowarp.clio/`. It runs in the script's process with
  `tools` and `ToolError` available, and its `export` object is bound under the
  binding's name. It may import only the Python standard library; `plugin check`
  compiles it and rejects any other import.
- `requires` lists the tools the binding calls. An agent gets the binding only when
  its scripts can call every one of them, so a blocked or removed tool removes the
  binding.
- `host`, optional, is a module of [`host_call`](docs/sdk/reference.md#host_call)
  functions that answer the binding's reserved calls (`__<binding>_<name>__`) in the
  CLIO backend without a tool call each. The stream binding's writes use this, and
  each write presents the key that the gated `open_stream` call returned.
- The name must be a Python identifier and may not be `tools`, `ToolError`,
  `__builtins__` or `__name__`.

Bindings are executable parts: they load only from a trusted plugin, and a changed
binding needs the trust step again.

## Trust and executable parts

A plugin's executable parts are `mcp.json`, `.mcp.json`, `hooks/hooks.json`, every `.py` file under `ai.iowarp.clio/`, and the scripts an imported hook runs. Its text parts are everything else. A marketplace you add loads only text until you trust it, and an update that changes an executable part waits for the trust step again, while the version you trusted earlier stays in use. Text-only updates need no trust step. See [Trust and executable parts](docs/extensions-catalog.md#trust-and-updates).

## Plugins from Claude Code

CLIO installs Claude Code plugin marketplaces as they are. A plugin's `dependencies` become requirements, or a pack when it has no content of its own. `.mcp.json`, `skills/`, `hooks/hooks.json`, `agents/*.md` and `commands/*.md` become tool servers, skills, hooks, subagents and commands, and Claude Code's tool names map to CLIO's (`Read` to `fs_read_file`, `Bash` to `shell_bash`, and so on). See [Claude Code marketplaces](docs/extensions-catalog.md).

## Checks

`clio-agent plugin check <folder>` loads a plugin, a marketplace or a Claude Code layout exactly as an install does, resolves each plugin, and runs every agent's full resolution. Errors fail it with exit status 1; warnings do not.

| Code | Meaning |
|---|---|
| `prompt_file_missing` | A subagent's `PromptFile` does not exist. |
| `plugin_declaration_conflict` | `plugin.py` and `plugin.json` disagree. |
| `pack_invalid` | A pack with content of its own, or without members. |
| `native_tool_unknown` | A claimed built-in tool does not exist. |
| `tool_collision`, `skill_collision`, `mcp_server_collision` | Two plugins bring the same name. |
| `subagent_tool_unavailable` | A subagent's `tools` names a tool its plugins do not bring. |
| `hook_cycle` | `before` and `after` form a cycle. |
| `flow_missing` | An agent selects a flow no resolved plugin provides. |
| `plugin_not_installed`, `plugin_version_mismatch`, `plugin_ambiguous` | A plugin reference does not resolve to exactly one installed version. |
| `plugin_untrusted` | An agent resolves an untrusted plugin with executable parts. |
| `skill_invalid`, `mcp_server_invalid` | Warnings: an entry was skipped. |
| `fragment_budget` | Warning: a fragment is above about 150 tokens. |
| `deferred_server_undescribed` | Warning: an MCP server has no description to show while its tools are deferred. |
| `kernel_binding_import`, `kernel_binding_syntax`, `kernel_binding_no_export` | A script binding imports outside the standard library, does not compile, or defines no `export`. |
| `kernel_binding_missing`, `kernel_binding_outside` | A script binding's source cannot be read or lies outside the plugin. |
