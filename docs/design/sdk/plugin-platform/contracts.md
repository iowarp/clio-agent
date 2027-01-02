# Contracts

The types the packages of the plugin platform share. Each package appends its own section.

## The plugin: declaration, findings, manifest and card

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `declaration.py` | `PluginDeclaration` and its parts |
| `findings.py` | `Finding`, `FindingCode`, `ManifestError` |
| `manifest_parts.py` | `ManifestParts`, called through `manifest.py` |
| `card.py` | `card`, `difference`, `Card`, `CardDifference`, the lines |

All are frozen Pydantic models with tuples. `model_dump(mode="json")` and `model_validate`
give the same object back; an unknown field is refused. The JSON names are the field names.

### PluginDeclaration

What the files of a plugin state, read without running them. The class reader makes it; the
packager, the card, the trust question and the worker use it.

| Field | Holds |
| --- | --- |
| `id`, `version`, `kind` | Identity. `version` may be empty; `kind` is `plugin` or `pack`. |
| `title`, `description`, `author`, `license`, `homepage`, `keywords`, `category`, `platforms` | Facts, in the author's words |
| `requires`, `members` | Plugin references (`pdf@^1`), normalised |
| `model`, `prefers` | As `clio.model` writes them |
| `instructions`, `catalogs` | The prompt text, and A2UI catalogs |
| `parts` | Every part, in the author's order |
| `network` | Hosts its code and pages may reach, this computer and the local network included; empty is none |
| `capabilities`, `runtimes`, `requirements` | `Capability`, `RuntimeId`, PEP 508 text |
| `findings` | What the read found wrong |

- `declaration.of(ToolPart)`: the parts of one kind.
- `declaration.secrets`: the names its servers and peers use. Never a value.
- `declaration.in_server`: flows, peers with a launcher and kernel bindings with a host file.
  They are never confined, so every code change of such a plugin asks.

Every part has `kind`, `name`, `title`, `description`, `powers`, `file`, `line` and `attr`.
`name` is what CLIO knows it by (the id of a tab, a tool's name). `file` is relative to the
plugin's folder. `line` 0 means the whole file. `attr` is the name to look up in `file`
after the import. Only hooks have `powers`.

| Part | Beside that |
| --- | --- |
| `ToolPart` | `native`, `read_only`, `permission`, `callers`, `defer`, `timeout_s`, `replaces` |
| `HookPart` | `point`, `declares_powers`, `tools` (names), `tool_pattern` (a regular expression), `purposes`, `shows`, `fail_closed`, `timeout_s`, `before`, `after`, `command` (of `hooks.json`) |
| `CommandPart` | `aliases`. With `attr` it runs a function. |
| `SkillPart` | `path`, or `text` from `Skill.text` |
| `ReminderPart` | `event`, `text` |
| `RolePart` | `role` (`text` or `classifier`), `prefers` |
| `SettingPart` | `default`: text, a number, true or false |
| `SubagentPart` | The fields of `clio.subagent.Subagent`; `prompt` or `prompt_file` |
| `FlowPart` | `shape` |
| `PeerPart` | `protocol`, `address`, `command`, `launcher`, `secrets` |
| `McpServerPart` | `entry` (as in `mcp.json`, secrets as `${NAME}`), `settings`, `secrets` |
| `TabPart` | `navigation`, `titles`, `icon`, and `page` or `resource` with `server` |
| `ViewerPart` | `titles`, `icon`, `files`, `companions`, `page`, `edits`, `default` |
| `DataPart` | Nothing |
| `MentionPart` | `titles`, `icon`, `files`, and the names of two data functions, `find` and `describe` |
| `KernelBindingPart` | `requires`, `host` |

A reader fills `powers` of a hook written before `may=` with the powers released hooks have,
and sets `declares_powers` to false. A reference, requirement or address that cannot be read
raises `ValueError` when the declaration is made: leave it out and add a finding.

`Point`, `Power`, `Shows`, `Capability`, `RuntimeId`, `RoleKind` and `PeerProtocol` repeat
the names of `clio` with the same values. Whoever adds a value there adds it here.

```python
ToolPart(name="list_runs", read_only=True, file="lab_safety.py", line=11, attr="list_runs")
HookPart(name="confirm_delete", title="Ask before deleting files", point=Point.tool_call,
         powers=(Power.ask,), tools=("shell_bash",), file="lab_safety.py", line=21,
         attr="confirm_delete")
```

Whole examples are in `tests/fixtures/plugin_declaration/`.

Not in a declaration: workflows and prompt fragments (text, covered by the text digest), and
`accounts`, `elicitation`, `setup` and `workflow_state`, which stay manifest keys. The person
grants an account in its own question.

### Finding

`code` (a `FindingCode`), `message`, `file`, `line`, `fix`. The codes are those of "Errors" in
`files-plan.md`, plus `manifest_key_unknown` and `manifest_invalid`.
`finding.diagnostic(plugin, severity)` gives the `Diagnostic` a stored record holds, which now
has `file`, `line` and `fix` too. Rows stored without them still load.

```json
{"code": "plugin_attribute_unknown", "message": "`tolls` is not something a plugin can have.",
 "file": "lab_safety.py", "line": 24, "fix": "Did you mean `tools`?"}
```

### Manifest keys

Under `extensions."ai.iowarp.clio"` of `plugin.json`:

```json
{
  "tabs": [{"id": "structures", "title": "Structures", "icon": "gem", "page": "views/structures.html"}],
  "navigation": {"title": "Library", "page": "views/library.html"},
  "viewers": [{"id": "crystal", "title": "Crystal", "titles": {"es": "Cristal"}, "icon": "gem",
               "files": ["*.cif"], "companions": ["*.cube"], "page": "views/crystal.html", "edits": true, "default": false}],
  "data": ["structures", "find-atoms", "describe-atom"],
  "mentions": [{"id": "atom", "title": "Atoms", "titles": {"es": "Átomos"}, "icon": "gem", "files": ["*.cif"],
                "find": "find-atoms", "describe": "describe-atom"}],
  "network": ["api.materialsproject.org"],
  "capabilities": ["records"],
  "requirements": ["pymatgen>=2026.1"],
  "npm_requirements": ["katex@0.16.11"],
  "runtimes": ["tectonic"],
  "roles": {"summary": {"title": "Summary", "description": "Writes the summary", "kind": "text",
                        "prefers": {"role": "small"}}},
  "settings": [{"name": "limit", "title": "Most rows", "description": "", "default": 20}]
}
```

- A tab or the navigation page has a `page`, or a `resource` with an optional `server`; not
  both. Ids are unique across tabs, the page (`page` when it states none) and viewers.
- `page` is an HTML file, relative to the plugin's folder: `ai.iowarp.clio/source/` in an
  exported package, the package's root in one with no `source/`. Only its shape is checked
  here; whether it exists is for `plugins/view_pages.py`, which reads the files. A view is
  served the top folder its page is in (`views/` for `views/crystal.html`), and nothing
  outside it.
- `files` and `companions` are patterns over a file's name, ignoring case, with no folder and
  at most 100 characters.
- `mentions` have ids of their own, unique among them; without `files` one names things of its own.
  `find` and `describe` are in `data`, else `plugin_part_missing`.
- `default` asks that the viewer opens its files before the person picks one. Any plugin may
  state it; the selection rule under "Views" heeds it only from CLIO's own.
- `network` holds exact hosts, with no scheme, path or `*`: a name or an IPv4 address, with
  `:port` when it is not a usual one (443; near the person also 80). This computer
  (`localhost:8888`) and the person's network (`10.0.0.5`) may be declared, and the card's
  `online` line says which with `place` (`internet`, `local_network`, `this_computer`) and
  `port`. An IPv6 address is refused, because a page's policy cannot name one. A page and the
  plugin's worker share the one list. The rule is `plugins/network_hosts.py`.
- `requirements` refuses a URL or a path.
- `npm_requirements` holds `name@version` with one exact version. A package that states it has
  `npm-lock.json` beside `plugin.json`.
- `roles` needs `description`. `kind` is `text` when it is left out.

`clio_extension(manifest, plugin)` checks them all. `manifest_parts(ext, plugin)` then gives
a `ManifestParts` with `tabs`, `viewers`, `data`, `roles` and `settings` as the parts above,
and `network`, `capabilities`, `requirements` and `runtimes` as the declaration has them.
`host_semantics` leaves page tabs out of `PluginRecord.host`, because no MCP server mounts
them.

**A key, or a word of a fixed set, that this CLIO does not know is fatal.** What CLIO does
not know it cannot show or enforce. The error is a `ManifestError`; its `finding` says to
update CLIO, and that the author states the first CLIO that knows it as `min_clio_version` in
the marketplace. The loader wraps it in `PluginLoadError`: the finding is on `__cause__`.

### Card

```python
card(declaration, CardSetting(pinned=False, can_confine=True, project=False,
                              download_bytes={RuntimeId.tectonic: 40_000_000}))
difference(old, new, setting)
```

Both are pure. A `Card` has `id`, `version`, `kind`, the author's `title`, `author` and
`description`, `confined`, `lines` and `findings`. The app may say what the plugin can *not*
do ("Goes online nowhere") only when `confined` is true.

A line has a `kind` and values, never a sentence. They come in this order:

| `kind` | Says | Values |
| --- | --- | --- |
| `sees` | Can see | `subject`, `tools`, `tool_patterns` |
| `changes` | Can change, add, answer for or start | `subject`, `power`, `shows`, `tools`, `tool_patterns` |
| `stops` | Can stop (`deny`) or question (`ask`) | `subject`, `power`, `tools`, `tool_patterns` |
| `online` | Goes online | `host`, `server` (its MCP server; empty for its own code) |
| `runs` | Runs without asking | `part`, `name`, `title`, `server`, `can_change` (null: nothing declares whether it changes files) |
| `replaces` | Runs in place of another tool | `tool`, `replaced` |
| `starts` | Starts a program | `part`, `name`, `command` |
| `hands_work` | Hands work to | `name`, `title`, `protocol`, `address`, `host`, `command`, `launcher` |
| `secret` | Uses your secret | `name`, `part`, `holder`, `host` |
| `connection` | Uses your saved connection | `name`, `connection` |
| `installs` | Installs | `package`, `requirement` |
| `installs_npm` | Installs, with those it needs | `package`, `version` |
| `downloads` | Downloads | `runtime`, `size_bytes` (null when not known) |
| `requires` | Brings another plugin | `plugin`, `range`, `marketplace`, `member` |
| `uses` | Uses a part of CLIO | `capability` |
| `behavior` | What the author says, and every fact of one hook | `name`, `title`, `description`, `point`, `powers`, ... |
| `view` | Adds a tab, page or viewer | `view`, `name`, `title`, `titles`, `files`, `companions` |
| `names` | Adds to what `@` can name | `name`, `title`, `titles`, `files`. Its two data functions have no line of their own |
| `adds` | Adds any other part | `part`, `name`, `title` |
| `own_access` | Runs with your own access | `part`, `name`; null and empty for the whole plugin |
| `project` | In this project, from its files | Nothing |

- No `tools` and no `tool_patterns` means every tool.
- `changes` with `power: answer` stands in for what gives the subject: the tool for
  `tool_result`, the model for `reply`, the agent for `turn`. `follow_up` on `turn` starts
  turns, `finish` ends one.
- A hook on `before_model` sees the whole conversation, tool calls and results included.

`CardDifference` has `added`, `removed` and `changed` (`before`, `after`), all of the same
lines. `difference(...).empty` says that nothing the card shows has changed. A moved line of
code is no difference, and neither is the plugin's own title, author, description or version.

`tests/fixtures/plugin_card/` holds three cards and one `CardDifference`
(`changing_hook_difference.json`). The app decodes the same files.

## Views

| Module | Holds |
| --- | --- |
| `src/clio_agent/gact/views/protocol.py` | The messages between a page and CLIO, their limits and errors |
| `src/clio_agent/gact/views/contract.py` | The rows the server lists, the opening, `requests_off` |
| `src/clio_agent/gact/views/proposals.py`, `save.py` | Edited files a page offers, and what the person's Save does |
| `src/clio_agent/gact/views/selection.py` | `select_viewer`, `file_type_key`, `matches_file_pattern` |
| gact-tui `packages/core/src/v3/view-protocol.ts` | The same messages, with bytes as `ArrayBuffer` |
| gact-tui `packages/core/src/v3/plugin-view-contract.ts` | The same rows, opening and `selectViewer` |

`tests/fixtures/plugin_views/*.json` holds one file per message and per row: valid ones, and
broken ones with the reason they are refused for. gact-tui has a byte-for-byte copy in
`packages/core/src/v3/fixtures/plugin-views/`. Both suites decode them, and
`tests/test_gact/test_view_contract.py` compares the two folders at the pinned gact-tui.
Change the files here and copy the folder there in the same change. In them,
`{"$bytes": "<base64>"}` is a buffer, `{"$repeat": [text, n]}` a long text and
`{"$list": [item, n]}` a long list.

### Messages

JSON-RPC 2.0. The page posts bare messages to its parent. Between the outer document and the
app they travel as `{opening, message}`, and either side drops an envelope that names
another opening. `ui/initialize` comes first; it answers with the protocol version (`"1"`),
the theme, language and time zone, the view, the file and its companions, the `locator` to
show first, the remembered settings, and the requests that are `off`.

| The page sends | Answer, or what follows |
| --- | --- |
| `ui/initialize {protocolVersion}` | `{protocolVersion, hostInfo, hostContext, off}` |
| `ui/notifications/initialized` | None: the page has drawn |
| `notifications/cancelled {requestId}` | None. Ends what a request began: a call, a follow, an unsaved proposal |
| `clio/data {name, args, follow, _meta?}` | `{revision, value}` or `{revision, bytes, mimeType, start?, size?}`, then `clio/data/changed`. `start` and `size` say which part of something larger the bytes are |
| `clio/file/read {target, start, length, version?}` | `{bytes, size, version, mimeType}` |
| `clio/file/propose {files: [{target, bytes, version?}], summary}` | `{proposal}`, then `clio/file/proposal`: see [Saving](#saving) |
| `clio/file/save {target, version, bytes, summary}` | `{file}`: what it is now, with its new `version`. For a page with `save_changes`, without a click: see [Saving](#saving) |
| `tools/call {name, arguments, _meta?}` | The MCP tool result, with `notifications/progress` |
| `clio/controls {buttons, modes, menu, facts, exports, contents, title?, unsaved}` | `{}`, then `clio/control` on a click. With `unsaved` the frame says "Not saved", the tab stays mounted, and closing it or the window asks the person first; so does a proposal that waits |
| `clio/state {lines}`, `clio/selection {selection}` | `{}` |
| `clio/memory {value, everywhere}` | `{}`. Comes back in `hostContext.memory` when the page loads again, for this file or tab in this window, also after the window was reloaded. With `everywhere` it is the person's settings of the view on this device, for every file, and comes back in `hostContext.settings` |
| `clio/open {target}`, `clio/draft {text}` | `{}`. A `conversation` target opens at a call of it with `call` |
| `clio/link {url}` | `{opened}`, after the person's click |
| `clio/enlarge {enlarged}` | `{enlarged}`. The canvas's own control: the person undoes it with the same button or Escape |
| `clio/allow {capability}` | `{allowed}`. The person is asked when the plugin does not list it and nobody said |
| `clio/media {kind}` (`microphone`, `camera`) | `{mimeType, rate?, width?, height?}`, then `clio/media/data {request, bytes}` until the page cancels it or `clio/media/ended` comes |
| `clio/answer {thinking}` | `{answer: {id, parts, ended} or null}`, then `clio/answer/changed {request, id, parts, ended}`. A part is `{id, kind, start, text}`: all of its text after `start` |
| `clio/listen {action, untilPause}` | For `start`, `{outcome}` once it is over: `sent`, `drafted`, `nothing` or `discarded`. For `finish` and `discard`, `{outcome: null}` |
| `clio/a2ui/action {catalogId, message}` | The reply of an action on any surface |
| `clio/unsupported {message}` | `{}`. CLIO opens the next viewer that fits and says why |
| `clio/leave` | None. The person pressed Escape: the keyboard goes back to CLIO. Other keys stay the page's own, and CLIO's shortcuts do not work while it has the keyboard |

| CLIO sends | Answer |
| --- | --- |
| `ui/notifications/host-context-changed {theme?, locale?, timeZone?, allowed?, enlarged?}` | None |
| `notifications/progress`, `clio/data/changed`, `clio/file/changed`, `clio/file/proposal`, `clio/control`, `clio/answer/changed`, `clio/media/data`, `clio/media/ended` | None |
| `clio/focus {locator}` | `{found}` |
| `clio/look {maxSide, scale}` | `{image, width, height, scale, skipped, lines}`, `image` a PNG |
| `clio/export {id}` | `{name, mimeType, bytes}`, for a format in `clio/controls` |
| `clio/contents` | `{text}`, for Copy |

- A **target** is `{kind: "open"}`, `{kind: "companion", name}` or `{kind: "artifact", uri}`.
  A page is never told a path, and a name with a separator is refused. An artifact is one in
  the opening's scope, which the plugin's data functions can read anyway; an A2UI component
  reads its data this way. A2UI data named by a workspace path is refused: otherwise a page
  could read any file by naming it. A data function registers such a file as an artifact.
- `clio/a2ui/action` never sends a message. One meant for the agent becomes a draft.
- An error is `{code, message, data: {reason}}`. `ViewErrorReason` has the reasons.
- What a page sends is refused when it has an unknown field or is over a limit. What CLIO
  sends may gain fields within a protocol version.
- Two or more buttons of `clio/controls` are a labelled row above the page. A single one is an
  icon in the frame's toolbar, named on hover, and folds into More when the bar is narrow, so a
  lone button needs an icon that says what it does.
- `clio/look` also serves region comments: CLIO draws the region over the picture.

### How bytes travel

Bytes are never base64 between the page and the app. They are `ArrayBuffer`s in the message,
passed in the transfer list of `postMessage` (`viewMessageTransfers`) at each of the two
hops, so nothing is copied and the sender's buffer becomes empty.

Between the app and the server they are raw HTTP bodies: a file read is a `GET` with
`Range`, a data function's bytes are the response body, a proposed file is one request body
each. Size, version and revision go in headers. JSON never carries them.

| Route under `/v1/workspaces/{workspace}/views/openings/{opening}` | What it carries |
| --- | --- |
| `GET /file?kind=open`, `?kind=companion&name=`, `?kind=artifact&uri=` | A range (`Range: bytes=<first>-<last>`, required, at most 64 MiB) as a 206. `Content-Range` has the size, `ETag` the version, `X-Clio-Media-Type` the type. `If-Match` refuses another version with 412 `file_changed` |
| `POST /data/{name}` with `{args, follow, progress?}` | A data function's result: JSON or bytes, `X-Clio-Data: value` or `bytes` saying which, `X-Clio-Media-Type` what the bytes are, `X-Clio-Part: <start>/<size>` which part. `ETag` is of the content; `If-None-Match` answers 304 when it is the same. With `follow`, `X-Clio-Follow` is the key it is followed under. Closing the request stops the function where it runs. `progress` is an id, as for a tool: `view.tool.progress` says under it what CLIO gets ready before the function runs, which is the plugin's packages at its first use. The function's own time begins after that |
| `POST /tools/{name}` with `{arguments, progress?}` | A tool the page calls: the MCP tool result. Closing the request stops the call. `progress` is an id: `view.tool.progress {opening, call, progress, total, message}` on `GET /v1/events` has it as `call` |
| `POST /proposals` with `{summary, files: [{target, size, version}]}` | A new proposal: `{proposal}`. A file that cannot be saved is refused here, with why |
| `PUT /proposals/{proposal}/files/{n}` | The bytes of its file `n`, as the body |
| `GET /proposals/{proposal}` | `ProposalReview`: what saving would change in each file as it is now, and `review`, which names that |
| `POST /proposals/{proposal}/save` with `{review, keep}` | The person pressed Save. `SaveOutcome`: `saved` with the files, or `conflict` with a new review. `keep` is `null`, `mine` or `both` |
| `DELETE /proposals/{proposal}` | The person does not save it, or the page withdraws it |
| `POST /action` with `{catalogId, message}` | An A2UI action: `{status: "delivered", destination: "server", tool, outcome, result}` when its name is a tool the page may call, which gets the action's context as arguments; else `{status: "accepted", destination: "agent", state: "drafted", text}`, and the app puts `text` in the message box |

Errors are the page's own reasons (`ViewErrorReason`) as the error code. Beside the plugin's own
failure (`plugin_failed`) a data function has `read_only` (it tried to change something),
`refused` (the person did not allow a request of it, or did not answer), `plugin_stopped` (its
process ended; the next request starts another), `timed_out` and `too_large`. The message can be
shown to the person. `details.detail`, when there is one, is for the plugin's author; the page has
it as `detail` of the `ViewRequestError`.

**What a followed function depends on.** The server keeps each question the function asked its
`host` and a digest of the answer (`plugin_host/_reads.py`): records, calls, tasks, artifacts,
the values of `host.session` it used, and the versions of the open file and its companions. When
a conversation of the workspace moves, or the file does, the same questions are asked again. When
an answer is another, `view.changed {opening, file, companions, follows}` on `GET /v1/events`
names the function's key once, the app reads that function again, and passes on a result that
differs. So the function runs again when something it read has changed, and at no other time.
What `host.web` answered is not followed. `file` is there when the file or a companion is another.
The event is not kept for replay; an app that was away reads again when it is back.

**Bytes.** A function returns `bytes`, or `clio.ViewBytes(content, media_type, start=, size=)`. One
result and one `host.file.read` hold at most 64 MiB (`too_large`): of a larger file the page asks
for a part, and the function reads it with `host.file.path()` and a library that reads parts.

### Saving

| Contract | Where |
| --- | --- |
| `Proposals`, the routes | `gact/views/proposals.py` |
| `place_of`, `review`, `save` | `gact/views/save.py` |
| `replace_files` | `tools/fs_replace.py` |
| `MadeBy`, `person_saved`, `record_person_save` | `gact/artifacts/change_tracking.py`, `call_changes.py` |
| `view.propose`, `ProposalState` | the kit's `client.ts` |

A page offers whole files, at most 16 and 256 MiB together. The app shows what would change above
the page, as lines for text up to 256 KiB and by size for anything else, and nothing is written
before the person's Save, on every approval mode. One proposal of a view waits at a time; it is
kept in the server's temporary folder and ends with the view.

**Which files.** The open file, a file beside it that the viewer's `companions` names (which need
not exist yet), and the file an artifact of the workspace is of. A viewer on a version of an
artifact saves that version's file as the next version, and the tab goes to it; its companions are
those beside the file, while the file still holds that version. An attached file, or an artifact
with no file in the workspace, is saved as a new file in the workspace's folder, under a free name. Refused at the proposal, with the
reason in the message: a name the viewer does not declare (`not_declared`); a file outside what
work in the workspace may write, one where plugins and trust live, one of CLIO's own folders, a
read-only one, one a permission rule closes (`refused`). The agent's mode, such as plan mode, is
no reason: the person saves.

**What a save does.** Every file of the proposal is replaced or none, each by a move into place, and
keeps its permissions. What a file held is kept as an earlier version up to
`artifacts.cas_max_file_bytes`; for a larger one the app says before the click that it is lost. The
new version has `made_by: person` and the mechanism `harness`, whatever the type of the file. In a
conversation the change is a row of `GET /v1/sessions/{sid}/diffs` that Undo can take back.

**A page that saves by itself** (`gact/views/direct_save.py`). An editor saves at each pause, and the
person does not press Save for it. `clio/file/save` is `PUT .../views/openings/{opening}/file`, with
the target, `summary` and `size` in the query, the version in `If-Match` and the file as the body. It
needs `save_changes`, which the plugin lists or the person allows, and writes what a save writes: the
person is the author, and the version before is kept. It asks nothing: when the file is not that
version any more it answers `file_changed` and writes nothing, and the page reads the newer one, puts
the edits into it and saves again. The agent is told once of what several saves say in the same words.
It is off with `fixed_version` for a view on a version of an artifact and for an attached file, whose
save is another file than the one that is open.

**Conflict.** A file has changed when it is not the version the page edited: `version` of the
proposed file, else the one the page read last through `clio/file/read`, else the one it was opened
with. It has also changed when it is not what `review` names, so that a click never saves what was
not shown. The person keeps the file as it is (`discarded`), theirs (`keep: mine`, the other
is an earlier version), or both: the edited one goes beside it as `run (2).csv`, and `saved` names
that file. Closing the dialog decides nothing.

| `clio/file/proposal` | When |
| --- | --- |
| `conflict` | A file changed, and the person is choosing. One of the others follows |
| `saved` | Written. `files` are in the order of the proposal, with their new versions; that of an artifact is the new artifact's id. `message` says what was not kept |
| `discarded` | The person did not save it, or a newer proposal took its place |
| `failed` | CLIO has it no more. A disk that is full does not end it: the app says so and Save can be pressed again |

**The agent** reads one sentence before its next step, in a turn that runs or the next one:
`The person saved run.csv from the Table view: 3 cells changed (in the words of the plugin ...)`.
It is the reminder `view_save`, given through what hooks add for a turn (`hooks/_waiting.py`,
`add_context`), and it says so when the person chose theirs over a newer version or kept both.

### A page's tool call

| Contract | Where |
| --- | --- |
| `call_tool`, `deliver_action` | `gact/views/page_tools.py` |
| `CallingPage`, `CALLING_PAGE` | `plugin_host/_caller.py` |

- The call goes where the agent's calls go: behaviors (`ev.origin` is `view`), the person's rules,
  the tool's permission, the question. The page reads a no as `refused`; the tool's own failure is
  a result with `isError`.
- The permission row has `asked_by: {view, title, plugin, plugin_title}`, and so has the
  interaction's payload. The call's metadata has the same as `page`, and so has the tool in the v3
  protocol. Its rows are a message of their own with `metadata.origin: "plugin_page"`, never in an
  open turn, and the agent's context is not rebuilt with them. `host.calls` lists the call, with
  `origin` `view`.
- A page calls its plugin's own tools by name, those of its MCP servers as `<server>_<tool>` when
  the server lets apps call them. Any other tool of the conversation needs `Capability.tools` on
  the class, whose line is on the card: one line for the page and the plugin's code, as for
  `network`. A tool that works only inside a turn (`spawn_agent_task`, `load_skill`) is `unavailable`.
- A viewer in a conversation that does not have the plugin has `tools/call` off
  (`plugin_not_in_conversation`): that conversation has neither its tools nor its behaviors.
- Where no conversation shows the question, the app shows it above the page: for a left-bar page,
  and for a tab on a phone. A question about a host is above the view in every case.

### What the agent sees of a view

A tab is reported like a file the browser draws: `PUT /v1/sessions/{sid}/file-views/{view_id}` with
`file: {workspace_id, path: "", view: "<plugin>/<view>", name: <title>, kind}`. Its `clio/state`
lines, and what the person selected, are the `file_view_context` injection: at a turn's start and
after a compaction, only when they changed, so the cached prompt stays. `look_at_view` pictures it
through `clio/look`. A left-bar page has no conversation, so nothing of it is told.

The desktop app carries every body as bytes (`desktop/src-tauri/src/gact_http.rs`). The command
answers `tauri::ipc::Response`: four bytes of head length, the head as JSON
(`{status, status_text, headers}`), then the body. A `rawBody` is the raw invoke payload, with
the request percent-encoded in the invoke header `x-gact-request`. `connect-src` of
`tauri.conf.json` has `ipc: http://ipc.localhost`; without it Tauri falls back to messages,
which turn bytes into JSON. One response is at most 64 MiB (`MAX_TRANSFER_BYTES`), so a page
reads a larger file in ranges.

### The kit

`@clio/view-kit.js` and `@clio/view-kit.css`, relative to the page's folder, are the page's
side of the protocol and CLIO's look for plain HTML. They need no framework and no build. The
server serves them under the page's own address, so no policy is wider for them
(`gact/views/kit_files.py`); `@clio/` in a plugin's folder of pages is CLIO's name.

A page's files, the kit's among them, are sent compressed (`gact/views/page_files.py`). They are sent
again at each opening: Chromium's cache keeps nothing for a document without an origin, whatever the
headers and the address say, and WebKitGTK's keeps scripts alone.

They are built in gact-tui (`packages/view-kit`, its `served/` folder) and copied to
`gact/views/kit/`, byte for byte: `test_view_contract.py` compares them at the pinned gact-tui.
So the kit has the version of the server, not of the app. What the two must share is the
protocol version in `ui/initialize`: a new app shows a page of an older remote agent while it
speaks that version, and otherwise answers `protocol_version_unsupported`.

| File, under `@clio/` | What a page gets |
| --- | --- |
| `view-kit.js`, `view-kit.css` | `connect` and the client, the theme, a picture of the page; the look of plain HTML |
| `view-kit-react.js` | React, and the parts the app draws itself with (`packages/view-kit/src/react`): button, icon button, toggle group, slider, checkbox, menus, select, table (`DenseGrid`), tabs, tooltip, badge, states (`StateView`), frame bar |
| `view-kit-react.css` | The parts' styles and the theme's tokens (`--primary`, `--border`...). A page links it instead of `view-kit.css`, which it contains |
| `view-kit-mesh.js`, `draco/` | three.js, and CLIO's 3D viewport with its readers (`packages/view-kit/src/mesh`) |

| `view-kit-a2ui.js` | `A2uiView`: CLIO's renderer of A2UI surfaces (`packages/view-kit/src/a2ui`), over the messages of the page's view |
| `view-kit-a2ui.css` | What `view-kit-react.css` has, and the surfaces' own styles and the map's. A page with surfaces links only this one |
| `view-kit-markdown.js` | `DocumentMarkdown`: a Markdown document as the app's reading view draws it, which is made of the same source (`packages/view-kit/src/markdown`); `printMarkdown`, which `gact/documents/browser_pdf.py` prints a Markdown file to PDF with |
| `view-kit-markdown.css` | What `view-kit-react.css` has of tokens, and the documents' own styles with KaTeX's fonts in it. A page with documents links only this one |

`chunks/` has what the last four scripts share, React first, and what a surface loads only when it
has such a component. A page never names a file in it: the names change with each build.

| A page that imports | Loads at once | gzip |
| --- | --- | --- |
| `view-kit.js` | 25 kB | 9 kB |
| `view-kit-react.js` | 683 kB | 216 kB |
| `view-kit-mesh.js` | 1.1 MB | 308 kB |
| `view-kit-a2ui.js` | 2.6 MB, with React and the parts | 763 kB |

A chart then loads 0.8 MB, a map 1.7 MB with its worker, a mesh 1 MB, a diagram Mermaid's part for its kind, a code
block its language. The kit colors 26 languages (`scripts/languages.ts`); all of shiki's are 9 MB.

- The app imports the same sources (`@clio/view-kit/react/button`), so there is one copy of each part.
- **One React.** A page has React only from `view-kit-react.js`, which exports
  everything `react`, `react/jsx-runtime`, `react-dom` and `react-dom/client` do. A page without a
  build step imports from it; one with a build step points those four names at it. Its version is
  the kit's: neither the app's nor the plugin's. `three` is in `view-kit-mesh.js` the same way.
- `ViewKitProvider` goes around a page's parts, rendered after `connect`: hover names, and the
  parts' own words in the person's language.
- The app sends the theme's tokens beside the MCP Apps variables, as `--clio-<token>`, so the names
  without the prefix stay the page's own. An app that does not send them still gives a page its
  colours: the nearest MCP Apps variable is used.
- What a part cannot know comes from outside: the app's shortcuts (`provideShortcuts`), a surface
  whose menus do not block the page (`MenusBlockPage`), and for a mesh the STEP reader, the
  address of Draco's decoder and how a count is written.
- **A2UI.** Between the renderer and where it draws is one interface, `A2uiHost`
  (`src/a2ui/host.ts`): data by reference, links and opening things, a data zone for the message,
  region capture, the attention set, the mesh decoders, and three parts a host draws in its own way
  (Markdown, an artifact's card, a closed view). The app gives it over its repository, router and
  stores (`web/src/lib/a2ui/host.ts`, the parts with `app-catalog.ts`); a page has it over its view
  (`src/page/a2ui-host.tsx`). The selection linked views share is in the surface's own data model.
  Two components are only the app's: a connection card and an MCP App's frame.
- In a page an artifact is read by its bytes (`clio/file/read` with `{kind: "artifact"}`): text,
  pictures, meshes, and CSV tables, which the page filters and sorts itself (`src/page/a2ui-tables.ts`).
  What the server computes for the app, a grid, a section, a study, Parquet, a grouping, is refused
  with the words to let a data function do it. A map draws the land's outlines, for
  a page has no network, and starts its worker from a `blob:` address (`src/page/maplibre.ts`).
  There is no Download on a surface: a page declares
  `exports`.
- `A2uiView` takes the whole list of messages each time and applies those that differ, so what the
  person typed stays. An action goes out as `clio/a2ui/action`.

### Rows and the opening

`PageTabRow` stands beside today's A2UI tab rows and is told from them by
`content: "page"`. `ViewerRow` has `files`, `companions`, `edits` and what the selection rule
needs: `origin`, `default`, `only_when_picked`, `workspace_id`. `ViewerList` adds the
person's `choices`.

| Where the rows are | What they hold |
| --- | --- |
| `GET /v1/sessions/{session}/plugin-tabs` | A `PageTabRow` for each page tab of the plugins the conversation's agent carries, after the A2UI tabs. Its `links` are the schemes of links that open it: `science-entry://<place>` in a message, a file or a chart opens the tab, which gets `<place>` as its `locator`, or as `clio/focus` when it is open |
| `GET /v1/plugin-tabs?workspace_id=&agent_ref=&add=&remove=` | The same for a new conversation, by the agent chosen for it, as `GET /v1/commands` lists its commands. `needs_conversation` says that the tab starts with the first message: one an MCP server fills, and one of a plugin whose class lists a capability of `clio.host.WAITS_FOR_CONVERSATION` (`session`, `calls`, `tasks`). A page that follows the answer or has CLIO listen does not wait |
| `GET /v1/plugin-pages` | A `PageTabRow` with `placement: "primary"`, and `page`, `plugin_ref` and `context_session_id` as in every row there. `POST .../open` answers it with its context and no surfaces; the view is then opened in that context |
| `GET /v1/workspaces/{workspace}/views/viewers` | The `ViewerList`: every viewer of the installed and trusted plugins |
| The same with one of `path`, `artifact` and `version`, or `resource` | The viewers that fit that file, in the order of **Open with**, and `file_type`, `viewer`, `why` and `open_with`. The app says with `clio_viewer=true` that it has a viewer of its own, and with `declined`, once for each, which viewers answered `clio/unsupported` |
| `PUT /v1/workspaces/{workspace}/views/viewers/choice` | Takes `{file_type, viewer}`; `viewer: null` clears the choice. Answers the new `ViewerList` |
| `POST /v1/data-sources/table-query` | The rows behind an address of a plugin's own (`study://…/measurements`), for a chart, table or map. The body is that of an artifact's table query with `uri` and `session_id`. The plugin's tab names the data function in `sources`; it is asked each time, and views read again on `plugin.record` and `call.view_rows`. Refusals: `data_source_unknown`, `data_source_failed`. No rows yet: `empty: "data_source_empty"` |

A tab or page opens in a conversation whose agent carries the plugin, and ends when it is taken
out. Before the first message a tab opens without one (`session_id: null`), for the workspace, of
any installed and trusted plugin; `view_needs_conversation` refuses one that needs it. There it
may follow the answer, of which there is none yet, and have CLIO listen: what the person says is
sent as the first message, which makes the conversation. The app
gives the tabs open in a new conversation to the one the first message makes, and opens each
again for it: the page is loaded anew, in the conversation. A plugin's id names its views, so one plugin has each id for viewers: CLIO's own
comes before one from another marketplace.

`POST /v1/workspaces/{workspace}/views/openings` takes a `ViewOpeningRequest`
(`{engine, view, placement, session_id, file}`) and answers a `ViewOpening`, or one of
`ViewOpeningRefusal`:

```json
{"id": "q3X0f2m7Lk9_ZpR-1vBcD4eH", "frame": "/v1/views/q3X0f2m7Lk9_ZpR-1vBcD4eH/frame",
 "lease_seconds": 90, "containment": "contained", "view": "cad/model", "placement": "viewer", "title": "3D",
 "plugin_title": "CAD", "plugin_version": "0.2.0", "scope": "workspace",
 "workspace_id": "ws_1", "session_id": null,
 "file": {"name": "bracket.step", "media_type": "model/step", "size": 48211, "version": "sha256:9f2c"},
 "companions": [], "network": [], "approved": [], "off": [{"request": "tools/call", "reason": "no_conversation"}]}
```

**The engine, and how well it holds a page.** The app says which engine it is in the request
(`engine: {name, version}`; the desktop app asks its `view_engine` command), and the opening
answers `containment`. An opening is never refused for it: the person's trust decides, and the
plugin's card says what the level means when they give it.

| Level | A page can | A page cannot |
| --- | --- | --- |
| `contained` | Load its plugin's files; reach the hosts its plugin declared and those the person approved, on the internet, their network or this computer; ask CLIO through the bridge | Reach any other host in any way tried; read or change anything through CLIO's service; read CLIO's window or storage; leave its frame |
| `requests_only` | The same, and open a connection to any host, by a peer connection or one made ahead of time | The same requests, calls, reads and navigation as above |

A bare connection is not only a sign of contact. The name it looks up, and a peer connection's
packets, carry a little data each, so a page that repeats them can send data out slowly. The
table of proven engines is `gact/views/containment.py`; an engine it does not have is
`requests_only`.

**A host the plugin did not declare.** The engine blocks it and reports it to
`POST /v1/views/{opening}/report`. The server reads the host from the report and asks the
person. In a conversation, or a left-bar page's context session, that is a permission request
(tool `plugin_view_host`, answers `allow` and `deny`, `consent.scope` `plugin_host`), whose
`asked_by` names the view: the app shows it above that view too, and one answer is enough. Without
one, it is an event on `GET /v1/events`:

| Event | Payload | The app |
| --- | --- | --- |
| `view.host.requested` | `{opening, plugin, plugin_title, title, host, place, needs_https, method, sign_in}` | Asks, and posts `{host, method, sign_in, allow}` to `/v1/workspaces/{workspace}/views/openings/{opening}/hosts` |
| `view.host.settled` | `{opening, host, method, sign_in}` | Takes the question away |
| `view.changed` | `{opening, file, companions, follows}` | See "How bytes travel" |
| `view.reload` | `{opening, approved}` | Loads the opening's frame again. Sent in every case after a yes |

A yes is kept with the plugin's trust and goes when the plugin is removed. A no holds for that
plugin in that conversation, or workspace, while the server runs. One question per host and
plugin, three open at once. `reachable_hosts` (`gact/views/hosts.py`) is declared plus
approved, for the page and the worker alike, and leaves CLIO's own service out.

This computer and the person's network are asked about like any other host; `place` says which
it is. They are reached with or without TLS, a host on the internet over TLS only. No question
is asked for an address on the internet without TLS, for IPv6, for a host one of the person's
network rules denies, or for a navigation: a host is never a frame, and a page opens an address
with `clio/link`.

*A data function's request.* `method` and `sign_in` are empty for a host a page tried. A data
function reads from the hosts on its plugin's card: `network` and those of the sign-ins. Another
host, or another method than `GET` and `HEAD` (`method`, such as `POST`), is one question with
all that applies. `sign_in` (the connection's id) is only there for a plugin that was trusted with
nobody there: its card was never read, so the person's sign-in at an endpoint they did not
connect is asked about. The function waits
for the answer, and that time does not count against its 60 seconds; the frame is not loaded
again. The answer repeats `method` and `sign_in`, which tell two questions about one host apart.
In a conversation the permission's `consent` and arguments have them when they apply. A yes is
kept as `approved_methods` (`POST api.example.org`) and `approved_sign_ins` (`ndp
ndp.example.org`) beside `approved_hosts`: in the rows of `GET /v1/plugins/mine`, and withdrawn
with `DELETE /v1/plugins/approved-hosts?ref=&host=&method=` or `&sign_in=`, which answers the three
lists.

**What a plugin may reach on this computer.** `view.access.requested` also asks for a sign-in (see
"Which host, and what it holds"). Two things are asked about: a plugin nothing can
confine any more (the person trusted it where a sandbox held its process, and there is none now),
and a file outside the workspace that the open one names (below). In a conversation each is a
permission request, `plugin_own_access` or `plugin_view_file`. For a view with no conversation it
is an event on `GET /v1/events`, with `file` empty for the first:

| Event | Payload | The app |
| --- | --- | --- |
| `view.access.requested` | `{opening, plugin, plugin_title, title, file, capability, marketplace, sign_in, lacks}` | Asks above the view, and posts `{allow, file, capability, sign_in}` to `/v1/workspaces/{workspace}/views/openings/{opening}/access` (204; 404 `not_found` when that is not asked) |
| `view.access.settled` | `{opening}` | Takes the question away |

The question about its own access says what the permission request says, by `lacks` (also in the
request's `consent`). With `sandbox` this computer has no sandbox that can confine the plugin now.
With `network` the sandbox keeps it from their keys and CLIO's records, but not off the network
(Windows' restricted accounts). Either way, if they allow it, it may run without one too: its code can read and change anything they can,
their keys and CLIO's own files included, and go online anywhere. A yes is kept with the
plugin's trust. A no holds for that plugin in that workspace while the server runs, and the page
reads `plugin_failed`. The data function waits for the answer. The golden files are
`access-requested.json`, `access-settled.json` and `access-answer.json`.

**A file the open one names.** `host.file.linked(target, beside=, ask=)`
(`plugin_host/linked.py`) gives a data function the path of a file that the open one, or a linked
one (`beside`), names: an external link, or the source of a virtual dataset.

| The file is | Answer |
| --- | --- |
| In the workspace, or in the folder of an open workspace file | Its path, with no question |
| CLIO's own, a stored sign-in or one of the person's keys | `path_outside`, never asked |
| Elsewhere | The person is asked, once for each file; with `ask=False`, `path_outside`. In a run with nobody there `trust.unattended` answers |
| Not there | `file_unavailable` |

An answer holds for the plugin in that conversation, or workspace, while the server runs: it is
no lasting trust, so there is nothing to withdraw. Where `sandbox.strict_reads` applies, the
process reads only the workspace and the open files, so nothing beyond them is asked about. The
fence itself keeps the plugin's process out of the second row.

*Whose computer.* A page runs where CLIO is shown, so its `localhost` is the person's computer.
The plugin's worker runs where the agent runs, so its `localhost` is that machine. With a
remote agent these differ, and one approval covers both.

*CLIO itself stays closed.* No declaration or approval lets a page reach CLIO's own service:
the port the server listens on and the one the app reached it by, on this computer, on the
machine's own addresses and on the names in `gact.allowed_hosts` (`is_clio`). It is not asked
about; the log says `outcome=clio_itself`. A host the page may reach
can redirect it there, though: a browser ignores the path in a policy after a redirect.
Chromium stops that; in WebKitGTK the request arrives, and the origin guard refuses it. It
refuses a request without a token from a document with no origin, and an image, style or script
embedded from another site. With a bearer token configured a page has no token to send.

*CLIO open over HTTPS* (a remote agent's web app). A browser keeps an HTTPS page from plain
HTTP. It makes an exception for this computer (Safari has not always), and none for the
network, so there a yes to `http://10.0.0.5` does not help until that service has HTTPS. The
question says so: `needs_https` in the event and in the permission's arguments. The desktop app is
not affected: it reaches a remote agent through a forward on this computer. Chromium may also
ask, or refuse, before a page from another computer reaches this one (local network access);
that is not proven here.

### A view in an exported conversation

An export keeps each page tab of the conversation, and each file a plugin's viewer shows: the
artifacts the conversation made or used, and the files a viewer showed in it since the app started.

| Contract | Where |
| --- | --- |
| `for_export` of `ViewOpeningRequest`, `ViewOffReason.saved_copy`, `OpenView.loaded` | `gact/views/contract.py`, `protocol.py`, `openings.py` |
| `with_saved_views` | `gact/session_export_views.py` |
| `SavedView`, `UnsavedView`, `ViewKeeper` | gact-tui `packages/core/src/v3/session-export-snapshot.ts` |
| `viewKeeper`, which has the pages draw | gact-tui `web/src/lib/session-export/view-keeper.ts` |
| `savedPageStart`, `saved-page-frame.js`, `SavedViewTransport` | the same folder: a page without CLIO |

- **Making it.** The app opens each view once more with `for_export` and draws it where nobody sees
  it, from the settings the person's own showing kept. The answers of its data functions and its
  file reads are written down until it is quiet. In such an opening `tools/call`, `clio/state`,
  `clio/selection`, `clio/draft`, `clio/answer`, `clio/listen`, `clio/a2ui/action`,
  `clio/file/propose` and `clio/media` are off with `saved_copy`, there as in the export, so a page
  that asks `view.offers(...)` draws the same in both. Nobody is asked about a host it tries.
- **What is in it.** The files the page loaded, and no more of the plugin or the kit; views of one
  plugin share them. The reads are in the snapshot like all others, so what is rewound, omitted or
  redacted there is in them too. With documents omitted, no view of one is kept.
- **Limits.** 32 MiB for what one view reads, 128 MiB and 40 views for an export. A view that is not
  kept says why where it would be. A page that reads nothing until the person says so, such as the 3D
  viewer above 8 MB, gets the whole file, up to the same 32 MiB.
- **Showing it.** The page runs again, so a part can be turned and a table scrolled, over the
  recorded answers. A line above it says that it is a saved copy and from when. What was not asked
  for then is answered with `not_found` and a sentence for the person.
- **The frame.** An export opens from `file://`, where a frame can load no file beside it. The page
  is a `srcdoc` frame with `sandbox="allow-scripts"`. It inherits the export's own policy, which has
  no address in it, plus a nonce for the frame's first script and `blob:` for the page's modules,
  only in an export that has views. Its files come in one message and become `blob:` addresses; an
  import map joins the modules. A page reads its files by address as ever: relative ones,
  `import.meta.url`, `fetch`, `importScripts` in a worker it starts from a blob.
- **What holds it.** Proven from `file://` in Chromium and WebKitGTK: no request, script, image,
  frame, navigation or `file:` read leaves it, and it reads nothing of the export around it.
  Chromium has no policy for a peer connection in a file, so there a page that is made to can open
  one, as in a `requests_only` view.

### Sound, live connections, the microphone and the answer

**Sound and video need no permission.** Every page may play them, show its video on the whole screen, or
in a small window (`FRAME_ALLOWS` in `gact/views/frame_document.py`; the app's frame passes on the
same). Nothing is listed, and no card says so. When sound may start is the browser's rule: Chromium
starts it once the person has used the app, and WebKit, and so probably Safari, only after they have
pressed inside that page. So a page calls `play()`, catches the refusal, and shows a button that starts
it (for an `AudioContext`, which stays `suspended`, the button calls `resume()`).

**A Copy button needs none either, and Paste has no button.** `navigator.clipboard.writeText` works in
the moments after the person clicked or typed in the page, and the browser refuses it at any other
time (measured in Chromium: refused at load and 8 seconds after a click). A hostile page can use such a
click to put other text in the clipboard than the person meant to copy, such as a command they then
paste into a terminal. It could before: `document.execCommand('copy')` is under no policy. It learns
nothing by it and sends nothing out. Reading would give it whatever the person copied last in any
program, a password included, so no frame allows it, nothing asks for it, and no setting opens it:
Ctrl+V in the page gives the page what the person pastes, and that is the way.

**What is listed, or asked for** (`gact/views/capabilities.py`). `clio.host.FOR_PAGES` are the members of
`Capability` for a plugin's pages; they are no attribute of `PluginHost`. The class lists them in
`capabilities`, beside `network`, and each is a `uses` line of the card.

| `Capability` | What the page gets |
| --- | --- |
| `live_connections` | WebRTC, for audio, video and data. Neither header can hold one to `network`, so the card says that it reaches any computer. The page's headers get `webrtc 'allow'` and `;webrtc=allow` after the `Connection-Allowlist`, and the opening is `requests_only` |
| `microphone`, `camera` | `clio/media`. No browser gives either to a page, which has no origin, so CLIO opens it and passes on what it gives |
| `answer`, `thinking` | `clio/answer`: the text the agent writes, and its visible thinking. Never a tool's call or result: those need `calls`, in a data function |
| `send_messages` | What the person said to `clio/listen` is sent as their message |
| `save_changes` | `clio/file/save`: what the person changes in a viewer is saved without their Save |

A page that needs one its plugin does not list is not refused: the person is asked. The app calls `POST
.../views/openings/{opening}/capabilities/{capability}`, which answers `{allowed}` once they have. In a
conversation it is a permission request (`plugin_view_capability`, `consent.scope`
`plugin_capability`); without one, `view.access.requested` with `capability`. `trust.unattended`
answers where nobody is there (`TrustAbout.capability`). A yes is kept with the plugin's trust as
`approved_capabilities`, and taken back with `DELETE /v1/plugins/approved-hosts?ref=&capability=`. A
no holds for that plugin in that conversation or workspace while the server runs. A yes to
`live_connections` sends `view.reload`, because the page has its policy from when it was loaded.
`send_messages` is not asked about by itself: without it the words wait in the message box.

`allowed` of the opening, of `view.reload` and of the page's context is what holds now. The app has a
row above the page, in words, with a switch for the microphone, the camera, `send_messages` and `save_changes`. A switch
is kept on the device for that view, and turning one off ends what runs at once, with no reload.

**The answer as it is written.** The app passes on what its live stream gives, with one message for
each frame it draws. While a page follows, the stream stays open when the window is behind another.
Measured in `journey-voice-tab`,
from the time the server gave the delta to the time the page had it: a median of 18 ms and at most 62
ms over 348 deltas. On the same 4-core machine at a load average of 20, each delta took a median of
148 ms, at most 433 ms.

**Listening.** `clio/listen` starts the dictation of the conversation's own message box, so the words, the
engine, its set-up and its errors are the ones the person knows. While it runs, the app shows above the
page that it listens, with the level meter, the time, Discard and Done. With `untilPause` it is over 1.8
seconds after the last new word. The page never has the microphone or the words. Where dictation is not set
up it fails with `unavailable`, and the view goes back beside the conversation, where the message box
has the set-up.

**The kit.** `allow`, `media`, `followAnswer`, `listen`, `stopListening`, `enlarge` and `talkButton`. As it
loads, it also has `navigator.mediaDevices.getUserMedia` answer with what CLIO opens, and asks for
`live_connections` when a page or a library makes an `RTCPeerConnection`, so a library needs no change.
A track cloned from the microphone's does not end CLIO's capture; stopping the first one does.

**Lease.** `POST .../openings/{opening}/renew` gives another `lease_seconds`; `DELETE
.../openings/{opening}` closes, and closing twice is no fault. Every other route of an opening
that has ended answers 404 `view_closed`.

**One `network` list.** A plugin's pages and its worker share it. The card has one "Goes
online to" line, and a page can pass anything to its worker through a data function, so two
lists would promise a separation that does not exist.

**What is off** (`requests_off`). Everything else is always on, Save included, because the
person presses it.

| Request | Conversation | Left-bar page | No conversation |
| --- | --- | --- | --- |
| `clio/state`, `clio/selection`, `clio/draft` | on | off | off |
| `clio/answer`, `clio/listen` | on | off | off, but on for a tab of a new conversation: nothing to follow yet, and what is said becomes its first message |
| `tools/call`, `clio/a2ui/action` | on, when it has the plugin | on, in the page's own context session | off |
| `clio/file/propose` | a viewer with `edits`, on a file CLIO may write | off | as in a conversation |
| `clio/file/save` | the same, and not on a kept version or an attached file | off | as in a conversation |

Without a conversation the agent does not look at the view and region comments are not
offered. Records and data functions then have the workspace as their scope.

**What a data function may read.** Its plugin's own records, the file its viewer has open and the
plugin's scratch folder, which it may write too (`clio.host.FREE_FOR_DATA`), and of the other capabilities those its class lists, of each the
methods of `READ_ONLY`. A use of one that is not listed is `capability_not_listed`. So the card says
"Can see" only for what a class lists: a plugin with `Capability.records` alone keeps records of its
own and reads nothing of the conversation.

### Which viewer opens a file

The first that applies:

1. What the person picked for the file type, while that viewer fits. A viewer CLIO made for them is
   picked by accepting its card (below).
2. CLIO's default: a viewer flagged `default` from CLIO's own origins (`hdf5`, `cad`), then the viewer
   the app itself has (PDF, image, table).
3. Another viewer from CLIO's own origins, by marketplace, plugin and view id.
4. Text.

**A viewer CLIO made** (`gact/views/made_viewers.py`) is there because the person asked for it, so
accepting its card picks it for each type of file that opened as plain text. For a type that has a
viewer, the app's own (`app-viewers.json`: the server's list, to which `clioViewerOf` is held) or a
plugin's that opens it, the card has an unticked choice, and without it the viewer stays under **Open
with**. The question has the types in `opens`, a row being `{file_type, view, title, now, now_title}` with
`now` one of `text`, `clio` and `plugin`; only what a new version adds is there. The answer's `input` has
the ticked ones, `{"opens": [".csv"]}`, and `POST .../mine/accept` takes the same. The types are those a
pattern names whole (`*.scan`, `POSCAR`); a narrower one picks nothing. A plugin from a marketplace and a
file the person saved keep the rule above.

The pick is kept with the plugin (`opens` of its place's record; `opens` of a row of `GET
/v1/plugins/mine` and of `files` in `session.updated`). So it holds where the plugin applies, moves
with it and goes with it: `choices` of a `ViewerList` has it for the conversations that have the
plugin, over what was picked before, and the last one accepted wins. Picking something else for the
type under **Open with** in such a conversation ends it. An open file changes to the viewer when
the list is read again, which `plugins.updated` has the app do.

A viewer of a plugin that applies only in some conversations (`applies_to: here`) is listed for
those alone: `GET .../views/viewers?session_id=` and `PUT .../views/viewers/choice?session_id=` take
the conversation the file is opened from. Its page in the left bar, where it has one, belongs to no
conversation and stays.

A type whose viewer is a plugin of the default marketplace (`VIEWED_BY_PLUGIN` in the app) is not
opened as text where that plugin is missing: the app says "Install HDF5 to view this file"
(3D files: "Install Parametric CAD"), and
its button installs the default marketplace again.

CLIO's own origins are what ships with CLIO and its pinned default marketplace. Every other
plugin, and any plugin set to "Only when I pick it", is listed under **Open with** and opens
nothing until it is picked. A project's plugin is listed only in its workspace. A viewer that
answered `clio/unsupported` is left out for that file.

A choice is kept per `file_type_key`: `.step`, `.tar.gz`, or the whole name of a file without
an extension. The server keeps it for the person, in the user `config.yaml` under
`gact.views.viewer_for`, read as one mapping because its keys have dots. The table of cases
is `viewer-selection.json`.

## What `@` can name

A plugin's class lists `mentions = [Mention(...)]` (`src/clio/mentions.py`): a kind of thing of its
own, or with `files` the places inside files of those types (`@run.h5::/entry/data`). Both are
answered by two of its data functions (`@view_data`), so they run where a page's do: in the plugin's
process, with its packages and its read access, stopped when the request goes. The server's side is
`gact/mentions.py`.

| Function | Its `request` | Gives | Seconds |
| --- | --- | --- | --- |
| `find` | `{"text"}`: what was typed after `@`, or after `::` | A list of `{"id", "title"?, "detail"?, "inside"?}`, best first; 1,000 at most | 10 |
| `describe` | `{"id"}`: what was picked | `{"text", "title"?, "file"?}`; 4,000 characters of `text`; `file` is a path in the workspace | 20 |

- With `files`, `host.file` is the file, and text and id are a place in it: a path that starts with `/`.
- Starting the plugin's process and installing its packages does not count in the seconds.
- They never ask the person (`HostScope.asks` is false): a host the card does not have is
  `host_not_allowed`, a linked file elsewhere `path_outside`, a plugin nothing can confine is refused.
- *Where one is there.* Places in files follow the rule of viewers: every accepted plugin that
  applies, CLIO's own first when two name a type. A kind of its own is there where the
  conversation's agent carries the plugin, as its tabs are.

| Route | Answers |
| --- | --- |
| `GET /v1/workspaces/{ws}/mentions?session_id=` | `{mentions: [{id, plugin, plugin_title, title, titles, icon, files}]}`, `id` being `<plugin>/<mention>` |
| `GET .../references?session_id=&mention=<id>&q=` | What `find` gave, as references of the kind `plugin_item` |
| `GET .../references?session_id=&q=run.h5::/entry/da` | The same for places, of the kind `workspace_file`; `navigation` has `path`, `locator`, and `inside` when more is below |

A failure is no error of the route: `references` is empty and `degradations` has
`{reason, detail, mention, plugin_title}`, `reason` being `mention_failed`, `mention_timed_out` or
`mention_unknown`. The app shows it as a line of the menu.

**On a message.** A `context_ref` with `ref_kind: "plugin_item"` and
`ref_id: "<plugin>/<mention>/<item>"` (clio-schemas `ContextReferenceKind`), or `workspace_file` with
`ref_id: "run.h5::/entry/data"`. The server asks `describe` once, as the message is accepted, and
keeps the answer in the part (`metadata.context_reference.delivery.described`): the turn, a retry and
the transcript read that, and the plugin is not asked again. What cannot be described is refused with
422 `context_ref_invalid` and the plugin's words.

CLIO's own use it like any other: `hdf5` for its files. A flow, a workflow and a subagent are not
mentions but summonses (`gact/summon.py`): naming one asks for it to be started, so a deny rule
refuses it at send, the person is recorded as its starter, and the answer says whether it started.

## Trust with nobody there

One rule, `gact/unattended_trust.py`, for every question of trust in a plugin (`TrustAbout`) in
a script's run and in a conversation on `bypass`. `docs/PERMISSIONS.md` has the table of questions.

| Contract | Shape |
| --- | --- |
| The setting | `trust.unattended`: `"accept"` (default), `"refuse"` or `"ask"`. A session setting like the others: `settings` of `POST /v1/sessions`; `GET` and `PATCH /v1/sessions/{sid}/settings` (`settings["trust.unattended"] = {value, source}`, `source` is `session`, `server` or `managed`, and `null` clears it). It can change while a turn runs. `GET /v1/session-settings` has it for a new session |
| Its name in Python | `clio.UnattendedTrust`; the run setting is `unattended_trust` |
| A refused value | 422 `session_setting_invalid`; 422 `session_setting_locked` when a managed policy has it |
| What was answered | `GET /v1/sessions/{sid}/unattended-answers`: `{session_id, root_session_id, setting, nobody_there, answers}`. `nobody_there` is `unattended_no_person`, `approval_mode_bypass` or empty. A row of `answers`: `{about, subject, question, plugin, hook, answer, reason, session_id, at, last_at, times}` |
| The same in the session | `metadata.unattended_answers` of the root session; a client cannot set it |
| The trace | `trust.answered_unattended`, once for each row |
| What the agent reads of a refusal | It starts with `unattended_trust_refused` |

The app shows the setting where a conversation's approval mode is chosen, since it says what
"accept everything" does with questions of trust. It is the default for a question that says
nothing of its own. `hook.ask(always=True)` asks on `bypass` too, where a person can be reached,
and `unattended=Unattended.deny` refuses in a script's run. Neither makes an answer looser, and
`refuse` or a managed policy's value holds over both. A `hooks.json` answer says the same with
`"always": true` and `"unattended": "deny"`.

A caller that asks the person passes `trust_question: True` in the card it gives the gate. The
gate then waits also in a script's run, where any other question is refused at once.

## Hooks and the host

| Contract | Where |
| --- | --- |
| Points (`On`), events, actions, `HookSpec`, `@hook`, `ModelView`, the fixed words | `src/clio/hooks/` |
| `PluginHost`: a protocol per capability, its value types, `Capability`, `HostError` | `src/clio/host.py` |
| `@command` and what a command returns | `src/clio/commands.py` |
| `run_hook`, `FakeHost` | `src/clio/testing.py` (`_fake_host.py`) |
| The rules both hosts share: records, access, guards | `src/clio/_host_records.py`, `_host_rules.py` |
| `host_for`, `serve_host_call`, `RemoteHost` | `src/clio_agent/plugin_host/` |
| The table of points | `src/clio_agent/hooks/_points.py` |
| Events, actions and view operations as JSON; released return forms; how several hooks come together | `src/clio_agent/hooks/_events.py`, `_actions.py`, `_view.py` |
| `HookDispatcher.fire`, `HookOutcome`, `HookRecord`, `HookFailure` | `src/clio_agent/hooks/_outcome.py` |
| Messages between the server and a plugin's process | `src/clio_agent/hooks/_worker_messages.py` |

All of it needs the standard library and pydantic only, and `clio.hooks` and `clio.host` not
even pydantic. `tests/test_gact/test_hook_contract.py` loads it in a process with nothing
else and runs a hook there.

### Names

- `host.session.flows()` gives the flows the conversation's agent has, of every plugin: `FlowInfo`
  with `id`, `plugin`, `description` and `shape`, the author's drawing of the steps.
- `clio.Question` (what a set-up asks for) and `clio.Artifact` (a file of a finished run) keep
  their names. `host.questions.ask` takes its question as plain arguments and returns an
  `Answer`; an artifact of the host is an `ArtifactVersion`. The action `hook.answer` makes is
  `StandIn`, because `Answer` is the person's.
- The module of `@command` is `clio.commands`. A module `clio/command.py` would take the place
  of the decorator as `clio.command` once anything had imported it.
- `On.tool_batch` stays a member. A hook on it runs at `step_end` (`RENAMED`), and its event
  is a `StepEndEvent` whose `event` is `PostToolBatch`.

### Events

- Each point has one frozen class, and all are a `HookEvent`, so an old annotation still holds.
- `ev.payload` is not stored: it is made from the typed fields, in the form released hooks
  read. The JSON of an event does not carry it.
- `hook.change(x=...)` replaces the field the table names (`HookPoint.changes`): `text` is
  `prompt` on `prompt_submit`, `result` is `output` on `tool_result`. `changed(event, change)`
  is the one place that does it and checks the value. `params` are added to those there are;
  everything else takes the old value's place.
- `stop` does not fire when the person stopped the turn.

### The points of a turn and a conversation

| Point | Fired in | What its caller does with it |
| --- | --- | --- |
| `prompt_submit` | `hooks/user_prompt.py`: `admitted` before a message is accepted, `run_user_prompt_submit` as the turn of any other text begins | A refusal is `403 hook_denied`. What the hooks made of the message is its `metadata.hook_prompt`: `typed` when the text was changed, `by` (names), `context`, `question`, `answer`. A message with a `question` or an `answer` is held (`waits_for_own_turn`) until no turn runs |
| `prompt_expansion` | `gact/user_command_turn.py` | As above; then `prompt_submit`, without `change` |
| `turn_start` | `hooks/turn_start.py`, on the built agent before its loop | Sections and left-out tools by the setting `hooks.turn_start`; what the model was told is kept under `hook_waiting.turn_start` of the conversation |
| `step_end` | `hooks/step_end.py`, from the agent's loop | `finish` before `compact`; the notice `hook_turn_finished` |
| `turn_settled` | `hooks/turn_settled.py`, the last publication step | A follow-up is an input of the kind `hook` with `plugin_follow_up` (the behavior's name) and `plugin_turns` |
| `pre_compact`, `post_compact` | `hooks/compaction.py` | Before `compaction.started`; a refusal by itself is the skip `hook_denied` |
| `subagent_start`, `subagent_stop` | `hooks/subagents.py`, in the conversation that gives the work out | A changed answer is the result's `answer` and its only `response_parts`, with `changed_by` |
| `session_fork` | `hooks/lifecycle.py` | Before the conversation is held for the change |

A question where neither a call nor a message can wait (`session_fork`, `subagent_start`, too many
turns of plugins) goes through `HostQuestions` (`hooks/_conversation.py`). What a behavior did to
a turn is said in it by a notice: `hook_prompt_changed`, `hook_prompt_answered`,
`hook_turn_finished`, `hook_follow_up`.

### The view

- Every part has the `id` of its context record; the texts, thoughts and media of one record
  share it. A part of a request that is not in the context gets an id of the server's own.
- What a hook gives back, and what the trace keeps, is `view.changes`: the operations. The
  server makes them again on its own view and then on the provider's request, addressed by
  record id, kind and position. So a picture's bytes and a provider's signatures never leave
  the server, and `MediaPart` holds no content.
- A thought whose text was changed has `signed=False`: the server must not send the provider's
  proof with it, and leaves the thought out where the provider takes no unsigned one.
- A dropped call takes its result along, and the reverse. What is left of a reply that is only
  thoughts or empty text goes too. A request that would be empty, or would start or end with
  a reply when the original did not, is a `ViewError` (`hook_change_invalid`).

### Which host, and what it holds

- `host_for(plugin, None, conversation, call=, turn=, part=)` makes the host of one run and
  reads stores: not on the event loop. A plugin's process has a `RemoteHost`; the server
  answers each `HostCall` with `serve_host_call(host, message)`.
- `host.tools` is there while the agent works, so not at `stop`. The call is the plugin's
  (`CallOrigin.plugin`): its own behaviors do not see it and the agent is not told of it.
- `host.web.request(url, sign_in="ndp")` uses a sign-in of the class's `sign_ins`:
  `SignIn("ndp", connection=Connection.ndp, hosts=[...])` for a connection the person saved, or
  `SignIn("tracker", title="Tracker API key", hosts=[...])` for a secret they give this plugin.
  The manifest key is `sign_ins`, the part a `SignInPart`, the card's line a `SignInLine`. The
  server attaches it (`plugin_host/web.py`) for those hosts only and takes it out of the answer.
  A host nobody declared is asked about at once and looked up only after the yes; CLIO's own
  service is never reached.
- A `connection` goes only to its own service (`providers/api_hosts.py`, from the catalogs CLIO
  has): another host is a finding when the plugin is read, and refused when it asks. The
  endpoints of `ndp` are the person's: one they connected in CLIO, or one they read on the
  card and trusted. Accepting the card approved it, so its first use asks nothing.
- A tool marked read-only sends `GET` and `HEAD` by itself. So does a data function, only when the class lists `Capability.web`; the card's line says so
  (`views`). Anything beyond that is asked about (`plugin_host/reach.py`).
- `plugins/plugin_secrets.py` holds what a person gives one plugin, by marketplace, plugin and
  name: `plugin_secret`, `set_plugin_secret`, `forget_plugin_secrets`. `GET /v1/plugins/
  {marketplace}/{plugin}/sign-ins` gives each with its `SignInState`; `PUT .../{name}` with
  `{"secret"}` keeps one. A script's `check` lists what is missing. The review of a plugin has
  its `cards`, each with its sign-ins.
- *A sign-in that is not there* (`plugin_host/key_question.py`) is asked for once, and the request
  waits. A data function of a view on screen asks above it, in a conversation too:
  `view.access.requested` with `marketplace` and `sign_in`, a row of `.../sign-ins`. Other code
  asks with a permission request, tool `plugin_sign_in`, whose input is `{marketplace, plugin,
  plugin_title, view, sign_in}`. The key goes to the `PUT` above and nowhere else, which answers
  every question that waits for it: no question, answer, event, record or log has the value. A
  saved connection is answered with `allow` once the person signed in. Without one it is
  `sign_in_missing`, "no key was given". A no holds for the rest of the turn, or while the view is
  open; the app then keeps a line above the view with the same field. In a script's run it fails at
  once, unless `trust.unattended` is `ask`.
- The `timeout` of `host.web.request` is for the hosts: what a person takes to answer is not in it.
- A manifest that states other `sign_ins`, `network` or `capabilities` changes the digest a
  person trusted, so it is asked about again.

### Actions

`HookPoint.actions` says which a point takes. Several at once: `PASSES` (shape, then judge)
and `MERGES` (chained, ends the pass, last wins, collected, joined).

| A hook written before the actions returns | It means |
| --- | --- |
| `None`, `hook.allow()`, `{"decision": "allow"}` | `Allow` |
| `hook.allow(text)`, `additional_context`, `additionalContext` | `Add(text)` |
| `hook.deny(reason)`, `"decision": "deny"`, exit code 2, a raised `PermissionError` | `Deny(reason)`; on `tool_result`, `Add(reason, objection=True)`, since the result stands |
| `deny` with context where the point takes no `add` (`stop`) | `Deny`, with the context after the reason |
| `"decision": "ask"` with `reason` | `Ask(reason)` |
| `"decision": "defer"` with `reason` | `Defer(reason)`, from `hooks.json` only |
| `"decision": "modify"` with `input` | `Change(arguments=input)` |
| `"decision": "synthesize"` with `result` | `StandIn(result)` |
| `hook.replace(output)`, `output`, `answer`, `updatedToolOutput`, `updatedAnswer` | `Change(result=output)`; on `answer`, `Revise(output, reason)` |
| `note`; `check: {passed, text}` | `Note(note)`; `Check(passed, text)` |
| `"decision": "synthesize"` with `llm_response` on `before_model` | `StandIn(its text)` |
| `llm_response` on `after_model` | `Change(text=its text)` |
| `"decision": "modify"` with `model_override` | `Route(model_override)` |
| `"decision": "modify"` with `request_patch: {messages, params}` | `Change(view=..., params=...)`; `messages` that match the view's one by one set their texts, any other list takes the place of the conversation |
| an unknown decision, `modify` or `synthesize` without its value, or a value with another decision | `hook_result_invalid` |
| `systemMessage` | nothing: no code ever read it |

`hook.allow`, `hook.deny` and `hook.replace` still make these mappings, because the engine in
`gact/hooks/` reads nothing else. `read_returned` reads both forms.

A Python hook with no `may` has `released_powers(point)`. It then answers what it always could,
and at points where a refusal had no effect before (`subagent_start`, `pre_compact`) it has one.

### The question card

A call has one card, whatever the number of hooks that ask. It is a permission row
(`permission.requested`, `GET /v1/permissions`, the payload of `GET /v1/interactions`), and
`tests/fixtures/hook_question/card.json` is its `hook` object:

| Field of the row | Meaning |
| --- | --- |
| `summary` | The questions as text, for a client that knows nothing below |
| `tool_call.input` | The arguments the call would run with |
| `actions` | `allow`, `deny` |
| `hook.questions[]` | One for each hook that asks: `hook` (its id; `<id>#2` for a second question of the same hook), `plugin`, `title`, `question`, `options`, and `approves`, the options that mean yes. A question without options of its own has `Yes` and `No`. |
| `hook.changed`, `hook.original_input` | Hooks changed the call: the arguments before |
| `hook.answered`, `hook.result` | A hook answered in the tool's place: what the agent would read |
| `hook.changed_by[]` | Who did: `hook`, `plugin`, `title`, `did` (`change` or `answer`) |
| `hook.ids` | The ids of the hooks that ask |
| `replaced_by` | On any card: `{plugin, tool}`, the plugin's tool that runs under this name |

`POST /v1/permissions/{id}` takes `choices`, the answer to each question by its hook's id, and
`answer`, the comment. With `choices` the `action` may be left out: `allow` when every answer means
yes, else `deny`. Without them, `allow` is the first answer of each question that means yes, so two
buttons still work. `invalid_choice` (422): an answer the card does not offer, a question left
open, or an `action` that says something else. `POST /v1/interactions/...` takes `choices` in its
`metadata`. The card of a deferred call has the same `hook` object.

The agent reads the answer that was chosen, and the comment. `GateDecision.answers` has both for
the caller of the gate.

### The call's record

`gact/call_ledger.py` is what writes it. The `tool_call` part, and `tool.call.started`, show the
arguments that ran. Their metadata (the payload) says how they came to be:

| Key | Meaning |
| --- | --- |
| `original_input` | The arguments as they were first written, when something changed them |
| `changed_by` | Ids of the hooks that changed or answered the call, in order; `person` for a person who approved a deferred call with a change of their own |
| `hooks[]` | `hook`, `plugin`, `title`, `returned`, `applied`, and where there is one: `before` and `after` by field, `failure`, `message`, `mode` when it was only watched |
| `answers[]` | `by` (`person`, `reviewer`, `policy`), `action`, `about` (`call`, `hook`, `folder_access`, ...), `comment`, `reason` of one nobody gave, and `choices[]`: `hook`, `question`, `choice` |
| `replaced_by` | `{plugin, tool}` |

An answer that came while the call ran (a script's approval) is on the `tool_result` part.

- A change is checked against the tool's schema as part of the hook's run. One the tool cannot
  take is `hook_change_invalid`: it is not made, the call goes on as it was, and the agent is told.
  With `fail_closed` the call is refused.
- `tool_result` fires once for every call that ran or was answered: a raised error with its text,
  a page's call with the text of the server's result. `add` is for an agent to read, so for a
  page's call it is `hook_action_unsupported`. An error of the MCP protocol itself ends the turn:
  hooks see it and cannot change it. A stopped call has no result.
- `tool_batch` has the calls' whole records.

**Who gave a text.** A text a behavior gave the agent is an `injection` part with the source `hook`.
Its `metadata.behaviors` names who gave it, in order: `{id, title, plugin}`, since several hooks can
be joined in one text (clio-schemas `InjectionMetadata.behaviors`). In the server a text carries
them itself: `HookOutcome.added()` and `injections.marks.said_by` mark it, and `emit_injection`
reads the mark.

**Plugin activity.** `GET /v1/sessions/{sid}/plugin-activity?limit=` answers `{session_id, rows,
total, runs}`, read from the `hook.invoked` and `permission.resolved` events of the conversation
and its subagents (`gact/plugin_activity.py`). A row is the hook's record with `did`, `would` and
`answer` (`{by, action, choice, at}` or null); `runs` counts the runs of each hook by its id. A
record's `message` is the failure, else the reason of a refusal, the question or the text given.

### A tool in the place of another

- The row of the replacement has the original's `name` and place in `tools`, `own_name`, and the
  original's row as `original` (`plugins/replacing.py`).
- Errors of the resolution: `tool_replaced_twice`, `replaced_tool_missing`,
  `tool_not_replaceable` (a tool of `core`, or one the agent's loop makes) and
  `replacement_less_strict`. The stricter of the two default permissions holds.
- It counts as read-only only when both say so. What only a connected server says is seen when
  the agent is built: the mark is then ignored, with `replacement_read_only_ignored` in the trace.
- The gate asks about it exactly what it would ask about the original.
  `host.tools.original(arguments)` with the arguments that were judged is the same call. With
  others it is judged from the start, and the person is asked again.
- The original's run has its own row, with `parent_call_id` and `calling_plugin`.
- A tool of a plugin with a `PluginHost` parameter gets one
  (`plugin_host/_tool.py`): `read_only` for a tool that counts as one.

### Records

`host.records` holds what the Science log needs, and a discussion board needs the same.

- A record is never edited: a change is another record that links to it.
- A `group` is a set of records across conversations (one study). A record written with
  `group=OWN_GROUP` starts one that has its id. Reading a group finds every record of it in the
  workspace, whichever branch wrote it. `groups()` finds the groups of a conversation or of
  the workspace.
- A query answers in the order the records were written. The calls of one step run at the same
  time, so what they wrote is in the order of the calls instead, whichever wrote first. For what is
  new since a page was read compare `revision`: `after` is for reading on.
- `key` makes writing the same twice one record. Without one, it is the tool call and the
  place in it.
- A decision that rests on earlier records (what is left of a declared budget, an open check)
  is made safely with `revision`: read the page, decide, and `append(..., revision=page.revision)`
  writes nothing when the group changed in between (`records_changed`: read again).
  `append_all` writes several or none.
- What was written in a part of the conversation the person rewound or cleared is not
  returned, unless `undone=True`.
- An entry of the Science log is a record: `type` (`kind`), `fields` (`body`), `id`, `branch`
  (`conversation`), `study` (`group`), `created_at`, `invocation` (`call`) and `links` map one
  to one.

### Messages of a worker

One JSON object a line. The process first sends a `result` with the id `ready`. The server sends
`call`, the process sends `host_call` while a call runs, and either side answers `result` or
`error` under the id it was asked with. Either side sends `cancel` for what it no longer waits
for; a cancelled call is still answered (`cancelled`), a cancelled `host_call` is not. A call
names its file and its name there (`module`, `attr`). The kind `schema` asks what a tool takes. A hook's result is a list of actions; an
unreadable return is an `error` with `not_data`. Bytes travel as base64.

## Reading a plugin

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `source.py` | `PluginSource`: a file, a folder, a package with a class, or a released package |
| `class_reader.py` | `PluginClassReader.read(source) -> PluginDeclaration` |
| `package_reader.py` | What a package's manifest, text files and Python folders declare |
| `class_parts.py` | One part from what its file states about it |
| `source_values.py` | The values a file states, from its syntax tree; `SIGNATURES` of `clio`'s types |

```python
source = PluginSource.at(path)              # SourceProblem, with a finding: no plugin there
declaration = PluginClassReader().read(source)
code, text = source.digests()               # the two digests of trust
```

Nothing is imported or run, and `read` does not raise for what a plugin's files hold: what is
wrong is in `declaration.findings`, and what it is about is left out.

- `source.root` is what is installed. `source.base` is the folder as the author sees it:
  `ai.iowarp.clio/source/` in a package with a class, else the root. `file` of a part, of a
  finding and `path` of a skill start at `base`; a file of the package around `source/` is
  named from the root. `source.locate(name)` gives the file of either.
- `source.resolve(written)` looks up a path of the author's, and refuses one outside `base`.
- `line` is the line of the `def`, of the `class`, or of the call that makes the part.
- `attr` is empty for what is written in a list and for text files.
- A released package has its data functions in `ai.iowarp.clio/data/*.py`, as its tools and
  hooks are in folders of theirs. The function under `@view_data` is the part. `data` in the
  manifest lists the same names for other readers: it makes no second part, and a name with no
  function there is `plugin_part_missing`.
- A name is unique within a kind. Two kinds share names only where CLIO keeps them in one
  place, which reports it: a tab and a viewer (one id opens either), a command and a skill
  (`/name`, `plugins/commands.py`), a subagent and a peer's subagent (what work is handed to,
  `plugins/resolve.py`). A part stated again, in the same words, in the file that uses it (a
  peer in the flow that asks it) is one part: the one in its own folder.
- A package with a class takes from its manifest and text files what the class does not say:
  a version, the skills, `servers`, `connections`, `kernel_bindings`. A folder
  may hold the same files beside `plugin.py`, with or without a `plugin.json`: `mcp.json`,
  `hooks/hooks.json`, `commands/*.md` and `skills/`. There a thing said in both is
  `manifest_invalid`, as is a file of these that cannot be used, and a class that lists
  skills lists all of them.
- A peer of a marketplace in `peers` adds the plugin that brings it to `requires`.
- A value of the wrong kind in a class, text in place of a name included, is
  `plugin_not_readable`; a file the class names that is not there is `plugin_part_missing`.
- In a released package, what the loader says of skills, `mcp.json`, `hooks.json`, commands
  and subagent files stays in the loader's diagnostics.

`capability_not_listed`, `part_needs_own_module` and "in no list" look at the class's file, the
Python files beside it, and what those import of the plugin.

## Loading a plugin, and running its code

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `loader.py` | `load_plugin(path, marketplace=, trusted=) -> PluginRecord`, for every form; `PluginLoadError.diagnostic()` |
| `record_parts.py` | The rows of a record from a declaration |
| `agent_reader.py` | A marketplace's `agents/*.py`, read; the classes are made again on `clio.Agent` |
| `code.py` | The one place that imports a plugin: `load_code`, `load_attribute`, `import_file` |
| `card_text.py` | The card in English, for `plugin check` |

- Listing, checking, reviewing, trusting and resolving import nothing. `trusted` says only
  whether `python_pending` is set: a record nobody accepted lists its parts all the same.
- `record.root` is what `PluginSource.at` takes: a file for a plugin file, else the folder. A
  row's `module` starts in `source.python_root`.
- `load_code(source, declaration, marketplace=)` gives `{(kind, name): object}` for the parts
  with code. `home_of(marketplace, requirements)` says where that runs: the server for CLIO's own
  plugins, and a process of its own (`CodeHome.worker`) for every other, and for one of CLIO's
  that needs Python packages. Then the object is a `WorkerPart`: where the process finds it. `PluginCodeError.finding` is `plugin_import_failed` or `plugin_part_missing`.
- `PluginRecord` has `reminders` (of the class; `injections/` is read by its own package),
  `roles`, `settings`, `tabs` and `viewers` (those with a page), `data`, `network`,
  `capabilities`, `requirements`, `runtimes`; `ToolRecord.replaces`; a `CommandRecord` with
  `attr` runs a function; a `SkillRecord` with no `path` has its `text`.
- Every `Diagnostic` of a plugin's files has `file`, `line` and `fix`. Each finding of the
  reader is an error, but a released part in the folder of another kind, which is used.
- A plugin brings any number of peers, each a peer of its own by its id: listed, started, given an
  address and a token, and refused with its own reason. Two of one plugin cannot have one id or one
  subagent name. A plugin is unavailable as a whole only when every peer it brings is.
- An A2A peer is where the person says (`peers.<id>` in the user's configuration), else at the
  `card` its class gives.

## My plugins and a project's plugins

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `personal.py` | `PersonalPlugins(store, project)`: the two places, noticing changes, the person's decisions |
| `personal_versions.py` | One plugin file read, and the versions kept of it |
| `personal_packages.py` | The locks of the versions, and starting their environments |
| `personal_state.py` | The two places in `state.json`; `my_plugins_folder`, `project_plugins_folder`, `project_market` |
| `applies_to.py` | `AppliesTo`, and moving a file to the other place |
| `personal_move.py` | The one move of what older CLIOs kept in the store |
| `gact/plugin_scope.py` | The conversations that use a plugin: `conversation_of`, `used`, `use_in`, `conversations`, `change` |
| `gact/project_plugins.py` | `workspace_project`, `session_project`, `session_plugins(app, session_id)` |
| `gact/routes/my_plugins.py` | `/v1/plugins/mine` and `/v1/plugins/approved-hosts` |

```python
files = PersonalPlugins(store, project)    # project: the workspace's folder, or None
files.refresh()                            # PluginChange per changed file: applied, waiting,
                                           # mistake or removed. Nothing changed: one stat walk
files.waiting()                            # what the person is to be asked: card, difference
files.accept(ref, version, keep_applying=False, applies_to=None)
files.decline(ref, version)                # not asked again about this version
files.undo(ref)                            # the version accepted before runs again
files.keep_applying(ref, on)
files.set_applies_to(ref, AppliesTo.workspace)   # its reference from now on
files.update_packages(ref)                 # newer packages wait, like any change
files.listed(); files.changes(ref); files.applied(); files.usable(); files.find(plugin)
```

**The two places.** `my-plugins/` in CLIO's configuration folder, and
`.clio-agent/shared/plugins/` in the workspace. Each `.py` file and each folder there is a plugin
file; what starts with `.` or `_`, and any other file, is not. A link is `plugin_path_outside`.
A store that is not the person's own (a test's) has its `my-plugins/` inside it.

**In the store** each place is a marketplace: `private-local`, and `project-<16 hex>` from the
project's path, so a clone or worktree is another project. Its record in `state.json` has `place`,
`project`, `files`, `accepted`, `set_aside`, `keep_applying` and `only_when_picked`. The peers of the
person (`clio-peers`) are no plugin files and stay on the Peers page.

**A version** is one folder, named by its files and its lock, and never written again:

```
snapshots/<place>/<digest>/
  package/            what is loaded: the plugin as packager.pack() makes it
  declaration.json    what its files state (PluginDeclaration)
  card.json           the card the person accepted, once they did
  pylock.toml         its Python packages (lock_of(root)); see "A plugin's Python packages"
```

A record's `root` is `<version>/package`. `version_id(root)` is what `accept` and `decline` take.
The last 20 accepted versions of a plugin can be gone back to. A version is collected when neither
the state nor a pinned resolution names it. A file of another host's format (a Claude Code plugin,
skills alone) is copied as it is, with no declaration and no card.

**Packages.** A version whose `requirements` were accepted before keeps that lock. Otherwise it waits
without one: `accept` (and `store.trust`) asks the package index, writes the version again with its
lock and accepts that, or fails with `requirements_failed`. `files.update_packages(ref)` has the
running version wait with newer packages. The environment of `<place>/<plugin>` is started when a
version runs, under `version_id(root)`, and removed with the plugin.

**What applies by itself.** Compared with the version that runs:

| Changed | My plugins | A project |
| --- | --- | --- |
| Text (`.md`, pictures), nothing the card shows | applies | waits |
| Anything CLIO wrote with `make_plugin`, its text too | waits | waits |
| Code, nothing the card shows | waits; applies with "Accept future edits too" | the same |
| Anything the card shows | waits | waits |
| A version accepted before in this place, and not undone | applies | applies |
| A mistake, or an id two files share | the version from before goes on | the same |

A new plugin waits, but one of the person's own with text only. "Accept future edits too" is
offered where the code is confined: not with a flow, a launcher or an `@host_call` function, not
where `home_of(market)` is the server or no fence is enforced, and not for a project on Landlock.
`refresh()` suspends it for a change found after a command or a connector's server ran outside
the sandbox since the last look (`runtime/sandbox_outside.py`: `spawn` counts them, `ran_since`
answers for the whole process).

**CLIO rewriting the person's own.** `make_plugin` with the name of a plugin the person or the
project has writes where its file is. What was there is kept (`<store>/authorship/<name>.before/`,
with the project's marketplace before the name for a project's) until they
answer: `accept` drops it, `decline` puts it back, and so does a failed check. A file under that
name that holds another plugin is `name_taken_by_file`. A plugin used only in other conversations is
not written over: `name_used_in_other_conversations`.

**Undo** puts back what runs. The file is not changed: its version waits, set aside, and nobody is
asked about it until the file changes.

**An id another installed plugin has** is `plugin_id_taken`, with the fix to rename. The plugin
file cannot be accepted, and the other one goes on.

**Where they apply.** `AppliesTo` (`plugins/applies_to.py`) is the one word for it:

| `applies_to` | Used in | Recorded as |
| --- | --- | --- |
| `here` | The conversations it was added to | `only_when_picked` of the place's record, and the reference in each conversation's own plugins (`agent_delta`) |
| `workspace` | The project's conversations | The file is in the project's folder |
| `every_conversation` | All of the person's | The file is in `my-plugins/` |

What CLIO made starts as `here`, in the conversation it was made in; the first acceptance can
choose. A file the person saved is `every_conversation`. A branch copies its conversation's plugins,
and an agent that works for a conversation has them too, unless its definition fixes its plugins.
Choosing `workspace` moves the file into the project's folder, and `every_conversation` moves a
project's out of it: the versions accepted, what was approved, the secrets and who wrote it go
along, nothing is asked again, and the reference is another from then on. There the file is still
CLIO's to change with `make_plugin`, and every change waits, as for any project's.

`PluginService.resolve(..., mine=True, project=None, given=())` adds `files.applied()` and `given`
(`plugin_scope.used`) to the agent, before what the person adds or removes in the conversation. Pass the workspace's
folder as `project`. A script's agent and one with no plugins have none. One the agent does not
resolve with is left out: a `removed` row with `plugin_does_not_fit`, and a warning.
`store.records(project)`, `installed_records(project)` and `pending(project)` have a project's
plugins only when it is named; `every_installed_record()` has all, for following a pin.

**Starting, removing, setting up.** `GET /v1/plugins/examples` lists what a plugin can start as;
`POST /v1/plugins/mine` `{name, example, file_type?, workspace_id?}` writes the file, which waits
like any other; `DELETE /v1/plugins/mine?ref=&workspace_id=` deletes it. A row has
`can_keep_applying`: "Accept future edits too" can be set. `GET /v1/plugins` has one row for a
plugin file whose file holds another version than the one that runs: `waiting` is
`{version, set_aside}` there. `GET /v1/plugins/{marketplace}/{plugin}/settings` answers the rows
`{name, title, description, default, value, set}`; `PUT .../settings/{name}` `{value}` and `DELETE`
answer the same. A value of another kind than the default is 422 `invalid_request`. The same answer
has `roles`, the rows `{name, title, description, kind, prefers, model}`; `PUT .../roles/{role}`
`{model: {provider_id, model_id}}` and `DELETE` choose the model of one. An unknown role is 404
`role_not_found`, an unknown provider 422.

**Where CLIO proposes it.** `make_plugin(ask=true, use_in="workspace")` puts `proposed` on the
question, one of its `applies_to_choices`: the app selects it and says that CLIO proposes it.
`applies_to` stays `here`, which is what a yes without a place, and one nobody was there to give,
is for: only the person's answer (`input.applies_to`) uses it more widely.

**Older callers.** `store.trust("private-local", plugins=...)` trusts a plugin where it was asked for:
the first time it is `here`. `accept` is what gives it another.

**Over HTTP.** A row of `GET /v1/plugins/mine`, and its `waiting`, have `applies_to` and
`applies_to_choices` (what it can be set to; of `waiting`, what can be chosen in accepting it, else
empty). `POST .../mine/accept` takes `applies_to`. `PATCH /v1/plugins/mine` takes `{ref,
workspace_id?, applies_to?, add?, remove?}`, `add` and `remove` being ids of conversations, and
answers the row with the reference it has now; narrowed to `here` with none using it, it goes on in
the one it was made in. `GET /v1/plugins/mine/conversations?ref=` is `{ref, conversations: [{id, title,
workspace_id, archived, made_here}]}`. Refusals: 422 `applies_to_not_offered`, 409
`plugin_file_taken`, 404 `conversation_not_found`, 422 `plugin_does_not_fit`. A conversation it joins
or leaves hears `session.updated` with `reason: plugin_updated`.

**What the person sets for any plugin**: `store.approved_hosts`, `approve_host`, `withdraw_host`,
`only_when_picked`, `set_only_when_picked`. They last through updates and go with the plugin.
`store.changing()` is the one way to change the state; `store.view()` reads it.

## Who may write where plugins live

`runtime/plugin_places.py` is the one list: CLIO's configuration folder (My plugins, the plugin store,
approvals, hook trust, settings) but `plugins/data` and the person's own `agents`,
`commands`, `hooks`, `prompts` and `skills`; and `.clio-agent/shared/plugins` of the workspace and of
every project whose plugins the store knows. `place_of(path, roots)` says which one a path is in.

| What tries | What holds it |
| --- | --- |
| A connector's server | Its territory no longer has the configuration folder, on every fence, and of `plugins/data` only its own plugin's |
| A command, `run_code`, a worker, a hook's program | The same. Codex's fence also closes a place inside a writable folder: a project's plugins, or CLIO's folder when the home folder is the workspace |
| The same under Landlock, or with no fence | That cannot be closed, so a call that names the place waits for the person (`plugin_places.holds`) |
| A file tool | It runs in the server: the person is asked about that one write, on every approval mode |

The question is `gact/plugin_place_question.py`; a refusal is `plugin_place_protected`, in the sandbox's
own diagnosis too, and names `make_plugin`. In a script's run `trust.unattended` answers it
(`TrustAbout.file`). A folder given as the workspace itself, such as My plugins, is open. A project's
plugin folder that does not exist yet is not closed: what appears there waits for its card.
`sandbox_conformance.prove_writes` tries all of it.

## Whose a plugin is

The marketplace names `clio-builtin` and `clio` (`records.PRODUCT_MARKETPLACES`) mean CLIO's own, so
the store gives them to nobody else: `install` refuses the name unless CLIO installs its default
marketplace, from the address the server is configured with, and a look-alike an earlier CLIO let in
is taken out when the store opens. What decides on "CLIO's own" may therefore read the name.

## A plugin's own process

| Module (`src/clio_agent/`) | Holds |
| --- | --- |
| `hooks/_workers.py` | Which process runs what and until when; `run_in_worker`, `run_in_worker_now` |
| `hooks/_worker.py` | One process: `PluginWorker`, `PartFailed`, `WorkerUnavailable` |
| `hooks/worker_main.py` | What runs in it |
| `plugin_host/_fence.py` | The fence of a plugin's processes, and of the programs its code starts |
| `plugins/running.py` | `run_part`: a command or a data function, wherever the plugin's code runs |
| `gact/agents/worker_tools.py` | Its tools, with what they take asked of the process |
| `plugins/own_access.py` | `can_confine`, `cover`, and the question where nothing can confine it |

```python
host = host_for("lab-safety", None, session, part="read-log")        # not on the event loop
said = await run_part(host, PartKind.command, "read-log", {"args": "today"})  # a CommandNote
data = await run_part(data_host, PartKind.data, "study", {"request": {...}})  # HostAccess.data
```

- **One process** for each plugin, version and conversation, and a second for tools marked
  read-only and data functions, which writes nothing but the plugin's scratch folder. A view
  outside a conversation has its workspace's. What a module keeps can go at any time: state
  belongs in `host.records`.
- **It ends** with its conversation, the server, or its plugin; after
  `plugins.worker_idle_minutes` (10) without a call; when what it may write or reach nearby
  changed; and when a stopped call did not end within two seconds. The next call starts another.
- **Cancelling** `run_part` stops the code. `PartFailed` has the exception's name (`code`) and the
  plugin's own line (`where`); `WorkerUnavailable.problem` is a `WorkerProblem`.
- **Imports.** The code has the standard library, its packages, the part of `clio` a plugin is
  written with, and its own files. Anything of the server is an `ImportError`: "... is not
  available to a plugin's code; use PluginHost."
- **Hosts.** One nobody declared is asked about when it is tried, as for a page: `HostWeb.check` is
  the one question. A host on this computer or its network is asked about too, and CLIO's own
  service never is. In the Linux fence the process gets a proxy of its own for that
  (`net_connect.py forward --proxy`), because Codex's refuses such hosts unseen; a client that
  reads no proxy variable reaches a nearby host at its own address once the plugin may.
- **What a tool takes** is asked of the process (`takes_now`). When the plugin's packages are not
  installed, a process without them is asked first, so that a turn does not wait for a download: a
  file that imports them inside its functions answers. The first call waits, and its row says how
  far the installation is.
- **Packages.** What `requirements` stand for is looked up at trust and kept with it
  (`plugins/trusted_packages.py`; a plugin file's with its version, a package may bring its own).
- **Where nothing can confine it** (`can_confine()` is `CardSetting.can_confine`) the card says so
  and the person's trust covers it. Its tools then ask at each call, `read_only` ones too, with the
  reason `plugin_unconfined`, unless the person's own settings allow them. A plugin trusted before the fence was lost is asked about
  once more. `sandbox.unconfined_plugins` turned off forbids it.

## A command that runs a function

`gact/plugin_commands.py`: `function_row` gives the command table its row, `run_function` calls
`run_part`. The row of `GET /v1/commands` is like a command file's (`kind: command`, `source: plugin`,
`argument_hint` from `arguments=`). `POST /v1/sessions/{sid}/commands/{name}` takes `{"input": "..."}`, gives
the function that text, and answers with one of these in `result`:

| The function returned | `result` | Kept |
| --- | --- | --- |
| `command.note(text)` | `{"type": "system_message", "text"}` | A message of the conversation, which the model never reads |
| `command.draft(text)` | `{"type": "draft", "text"}` | Nothing: the app puts it in the message box |
| `command.prompt(text)` | `{"type": "turn", "message_id", ...}` | A turn: the person's message shows what they typed |
| Nothing | `{"type": "done"}` | Nothing |

A failure is 502 with `command_failed`, or with a `WorkerProblem` or finding code when the function
could not be run; `details.at` is the plugin's line. The card has an `adds` line for each command.

## The question about a plugin

| Module (`src/clio_agent/gact/`) | Holds |
| --- | --- |
| `trust_question.py` | `PluginQuestion`, the payload; `placed_question` and `market_question` make it |
| `authored_trust.py` | `permit_plugin`: a tool needs the plugin and waits for the answer; `PluginState` |
| `plugin_questions.py` | The plugin files that wait and that no tool asked about; what an answer does |
| `plugin_review.py` | "Have CLIO review it" |

It is an ordinary permission request. `tool_call.input` is the `PluginQuestion`, with a few
fields of the call beside it (`plugins`, `reason`, `name`, `input`, `options`), so an app knows
it by `tool_call.input.trust_kind` (`add_plugin`, or `run_flow` with `flow` and `file`), whatever
`tool_name` says. `tests/fixtures/plugin_card/question_*.json` holds golden payloads.

| Field | Is |
| --- | --- |
| `question_id` | Names the question for its own routes. The answer goes to the permission's id |
| `ref`, `version_id` | Exactly what is asked about. Undo and the other routes of My plugins take `ref` |
| `place`, `path`, `workspace_id` | `personal`, `project` or null (a marketplace's); its file; for a project's, the workspace those routes need |
| `applies_to` | Where a yes has it used: `every_conversation`, `workspace`, or `here` (where it is added, and nowhere else) |
| `applies_to_choices` | What the person can choose instead, in order, `applies_to` being the one selected; empty when there is no choice. Filled for the first version of a plugin CLIO made, without `workspace` in a conversation that is in no project. The answer has it in its `input`: `{"action": "allow", "input": {"applies_to": "workspace"}}`, beside `keep_applying` |
| `card`, `difference` | The typed lines. With a `difference` the app shows that alone, and when it is empty says that only code (`code_changed`) or text changed |
| `files`, `changes_url`, `review_url` | The files changed, by path; the text of the change; what each part does, read from the files |
| `packages`, `packages_bytes` | What it installs, once looked up; accepting looks it up |
| `approved_hosts`, `approved_methods`, `approved_sign_ins`, `approved_capabilities` | What the person let it do before, apart from the card's: hosts, methods of code that only reads (`POST api.example.org`) and sign-ins at an address (`ndp ndp.example.org`), and what its pages may use (`microphone`). The review's `cards` have the four too |
| `sign_ins`, `sign_in_states` | The card's lines of its sign-ins, and what each lacks. The app has a field for each secret, and saves what was typed before it sends the yes |
| `can_confine` | This computer can confine its code |
| `has_page`, `containment` | It has a page; how well the app's engine keeps it in (below) |
| `answers` | The buttons in order: `accept`, `keep_applying` where it can be offered, `decline`, each with the body to post |
| `review_action`, `review` | Where "Have CLIO review it" posts; what the model said |
| `problem` | Why the last yes could not be carried out: the question is asked again with it |
| `text` | The card or the difference in English, for a client that draws neither |

| Route | Does |
| --- | --- |
| `POST /v1/permissions/{permission_id}` | Takes `{action, input?, answer?}`: the button's `action` and `input` with the `version_id` shown, and a comment the model reads. 409 `plugin_question_moved`: the card shows a newer version |
| `GET /v1/plugins/questions/{question_id}?engine=&engine_version=` | The open question as it is now: `{permission_id, session_id, question}`. `sign_in_states` are read again, and with the app's engine (names of `EngineName`) `containment` is filled. 404 `question_closed` |
| `POST /v1/plugins/questions/{question_id}/review` | 202 with `{question_id, review}`. Pressed again it answers the same review; a failed one starts over |
| `POST /v1/plugins/mine/undo` | `{ref, workspace_id?}`, afterwards |

**The review** is one request to the model of the conversation that was asked, with the plugin's own
files (lines numbered, 240,000 characters at most), what changed of the version in use, the card and
instructions: no tools and no history. It runs at low effort where the model offers that.
`{state: running | done | failed, model, started_at, text, error}`. `text` is the model's words, in
Markdown, as far as they have arrived, and the app says whose they are. Every change is the
conversation's event `plugin.review.updated` with `{permission_id, question_id, session_id, review}`;
the ones while it runs are not replayed. The question stays open throughout, nothing is decided from
the review, and the request is given up when the question is answered.

**When it is asked.** `make_plugin` asks when it is told to (`ask`); `offer_plugin`,
`spawn_agent_task`'s `plugins` and `run_flow` ask about any plugin that is not trusted, whoever
wrote it. Those calls wait for the answer. A file the person saved, or that came with the
project, is asked about in the conversation they are in, within two seconds while one is open and
otherwise with their next message; that question holds nothing up. It is open in one conversation
at a time, three at most in each, and never in a script's run or a subagent's session. One CLIO made and nobody
answered about is asked about only in the conversation it was made in. A version
the person declined is not asked about again. An answer given in My plugins closes the question
(`reason: plugin_settled_elsewhere`). On bypass the setting `trust.unattended` answers. With `accept` a plugin CLIO wrote in that conversation, and that
no other has by itself, runs there with no question.

The `opens` of the question is above, under "Which viewer opens a file".

**What a tool's result says.** `state` is `written` (saved, and not asked about), `accepted` (from the next message), `accepted_here` (on
bypass, for this conversation), with `applies_to`, `ref` and `opens` (the types of file its viewers open now), and with `message`, which says where it is used;
`declined` (with the person's `comment`), `waiting` or `refused`, from the store and the answer.
A policy refuses with `plugin_place_off` or `plugin_not_allowed`, and nobody is asked.

**The next message.** `follow_session` pins a conversation again when `files.applied()` and the
plugin files of its pin differ, or when one of them changed. One that only joins comes as a note
(`prompt_basis.hold_basis`); a changed or removed one rebuilds the prompt. `session.updated` with
`reason: plugin_updated` has `files: [{ref, kind, title, can_undo, views, made_here}]`, `kind` being
`joined`, `changed` or `left` (a plugin taken out of the conversation, or that applies elsewhere now, too). `views` are the card's `view` lines it has now and had not before, and
`made_here` says that CLIO wrote it in this conversation: the app then opens its new tab by itself.
A marketplace's plugin is among them when the person added it here. It is published whenever a conversation's plugins change: a plugin taken up,
`offer_plugin`, `PATCH /v1/sessions/{sid}/agent`, a mode or a connector
(`plugin_update_follow.announce`). It is what "Lab Safety changed", **See what changed** and **Undo** are shown from.
The same event, sent for that alone, tells each conversation that is open which plugin files it would
use have a mistake: `mistakes: [{ref, title, file, line, code, message, fix, more, runs}]`, all of them
each time, `[]` once there are none any more (never as the first word), and absent when the event
says nothing of them. A window forgets those it has as its stream connects, and hears what stands then
(`gact/plugin_mistakes.py`). `more` counts the file's other mistakes, and `runs` says that the version
accepted before goes on.
`resolve_for_session` names the project of the session; for one not created yet pass
`workspace_id` (`prepare_session_agent` takes it too). A session whose metadata has `from_script`,
or that is unattended, has no plugin files.

## The plugin class

| Contract | Where |
| --- | --- |
| One module per attribute, for `Agent` and `Plugin`: `ATTRIBUTES`, `APPLIES_TO`, `HOLDS`, `check`, `declare`, `record`, `describe` | `src/clio/definition/__init__.py` |
| `declaration(plugin)`: what a class that is here already declares, as the JSON of `PluginDeclaration` | `src/clio/plugin.py` |
| `Skill.text`, `Reminder`, `Role`, `Setting`, `Tab`, `Viewer`, `view_data`, `Runtime`, `Platform` | `src/clio/` |

- The class reader and `declaration` give the same for a file without mistakes.
  `tests/fixtures/plugin_classes/*.json` are the declarations both must give.
- `line` is the line of a function's `def`, of a class, or of the call that made a value. A part
  written outside the plugin's folder has neither `file` nor `line`.
- A part's `title` is what the author wrote. A plugin's own is the words of its class name when
  it states none.
- The page in the left bar is a `Tab` with `navigation=True`.
- A peer of a marketplace is no part: its plugin joins `requires`.
- A mistake in a value is a `PluginDefinitionError` at the `class` statement. Its `problem` is the
  finding code, where the mistake has one. What a class cannot know while it is defined (a
  skill's folder that is missing, a decorated function in no list) is in `findings`.

## What a script brings

| Module | Holds |
| --- | --- |
| `src/clio/script_content.py` | What an agent's record carries as `content`: `record(cls)`, `plugin_classes(cls)`, `functions(cls)` |
| `src/clio/script_secrets.py` | The secrets its servers and peers take, and what is installed before an agent is sent |
| `plugins/script_content.py` | The server's side: parsing, the snapshot, the stored record and its trust |
| `plugins/script_declarations.py` | `ai.iowarp.clio/script.json`: the parts whose functions stay in the script |

`content` is `{"files": {...}, "plugins": {"<id>": {"files": {...}}}}`: the agent's own parts, and one
entry for each `Plugin` class in `plugins` of the agent or of its subagents. A class is named
`script/<id>` (`Plugin.ref`), and takes the place of the installed plugin of that id wherever it is named.

- **A class in a file of its own** is read by `PluginClassReader` and packed by `packager.pack`. On the
  server it is a package like any other, in the marketplace `script`: its code in a process of its own,
  `host_for` and `run_part` with nothing special. It is a question of trust (`TrustAbout.plugin`):
  recorded in `unattended_answers` when `trust.unattended` accepts, else the session is refused with
  `plugin_untrusted`. A mistake in the file is a `PluginDefinitionError` with its line, before anything
  is sent. A flow, a launcher, a built-in tool and a sign-in with a secret of the person's are
  `part_needs_installing`.
- **What the script itself defines**, that is the lists of an agent class and a `Plugin` class in the
  script's own file (`__main__`, or inside a function), is sent as a `PluginDeclaration` with the
  schemas of its tools. Its functions are answered by the script (`gact/script_calls.py`), so they have
  no `PluginHost`. It is no question of trust.
- The rows of a record come from the declaration in both (`record_parts.py`). A field added to a part
  reaches a script's too.
- Peers of both are the script's (`external_agents/script_peers.py`), with the token of the run.
- What the person approves for such a plugin (hosts, its packages' lock) is kept in `state.json` under
  `script` (`personal_state.holder_of`).

## The package of a plugin

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `packager.py` | `package(declaration, source) -> dict[path, PackageFile]`: the Agent Plugins package; `pack` also says what it left out |
| `package_contents.py` | What of the author's folder ships |
| `package_check.py` | `standard_findings`, `validate` (with the marketplace's checks), `manifest_out_of_date` |
| `export.py` | `export(source, out, sharing=, store=) -> ExportReport` |
| `schemas/` | Copies of the marketplace's `schemas/`; `scripts/check_agent_plugins_schemas.py` holds them equal |

- **What ships.** A package has `plugin.py` and each file or folder beside it that the class, or a
  file that ships, names; a folder ships whole, and what looks like a credential never does. A
  `README`, a license, `plugin.json`, `mcp.json`, `hooks/`, `commands/` and `ai.iowarp.clio/` need no naming.
  Version control, caches, environments and editor files are left out of every folder. A file
  whose name is made while the code runs is brought by naming its folder in the code.
  `pack(declaration, source)` gives `files`, `left_out` (path and reason: `not_named`,
  `credential`, `tooling`) and `findings`; `report.left_out` says the same. A credential that a
  part names is `plugin_names_credential`, and nothing is exported. The rule is
  `package_contents.py`; the backup of the local marketplace uses it too.
- `package_update.py` keeps packages that a repository holds with their class: `clio-agent plugin
  export PATH...` writes in place, and `--check` fails where a file differs. CLIO's own
  marketplace and the built-in plugins are kept so, and CI checks both.
- `package` works without a version, so the store can use it for a snapshot. Only `export`
  asks for a version, an author and a license (`report.missing`, given as `Sharing`).
- `${PLUGIN_ROOT}` is the package's root. A path in the class starts in the author's folder, so
  `mcp.json` and `hooks.json` name it as `${PLUGIN_ROOT}/ai.iowarp.clio/source/...`. The entry in
  a declaration is as the author wrote it: whoever starts a server from the declaration of a
  package takes the entry of `mcp.json`, or applies `packager.from_source`.
- The declaration of a package equals that of its folder. For a single file only `file` differs:
  it is `plugin.py` in the package. An entry of an `mcp.json` or `hooks.json` written by hand
  has its paths as above.
- `.claude-plugin/plugin.json` is made when there are MCP servers: Claude Code reads the skills,
  commands and hooks of a package by itself, and neither `plugin.json` nor `mcp.json`.
- Keys no attribute has stay as the person wrote them, in `plugin.json` beside `plugin.py` or in
  the package's own. The keys in `packager.CLASS_KEYS` come from the class alone.
- `report.parts` says for each part whether `any_host` or `clio` runs it. `report.marketplace` is
  what the public marketplace would refuse; it does not stop an export.

## A plugin's Python packages

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `environments.py` | `PluginEnvironments`: `lock`, `size`, `start`, `prepare`, `find`, `remove`, `collect`; `Environment` |
| `environment_lock.py` | `Lock`, `LOCK_FILE`, `LockPlatform` |
| `environment_errors.py` | `PluginPackagesError`, `PackageProblem` |
| `environment_authoring.py` | The copy of `clio` a plugin's process imports |

**The lock** is one text file, `pylock.toml`, the standard form (PEP 751) as `uv` writes it,
with what it was made for in a table of its own:

```toml
[tool.clio]
python = "3.14"
platforms = ["linux-x64", "linux-arm64", "macos-arm64", "windows-x64"]
requirements = ["pymatgen>=2026.1"]
```

Whoever keeps an accepted version writes `lock.text` as `pylock.toml` beside the snapshot's
card and declaration, and reads it back with `Lock.parse`. It is part of what was accepted:
`lock.digest` goes into the version's digest, and a changed lock asks again.
`lock.covers(declaration.requirements)` is false when the plugin's list has changed since.
Every plugin has one; without requirements it names no package and is made without an index.

- It names wheels only, each with its SHA-256. A source package, an address and a path are
  refused. `lock.platforms` has the kinds of computer for which every package has a wheel:
  this one always, and another only when all have.
- It is for one Python (`3.14`). When CLIO moves to another, `prepare` answers
  `package_lock_outdated` and the person selects Update packages.

**The environment** is `<data>/pe/<plugin>/<lock>/`, one for each plugin and lock.
`prepare(plugin_id, version_digest, lock)` gives an `Environment`:

| Field | Is |
| --- | --- |
| `root` | The virtual environment: the plugin's packages with pydantic, and none of CLIO's |
| `python` | Its interpreter, made from the Python that runs CLIO |
| `authoring` | `<data>/pe/clio-<digest>/`, a folder holding a copy of the running CLIO's `clio` and nothing else |

`environment.command(script, *arguments)` is how a plugin's process starts: it puts
`authoring` first on `sys.path` and runs `script`, with `-I -B`. `clio` is not in
`site-packages`, because an update of CLIO changes it and not the packages. The process
needs to read `root`, `authoring` and the Python installation, and to write none of them.

**The version digest** given to `start` and `prepare` is how an environment is kept. It stays
while the plugin store's state, a script's content or a pinned resolution names that digest,
as a value or as a folder of a path (`plugins/environment_gc.py`).

**Failures** are one `PluginPackagesError` with a `PackageProblem` as `reason`, a `detail`, a
`fix` and the `finding` (`requirements_failed`). The background worker keeps it in its record,
so `prepare` raises the same one in every server that waits.

## A plugin's npm packages

| Module (`src/clio_agent/plugins/`) | Holds |
| --- | --- |
| `npm_lock.py` | `NpmLock` (`parse`, `digest`, `covers`, `packages`, `size`, `hosts`), `NPM_LOCK_FILE` |
| `npm_resolve.py`, `npm_ranges.py`, `npm_registry.py` | `resolve(requirements)`; npm's version ranges; where the registry is, and its two requests |
| `npm_packages.py`, `installations.py` | `NpmPackages`: `start`, `prepare`, `under_way`, `find`, `remove`, `collect`, as for Python; `InstalledNpm` with `modules`, `imports` and `environment(given)` |
| `npm_locks.py` | Which lock a version has: `npm_lock_for`, `npm_for`, `installed_npm`, `look_up` |
| `gact/views/page_packages.py` | `@packages/` and the import map of a page |

The lock is npm's `package-lock.json` (`lockfileVersion` 3) with `unpackedSize` beside npm's
fields. It is `npm-lock.json` in a package, and beside `pylock.toml` in a kept version, whose digest
it is part of. Failures are `PluginPackagesError` with a `PackageProblem` that starts with `npm_`.

**On the card.** The question about a plugin and the waiting version of `GET /v1/plugins/mine` have
`npm`, null when there are none or they are not known:

```json
{"packages": [{"name": "katex", "version": "0.16.11"}], "hosts": ["registry.npmjs.org"], "size_bytes": 4113682}
```

**A review** ("Have CLIO review it") has `unread`, the packages the plugin states, whose code nobody
read: `{"kind": "npm", "package": "katex@0.16.11", "pages": ["views/sheet.js"], "programs": []}`, with
the plugin's files that import each. CLIO finds them itself, and the app says what such a package can
do. `kind` is `npm` or `python`; the files are for npm alone.

**A program** of the plugin (an MCP server, a command of `hooks.json`, what its code starts) gets
`NODE_OPTIONS` and `CLIO_NPM_PACKAGES`, from `npm_programs.py`. Node.js itself waits for the packages
when a name is asked for that is not there, so nothing else waits. CLIO waits before it starts `node`.

**Opening a page** whose packages are not there is refused with 409 `view_packages_preparing` and
`details` `{done, total}`, in packages; the request starts them, and the app asks again in a second.
502 `view_packages_failed` has the reason in its message; asking again tries again.

## Runtimes

`runtimes` names programs of `clio.Runtime`. `managed_runtimes.RUNTIMES` is keyed by the same
names, and no list says which plugin needs which: `Resolution.runtimes` is what the plugins
of a conversation state, and `gact/agent_runtimes.py` prepares it.
`managed_runtimes.download_bytes()` gives the sizes for `CardSetting.download_bytes`. The
documents have none, so their line has a null size.

## Making a plugin by asking, and from the command line

| Module (`src/clio_agent/`) | Holds |
| --- | --- |
| `plugins/builtin/builder/skills/capture/examples/` | Whole plugins: what the references name and `plugin new` starts from |
| `plugins/authored_changes.py` | `PluginChange`, `applied`: changes to the files CLIO holds; the version a mistake kept from being saved |
| `gact/plugin_follow_up.py` | `take`: CLIO's fix under the yes the person gave in the same turn |
| `gact/views/trial.py`, `gact/views/trial_run.py`, `gact/builder/try_page.py` | `TrialHost`, `try_page`; `show_page`, which runs it for a tool; and the tool `try_plugin_page` |
| `gact/views/background_look.py` | `target_of`, `look`: `look_at_view` for a page nobody has on screen |
| `gact/builder/source_folder.py`, `gact/builder/checked.py` | `read_folder`, the files of `from_folder`; `no_mistake`, the check of what the agent wrote |
| `plugins/examples.py` | `Example`, `example_files`, `started`, `write_started` |
| `plugins/page_check.py` | `page_diagnostics(record)`: what keeps a page from starting |
| `plugins/export_text.py` | `export_text(report)`: an export in English, for the command line |

`make_plugin(name, files, changes, from_folder, ask, variation_of)` takes `plugin.py` and the files it names. `name` is the
plugin's id. After a first version it takes `changes`, made in order to the version CLIO holds: each
has a `path`, and `old_string` with `new_string` (and `replace_all`), or `content` (a new file, or
one written anew), or `remove: true`. One that does not fit gives `reason: "change_not_applied"`
with `findings: [{change, file, line, problem, fix, code}]`, `code` being `old_string_not_found`,
`old_string_not_unique`, `file_not_there` or `change_invalid`, and none is made. `files` for a
plugin that is there still replaces it whole, and `sent_again` says how much of that was there. The new version is checked in a folder CLIO does not watch before anything of the
person's is touched. A mistake gives `{installed: false, reason: "check_failed", error,
findings: [{file, line, problem, fix, code}]}`, and nothing is saved. What was sent is held for this
conversation (`<store>/authorship/<name>.draft.json`, until a version is saved or the plugin's files
are others), so a finding is corrected with `changes` too. `warnings` of a saved one
has the same rows. Beside the reader's codes there are `plugin_name_differs`, and of a page
`page_script_inline`, `page_file_missing`, `page_import_unresolved` and, as a warning,
`page_host_not_listed`.

**From a folder.** `from_folder`, in place of `files`, is a folder in the conversation's scratch folder or
its workspace. It is read under the read rules, pictures too; hidden files, `__pycache__` and
`node_modules` stay out. The same check follows. Typed reasons: `folder_not_found`, `folder_outside`,
`folder_too_large`, `folder_unreadable`, `plugin_class_missing`, or the file policy's own
(`symlink_denied`, `read_blocked`). Handed over again unchanged, it writes no version.
`try_plugin_page` takes it too and saves nothing.

**Asked once.** Without `ask` the person is not asked: `state` is `written`. With it, or with `name`
and `ask` alone, they are. A version nobody was asked about when the turn ends is asked about then.
A card that is open is brought to each newer version (`permission.updated` with `{permission_id,
question_id, session_id, version_id}`; the question keeps its id), and `make_plugin(ask)` waits for
its answer instead of opening a second one. The app sends the `version_id` it shows in the answer's
`input`; one that is not on the card any more is refused with 409 `plugin_question_moved`. A review
of the version before is dropped.

**A fix in the same turn.** A version written after the person's yes, in that turn, runs under it when
`CardDifference` is empty, its packages are the same, and either its code is confined or nothing but
its pages and text changed. The result has `accepted_with_version`, and the version's record
`accepted: {at, turn, session_id, content, with_version}`. Anything else asks, with the difference.

`try_plugin_page(plugin, from_folder, view, file, data, steps, theme, width, height)` shows a tab or a viewer of the
version written last, accepted or not, in a Chromium of its own that reaches nothing, in the two
frames and with the headers the app's page has. `data` answers the page's data functions and tools by
name. A tool is never run; a data function without an answer runs only when that version was
accepted. The result is a picture (light and dark side by side) with `ready`, `state`, `errors`
(file and line), `failed_requests`, `asked` and `text`; a model without images gets the words.

**What the agent looks at and opens leaves the person's screen alone.** `look_at_view` reads a view that
is on screen from the window that has it. Of a plugin's page that is not, it shows the accepted
version in the same Chromium, with its data functions run and the real file, in the look the app has
now, and the result has `in_background: true` with `errors` and `failed_requests`. A 3D model is
such a page too. An app view of an MCP server is seen on screen only (`mcp_app_view_not_shown`).
`show_in_workbench` (`workbench.reveal`) opens a tab for the person, marked as the agent's. The app
puts it in front when the panel was closed, when it shows one of its lists and had no input for 10
seconds, or when it shows a tab the agent put there that they have not touched since; else behind.

A picture or PDF of the scratch folder that was shown to the model has its block carry `media_type`,
`sha256` and `uri`, `/v1/sessions/{session}/shown/{sha256}`: the copy kept when the model saw it
(`gact/routes/shown_files.py`). Nothing else of the folder is served.

`plugin_files(plugin, file, line)` fits the room one result has, and `more` names the file and line to
ask for next.

`offer_plugin(plugin, reason, asked_for)` adds a plugin of the person's own, or of the project, to
another conversation. With `asked_for`, for words of theirs that name it, there is no card: they
trusted it before.

## Documents: the helper's state, and what a PDF lacks

| Module (`src/clio_agent/`) | Holds |
| --- | --- |
| `runtime/document_helper_install.py` | `installed_program()`, which raises `helper_missing` with what to run; `program_version(program)`, `installed_node()` |
| `runtime/document_helper.py` | `convert(source, output_dir)`, `recalculate(source, output_dir)`: a `HelperRun` with the `result` and the `sandbox` it ran in |
| `runtime/document_helper_contract.py` | The helper's own wire: request, answer, `DocumentHelperReason`, `Omission` |
| `gact/documents/browser_pdf.py` | `print_pdf`: Markdown and HTML, by the managed Chromium |

**The helper is part of CLIO.** The wheel carries it as `clio_agent/_document_helper/`, so every
install but an unbuilt source checkout has it, and nothing publishes, downloads or prepares it.

### State, on the routes the app reads today

`GET /v1/health` keeps the `managed_packages` row and `GET /v1/runtime/packages` its document
state: same states, reasons, `endpoint` and Retry route. `Runtime.documents` is the document
packages, which bring the helper's Node.js. What changed in the row:

- `progress.components` has no `office`, and nothing in its place: no `helper` either. A row
  while it prepares, as `components` has it:

  ```json
  {"packages": {"status": "preparing", "label": "Document tools", "detail": "Setting up document tools..."},
   "gh": {"status": "ready", "label": "GitHub CLI", "detail": "Ready"}}
  ```

- Its sentences no longer name Office: "Document tools are getting ready in the background.",
  "Document tools are installed.". The message keys are the same.

`prepare_document_runtime`'s answer has `native_tools.document_helper` (`status`, `path`,
`version`) in the place of `native_tools.soffice`, and no `office_root` or `office_profiles`. In a
source checkout that did not build it, `status` is `missing` and `error` says what to run. The
installer's last line has `document_helper` in the place of `office`.

### A preview's answers

| Answer | When | `details` |
| --- | --- | --- |
| 503 `managed_packages_preparing` | The converter's Node.js, or the browser, is being prepared; ask again (`Retry-After`) | `reason`: `managed_packages_preparing` for the document packages, `browser_runtime_preparing` for the browser that prints Markdown and HTML; `phase`: how far it is, for both |
| 501 `rendition_unavailable` | It could not be prepared, or this source checkout has not built the helper | `reason`; for a failed preparation also `next_action`, `next_action_key`, `technical`. With `helper_missing` there is nothing to retry: the message says what to run |
| 422 `rendition_failed` | The document could not be converted | `reason`: a `DocumentHelperReason`, or the browser's. The message is a sentence for a person |

The reasons a person can do something about: `password_protected`, `damaged_file`, `too_large`,
`empty`, `unsupported_format`, `timed_out`.

### What the pages lack

Beside `missing_characters`, the answer of `POST .../file-previews` and the PDF's own document
manifest (`GET /v1/artifacts/{id}/document` of the PDF, as for `missing_characters`) have
`omitted`:

```json
{"converter": "document-helper 1.0.0", "missing_characters": ["\u1200"],
 "omitted": [{"kind": "chart", "reason": "...", "unit": "sheet", "places": ["Summary"]}]}
```

`missing_scripts` says what the characters are for a person: one
`{"script": "Chinese", "characters": 308, "font": "Noto Sans CJK SC"}` for each script, the most
missing first; `font` is a free font that has it, and empty for a script CLIO has no name for
(`"script": "other"`).

`unit` is `page`, `sheet` or `slide`; `places` is empty when it is not known where, as for a
picture a Markdown file has on a web server. `converter` is `document-helper <version>`,
`chromium`, `tectonic...` or, for a PDF made before, the name it had then. The text to show is the
app's: `reason` is English.
