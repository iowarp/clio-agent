# The CLIO Python SDK: define and run an agent from a script

The plan for the script SDK, with its decisions settled (section 17). Dec 22, 2026. Branch `claude/amazing-newton-5l6ve3`, on `develop`
at `c8387be95` (0.9.7.8).

This plan covers one agent: how a script defines it, runs it, configures everything CLIO
can do around it, and reads back everything CLIO produced. Orchestration (chains, flows,
workflows written in a script) is left for a later plan; section 14 says where it will
attach.

Nothing in this plan is built unless an example is marked as working today. Each example is marked:

- **[today]** works on this branch as written;
- **[client]** needs SDK work only (`src/clio/`, `src/clio_agent/client/`);
- **[server]** needs server work too.

Claims about today's code cite `file::symbol` and were read on `develop` at `c8387be95`.
Paths are relative to `src/clio_agent/` unless they start with another folder. Section
16.3 lists what reading could not settle.

Contents:

1. What the SDK is
2. The map of CLIO's capabilities
3. Defining an agent
4. Marketplaces and plugins
5. What a script brings itself
6. Models
7. Running
8. Results
9. Settings, and where they live
10. The outside world
11. Where CLIO runs
12. The rest of the server, from a script
13. Errors
14. What this plan leaves out
15. Server changes
16. Phases
17. Decisions
18. Found on the way

---

## 1. What the SDK is

### 1.1 Three things a script does

```python
from clio import ClaudeCode
from clio.marketplace.default import Science, ndp, relay


class Triage(Science):                                      # 1. define
    """A bug triager that reproduces a report, finds its root cause and fixes it."""

    model = ClaudeCode("claude-sonnet-5-5")
    plugins = [relay, ndp]


result = Triage.run("Triage issue #42 in https://github.com/acme/app")   # 2. run
print(result.text, result.usage.cost_usd)                                 # 3. read back
```
**[client]** for this spelling. The same run works **[today]** in the older spelling
(`examples/sdk/triage.py`: `ClioOptions(agent=Triage, provider=...)`, `ClioClient`).

1. **Define.** An agent is a Python class. What it is made of comes from marketplaces
   (plugins) and from the script itself (instructions, skills, tools, MCP servers).
2. **Run.** `Triage.run(...)` for the simple case, an instance for a configured one, a
   session for a conversation.
3. **Read back.** Text, a typed value, files, artifacts, usage, the trace.

### 1.2 The rules the rest follows

**The class is the definition; an instance is a configuration.** To change what an agent
is (its plugins, skills, tools, role), write a subclass, which is a new agent with its own
id. To change how it runs (model, workspace, sandbox, limits), make another instance.
Passing a definition attribute to an instance is a `TypeError` that says to subclass.

**The server holds the defaults; the script states the specifics.** The server's settings
are right for a person in the desktop app. A script states only what it cares about, and
everything else falls through. Precedence for every setting:

1. `run(...)` or `session(...)` arguments;
2. instance arguments, `Triage(model=...)`;
3. class attributes, nearest subclass first;
4. the server's value.

When none supplies a required value, the run fails before it starts with a typed reason
that says what is missing and how to give it.

**A script run is unattended by default.** SDK scripts are embedded in larger programs,
including inside CLIO itself. A run never stops to ask a person. This is today's contract
(`gact/unattended.py`) and it stays: permissions are granted, a person's deny rules still
apply, questions are answered "the user is not available", and plugins the agent needs
are trusted and recorded. Whatever needs a person (a sign-in, a key) happens before a
run, as set-up (10.3). A script can choose to answer the agent itself, through callbacks
it must supply (7.8); nothing ever waits on a person who is not there.

**Every value has a recorded source.** Each run records the value of every setting it
used and where it came from: `run`, `instance`, `class:<Name>` or `server`. The banner
prints it, `result.settings` holds it, the root session stores it. Nothing changes
silently.

**Same version, or fail.** A script runs against a server of its own CLIO version. On
connecting, the client compares versions (`client/types.py::Health.version`) and fails
with `VersionMismatch` when they differ. There are no per-feature capability checks.

**Nothing is unreachable.** Every server capability has a place in the SDK (section 2).
Until a typed wrapper exists for one, `client.request(method, path, ...)` reaches it.

### 1.3 The two findings that shape the design

**The server can do far more than a script can ask for.** The server registers 597
routes in 128 files; `ClioClient` uses about 38 (`client/client.py`). A script today
cannot stop a run, upload a file, download an artifact, list models, enable a connector,
attach a data source or add a schedule, although the server does all of these. Section 2
maps every area.

**Most run settings are one value per server process.** The server already stores some
settings per session: model, reasoning effort per message, approval mode, plan mode, the
plugin set, limits, memory off. Everything read through `conf.resolve` is one value for
the whole process, because `conf.py::ConfigStore.resolve` takes no session: tool
permissions, PTC callers, the fast model, timeouts, compaction, the sandbox. Network
rules are per workspace. Section 9 says how a script sets each kind, with two small
general mechanisms where the old plan had one change per setting.

---

## 2. The map of CLIO's capabilities

Every area of the server, what the SDK offers for it, and where this plan covers it. "API
today" counts routes on `develop`; "Client today" is what `ClioClient` has.

| Area | API today | Client today | In the SDK | Section |
| --- | --- | --- | --- | --- |
| Agent definition | agents come from marketplaces; user agents are parent plus delta | on this branch: a class sent as `script/<id>` | the `Agent` class, inheritance, `plugins` / `without` | 3 |
| Plugins and marketplaces | install, trust, update, pin, inspect (20 routes) | none | imported plugin objects; `Marketplace(...)`; `client.plugins` | 4, 12 |
| Script content | upload plugin files to the private library (`plugins/local.py::create_local`) | none | `instructions`, `skills`, `tools`, `hooks`, `mcp`, `subagents` on the class | 5 |
| Models | session model, per-message effort, fleet accounts, fast model, helper roles | session model only | `model`, `effort`, `sampling`, `fast_model`, `subagent_models`; `client.models` | 6 |
| Sessions and messages | create, list, patch, delete, post, search, queue, steer | create, list, get, update, delete, fork, post | `run`, `stream`, `session`; `client.sessions` | 7, 12 |
| Streaming | SSE with resume; 16 typed events and about 35 more | typed events, resume | `stream()` with every event typed | 7.3 |
| Control | cancel, retry, fork, undo, rewind, export, import, move | fork only | `timeout=`, `cancel()`, `steer()`, `retry()`, `rewind()`, `export()` | 7.4 |
| File input | resumable upload, folder attach, image parts, references | workspace paths only | `files=[...]`, `images=[...]`, uploaded when the server cannot see them | 7.2 |
| Typed result | none for a root session (subagents have `structured_outputs`) | none | `output_schema=`, `result.output` | 8.2 |
| Artifacts and documents | list, bytes, lineage, tables, rasters, documents | first page of the list; documents | `result.artifacts` with `read_bytes()` / `save()`; `client.artifacts` | 8.3 |
| Files changed | diffs per session and message, revert | none | `result.changes`, `change.revert()` | 8.3 |
| Usage and cost | tree usage per model | yes | `result.usage` | 8.4 |
| Trace and provenance | semantic trace, execution provenance, lineage, science log | none | `result.trace()`, `result.provenance()` | 8.5 |
| Telemetry | OpenTelemetry export over OTLP (`telemetry/exporter.py`), off by default | none | `telemetry=` on a server the script starts | 9.7 |
| Tasks and subagents | query, observe, wait, cancel, pause, results | started and settled events | `result.tasks`; `session.tasks` | 8.6 |
| Permissions and policies | approval mode, rules, workspace grants | list and respond | `tool_policy`, `mode`; `client.policies` | 9.3 |
| Tool settings | per-tool permission and callers (deployment and plugin) | none | `tool_policy` | 9.3 |
| Sandbox | fence on or off and mechanism, per process; write roots per workspace | none | `sandbox=Sandbox(...)` | 9.4 |
| Network | allow and record; deny mode and host rules per workspace | none | `Sandbox(network=...)` | 9.5 |
| Memory | documents, search, proposals, switches, recall | none | `memory=`; `client.memory` | 9.6 |
| Context and compaction | preferences, manual compaction, context files | none | `context=` settings; `session.compact()` | 9.6 |
| Connectors and MCP | catalog, values, enable, saved servers, OAuth, logs | none | plugin inputs (`configure=`); `McpServer`; `client.connectors`, `client.mcp` | 10.1 |
| Sign-ins and secrets | one vault, unified sign-in subjects, `clio-agent auth seed` | bearer token only | `Secret`; `clio.setup`; `client.auth` | 10.3 |
| Data sources | nine providers attached per workspace | none | `data=[...]`; `client.sources` | 10.4 |
| Compute | relay sites, jobs, cancel, pull results; infrastructure targets | none | the relay plugin; `client.compute` | 10.2 |
| Where CLIO runs | local server; attach to a URL; SSH deploy through Desktop; relay deploy as agent tools | attach, or start locally | `on=Local()`, `Remote(url)`, `Remote(Ssh(...))` | 11 |
| Schedules | cron, one-shot and delayed turns per session | none | `session.schedule(...)`; `client.schedules` | 12 |
| Workspaces and files | CRUD, list, read, grants | CRUD | `workspace=`; `client.workspaces` | 12 |
| Questions and interactions | list, answer, respond | questions only | `attended=Attended(...)` for a script that answers; `client.interactions` | 7.8, 12 |
| Health and lifecycle | health, capabilities, attached clients, shutdown | health, capabilities | connection lifecycle | 11 |

What a marketplace plugin can declare that a script still cannot after this plan is in
section 5.8, each with the reason.

---

## 3. Defining an agent

### 3.1 The class

```python
from clio import Agent, ClaudeCode
from clio.marketplace.default import shell, workspace


class Triage(Agent):
    """A bug triager that reproduces a report, finds its root cause and fixes it."""

    model = ClaudeCode("claude-sonnet-5-5")
    plugins = [workspace, shell]


print(Triage.run("parse_duration('1h30m') returns 1800").text)
```
**[client]**

| Attribute | Default | Meaning |
| --- | --- | --- |
| `id` | the class name in kebab case: `BugTriage` gives `bug-triage` | addressed as `script/<id>` on the server |
| `role` | the docstring's first sentence, lower-cased at its first letter | completes "You are {name}, {role}." (`plugins/compose.py::compose`) |
| `name` | the class name | shown in pickers and in the identity line |
| `description` | the whole docstring | shown in pickers |
| `version` | `"0.0.0"` | matched by version ranges |
| `flow` | `"react"` | the flow the agent runs as its own work |
| `plugins` | none of its own | added to what the parent carries (3.2) |
| `without` | none | dropped from what the parent carries |
| `requires`, `prefers` | empty | what model the agent needs, and would like (`clio/model.py`) |
| `instructions`, `skills`, `tools`, `hooks`, `mcp`, `subagents` | none | what the script brings itself (section 5) |

Today `id` and `role` must be written out, and nothing is checked until `Agent.spec()`
runs (`clio/agent.py::Agent.spec`). In this plan a class is checked when it is defined,
in `__init_subclass__`, so a mistake is a traceback at the class statement:

```
Traceback (most recent call last):
  File "triage.py", line 6, in <module>
    class Triage(Agent):
clio.AgentDefinitionError: Triage.without names 'browser', which Triage does not
inherit. It inherits: core, memory, guide, builder.
```
**[client]**

What can be checked at definition: the id's form, plugin objects and references, a plugin
in both `plugins` and `without`, a `without` entry that is not inherited, a skill folder
without `SKILL.md`, a tool without a docstring. What only the server can check: whether a
plugin named by a string exists, and collisions between a script tool and an installed
plugin's tool. Those fail when the agent is sent, before any model call
(`plugins/script_agents.py::save_script_agent` resolves before it saves).

### 3.2 Inheritance: `plugins` adds, `without` drops

```python
from clio.marketplace.default import Science, browser, delegation, hdf5, pandas, web


class Reader(Science):
    """Reads HDF5 files and reports what they hold."""

    plugins = [hdf5, pandas]              # added to everything Science carries
    without = [browser, web]              # dropped from what Science carries


class Triage2(Triage):                    # a new agent, id "triage2"
    """Triage with delegation and no shell."""

    plugins = [delegation]
    without = [shell]
```
**[client]**, with one marketplace change below.

Today a subclass's `plugins` list replaces its parent's (`clio/agent.py::Agent.spec`,
`seen = current`), which is why shipped agents write `Parent.plugins + [...]`. Under this
plan the lists are a union along the class chain, so `Parent.plugins + [...]` keeps
working and means the same thing.

Two shipped agents rely on replacement to drop defaults: `BareboneAgent` (`["core"]`) and
`SpotterAI` (`["core", "spotter"]`). They move to `without`:

```python
class SpotterAI(Agent):
    """..."""
    plugins = [spotter]
    without = [memory, guide, builder]
```

This has to land safely for installed CLIOs, because an installed CLIO now follows the
marketplace's `main` branch from a floor commit (`plugins/service.py`,
`DEFAULT_MARKETPLACE_BRANCH`, `DEFAULT_MARKETPLACE_COMMIT`):

- The marketplace commit that adopts `without` raises `min_clio_version` in
  `ai.iowarp.clio/marketplace.json` to the CLIO release that has it. An older CLIO then
  stays on the commit before it (`plugins/marketplace_updates.py::clio_version_compatible`).
- That CLIO release raises its floor commit to the same marketplace commit, so it never
  runs the older `SpotterAI` under the new rule.
- A third-party marketplace that used a short list to drop a parent's plugins changes
  meaning: its agent gains the parent's plugins. This cannot be detected. It goes in the
  release notes with the fix (`without`).

The same `min_clio_version` step is already owed by this branch for another reason: its
marketplace branch imports the SDK from `clio`, which older CLIOs do not have (section 18, item 1).

### 3.3 The shipped agents are importable

```python
from clio.marketplace.default import Barebone, Ndp, Science, Standard
```
**[client]**

`Standard` (workspace, shell, web, literature, documents, visuals, connected data,
delegation, orchestration, browser), `Science` (Standard plus scientific method and the
science log), `Ndp`, and the domain agents (`Factorio`, `Alembic`, `Earthscope`, ...) are
classes a script can subclass. The module is generated from the marketplace checkout the
SDK was built with, the way `client/providers.py` is generated from the provider catalog
(`scripts/generate_client_providers.py`), with a `--check` step in CI
(`.github/workflows/ci.yml` already runs generated-file checks).

A subclass of a shipped agent is sent to the server as "that agent, plus these changes",
not as a flat plugin list:

```json
{"id": "triage", "extends": "clio/science@^1", "add": ["clio-relay", "ndp"],
 "remove": [], "role": "a bug triager that ...", "name": "Triage"}
```
**[server]**, small.

The reason is that the class chain crosses from the script to the server. The script's
copy of `Science` comes from the marketplace snapshot the SDK was built with. The
server's copy comes from the marketplace it has installed, which follows a branch and can
be newer. Sending a flat list would freeze the script's older copy of `Science`. Sending
the parent and the changes lets the server use its own. The server already resolves
exactly this shape for a person's saved agents (`plugins/user_agent.py::UserAgent`:
`extends`, `add`, `remove`, with `extends` held to a major version). A script agent adds
what a saved agent cannot change: `role`, `flow`, `requires`, `prefers`. An agent whose
chain is all in the script (`class Triage(Agent)`) is sent whole, as today.

### 3.4 An agent without `core`

```python
from clio.marketplace.default import Barebone

print(Barebone.run("Explain Landlock in two sentences.", model=ClaudeCode("claude-haiku-5")).text)


class Raw(Barebone):
    """For attention attribution: the model sees only the person's text."""

    role = ""                             # no system message at all
```
**[server]**

`Barebone` is `Agent` without `core`, `memory`, `guide` and `builder`. It has no tools
and its system prompt is its role alone, so nothing keeps the loop going and it answers
like a chat model. It is a child of `Agent` written with `without`; there is no special
flow for it.

Dropping `core` is refused today in two places (`clio/agent.py::Agent.spec`, "must carry
the 'core' plugin"; `plugins/resolve.py`, `core_not_removable`), and `BareboneAgent`
works around it with `bare = True`, which carries `core` and strips its prompt and tools
at run time (`gact/agents/resolution.py::apply_session_tool_allowlist`). What the change
takes:

1. Allow `core` in `without` for an agent definition. Keep `core_not_removable` for a
   person's + menu, where removing it is a mistake.
2. Make `react` a flow the runtime always has. Today it is a three-line flow inside the
   core plugin (`plugins/builtin/core/ai.iowarp.clio/flows/react.py`), so an agent
   without `core` fails with `flow_missing`.
3. Fire core's injections only when the session carries `core`.
4. Offer `submit` only when the agent has another tool or a typed result is asked for.
5. Remove `bare`. An agent without plugins and with `role = ""` is the same thing, and
   two ways to make one agent is one too many.

### 3.5 Conversation mode

> Replaced by decision 15 in section 17: the mode is how the app presents a conversation
> and is not a setting. The text below is kept as it was written.

A session has a conversation mode, `science` or `coding`, and the server's default is
`science`. The mode adds plugins to any agent: `science` adds `scientific-method` and
`science-log` (`plugins/modes.py::MODE_LAYERS`). The client never sends the field today,
so every script agent quietly gets the science layer.

```python
class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    conversation = "coding"               # no science layer
```
**[client]**. The SDK always sends the mode it resolved, and `result.settings` shows it
and its source. `Barebone` and its subclasses send `coding`.

---

## 4. Marketplaces and plugins

### 4.1 Three words, kept apart

- A **plugin** is the only thing an agent is composed of. It comes from a marketplace
  and is imported: `from clio.marketplace.default import relay`.
- An **MCP server** reaches an agent only inside a plugin: in the plugin's `mcp.json`,
  or through a saved connection the plugin names.
- A **connector** is the server's record of one outside service: which MCP server
  reaches it, what it needs (an address, a value, a secret, a sign-in), and the values a
  person gave (`connectors/__init__.py`, `catalogs/connectors/*.yaml`). A connector
  reaches a conversation through its plugin (`connectors/follow.py`). A script never
  imports a connector; it imports the plugin and gives its inputs (10.1).

### 4.2 The default marketplace is imported

```python
from clio.marketplace.default import Standard, Science, Ndp          # agents
from clio.marketplace.default import workspace, shell, web, hdf5     # plugins
from clio.marketplace.default import documents, manufacturing        # packs
```
**[client]**

Each plugin object carries the plugin's id, its title and description as a docstring, the
tools it declares, the subagents it defines and the inputs it accepts. A misspelled name
is an `ImportError` when the script loads, and an editor completes the names.

```python
shell.tools.shell_bash                    # a tool, for tool_policy (9.3)
delegation.subagents.explore              # a subagent, for subagent_models (6.4)
hdf5 >= "2.1"                             # a version range: "hdf5@>=2.1"
```

A plugin object is an id with facts attached. The server still resolves by id against
what it has installed (`plugins/resolve.py::resolve_agent`), so a plugin the server's
marketplace no longer has fails there, naming it.

### 4.3 Another marketplace

```python
from clio.marketplace import Marketplace

acme = Marketplace("github.com/acme/lab-plugins", ref="v1.4.0")     # git, pinned
ours = Marketplace.path("../our-plugins")                           # a folder


class Lab(Standard):
    """Runs our lab's spectra analysis."""

    plugins = [acme.plugin("spectra"), ours.plugin("fitting")]


Chem = acme.agent("chemist")              # an agent that marketplace ships
Chem.run("Fit the peaks in run42.h5")
```
**[client]**, over routes that exist.

Before the agent is sent, the client installs each marketplace the class names
(`POST /v1/plugins/marketplaces {source, ref, commit, name}`,
`plugins/store.py::PluginStore.install`). An unattended run trusts what its agent needs
and records it (`gact/session_run_setup.py::prepare_run`); `result.trusted` lists it.

`Marketplace.path` reads the folder when the script loads, so a wrong plugin id fails
there:

```
clio.AgentDefinitionError: ../our-plugins has no plugin 'fiting'. It has: fitting, spectra.
```

A git marketplace is checked when the agent is sent. A marketplace folder is also the
way to bring anything section 5 does not cover (5.8).

### 4.4 Giving a plugin its inputs

A plugin that needs an address, a path or a key is called with them:

```python
from clio import Secret, Url
from clio.marketplace.default import ase, home_assistant


class Steward(Standard):
    """Answers questions about the house and operates it."""

    plugins = [home_assistant(url=Url("http://homeassistant.local:8123"),
                              token=Secret.env("HA_TOKEN"))]


class Chemist(Science):
    """Runs electronic-structure calculations."""

    plugins = [ase(orca=Path("/opt/orca_6_0_1/orca"))]
```
**[server]**, in section 10.1, which walks through where each value goes.

Inputs are settings, so an instance or a run can give different ones without a new
class:

```python
old = Chemist(configure=[ase(orca=Path("/opt/orca_5_0_4/orca"))])
Chemist.run("...", configure=[ase(orca=Path("/scratch/orca-dev/orca"))])
```

---

## 5. What a script brings itself

A script can give an agent instructions, skills, tools, hooks, MCP servers and subagents
of its own, with no plugin folder and no marketplace:

```python
import triage_skill                                   # ./triage_skill/SKILL.md
from clio import Agent, McpServer, Secret, Subagent, tool
from clio.marketplace.default import Standard


@tool
def open_issue(title: str, body: str) -> str:
    """Open a follow-up issue in the team tracker and return its URL."""
    return tracker.create(title, body).url


class Triage(Standard):
    """A bug triager that reproduces a report, finds its root cause and fixes it."""

    instructions = "Reproduce before you fix. Never change a test to make it pass."
    skills = [triage_skill]
    tools = [open_issue]
    mcp = [McpServer.http("docs", "https://mcp.example.org/mcp",
                          headers={"Authorization": Secret.env("DOCS_TOKEN")})]
```
**[server]**

### 5.1 How it travels: the script plugin

Everything a class brings is packed into one plugin, sent with the agent and never shown
as something the user installs. This is the earlier decision ("take any tool and skill
and put them into a plugin, and hide that from the user"), and the server has most of it
already:

- A plugin can be uploaded as a map of files (`plugins/local.py::create_local`,
  `POST /v1/plugins/local {name, files}`).
- A script's agent already has a store and a route on this branch
  (`plugins/script_agents.py`, `PUT /v1/agents/script`).

The script plugin is named after its agent, lives in a marketplace of its own (`script`)
and is replaced when the class changes. It is left out of the plugin library and the +
menu, and it is shown, as "from the script", wherever the agent's composition is shown:
the composed prompt and `GET /v1/sessions/{sid}/agent`. Hiding it there would make those
views wrong.

Trust: a script plugin holds content the person running the script wrote. An unattended
run trusts it and records that, as it does for any plugin its agent needs. It runs
nothing in the server except MCP servers the script declared, which start inside the
write fence like any plugin's (`tools/mcp_confine.py::confine_stdio_server`).

### 5.2 Instructions

```python
class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    instructions = """\
    Reproduce the bug before you change anything.
    Fix the root cause with the smallest change, and add a regression test.
    """
```
**[server]**, with the script plugin.

There is no per-session prompt field today; prompt text comes only from plugins
(`plugins/compose.py::compose`). `instructions` becomes one prompt fragment of the script
plugin, in the `domain` section, after everything the agent's plugins say. A subclass's
instructions follow its parent's. This is for telling the agent what the work means. It
is not a place to pile up rules against one observed failure (`.claude/CLAUDE.md`,
superseding principle 3).

### 5.3 Skills

A skill is a folder with a `SKILL.md`. A script imports it from wherever it is:

```text
myscript.py
triage_skill/SKILL.md
team/skills/release_notes/SKILL.md
team/skills/release_notes/template.md
```

```python
import triage_skill                                   # ./triage_skill/
from team.skills import release_notes                 # ./team/skills/release_notes/
from clio import Skill

style = Skill.dir("~/shared/house-style")             # anywhere on disk


class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    skills = [triage_skill, release_notes, style]
```
**[server]**, with the script plugin.

There is no special `skills` folder. `import clio` adds an import hook, so a folder that
holds a `SKILL.md` and no `__init__.py` imports as a skill object by its ordinary Python
path. A misspelling is an `ImportError`. Two limits to state plainly:

- The folder's name must be a Python name, so `release_notes`, not `release-notes`. The
  skill's own name comes from its frontmatter, as today (`plugins/loader.py::_skills`).
  `Skill.dir(path)` takes any folder.
- Editors do not know the hook, so they offer no completion for these imports.

The skill's folder travels whole in the script plugin. The agent sees its name and
description and loads the body with `load_skill` (`gact/agents/skill_runtime.py`).

### 5.4 Tools

```python
from typing import Literal

from pydantic import BaseModel

from clio import tool


class Filter(BaseModel):
    state: Literal["open", "closed"] = "open"
    assignee: str | None = None


@tool
def open_issue(title: str, body: str, labels: list[str] | None = None) -> str:
    """Open an issue in the team tracker and return its URL."""
    return tracker.create(title, body, labels or [])


@tool(read_only=True, title="Search tickets", timeout=15)
async def tickets(filter: Filter, limit: int = 50) -> list[dict]:
    """List tickets that match a filter."""
    return await tracker.search(filter.model_dump(), limit)
```
**[server]**

`@tool` exists (`clio/tools.py::tool`: `name`, `description`, `title`, `read_only`,
`defer`, `callers`, `permission`). Its arguments come from the function's signature, and
its docstring is what the agent reads. `timeout=` is new: the server has no per-tool
timeout setting (`tools/mcp_executor.py::_clean_tool_timeouts` takes none from
configuration).

**A script's tool runs in the script.** The function keeps its closures, its open
connections, its own dependencies and its secrets:

```python
def make_triage(db):
    @tool(read_only=True)
    def find_customer(email: str) -> dict:
        """Look up a customer by email in the CRM."""
        return db.customers.find_one(email=email)      # the open connection stays here

    class Triage(Standard):
        """Reproduces a customer's bug report."""

        tools = [find_customer]

    return Triage


make_triage(connect("crm")).run("alice@example.org reports a crash on login")
```

How a call reaches the script: the session's own connection carries it. When the agent
calls a script tool, the server records the call, publishes it on the session's event
stream and waits; the client, which is already reading that stream for the run, executes
the function and posts the result. The server already has this shape for an MCP task
that needs input from outside (`gact/external_task_inputs.py`; interaction kind
`mcp_task_input` in `gact/interaction_types.py`, answered through
`POST /v1/sessions/{root}/interactions/{id}/respond`). A script tool call is one more
kind on the same rails.

Why this way, against the two alternatives:

| | Runs in the script, over the session's connection | Script hosts a loopback MCP server | Source copied into the plugin, runs in the server |
| --- | --- | --- | --- |
| Closures, open connections, the script's own packages | yes | yes | no |
| Works with a remote server | yes | no: the server cannot reach the script | yes |
| Needs a listening port | no | yes | no |
| Passes the server's network rules | nothing to pass | bypasses them: URL servers are dialed from inside the server process (`tools/mcp_config.py`) | runs inside the server, outside the fence |
| The script's code runs in the server | no | no | yes |

What follows from it:

- **The script must be running.** If the script has exited and someone continues the
  session in the app, a script tool call fails at once with the typed reason
  `script_tools_offline`, and the agent is told so. It does not wait.
- **A tool is outside the fence.** It runs as the script, with the script's rights. The
  banner says so. `tool_policy` (9.3) decides whether the agent may call it.
- **One row in the transcript.** A script tool call shows as one action row with its
  title, like a plugin's Python tool (`gact/agents/tool_instrumentation.py::plugin_tool`).
  This is a new tool surface, so it follows the tool authoring steps
  (`docs/tool-result-presentation.md`): the request, the result, and the pending, failed,
  interrupted and offline cases, shown in chat and Evidence.

### 5.5 MCP servers

A server the script defines is a server of the script plugin: it is written into that
plugin's `mcp.json` and started by the same code as any plugin's server
(`plugins/servers.py::server_declarations`).

```python
from clio import McpServer, PluginRoot, Secret

docs = McpServer.http(
    "docs", "https://mcp.example.org/mcp",
    headers={"Authorization": Secret.env("DOCS_TOKEN")},
)

stats = McpServer.stdio(
    "stats",
    command="uv",
    args=["run", "--project", PluginRoot / "stats_server", "stats-mcp"],
    env={"LOG_LEVEL": "warn", "STATS_KEY": Secret.env("STATS_KEY")},
    files=["stats_server/"],              # shipped in the script plugin
    tools=["describe", "histogram"],      # only these are offered
    start_timeout=120,
)


class Analyst(Standard):
    """Answers questions from the team's document index and statistics."""

    mcp = [docs, stats]
```
**[server]**, with the script plugin.

| Argument | Meaning | Today |
| --- | --- | --- |
| `command`, `args`, `env`, `cwd` | the stdio entry | the four fields `mcp.json` allows (`plugins/manifest.py::validate_server`) |
| `url`, `headers` | the HTTP entry (`type: streamable-http`, or `sse`) | same |
| `files=` | folders and files shipped with the plugin, so the server's code exists on the machine CLIO runs on | the plugin's files |
| `PluginRoot`, `PluginData` | typed markers for `${PLUGIN_ROOT}` and `${PLUGIN_DATA}` (`plugins/servers.py::_expand`) | exist as strings |
| `Secret.env(NAME)` | a secret, allowed in `env` and `headers` only; in `args` it is a definition error | new for script servers (10.3) |
| `tools=` | offer only these tools | exists for connector entries (`connectors/listing.py::offered`); new for a plugin's own server |
| `optional=` | default `False`: a server that fails to start fails the run before its first turn. `True`: the agent is told the server is missing | today a failed start never fails a session (`tools/mount_failures.py::record`); the strict default is new |
| `start_timeout`, `timeout` | seconds to start; default seconds per call | per-server `timeout` exists for a person's `mcp.yaml` (`tools/mcp_config.py::_spec_from_mapping`) |

Lifetime: the CLIO server starts the process when it prepares the session, inside the
write fence, with the workspace as its working folder. It is shared by the sessions of
that workspace and stopped when idle (`tools/workspace_fleet.py`, `tools/reaper.py`). The
script never holds the process.

### 5.6 Subagents

```python
from clio import Prefers, Subagent

critic = Subagent(
    "critic",
    prompt="You review a proposed fix. Say what is wrong with it, with evidence.",
    description="Reviews a fix before it is applied.",
    plugins=[workspace],
    effects="read",                        # cannot write
    prefers=Prefers(effort="high"),
)


class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    subagents = [critic]
```
**[server]**, with the script plugin.

`Subagent` exists with these fields (`clio/subagent.py`). It is data, so the client
writes it into the script plugin's `subagents/` as a generated module. The agent
delegates to it with the delegation tools it already has; the script does not route
(`.claude/CLAUDE.md`, superseding principle 1).

### 5.7 Hooks

A hook is a function CLIO calls at a point in the agent's loop. It can look, add context,
or refuse.

```python
from clio import hook


@hook("tool_call", tools="shell_.*", fail_closed=True)
def no_force_push(event):
    if "push --force" in event.arguments.get("command", ""):
        raise PermissionError("Force pushes are not allowed in this job.")


@hook("stop")
def tests_must_pass(event):
    if not tests_pass():
        return {"decision": "deny", "reason": "The tests still fail. Fix them before you finish."}


class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    hooks = [no_force_push, tests_must_pass]
```
**[server]**, with script tools.

`@hook` exists with 14 events (`clio/hooks.py::hook`, `HOOK_EVENTS`): `tool_call`,
`tool_result`, `tool_batch`, `prompt_submit`, `stop`, `answer`, `session_start`,
`session_end`, `subagent_start`, `subagent_stop`, `pre_compact`, `before_model`,
`after_model` and `prompt_expansion`. A hook returns nothing, or a decision (`allow` or `deny`) with a reason and optional
context, or raises `PermissionError` to refuse
(`gact/hooks/plugin_hooks.py::PythonHookAdapter`). A `stop` hook that denies sends the
agent back to work, up to the server's cap (`gact/hooks/stop_loop.py`).

A script's hook runs in the script, like a script's tool, over the same connection
(5.4): the server publishes the event, waits, and the client answers with the function's
return. What that costs and what it needs:

- **One round trip per matching event.** For `tool_call` that is one per tool call, a
  few milliseconds to a local server and more to a remote one. `tools=` limits which
  calls match. The model-call events (`before_model`, `after_model`) are the ones to use
  sparingly.
- **When the script is gone.** A hook with `fail_closed=True` refuses the call with the
  typed reason `script_hooks_offline`. Any other hook is skipped, and the skip is
  recorded with the same reason.
- **A hook can only tighten.** It cannot grant what a rule or `tool_policy` denies.

### 5.8 What still needs a plugin folder

These are files or server-side code in a plugin today, and this plan does not give them a
class attribute. A script brings them by pointing at a folder with
`Marketplace.path(...)` (4.3).

| Component | Why not from the class |
| --- | --- |
| Flows and workflows as files | orchestration; section 14 |
| Commands, injections | prompt machinery for a person's session; a script sends its own prompts |
| Kernel bindings and host calls for `run_code` | code that runs inside the script kernel or the server |
| A2UI catalogs, tabs, navigation pages | surfaces for a person; a script has none |
| Accounts, elicitation, setup, `workflow_state`, packs | manifest declarations of a published plugin |

---

## 6. Models

### 6.1 The main model, at each layer

```python
class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    model = ClaudeCode("claude-sonnet-5-5")                    # class


local = Triage(model=Ollama("qwen3"))                          # this instance
local.run("...")                                               # ollama/qwen3
Triage.run("...", model=Anthropic("claude-opus-5"))            # this run
```
**[client]**. The session's model is already a per-session field
(`gact/sessions.py::Session.model`), and the provider classes exist
(`client/providers.py`, one per catalog entry).

From a command line:

```python
parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
args = parser.parse_args()
Triage.run("...", model=args.model)       # None falls through to the class, then the server
```
**[today]** for `Provider.parse` and its argparse error.

With no model in the script, the run uses the server's default for new sessions
(`gact/session_defaults.py::SessionDefaults`), then the server's active model. With none
there either, it fails before it starts:

```
clio.MissingModel: Summarizer has no model, and the CLIO server at
http://127.0.0.1:17800 has no default model. Set one of:
  - on the class:   model = ClaudeCode("claude-sonnet-5-5")
  - for this run:   Summarizer.run(..., model=Anthropic("claude-sonnet-5-5"))
  - on the server:  choose a model in CLIO, or set CLIO_LM_PROVIDER and CLIO_LM_MODEL
```
**[client]**

**The connection check tests the model the run will use.** Today the client checks that
the server has a default model (`client/connection.py::_check_provider`), which wrongly
stops a script that names its own model when it attaches to a server with none. The check
becomes: can this server reach this model (is the provider signed in, or its key
present)? When it cannot:

```
clio.ModelNotReachable: Triage runs on anthropic/claude-sonnet-5-5, and the CLIO server
at http://127.0.0.1:17800 cannot reach it: no API key. Set ANTHROPIC_API_KEY in this
script's environment, pass Anthropic("claude-sonnet-5-5", api_key=Secret.env("MY_KEY")),
or run: clio-agent setup
```
**[client]**, reading `GET /v1/fleet` and `GET /v1/auth/subjects/model:<provider>`.

### 6.2 Effort and sampling

```python
from clio import Effort, Sampling


class Reviewer(Standard):
    """Reviews a change."""

    effort = Effort.high
    sampling = Sampling(temperature=0.2, seed=7)


Reviewer.run("Review the diff", effort=Effort.max)            # this run
```
**[client]** for effort, **[server]** for sampling.

- **Effort** is real per message (`gact/message_contract.py::MessageBehavior.reasoning_effort`:
  `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`). The SDK sends it
  with every message of the run. The session-level field (`metadata.effort`) is display
  only today: nothing applies it to a turn (`gact/session_defaults.py::session_effort`
  has no reader on the turn path). The server should apply it when a message names none,
  so the app and the SDK agree.
- **Sampling** (temperature, top_p, top_k, seed, max_tokens, penalties) has no per-agent
  or per-session path today: an agent's parameters carry only `max_iters`
  (`gact/agents/resolution.py::resolution_agent_def`). It becomes a per-session setting
  (9.2). The place it is applied already exists (`providers/lm_spec.py::build_spec` reads
  the agent's parameters).

### 6.3 The fast model

CLIO uses a second, cheaper model for helper work: titles, judging a goal, extracting
memory, the explorer. It is one setting, `fleet.fast`; when unset, CLIO uses the fast
family of the main model's account, else the main model
(`gact/fleet/fast_model.py::fast_identity`).

```python
class Researcher(Standard):
    """Surveys the literature on a question."""

    model = ClaudeCode("claude-opus-5")
    fast_model = ClaudeCode("claude-haiku-5")
```
**[server]**: `fleet.fast` is one value per server today; it becomes a per-session
setting (9.2).

The individual helper roles (`goals`, `variants`, `permissions`, `memory_extract`,
`memory_consolidate`, `explore`, `guide`, `optimize`; `gact/fleet_settings.py::ROLES`)
and the search assistant each fall back to the fast model. They stay server settings,
reachable through `client.models.settings` (section 12), and are not agent attributes:
they are the server's wiring, not part of what an agent is.

### 6.4 Subagent models

A plugin defines subagents, and each may state the model it prefers
(`clio/subagent.py::Subagent.prefers`). When the main agent starts one, the model is
chosen in this order (`gact/fleet/selection.py::choose_model`,
`gact/fleet/child_model.py::choose_child_model`):

1. the model the main agent named in the call;
2. the subagent's own preference;
3. the main agent's model.

A script can set a default for a subagent, which slots in between 1 and 2:

```python
from clio import Main
from clio.marketplace.default import deep_research, delegation


class Researcher(Standard):
    """Surveys the literature on a question."""

    plugins = [deep_research]
    model = ClaudeCode("claude-opus-5")
    subagent_models = {
        delegation.subagents.explore: ClaudeCode("claude-sonnet-5-5"),
        deep_research.subagents.critic: Main,      # the main model, whatever it is
    }


Researcher.run("...", subagent_models={delegation.subagents.explore: Main})   # merged by key
```
**[server]**: a new entry in the chain `choose_model` already walks, read from the
session tree's settings.

`Main` is a marker, not a model. `critic: ClaudeCode("claude-opus-5")` would pin that
model even when a run overrides the main model; `critic: Main` follows it. A subagent the
script defines itself states its model where it is defined (`Subagent(..., prefers=...)`,
5.6).

### 6.5 Keys and accounts

A provider that takes a key reads it from the environment by default, or is given one:

```python
Triage(model=Anthropic("claude-sonnet-5-5"))                                    # ANTHROPIC_API_KEY
Triage(model=Anthropic("claude-sonnet-5-5", api_key=Secret.env("TEAM_KEY")))
Triage(model=Anthropic("claude-sonnet-5-5", api_key=Secret(vault.get("anthropic"))))
```

Where the key goes depends on whose server it is (section 11):

- **A server the script starts** inherits the script's environment
  (`serve.py::ensure_server`), so a key in the environment is simply there. A key passed
  as `Secret(...)` is placed in that server's environment only. **[today]** for both.
- **A server the script attaches to** has its own keys. The script's key is not there,
  and the only key route today saves it for the person, for good
  (`POST /v1/auth/subjects/model:<id>/complete {api_key}`). A key for one run needs new
  server work: the session names a credential by reference, the secret is held in the
  server's memory for that session tree and never written to the vault. The field for
  the reference exists and is unused (`gact/types.py::AgentDef.credential_ref`).
  **[server]**. Until then, a key for an attached server is refused with a typed error
  that says to save it once with `clio-agent setup`.

Providers a person signs in to (`ClaudeCode`, `Codex`, `Copilot`, the ALCF gateways)
take no key. Section 10.3 covers their sign-in.

---

## 7. Running

### 7.1 Three forms

```python
# The class: one call, the class's settings.
result = Triage.run("parse_duration('1h30m') returns 1800")

# An instance: its own settings and its own connection.
local = Triage(model=Ollama("qwen3"), workspace="~/src/app", max_turns=40)
a = local.run("Fix the failing test in test_durations.py")     # a new conversation
b = local.run("Now add type hints to durations.py")            # another new conversation

# A session: one conversation across runs.
with local.session() as chat:
    chat.run("Read durations.py and tell me what it does")
    chat.run("Fix the bug you found")
```
**[client]**

```python
class Agent:
    def __init__(self, **settings): ...
    def run(self, prompt, *, files=None, images=None, output_schema=None,
            output_retries=None, timeout=None, **settings) -> RunResult: ...
    def stream(self, prompt, **same) -> RunStream: ...
    def session(self, *, id=None, title="", **settings) -> AgentSession: ...
    def close(self) -> None: ...                    # also a context manager
    async def arun(...), astream(...), asession(...)
```

- `Triage.run(...)` on the class is `Triage().run(...)` on a default instance that is
  made on first use and closed when the script exits.
- An instance opens its connection on its first run (section 11) and keeps it. Many
  instances can exist; two instances that run on the same server share it.
- Each `run` is a new conversation. `session()` keeps one; `session(id=...)` continues
  an earlier one, including one started in the app.

```
TypeError: Triage(plugins=...) is not possible: an instance changes settings only.
A different set of plugins is a new agent: class Triage2(Triage): plugins = [...]
```

The settings an instance, a session or a run accepts:

| Setting | Meaning | Section |
| --- | --- | --- |
| `model`, `effort`, `sampling`, `fast_model`, `subagent_models` | models | 6 |
| `workspace` | the folder the run works in; default: the folder the script runs from | 7.6 |
| `mode` | `Mode.edit` (default), `Mode.plan` (reads and proposes, changes nothing) | 9.3 |
| `conversation` | `science` or `coding` | 3.5 |
| `max_turns`, `max_budget_usd`, `timeout` | limits | 7.5 |
| `output_schema`, `output_retries` | the typed result | 8.2 |
| `tool_policy` | which tools the agent may call, and how | 9.3 |
| `sandbox` | the fence: what commands may write, read, see and reach | 9.4, 9.5 |
| `memory`, `context` | memory and context handling | 9.6 |
| `configure` | inputs of the agent's plugins | 10.1 |
| `data` | data sources the workspace must have | 10.4 |
| `on` | where CLIO runs | 11 |
| `attended`, `approval` | callbacks that answer the agent, and the approval mode they answer under | 7.8 |
| `title`, `metadata`, `banner` | the session's title and free metadata; the start-up banner | |

### 7.2 Giving the run files and images

```python
result = Triage.run(
    "Why does this crash? The log and a screenshot are attached.",
    files=["logs/crash.log", "/data/run42/output.h5"],
    images=["screenshot.png"],
)
```
**[client]**, over routes that exist.

Today `run(files=)` can only name paths inside the server's workspace
(`client/run.py::message_parts`, a `context_ref` part). Under this plan:

- A path inside the workspace is referenced, as today.
- Any other file is uploaded first (`POST /v1/workspaces/{wid}/resources`, resumable,
  `gact/routes/resources.py::create_resource`) and attached as a `resource_ref` part.
  This is what makes files work against a remote server.
- An image is sent as an `image` part. A model that takes no images refuses it before
  the turn (`gact/message_submission.py::request_takes_images`), and the SDK raises that
  as `ModelCannotSeeImages`.

### 7.3 Streaming

```python
from clio import MessagePartDelta, RunResult, TaskSettled, TaskStarted, ToolCallCompleted, ToolCallStarted

for event in Triage.stream("Fix the failing test"):
    match event:
        case MessagePartDelta():   print(event.text_append, end="", flush=True)
        case ToolCallStarted():    print(f"\n[{event.tool}]")
        case ToolCallCompleted():  print(f"[{event.tool} {'ok' if event.ok else 'failed'}]")
        case TaskStarted():        print(f"\n[subagent {event.label}]")
        case TaskSettled():        print(f"[subagent {event.label}: {event.status}]")
        case RunResult():          print(f"\n{event.status}: ${event.usage.cost_usd}")
```
**[today]** for these events with `ClioClient.session().stream()`; **[client]** for the
spelling on the agent.

The stream resumes after a dropped connection (`Last-Event-ID`,
`client/events.py::EventStream`). The server emits about 35 event types the client
leaves untyped today, among them `tool.call.progress`, `file.diff.applied`,
`user_question.*`, `mcp.server.error` and `lm.provider.failed`. Each gets a class, so a
`match` can name it; an unknown type still arrives as the base `StreamEvent`.

Async is the same surface:

```python
async def main():
    fast = Triage(model=ClaudeCode("claude-haiku-5"))
    one, two = await asyncio.gather(
        fast.arun("Summarize durations.py"),
        fast.arun("Summarize test_durations.py"),
    )
    async for event in fast.astream("Fix the bug"):
        ...
```
**[client]**. The async client runs the sync client on worker threads today
(`client/aio.py`); that is kept, since the server does the work and the client only
waits.

### 7.4 Control

A script cannot stop a run today: the route exists and the client has no method for it
(`POST /v1/sessions/{sid}/cancel`, `gact/routes/sessions.py::cancel_session`).

```python
result = Triage.run("Refactor the whole package", timeout=600)
result.status                                       # "cancelled" when the time ran out

stream = Triage.stream("...")
for event in stream:
    if isinstance(event, ToolCallStarted) and event.tool == "shell_bash":
        stream.cancel()                             # the loop ends with the RunResult

with Triage().session() as chat:
    run = chat.start("Run the full benchmark")      # returns at once
    chat.steer("Skip the GPU cases.")               # reaches the running turn
    result = run.result(timeout=900)

    chat.rewind(to=result.message_id)               # drop what came after a message
    again = chat.retry()                            # run the last turn again
    fork = chat.fork(title="try the other fix")     # branch the conversation
    archive = chat.export("full")                   # the session as an archive
```
**[client]**, all over routes that exist: `cancel` (with `children="stop"` to stop
subagents too), a message with `delivery: "steer"`, `rewind`, `retry`, `fork`, `export`
(`gact/routes/sessions.py`, `gact/routes/turn_retry.py`, `gact/routes/session_fork.py`,
`gact/routes/session_export.py`). Ctrl-C in a script cancels the run on the server before
the script exits.

### 7.5 Limits

```python
class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    max_turns = 60
    max_budget_usd = 5.00


result = Triage.run("...", max_budget_usd=0.50, timeout=900)
if result.error and result.error.code == "run_limit_reached":
    print(result.error.message)        # The run reached its max_budget_usd limit (0.5).
```
**[today]** for `max_turns` and `max_budget_usd` (`gact/run_limits.py::check_before_step`);
**[client]** for the class attributes and `timeout`.

- `max_turns` counts model steps over the whole session tree, in the server's memory, so
  a server restart resets the count (`gact/run_limits.py`, `app.state.run_limit_steps`).
  It should be kept with the session. `max_budget_usd` reads recorded spend and survives.
- `timeout` is enforced by the client today (it cancels). The server has a no-progress
  limit (`limits.turn_timeout_s`, 900 s) and no total limit for a run; a wall-clock limit
  beside `max_turns` is the server's part of this (S9, section 15).

### 7.6 Workspace

```python
Triage.run("...")                                   # the folder the script runs from
Triage(workspace="~/src/app").run("...")
Triage(workspace=clio.Scratch()).run("...")         # a new empty folder, removed at close
```
**[client]**. A path on a local server is made absolute on this machine. With a remote
server it must exist on that machine and is passed unchanged
(`client/options.py::ClioOptions.workspace_path`). `Scratch()` makes a folder under the
server's scratch root and deletes it, and its workspace record, when the instance closes.

The workspace is also the scope of several things the server keeps per workspace: data
sources, memory, network rules and granted folders (9.1). A run that must not share those
with a person's work uses its own workspace.

### 7.7 The banner

One block on stderr when an instance first connects; `banner=False` silences it.

```
clio: started a CLIO server on port 17800 (this script owns it) in 6.2 s.
clio: agent      script/triage  (standard + clio-relay, ndp; 1 skill, 2 tools from the script)
clio: model      claude_code/claude-sonnet-5-5        class:Triage
clio: fast model claude_code/claude-haiku-5           server
clio: workspace  /home/me/src/app                     the folder this script runs from
clio: limits     60 turns, $5.00                      class:Triage
clio: sandbox    on (codex, network enforced)         server
clio: nobody is asked: permissions are granted (deny rules apply), questions get "not available".
clio: tools open_issue, tickets run in this script, outside CLIO's write fence.
```
**[client]**

### 7.8 A script that answers the agent itself

By default nobody is asked anything (1.2). A script that wants to decide, for example a
host program with rules of its own, supplies callbacks, and the run is then attended by
the script:

```python
from clio import Allow, Attended, Deny


def on_question(question):                 # .prompt, .options, .session_id
    return "Use the staging database."


def on_permission(request):                # .tool, .summary, .path, .host, .session_id
    if request.tool.startswith("fs_"):
        return Allow()
    return Deny("This job may only edit files.")


result = Triage.run(
    "Migrate the schema",
    attended=Attended(question=on_question, permission=on_permission),
    approval="ask",
)
```
**[client]**, over routes that exist.

- **Both callbacks are required.** `Attended(...)` without `question` or without
  `permission` is a `TypeError` when it is built. There is no attended run that might
  wait for someone who is not there.
- **How it works.** The session is created attended, with the approval mode the script
  chose (`ask`, `auto-edits`, `ai-review`; `gact/sessions.py::Session.approval_mode`).
  The client watches the session tree's pending interactions
  (`GET /v1/sessions/{root}/interactions`, subagents included), calls the callback and
  posts its answer (`POST .../interactions/{id}/respond`,
  `gact/routes/interactions.py`).
- **Other requests.** A tool's own input form and a connector that needs setting up go
  to an optional third callback, `input=`. Without it they are declined, as in an
  unattended run.
- **A callback that fails or is slow.** An exception refuses the request with the
  exception's text, and the run goes on. A callback that has not answered within
  `Attended(timeout=...)`, 60 seconds by default, counts as a refusal. The server itself
  waits for an answer with no deadline (`gact/permission_timeout.py`), so the client is
  what guarantees one.
- **When the script stops,** the client cancels the run, so no request is left waiting.

---

## 8. Results

### 8.1 `RunResult`

```python
result = Triage.run("parse_duration('1h30m') returns 1800")

result.status          # "completed", "failed" or "cancelled"
result.text            # the final answer
result.output          # the typed value, when an output_schema was given (8.2)
result.error           # None, or a typed error: code, message, details, recoverable
result.session_id      # open it in CLIO, or continue it: Triage().session(id=...)
result.message_id      # the final message
result.duration_s
result.usage           # tokens and cost over the whole session tree (8.4)
result.artifacts       # files the run registered as artifacts (8.3)
result.changes         # files the run changed (8.3)
result.tasks           # subagents and background work the run started (8.6)
result.settings        # every setting's value and source (1.2)
result.trusted         # plugins trusted for this run
result.approved        # what an unattended run accepted on its own
result.refused         # what it could not do without a person
```

A failed run returns `status="failed"`; it does not raise. Set-up errors raise (section
13). `result.raise_for_status()` turns a failed or cancelled result into `RunFailed`.

**[today]**: `status`, `text`, `session_id`, `error`, `usage`, `artifacts`, `trusted`,
`approved`, `refused` (`client/run.py::RunResult`). The rest is **[client]**, except
`settings` for server-side values, which is **[server]**.

### 8.2 A typed result

```python
from typing import Literal

from pydantic import BaseModel


class Report(BaseModel):
    reproduced: bool
    root_cause: str
    file: str
    line: int
    severity: Literal["low", "medium", "high"]
    tests_passed: bool = False                 # a default makes the field optional


result = Triage.run("parse_duration('1h30m') returns 1800", output_schema=Report)
report = result.output                         # a Report
print(report.file, report.line, report.severity)
print(result.text)                             # the prose answer, unchanged
```
**[server]**

`output_schema` takes a Pydantic model, a dataclass, a `TypedDict`, an `Enum`, or a plain
type such as `list[Row]` or `Literal["bug", "feature", "question"]`. It is a setting, so
it can sit on the class (every run returns that type) or on one run.

```python
class Triage(Standard):
    """Reproduces a bug report."""

    output_schema = Report
    output_retries = 5                         # default 3; 0 fails on the first mismatch


Triage.run("...").output                       # a Report
Triage.run("...", output_schema=None).text     # this run: prose only
```

**How it works.** The client turns the type into a JSON Schema and sends it with the
message. The agent's answer is given through the `submit` tool, whose arguments are built
from the agent's output fields; the server already adds one typed field that way
(`gact/agents/builders.py`, `_structured_field_specs`, for `workflow_state`). The
requested schema becomes one more field, `output`. The value comes back on the final
message as structured data and the client validates it into the type. It is never parsed
out of the prose.

**When the agent's output does not match.** The agent is told, with the validation
error, and tries again, up to `output_retries` times:

1. A `submit` call whose `output` fails validation returns the error to the agent as
   that tool call's result. The agent is still in its loop, so it corrects and submits
   again. This is the common case and needs no new turn.
2. An agent that ends its turn without a valid `output` is sent one message, "Your
   result did not match the expected output", with the errors, and the turn continues.
   This uses the mechanism the server has for a Stop hook that sends an agent back
   (`gact/hooks/stop_loop.py::evaluate_stop_loop`), which the client already follows.

After the last retry the run fails:

```python
result.status                   # "failed"
result.error.code               # "output_schema_unmet"
result.error.message            # The agent did not return a valid output after 3 retries: line: Input should be a valid integer
result.error.details            # {"retries": 3, "last_errors": [{"loc": ["line"], "msg": "...", "input": "forty"}]}
result.text                     # the prose is still there
result.output                   # raises clio.OutputUnavailable
```

Sending the agent back is schema validation that the caller asked for, counted and
typed. It does not decide anything for the agent (`.claude/CLAUDE.md`, superseding
principle 2 allows schema validation).

An agent without `core` has no `submit` unless a typed result is asked for (3.4); asking
for one gives it `submit` for that run.

### 8.3 Files: artifacts and changes

```python
for artifact in result.artifacts:
    print(artifact.name, artifact.version, artifact.media_type)
    artifact.save("out/")                      # downloads the bytes
    data = artifact.read_bytes()

for change in result.changes:
    print(change.path, change.kind)            # "created", "modified", "deleted"
    print(change.diff)
result.changes[0].revert()
```
**[client]**, over routes that exist.

- Today `result.artifacts` holds the first 50 records and a `path` on the server's
  machine (`client/run.py::RunEngine.artifacts`), which is no use against a remote
  server. It becomes the full list, and each artifact can fetch its bytes
  (`GET /v1/artifacts/{id}/bytes`).
- `result.changes` reads the session's diffs (`GET /v1/sessions/{sid}/diffs`,
  `gact/routes/diffs.py::list_session_diffs`), children included; `revert()` is
  `POST .../diffs/revert`.
- Table, raster and document artifacts have their own reads (preview, query, PDF
  rendition) under `client.artifacts` and `client.documents` (section 12).

### 8.4 Usage

```python
result.usage.cost_usd            # None when no turn had a known cost
result.usage.tokens_input, result.usage.tokens_output, result.usage.tokens_cached
result.usage.turns, result.usage.sessions
result.usage.by_model            # {"claude_code/claude-sonnet-5-5": Usage(...), ...}
```
**[today]** as a dict (`GET /v1/sessions/{sid}/usage`); **[client]** as a typed object.

### 8.5 Trace and provenance

```python
for event in result.trace(scope="tool."):      # the semantic trace
    print(event.type, event.at, event.summary)

result.provenance()                            # execution provenance records
result.context_frames()                        # what each turn saw
```
**[client]**, over `GET /v1/sessions/{sid}/trace`, `.../provenance/execution` and
`.../context/frames`.

### 8.6 Tasks

```python
for task in result.tasks:
    print(task.kind, task.label, task.status, task.session_id)
    print(task.result())                       # a subagent's answer
```
**[client]**, over `GET /v1/sessions/{sid}/tasks/query` and `.../tasks/{handle}/result`.
During a run, `session.tasks` lists them live, and a task can be cancelled or paused
(`gact/routes/tasks.py`).

---

## 9. Settings, and where they live

### 9.1 Where the server keeps each setting today

| Stored | Settings | A script can set it per run today |
| --- | --- | --- |
| **Per message** | model; reasoning effort (`gact/message_contract.py::MessageBehavior`) | yes, through the API; the client does not send them |
| **Per session** | model, approval mode, `edit` / `plan` mode, conversation mode, the plugin set (`metadata.agent_delta`), `max_turns`, `max_budget_usd`, memory off, auto-compaction on or off and its threshold, a connector's address and value inputs | yes, through the API; the client sends model and limits only |
| **Per workspace** | network deny mode and host rules, granted folders, data sources, memory scopes, the write territory of MCP servers | only by using a workspace of its own |
| **Per person** (files in the CLIO home) | tool permissions and callers, the fast model and helper roles, permission rules, connector secrets and sign-ins, saved MCP servers, model keys | no: it would change them for the person |
| **Per server process** | everything else read through `conf.resolve` (timeouts, sampling, compaction policy, subagent caps); the fence on or off; telemetry; the environment a shell command sees | no |
| **Managed** | an operator's locks (`policy/loader.py::locked_keys`) | never; they win over everything |

Two facts decide the design:

- `conf.py::ConfigStore.resolve` takes no session. Every key it serves is one value per
  process. Its order is managed lock, config file, environment, default: the file beats
  the environment, so `CLIO_*` variables a script sets for a server it starts lose to
  whatever is in the person's `config.yaml`.
- One server serves one person: one bearer token, no caller roles (`gact/auth.py`). A
  script holding the token can already rewrite the person's rules and settings through
  the API. So the question for the SDK is not what a script is able to change. It is
  what a run changes only for itself.

### 9.2 Two mechanisms, in place of one change per setting

**Session settings.** A run sends a `settings` block when it creates its session. The
server keeps it on the root session and applies it to the whole session tree. Readers of
a setting that can differ per session ask a session-aware lookup, which answers from the
tree's settings first and from `conf.resolve` otherwise. The server knows the active
session where these readers run (`gact/context.py`, `active_session_id`).

```json
POST /v1/sessions
{"agent": {"id": "script/triage"}, "unattended": true,
 "settings": {"tools.permissions": {"shell_bash": "deny"},
              "tools.callers": {"h5_read": "code"},
              "fleet.fast": {"provider_id": "claude_code", "model_id": "claude-haiku-5"},
              "sampling": {"temperature": 0.2},
              "limits.turn_timeout_s": 1800}}
```
**[server]**

A key is eligible when its reader runs for one session: tool permissions and callers
(`gact/agents/tool_settings.py`, `gact/runtime/tool_permission_layers.py::tool_default`),
the fast model (`gact/fleet/fast_model.py`), subagent model defaults, sampling, the turn
timeout (`gact/_params.py::_gact_turn_timeout_s`), per-tool timeouts, compaction policy,
the shell's environment list. The eligible keys are a declared list, so an unknown or
ineligible key in `settings` is refused with a typed error, never dropped. A managed lock
still wins, and the answer says so.

This also gives the app its per-session settings: the dialog discussed earlier writes
the same block (phase 9, section 16).

**Launch settings.** A setting that belongs to the process (the fence on or off,
telemetry, anything read once at start) can only be set for a server the script starts.
The client passes those as an overlay file when it starts the server, and `resolve` reads
the overlay above the person's file and below managed locks. That is one new layer in
one function, and it makes every key settable for a script's own server without touching
the person's `config.yaml`.

**[server]**, small: `conf.py::ConfigStore.resolve` and `serve.py::ensure_server`.

**Which one a setting uses** is decided by the SDK, from the setting:

| The setting is | On a server the script started | On a server it attached to |
| --- | --- | --- |
| a session field or an eligible session setting | sent with the session | sent with the session |
| a process setting | written as a launch setting | refused with `SettingRefused`, unless the server already has that value |

Two instances that need different process settings cannot share a server. The SDK
starts one server per distinct set of launch settings (section 11).

```
clio.SettingRefused: Builder asks for sandbox=False. The CLIO server at
http://127.0.0.1:17800 was not started by this script, and its sandbox is on. A script
can turn the sandbox off only on a server it starts: Builder(on=Local(port=17811)).
```

### 9.3 Which tools the agent may call: `tool_policy` and `mode`

```python
from clio import All, Mode, ToolPolicy
from clio.marketplace.default import Standard, hdf5_ptc, relay, shell, workspace

ToolPolicy(model=All,  code=None)     # normal: the model calls each tool itself
ToolPolicy(model=None, code=All)      # code mode (PTC): the model writes code, the code calls the tools
ToolPolicy(model=All,  code=All)      # both


class Cruncher(Standard):
    """Analyses large HDF5 files with scripts, not one call at a time."""

    plugins = [hdf5_ptc]
    tool_policy = ToolPolicy(
        model=All.except_(hdf5_ptc.tools.h5_read),          # everything but the bulk reader
        code=[hdf5_ptc.tools.h5_read, hdf5_ptc.tools.h5_open_file, workspace.tools.fs_read_file],
    )


class Reviewer(Standard):
    """Reviews a change without running anything."""

    tool_policy = ToolPolicy(deny=[shell.tools.shell_bash, relay.tools.relay_exec])


plan = Triage.run("How would you fix the flaky test?", mode=Mode.plan)
```
**[server]** for `tool_policy` (session settings); **[client]** for `mode`.

- The two axes are who may call a tool: the model directly, and the code the model
  writes with `run_code`. They map onto the server's own `callers` values: `direct`,
  `code`, `both` (`tools/tool_settings.py`). A tool on neither axis, or in `deny`, is
  denied, and a denied tool is removed from what the agent sees
  (`gact/agents/tool_settings.py::apply_tool_settings`, reason `tool_permission_deny`).
- An unset policy keeps what each plugin declared for its tools.
- There is no `ask`. A script run has nobody to ask (1.2).
- `mode=Mode.plan` is the session's plan mode: the agent reads and proposes and cannot
  change files (`gact/runtime/plan_acl.py`). The per-message plan field has no reader
  today (section 18, item 6), so the SDK sets the session's mode.

### 9.4 The sandbox

The sandbox is the OS write fence around what the agent runs: shell commands, `run_code`
scripts, stdio MCP servers, document builds (`runtime/sandbox.py::wrap_confined` and its
callers). Where CLIO itself runs is a separate matter (section 11).

```python
from clio import Sandbox


class Builder(Standard):
    """Builds and tests the project."""

    sandbox = Sandbox(
        write=["~/.cache/uv", "/tmp/build"],       # more folders commands may write
        env=["PATH", "HOME", "CC", "MODULEPATH"],  # the variables commands may see
    )


Builder.run("Build the wheel")
Builder(sandbox=False).run("Install the system package")      # this instance: no fence
```
**[server]**

| Part | Today | Under this plan |
| --- | --- | --- |
| `write=` | A command may write the workspace, folders granted to the workspace, the session's scratch folder and temp (`runtime/sandbox_roots.py::effective_write_roots`). Granting a folder is per workspace, persists, and restarts the workspace's MCP servers (`gact/runtime/grants.py::apply_root_grant`) | Extra folders for this run's shell commands, `run_code` scripts and file tools, kept with the session tree. The server already narrows write territory per session for an isolated workflow step (`tools/write_scope.py`); widening uses the same place. MCP servers are shared by a workspace and keep the workspace's territory; `result.settings` says so |
| `env=` | A command sees the server's whole environment, minus CLIO's own tokens and `CLIO_SECRET_*` (`tools/servers/shell_server.py`, `arc/clio_core_indexer.py::environ_for_model`). A provider key in the server's environment is visible to commands the model writes | The list of variables this run's commands may see. See section 18, item 2 for the default |
| `sandbox=False` | The fence is on or off for the whole process, decided at start (`runtime/sandbox.py::install_sandbox`) | A launch setting: allowed on a server the script starts, refused on one it attached to (9.2) |
| mechanism | `codex`, `landlock` or none, per platform | reported in `result.settings` and the banner; not a choice |

Narrowing the fence below the workspace, for example write only one subfolder, is not in
this plan. For shell and code it could use the per-session mechanism above; for MCP
servers it needs a launch of the servers per session, which is a larger change. A run
that must be confined to less uses a smaller workspace.

### 9.5 The network

```python
from clio import Host, Network, Sandbox


class Fetcher(Standard):
    """Downloads datasets and checks their checksums."""

    sandbox = Sandbox(network=Network.allow(Host("data.ncei.noaa.gov"), Host("github.com", port=22)))


Fetcher(sandbox=Sandbox(network=Network.none())).run("...")    # no outside connections
```
**[server]**

What exists (`runtime/net_chokepoint.py`, `gact/runtime/grants.py`):

- Every fenced child reaches the network through CLIO's proxy. By default a connection is
  allowed and recorded. A workspace can be put in deny mode, where a host no rule covers
  asks a person. Host rules are per workspace.
- A connection is attributed to a session by the proxy port its child was given. For a
  shell command or a `run_code` script that is exact. An MCP server is shared by a
  workspace's sessions, so its connections cannot always be attributed, and for that
  reason session-scoped host rules are ignored today
  (`gact/runtime/grant_resolver.py::_scope_matches`).
- The rule is enforced where the fence forces children through the proxy (Linux with the
  Codex fence) and is cooperative elsewhere (macOS, Landlock, no fence):
  `runtime/sandbox.py`, `NET_ENFORCEMENT_PROXY` and `NET_ENFORCEMENT_ENV_COOPERATIVE`.

What the plan adds, in two steps:

1. **A list per run for what can be attributed.** The run's list applies to its shell
   commands and `run_code` scripts. For a shared MCP server, the workspace's rules apply;
   with `Network.none()` or a list, the run is refused on a workspace whose shared
   servers are less strict, unless the run has its own workspace (`clio.Scratch()` or a
   workspace it created). `result.settings` states what the list covered and whether the
   machine enforces it.
2. **The tools that run inside the server.** Web search and fetch, the literature tools,
   connected data and remote MCP servers dial out from the server process and pass no
   rule today (`tools/servers/web_server.py`, `search/`). They call the same decision
   function before connecting. Until that is done, a run with a restricted network does
   not get those tools, and the agent is told why.

**A refusal, never a wait.** In a deny-mode workspace an unknown host waits for a person
with no deadline, and an unattended run has no branch there
(`gact/runtime/grants.py::_prompt_egress`, `_EGRESS_GATE_TIMEOUT_S = None`). A script run
stalls on it today. It must be refused at once with a typed reason,
`egress_not_allowed`, which the agent sees as the tool's result. This fix is owed
whatever else is decided (section 18, item 3).

The model's own traffic is never under these rules: the server makes those calls.

### 9.6 Memory and context

```python
class Batch(Standard):
    """Processes one file per run."""

    memory = False                          # no long-term memory, no recall of past sessions
    context = Context(auto_compact=True, compact_at=0.7)
```
**[client]**, over fields that exist.

- `memory=False` sets `memory_off` on the session, which also covers its subagents
  (`gact/memory/policy.py::SESSION_MEMORY_OFF`). It must be set before the first message
  and cannot be undone. It differs from `without = [memory]`, which removes the memory
  plugin's tools from the agent's definition.
- By default a script's session reads and writes memory like any session of its
  workspace, and the background pass may propose memories from it once it is idle
  (`gact/memory/background.py::memory_tick`). A batch job that should leave no trace sets
  `memory=False`.
- `context=` maps to the session's context preferences
  (`PATCH /v1/sessions/{sid}/context/preferences`); `session.compact()` compacts now.

### 9.7 Telemetry

CLIO exports OpenTelemetry over OTLP: a span per turn, model call, tool call and
subagent, and usage and cost metrics; prompts and answers are never exported
(`telemetry/otel_mapping.py`, `telemetry/exporter.py`). It is off by default and set for
the whole process by environment variables.

```python
from clio import Telemetry
from clio.deploy import Local

traced = Triage(on=Local(telemetry=Telemetry(endpoint="https://otel.example.org",
                                             headers={"x-team": "infra"})))
result = traced.run("...")
result.trace_id                              # the id the exporter used for this session
```
**[client]**, as a launch setting. The trace id is derived from the session id
(`telemetry/otel_mapping.py::derive_trace_id`), so the SDK can compute it. There is no way
to pass in a parent trace today; accepting a `traceparent` on a message would let a host
program's trace continue into CLIO (S14, section 15).

### 9.8 What a script cannot loosen

- An operator's managed locks win over session settings and launch settings.
- A person's deny rules, blocked reads and hook denials hold in an unattended run
  (`gact/unattended.py`; `gact/runtime/tool_permission_layers.py::decide`, where a deny
  from any layer comes first).
- A rule that would ask a person becomes a refusal with `unattended_no_person`.
- The run path of the SDK never writes a person-wide store (rules, settings, the vault,
  saved servers). Only the management API does (section 12), and only when the script
  calls it.

Two things an unattended run leaves behind today, which should end with the run (section 18, item 4):
a folder it was granted outside the workspace is saved as a workspace grant, and a plugin
it trusted stays trusted.

---

## 10. The outside world

### 10.1 A plugin's inputs

A plugin's MCP server gets its configuration from placeholders. Home Assistant, as
shipped, shows every part:

1. **The connector entry** (`catalogs/connectors/home-assistant.yaml`) declares the
   server and what it needs: `env: {HOMEASSISTANT_URL: ${need.url}, HOMEASSISTANT_TOKEN:
   ${need.token}}`, with `url` an address and `token` a secret.
2. **The plugin** (`plugins/home-assistant/plugin.json` in the marketplace) has no
   server of its own. It says `follows: home-assistant` and
   `connections: {home-assistant: home-assistant}`.
3. **A person's values** are saved for the person: the address in `connectors.yaml`, the
   token in the vault (`PUT /v1/connectors/home-assistant/values`).
4. **A conversation's values** can differ for addresses and plain values: they are kept
   on the session (`metadata.connector_values`, `connectors/overlay.py`), and a
   conversation with its own values gets its own server process
   (`plugins/servers.py`, `VARIANT_MARK`).
5. **At start**, the placeholders are filled, the secret last and only in memory
   (`connectors/materialize.py::fill_secrets`), and the server starts inside the fence.

In a script:

```python
plugins = [home_assistant(url=Url("http://homeassistant.local:8123"),
                          token=Secret.env("HA_TOKEN"))]
```

| Input kind | Where the script's value goes | Status |
| --- | --- | --- |
| address, value (`url=`, `orca=`) | the session's `connector_values` | **[client]**: the store exists |
| secret (`token=`) | held for the session tree, in memory, and read first when the placeholder is filled | **[server]**: secrets are person-wide today |
| the connector being on | a session whose agent carries the plugin, with every input given, counts as on for that conversation | **[server]**: today "on" is the person's switch, and an unattended run is refused when it is off (`gact/connector_offer_values.py::unattended_refusal`) |
| a sign-in (OAuth) | never given by a run; done once in set-up (10.3) | exists |
| a plain `${VAR}` in a plugin's `mcp.json` | today it is read from the server's environment (`tools/mcp_config.py::expand_env`), so it works only on a server the script started | **[today]** there; per session is **[server]** |

The plugin object knows its inputs, from the connector entry it follows, so a wrong name
fails when the script loads:

```
TypeError: ase has no input 'orka'. Its inputs: nwchem, orca, hf_token.
```

A missing one fails before the run:

```
clio.MissingSetting: Steward uses home_assistant, which needs 'token' (a secret).
Give it: home_assistant(token=Secret.env("HA_TOKEN")), or save it once: clio-agent setup
```

### 10.2 Compute

Compute is the relay plugin. An agent that carries it can use the sites the server has:

```python
from clio.marketplace.default import Science, relay


class Simulator(Science):
    """Runs WRF cases on a compute site and summarizes the output."""

    plugins = [relay]


result = Simulator.run("Run the 3 km case for 2024-06-01 on ares and plot 2 m temperature")
```
**[client]**, for sites that exist.

What a site is, and where it lives: an entry in relay's own file,
`<plugin store>/data/clio-relay/config/sites.yaml`, with an id, an address, an adapter
(`ssh`, `globus`, `tapis`, `iri`, `sky`, `worker`, `local`), the adapter's configuration,
a policy, a spend rule and defaults. Relay writes that file, from its Compute page or its
CLI (`clio-relay site add`). CLIO only reads it (`gact/routes/compute.py::_read_sites`).

So a script cannot define a site through CLIO today. Two honest options:

- **Now:** the script runs relay's CLI before the run, pointed at the plugin's folder
  (`CLIO_RELAY_CONFIG_DIR`). The SDK wraps that as `client.compute.add_site(...)`, which
  shells out to the relay the plugin pins. It works on a server on this machine.
- **Properly:** relay publishes its site schema as an input of its plugin, and a script
  writes `relay(sites=[...])` like any other plugin input (10.1). That is relay's design
  to make; this plan needs nothing more from it than the schema.

A site whose spend rule would ask a person is refused in a script run, before the job is
submitted. A site that asks for a code on every connection cannot be used unattended.

Reading compute state works for any site: `client.compute.sites()`, `.jobs()`,
`.cancel(job)`, `.pull_results(job)` over `GET /v1/compute/sites`, `/v1/compute/jobs` and
their actions. **[client]**

### 10.3 Secrets, sign-ins and set-up

A script that runs inside another program has no desktop and no browser. Whatever needs a
person is done once, before any run, from a terminal:

```bash
uvx clio-agent setup triage.py
```

```
clio-agent setup: checking what triage.py needs on this machine.

  model      anthropic/claude-sonnet-5-5     no API key
  plugin     home_assistant                  needs 'token'
  data       globus collection 9d6d...       needs a Globus sign-in

Anthropic API key (saved for this user, hidden): ********
Home Assistant token (hidden): ********
Globus: open https://auth.globus.org/v2/oauth2/authorize?... and paste the code here: ____

Done. Run it:  python triage.py
```
**[client]**, over routes that exist.

- `clio-agent setup` imports the script without running it, collects what its agents need
  (models, plugin inputs, data sources), asks the server which are missing, and walks
  through each. It drives the server's one sign-in surface,
  `/v1/auth/subjects/{subject}/start|complete` (`gact/routes/auth_unified.py`), whose
  methods are an API key, a pasted code, a device code and a browser redirect. Keys and
  sign-ins are saved in the server's vault.
- The same check runs at the start of every run. When something is missing the run
  fails before its session is created, listing everything at once:

```
clio.SetupRequired: triage.py cannot run on this machine yet:
  - model anthropic/claude-sonnet-5-5: no API key
  - data source globus 9d6d...: no Globus sign-in
Run: clio-agent setup triage.py     (or give the key in the script: api_key=Secret.env("..."))
```

- A host program with its own interface calls the same steps: `clio.check(Triage)`
  returns the list, and `clio.setup(Triage, on_prompt=ask)` calls back for each value.
- `clio-agent auth seed <provider> --from-env VAR` already stores a key or a token with
  no server running (`ui/auth_cli.py::_cmd_seed`); `clio-agent setup --from-env` uses it for CI.

What can be done with no person at all:

| Needed for | Without a person | Notes |
| --- | --- | --- |
| A model with an API key | yes: the environment, `Secret`, or `auth seed` | |
| `claude_code` | yes, when the Claude CLI on that machine is signed in | no key path; `auth seed` does not fit this provider (`auth/adapters/claude_code.py` reads a different kind) |
| `copilot` | yes, with `GH_TOKEN` | |
| `codex` | no: one browser or pasted-code sign-in, then it renews | |
| ALCF | a token in the environment, or one pasted-code sign-in | Globus tokens expire |
| Vertex, Bedrock | yes: the machine's own credentials | |
| A plugin's secret | yes: `Secret` | person-wide until run-scoped secrets exist (10.1) |
| A plugin's or MCP server's OAuth | no: a person opens a URL once | `clio-agent setup` runs the loopback receiver the Desktop app runs today |
| GitHub data | yes, with a token | |
| Globus, Drive, NDP data | a seeded token (it expires), or one sign-in | |
| S3, SFTP | yes: keys in the source | |

**`Secret`.** `Secret.env("NAME")` names an environment variable of the script;
`Secret("value")` wraps a value. A secret is never printed, never sent in an agent's
definition, never written to the script plugin's files, and allowed only where a secret
can go (a key, a plugin's secret input, an MCP server's `env` or `headers`).

### 10.4 Data sources

A run names the sources its workspace must have. The client attaches the ones that are
missing, through the server's one route for every provider
(`POST /v1/workspaces/{wid}/sources`, `gact/storage/models.py::CreateSource`).

```python
from clio import Secret, data
from clio.marketplace.default import Ndp

gauges = data.folder("/data/gauges", label="gauges")                       # read only
nwm = data.s3("s3://noaa-nwm-retrospective-3-0-pds", region="us-east-1")   # anonymous
private = data.s3("s3://lab-private/runs",
                  access_key=Secret.env("AWS_ACCESS_KEY_ID"),
                  secret_key=Secret.env("AWS_SECRET_ACCESS_KEY"))
repo = data.github("https://github.com/acme/models", ref="v2.1")
runs = data.sftp("polaris:/lus/grand/projects/wx/runs", profile="polaris")
flows = data.ndp(dataset="usgs-nwis-streamflow", resources=["daily-2023.parquet"])


class Hydro(Ndp):
    """Finds and analyzes streamflow data."""

    data = [flows, gauges]


Hydro.run("Compare 2023 peak flows at the three gauges nearest Boise")
Hydro.run("...", data=[flows, nwm])            # this run's list replaces the class's
```
**[client]**, over routes that exist.

| Constructor | Provider | Credentials | Without a person |
| --- | --- | --- | --- |
| `data.folder(path, mode=)` | `local` | none | yes |
| `data.s3(url, region=, endpoint=, access_key=, secret_key=, profile=)` | `s3`, read only | in the source, or an AWS profile | yes |
| `data.sftp(target, profile=, password=, private_key=)` | `sftp`, run by the server (`ssh_origin: clio`) | in the source, or the machine's SSH | yes, when the key needs no prompt |
| `data.github(url, ref=)` | `github` | a token, or none for a public repository | yes |
| `data.globus(collection, path=)` | `globus` | the Globus sign-in | after one sign-in |
| `data.drive(folder)` | `google_drive` | the Drive sign-in | after one sign-in |
| `data.ndp(dataset=, resources=)` | `ndp` | the NDP sign-in for protected data | two calls: select, then attach (`gact/routes/storage_ndp.py`) |
| `data.obsidian(vault)` | `obsidian` | none for a local vault | yes |

- **A source belongs to a workspace, never to a session** (`gact/storage/service.py`).
  A run that attaches one leaves it attached for the workspace's later sessions. A source
  that is already there is reused, matched by provider and root. A run that must not
  leave sources behind uses `workspace=clio.Scratch()`.
- `mode=` is `read_only` (default), `working_copy` or `write_enabled`. Publishing local
  edits back to a source is always a separate, explicit step on the server
  (`review` then `apply`); a run does not do it.
- The agent reaches the data through the connected-data tools its agent carries
  (`Standard` has them). Attaching a source does not add tools.

---

## 11. Where CLIO runs

Where CLIO runs is separate from the sandbox. The sandbox (9.4) is the fence around what
the agent runs. This section is about which machine and which process the CLIO server is,
and who owns it.

### 11.1 Three modes

```python
import clio
from clio.deploy import Local, Remote, Ssh

# 1. On this machine: a server the script starts and owns. Nothing to write.
Triage.run("Reproduce the crash in parse_duration")
Triage(on=Local(in_process=True)).run("...")           # the same, inside this process

# 2. Remote, launched: connect if CLIO is there, start it over SSH if it is not.
polaris = Remote(Ssh("polaris"))                       # Host polaris in ~/.ssh/config
Simulator(on=polaris, workspace="/lus/grand/projects/wx/run12").run("...")

# 3. Remote, connected: a CLIO that already exists.
lab = Remote("https://clio.lab.example", token=clio.Secret.env("CLIO_TOKEN"))
Triage(on=lab, workspace="/home/jane/src/app").run("...")

clio.use(polaris)                                      # or: every agent in this process
```

Remote is one thing: if CLIO is not there and it can be started, start it; if it is
there, connect.

| Mode | What exists today | Status |
| --- | --- | --- |
| On this machine, its own process | the client attaches to the local port, or starts `clio-agent serve` and stops it when the last client leaves (`client/connection.py::open_connection`, `serve.py::ensure_server`) | **[today]**; `on=Local(...)` is **[client]** |
| On this machine, in the script's process | the client can drive the server's application directly; the test suite does (`ClioClient(transport=...)`, `tests/test_client/conftest.py::StreamingASGITransport`) | **[client]**: `Local(in_process=True)` |
| Remote, connected | the client attaches to a URL with a token; a remote URL that does not answer raises `ServerUnavailable` | **[today]**; `on=Remote(url)` is **[client]** |
| Remote, launched over SSH | the server knows how to claim a port, install this CLIO version, start it and check it (`gact/infrastructure/clio_agent_deploy.py`, `remote_install_guard.py`), but the SSH connection is the Desktop app's: without Desktop attached nothing runs (`gact/infrastructure/transport.py::TransportUnavailableError`) | **[client]**, substantial: an SSH runner and a port forward in the SDK |

### 11.2 On this machine: `Local`

```python
Local()                                  # the default
Local(port=17811)                        # another server, beside the person's
Local(home="~/.clio-ci")                 # its own CLIO home: no person's settings or sign-ins
Local(isolated=True)                     # a fresh home in a temporary folder, removed at close
Local(linger=300)                        # stay up 5 minutes after the script, for the next run
Local(telemetry=Telemetry(...))          # launch settings (9.2, 9.7)
```
**[client]**; `linger` needs a small server change.

- **Ownership.** A server the script started is the script's: it stops when its last
  client leaves (`serve.py`, `CLIO_STOP_WITH_LAST_CLIENT`), and `close()` waits for its
  whole process tree. A server that was already running (the desktop app's, or one from
  `clio start`) is attached to and never stopped. The banner says which it is.
- **What "owned" allows.** Launch settings, and so process settings such as
  `sandbox=False` (9.2). A server counts as owned when this script started it and no
  other kind of client is attached (`gact/attached_clients.py` lists them).
- **Workspace and home are two folders.** The *workspace* is where the agent works, and
  it defaults to the folder the script is run from (7.6). The *home* is where CLIO keeps
  its own state: settings, sessions, installed plugins, saved servers
  (`paths.py`, `CLIO_AGENT_HOME`). By default a local server uses the person's home, so
  the person's settings are its defaults and its sessions show up in their CLIO.
  `home=` or `isolated=True` gives it one of its own, which is what CI and an embedding
  program usually want.
- **Sign-ins are not lost by isolation.** Today the vault of keys and sign-ins sits
  inside the home (`vault/paths_internal.py::default_home_vault_dir`,
  `<home>/storage-auth`), so a separate home would start with none. That is an accident
  of where the folder is, and this plan removes it: a server with its own home still
  reads the person's vault, unless the script asks for an empty one with
  `Local(home=..., own_vault=True)`. The existing way to point a server at another vault
  (`CLIO_VAULT_DIR`) means "a site's vault" and turns off keys from the environment
  (`providers/credentials.py::_is_site_vault`), so sharing the person's vault needs its
  own small setting (S17, section 15).
- **Project settings.** A server also reads `.clio-agent/shared/config.yaml` and
  `.clio-agent/shared/mcp.yaml` from the folder it was started in (`conf.py`,
  `_WORKSPACE_CONFIG_RELPATH`), and a server the script starts is started in the script's
  folder. So a project can already carry settings beside its scripts. That layer cannot
  set protected keys such as the sandbox or tool permissions
  (`conf.py::WORKSPACE_PROTECTED_KEYS`); launch settings can (9.2).
- **Environment.** A started server inherits the script's whole environment
  (`serve.py::ensure_server`). That is how a key in the environment reaches it, and it is
  also why 9.4's `env=` matters.

**In the script's own process.** `Local(in_process=True)` runs the server inside the
script, with no second process, no port and no HTTP, the way a LangChain program holds
everything in one process. The client already has the seam
(`client/client.py::ClioClient.__init__`, `transport=`), and the test suite drives the
real application through it, start-up included
(`tests/test_client/conftest.py::StreamingASGITransport`); that transport moves into the
client.

| | Its own process (default) | In the script's process |
| --- | --- | --- |
| Starts | a process, then waits for health | nothing to wait for but the server's own start-up |
| The server's own start-up (imports, stores, building the agent) | the same | the same; it is most of the wait |
| When the script exits or crashes | the server finishes writing and stops | the server stops with it; a turn in flight is recovered at the next start, as after any restart (`gact/conversation_recovery.py`) |
| Shared with other scripts and the app | yes | no: it has no port |
| `linger` | yes | no |
| CLIO's threads, event loop and signal handling | in the server | in the host program |
| The fence | set once for the server | set once for the host process (`runtime/sandbox.py::install_sandbox`) |
| Launch settings | yes | yes: the script is the launcher |

Both are supported. The default stays a process of its own, because a script that ends
should not take a half-written session with it, and because several scripts can then
share one server.

### 11.3 Remote, connected: `Remote(url)`

```python
lab = Remote("https://clio.lab.example", token=clio.Secret.env("CLIO_TOKEN"))
```

- The version check applies (1.2).
- The script does not own the server: process settings are refused (9.2), nothing is
  stopped at close.
- `workspace=` is a path on that machine. Files the run needs are uploaded (7.2);
  artifacts are downloaded (8.3); script tools run in the script over the connection
  (5.4).
- Person-wide stores on that server (rules, saved servers, the vault) belong to its
  person. A run does not write them.

### 11.4 Remote, launched: `Remote(Ssh(...))`

```python
polaris = Remote(
    Ssh("polaris"),                      # a Host in ~/.ssh/config; or Ssh(host=, user=, port=, jump=)
    port=17800,                          # the port on the remote machine's loopback
    install_root="~/.clio",              # where CLIO is installed there
    keep=False,                          # stop it at close when this script started it
)
```
**[client]**, substantial.

1. **Claim.** Look at the remote port. Nothing there: go on. A CLIO of this version:
   connect, and do not stop it at close. Anything else: fail (`ServerClaimFailed`).
2. **Install.** Install exactly this CLIO version from PyPI under the install root. A
   development build cannot be deployed this way, because PyPI does not have it; the
   error says so (`gact/infrastructure/remote_install_guard.py` has the same rule).
3. **Start** `clio-agent serve` on the remote loopback, with a bearer token made for
   this launch.
4. **Forward** a local port to it over SSH, and connect to that.
5. **At close**, stop what this script started, unless `keep=True`.

The command text for these steps exists in the server; the SDK needs a runner that
executes them over the person's own OpenSSH (their config, keys, agent and jump hosts)
and holds the forward. Moving the command generators where both the server and the SDK
import them avoids a second copy.

A machine that asks for a code on every connection needs a person at step 1. That is
set-up, done before runs with `keep=True`, after which scripts use mode 3.

CLIO has a second way to start itself remotely, through relay and JARVIS, which stages a
bundled package and delegates credentials to the site (`remote_deploy/orchestrator.py`).
It is reachable only as three agent tools today. As a launcher it would be
`Remote(Relay(site="ares"))`; it is not in this plan's phases.

### 11.5 Room for other launchers

The launchers in this plan are `Local` (in its own process, or in the script's),
`Remote(Ssh(...))`, and `Remote(url)`, which launches nothing. They implement one small
protocol, so a cloud or container target can be added without changing the SDK's shape:

```python
class Launcher(Protocol):
    def claim(self) -> Found | None: ...      # is a CLIO of this version already there?
    def launch(self, launch_settings) -> Address: ...
    def stop(self) -> None: ...
```

Nothing beyond these is designed here.

### 11.6 Start-up time

A cold run on this machine waits for the server to start. In this session's live runs a
whole triage run, start included, took 34 to 47 seconds. The server records each start-up
step and reports them (`GET /v1/health`, `boot`; `gact/boot_timing.py`), so the banner
prints the real figure. The client waits up to 90 seconds for health and 300 for
services (`client/connection.py`).

What reduces it, in order of effect:

1. `linger`: the server stays up for a while after the script, so the next run attaches
   at once. Most scripts are run many times.
2. The client polls in whole seconds while it waits; polling faster recovers up to two
   seconds.
3. The server's own start: imports, and the first fetch of the default marketplace on a
   fresh home. That is server work outside this plan; the boot record shows where the
   time goes.

### 11.7 A started server and an attached one

| | Started by the script | Attached |
| --- | --- | --- |
| Environment | the script's | whoever started it; the script's has no effect |
| Home: sign-ins, keys, plugins, saved servers | the person's, or its own with `home=` | the person's |
| Process settings | launch settings | refused |
| Lifetime | stops with its last client (or after `linger`) | never stopped by the script |
| Schedules and long jobs | stop with the server | keep running |
| Start-up | a full start | none |

---

## 12. The rest of the server, from a script

An agent's `run` covers most scripts. Everything else the server does is reachable from a
client object, grouped by area. An agent instance has one (`triage.client`); a script
that only manages a server makes one directly:

```python
import clio

with clio.connect(on=Local()) as client:
    client.models.list()                                   # accounts and their models
    client.plugins.install("github.com/acme/lab-plugins", ref="v1.4.0")
    client.connectors.set("home-assistant", url="http://ha.local:8123")
    client.policies.add(tool="shell_bash", action="deny", workspace="*")
    for s in client.sessions.list(waiting_on_person=True):
        print(s.title, s.status)
```

| Namespace | What it does | Routes | Today |
| --- | --- | --- | --- |
| `sessions`, `messages` | list (search, paging, children), get, update, delete, fork, move, export, import, share; messages, search, queue | `gact/routes/sessions.py`, `messages.py`, `mailbox.py` | partly |
| `workspaces` | create, list, update, delete; files (list, read); grants | `gact/routes/workspaces.py` | CRUD only |
| `artifacts`, `documents` | list, resolve by name, bytes, lineage; tables and rasters; documents | `gact/routes/artifacts.py`, `documents.py` | documents only |
| `tasks` | query, observe, wait, result, cancel, pause, resume | `gact/routes/tasks.py` | none |
| `schedules` | add (cron, at a time, after a delay), list, run now, enable, delete | `gact/routes/schedules.py` | none |
| `agents`, `plugins`, `marketplaces` | list, preview a resolution, save a user agent; install, trust, update, pin | `gact/routes/plugins.py`, `extensions.py` | list agents |
| `models` | accounts and models, the provider, the fast model and helper roles | `gact/routes/fleet.py`, `fleet_settings.py`, `providers.py` | read the provider |
| `auth` | sign-in subjects, vault state, credentials delegated to sites | `gact/routes/auth_unified.py`, `auth_vault.py`, `auth_delegations.py` | none |
| `connectors`, `mcp` | catalog, values, enable; saved servers, sign-in, logs, a direct tool call | `gact/routes/connectors.py`, `mcp*.py` | none |
| `sources` | data sources and their operations (browse, link, download, review, apply) | `gact/routes/connected_storage.py`, `storage_*.py` | none |
| `compute` | sites, jobs, cancel, pull results; infrastructure targets and services | `gact/routes/compute.py`, `infrastructure*.py` | none |
| `policies`, `tools` | permission rules; a plugin's tool settings | `gact/routes/permissions.py`, `tool_settings.py` | permissions list and respond |
| `memory` | documents, search, proposals, export and import, switches | `gact/routes/memory_*.py` | none |
| `telemetry`, `health` | local rollups; health, capabilities, attached clients | `telemetry/routes.py`, `gact/routes/system.py` | health |
| `interactions` | pending questions and permissions of a session tree, and answers | `gact/routes/interactions.py` | questions, permissions |
| `request(method, path, ...)` | any route, with the client's auth, retries and typed errors | | private today (`_request`) |

Three of these with their own examples, because scripts ask for them often:

```python
# A schedule: this session runs a turn every weekday at 07:00.
with Monitor().session(title="nightly checks") as s:
    s.schedule("Check last night's runs and summarize failures.",
               cron="0 7 * * 1-5", timezone="America/Chicago")

# A standing rule, for every session of a workspace.
client.policies.add(tool="fs_write_file", action="deny", workspace=ws.id)

# What can this server run?
for account in client.models.list():
    print(account.provider, [m.id for m in account.models], account.signed_in)
```
**[client]**, over routes that exist. One server change helps here: `PUT /v1/policies`
replaces the person's whole list (`gact/routes/permissions.py::put_policies`), so adding
one rule is read, append, write, and races other writers. An add route and a remove
route fix that (S11, section 15).

A schedule fires only while its server is running, so it belongs on a server that stays
up (`clio start`, a deployed server, or `keep=True`), not on one that stops with the
script.

The wrappers are written by hand, a few methods per area, typed with the server's own
models. They are not generated from the route list: most of the 597 routes serve the
app's screens and are of no use to a script.

---

## 13. Errors

Set-up errors raise before a run; a run that fails returns a result (8.1). Every error
says what is wrong and what to do.

| Error | When | Raised or returned |
| --- | --- | --- |
| `AgentDefinitionError` | a class is defined wrongly (3.1) | raised at the class statement |
| `ImportError` | a plugin, agent or skill name is misspelled | raised when the script loads |
| `VersionMismatch` | the script and the server are different CLIO versions | raised on connect |
| `ServerUnavailable`, `ServerStartFailed`, `ServerClaimFailed` | no server, a start that failed, a remote port held by something else | raised on connect |
| `MissingModel`, `ModelNotReachable` | no model anywhere; a model the server cannot reach (6.1) | raised before the session |
| `MissingSetting` | a plugin input the agent needs is not given (10.1) | raised before the session |
| `SetupRequired` | sign-ins or keys are missing; lists all of them (10.3) | raised before the session |
| `SettingRefused` | a process setting on a server the script does not own; a managed lock (9.2) | raised before the session |
| `AgentNotAvailable` | the server cannot resolve the agent: an unknown plugin, an untrusted one, a collision; lists each problem | raised when the agent is sent |
| `ModelCannotSeeImages` | images sent to a model that takes none (7.2) | raised before the turn |
| `TypeError` | `Attended(...)` without both callbacks (7.8); a definition attribute passed to an instance (7.1) | raised where it is written |
| `RunFailed` | from `result.raise_for_status()` | raised on request |
| `OutputUnavailable` | `result.output` on a run that produced none (8.2) | raised on access |
| `result.error.code == "output_schema_unmet"` | the typed result did not validate after the retries | returned |
| `"run_limit_reached"` | a limit was reached (7.5) | returned |
| `"script_tools_offline"`, `"script_hooks_offline"` | a script tool or a fail-closed script hook was needed after the script exited (5.4, 5.7) | the tool's result, in the session |
| `"egress_not_allowed"` | a host outside the run's network list (9.5) | the tool's result |
| `"unattended_no_person"` | something needed a person (1.2); also in `result.refused` | the tool's result |

`result.error` carries `code`, `message`, `details`, `recoverable` and `retry_after_s`.
Today the first field is named `error` (`client/types.py::ErrorInfo`), which reads
`result.error.error`; it gains the name `code`, and the old name stays as an alias.

---

## 14. What this plan leaves out

- **Orchestration.** Chains, graphs, flows and workflows written in a script. The branch
  has a first form (`clio/workflow.py`, `ClioClient.run_workflow`,
  `examples/sdk/chain.py` and `graph.py`); its design was not settled and waits for its
  own plan. Where it will attach: a flow or workflow is run against the same agent
  classes, sessions and settings defined here, and a flow written in a script would
  travel in the script plugin (5.1).
- **Narrowing the fence below the workspace, and a fence per session for MCP servers**
  (9.4).
- **Launchers beyond `Local`, `Remote(Ssh(...))` and `Remote(url)`** (11.5), and remote
  sandbox providers in the sense of Flue's (a rented machine as the agent's workspace).
- **A separate SDK package.** There is none: the SDK stays in this repository and in the
  one distribution, `clio-agent`, which provides `import clio`.
- **The app's settings window** is listed as a phase (16) but designed only as far as
  "the agent tab becomes a full window that writes the session settings of 9.2".

Against Flue, three earlier gaps turned out to be closed on `develop`: OpenTelemetry
export exists (9.7); a one-line runner exists (`clio-agent -q "..." --json`,
`ui/cli.py`); a scripted model for tests exists (`scripts/scripted_model_server.py`).
What this plan borrows from Flue is the list of variables a command may see (9.4) and a
timeout per tool (5.4).

---

## 15. Server changes

Everything marked **[server]** above, in one list. Sizes are rough: S is days, M is one
to two weeks, L is more.

| # | Change | Where | For | Size |
| --- | --- | --- | --- | --- |
| S1 | A script agent may be "a shipped agent plus changes": `extends`, `add`, `remove`, and its own `role`, `flow`, `requires`, `prefers` | `plugins/script_agents.py`, `plugins/service.py` (beside `save_user_agent`) | 3.3 | S |
| S2 | The script plugin: sent with the agent, kept in a `script` marketplace, left out of the library and the + menu, shown in the agent's composition, replaced when the class changes. Carries instructions, skills, MCP servers and subagents | `plugins/script_agents.py`, `plugins/local.py`, `gact/routes/plugins.py` | 5.1 to 5.6 | M |
| S3 | An agent without `core`: `react` provided by the runtime, core's injections only with core, `submit` only when needed; `bare` removed | `clio/agent.py`, `plugins/resolve.py`, `flows/runner.py`, `injections/declarations.py`, `gact/agents/` | 3.4 | M |
| S4 | The typed result: an `output` field on `submit` from the request's schema, the correction loop, the typed failure, the value on the final message | a new owner module beside `gact/agents/builders.py`; `gact/message_contract.py`; `gact/hooks/stop_loop.py` | 8.2 | M |
| S5 | Script tools and hooks: a call that waits for the client, published on the session's stream and answered over the API; the offline reasons; presentation of a script tool's row | a new owner module beside `gact/external_task_inputs.py`; `gact/interaction_types.py`; `gact/hooks/`; gact-tui for the rows | 5.4, 5.7 | L |
| S6 | Session settings: the `settings` block, the session-aware lookup, the declared list of eligible keys, effective values with their sources. First keys: tool permissions and callers, the fast model, subagent model defaults, sampling, turn timeout | a new `gact/session_settings.py`; the readers named in 9.2; `gact/types.py::CreateSessionRequest` | 9.2, 9.3, 6.2 to 6.4 | L |
| S7 | Launch settings: an overlay layer in `resolve`, passed by the client when it starts a server; `linger` | `conf.py::ConfigStore.resolve`, `serve.py` | 9.2, 11.2 | S |
| S8 | The fence per run: extra write folders for shell, code and file tools; the list of variables a command may see | `runtime/sandbox_roots.py::effective_write_roots`, `tools/write_scope.py`, `tools/servers/shell_server.py`, `gact/code_mode/kernels.py` | 9.4 | M |
| S9 | Limits: keep the `max_turns` count with the session; a wall-clock limit for a run; a timeout per tool | `gact/run_limits.py`, `tools/mcp_executor.py` | 7.5, 5.4 | S |
| S10 | Network: an unknown host in an unattended run is refused at once; a list per run for shell and code; the same decision for tools inside the server | `gact/runtime/grants.py`, `gact/runtime/grant_resolver.py`, `tools/servers/web_server.py`, `search/` | 9.5 | M, then M |
| S11 | Add and remove one permission rule | `gact/routes/permissions.py` | 12 | S |
| S12 | Plugin inputs per conversation: a connector counts as on for a conversation that carries its plugin with every input; secrets held for a session tree; `${VAR}` per session; a model key for one session tree | `connectors/server_gate.py`, `connectors/materialize.py`, `tools/mcp_config.py`, `providers/credentials.py` | 10.1, 6.5 | L |
| S13 | An unattended run's folder grant ends with the run | `gact/unattended.py::grant_folders` | 9.8 | S |
| S14 | Accept a `traceparent` on a message | `telemetry/otel_mapping.py`, `gact/message_contract.py` | 9.7 | S |
| S15 | A plugin's own MCP server: a tools filter, and a start failure that fails the run unless the server is optional | `plugins/manifest.py`, `tools/mount_failures.py` | 5.5 | S |
| S16 | Apply the session's effort when a message names none | `gact/turn_reasoning.py::apply_turn_reasoning` | 6.2 | S |
| S17 | A server with its own home may read the person's vault, without the meaning of a site vault | `vault/paths_internal.py`, `providers/credentials.py` | 11.2 | S |

New code goes in owner modules, as the table says, and not into `turn.py`, `builders.py`
or `app.py` (`.claude/CLAUDE.md`, "No accretion").

---

## 16. Phases

### 16.1 Order

Each phase ends with the examples in `examples/sdk/` rewritten to what it adds and run
live. Efforts are estimates for one person, and they are rough.

| Phase | Contents | Server | After | Effort |
| --- | --- | --- | --- | --- |
| 1 | **Define and run.** Class defaults and checks, `plugins` / `without`, the generated marketplace module, `run` / instance / `session`, model layering and the per-model check, effort, mode, conversation mode, files and images, control, results (artifacts, changes, usage, tasks, trace), the version check, the banner, `on=Local` (its own process and in the script's) and `Remote(url)`, errors. The two marketplace agents move to `without` | S1, S16, S17 | | 5 weeks |
| 2 | **Typed result** | S4 | 1 | 1.5 weeks |
| 3 | **Script content, part 1:** the script plugin, instructions, skills, MCP servers, subagents; marketplaces named in the script | S2, S15 | 1 | 2 weeks |
| 4 | **Agent without `core`** | S3 | 1 | 1 week |
| 5 | **Script tools and hooks** | S5 | 3 | 3.5 weeks |
| 6 | **Settings:** session settings and launch settings; `tool_policy`, `fast_model`, `subagent_models`, sampling, timeouts; sources for server-side values | S6, S7, S9 | 1 | 3 weeks |
| 7 | **Sandbox and network** | S8, S10, S13 | 6 | 4 weeks |
| 8 | **Outside world:** plugin inputs, `Secret`, `clio-agent setup` and `clio.check`, data sources, compute reads | S12 | 6 | 3 weeks |
| 9 | **The app's settings window** (gact-tui): the agent tab becomes a full window, composition first, then the per-session settings, writing the same session settings | | 6 | 2 weeks |
| 10 | **Management namespaces** (section 12), a few at a time | S11 | 1 | 2 weeks, alongside |
| 11 | **`Remote(Ssh(...))`** | | 1 | 2.5 weeks |
| 12 | **A script that answers the agent** (`attended=Attended(...)`) | | 1 | 1 week |
| 13 | **Documentation** (16.4): the SDK as its own category on the website, and the README | | all | 2 weeks, plus a page drafted with each phase |

Phases 2, 3, 4, 6, 10, 11 and 12 can run side by side once phase 1 is in.

### 16.2 How each phase is checked

The repository's rule is narrow and deep (`AGENTS.md`, Testing Guidelines): contract
tests at real boundaries, journeys against a real server with the scripted model, and no
regression test per bug. For the SDK that means:

- **A contract test** for each new wire shape between the client and the server: the
  script agent record, the `settings` block, the typed result, a script tool call.
- **A journey** in `e2e/` per phase: a real `clio-agent serve`, the scripted model
  (`scripts/scripted_model_server.py`), a script that uses the phase's feature, and
  assertions on what the script got back and what is on disk.
- **A live run** with `claude_code`, the only provider reachable from a cloud session.
  A prompt that names the tool or the steps verifies the mechanism only. Evidence of
  the agent's judgement needs a plain request (`CLAUDE.md`, "What a live scenario
  proves"), and each result is recorded as one or the other.

Done when, per phase:

1. The rewritten `examples/sdk/triage.py` fixes its demo bug through `Triage.run(...)`
   from a cold start, and its own check passes (plain request). The same script against
   a server with no default model runs, because it names its model. `timeout=5` returns
   `cancelled`. A file outside the workspace reaches the agent; an artifact's bytes come
   back. `Triage2(Triage)` with `without = [shell]` runs, and the session's agent shows
   no shell. The same example with `on=Local(in_process=True)` passes with no
   `clio-agent serve` process started.
2. `Triage.run(DEMO_ISSUE, output_schema=Report)` returns a `Report` whose file and line
   match the demo's bug (plain request); the number of corrections over ten runs is
   recorded. A schema the task cannot meet ends in `output_schema_unmet` after the
   retries (mechanism).
3. A plain request that a skill is relevant to, without naming it, loads the skill. A
   server from `McpServer.stdio` is used from a plain request. The script plugin does not
   appear in `GET /v1/plugins` and does appear in the session's composition.
4. `Barebone.run("Explain Landlock in two sentences")` answers in one model call; the
   recorded request has the role as its only system text and no tools.
5. A plain request ("who reported the login crash?") makes the agent call the script's
   `find_customer`; the call is one readable row in chat and Evidence. After the script
   exits, continuing the session in the web UI shows `script_tools_offline` on the row.
   A `tool_call` hook in the script refuses a shell command the agent tried, and the
   agent says so; a `stop` hook sends the agent back once (mechanism).
6. `ToolPolicy(deny=[shell.tools.shell_bash])`: the recorded request has no `shell_bash`
   and the agent says so (plain request). `ToolPolicy(model=None, code=All)`: the request
   lists `run_code` and no other tool, and a plain request is solved through code.
   `fast_model=...`: the session's title call is recorded on that model.
   `Builder(sandbox=False)` on a server the script did not start is refused with
   `SettingRefused`.
7. With `Sandbox(write=[cache])` a build that writes the cache folder succeeds, and the
   same request without it is refused by the fence. A plain request that needs a host
   outside the list fails at once with `egress_not_allowed`, and the result says whether
   the machine enforces the rule.
8. With no key and no terminal, a script stops before its session with `SetupRequired`
   listing everything. Under a pseudo-terminal `clio-agent setup` asks for each. `data.folder`
   and a public `data.s3` source are attached and used from a plain request. Sign-ins
   that need a browser cannot be completed from a cloud session and are recorded as not
   verified live.
9. Screenshots at desktop and phone widths; a value changed in the dialog is what a
   script reading the same session sees.
10. Each namespace's methods against the journey server.
11. `Remote(Ssh(...))` against an SSH server on loopback: absent, it installs, starts,
    forwards and runs; present, it connects and does not stop it. A real HPC login node
    is not reachable from a cloud session and is recorded as not verified live.
12. With `attended=Attended(...)`, a request that needs a file outside the workspace
    reaches the permission callback, and its refusal is what the agent sees. A callback
    that never returns is counted as a refusal after the timeout. `Attended()` with one
    callback missing is a `TypeError`.
13. The website builds with the new category, and the exported copy for the guide plugin
    is up to date. Every example on those pages is a file a journey runs. The README's
    quick start, pasted into an empty folder, runs live on `claude_code`. A coding agent
    given only the published pages writes a working script for a task it was not shown
    (plain request).

### 16.3 What reading the code could not settle

Each needs a run, or a machine this session does not have.

- Whether a deeply nested `output_schema` survives on `claude_code`, whose tool calls
  are rendered as text (`providers/claude_code_engine.py`): ten live runs with a nested
  type.
- Whether every reader named in 9.2 runs with the session known. The lookup falls back
  to `conf.resolve` when it is not, and that must be logged per key during phase 6, not
  assumed.
- Whether two servers can share one CLIO home (9.2, 11.2). If not, a second server with
  other launch settings gets a home of its own.
- Whether the network rule is enforced or cooperative on macOS and Windows: one
  `curl --noproxy` test on each.
- `Remote(Ssh(...))` on a real login node: second factors, reach to PyPI, proxies.
- Whether a connector's values set in session metadata at creation mount the right
  server on the first turn (read as yes from `plugins/servers.py`; not run).

### 16.4 The last phase: documentation

The SDK is finished when someone who has never seen CLIO can use it from the website.

**What exists.** The website has a category named "Build with the SDK"
(`site/src/sidebar.mjs`, nine pages under `site/src/content/docs/docs/sdk/`). It is
about writing plugins and agents for a marketplace. Nothing on the website covers running
CLIO from a script; the client is documented only in `src/clio_agent/client/README.md`.
The repository's `README.md` presents the app and does not mention Python.

**The website: a category of its own, "CLIO from Python".** It sits before the existing
category, which is renamed "Build plugins" so that two categories are not both called
the SDK. One page per chapter of this plan, each opening with a complete script:

| Page | Covers | From |
| --- | --- | --- |
| Start here | install, one script, run it, what the banner means | 1, 7.7 |
| Define an agent | the class, inheritance, `plugins` and `without`, the shipped agents | 3 |
| Plugins and marketplaces | imported plugins, other marketplaces, giving a plugin its inputs | 4, 10.1 |
| Bring your own | instructions, skills, tools, hooks, MCP servers, subagents | 5 |
| Models and keys | the main model, effort, the fast model, subagent models, keys | 6 |
| Run | `run`, `stream`, `session`; files and images; stop, steer, retry; limits | 7 |
| Answer the agent yourself | attended runs with callbacks | 7.8 |
| Results | the typed result, artifacts, changes, usage, the trace | 8 |
| Settings | tool policy, mode, the sandbox, the network, memory | 9 |
| Data and compute | data sources, relay sites | 10.2, 10.4 |
| Where CLIO runs | its own process, in the script's process, a remote server, SSH | 11 |
| Set-up, secrets and CI | `clio-agent setup`, `Secret`, running with no person | 10.3 |
| Manage a server | the client's namespaces | 12 |
| Errors | each error, what it means and what to do | 13 |
| Coming from LangChain, Flue or pi | the same small program in each, side by side, and what differs | |
| Reference | every public name of `clio`, with its arguments | |

Rules for these pages:

- **An example on a page is a file that runs.** Each code block is taken from a script
  under `examples/sdk/` that an `e2e` journey runs against the scripted model, so a page
  cannot show code that no longer works.
- **The reference cannot fall behind.** A check compares the names on the Reference page
  with `clio.__all__` and fails on a public name with no entry.
- **Pages are drafted with their phase** and marked with the version they need, as the
  site's "Features and versions" page does. This phase completes, orders and edits them.
- **The guide plugin gets them too.** The site's pages are exported into the built-in
  guide plugin and checked in CI (`site/scripts/export-docs-markdown.mjs --check`), so
  CLIO's own agent can answer questions about the SDK, and a coding agent can read the
  same text.

**The README.** Projects of this kind put a script on the first screen: pi's READMEs go
straight from "Installation" to a "Quick Start", and Flue's opens on what the framework
is for and its features. CLIO's README keeps its opening paragraph and then offers the
two ways in, side by side: the app, and Python. The Python part has the install line,
one complete script of about ten lines, the five things that script gets for free (a
workspace and a fence, any provider, typed results, its own tools, a server it does not
have to manage), and links to the new category and to `examples/sdk/`.
`examples/sdk/README.md` becomes the index of the examples, and
`src/clio_agent/client/README.md` shrinks to a pointer to the website.

---

## 17. Decisions

Settled with the lead on Dec 22, 2026.

| # | Decision | Outcome |
| --- | --- | --- |
| 1 | Settings through session settings and launch settings (9.2) | Yes. Settings were global because CLIO was built around one person in the app; scripts need them per session, and the app gets the same per-session settings in its own window (phase 9) |
| 2 | Where a script's `@tool` runs (5.4) | In the script, over the session's connection |
| 3 | A subclass of a shipped agent is sent as that agent plus changes (3.3) | Yes |
| 4 | `plugins` becomes additive, with the release steps (3.2) | Yes |
| 5 | In process (11.2) | Supported, as `Local(in_process=True)` |
| 6 | A local server's home (11.2) | The workspace is the folder the script runs from. The home is the person's by default; a home of its own is optional and keeps the person's sign-ins unless the script asks for an empty vault |
| 7 | Names: `output_schema`, `output_retries`, `fast_model`, `subagent_models`, `ToolPolicy(model=, code=, deny=)`, `Sandbox(write=, env=, network=)`, `conversation`, `configure=`, `on=`, `instructions` | Yes |
| 8 | The variables a command may see (section 18, item 2) | `env=` states them for a run. By default, for every session, the provider key variables the catalog names are dropped |
| 9 | Remove `bare` once an agent can drop `core` (3.4) | Yes |
| 10 | Sites from a script (10.2) | Wrap relay's CLI now; ask relay to publish its site schema as a plugin input |
| 11 | Attended runs (7.8) | Unattended by default. Attended only through callbacks, and both must be given or it fails |
| 12 | Hooks from a script (5.7) | In, with script tools |
| 13 | Packaging (14) | One repository and one distribution; no separate SDK package |
| 14 | Fixed words (decided after the plan was built) | A word with a fixed set of values is a name (`Conversation.coding`, `On.tool_call`, `Status.completed`), never text, so an editor completes it and a type checker catches a wrong one before the script runs. A two-valued word is a flag (`keep_children=True`). Free text stays text: model ids, hosts, addresses, variable names, the request. Where this plan's own samples write such a word as text, the name is meant; the ledger lists each |
| 15 | Conversation mode (3.5; decided after the plan was built) | Not a setting. Science and coding mode are how the app presents a conversation. A script's agent runs with exactly the plugins of its class, and the science plugins come from subclassing `Science`. This replaces what 3.5 says of a `conversation` setting |

One point is still the lead's to confirm: which of the two local forms is the default
(11.2). The plan assumes a process of its own.

---

## 18. Found on the way

Things read in the code while writing this plan that are wrong or risky today, whether or
not the SDK is built. "From reading" means it was not exercised.

1. **The marketplace branch of this work is not safe to merge yet.** It imports the SDK
   from `clio`. An installed CLIO follows the marketplace's `main` branch, and an older
   CLIO has no SDK under `clio` (`clio.Agent` there is the client's row type). The
   marketplace commit must raise `min_clio_version` to the release that carries this
   branch, and that number is not known yet. Until it is, the marketplace branch stays
   unmerged. The clio-agent branch is safe either way: `clio_agent.sdk` remains an alias,
   so it loads both old and new marketplaces.
2. **Commands the model writes can see provider keys.** The shell and the `run_code`
   kernel inherit the server's whole environment, minus CLIO's own tokens and
   `CLIO_SECRET_*` (`tools/servers/shell_server.py`, `gact/code_mode/kernels.py`). A
   server started with `ANTHROPIC_API_KEY` in its environment shows it to `env`.
3. **An unattended run can wait for ever on the network.** In a deny-mode workspace, for
   any private or loopback host, and for the browser's host question, the server asks a
   person with no deadline and no unattended branch
   (`gact/runtime/grants.py::_prompt_egress`, `gact/browser/host_gate.py::_ask`).
4. **An unattended run leaves two things behind.** A folder it was granted outside the
   workspace is saved as a workspace grant with grantor "user"
   (`gact/unattended.py::grant_folders`), and a plugin it trusted stays trusted in the
   person's store.
5. **Client defects.** `messages.post(agent_id=...)` always fails: the server rejects
   the field (`gact/message_contract.py::PostMessageRequest._no_turn_agent_override`).
   `sessions.create` always sends `mode="edit"` and `edit_mode="diff"`, which overrides
   the server's defaults for new sessions. `RunResult.artifacts` holds the first 50
   records only. The client's docs point to `list_models`, which is an agent tool and not
   a client method.
6. **Fields that do nothing.** A session's `metadata.effort` is shown and never applied
   to a turn. A message's `behavior.confirmation_policy` and `execution_mode: "plan"`
   are accepted and have no reader.
7. **`max_turns` is counted in memory** and starts again when the server restarts
   (`gact/run_limits.py`).
8. **From reading:** `gact/session_run_setup.py::_flow_plugin_refs` passes a plugin id
   where `PluginStore.trust` expects a marketplace name, so an unattended session whose
   flow comes from an untrusted plugin inside a larger marketplace would fail with
   `marketplace_not_installed`.
9. **From reading:** a plugin whose only Python is a `run_code` kernel binding is not
   counted as executable, so its binding appears to load from an untrusted marketplace
   (`plugins/loader.py`, `_PYTHON_DIRS`; `plugins/kernel_bindings.py::resolution_rows`).
10. **From reading:** `gact/relay_carrier.py` calls a relay tool named `vault`. The
    relay clone read for this plan (2.0.0a133) and the pinned plugin's `tools.json` have
    no such tool. The pinned wheel itself was not inspected.
11. **From reading:** `models.allowed_providers` and `models.require_approved_providers`
    are compiled into policy and reported, and no reader on the model path was found
    (`policy/factory.py`).
12. **Session metadata keys the server treats as its own can be set by a client:**
    `fleet_spending_consent`, `model_choice`, `model_role`, `memory_curator` are not in
    `gact/unattended.py::RESERVED_METADATA_KEYS`.
13. **Two tests on this branch predate `develop`'s test policy.** They are regression
    tests for the two cold-start bugs (`tests/test_gact/test_lm_provider_while_starting.py`
    and the 503 case in `tests/test_client/test_runs.py`). Phase 1's journey, a script
    from a cold start, covers both; they should be removed when it lands.
