# Plugin files plan: writing a plugin

A person should be able to write a plugin in one Python file, drop it in a folder, and use it in the next message. The same class should work in a script, as a personal plugin and as a marketplace plugin, with no rewriting between them.

Three ideas carry the design:

1. **One way to write it.** A `Plugin` lists what it brings, with the attributes an `Agent` already has. The folder layout becomes something CLIO generates.
2. **Read, never run.** CLIO reads the class from its source. Nothing in the file runs before the person accepts it.
3. **Nothing is ignored.** A part that is misspelled, unlisted or in the wrong place is an error that says what to do.

It is finished when the acceptance cases below pass, among them the pi ports of the hooks plan, each written as one file.

This is one of three plans that make one change:

- `plugin-files-plan.md` (this one): how a plugin is written, loaded, trusted and shared.
- `plugin-hooks-plan.md`: what a hook or command can do, `PluginHost`, the worker process, the plugin card and the words the interface uses.
- `plugin-views-plan.md`: tabs and file viewers.

File names are those of clio-agent `develop` at `b967f953e` (Dec 29, 2026). Where the rework in `plans/rework/` has already built a module, the classes here go in that module. This plan replaces what `plans/rework/sdk.md` says about `Plugin` and what `plans/rework/plugins.md` says about `ScriptPlugin` and `requirements`. The examples mark a tool with `read_only=True`, as it is on `develop`. Where `sdk.md`'s `annotations` have replaced it, they use those.

## What is wrong today

| Finding | Where | Effect |
| --- | --- | --- |
| An agent class in a script can list tools, hooks, skills, MCP servers, subagents, peers and instructions. A `Plugin` can state only its id, version, requirements and model needs. | `clio/definition/`, `clio/plugin.py` | The same content is written in two different ways |
| `tools = [...]` on a `Plugin` is accepted and does nothing. So is a misspelled attribute. | `Plugin` has no check when a class is defined | The author gets no error and no tool |
| A file in `tools/` that also defines a hook loads the tool and drops the hook. It loads only when the same file is copied into `hooks/`. | `_python_parts` in `plugins/loader.py` collects one kind per folder | One file cannot hold a plugin |
| A script's class is packed into a plugin folder on every run, but its tools and hooks are sent as declarations and answered by the script. Installed as a plugin, that folder has its skills and subagents, and not its tools, hooks or peers. | `clio/script_plugin.py` | A working script cannot become a plugin |
| Reading a trusted plugin's tools and hooks imports its files into the server. | `_import` in `plugins/loader.py` | A plugin's code runs while CLIO is only listing it |
| The tutorial's first plugin is a marketplace index, a manifest and one file per part in fixed folders, then an install and a trust step. | `site/src/content/docs/docs/sdk/build-a-plugin.mdx` | A small change to the agent is a project |

## Writing one

```python
"""lab_safety.py"""
import re

from clio import On, Plugin, Power, hook, tool
from clio.marketplace.default import shell

PATIENT = re.compile(r"\bP\d{6}\b")
DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b")

@tool(read_only=True)
def list_runs(folder: str) -> list[str]:
    """Lists the instrument runs in a folder."""
    ...

@hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
def hide_patient_ids(ev):
    """Replaces patient ids before a message is sent to a model."""
    return hook.change(view=ev.view.map_text(lambda text: PATIENT.sub("[id]", text)))

@hook(On.tool_call, title="Ask before deleting files", tools=[shell.tools.shell_bash], may=[Power.ask])
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")

class LabSafety(Plugin):
    """Hides patient ids, and asks before deleting files."""

    instructions = "Raw data is in raw/ and is never edited."
    tools = [list_runs]
    hooks = [hide_patient_ids, confirm_delete]
```

That is a whole plugin. Its id comes from the class name (`lab-safety`), as an agent's does, and its description from the docstring. A version is needed only to share it.

### What a class can list

| Attribute | Holds |
| --- | --- |
| `instructions` | Text added to the agent's prompt |
| `tools`, `hooks`, `commands`, `data` | Functions with `@tool`, `@hook`, `@command` or `@view_data`. `tools` also takes `native_tool(...)`, as the `tools/` folder does today. An `@host_call` function is named by its `kernel_bindings` entry in `plugin.json`, not by the class. |
| `skills` | `Skill.dir("skills/report")`, or `Skill.text(name, description, text)` to keep one in the file |
| `reminders` | `Reminder(name, event, text)`, which becomes an injection |
| `mcp`, `subagents`, `peers` | As on an agent class today |
| `flows` | `Flow` classes |
| `tabs`, `viewers` | `Tab` and `Viewer`, as the views plan defines them |
| `catalogs` | Folders with A2UI catalogs |
| `requires`, `model`, `prefers` | As today |
| `roles` | The models its code calls: `{"summary": Role("Writes the summary", prefers=...)}`, or `Role(..., kind=RoleKind.classifier)` |
| `settings` | `Setting(name, title, default)`, shown on the plugin's page in Settings and read with `host.settings.get(name)` |
| `capabilities` | What the code uses of `PluginHost`, as the hooks plan lists them. A data function has its read-only ones without listing them. |
| `network` | The hosts it reaches |
| `requirements` | Python packages it needs, as PEP 508 text |
| `npm_requirements` | npm packages its pages and its Node.js programs import, each as `name@version` with one exact version. See [npm packages](#npm-packages). |
| `runtimes` | Programs its tools run on that CLIO installs: `Runtime.chromium`, `Runtime.tectonic`, `Runtime.documents`, `Runtime.ripgrep`, `Runtime.github_cli`. See [Runtimes](#runtimes). |
| `id`, `title`, `version`, `author`, `license`, `homepage`, `keywords`, `category`, `platforms` | Facts about it |

Each attribute is one module in `clio/definition/`, which checks it, reads it and packs it. A new kind of part is one more module there, and nothing else changes. `Agent` keeps the attributes it has. An agent that wants the others lists a plugin that has them.

An unknown attribute is an error when the class is defined, with the nearest known name. A name that starts with an underscore is the author's own. A function with `@tool`, `@hook`, `@command` or `@view_data` that no list names is an error too, so a forgotten one is found before it is missed.

### One file or a folder

| Form | When |
| --- | --- |
| `lab_safety.py` | Everything is in the file |
| `lab-safety/plugin.py` with other files beside it | It has skill folders, pages, catalogs, prompt files, flows or Python modules of its own |
| A package with `plugin.json` | It is shared. CLIO generates it. |

A path in the class, in `Skill.dir`, `PromptFile`, `Tab`, `Viewer` or `catalogs`, is relative to the folder `plugin.py` is in, and is looked up when it is used. `Skill.dir` today resolves beside the calling file and checks at once; it changes to this. A path or link that leaves the folder is refused before anything is copied. A plugin with paths needs the second form. `plugin.py` imports its own modules with `from .models import ...`. A file or folder holds one `Plugin` class.

A folder with `plugin.py` at its top is the second form, whether or not a `plugin.json` is beside it. A package has `plugin.json` and no `plugin.py` at its top.

A flow, a peer's launcher and an `@host_call` function are each written in a module of their own beside `plugin.py`, because the server imports that module and only that one. It may not import the plugin's `requirements`. `plugin check` reports a mix as `part_needs_own_module`.

### Reading it

CLIO reads the class with `ast`. In a list or attribute it accepts:

- a literal, or an f-string made of these;
- a name the file binds once, to one of these or to a decorated function or a `Flow` class;
- a call to one of `clio`'s own types with such values, such as `Subagent(...)` or `McpServer.http(...)`;
- something imported from `clio` or from a marketplace module, such as `shell.tools.shell_bash`;
- the same from a module of the plugin's own folder.

The arguments of the four decorators follow the same rule, because the powers are there. A listed function is defined once, at the top level, with one decorator, imported from `clio` and never rebound.

Anything else is `plugin_not_readable`, with the line and what to write instead. The rest of the file is free Python. This limit is what lets the card describe a plugin that has not run.

What was read is what CLIO uses: the parts, their powers, their titles, the hosts. When the file is imported, each listed function is looked up by name. A tool's argument schema comes from that import, after trust, and is kept with the version. Importing the file cannot add a part or a power, and a different value found then is not used.

## Using it

### Where files go

| Place | Applies to |
| --- | --- |
| **My plugins**, `my-plugins/` in CLIO's configuration folder | All of the person's conversations, with any agent |
| **This project**, `.clio-agent/shared/plugins/` in the workspace | Conversations in that workspace, for everyone who works in it |

The place is on the machine where the agent runs. **My plugins** in Settings lists both. It can create one, import a file or a ZIP, open the folder, show the code, and set a plugin to "Only when I pick it". A project's plugins, their viewers included, exist only in that workspace. Two plugins with one id is an error that names both files, and neither loads until one is renamed or removed.

A script runs exactly what its class names. These folders do not add to it.

### Accepting it

A new file shows the plugin card in the conversation: what it can see, change, stop and question, and where it goes online, as the hooks plan writes it. This plan adds these lines:

- "**Runs without asking** `list_runs`, which can only read", for a `read_only` tool, and "**Runs without asking** `submit_run`, which can change files", for one with `permission="allow"`. Where the worker cannot be confined, both are ignored and the tool asks like any other.
- "**Installs** pymatgen"
- "**Downloads** Tectonic, about 40 MB, the first time it is used here", for each of its `runtimes`
- "**Hands work to** an agent at weather.example.org" for an A2A peer, and "**Starts** the program `notebook-agent` on this computer" for an ACP peer. A peer whose address the person gives later says "an agent at an address you choose".
- "**Uses** your DOCS_TOKEN with docs.example.org"
- "**In this project**, from its files", for one that arrived with a repository

Until the person accepts, no line of it runs.

Every later change asks, and shows the difference, with two exceptions:

- **Accept future edits too**, a choice on that question. From then on, on that computer, a saved change to that file applies at the next message. It covers the code inside functions and the text of instructions and skills. A change to anything the card shows still asks: a part added or removed, a power, a point, a `tools` or `purposes` filter, `fail_closed`, `read_only`, `permission`, `replaces`, a capability, a host, a package, a runtime, a peer's address or program, a secret, a program or a required plugin.
- In My plugins, a changed `.md` or image file applies without asking, as it does for an installed plugin today.

A plugin with a flow, a peer's launcher or an `@host_call` function asks for every change to code, because those run in the server and are not confined. So does every plugin on a machine where the worker cannot be confined. **Accept future edits too** is not offered for them.

- When a change applies, the turn says so: "Lab Safety changed", with **See what changed** and **Undo**.
- While a change waits for an answer, the version accepted before keeps running.
- The agent changes a plugin through `make_plugin`, which always asks and shows the difference, for plugins the person wrote too. On the `bypass` approval mode, a plugin it created in that conversation, and that nobody else has changed, runs there without a question, as today, and the person is asked before it applies to any other conversation. A change to any other plugin asks on every mode.
- Every fence denies writes to `my-plugins/`, `.clio-agent/shared/plugins/` and the trust records where it can, and the permission gate refuses a file tool that targets them. MCP servers are granted the subfolders of the configuration folder they need, where today they are granted all of it.
- Landlock cannot deny a folder inside a writable one, so there a project plugin is protected by the question alone, and **Accept future edits too** is not offered for it. On every system the choice is suspended for a change saved while a command or server of a conversation was running outside the fence: that change asks.
- Managed policy can turn off either place, or limit both to listed plugins.

### Changing it

CLIO watches both places. A saved change takes effect at the next message in every open conversation that has the plugin, with no command and no restart. A turn that is running finishes with the version it started with. Each version that ran is kept as a snapshot, so a past turn can be explained and undone. Deleting the file removes the plugin at the next message.

A mistake is shown where the person is, in plain words, with the line:

> **Lab Safety has a mistake on line 24**, so the version from before is still in use.
> `tolls` is not something a plugin can have. Did you mean `tools`?
>
> [Open the file]  [Ask CLIO to fix it]

### Packages

When the person accepts, `requirements` are resolved with `uv`, locked with hashes, and installed into an environment of their own, with progress. The plugin's worker runs in it. The lock is kept with the accepted version, so what runs is what was accepted. Changing the list asks, and so does **Update packages**.

- Only wheels are installed, because building a source package runs its code. Direct URLs and local paths are refused. A failure is `requirements_failed` with the package and the reason.
- The environment holds the plugin's packages and pydantic, and none of CLIO's. The part of `clio` a plugin is written with (the decorators, the types in the table above, `PluginHost` and the hook payloads) therefore imports only the standard library and pydantic, and the worker finds it on its path. Today `import clio` loads `clio_agent` and its dependencies. In a worker, the names of `clio.marketplace` are references with no agent code behind them, and `clio.Flow` is a base class without the engine. A test imports the example of this plan, and a plugin with a flow, in an environment with nothing else.
- A flow runs in the server, so it uses only the packages CLIO has. A plugin's `requirements` are for its other code. The packages of the default marketplace stay in CLIO's own runtime.

### npm packages

`npm_requirements = ["katex@0.16.11"]` is to a page what `requirements` is to a tool. A person who can install a Python package with a plugin can install a JavaScript one.

| Decision | Why |
| --- | --- |
| One list for pages and Node.js programs | They are one tree in one version, and a page is sent only what it imports. Two lists would put a package they share twice on the card. |
| Exact versions, no range | The author made the page against one version. What that version needs is still a range, so the lock names the whole tree. |
| The lock is npm's own format (`lockfileVersion` 3), as `npm-lock.json` | `npm ci` and a person can read it. Another name than `package-lock.json`, because a plugin's folder can hold an npm project of its author's own. |
| CLIO resolves, fetches and unpacks in Python | No Node.js is needed on the computer, and no `npm`, whose lifecycle scripts are the usual way in. The tree is the one npm makes, compared on packages of up to 268 others. |
| The registry is the one npm is set up for (`.npmrc`, `npm_config_registry`, a scope's own, its sign-in) | As uv's own settings decide for Python. CLIO has no setting or policy of its own for either. A lock of the public registry is fetched from the mirror; the SHA-512 decides. |
| No script of a package runs | A package that compiles something at installation does not work. It is said, not worked around. |
| A package without its lock is refused (`npm_lock_missing`); only CLIO's own plugins and a script's are looked up at first use | Loading never decides a version. |
| A page's names come from an import map in its document | It is the browser's own way, so a plugin needs no build step. CLIO writes it from each `package.json` (`exports` for browsers), and the page's content policy allows that one script by its hash. Rewriting the imports of each file as it is sent would change files whose hashes were accepted. |
| CommonJS is not converted | It would need a bundler in CLIO. The author bundles such a package and ships the output, as before. `plugin check` and `look_at_view` say what is wrong. |
| A page is not opened before its packages are there (`view_packages_preparing`) | The app asks again each second and shows how many are there. A page with half of its modules shows nothing. |
| `try_plugin_page` refuses a page with npm packages before the plugin is accepted | Nothing of a fetched package runs before the person says yes, in CLIO's own browser neither. |

- **When.** A plugin file's packages are looked up when the person is asked, so the card can say how many come along, from where and how large; accepting uses that very list. Nothing is downloaded before. They are then fetched in the background, and when an agent with the plugin is loaded and they are not there. The Python packages are prepared in the same way.
- **Where.** `<data>/pn/<plugin>/<lock>/node_modules`, for this plugin alone, beside `pe/` for Python; the two share `plugins/installations.py`, and are removed in the same way.
- **A page** has them at `@packages/<name>/<file>` in its own address. No other plugin's page has.
- **A Node.js program** (an MCP server; what the plugin's code starts; a command of `hooks.json`) starts with a `NODE_OPTIONS` that has Node.js look there where it found nothing else. `NODE_PATH` alone does not reach `import`. The plugin's folder stays as it was accepted. Node.js waits for the packages itself, when a name is asked for that is not there: a Python tool, a shell and a program that uses none wait for nothing.
- **The desktop bundle** has the files of the default marketplace's plugins in `plugin-npm/`, each named by its SHA-512 (`install/build_plugin_npm.py`), and asks no registry for them.

**What a hostile package could do.** In a page: read what the page shows and the data the page may ask for, draw what it likes in the frame, ask for a tool or a save, and reach the hosts of the card. It has no other network, no other file and no storage, as the page's own code has none. In a Node.js program: what the plugin's fence allows, which is to write the conversation's folders and the plugin's data, read most of the person's files but their keys and CLIO's own, and reach the declared hosts (an MCP server's fence records where it goes and does not hold it to them). Nothing of it runs in the server. **Not protected:** the SHA-512 says that the file is the accepted one and nothing of what is in it. A package that was hostile when the author chose it is installed as chosen.

### Runtimes

Some tools run on a program that is not a Python package: a browser, Tectonic, the documents helper, ripgrep, the GitHub CLI. A plugin names the ones its own tools use in `runtimes`. A plugin that requires another one gets that one's runtimes with it.

- CLIO installs them, pinned and checksummed, into its own cache. Nothing of a plugin runs to do it. Today the list of runtimes CLIO can install is fixed in `runtime/managed_runtimes.py`, where `PLUGIN_RUNTIMES` says which plugin needs which; this attribute replaces that table, and the table is deleted when the first-party plugins move to the class.
- A runtime is prepared in the background, at lowered priority, as soon as an agent that carries the plugin is loaded: at server start for the default agent, and when a conversation is created, opened or changed. An agent without the plugin downloads nothing. This holds for every kind of server, a script's included.
- A tool that needs a runtime still being prepared waits for it, with the download's progress on its row, and then runs. It gives up only at its own time limit, a cancel, or a failed download, each with a typed reason.
- A download is not tied to the server that started it: it finishes by itself, so a script that ends first finds the runtime ready on its next run. Stopping a server does not wait for one. What a killed download leaves is removed at the next start.
- A plugin outside the pinned marketplace can name only runtimes CLIO knows. A runtime of its own (an archive with a version, an address per system, a checksum and the program it provides) is a later step, and would be declared the same way, never as code that installs.

### Secrets

`Secret.env("DOCS_TOKEN")` in a script reads the script's environment. In an installed, personal or project plugin it names a secret the person gives. CLIO asks for it on the card, keeps it in the vault for that plugin, and passes it only to the server that names it. The same holds for a `${NAME}` in the `mcp.json` of any plugin outside CLIO's built-in and pinned marketplace, apart from the names CLIO defines, such as `${PLUGIN_ROOT}`. Today that is filled from the server's environment, so an installed plugin that relies on it asks once. The environment of CLIO's own process is never read for either.

## From a script

A `Plugin` class can be listed on an agent, whether it was defined in the script or imported from a file:

```python
from lab_safety import LabSafety

class Reporter(StandardAgent):
    """Writes up instrument runs."""
    plugins = [LabSafety]
```

Its functions run in the script, as an agent's own do now, with the script's rights, so a script is the quickest way to try a plugin. The agent's record carries one content entry per plugin class. A class with the id of an installed plugin stands in for it in that run. A part that needs CLIO's process, which is a flow, is refused with `part_needs_installing`.

Turning a script into a plugin is moving the lists from the agent class to a `Plugin` class. The functions do not change.

`clio.testing.run_hook` and `FakeHost` test one with no server.

## Sharing it

`clio-agent plugin export lab_safety.py` writes the package, and **Share** in My plugins does the same:

```
lab-safety/
  plugin.json                       generated from the class
  mcp.json                          generated, when it has MCP servers
  skills/run-report/SKILL.md        copied, or written from Skill.text
  ai.iowarp.clio/source/            plugin.py and everything beside it, unchanged
```

- The plugin's folder stays whole in `source/`, so paths and imports mean the same before and after. The page of a view is served from there.
- `ai.iowarp.clio/plugin.py` with no `source/` is a released plugin's, and keeps its meaning.
- Another host that reads Agent Plugins finds the manifest, the skills and the MCP servers. Export says which parts only CLIO runs (tools, behaviors, commands, views, peers, runtimes), so an author knows what another host will not get.
- The generated `plugin.json` and `mcp.json` are validated against the pinned Agent Plugins schemas, in export and in CI. Nothing the standard defines is stated only under `ai.iowarp.clio`.
- Export asks for what sharing needs and the class does not say: a version, an author and a license.
- `servers`, `connections`, `accounts`, `elicitation`, `setup`, `follows`, `defer`, `kernel_bindings` and `workflow_state` have no attribute. A plugin that needs one has a `plugin.json` with those keys beside its `plugin.py`, and the packager merges it. A field stated in both is an error. `plugin check` reports a generated file that differs from the class as `manifest_out_of_date`.
- Export runs the marketplace's checks, and marketplace submission uses the exported package.
- The generated `clio.marketplace` modules read the class the same way, so `from clio.marketplace.default import ...` works for it.

A single file can also be shared as it is. The person who receives it drops it in the folder and gets the card.

## Asking for one

"Ask me before anything touches the instrument computer" is enough. The builder writes one file in this form, or a folder when a page or a skill folder needs it, runs `plugin check`, and shows the card. `/capture` and `/optimize` write the same form. `make_plugin` takes the file and returns the checker's findings. It can change a plugin the person wrote, with the question above; `name_taken_by_person` is gone. A variation of a marketplace's plugin stays a new plugin of the person's, as now.

## Commands

| Command | Does |
| --- | --- |
| `clio-agent plugin new NAME` | Writes a starting file in My plugins, or in the project with `--project` |
| `clio-agent plugin check PATH` | Reads a file, folder or package, and prints the card and every finding |
| `clio-agent plugin export PATH [--to FOLDER]` | Writes the package |

`install`, `trust`, `update`, `uninstall`, `list`, `agents` and `resolve` stay as they are.

## Errors

| Code | Meaning |
| --- | --- |
| `plugin_attribute_unknown` | The class has an attribute no part uses |
| `plugin_part_not_listed` | A decorated function is in no list |
| `plugin_part_wrong_kind` | A list holds another kind of part, such as a hook in `tools` |
| `plugin_not_readable` | A value cannot be read without running the file |
| `plugin_class_missing`, `plugin_class_several` | The file does not hold exactly one `Plugin` class |
| `plugin_id_taken` | Another plugin has this id |
| `plugin_import_failed` | The accepted file raised while it was imported, with the line |
| `plugin_part_missing` | A listed function was not there after the import, or is another kind of part |
| `plugin_names_credential` | The plugin uses a file that looks like a credential, which no package holds |
| `plugin_path_outside` | A path or link leaves the plugin's folder |
| `requirements_failed` | A Python or npm package could not be installed, or an exported package does not say which npm packages it brings |
| `manifest_out_of_date` | A package's manifest differs from its class |
| `capability_not_listed` | The code uses `host.<name>` and `capabilities` does not list it |
| `part_needs_own_module` | A flow, launcher or `@host_call` function shares a module with other parts, or its module imports the plugin's packages |
| `part_needs_installing` | A script listed a part that cannot run in a script |

Each finding has the file, the line and the fix. `plugin check`, the card, the script's traceback and `make_plugin` show the same ones.

## Classes

| Class | Where | Responsibility |
| --- | --- | --- |
| `Plugin` | `clio/plugin.py` | The base class. Checks its attributes when a class is defined and raises `PluginDefinitionError`. `Pack` stays as it is. |
| the modules of `clio/definition/` | `clio` | One per attribute, for `Agent` and `Plugin`: `check`, `content` and `describe`, with new modules for commands, reminders, flows, views, catalogs, roles, settings and access. |
| `Skill.text`, `Reminder`, `Role`, `Setting`, `Tab`, `Viewer` | `clio` | The new values a class can hold |
| `PluginSource` | `clio_agent/plugins/source.py` | A file, a folder or a package, and its digest |
| `PluginClassReader` | `clio_agent/plugins/class_reader.py` | A source to its declaration, without importing it |
| `PluginPackager` | `clio_agent/plugins/packager.py` | A declaration and its files to a package. Used by the store for each snapshot, by export and by a script's record. |
| `PersonalPlugins` | `clio_agent/plugins/personal.py` | The two places: watches them, takes a snapshot of each version and reports findings |
| `NpmLock`, `NpmPackages` | `clio_agent/plugins/npm_lock.py`, `npm_packages.py` | The tree of npm packages that was accepted, and its `node_modules`. |
| `PluginEnvironments` | `clio_agent/plugins/environments.py` | Locks a list of requirements and makes its environment. Unused ones are removed with the other caches. |

A file or folder becomes a package before it is loaded. A package is loaded as it is. Trust, resolution, the card and the worker see no difference between a personal file and a marketplace plugin.

### Released plugins

A package that has parts in `tools/`, `hooks/`, `subagents/`, `flows/`, `peers/`, `commands/`, `prompt/`, `injections/`, `workflows/`, `kernel/`, `host/`, `launchers/` or `a2ui/` keeps loading, as the plugin contract promises. `PluginClassReader` reads those modules the same way: each decorated function or declared object in a folder counts as listed. A part in the wrong folder is `plugin_part_wrong_kind` in `plugin check` and on the card. A module it cannot read is described by the plugin's worker after trust. A package with no `Plugin` class, such as one with only a skill, is complete.

The first-party plugins move to the class in this change: the `tools/`, `hooks/`, `subagents/`, `flows/` and `peers/` modules of the default marketplace and of `plugins/builtin/`. Prompt fragments, skills, catalogs, workflows and kernel code stay as files. `Pack` stays as it is.

### Deleted

| Deleted | Replaced by |
| --- | --- |
| `_static_flows`, `_python_parts` and `_import` in `plugins/loader.py` | `PluginClassReader`, and the import in the worker |
| `_parts` and `_decorator` in `plugins/authored.py` | `PluginClassReader`. `review` returns the card's record. |
| The folder `<store>/local/private-local/`, and the code in `create_local` and `authored` that writes it | `my-plugins/`. The marketplace keeps the name `private-local` in the store, so saved conversations, `requires` and agent variations that name it still resolve. Its plugins move once, as they are: they are packages, so their digests, trust and history hold. |
| `clio.script_plugin.ScriptPlugin` | `PluginPackager` |

These also use the old folder and follow it: `plugins/local_export.py`, `store.py`, `service.py` and `marketplace_updates.py`; `gact/marketplace_submit.py`, `authored_trust.py`, `plugin_authoring.py`, `spawn_tools.py`, `builder/plugin_files.py` and `routes/extensions.py`; and in gact-tui `private-local-library.tsx`, `extension-library.tsx`, `use-extension-library-actions.ts`, `extension-library-entries.ts`, `plugin-explorer.tsx` and `settings-agents.tsx`.

`build-a-plugin.mdx` is rewritten: the first page is one file, used in the next message, and the package appears where the page turns to sharing. `bring-your-own.mdx`, `plugins-and-marketplaces.mdx`, the copies in `guide` and `builder`'s references follow, and the examples in them run in CI.

## Acceptance

Each runs live on a desktop build with a real model unless it says otherwise.

1. **Next message.** With a conversation open, the example above is saved in My plugins. The card appears, the person accepts, and the next message uses `list_runs` and hides an id. Nothing was restarted and no command was typed.
2. **Change.** An edit to the pattern asks and shows the difference. With **Accept future edits too**, the next edit applies at the next message and the turn shows it. **Undo** brings the version before it back.
3. **What the card shows.** With that choice on, each of these still asks, and the version before keeps working until the answer: adding `"deny"` to a hook's `may`, removing `fail_closed`, removing the hook from the list, adding a tool, marking a tool `read_only`, adding a host.
4. **Mistakes.** A misspelled attribute, an unlisted function, a hook in `tools`, a list built in a loop, a syntax error and an exception on import each show their finding with the right line, in the app and in `plugin check`, and leave the conversation working.
5. **Read, never run.** A file that writes to disk and opens a connection when imported does neither before it is accepted, in the app, in `plugin check` and in export.
6. **One class, three places.** The example is run from a script, as a personal file and as an exported package installed from a local marketplace. The three have the same tools, schemas, hook order and prompt text, and answer the same prompt alike.
7. **pi ports.** The nine ports in the hooks plan are each one file with no manifest. The length of each is recorded beside pi's original.
8. **Project file.** A clone of a repository with a plugin file runs nothing until the person accepts it. A `git pull` that changes its code, or only its instructions, shows the difference, and the accepted version keeps running.
9. **Packages.** A file that requires `pymatgen` works after the card is accepted, on Linux, macOS and Windows, and does not change CLIO's own environment. A package with only a source distribution, and one given as a URL, are refused with the reason.
10. **Exported.** The package passes `plugin check` and the marketplace's checks, and Claude Code loads its skills and MCP servers.
11. **By asking.** A person who says "ask me before anything touches the instrument computer" gets a working plugin, with no file, code or term shown outside **Technical details**.
12. **Released plugins.** Every plugin of the marketplace at `4d9003f`, before it is moved, resolves to the same tools, hooks, prompt and subagents as on `b967f953e`. After the move it still does.
13. **Moved.** A home with plugins made by `make_plugin`, by upload and by the interface opens with all of them in My plugins, still trusted, with their history, and a saved conversation that used one continues with it.
14. **Runtimes.** A personal plugin that lists `Runtime.tectonic` starts the download when a conversation with it opens, a build called during the download waits and then succeeds, and a conversation without the plugin downloads nothing. A script run that ends during the download leaves it running, and the next run finds Tectonic ready.
15. **Contained.** An MCP server, a shell command and a file tool that try to write a personal plugin fail, and so do those that try a project plugin, except on Landlock, where the change asks. A `read_only` tool that tries to write a file fails. A class that names a skill folder outside its own is refused before anything is copied. A plugin that names a secret CLIO's process has in its environment does not get it.
