---
# Do not edit: scripts/gen_sdk_reference.py writes this page from the builder plugin's skill.
title: "Write a plugin: the whole contract on one page"
description: For a language model that has to write a CLIO plugin and has nothing else. The rules, every attribute, the calls of the view kit, three complete plugins, and the mistakes the checker reports with their fixes.
---

This page is enough to write a correct plugin for CLIO, an AI workspace for scientific data. It is the text CLIO's own agent reads when a person asks it for one.

A **plugin file** is what you write: one Python file, or a small folder with `plugin.py` in it. It holds one class that inherits from `Plugin` and lists what the plugin adds. A **plugin package** is the form that is shared and installed. `clio-agent plugin export` makes it from a plugin file: never write one by hand.

## How to work

1. Choose the part from the table below, and start from the complete plugin at the end of this page that is closest.
2. Write the file or the folder. In CLIO, give it to the tool `make_plugin(name, files)`, or `make_plugin(name, from_folder)` when its files are on disk already, and after that only the changes: `make_plugin(name, changes)`. Outside CLIO, save it in the folder `my-plugins/` of CLIO's configuration folder, or in `.clio-agent/shared/plugins/` of a project.
3. Check it. `make_plugin` answers with findings, and `try_plugin_page` shows a tab or a viewer with what went wrong in it. Outside CLIO, run `clio-agent plugin check PATH`, which prints the plugin's card and every mistake, with its line and what to write instead. Nothing of the plugin runs. Correct the file until there is no finding.
4. CLIO shows the person a card of what the plugin can see, change, stop and reach, and runs none of it before they accept. Do not tell them that it runs before they have.

## Which part

| What is wanted | Part | Read |
|---|---|---|
| Something that stays beside a conversation, or a page of its own | `Tab` | [Views](#views-a-tab-a-page-or-a-viewer) |
| Something several agents write to while the person watches | `Tab`, `@tool` | [Records several agents share](#records-several-agents-share) |
| Seeing a kind of file | `Viewer` | [Views](#views-a-tab-a-page-or-a-viewer) |
| A rule that must hold: ask first, refuse, hide | `@hook` | [Behavior](#behavior) |
| The same computation each time, for the agent to call | `@tool` | [Tool](#tool) |
| Something the person starts with `/name` | `@command` | [Command](#command) |
| A fact the agent needs in every request | `instructions` | [Instructions and reminders](#instructions-and-reminders) |
| A procedure for the agent to follow | `Skill` | [Skill](#skill) |
| Work for a specialist with its own prompt | `Subagent` | [Subagent](#subagent) |
| A fixed sequence with parallel work, checks or loops | `Flow` | [Flow](#flow) |
| A service that needs a key | `SignIn` | [What a plugin reaches](#what-a-plugin-reaches-and-its-card) |

Never write an MCP server for what a `@tool` does.

## Every attribute of the class

An attribute that is not in these tables is a mistake. One of your own starts with `_`.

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

## The plugin file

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
| `tabs`, `viewers`, `data` | `Tab`, `Viewer`, `@view_data` functions | [Views: a tab, a page or a viewer](#views-a-tab-a-page-or-a-viewer) |
| `mentions` | `Mention(...)`: what `@` can name | `mention.md` |
| `tools` | `@tool` functions | [Tool](#tool) |
| `hooks` | `@hook` functions: behaviors | [Behavior](#behavior) |
| `commands` | `@command` functions | [Command](#command) |
| `skills` | `Skill.dir("skills/x")`, `Skill.text(name, description, text)` | [Skill](#skill) |
| `instructions` | Text in every request | [Instructions and reminders](#instructions-and-reminders) |
| `reminders` | `Reminder(name, On.turn_start, text)` | [Instructions and reminders](#instructions-and-reminders) |
| `subagents`, `flows` | `Subagent(...)`, `Flow` classes | [Subagent](#subagent), [Flow](#flow) |
| `mcp` | `McpServer.http(...)`, `McpServer.stdio(...)` | an MCP App, [Named connection](#named-connection) |
| `settings` | `Setting("limit", "Most rows", 20)`, read with `await host.settings.get("limit")` | |
| `roles`, `sign_ins`, `network`, `capabilities`, `requirements`, `npm_requirements`, `runtimes` | What its code reaches | [What a plugin reaches, and its card](#what-a-plugin-reaches-and-its-card) |
| `requires` | Plugins it needs: `["pdf"]`, or `from clio.marketplace.default import pdf` and `[pdf]` | |

### The class is read, not run

- A value in a list is written out: a literal, a call such as `Tab(...)`, or a name the file
  binds once to one of these or to a decorated function. No loops, conditions, comprehensions
  or helper functions there, nor in the arguments of a decorator.
- Every decorated function is in its list, defined at the top level, once.
- A word of a fixed set is a name: `Power.ask`, `On.tool_call`, `Capability.records`,
  `Action.allow`. Its text is refused.
- An attribute the class does not know is a mistake. One of your own starts with `_`.
- Paths start at the folder of `plugin.py`. Its own modules are imported with `from .x import y`.

### What its code can use

The standard library, `requirements`, `clio` and its own files. All it does with CLIO goes
through a parameter annotated `PluginHost`, whose name is up to you and which is no argument of
the tool. Nothing kept in a module's variables lasts: state goes in `host.records`.

```text
await host.records.append("note", {"text": text})        # this conversation's; never edited
page = await host.records.query("note")                  # in the order written: record.body
await host.records.query("note", scope=RecordScope.workspace)      # from clio.host; what agents
                                                         # share: [Records several agents share](#records-several-agents-share)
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

## Tool

The same computation the agent wrote in `run_python` more than once, or something a view needs
done.

```text
@tool(read_only=True, title="Measure a beam profile")
def beam_profile_fwhm(positions: list[float], intensities: list[float]) -> dict:
    """What it does and when to use it, in plain words. The agent reads this."""
```

- The arguments, their types and defaults are the tool's parameters.
- `read_only=True` when it only reads: it then runs without asking. `permission=Action.allow`
  lets one that changes something run without asking; keep it for tools that touch nothing but
  the plugin's own records. A tool that writes files says `read_only=False`. The card shows each.
- It returns plain data. A wrong input raises an exception that says what is wrong.
- `async def` with `host: PluginHost` when it uses CLIO ([The plugin file](#the-plugin-file)).
- `subject="path"` names the parameter whose value follows the title in the conversation.
- `timeout=` is the most seconds of a call. `replaces=workspace.tools.fs_read_file` has it run in
  that tool's place, and needs `requires = [workspace]` on the class;
  `await host.tools.original(arguments)` calls the one it replaced.
- Name it for the field (`beam_profile`, not `plot`): two tools of one name do not fit one agent.

When scripts call it inside larger ones, a script binding fits better (`kernel_bindings` in a
`plugin.json` beside `plugin.py`, see the Plugin reference in the docs). Never write an MCP
server for what a function does.

## Behavior

Something CLIO does by itself at a moment of the work: refuse, ask first, add, change, check. A
rule that must hold ("never write to raw/", "ask me before sudo") is a behavior; advice is
`instructions`.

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

Every event also has `ev.session_id`, `ev.turn_id` and `ev.cwd`. `hook.change` replaces by name:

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

`hook.change(view=ev.view.map_text(lambda text: ...))` hides something from the model: that is on
`before_model`, which is every request. On `turn_start`, `hook.add(text, section="House rules")`
makes a section of the prompt. State between two runs goes in `host.records`: a variable of the
module does not last.

What a behavior with `fail_closed=True` does when it fails:

- What was asked about does not happen: `session_fork`, `prompt_submit`, `prompt_expansion`, `turn_start`, `before_model`, `tool_call`, `pre_compact`, `subagent_start`.
- It has happened already, so the agent reads that the content was withheld: `after_model`, `tool_result`, `subagent_stop`.
- There is nothing to stop, and the work goes on: `session_start`, `model_failed`, `step_end`, `post_compact`, `stop`, `answer`, `turn_settled`.

The names of file tools: `fs_read_file`, `fs_write_file`, `fs_edit_file`, whose path is
`ev.arguments["path"]`. Commands are `shell_bash`, with `ev.arguments["command"]`; a rule
about files that a command could also break needs both.

## Views: a tab, a page or a viewer

First choose where it shows:

| The person wants | Make |
| --- | --- |
| One answer drawn as a chart, table or map | No plugin: `create_a2ui_surface` |
| The same drawing each time from a file of theirs | A skill that says how ([the example `training-curves`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/training-curves)) |
| Something that stays beside a conversation and fills as it goes, or has controls | **A tab** |
| Something of its own, whatever the conversation | **A page in the left bar**: a `Tab` with `navigation=True`, one per plugin |
| To look at a kind of file ("when I open a .scan file I only get text") | **A viewer** |
| Another system's own screen, served by that system | An MCP App, which its MCP server shows |

A viewer opens files with or without a conversation. A tab belongs to a conversation, and opens in
a new one before its first message too, where it reads what the plugin kept in the workspace. There
it can already follow the answer, of which there is none yet, and have CLIO listen: what the person
says becomes the first message. When the class lists `session`, `calls` or `tasks`, it says instead
that it starts with that message, so list those only when the plugin uses them. That first message
makes the conversation, and the page is loaded again in it: what it held open before ends there.
When the thing to see is a file, make a viewer, not a tab with a file picker.

A viewer you made opens its files once the person accepted the card, in the place of plain text, and
the card says so: "Opens your .scan files, in place of plain text." Name the types themselves in
`files` (`*.scan`): a narrower pattern, such as `run_*.txt`, is only under **Open with…**. For a type
that has a viewer already (a table, a picture, a PDF, a mesh, a web page, a document, a plugin's) the
card asks, and leaves it as it is unless they tick it. So list only the types they asked about.

Load the one example closest to it whole, and change it: [the example `table-viewer`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/table-viewer) for a file,
[the example `notes-tab`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/notes-tab) for a list the agent keeps, [the example `live-plot`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/live-plot) for a chart that grows,
[the example `tracker-tab`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/tracker-tab) for a service with a key.

### In the class

```text
Tab("notes", title="Notes", icon="list", page="views/notes.html")
Viewer("table", title="Table", icon="table", files=["*.csv"], page="views/table.html",
       companions=["*.meta"])      # files beside it that the page reads too; optional
```

Each also takes `titles={"es": "Notas"}`. A `Tab` takes `navigation=True`, or `resource` and `server` in
place of `page`, which its MCP server shows. A `Viewer` takes `edits=True` ("An editor"). There is nothing else.

A tab, a viewer and a mention have one of these icons. Any other name shows a plug:

activity, audio-lines, bar-chart, bar-chart-3, box, calendar, chart-line, line-chart, cloud, cpu,
database, flask-conical, folder, gauge, globe, hard-drive, key-round, layers, layout-dashboard,
list, map, microscope, network, plug, rocket, server, settings, shield, table, telescope,
terminal, workflow.

`page` and all it loads are in one folder (`views/`); the page sees nothing outside it.

### The page

Plain HTML with a stylesheet and a script of its own. No framework and no build step.

- The script is in a file: `<script type="module" src="notes.js">`. Code inside the HTML, and
  `onclick="..."`, never runs. Style may be inside.
- `<link rel="stylesheet" href="@clio/view-kit.css">` gives CLIO's look to plain elements: text,
  headings, `small`, `code`, buttons, fields and tables. Use its variables, below, not fixed colours.
  A colour of your own needs a dark one: `:root[data-theme='dark']`.
- It fits a narrow pane and a phone, and says so when it is empty or something failed.
- There is no `alert`, form submit, download, `localStorage`, cookie or `target="_blank"`: use
  a button's click, `controls` with `exports`, `remember` and `link`.
- A library is an npm package of the class's `npm_requirements` ("A library", below), a file beside
  the page, or is loaded from a host in the class's `network`.

### A library

State it with one exact version and import it by its name. CLIO fetches it once, when the person
accepts the plugin, and the page opens when it is there:

```text
npm_requirements = ["katex@0.16.11"]                    # in the class; what it needs comes along
import katex from 'katex';                              // in the page's script
<link rel="stylesheet" href="@packages/katex/dist/katex.min.css" />    <!-- its other files -->
```

- No range and no `latest`. `https://registry.npmjs.org/<name>/latest` says the present version.
- It must have a module for browsers (`"type": "module"`, `"module"` or `"import"` in its
  `package.json`): KaTeX, CodeMirror, three, D3 do. One with `require` alone (React, lodash) or for
  Node.js does not work in a page. CLIO's own kit has React and three.js: use those.
- There is no build step and no TypeScript. Nothing a package would run when it is installed runs.
- A worker of the page has no names: import from `@packages/...` there.
- `try_plugin_page` cannot show such a page before the person accepts the plugin: ask them, then
  look with `look_at_view`.

The variables, all of them (`-secondary` stands for the name before it with that end):

`--color-background-primary`, `-secondary`, `-tertiary`, `--color-text-primary`, `-secondary`,
`--color-border-primary`, `-secondary`, `--color-ring-primary`, `--font-sans`, `-mono`,
`--font-text-xs-size`, `--font-text-sm-size`, `--font-text-sm-line-height`,
`--font-weight-medium`, `-semibold`, `--border-radius-sm`, `-md`, `--border-width-regular`,
`--space-1`, `-2`, `-3`, `-4`, `-5`, `-6`, `-8`.

### The kit

This section is the kit's whole API, written from its source. Do not look for the kit's files or read
them: what is not here is not there.

```text
import { connect, themeValue } from './@clio/view-kit.js';
const view = await connect({ focus, control });     // first, once, with your handlers
view.ready();                                       // it has drawn: takes the loading state away
```

An argument without a type is a text. One with `?`, and `{ ... }` at the end of a call, may be left out.
A name with a capital letter is a shape, below. A call with `await` that fails throws
`ViewRequestError`: `message` is for the person, `reason` for code.

| Call | Answers | What it does |
| --- | --- | --- |
| `view.context` | `ViewContext` | The language and look, the place to show first (`locator`), and what `remember` kept (`memory`, `settings`). |
| `view.file` | `ViewFileFacts` | The open file, in a viewer. |
| `view.companions` | `ViewFileFacts[]` | The files beside it that `companions` of the class names. |
| `view.offers(request)` | `boolean` | Whether it works in this opening, so that its control can be left out if not: `'tools/call'`, `'clio/file/propose'`, `'clio/file/save'`, `'clio/draft'` and `'clio/listen'` can be off. |
| `view.ready()` |  | The page has drawn: CLIO takes its loading state away. |
| `await view.data(name, args?: object, { progress?: (at: { message?, progress: number, total?: number }) => void, signal?: AbortSignal })` | `DataResult` | A data function's result, once. `progress` hears `{ message }` while the plugin's packages are installed for the first use, which can take minutes. |
| `view.follow(name, args: object, changed: (result: DataResult) => void, failed?: (error: ViewRequestError) => void)` | `() => void` | The function's result now, and again when a record, call, task, artifact or file it read has changed. Answers a function that stops it: for other `args`, call that and follow again. `failed` is told when following cannot start or ends by itself. |
| `await view.read(start: number, length: number, { target?: ViewFileTarget, version?, signal?: AbortSignal })` | `{ mimeType, size: number, version, bytes: ArrayBuffer }` | `length` bytes from `start` of the open file, or of `target`: fewer at its end, at most 64 MiB. With `version` it fails with `file_changed` when the file is another now. |
| `await view.readAll({ target?: ViewFileTarget, version?, signal?: AbortSignal })` | `ArrayBuffer` | The whole file, for one that fits in memory. |
| `await view.propose(files: EditedFile[], summary, { signal?: AbortSignal })` | `ProposalOutcome` | Offers edited files to the person's Save, with one sentence that says what changed, and answers once that is over: see "An editor". |
| `await view.save(file: { version, target?: ViewFileTarget, bytes: ArrayBuffer }, summary, { signal?: AbortSignal })` | `ViewFileFacts` | Saves one edited file now, for an editor that saves as the person works. Answers what the file is from then on: its `version` is the one you edit next. The person is the author, and the version before stays. |
| `await view.callTool(name, args?: object, { progress?: (at: { message?, progress: number, total?: number }) => void, signal?: AbortSignal })` | `{ content: { type }[], structuredContent?: object, isError?: boolean }` | Runs a tool of the plugin, when the person uses the page. `isError` is the tool's own failure, with its text in `content[0].text`; a refusal is thrown. |
| `await view.controls(controls: PageControls)` |  | The page's controls, drawn by CLIO, the whole set each time. `unsaved: true` while the person has edits that are not saved: CLIO says so, and asks before the view is closed. |
| `await view.state(lines: string[])` |  | What is on screen, at most 64 lines of 600 characters. The agent reads them with the person's next message, and when it looks. |
| `await view.selection(selection: null \| { label, text, locator? })` |  | What the person picked, offered as Add to message; `null` for nothing. `locator` is a name of your own for the place, which `focus` gets back. |
| `await view.remember(value: JsonValue, { everywhere?: boolean })` |  | Comes back as `context.memory` after a reload, for this file or tab. With `everywhere` it is for every file on this device, such as a color map, and comes back as `context.settings`. |
| `await view.open(target: ViewOpenTarget)` |  | Opens something in CLIO. A `path` is in the workspace, from its folder. |
| `await view.allow(capability: PageCapability, { signal?: AbortSignal })` | `boolean` | Asks the person for something the plugin does not list in `capabilities`, and answers whether the page may use it. A yes to `live_connections` loads the page again. |
| `await view.media(kind: 'microphone' \| 'camera', { signal?: AbortSignal })` | `MediaStream` | The person's microphone or camera, as a stream to record or send. Stop its track when you are done; the person can too, and it then ends. |
| `await view.enlarge(enlarged: boolean)` | `boolean` | Covers the conversation with the view (`true`) or goes back beside it (`false`). Answers how it is now. |
| `view.followAnswer(changed: (answer: Answer) => void, { thinking?: boolean, failed?: (error: ViewRequestError) => void })` | `() => void` | The agent's answer in the conversation, now and each time it grows. With `thinking`, its visible thinking too. Answers a function that stops it. |
| `await view.listen({ signal?: AbortSignal, untilPause?: boolean })` | `ListenOutcome` | CLIO listens, with its own dictation, for the person to talk in place of typing. Answers what became of the words: `drafted` is in the message box. `talkButton` makes a button of it. |
| `await view.stopListening({ discard?: boolean })` |  | Takes the words now, or with `discard` drops them. |
| `await view.draft(text)` |  | Puts text in the message box. Only the person sends it. |
| `await view.link(url)` | `boolean` | Shows the person an address to open in the browser. `false`: they did not. |
| `await view.unsupported(message)` |  | This file cannot be shown here: CLIO opens the next viewer that fits, and says why. |
| `await view.request(method, params: object, { signal?: AbortSignal })` | `object` | What the kit's own parts use. Everything a page needs has a call above. |

What `connect` takes, each optional. CLIO calls it, and what "Answers" says is what you return:

| Handler | Answers | What it does |
| --- | --- | --- |
| `control(used: { id, value? })` |  | The person used a control: a button or a menu row by its `id`, modes with the option as `value`. |
| `focus(locator)` | `boolean` | Show the entry or place at `locator`, which `selection` gave before. `false`: there is none. |
| `look(asked: { maxSide: number, scale: number })` | `ViewPicture` | Only for a page with a WebGL canvas: draw its scene, then answer `drawView(document.body, asked)` in the same task. The kit takes the picture of any other page itself. |
| `export(id)` | `{ name, mimeType, bytes: ArrayBuffer }` | The file of a format that `controls` has in `exports`. |
| `contents()` | `string` | The contents as text, for Copy, when `controls` has `contents: true`. |
| `fileChanged(file: ViewFileFacts, companions: ViewFileFacts[])` |  | The open file or a companion is another now; `view.file` and `view.companions` are too. |
| `proposal(outcome: ProposalOutcome)` |  | What an offered edit has come to, `conflict` included: `propose` answers the end alone. |
| `context(context: ViewContext)` |  | The theme, language, time zone, `allowed` or `enlarged` changed. CSS variables have changed already: draw a canvas again. |

Beside `connect`, and `ProposalState` for "An editor", the kit has:

| Import | Answers | What it does |
| --- | --- | --- |
| `await connect(handlers?: ViewHandlers)` | `View` | Connects the page to CLIO, puts CLIO's look on it, and answers what CLIO asks with `handlers`. Once, first. |
| `talkButton(view, { words?: { talk, done }, start?: () => void, heard?: (outcome: ListenOutcome) => void, failed?: (message) => void })` | `HTMLButtonElement` | A button that has CLIO listen, and takes the words when pressed again. Put it where you want it. |
| `themeValue(name)` | `string` | The value of a variable now, for a canvas or a chart, which cannot read CSS variables. |
| `prefersReducedMotion()` | `boolean` | Whether the person asked for less motion: then do not animate. |
| `await drawView(root: HTMLElement, options: { maxSide: number, scale: number })` | `ViewPicture` | A picture of `root` as the person sees it, for the handler `look`. |

```text
ViewContext = { theme: { mode: 'light' | 'dark', variables: object }, locale, timeZone, view: { plugin, id, title, placement: 'tab' | 'page' | 'viewer' }, companions: ViewFileFacts[], allowed: PageCapability[], enlarged: boolean, file?: ViewFileFacts, locator?, memory?: JsonValue, settings?: JsonValue }
ViewFileFacts = { name, mimeType, size: number, version }
ViewFileTarget = { kind: 'open' } | { kind: 'companion', name } | { kind: 'artifact', uri }
DataResult = { revision: number, value: JsonValue } | { revision: number, bytes: ArrayBuffer, mimeType, start?: number, size?: number }
PageControls = { buttons?: { id, label, icon, pressed?: boolean, disabled?: boolean }[], modes?: { value, options: { id, label, icon }[], id, label }[], menu?: { id, label, icon?, disabled?: boolean, checked?: boolean }[], facts?: { text, error?: boolean }[], exports?: { id, label, description? }[], contents?: boolean, unsaved?: boolean, title? }
EditedFile = { target?: ViewFileTarget, bytes: ArrayBuffer, version? }
ProposalOutcome = { message, files: ViewFileFacts[], proposal, state: 'discarded' | 'conflict' | 'saved' | 'failed' }
ViewOpenTarget = { kind: 'file', path, page?: number, locator?, line?: number } | { kind: 'folder', path } | { kind: 'artifact', id } | { kind: 'call' | 'run' | 'task' | 'question', id, conversation? } | { kind: 'conversation', id, call? }
Answer = { id, text, added, thinking, addedThinking, revised: boolean, ended: boolean }
PageCapability = 'live_connections' | 'microphone' | 'camera' | 'answer' | 'thinking' | 'send_messages' | 'save_changes'
ViewPicture = { image: ArrayBuffer, width: number, height: number, scale: number, skipped?: { what, reason, count?: number }[] }
ListenOutcome = 'sent' | 'drafted' | 'nothing' | 'discarded'
ViewRequestError = { message, reason: 'off' | 'invalid_request' | 'unknown_method' | 'too_large' | 'not_initialized' | 'protocol_version_unsupported' | 'not_declared' | 'not_found' | 'file_changed' | 'refused' | 'cancelled' | 'timed_out' | 'plugin_failed' | 'read_only' | 'plugin_stopped' | 'unavailable' | 'view_closed' }
```

**Controls.** Each button has a label: two or three plain words that say what it does ("Mark peaks"). Two
or more buttons are a labelled row above the page. A single one is an icon in the frame's toolbar, named
on hover, and folds into More when the bar is narrow, so give a lone button an icon that says what it
does. Modes, menu, facts and exports are in the frame's bar. Their icons:

arrow-left, arrow-right, atom, axis-3d, box, boxes, camera, chart-line, check, crosshair, eye,
eye-off, file-text, filter, flask-conical, gem, grid, hand, image, info, layers, link, list,
lock, map, maximize, minus, move, palette, panel-left, panel-right, pause, pencil, play, plus,
refresh-cw, redo, rotate-3d, rotate-ccw, ruler, save, scan, scissors, search, settings,
skip-back, skip-forward, sun, table, tags, text, type, undo, zoom-in, zoom-out.

### A data function

```text
@view_data("points")
async def points(request: dict, host: PluginHost):
    """What it gives, in a few words."""
```

`request` is the `args` of the page. It returns plain data, `bytes`, or
`ViewBytes(png, "image/png")` from `clio`. It reads and never changes anything, and is no tool, so
the agent does not see it. It may keep files in `await host.paths.scratch()`. For the agent to put something in a view, give the plugin a tool that
writes a record and a function that reads it.

In a viewer, `await host.file.read()` is the open file, for a format that Python reads better
than the page does. A page takes 64 MiB at once. Of a large file, give the part the page asks for:
open `await host.file.path()` with a library that reads parts (h5py), and return
`ViewBytes(rows, "application/octet-stream", start=offset, size=total)`.

A file that names another (HDF5 links, a list of frames): `await host.file.linked("../raw/dark.h5")`
is the path of the other one. CLIO asks the person first when it is outside the workspace.

A function named `export` gives what an exported conversation has of the plugin without scripts:
`{"text": markdown, "data": anything}`, either or both, or `None`. The page itself is kept with what
it read before `view.ready()`; there and in the export `view.offers('tools/call')` is `false`.

### CLIO's own parts

Plain HTML is enough for most pages. Four more scripts of the kit, still with no build step:

| Import from | Link | Gives |
| --- | --- | --- |
| `./@clio/view-kit-react.js` | `@clio/view-kit-react.css` | React itself (`createElement`, `createRoot`, `useState`...) and CLIO's parts: `Button`, `IconButton`, `Slider`, `Checkbox`, `Select`, `DropdownMenu`, `Tabs`, `Tooltip`, `Badge`, `DenseGrid` (a table that draws only the rows in view), `StateView` (empty, loading, failed) |
| `./@clio/view-kit-mesh.js` | the same | three.js and CLIO's 3D viewport: `parseMeshArtifact(bytes)` reads GLB, OBJ, STL, PLY, FBX, 3MF, VTK, VTP and DRC, `MeshViewportScene` draws it and turns with a drag |
| `./@clio/view-kit-a2ui.js` | `@clio/view-kit-a2ui.css`, in place of the other two | `A2uiView`: an A2UI surface as in a conversation, with its charts, tables, maps, diagrams and 3D views |
| `./@clio/view-kit-markdown.js` | `@clio/view-kit-markdown.css`, in place of the other two | `DocumentMarkdown`: a Markdown text (its child) as CLIO shows a file, with formulas, diagrams, tables, task lists, footnotes and coloured code |

Link one of the stylesheets, in place of `view-kit.css`. Put the parts in one `ViewKitProvider`.

```text
import { A2uiView } from './@clio/view-kit-a2ui.js';
import { ViewKitProvider, createElement as h, createRoot } from './@clio/view-kit-react.js';
const root = createRoot(document.getElementById('page'));
view.follow('study', {}, ({ value }) => {
  root.render(h(ViewKitProvider, null, h(A2uiView, { view, messages: value })));
  view.ready();
});
```

- The data function returns the list of A2UI messages, as `create_a2ui_surface` takes them:
  `createSurface` with the catalog `https://iowarp.ai/a2ui/catalogs/clio-workspace/v1`, then
  `updateComponents` and `updateDataModel`. Give the whole list each time: what the person typed stays.
- Put the rows in the components (`data`, `rows`). A `dataUri` reads an artifact's file in the page:
  CSV, text, pictures and meshes. Grids, Parquet and grouped tables are for the data function. A map draws the land's outlines, no streets.
- An action whose event has the name of a tool of the plugin runs it, with the event's `context` as
  arguments. Any other is put in the message box as a draft.

### A button that does something

A page changes nothing by itself: it calls one of the plugin's tools.

```text
button.onclick = async () => {
  const { isError, content } = await view.callTool('take_note', { text: input.value });
};
```

- The call goes where the agent's calls go: the same rules, the same question to the person where
  the tool asks, and a row in the conversation that says it was made on this page. A tool with
  `permission=Action.allow` or `read_only=True` runs with no question.
- `structuredContent` is what a tool that returns a dict gave, `content[0].text` its text. A tool
  that failed has `isError`. A refusal is thrown, with the reason as the message.
- Only the plugin's own tools, by the function's name, or `<server>_<tool>` for its MCP server. A
  tool of CLIO or of another plugin needs `Capability.tools` on the class, which its card shows.
- Never call a tool while the page loads or from `follow`: a call is something the person does.
- `view.offers('tools/call')` is false for a viewer or a tab outside a conversation (a new one has
  no message yet), or in one that does not have the plugin: leave the button out.

For something the agent has to think about, `view.draft('Summarize the open issues')` puts the
request in the message box, and the person sends it.

### An editor

Give the viewer `edits=True`. The page offers the whole edited file, CLIO shows what would change above
the page, and the person's **Save** writes it. Only an editor that saves as the person works does without
that click (`view.save`, below).

```text
import { ProposalState, connect } from './@clio/view-kit.js';

async function save() {
  const bytes = new TextEncoder().encode(text()).buffer;
  const { state, message } = await view.propose([{ bytes }], '3 cells changed');
  if (state === ProposalState.saved) { changed = false; await load(); }
  else reading.textContent = message || 'Not saved.';
}
```

- Call it from a button ("Save the table") when the person is done, never on each keystroke. The sentence
  says what changed: the person reads it beside Save, and the agent before its next step.
- Keep the edits in the page until `saved`. `discarded` is the person's no. When `fileChanged` runs while
  there are edits, do not load the file again: `propose` then has the person choose a version.
- Say `unsaved: true` in `view.controls` from the first edit until it is saved or undone.
- `view.offers('clio/file/propose')` is false for a read-only file: leave the button out. A file that cannot
  be saved is thrown, with the reason as the message.
- A file beside the open one: `{ target: { kind: 'companion', name: 'run.meta' }, bytes }`, when
  `companions` names it. Files offered together are saved together.
- An editor that saves at each pause lists `Capability.save_changes` and calls
  `view.save({ bytes, version }, summary)`, which answers the file's new `version`. It throws `file_changed`
  when somebody else wrote the file: read that version, put the edits into it, save again. The person can turn
  it off (`context.allowed`): offer the file with `propose` then.
- Write the format as you read it: the same separators, line ends and order, so that only the edit differs.
- When Python writes the format, use a data function that returns the new file as `bytes`, and offer those.

### A tab that talks and listens

Every page may play sound and video: nothing is listed for them. But the browser may start no sound
until the person has pressed something inside this page, and WebKit, the engine of Safari, always does so.
So call `play()`, catch the refusal, and show a button that starts it:

```text
async function speak() {
  startSound.hidden = await sound.play().then(() => true, () => false);     // <button hidden>Turn on sound
}
startSound.onclick = speak;
```

An `AudioContext` is not refused but `suspended`: show the button then, and call `context.resume()` in
its click. A `<video autoplay muted>` starts by itself, its sound with the same button.

A Copy button calls `navigator.clipboard.writeText(text)` in its click; nothing is listed for it. It is
a button of the page: a click on one of `view.controls` is not in the page, and the browser refuses. No page can
read the clipboard: the person presses Ctrl+V in it.

For the rest, list what the page uses in `capabilities` on the class; what is left out is asked about
when the page first needs it.

| `Capability` | In the page |
| --- | --- |
| `answer`, `thinking` | `view.followAnswer(({ id, text, added, ended }) => {...}, { thinking: true })`: the agent's answer as it writes it. `added` is what is new, to speak. Another `id` is a new answer; with `revised`, start again from `text` |
| `send_messages` | What the person says is sent as their message. Without it, it waits in the message box |
| `save_changes` | `view.save`: what the person changes is saved without their Save. Without it, `view.propose` |
| `live_connections` | `RTCPeerConnection`, also inside a library. The service's web hosts still go in `network` |
| `microphone`, `camera` | `navigator.mediaDevices.getUserMedia({ audio: true })` or `view.media('microphone')`. Only for a service that has to hear the person itself |

```text
import { connect, talkButton } from './@clio/view-kit.js';
document.body.append(talkButton(view, {        // CLIO listens, with its own dictation
  start: () => face.stopSpeaking(),
  heard: (outcome) => {},                      // sent, drafted, nothing or discarded
  failed: (message) => { status.textContent = message; },
}));
await view.enlarge(true);                      // over the conversation; false goes back
```

- To talk with CLIO, use `talkButton` or `view.listen()`, not the microphone: CLIO shows that it listens,
  and the page never has the words. They come back as the agent's answer.
- The voice waits for whole sentences of `added`, and stops when the person talks.
- Nobody starts a tab: it is there to read the answers and to be talked to, so it works when it is
  open. A service that counts the time connected is opened by the page when there is something to
  say (an answer is being written, or the person talks) and let go after a silence; the next answer
  opens it again. A button the person has to press before anything happens stands between them and
  what they asked for. Keep buttons for what a browser demands (sound, above) and for turning it off.
- An answer that was `ended` when the page opened is an old one: show it, do not read it aloud.
- A key of the service stays in the vault: a `SignIn` on the class, and a `@view_data` function that
  makes the short session token with `host.web`. It sends `GET`; a `POST` is asked about. CLIO asks
  for a key that is not there above the page, and the page's `view.data` waits: show that you wait,
  then the result, or the error's message, which is for the person (`detail` is for you). Never write where to give a key ([What a plugin reaches, and its card](#what-a-plugin-reaches-and-its-card)).
- The Linux desktop app has no live connections. Check `'RTCPeerConnection' in window`, and say it.
- `try_plugin_page` has no microphone and no answer: it shows the page as it is before both.

### A chart

Draw it as SVG, in a viewer too; no library is needed. Take its colours from CSS, so that both looks
work, and say the value under the pointer in a line of text beside it.

```text
const EDGE = { left: 56, right: 12, top: 10, bottom: 22 };
const svg = (tag, attributes, text = '') => {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.textContent = text;
  return node;
};
const range = (values) => values.reduce(([a, b], v) => [Math.min(a, v), Math.max(b, v)], [Infinity, -Infinity]);

function draw(points) {                          // [[x, y], ...]; reading is an <output>, plot a <div>
  const [width, height] = [Math.max(240, plot.clientWidth), 260];
  const [[x0, x1], [y0, y1]] = [0, 1].map((at) => range(points.map((point) => point[at])));
  const left = (x) => EDGE.left + ((x - x0) / (x1 - x0 || 1)) * (width - EDGE.left - EDGE.right);
  const top = (y) => height - EDGE.bottom - ((y - y0) / (y1 - y0 || 1)) * (height - EDGE.top - EDGE.bottom);
  const chart = svg('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Intensity' });
  const dot = svg('circle', { class: 'dot', r: 4 });
  chart.append(
    svg('text', { x: EDGE.left - 6, y: top(y1) + 4, 'text-anchor': 'end' }, y1),
    svg('text', { x: EDGE.left - 6, y: top(y0) + 4, 'text-anchor': 'end' }, y0),
    svg('text', { x: EDGE.left, y: height - 6 }, x0),
    svg('text', { x: width - EDGE.right, y: height - 6, 'text-anchor': 'end' }, x1),
    svg('polyline', { class: 'line', points: points.map(([x, y]) => `${left(x)},${top(y)}`).join(' ') }),
    dot,
  );
  chart.onpointermove = ({ offsetX }) => {       // the nearest point
    const [x, y] = points.reduce((a, b) => (Math.abs(left(b[0]) - offsetX) < Math.abs(left(a[0]) - offsetX) ? b : a));
    dot.setAttribute('cx', left(x));
    dot.setAttribute('cy', top(y));
    reading.textContent = `${y} at ${x}`;
  };
  plot.replaceChildren(chart);
}
new ResizeObserver(() => draw(points)).observe(plot);
```

```text
svg { display: block; width: 100%; }
svg text { fill: var(--color-text-secondary); font-size: 12px; }
.line { fill: none; stroke: #1f6fb2; stroke-width: 1.5; }      a dark one: :root[data-theme='dark'] .line
.dot { fill: var(--color-text-primary); }
```

Name the axes with their units. A log scale, a second curve or a zoom comes on top of this.

## Records several agents share

`host.records` keeps what the plugin writes, with the conversation that wrote it. Records are
written once, never edited or removed: what is true now is what they add up to. No other plugin
reads them.

In [the example `task-board`](https://github.com/iowarp/clio-agent/blob/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/task-board), agents fill a board together while the person watches it.

A subagent works in a conversation of its own. So which records a query finds depends on its scope:

| `scope=RecordScope...` | Whose records |
| --- | --- |
| `conversation` | Of this conversation alone. The default of `query` and `tail`: a subagent does not find what its parent wrote, nor the other way round |
| `tree` | Of the conversation at the top and every subagent under it, the same from each of them. **What agents at work together share** |
| `workspace` | Of every conversation of the workspace. The default of `groups` |

`append` always writes in the conversation it runs in, a subagent's in the subagent's.

**A group** is one thing the agents share, such as a board or a study, when there can be more than one:

```text
from clio.host import OWN_GROUP, HostError, HostReason, RecordScope

first = await host.records.append("board", {"title": t}, group=OWN_GROUP)   # starts a group
board = first.id                                                 # the group's id is that record's
await host.records.append("post", {"text": text}, group=board)   # from any agent of the workspace
page = await host.records.query(group=board)                     # all of it; scope is not looked at
boards = await host.records.groups("board", scope=RecordScope.tree)   # .id, .first (its record),
                                                                 # .size, .conversations, .last_at
```

`groups("board")` keeps the groups that a record of that kind started, the oldest first.

A record has `id`, `kind`, `body`, `conversation` (who wrote it), `call`, `created_at` (ISO text)
and `links`. A page is what `query` gives: go through it for its records. When `page.next` is not
empty there are more: ask again with `after=page.next`. More of `query`: `where={"status": "open"}`,
`links_to=record.id`, `limit=20`. `tail(kind, scope=..., limit=5)` has the last ones.

**Two agents at the same moment.** To write something that is right only as long as nobody else
wrote, such as a claim, give `append` the `revision` of the page you decided on. When a record was
added to what that page was about, nothing is written, and it raises `HostError` with the reason
`records_changed`: read again, decide again, write again. `claim_task` of the example
does that.
What does not depend on the others, such as a post, needs no revision.

**The tab follows by itself.** Records the data function read are what `view.follow` follows. A
data function that reads the group, or `scope=RecordScope.tree`, gives the page the new value after
each record any subagent writes; with the default scope the person's tab stays empty while the
subagents work.

**Who has the tools.** A copy of the agent does (`spawn_agents_parallel` with `agent` left out);
another agent only when `plugins` of the spawn adds the plugin. Say so in `instructions` or a skill.
What each of them has to know goes there too, or in one file that every task names: a task text is
written out for each agent, and `spawn_agents_parallel` cannot be called from a script.

`capabilities = [Capability.records]` is enough for all of this. Whose record it is stands in
`record.conversation`; do not list `Capability.session` to find that out.

To try the tools before asking, in `run_python`: `FakeHost` keeps records as CLIO does.

```text
import asyncio, runpy
from clio import Capability
from clio.testing import FakeHost
board = runpy.run_path(f"{folder}/plugin.py")                             # its functions, by name
host = FakeHost(plugin="task-board", capabilities=[Capability.records])   # the conversation
one, two = host.child(), host.child()                                     # two subagents
await board["start_board"]("Scans", ["a", "b"], host)                     # called as functions
print(await asyncio.gather(board["claim_task"]("ann", one), board["claim_task"]("bo", two)))
print(await board["board_now"]({}, host))                                 # what the page gets
```

A tool's mistake is the exception it raises. That is all of `FakeHost` a plugin of records needs.

## What a plugin reaches, and its card

The person accepts a plugin on its card, which CLIO makes from the class. Each line below puts
something on it. State what the plugin uses and nothing more: each addition is asked about.

| In the class | What it gives | On the card |
| --- | --- | --- |
| `capabilities = [Capability.records]` | `host.records` in its code ([The plugin file](#the-plugin-file)) | Keeps records of its own in the context engine (clio-core). They are the plugin's and no other's: nothing of the conversation is read. `calls`, `context`, `tasks`, `artifacts` and `session` read the conversation, which the card lists under "Can see" |
| `capabilities = [Capability.live_connections]` | For a page: `RTCPeerConnection`, as a service with live video needs. The others for pages are `microphone`, `camera`, `answer`, `thinking`, `send_messages` and `save_changes` ([Views: a tab, a page or a viewer](#views-a-tab-a-page-or-a-viewer)). Sound and video need none | Connects to any computer; hears, sees, reads or sends |
| `network = ["api.example.org"]` | Its pages and code may reach that host: `fetch`, a library, a map. Exact names, no `https://` or `*`; `localhost:8888` for this computer | Goes online |
| `sign_ins = [SignIn(...)]` | `host.web.request(url, sign_in="name")`, for its hosts only | Uses your key, and where |
| `roles = {"summary": Role("Writes the summary")}` | `host.models.complete("summary", text)`, on the model the person picks | Adds a role |
| `requirements = ["pymatgen>=2026.1"]` | Python packages, as wheels, in an environment of its own | Installs |
| `npm_requirements = ["katex@0.16.11"]` | npm packages for its pages and its Node.js programs, by exact version ([Views: a tab, a page or a viewer](#views-a-tab-a-page-or-a-viewer), "A library") | Installs |
| `runtimes = [Runtime.tectonic]` | A program CLIO installs: `chromium`, `tectonic`, `documents`, `ripgrep`, `github_cli` | Downloads |
| `@tool(read_only=True)` or `permission=Action.allow` | The tool runs without asking | Runs without asking. It says "can only read" with `read_only=True`, "can change files" with `read_only=False`, and neither when you leave it out |
| `@hook(..., may=[...])` | What the behavior may do | Can see, change, stop or ask |
| `mcp = [McpServer...]` | A server and its tools | Starts a program, or goes online |

A host nobody listed is not lost: the person is asked when the code first tries it. So is a
capability of a page.

### A service with a key

The code names a sign-in and never has the key: CLIO adds it
on the way out. Never ask for a key in the conversation and never write one in a file.

**CLIO asks the person for the key, not your plugin.** The card has a field for it, which they may
leave empty. When `host.web` first needs a key that is not there, CLIO asks above the view, or in
the conversation for a tool, and your request waits and goes on with it. So write no text that
sends the person to a settings page or to the plugin's page, and no field for a key. When they
choose "Not now" the request raises `HostError` with `HostReason.sign_in_missing`: show its
message, which says "no key was given". A line above the view lets them give it after all. Say in
`description` where they get the key.

```text
SignIn("tracker", title="Tracker API key", description="From your profile page",
       hosts=["tracker.example.org"], header="X-Api-Key", scheme="")    # header, scheme: optional
SignIn("ndp", connection=Connection.ndp, hosts=["<the person's NDP endpoint>"])
```

With `connection` it uses what the person saved in CLIO, for the hosts of that service only:
`ndp`, `globus`, `github`, `google_drive`, `dropbox`, `box`, `argonne`. To ask a model, use a
role, never the key of its provider.

A data function reaches the hosts of `sign_ins` with `GET`, and needs `Capability.web` listed.
Without a key, the page can `fetch` a host of `network` itself.

## Command

A way for the person to start something by typing `/check-run run42.h5`.

```text
@command("check-run", title="Check a run", arguments="<run file>")
async def check_run(args: str, host: PluginHost):
    """What it does, in the list of commands."""
    return command.prompt(f"Load the check-a-run skill and check {args}.")
```

`args` is what was typed after the name. It returns one of these, or `None` when there is nothing
to say:

- `command.prompt(text)`: Start a turn with `text`.
- `command.note(text)`: Show `text` in the conversation.
- `command.draft(text)`: Put `text` in the message box, for the person to send.

Keep the text of a prompt short and name the skill or flow that does the work, so the procedure is
in one place. The agent does not read a note.

A command that is only a text for the agent can be `commands/check-run.md` beside `plugin.py`:
frontmatter with `description` and `argument-hint`, then the message, with `$ARGUMENTS`, `$1`.
Two plugins with one command name are told apart as `/<plugin>:<name>`.

## Instructions and reminders

Something the agent could not infer and needs in every request: a data layout, a naming rule, a
unit convention. It is part of every request, so it is one to three sentences, always relevant.
Longer material is a skill.

```text
instructions = "Energies in this lab's files are in keV, even where an axis has no units."
```

Write facts, not orders: "Energies are in keV" rather than "ALWAYS convert to keV". Do not claim
that the plugin is the only way to do something. A rule that must hold is a behavior
([Behavior](#behavior)).

A reminder is text given at a moment instead of always:

```text
Reminder("raw-data", On.turn_start, "raw/ holds the only copy of the instrument's files.")
Reminder("after-export", On.tool_result,
         "{% if tool == 'cad_export' %}Check the export before you go on.{% endif %}")
```

Only those two moments. The text is a template; one that comes out empty is not sent.

## Skill

A procedure the person walked the agent through, written so the agent can follow it next time
without them. The agent sees only the name and description until it loads it, so the
description decides whether it is ever used.

In the class, `Skill.dir("skills/check-a-run")` for a folder, or
`Skill.text("name-a-run", description, text)` for a short one.

- `name`: lowercase letters, digits and single hyphens, the same as the folder. Choose one
  specific to the person's field: two skills of one name do not fit one agent.
- `description`: at most 1024 characters. What it does and when to use it, in the words the
  person used ("check a run's units"), not the tool names.
- Body: numbered steps. Write the changing values as inputs ("the run file the person names",
  "the threshold, 0.5 unless they say otherwise"), never the one-off values of the session.
- Files beside `SKILL.md` (references, small scripts, templates) travel with it and are read with
  `load_skill("<name>", file="...")` when needed.
- A step the session flagged as a shortcut or left unchecked is written the way it should have
  been done, or left out and named as open.
- A step an installed skill covers can name that skill, with only what this procedure adds. That
  makes this plugin depend on the other one, which someone else may not have: tell the person,
  and list it in `requires`, or write the guidance here.

## Subagent

Work handed to a specialist with its own instructions: a reviewer, a checker, a reader. It runs
as its own conversation with its own prompt and plugins, and returns a report.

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

## Flow

A fixed sequence with fan-out, checks or loops: a pattern that decides its next call
from earlier results (a check-and-retry loop, a debate, a tournament). When the steps
can be listed as data (step, target, inputs, dependencies), a **workflow**
(`run_workflow`) is simpler and needs no code; write a flow when the pattern needs its
own logic.

### Format

`flows = [Debate]` lists a `Flow` class:

- `id`: how it is started (`run_flow(flow="<id>", input=..., options=...)`).
- `description`: what it does, in one sentence a non-specialist understands, then
  `Options:` naming every option.
- `shape`: the steps drawn as a railroad (`sequence`, `choice` for parallel parts,
  `oneOrMore` for a repeat, `optional`, `terminal`). Keep it short and faithful to
  `forward`: it is what the person reads before trusting the plugin.
- class attributes are its options (sizes, which agent plays each part: `self`, an
  installed agent, a subagent, another flow); the caller overrides them with `options`.
- `async def forward(self, task, ctx)` receives the caller's input. Return text, or a
  mapping whose `answer` is what the caller reads.

Each `ctx` call is a task the person can see, stop and cancel: `ctx.call(target, input)`
and `ctx.start(...)` run a subagent, `self`, an installed agent, another flow or a tool;
`ctx.gather([...])` and `ctx.as_completed([...])` run calls together; `ctx.ask(question)`
asks the person; `ctx.step(fn, *args)` records any other side effect; `ctx.workspace` is
the session's folder. Reach nothing else directly (files, network, commands): the person
is shown whatever the code reaches. A failed or cancelled call raises a typed outcome;
catch it to decide what to do.

Decide what happens next from results (a judge's verdict), not a fixed count, when the
pattern calls for it. Leave sizes and bounds open by default: Clio's own limits (subagent
depth and concurrency in the person's settings) and the person's Stop bound every run.
Keep `forward` deterministic given its results: no clock, randomness or I/O outside
`ctx`. After a restart it runs again from the top and re-attaches to the calls it made.

A flow is in a module of its own beside `plugin.py`, because CLIO imports that module alone in
its own process: it may not import the plugin's `requirements`, and every change to it is asked
about.

## Named connection

An external service the session reached through an MCP connection the person saved (an
instrument's control service, a lab database, a home server). The plugin names the connection;
the credentials stay with CLIO.

Connections are the one thing here the class has no list for. They go in a `plugin.json` beside
`plugin.py`, with the plugin's id as `name` and nothing the class already says:

```text
"extensions": {"ai.iowarp.clio": {"connections": {"<tool namespace>": "<saved connection>"}}}
```

- The namespace is the prefix its tools get (`beamline_`). Use the one the session's calls had.
- The connection is the name under **Extensions > MCP connections**. Without it there, the
  plugin loads and its tools are missing.
- Pair it with a skill that says how to use the service.
- Never write an MCP server for a service that has a saved connection. For a service with a web
  API and a key, use a sign-in in a tool or a data function ([What a plugin reaches, and its card](#what-a-plugin-reaches-and-its-card)).

## Three complete plugins

Each works as it is. A behavior that asks first, a tab with a tool and a data function, and a viewer for a file type.

### `ask_first.py`

```python title="ask_first.py"
"""A behavior: CLIO asks before a command that deletes files."""

import re

from clio import On, Plugin, Power, hook
from clio.marketplace.default import shell

DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b|\bmkfs\b|\bdd\s+if=")


@hook(
    On.tool_call,
    title="Ask before deleting files",
    tools=[shell.tools.shell_bash],
    may=[Power.ask],
    fail_closed=True,
)
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")


class AskFirst(Plugin):
    """Asks before a command that deletes files or runs as administrator."""

    hooks = [confirm_delete]
```

### `notes-tab`

```python title="notes-tab/plugin.py"
from clio import Action, Capability, Plugin, PluginHost, Tab, tool, view_data


@tool(title="Take a note", permission=Action.allow)
async def take_note(text: str, host: PluginHost) -> str:
    """Keeps a note in the Notes tab. Use it when the person asks to note something down."""
    await host.records.append("note", {"text": text})
    return "Kept."


@view_data("notes")
async def notes(request: dict, host: PluginHost) -> list[str]:
    """The notes of this conversation, the oldest first."""
    return [record.body["text"] for record in await host.records.query("note")]


class NotesTab(Plugin):
    """Keeps the notes of a conversation and shows them in a tab."""

    title = "Notes"
    tabs = [Tab("notes", title="Notes", icon="list", page="views/notes.html")]
    tools = [take_note]
    data = [notes]
    capabilities = [Capability.records]
```

```html title="notes-tab/views/notes.html"
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width" />
    <title>Notes</title>
    <link rel="stylesheet" href="@clio/view-kit.css" />
    <script type="module" src="notes.js"></script>
    <style>
      main { padding: var(--space-4); }
      li { cursor: pointer; }
      .new { display: flex; gap: var(--space-2); }
      .new input { flex: 1; min-width: 0; }
    </style>
  </head>
  <body>
    <main>
      <div class="new">
        <input id="text" aria-label="A new note" placeholder="A new note" />
        <button id="add" type="button">Add</button>
      </div>
      <p id="status" role="status"></p>
      <ul id="notes"></ul>
    </main>
  </body>
</html>
```

```js title="notes-tab/views/notes.js"
import { connect } from './@clio/view-kit.js';

const [status, list, text, add] = ['status', 'notes', 'text', 'add'].map((id) =>
  document.getElementById(id),
);
const view = await connect();
// A new conversation has no message yet, and its tab calls no tools.
if (!view.offers('tools/call')) document.querySelector('.new').remove();

/** The button runs the plugin's tool, as the agent's calls run: CLIO may ask the person first. */
async function keep() {
  const note = text.value.trim();
  if (!note) return;
  add.disabled = true;
  try {
    const { isError, content } = await view.callTool('take_note', { text: note });
    if (isError) status.textContent = content[0].text;
    else text.value = '';
  } catch (error) {
    status.textContent = error.message; // such as that the person said no
  }
  add.disabled = false;
}
add.onclick = keep;
text.onkeydown = ({ key }) => key === 'Enter' && keep();

function row(note) {
  const line = Object.assign(document.createElement('li'), { textContent: note });
  line.onclick = () => view.selection({ label: 'Note', text: note }); // offered as Add to message
  return line;
}

// The function's value now, and again each time a note is added, by the agent or here.
view.follow(
  'notes',
  {},
  ({ value }) => {
    status.textContent = value.length ? '' : 'No notes yet.';
    list.replaceChildren(...value.map(row));
    view.state([`${value.length} notes are listed`, ...value.slice(-5)]); // for the agent
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
```

### `table-viewer`

```python title="table-viewer/plugin.py"
"""A viewer for ``.csv`` files. The page reads the open file itself, so there is no function."""

from clio import Plugin, Viewer


class TableViewer(Plugin):
    """Shows a CSV file as a table that can be sorted by any column."""

    viewers = [
        Viewer(
            "table",
            title="Sortable table",
            icon="table",
            files=["*.csv"],
            page="views/table.html",
        )
    ]
```

```html title="table-viewer/views/table.html"
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width" />
    <title>Table</title>
    <link rel="stylesheet" href="@clio/view-kit.css" />
    <script type="module" src="table.js"></script>
    <style>
      main { padding: var(--space-4); }
      th button { border: 0; padding: 0; font-weight: inherit; }
      tbody tr { cursor: pointer; }
      tbody tr:hover, tr[aria-selected='true'] { background: var(--color-background-tertiary); }
    </style>
  </head>
  <body>
    <main>
      <p id="status" role="status"></p>
      <table>
        <thead id="head"></thead>
        <tbody id="rows"></tbody>
      </table>
    </main>
  </body>
</html>
```

```js title="table-viewer/views/table.js"
import { connect } from './@clio/view-kit.js';

const SHOWN = 500;
const [status, head, body] = ['status', 'head', 'rows'].map((id) => document.getElementById(id));
let columns = [];
let rows = [];
let sort = {};

const view = await connect({
  fileChanged: () => load(),
  control: ({ id }) => {
    if (id === 'order') sortBy(undefined);
  },
  // Add to message sends the row's number as its locator; a link to it comes back here.
  focus: (locator) => pick(Number(locator.replace('row:', ''))),
});
sort = view.context.memory ?? {};

/** The rows of a CSV text. A quoted cell may hold commas, line ends and doubled quotes. */
function parse(text) {
  const cells = /(?:"((?:[^"]|"")*)"|([^",\r\n][^,\r\n]*|))(,|\r?\n|$)/gy;
  const table = [];
  for (let row = []; cells.lastIndex < text.length || row.length; ) {
    const cell = cells.exec(text);
    if (!cell) throw new Error('a quote is not closed');
    row.push(cell[1]?.replaceAll('""', '"') ?? cell[2]);
    if (cell[3] === ',') continue;
    table.push(row);
    row = [];
  }
  return table;
}

const make = (tag, props) => Object.assign(document.createElement(tag), props);

function sortBy(column) {
  sort = column === undefined ? {} : { column, down: sort.column === column && !sort.down };
  view.remember(sort);
  draw();
}

function pick(number) {
  const row = rows.find((each) => each.number === number);
  if (!row) return false;
  for (const line of body.children) line.ariaSelected = String(line.dataset.row === `${number}`);
  body.querySelector(`[data-row="${number}"]`)?.scrollIntoView({ block: 'nearest' });
  view.selection({
    label: `Row ${number}`,
    locator: `row:${number}`,
    text: columns.map((name, at) => `${name}: ${row.cells[at] ?? ''}`).join('\n'),
  });
  return true;
}

function draw() {
  const at = columns.indexOf(sort.column);
  const order = new Intl.Collator(view.context.locale, { numeric: true });
  const sorted = [...rows];
  if (at >= 0) sorted.sort((a, b) => order.compare(a.cells[at] ?? '', b.cells[at] ?? ''));
  if (sort.down) sorted.reverse();
  const titles = make('tr', {});
  titles.append(
    ...columns.map((name) => {
      const cell = make('th', { scope: 'col' });
      if (name === sort.column) cell.ariaSort = sort.down ? 'descending' : 'ascending';
      const arrow = name !== sort.column ? '' : sort.down ? ' ↓' : ' ↑';
      cell.append(make('button', { textContent: name + arrow, onclick: () => sortBy(name) }));
      return cell;
    }),
  );
  head.replaceChildren(titles);
  body.replaceChildren(
    ...sorted.slice(0, SHOWN).map(({ cells, number }) => {
      const line = make('tr', { onclick: () => pick(number) });
      line.dataset.row = number;
      line.append(...cells.map((textContent) => make('td', { textContent })));
      return line;
    }),
  );
  const size = `${rows.length} rows, ${columns.length} columns`;
  status.textContent = rows.length > SHOWN ? `The first ${SHOWN} of ${rows.length} rows` : '';
  view.controls({
    facts: [{ text: size }],
    buttons: [{ id: 'order', label: 'File order', icon: 'undo', disabled: at < 0 }],
  });
  // What the agent reads when it looks at the file with the person.
  view.state([
    `${view.file.name}: ${size}`,
    `Columns: ${columns.join(', ')}`.slice(0, 600),
    at < 0 ? 'In the order of the file' : `Sorted by ${sort.column}`,
  ]);
}

async function load() {
  const text = new TextDecoder().decode(await view.readAll());
  try {
    const [names = [], ...table] = parse(text);
    columns = names;
    rows = table.map((cells, index) => ({ cells, number: index + 1 }));
  } catch (error) {
    // CLIO opens the next viewer that fits, and says why.
    await view.unsupported(`This is not a CSV file: ${error.message}.`);
    return;
  }
  draw();
  view.ready();
}

await load();
```

## What the checker reports, and the fix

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
| `hook_failure_unsaid` | A behavior may refuse, and does not say what its own failure does. | Write `fail_closed=True` or `fail_closed=False`: [what each does](/docs/plugins/behaviors/#when-the-behavior-fails). |
| `hook_failure_stops_nothing` | A behavior has `fail_closed=True` where there is nothing to stop. | Leave `fail_closed` out. |
| `manifest_key_unknown` | `plugin.json` has a key this CLIO does not know. | Correct the key, or update CLIO when it is from a newer version. |
| `manifest_invalid` | `plugin.json` has a value that is not valid. | Correct the value the message names in `plugin.json`, `mcp.json` or `hooks/hooks.json`. |
| `page_script_inline` | A script is inside the page, or an element has `onclick`. Neither ever runs. | Put the code in a file: `<script type="module" src="page.js">`. |
| `page_file_missing` | The page loads a file that is not in its folder. | Correct the path, counted from the page, or add the file to the page's folder. |
| `page_import_unresolved` | A script imports a package by its name, and the class does not state it. | Add it to [`npm_requirements`](/docs/plugins/packages-and-programs/#npm-packages) with its version. Import the kit from `./@clio/view-kit.js`. |
| `page_host_not_listed` | A warning: the page loads from a host the class does not list, so the person will be asked. | Add the host to `network`, or put the file beside the page. |
| `plugin_name_differs` | The name given to `make_plugin` is not the plugin's id. | Name the class for it: `BeamNotes` is `beam-notes`. |
