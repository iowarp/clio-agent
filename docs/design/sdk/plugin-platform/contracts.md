# Contracts

The types the packages of the plugin platform share. Each package appends its own section.

## Views

| Module | Holds |
| --- | --- |
| `src/clio_agent/gact/views/protocol.py` | The messages between a page and CLIO, their limits and errors |
| `src/clio_agent/gact/views/contract.py` | The rows the server lists, the opening, `requests_off` |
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
| `clio/data {name, args, follow}` | `{revision, value}` or `{revision, bytes, mimeType}`, then `clio/data/changed` |
| `clio/file/read {target, start, length, version?}` | `{bytes, size, version, mimeType}` |
| `clio/file/propose {files: [{target, bytes}], summary}` | `{proposal}`, then `clio/file/proposal` |
| `tools/call {name, arguments, _meta?}` | The MCP tool result, with `notifications/progress` |
| `clio/controls {buttons, modes, menu, facts, exports, contents, title?}` | `{}`, then `clio/control` on a click |
| `clio/state {lines}`, `clio/selection {selection}`, `clio/memory {value}` | `{}` |
| `clio/open {target}`, `clio/draft {text}` | `{}` |
| `clio/link {url}` | `{opened}`, after the person's click |
| `clio/a2ui/action {catalogId, message}` | The reply of an action on any surface |
| `clio/unsupported {message}` | `{}`. CLIO opens the next viewer that fits and says why |

| CLIO sends | Answer |
| --- | --- |
| `ui/notifications/host-context-changed {theme?, locale?, timeZone?}` | None |
| `notifications/progress`, `clio/data/changed`, `clio/file/changed`, `clio/file/proposal`, `clio/control` | None |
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
- `clio/look` also serves region comments: CLIO draws the region over the picture.

### How bytes travel

Bytes are never base64 between the page and the app. They are `ArrayBuffer`s in the message,
passed in the transfer list of `postMessage` (`viewMessageTransfers`) at each of the two
hops, so nothing is copied and the sender's buffer becomes empty.

Between the app and the server they are raw HTTP bodies: a file read is a `GET` with
`Range`, a data function's bytes are the response body, a proposed file is one request body
each. Size, version and revision go in headers. JSON never carries them.

The desktop app is the slow part today: `gact_http` returns every body as base64 inside JSON
(`desktop/src-tauri/src/gact_http.rs`). The app host must add to it:

1. A command that returns `tauri::ipc::Response` for `responseType: "bytes"`: four bytes of
   header length, a JSON header `{status, status_text, headers}`, then the body, which the
   app reads as one `ArrayBuffer` and slices. For `rawBody`, the body goes as the raw invoke
   payload with the request described in the invoke headers. The base64 path is deleted.
2. `ipc: http://ipc.localhost` in `connect-src` of `tauri.conf.json`. Without it Tauri falls
   back to messages, which turn a raw body into JSON again.
3. The same 64 MiB ceiling (`MAX_TRANSFER_BYTES`): a page reads a larger file in ranges.

### Rows and the opening

`PageTabRow` stands beside today's A2UI tab rows and is told from them by
`content: "page"`. `ViewerRow` has `files`, `companions`, `edits` and what the selection rule
needs: `origin`, `default`, `only_when_picked`, `workspace_id`. `ViewerList` adds the
person's `choices`.

`POST /v1/workspaces/{workspace}/views/openings` takes a `ViewOpeningRequest`
(`{view, placement, session_id, file}`) and answers a `ViewOpening`, or one of
`ViewOpeningRefusal`:

```json
{"id": "q3X0f2m7Lk9_ZpR-1vBcD4eH", "frame": "/v1/views/q3X0f2m7Lk9_ZpR-1vBcD4eH/frame",
 "lease_seconds": 90, "view": "cad/model", "placement": "viewer", "title": "3D",
 "plugin_title": "CAD", "plugin_version": "0.2.0", "scope": "workspace",
 "workspace_id": "ws_1", "session_id": null,
 "file": {"name": "bracket.step", "media_type": "model/step", "size": 48211, "version": "sha256:9f2c"},
 "companions": [], "network": [], "off": [{"request": "tools/call", "reason": "no_conversation"}]}
```

**One `network` list.** A plugin's pages and its worker share it. The card has one "Goes
online to" line, and a page can pass anything to its worker through a data function, so two
lists would promise a separation that does not exist.

**What is off** (`requests_off`). Everything else is always on, Save included, because the
person presses it.

| Request | Conversation | Left-bar page | No conversation |
| --- | --- | --- | --- |
| `clio/state`, `clio/selection`, `clio/draft` | on | off | off |
| `tools/call`, `clio/a2ui/action` | on | on, in the page's own context session | off |
| `clio/file/propose` | a viewer with `edits`, on a file CLIO may write | off | as in a conversation |

Without a conversation the agent does not look at the view and region comments are not
offered. Records and data functions then have the workspace as their scope.

### Which viewer opens a file

The first that applies:

1. What the person picked for the file type, while that viewer fits.
2. CLIO's default: a viewer flagged `default` from CLIO's own origins, then the viewer the
   app itself has (PDF, image, table).
3. Another viewer from CLIO's own origins, by marketplace, plugin and view id.
4. Text.

CLIO's own origins are what ships with CLIO and its pinned default marketplace. Every other
plugin, and any plugin set to "Only when I pick it", is listed under **Open with** and opens
nothing until it is picked. A project's plugin is listed only in its workspace. A viewer that
answered `clio/unsupported` is left out for that file.

A choice is kept per `file_type_key`: `.step`, `.tar.gz`, or the whole name of a file without
an extension. The server keeps it for the person, in the user `config.yaml` under
`gact.views.viewer_for`, read as one mapping because its keys have dots. The table of cases
is `viewer-selection.json`.

## Hooks and the host

| Contract | Where |
| --- | --- |
| Points (`On`), events, actions, `HookSpec`, `@hook`, `ModelView`, the fixed words | `src/clio/hooks/` |
| `PluginHost`: a protocol per capability, its value types, `Capability`, `HostError` | `src/clio/host.py` |
| `@command` and what a command returns | `src/clio/commands.py` |
| `run_hook`, `FakeHost` (signatures) | `src/clio/testing.py` |
| The table of points | `src/clio_agent/hooks/_points.py` |
| Events, actions and view operations as JSON; released return forms; how several hooks come together | `src/clio_agent/hooks/_events.py`, `_actions.py`, `_view.py` |
| `HookDispatcher.fire`, `HookOutcome`, `HookRecord`, `HookFailure` | `src/clio_agent/hooks/_outcome.py` |
| Messages between the server and a plugin's process | `src/clio_agent/hooks/_worker_messages.py` |

All of it needs the standard library and pydantic only, and `clio.hooks` and `clio.host` not
even pydantic. `tests/test_gact/test_hook_contract.py` loads it in a process with nothing
else and runs a hook there.

### Names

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

### Records

`host.records` holds what the Science log needs, and a discussion board needs the same.

- A record is never edited: a change is another record that links to it.
- A `group` is a set of records across conversations (one study). A record written with
  `group=OWN_GROUP` starts one that has its id. Reading a group finds every record of it in the
  workspace, whichever branch wrote it. `groups()` finds the groups of a conversation or of
  the workspace.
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

One JSON object a line. The server sends `call` and `cancel`, the process sends `host_call`
while a call runs, and either side answers `result` or `error` under the id it was asked with.
A cancelled call is still answered (`cancelled`). A hook's result is a list of actions; an
unreadable return is an `error` with `not_data`. Bytes travel as base64.
