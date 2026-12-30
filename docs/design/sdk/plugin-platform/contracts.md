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
card and the view's header say what the level means.

| Level | A page can | A page cannot |
| --- | --- | --- |
| `contained` | Load its plugin's files; reach the plugin's hosts and those the person approved; ask CLIO through the bridge | Reach any other host in any way tried; call CLIO's service; read CLIO's window or storage; leave its frame |
| `requests_only` | The same, and open a connection to any host, by a peer connection or one made ahead of time | The same requests, calls, reads and navigation as above |

A bare connection is not only a sign of contact. The name it looks up, and a peer connection's
packets, carry a little data each, so a page that repeats them can send data out slowly. The
table of proven engines is `gact/views/containment.py`; an engine it does not have is
`requests_only`.

**A host the plugin did not declare.** The engine blocks it and reports it to
`POST /v1/views/{opening}/report`. The server reads the host from the report and asks the
person. In a conversation, or a left-bar page's context session, that is a permission request
(tool `plugin_view_host`, answers `allow` and `deny`, `consent.scope` `plugin_host`). Without
one, it is an event on `GET /v1/events`:

| Event | Payload | The app |
| --- | --- | --- |
| `view.host.requested` | `{opening, plugin, plugin_title, title, host}` | Asks, and posts `{host, allow}` to `/v1/workspaces/{workspace}/views/openings/{opening}/hosts` |
| `view.host.settled` | `{opening, host}` | Takes the question away |
| `view.reload` | `{opening, approved}` | Loads the opening's frame again. Sent in every case after a yes |

A yes is kept with the plugin's trust and goes when the plugin is removed. A no holds for that
plugin in that conversation, or workspace, while the server runs. One question per host and
plugin, three open at once. `reachable_hosts` (`gact/views/hosts.py`) is declared plus
approved, for the page and the worker alike. An approved host has `:port` when it is not 443.
No question is asked for this computer, for an address without TLS, for a host one of the
person's network rules denies, or for a navigation: a host is never a frame, and a page opens
an address with `clio/link`.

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
