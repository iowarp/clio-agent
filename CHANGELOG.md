# Changelog

All notable changes to clio-agent's GACT-contract surface are
documented in this file. Internal changes that don't affect the
TUI/HTTP surface aren't tracked here.

## Unreleased

### Changed

- The PDF of a Markdown file is the rendering of the app's reading view: formulas, diagrams, ticked
  tasks, footnotes and coloured code are drawn and the front matter is left out. Its `converter` is
  `chromium-reading-view`. A kept PDF of a Markdown or HTML file is used again only while the
  pictures and other files it read, and CLIO's own rendering, are as they were. The `content_url` of
  a file preview names its PDF with `pdf_sha256`, which the route now needs. `omitted` names a diagram or formula
  that is shown as source. `GET /v1/artifacts/{id}/document` has the file's `path` in the workspace.
- A plugin's page can draw a Markdown document as CLIO does, with `@clio/view-kit-markdown.js`.
- `clio/look` says what its picture lacks with more reasons: `page_empty`, `picture_not_readable`,
  `video_not_readable`, `media_not_drawn`, `font_not_readable` and `scroll_not_kept`.
- A folder that was connected as a source and then deleted no longer stops commands, plugins and MCP
  servers from starting on Linux. Where the sandbox does not start at all, a plugin's failure and the
  refusal of a turn whose required server is missing (`required_mcp_server_failed`) say so, in place
  of the sandbox's own words or `Connection closed`.
- CLIO says when its sandbox is weaker than it could be: the `sandbox` row of `/v1/health`,
  `/v1/system/sandbox` and the doctor has `weaker`, and is `degraded` with `sandbox_check_failed`,
  `sandbox_weaker_than_before` or `sandbox_proxy_failed` while `active` stays true. `clio-agent
  doctor` checks the sandbox itself in place of `skipped`.
- `POST /v1/sessions/{sid}/comment-sessions` answers a send that failed with the error envelope in
  place of 503 and the threads: 403 with the refusal's code and `details.facts` when the sandbox
  refused it, else the status of what failed. The failed threads are in `details.threads`.
- A question that several conversations wait for is a permission request in each of them, with the
  same `shared_question`. The first answer resolves all. An interaction's payload says how many
  others show it in `also_asked`.
- A plugin's tab whose page follows the answer or has CLIO listen opens in a new conversation before
  its first message: `needs_conversation` is `false` for it in `GET /v1/plugin-tabs`, and its opening
  keeps `clio/answer` and `clio/listen` on, so what the person says to it is sent as the first
  message. Only a plugin whose code reads the conversation itself (`session`, `calls`, `tasks`) makes
  its tabs wait: `clio.host.WAITS_FOR_CONVERSATION` replaces `IN_CONVERSATION`.
- The permission requests `plugin_view_host` and `plugin_own_access` have `plugin_title` in their
  input, the name the plugin's card has.
- The Science log is the `science-log` plugin of CLIO's marketplace, on the public plugin API.
  Studies people already have are read as before; nothing is rewritten. Removed:
  `GET /v1/sessions/{sid}/science-log`, `POST .../science-log/report`,
  `POST /v1/studies/{study}/table-query`, the events `science.entry`, `science.record` and
  `science.view`, and the tool `write_study_report` (the plugin has `write_report`).
- `GET /v1/sessions/{sid}/export` and `transcript.json` have `plugins`, by plugin id: the `text` and
  `data` a plugin's data function `export` gives, or the `records` it wrote. A script that read a
  study from `science_log` reads `plugins."science-log".data`, which has the same keys; `calls` in it
  has each cited call's `environment` and `files`.

### Added

- A PDF kept of a document says in its manifest and its file preview whether it can be bettered:
  `can_render_again` is true once the computer has a font for a script the PDF shows as question
  marks. `POST /v1/artifacts/{id}/renditions` and `POST /v1/workspaces/{id}/file-previews` take
  `again: true`, which makes the PDF anew in that case and moves the document's comments to where
  their words are on the new pages; otherwise they answer the kept one. Nothing renders by itself.
- `clio.tool(subject="path")`: the parameter whose value follows a call's title in the conversation.
- `GET /v1/plugin-tabs?workspace_id=&agent_ref=&add=&remove=`: the tabs a new conversation will
  have, before its first message. `POST .../views/openings` takes a tab without a `session_id`,
  and refuses one that needs the conversation with `view_needs_conversation`.
- A permission request a plugin's view caused has `asked_by`, the view.
- A data function's request the person did not allow is `refused`, with a message for the person
  and `details.detail` for the plugin's author. In Python the reason of a method nobody allowed is
  `HostReason.method_not_allowed`.
- `POST /v1/data-sources/table-query {uri, session_id, ...}`: the rows a plugin gives behind an
  address of its own, for charts, tables and maps. `call.view_rows` says that a call gave new ones.
- A plugin's tab row carries `links`, the schemes of links that open it.
- `GET /v1/health` and `clio-agent doctor` have a `certificates` row: what CLIO's own HTTPS
  requests trust. They now trust the certificates shipped with CLIO, the operating system's and
  what `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` name, together.
- `GET /v1/workspaces/{wid}/references?q=run.h5::/entry/da` lists the objects of a group inside
  an HDF5 file, for a mention that is being typed.
- A viewer's data function gets the path of a file that the open one names
  (`host.file.linked`). One outside the workspace is asked about: the permission request
  `plugin_view_file` in a conversation, and `view.access.requested` with a `file` above a view
  outside one. `clio/memory` takes `everywhere`, for settings of a view on this device.
- A plugin is accepted in the conversation. The permission request that asks about one carries
  its card in `tool_call.input` (`trust_kind`, `card`, `difference`, `answers`, ...), for a file
  the person saved or a project brought (`tool_name: plugin_file`) as for one the agent wrote.
  `GET /v1/plugins/questions/{id}` reads an open one again for an app's engine, and
  `POST .../review` has CLIO read the plugin's code (`plugin.review.updated`). Accepted, it is in
  effect at the next message of every open conversation it applies to; `session.updated` names
  what changed in `files`.
- `GET /v1/sessions/{sid}/diffs` also returns `changes`: every file the session created,
  modified or deleted, whichever tool or command did it, with how the change was detected
  (`content_hash` or `metadata_hash`), who made it and the file's version before and
  after. It is read from the artifact record and outlives a restart.
  `POST .../diffs/revert` accepts the `id` of these rows and can put a deleted file back.

- `POST /v1/external-agents`, `PATCH` and `DELETE /v1/external-agents/{id}`: a person's
  own peers, an A2A agent at an address or an ACP program, kept in the user's
  configuration with the token in the vault. `GET /v1/external-agents` rows gain `source`,
  `editable`, `removable`, `token_set`, `agent_card`, `title_source`,
  `description_source` and `card_changed`, and the answer gains `locked`.
- `POST /v1/external-agents/card` reads an A2A agent's card (name, description, skills,
  interfaces, what it needs to be called, problems) before a peer is added. An A2A peer's
  name and description come from its card unless the person gives their own.
- A session created with `from_script` trusts what that script's own agent brings (its
  peers, MCP servers and subagents) and no installed plugin.
- `GET /v1/sessions/{sid}/summon-targets` also returns `unavailable`: what the agent has
  that nothing in the conversation can start (subagents and peers without the `delegation`
  plugin, for example), by kind, with a `reason`, a `message`, the missing `tool` and the
  installed `plugins` that bring it.

- Hooks run at every point of a turn and a conversation. New events: `TurnStart` (sections of
  the prompt, narrower tools), `StepEnd` (add, compact, end the turn), `TurnSettled` (follow up
  with a turn), `SessionFork` (refuse or ask before a fork, a rewind or an undo) and
  `PostCompact`. `UserPromptSubmit` may answer without a model, `UserPromptExpansion` may ask,
  `PreCompact` may refuse, set the focus and what is kept, or give the summary, and the
  `Subagent*` hooks may refuse, ask, change the task or the answer and send the subagent back.
  A message that hooks saw has `metadata.hook_prompt` (`typed`, `by`, `context`, `question`,
  `answer`). New settings: `hooks.turn_start`, of a conversation too, and `hooks.plugin_turns`.

### Removed

- `GET /v1/workspaces/{wid}/h5grove/*` and the capability `x_clio_hdf5_viewer`. HDF5 files open in
  the viewer of the `hdf5` plugin of CLIO's marketplace, which reads them in its own process. An
  app from before this change opens them as binary files. `h5grove` is no dependency any more.
- LibreOffice. CLIO no longer downloads, bundles or runs it, and an update deletes the private
  copy an earlier version installed (commit `7f8ca1aad` removes it). A LibreOffice the person
  installed is not touched and not used. `CLIO_DOCUMENT_SOFFICE`, `CLIO_DOCUMENT_OFFICE_ROOT`,
  `CLIO_DOCUMENT_OFFICE_PROFILES`, `CLIO_DOCUMENT_SCRATCH`, `CLIO_DOCUMENT_SHORT_TEMP` and
  `CLIO_DOCUMENT_TYPST_FONT` do nothing any more, and Markdown is no longer converted with Pandoc
  where that is installed. The documents helper in its place is part of the `clio-agent` package
  (9 MB more to download), and a release no longer publishes `office-*` files or
  `office-plan.*`. In `GET /v1/health` the `managed_packages` progress has no `office` component
  any more, and none in its place.

### Changed

- 3D files (STEP, STL, 3MF, OBJ, PLY, glTF) open in a viewer of the default marketplace's `cad`
  plugin, and the agent looks at one that is not open in its own browser, as at any file of a
  plugin's viewer. It needs no window of the app for that any more; it needs CLIO's Chromium.
- `UserPromptSubmit` hooks run when a message is sent, before it is accepted and also while a
  turn runs, on the text as typed. A refused message is not accepted:
  `POST /v1/sessions/{sid}/messages` and the promotion of a queued message answer
  `403 hook_denied` with the reason, where the turn used to end in `error`.
- `PostToolBatch` hooks run after each step with its calls, not once at the end of the turn.
  `SubagentStart` and `SubagentStop` run in the conversation that gives the work out, before the
  subagent is admitted and before its answer is delivered.

- A Linux install without Desktop uses the release's runtime archive again, as macOS does. It
  downloaded the archive, found two folders of it missing and then installed from PyPI.
- Word, Excel, PowerPoint, OpenDocument, RTF and CSV files are converted to PDF, and workbooks
  recalculated, by CLIO's own documents helper: one process per file, without a network and with
  only its document and fonts to read. Markdown and HTML files are printed by the browser CLIO
  manages. `POST /v1/workspaces/{id}/file-previews` and a document's manifest gain `omitted`: what
  the document has and its pages do not, beside `missing_characters`. A failed conversion names
  its cause in `details.reason` (`password_protected`, `damaged_file`, `timed_out`, ...).
  `prepare_document` recalculates `.xlsm` workbooks too.
  The helper is built from `ooxml-core` 3.11.0 with 33 patches. Each waits on an issue for the library
  (`tools/document-helper/patches/README.md`; none is filed yet) and goes when a release corrects it.
- `PUT` and `POST /v1/policies` refuse a rule with a field no rule has (422, `policy_errors`
  names the field and the one that was probably meant). `pattern` on a `domain` rule was
  saved and matched nothing.
- The command of a `hooks.json` entry, and of an imported Claude Code plugin's hook, runs in
  the conversation's sandbox and no longer sees the server's environment. A hook that wrote
  outside the workspace, or used a token from the server's environment, now fails, and its
  record says which: permit the folder, or name the variable in the entry's new `env` list.
  `GET /v1/hooks` rows gain `env` and `sandbox`. `SessionStart` and the other events now
  give a hook the workspace's path in `cwd`, which was empty.
- Naming a subagent, workflow, flow or plugin with `@` where the conversation's agent has no
  tool that starts it is refused with `422 summon_unavailable`; before, the agent was told to
  call a tool it did not have. Such names are no longer among the summon targets.
- An agent whose definition names a peer the person removed, or a plugin that was
  uninstalled, resolves without it. `removed` in the resolution says why (`peer_removed`,
  `plugin_uninstalled`), and `left_out` in the answer to `PUT /v1/agents/script` lists it. A
  name a definition gives for the first time is still refused with `plugin_not_installed`.
- `GET /v1/workspaces/{id}/artifacts` answers `404 not_found` for an unknown workspace, not
  an empty list.
- A data, report, image or similar file that a shell command names and writes is
  registered as an artifact, and a file's earlier version is registered before the first
  change to it. Neither is attached to the turn's answer.
- A2A agents are called through the protocol's own SDK (`a2a-sdk`): protocol 1.x over
  JSON-RPC and HTTP+JSON, and 0.3. ACP programs are spoken to through
  `agent-client-protocol`.
- When a turn of an ACP peer is cancelled, the program gets up to 5 s to answer and is
  kept if it does; before, it was ended at once.

### Fixed

- A comment on words that stand several times on a PDF's pages is carried to the same place in a new
  version, by what is beside them, not to the first. One that quotes question marks drawn for
  letters without a font is about those letters, for the agent and on a new version.
- `POST /v1/artifacts/{id}/table-query`: the rows of files with the same content are kept once, but
  the answer names the artifact that was asked for, so a chart, a map or a table opens when another
  workspace holds the same file.
- A selection or a comment sent with a message reads as the person made it: the `routing` block of a
  `comment_session` part has a `detail` with a line for each mark ("11 selected points of 30"), and
  the text that repeated the marks is no longer a block of its own. The agent reads what it did.
- When what a compaction must keep counts more than the model's window, CLIO no longer compacts again
  at every step of the turn.
- `PreToolUse` hooks run before every check on a call, and the network, sandbox,
  read-only, Spotter, folder and approval checks judge the arguments a hook left. They
  now also see CLIO's built-in and plugins' Python tools, and read-only calls when their
  `match.tool` names the tool; `PostToolUse` sees built-in tools' results. An `ask` asks
  the person (in `bypass` the answer is yes, recorded as
  `hook_ask_approval_mode_bypass`; `"always": true` asks there too), and its permission
  row carries `hook`. A call that cannot be changed is refused with
  `hook_change_unsupported` when a hook changes or answers it, an outside agent's call
  included (its `external_agent.permission_declined` had
  `hook_intercept_unsupported_for_peer`). An approved `defer` goes through every other
  check with the arguments the approver gave.
- Submitting a private plugin to the public marketplace no longer sends what only lies in its
  folder: credentials (`.env`, private keys, token files), version control, caches, virtual
  environments and editor files. `GET` and `POST
  /v1/plugins/local/{name}/marketplace-submission` list them in `left_out` and among the
  validation's warnings, and a plugin that uses such a credential is refused
  (`plugin_names_credential`).
- A request made while a conversation is being recovered after a restart (undo, rewind,
  fork, retry, an A2UI action, opening a message, search, the shared view and others)
  waits for the recovery instead of failing with `503 transcript_not_ready`. Undo no
  longer counts the restart notice as a message.
- `/v1/workspaces/{id}/ndp-endpoints` and the routes under it answer `404 not_found` for an
  unknown workspace, not 500.
- A plugin change applied with `apply: "note"` leaves the model's cached system prompt and
  tool list as they were until the next compaction: the agents, flows, workflows, scripted
  tools and skills an added plugin brings are named in the note only.
- The list of summon targets shows what the card of a script's own A2A peer says when its
  class gives no description.
- The first line of a message removed by a rewind, undo or delete could still be read in
  task reads and exports as an assignment's wake reason.
- Reading the settings no longer empties a vault kept in memory or locks an unlocked one.
- On Linux without a session bus, looking for a GitHub sign-in no longer starts one: each
  server left several `dbus-daemon` processes behind.

## [0.9.7.8] - 2026-12-14

### Fixed

- The first message of a new conversation no longer comes back as
  `503 agent_bootstrap_syncing` while the default marketplace syncs, and no
  longer delays that sync by up to 90 s. `POST /v1/sessions/{id}/messages`
  starts the sync at once and holds the message (up to 20 s) until the
  conversation is upgraded; only a longer sync returns the typed, recoverable
  503.
- After an in-app update, a provider whose support packages are being restored
  no longer reads as signed out or replaces the person's chosen default model.

## [0.9.7.7] - 2026-12-14

### Fixed

- On packaged macOS startup, the first chat now waits until bootstrap-standard
  upgrades to the default marketplace agent surface before accepting the turn.
  This prevents first-turn tool drift where `read_file` could be absent during
  background marketplace sync after Gatekeeper quarantine relaunch.
- `scripts/smoke_first_chat.py` again enforces the real packaged behavior by
  requiring `read_file` in first-chat tool offers (no `run_python` fallback).

## [0.9.7.6] - 2026-12-14

### Changed

- Pin clio-schemas 0.9.7 from PyPI, Desktop and Web from gact-tui v0.16.1, and
  CLIO Marketplace v0.11.1 (clio-relay 2.0.8).
- The Compute page and other plugin pages open before a model is chosen. Plugin
  actions that really need a model now return a plain-language "Choose a model
  first" message instead of a runtime traceback.
- Compute and task rows project relay jobs as per-job runs and carry relay
  scheduler details (`scheduler` and `partitions`) at top level in the shared
  site record path.

### Fixed

- The Windows installer unpacks the release runtime again when the console uses UTF-8 (chcp 65001 or Windows' "Use Unicode UTF-8" setting). It used to fall back to a slower PyPI install. A setup step that ended on its own no longer aborts the install, and running the installer again after an interrupted install now works.
- Relay job-log reads now pass the relay `op` identifier through to files_read,
  and UI MCP polling traffic no longer appears as misleading "Runs" rows.

## [0.9.7.5] - 2026-12-10

Version 0.9.7.4 was tagged but not released: only its ghcr.io container images were published, from the same source with outdated built-in guide pages. 0.9.7.5 ships the changes below with the guide pages re-exported.

### Added

- `GET /v1/schedules` lists every scheduled run, `GET /v1/schedules/{schedule_id}/runs`
  returns its run history, and `POST /v1/schedules/{schedule_id}/run` runs it now.
- Marketplace updates run in the background. A pinned marketplace commit is the
  floor a marketplace can update from, a marketplace can follow a branch, and a
  marketplace that declares `min_clio_version` above the running CLIO keeps its last
  compatible revision. Marketplace rows carry `floor_commit`.
- A plugin tool that needs a connection the person has not made returns a
  `connection_required` error, and one whose connector is turned off returns
  `connector_disabled`, each naming what to connect or turn on.

### Changed

- `run_code` is now `run_python` ("Run Python"). Existing `run_code` permission
  grants keep working. `/v1/tools` carries each MCP tool's declared title.
- Pin clio-schemas 0.9.6 from PyPI. The picker gains a table variant with
  collapsible row groups, a field's enabled state can follow a bound value, and a
  Connect card row can be a model provider. The A2UI ad names the schemas release,
  so a plugin server sends these only to a host that validates them; an older host
  keeps the list picker.
- Desktop and Web include gact-tui v0.16.0.
- Pin CLIO Marketplace v0.11.0 (66ecd70), which carries clio-relay 2.0.1 and its
  Compute catalog with the picker table rows.

### Fixed

- CLIO Desktop updates install the bundled installer again. The update feed had
  served the lite installer since 0.9.4.3, which left a bundled installation's
  runtime behind, so the update reported "Update did not finish". Both
  `latest.json` and `latest-lite.json` now serve the bundled installer, and new
  builds read `latest.json`. Linux deb and rpm installations get their own
  update entries; the Arch package still updates by hand.
- On Windows, the memory store keeps its shared-memory files (about 3 GB) with
  CLIO's runtime state instead of the system temporary folder, so they follow
  the drive CLIO is installed on. A store started by an earlier version keeps
  its folder until it restarts, and the uninstaller cleans both places.
- The installers download and unpack into a `_staging` folder inside the install
  location instead of the system temporary folder, so an install on D: no longer
  needs about 600 MB free on C:. It is removed when the install ends, and an
  interrupted install's leftovers are cleared by the next install or the uninstaller.
- CLIO's bundled runtime no longer imports packages from the person's own Python
  user folder (`pip install --user`). A user copy of Playwright used to take the
  place of the bundled one, so the browser tool fetched Chromium for the wrong
  version. Other Python installations on the machine are unaffected.
- A shell command can run uv with another Python version again
  (`"$CLIO_UV" run --python 3.11 ...`). uv keeps those Pythons in one folder of
  CLIO's that every session shares and the sandbox lets shells write, not in the
  person's own uv folder, which the sandbox refused ("Access is denied" on its
  `.lock`). They are not added to the person's PATH or registry. In the Windows
  sandbox the first download still ends with "Failed to create Python minor
  version link directory" (the sandbox blocks that shortcut); the Python is
  installed and the next run uses it.
- Linking GitHub once is enough. The agent's `gh` in shells and kernels now uses
  the same GitHub link as GitHub Copilot and GitHub data sources, through a `gh`
  config folder CLIO owns (`GH_CONFIG_DIR`; the short-lived access token only,
  removed on sign-out). When the link cannot serve one of them (not linked,
  expired, missing OAuth access such as `repo`, or a host `GH_TOKEN` that `gh`
  prefers), CLIO says which access is missing and how to link again.
  `GET /v1/storage/providers` adds `github_link` to the GitHub row: `linked`,
  `link_step`, `account_url`, and per consumer (`copilot`, `sources`,
  `agent_gh`) `usable`, `reason`, `message`, `token_kind`, `missing_access`,
  `access_limit` and `link_step`.

### Removed

- Lite (attach-only) CLIO Desktop installers. CLIO publishes only the bundled
  desktop, which carries its backend, and the standalone Web interface. The
  Windows-on-ARM and Intel macOS desktop builds go with it (no bundled build
  exists for those hosts); use Web there. `latest-lite.json` is still published,
  with the same bundled content as `latest.json`, for installations up to 0.9.7.3.

## [0.9.7.3] - 2026-12-08

No GACT-contract surface change; same pins as 0.9.7.2. 0.9.7.2 reached PyPI
and ghcr but its desktop bundles failed the release build's brand check, which
still looked for the removed "Gnosis Research Center" tagline, so its GitHub
release was never published. The check now reads its marker from
`branding/clio/brand.json`.

## [0.9.7.2] - 2026-12-08

Ships iowarp/gact-tui v0.15.0, CLIO Marketplace 0.10.0 (with clio-relay 2.0.0)
and clio-schemas 0.9.0. The agent can now run work on HPC sites through
clio-relay, reach many more tools and data sources through connectors, look at
the views it produces, and be driven from Python. Its generality is not yet
proven: one recorded end-to-end case is complete (a wing designed in CAD, then its
airflow simulated on the Ares cluster), and a second in another field (copper and
CO2, relaxed with Quantum ESPRESSO on Ares) is still running. Treat datasets,
codes and sites beyond these as untested.

### Added

- A plugin's page and tabs can name their title in other languages: an optional
  `titles` map of language tags (`{"es": "Cómputo", "pt-BR": "..."}`) beside `title`.
  CLIO lists each page and tab in the language of the request's `X-Clio-Locale`
  (`pt-BR` falls back to `pt`), and uses `title` for any other language.
- Run CLIO agents and flows from Python: `pip install clio-agent` ships the `clio`
  module (`ClioClient`, `AsyncClioClient`, `ClioOptions`, `RunResult`). Opening a
  client attaches to the CLIO server at `options.url` or starts one on this machine
  (`clio-agent serve`); a server a script started stops when its last attached
  client leaves. `run`, `run_flow`, `stream_flow` and `session` never ask anyone
  anything. See `src/clio_agent/client/README.md`.
- `POST /v1/sessions` accepts `flow` (`{id, options}`: the session runs that flow as
  its own work, checked with `run_flow`'s own check and its typed refusals),
  `unattended`, `max_turns` and `max_budget_usd`. An unattended run runs under `bypass`
  whatever was asked (deny rules still apply) and grants folder access, answers every
  Question at once ("the user is not available") and trusts the plugins it needs,
  listing them in the session's `unattended_trusted`. A tool's own input request
  (search asking to use a source) takes the default the tool declares, listed in
  `unattended_approved`; one with no default is declined.
  A Question it answered reports `answered_by: "unattended"`, not a person.
  A run limit fails the next
  model step of the tree with `run_limit_reached`.
- `GET /v1/sessions/{sid}/usage`: model turns, tokens and cost over a session tree.
- The 0.3 session projection publishes a session's own flow (`metadata.agent_flow`:
  id and options), so the UI can show its runs' railroad.
- `POST|GET /v1/server/clients`, `DELETE /v1/server/clients/{id}`: the attached-client
  count. A server started with `CLIO_STOP_WITH_LAST_CLIENT=1` stops when its last
  client leaves (or exits).
- A file a flow writes with `ctx.workspace.write` is recorded as an artifact of the
  flow's session.

### Changed

- A conversation's connector values are kept for its whole tree: a parent and all
  its subagents read and write the same values, so they launch each connector the
  same way and share one server of it, and through it one desktop app (one KiCad
  server, one pcbnew). A value set in one session also moves the tree's other
  running turns to the new server. Before, a parent's values (such as
  `kicad.kicad_cli`) did not reach its subagents, so each launched its own server and
  stopped the other's back and forth. Nothing limits spawns: the shared server starts
  on first use and is reaped once the tree's last turn ends.
- `connected_data_write` follows the session's approval mode, as an MCP tool does:
  plan mode refuses it, `ask` and `auto-edits` ask, `bypass` runs it. A
  `write_through` save changes the original (a GitHub save is a commit), and it had
  run unasked in every mode, plan mode included.
- A path argument an MCP server declares as a `local` file (`ai.iowarp.clio/paths`)
  meets folder access as `fs_read_file`'s does: outside the workspace and approved
  folders, the call asks for the folder first, read-only tools included. URLs and
  `remote` paths are unchanged.
- Every door that accepts an A2UI message (the producer tools, `POST` to a surface,
  replay) now bounds its nesting before the catalog's JSON Schema runs, and runs the
  chart guard (`check_chart_spec`) on each `clio.chart.v1` spec. Deep nesting had
  raised an untyped `RecursionError`, and a spec the guard refuses reached the
  schema's slow recursive rules. A theme's `iconUrl` is checked like every other URL
  slot.
- Installing a marketplace refuses one that contains a link to a folder, or to a file
  outside the marketplace (`marketplace_invalid`). The snapshot copied each link's
  target, so a marketplace could copy a file of this computer into itself. A link to
  a file inside the marketplace still installs.
- `metadata` on session create and update refuses server-owned keys (`agent_flow`,
  `unattended`, `run_limits`, ...) with `metadata_reserved`.
- A flow refuses options it does not declare (`flow_options_invalid`).
- `clio-agent -q` runs through the library: every permission is granted, questions
  get the not-available reply, and new `--agent`, `--model` and `--workspace` flags
  apply. Its JSON drops `selected_expert`.
- `serve.ensure_server` starts `clio-agent serve`, not `clio-agent-gact`.
- The browser's actions (`browser_open`, `browser_navigate`, `browser_act`,
  `browser_close`, `browser_evaluate`) follow the session's approval mode, as an MCP
  tool does: plan mode refuses them, `ask` asks, `bypass` runs them. Called from a
  `run_code` script they had run unasked in every mode. Its reads are unchanged.
- Pin `clio-kit==2.14.0` from PyPI (main 968b602d), in the lock and in the launcher
  that `install.sh` and `install.ps1` provision, which had stayed on 2.12.7. 2.14.0
  adds `mcp-server --prepare` and self-heals half-built server environments, and
  drops Clio Coder support (iowarp/clio-kit#449). It carries 2.13.1's paraview
  3.3.0, which joins a
  running pvserver, keeps its last picture when its server stops and says
  "stopped" plainly, with 2.13.0's ocean, weather, grids and copernicus servers.
  It carries the 2.12.x fixes: every MCP server picks up opentelemetry-api 1.45.2
  (CVE-2026-126360); the adios and paraview servers install ADIOS2 from wheels on
  macOS; the hdf5 server keeps its metrics under its granted cache directory
  instead of creating `~/.hdf5_mcp`; every Python server runs on Python 3.12; and
  the ADIOS server no longer builds ADIOS2 from source on Windows (no Windows
  wheels exist), so its ADIOS2 tools report `Adios2Unavailable` there and the
  first ADIOS prepare on a new Windows install takes seconds, not minutes.
- Pin clio-schemas 0.9.0 from PyPI (tag v0.9.0, iowarp/clio-schemas#64). A surface's
  `approval.respond` now goes to the agent, never the permission lane, so a surface
  control can no longer answer a pending tool-call permission. A2UI messages that
  use the `regex` function or `TextField.validationRegexp`, an `href` in a chart
  spec, a nested GeoJSON `GeometryCollection`, or a `theme` key other than
  `primaryColor` are refused with a typed validation error. The chart guard runs
  on every door (#2398) in place of the schema's recursive chart rules. New
  components: `clio.choice-table.v1`, `clio.dialog.v1` and `clio.picker.v1`.
- Desktop and Web include gact-tui v0.15.0 (tag on main 47c1e64, iowarp/gact-tui#1384).
- The default marketplace is CLIO Marketplace v0.10.0 (tag on main f651889,
  iowarp/clio-agent-marketplace#159): the `clio-relay` plugin (1.6.284, on
  clio-relay 2.0.0) and Compute page,
  `spack`, `cad` and `teardown`; the `ssh` plugin is retired.

### Removed

- The `ssh_execute` built-in. Remote work goes through the `clio-relay` plugin.
- `routing_mode` in the Python client, and the `"main"` default of a session
  request's `agent.id`.

### Fixed

- `GET /v1/spotter/availability` no longer fails with a 500 on Windows. Each check
  rewrote the provenance handoff file, and concurrent rewrites (or a rewrite while
  a reader had the file open) hit `PermissionError` (WinError 5). Writers now take
  turns, an unchanged file is not rewritten, and the replace retries a transient
  Windows sharing violation.
- When a person types or picks a computer in a plugin dialog and clicks Test, that
  click approves the connections the plugin resolves for it (the host and any
  ProxyJump hops) for 120 s, recorded as `permission.resolved` with reason
  `person_picked`. A resolver that fails or takes over 10 s approves nothing, and
  other destinations still ask. The clio-relay side lands with clio-relay 2.0.1;
  with 2.0.0 Test still asks, as before.
- `prepare_document` now accepts files CLIO's own tools saved for the workspace, such
  as a PDF that `web_fetch` downloaded into the workspace's `tool-output/` state. It
  used to refuse them as "not inside the active workspace", so the agent had to copy
  them into the project first. Other workspace state stays refused.
- The KiCad connector (kicad-mcp-pro cdc8b592) reports a failed tool call as an
  error (`isError`) carrying KiCad's own text, exit code and output. It used to return
  many failures as ordinary text and decide which were errors, and their codes and
  hints, from keywords in the wording; a DRC failure could say "Install KiCad". Codes
  and hints now come from the raised error's type, every kicad-cli attempt's output is
  kept, and an unknown argument is refused with the accepted ones named. IPC failures
  are no longer classified from their message, and error messages no longer state a
  "likely" cause the check never found. `kicad_fp_get_info`, which called a kicad-cli
  verb KiCad 10 does not have, is removed. A library that is not found names the
  tables searched, and the 3D extra installs on a Python its dependencies support.
- When one part of a task fails, the agent keeps finishing the parts that do not
  depend on it, then reports what is done, what failed and why. It used to stop
  with the rest unfinished.
- `set_connector_value` no longer cuts off the connector's running calls. Its new
  server replaces the old one, which used to stop under a call still in flight (the
  call ended as `mcp_server_stopped_under_call`). New calls now go to the new server
  at once, and the old server answers the calls it is running and stops after the
  last one ends.
- An output path a tool call names is passed to the server as the agent wrote it.
  CLIO used to rewrite a relative path, and fill in an omitted one, against the
  workspace or a workflow node's folder. A relative path now lands where the server
  itself resolves it, in its working directory.
- On Windows, a shell command whose program the sandbox cannot start at all
  (`ERROR_CANT_ACCESS_FILE`, 1920, which is what a packaged app such as winget
  gives inside the fence) now has a `launch_blocked` boundary. It tells the agent to
  run the command again outside the sandbox with the person's allow. Before, the
  failure had no diagnosis, so the agent asked for folders or turned to a manual
  installer instead.
- An offer the turn does not wait for now tells the agent what the plugin is for
  (its description and the opening of the instructions its servers last sent), and
  that while the offer waits it must not do that plugin's work some other way, by
  shell, script or another tool. Before, "go on with what you can do without it"
  let the agent probe a compute site over ssh while the offer of the plugin that
  reaches it was still on screen. Other work goes on as before.
- CLIO launches `clio-kit`, and every other launcher its own environment ships,
  from that environment (or a scoped install's own `uv-tools`), never from PATH.
  Before, a `clio-kit` the person had installed themselves (a global uv tool, an
  older checkout) ran instead of CLIO's pinned one, with other servers and a much
  slower first ParaView start. Spawns, provisioning, the listing cache, the doctor
  and fleet paths share the one resolver on every OS.
- The same holds for `uv` and `uvx`, which CLIO's environment installs from the
  `uv` wheel as plain scripts rather than entry points. Before, a connector
  declared as `uvx ...` (KiCad's, for one) and the server-runtime Python install
  ran the person's own `uv`/`uvx` from PATH.
- Connectors and plugins the person adds in answer to offers made together in one
  step all reach that turn. Before, when the turn had taken no server's tools
  whole, each join made its own tool refresher and only the last one's tools
  reached the agent; the others joined the fleet but stayed out of its tool list.
- A choice question from any MCP elicitation keeps what each option means and
  which one is recommended. A titled option's `description` reaches the
  question's option, and the recommended option is the field's `default`, or
  the one a server's `io.iowarp.clio-relay/choice` `_meta` names. Options gain
  `recommended`; form fields carry `enum_descriptions` and `recommended`.
- An MCP elicitation with a choice field reaches the person again. The stored
  question's options now keep `recommended`; before, every such elicitation
  failed validation and its task sat in `input_required` with no card.
- Enabling a connector no longer fails as unreachable when its server's calls
  move to the proxy route while the check reads its tools: a live read whose
  connection was retired under it reads once more before the check decides.
- A structured MCP result without text now reads as what the call found, not a
  key-path outline ("Site › address: null"). Records read by name and version,
  envelope and integrity fields (`schema`, `op`, `sha256`, `_*`, cursors) and
  empty values drop, and long lists are bounded. The exact value stays in
  Technical details.
- A session in a workspace without a root folder now mounts its MCP servers. The
  default executor declares the user-scope `mcp.yaml` servers, so `always_load`
  services attach there as they do in a rooted workspace, and the session's
  plugin servers merge into it instead of failing as `mcp_server_not_declared`.
- An MCP app whose text wraps past its declared height is no longer cut off. The
  sandbox watches the view's content and, when it overflows the frame, sends the
  host `clio/notifications/view-content-height` so the card grows to fit.
- A missing temporary folder no longer crashes clio-core with a ZeroMQ "Bad file
  descriptor". CLIO creates the daemon's IPC folder (`<TEMP>\clio_<user>` or
  `CLIO_MEMFD_DIR`) before it starts. When the folder can't be created, ARC reports
  `clio_core_ipc_dir_unavailable`, naming the folder and the OS error.
- A live MCP configuration change (`PUT /v1/mcp/configuration`) can no longer leave a
  workspace's tools waiting forever on the server it replaces. Stopping or resetting
  that server waits at most 20 seconds (`mcp_namespace_retire_timed_out`), and a stop
  routed to a retired executor's idle event loop returns at once. A tool call or step
  that is still not started after 15 seconds traces where it waits
  (`call_stage_stalled`, with the thread's stack).

## [0.9.7.1] - 2026-11-13

No GACT-contract change. Fixes for 0.9.7:

### Fixed

- On macOS, document conversions and renders inside the agent's sandbox no
  longer fail with "Operation not permitted", and stopping such a job no longer
  leaves LibreOffice running (#2302).
- The default marketplace is pinned at the v0.8.0 commit, the same as the
  submodule, so the PDF save-location fix is active (#2291).
- A scoped installation's clio-kit is on the agent's PATH at start-up, so
  plugin MCP servers (ADIOS, HDF5, Parquet) start in CLIO Desktop (#2295).
- Without git, a GitHub marketplace is installed from GitHub's archive, so the
  default agents install on Macs without the Command Line Tools (#2297).
- The macOS prebuilt install writes every runtime entry point, including
  `clio-agent-gact` (#2288).

## [0.9.7] - 2026-11-13

### Added

- `GET /v1/settings/tools?server=<name>` returns the Tools settings page for one
  MCP server by name, for a server the person or a workspace configured rather
  than a plugin. Its rows have the same permission, I/O and per-mode outcomes as
  a plugin's; until a conversation loads the server, its name is in
  `servers_not_loaded`. Pass exactly one of `ref` and `server`.

### Changed

- Agent actions no longer have hard time limits. A long job runs until it
  finishes or you stop the turn:
  - Document conversions and renders (LibreOffice, the document helpers,
    LaTeX builds) used to be stopped after 60 to 120 s. Now a running conversion
    shows "Still running after …" on its tool row, and Stop ends it together
    with all its processes. A PDF preview you requested stops when you leave.
  - A conversion whose processes do no work for 30 s is reported on its tool
    row as stalled, and the server logs `document_process_stalled`. It is not
    killed. On macOS the notice names the likely cause, a sandbox denial that
    leaves LibreOffice waiting on its pipe. If you stop it, the error says it
    was stuck.
  - The LibreOffice version check that gates a conversion is waited for, so a
    slow cold start is never reported as a missing Office. This replaces the
    60 s probe limit from #2221.
  - File search and glob (`fs.search_timeout_s`) and browser actions
    (`browser.action_timeout_s`) default to `0`, meaning no limit. A positive
    value restores an operator's limit.
- A Claude Code stream that goes silent no longer fails the turn after 2
  minutes (#2211). After 30 s with no response (`limits.lm_stall_wait_s`), CLIO
  resends the request, or keeps waiting once output has started, at growing
  intervals: 30 s, 60 s, 120 s, 240 s, then every 300 s. Each wait shows as a
  notice in the conversation, and you can stop the turn at any time. Stopping
  ends the wait at once, even when the stalled stream never answers.
- Web search no longer installs or runs a private SearXNG. `web_search` and
  `web_fetch` are CLIO built-ins that send searches to hosted sources (Keenable,
  Exa, Firecrawl, You.com, Parallel) in the person's order, asking once before
  the first query to each source and once when a source's free allowance runs
  out. New built-ins `literature_search` and `literature_lookup` search OpenAlex,
  Crossref, arXiv, Europe PMC, OSTI.gov, OpenCitations and DataCite. Results are
  compact; each source's full answer is saved to `payload_file`. New routes
  `GET`/`PATCH /v1/search/providers`, `PUT`/`DELETE /v1/search/providers/{id}/key`,
  `POST /v1/search/openalex-key`, and the search-service API `POST /v1/search`,
  `POST /v1/fetch`, `GET /v1/limits`. See `docs/WEB_SEARCH.md`.

### Removed

- The managed `searxng` and `web_search` infrastructure services, the search
  bootstrap at server start, `GET /v1/search/backend`, `POST /v1/search/query`,
  `/v1/search/engine-keys/{engine}`, and the `search.backend`,
  `search.searxng.*`, `search.local_searxng.*` and `search.clio_web_search.url`
  keys (a leftover key is a typed `config_key_removed` error). The Desktop
  bundle no longer installs clio-kit's Web Search adapter.

### Fixed

- The "Protected execution needs attention" notice says what failed in a plain
  sentence instead of showing the raw per-folder grant records, which now go
  to the log. An unexpected setup error no longer shows its exception text.
- `PUT /v1/providers/lm` sent right after `/v1/health` answers now waits (up to
  30 s) for the task runtime to finish starting instead of returning 503
  `task_runtime_starting`. Other routes still refuse immediately while CLIO
  starts.
- Cancelling a model download on Windows stops it. Progress polling could make
  the worker's receipt write fail, which silently ended its cancellation checks,
  so cancel answered "worker has not stopped yet" while the download ran on.
  Receipt writes now retry, verification checks for cancellation while hashing
  large files, and a worker that still ignores a cancel is ended.
- `DELETE` of a conversation that was stopped succeeds instead of returning
  409 (#2250). Removing a workspace deletes its conversations, as the dialog
  says (#2259).
- Removing a marketplace deletes its fetched checkout, so adding it again
  succeeds; on Windows the re-add used to fail with "Cannot create a file when
  that file already exists" (#2271).

## [0.9.6.6] - 2026-11-12

No GACT-contract change. A CLIO installed by `install.ps1` with its own home
keeps its clio-kit in that home and leaves the user's own clio-kit alone (#2226),
and `install.ps1` refuses a home too long for Windows paths up front (#2227).

## [0.9.6.5] - 2026-11-12

Installer hotfix. Ships the same iowarp/gact-tui v0.12.2, clio-kit 2.12.3,
clio-schemas 0.7.0b1 and marketplace v0.8.0-beta.1 as 0.9.6.4.

### Fixed

- `/v1/health` reports missing default agents instead of showing a ready
  server that cannot start a conversation. (#2215)
- A Claude Code turn whose stream stays open only through API keepalives now
  ends with a recoverable error instead of hanging. (#2211)

## [0.9.6.4] - 2026-11-12

Ships iowarp/gact-tui v0.12.2. clio-kit 2.12.3, clio-schemas 0.7.0b1 and the
marketplace pin (v0.8.0-beta.1) are unchanged.

### Added

- `POST /v1/workspaces/{workspace_id}/folder-attachments` attaches a folder on
  CLIO's computer in place or as a full copy. `resources.max_bytes` now
  defaults to `0` (no limit), so large folders and files no longer fail with
  `resource exceeds deployment limit`. (#2175)
- `GET /v1/folder-attachments/locality` returns `{same_computer, reason, host}`
  so a client knows whether it runs on CLIO's computer; forwarded or unknown
  clients count as another computer. (#2177)
- Browser page state carries the page's favicon, so compacted workbench tabs
  can be told apart. (#2157)
- New conversations get a title from their first exchange. (#2191)

### Changed

- Each CLIO home runs its own clio-core daemon. A home that used another
  home's daemon imports its own records once, without loss. (#2202, #2208)
- A call stopped while its approval card waits (the turn was stopped or the
  server restarted) now reads as stopped, not as denied by the person. (#2207)
- Codex no longer offers the Ultra reasoning effort, which its API refuses.
  (#2172)
- Saving a runtime's server address in Settings > Providers moves the bound
  model to the new address at once. (#2156)

### Fixed

- Sources that contain names unsafe to write locally (for example
  `<<REVIEW QUESTIONS>>.pdf` on Google Drive) list and search again; such
  entries appear under safe aliases and attach under their real name.
  (#2186, #2190)
- `prepare_document` accepts files attached from the person's computer.
  (#2191)
- Sessions of one CLIO home no longer appear in another home that shares the
  same clio-core daemon. (#2176)
- On Linux, the sandbox probes Codex's bubblewrap fence before reporting it
  active, so hosts that refuse user namespaces fall back instead of failing
  every tool call. (#2154)
- `prepare_document_runtime` import checks no longer fail when a module prints
  to stdout on import (PyMuPDF's `fitz`). (#2209)

## [0.9.6.3] - 2026-11-12

A hotfix on 0.9.6.2. It ships the same iowarp/gact-tui v0.12.1, clio-kit
2.12.3, clio-schemas and marketplace pins.

### Fixed

- When the task runtime fails to start (for example, a Desktop update from
  0.9.5.1 finds the older store format), CLIO now reports it instead of
  starting forever. `GET /v1/health` returns `readiness: "failed"` with
  `failure: {reason, message}`, and refused `/v1/*` calls carry the same plain
  message, so the interface shows "Can't connect" and the fix within seconds.
  (#2164)
- On macOS, an idle CLIO no longer keeps one CPU core at 100%: clio-core's
  client receive thread busy-polled its local socket from launch. clio-core
  (iowarp-core) is now 2.4.1 (iowarp/clio-core#1358).

## [0.9.6.2] - 2026-11-11

A hotfix on 0.9.6.1. It ships the same iowarp/gact-tui v0.12.1, clio-kit
2.12.3, clio-schemas and marketplace pins.

### Fixed

- Installs that download LibreOffice work again. The Document Foundation moved
  LibreOffice 26.2.6 out of its `stable` downloads, so the pinned URL returned
  404 and the archive fallback named a file that does not exist. CLIO now
  downloads the pinned build, 26.2.6.3, from its own `office-26.2.6.3` release
  (byte-identical copies of TDF's files). If that fails, it falls back to TDF's
  permanent archive, where the full build appears in both the directory and
  the file name. Every file is still checked against the same pinned SHA-256.

## [0.9.6.1] - 2026-11-11

The public stable release of the 0.9.6 line. 0.9.6 was tagged and published
to PyPI and ghcr but never as a GitHub release; 0.9.6.1 carries everything in
0.9.6 below plus the following. It ships the CLIO interface from
iowarp/gact-tui v0.12.1 and clio-kit 2.12.3.

### Added

- Comments on a shared browser page are pinned to the text, element or region
  they mark, come back after a reload or navigating back, follow the page when
  its layout shifts, and say so when their mark is gone; comment chips are named
  by their mark (#2135, #2137, #2138, iowarp/gact-tui#1139, iowarp/gact-tui#1141).

### Fixed

- The shared Browser is person-first again: you can open a page, search or sign
  in, then ask the agent to use that page (iowarp/gact-tui#1137).
- Each press of Terminal or Browser in the workbench icon strip opens a new
  terminal or page, and opening or switching tabs no longer resizes the right
  pocket (iowarp/gact-tui#1136, iowarp/gact-tui#1138, iowarp/gact-tui#1142).
- The desktop app no longer shows doubled native scrollbars, and runtime styles
  blocked by the desktop's content security policy apply again
  (iowarp/gact-tui#1134, iowarp/gact-tui#1135).
- Web tools work on Windows inside the sandbox fence, which routes them through
  a SOCKS proxy (#2136).
- The Windows desktop's first store no longer reserves oversized data segments
  (#2134).
- clio-kit 2.12.3 rebuilds a damaged or half-created MCP server environment
  instead of failing to start the server, and the NDP tools use the public NDP
  catalog by default (iowarp/clio-kit#401, iowarp/clio-kit#403,
  iowarp/clio-kit#407).
- The clio.iowarp.ai install scripts deploy again (#2131).

## [0.9.6] - 2026-11-11

The stable release of the 0.9.6 line. It includes every change in the
0.9.6-beta.1 to 0.9.6-beta.1.5 sections below, the CLIO interface from
iowarp/gact-tui v0.12.0 and CLIO Marketplace 0.8.0-beta.1, plus the following.

### Changed

- The Linux one-line install uses the release's prebuilt agent runtime and a
  prepared LibreOffice tree, both published as release assets, instead of
  installing from PyPI and assembling LibreOffice on the machine. A measured
  cold install went from 86 s to 43 s to a ready agent (#2119).
- The document tools reuse the Python packages the agent already downloaded
  instead of fetching their own copies (#2120).
- The one-line installs on macOS and Windows upgrade a new store while the
  document packages install, start uv's installer alongside the release
  download, and no longer download a second Python just to find the latest
  release (#2121, #2125, #2126, #2127).

### Fixed

- On the Windows bundled desktop, installing Claude Code, Copilot or ALCF
  provider support no longer breaks the app. Provider packages now install
  beside the bundled runtime instead of over the files the running agent has
  loaded (#2123).
- A fresh CLIO store no longer reports its data tier as degraded before
  anything is stored (#2128).
- The Linux desktop builds survive an Ubuntu mirror or DNS outage on the build
  machines (#2122).
- Desktop and Web include gact-tui v0.12.0: everything between two updates in
  a conversation folds into one row (iowarp/gact-tui#1131).

## [0.9.6-beta.1.5] - 2026-11-11

### Fixed

- Linux installs get LibreOffice's supporting packages from archive.ubuntu.com
  and ports.ubuntu.com, which answer while Launchpad and snapshot.ubuntu.com do
  not. Four outdated amd64 pins move to their current security builds, and the
  other hosts remain fallbacks (#2115).
- A plain macOS install no longer opens the "Install Command Line Developer
  Tools" dialog (#2106), and no longer stops silently on a release without
  macOS checksums (#2111).
- clio uninstall also removes the uv, uvx and clio-kit that the installer
  added (#2112).
- After clio update, document preparation no longer fails because the bundled
  document packages were built for the previous release (#2113).
- clio stop also stops the local services CLIO started, such as web search,
  so an upgrade can replace the installed environment (#2114).

### Changed

- On Windows (x64) and Apple silicon Macs, the one-line install uses the
  release's prebuilt agent runtime instead of installing from PyPI, which makes
  it much faster. Releases without that runtime, and
  `CLIO_INSTALL_FROM=pypi`, still install from PyPI (#2109, #2110).
### Fixed

- `clio stop` (and `clio restart`) also stops the local services the server
  started, such as web search, which kept running and holding CLIO's Python
  open, so a reinstall could not replace it. They are stopped, not removed, and
  web search starts again with the server. `clio-agent services stop` does the
  same on its own.

## [0.9.6-beta.1.4] - 2026-11-11

### Fixed

- Clean Linux installs work again while snapshot.ubuntu.com is down. The four
  LibreOffice supporting packages that the Ubuntu archive no longer serves are
  fetched from their permanent Launchpad file addresses, still checked against
  their pinned checksums (#2104).

### Changed

- Installs are smaller and faster. LibreOffice's spelling and thesaurus data and
  its non-English configuration packs are left out, since document conversion
  never reads them; the bundled runtime download shrinks by about 55 MiB (#2103).
- When an install downloads LibreOffice, it skips writing those files in the
  first place instead of deleting them afterwards, which saves about 14 seconds
  on Windows (#2105).
## [0.9.6-beta.1.3] - 2026-11-11

### Fixed

- The Windows desktop app works again. It passed its agent a long-path form of
  its data folder, so the agent stopped answering and crashed shortly after
  starting; the app now passes plain paths and the agent accepts either form
  (#2098, iowarp/gact-tui#1129).
- The desktop's first launch no longer re-checks every managed package because
  it was started with a different PATH than the installer (#2099,
  iowarp/gact-tui#1130).
- On Windows the server is ready several seconds sooner: the startup check for
  leftover processes reads the process list once instead of once per process
  (#2100).
- The lite desktop app's first install and Repair install the matching beta
  agent instead of the latest stable one (iowarp/gact-tui#1126).
- On Linux, fetching LibreOffice's supporting packages falls back to the Ubuntu
  archive when snapshot.ubuntu.com is unavailable (#2097).

## [0.9.6-beta.1.2] - 2026-11-11

### Fixed

- The Linux bundled desktop rpm builds again. It stores the already-compressed
  runtime archive without compressing it a second time; the packaging library
  made that second pass take hours, so v0.9.6-beta.1 and v0.9.6-beta.1.1
  shipped no Linux bundled deb or rpm (#2090).
- The Files list, @-reference search and the agent's directory listing hide the
  empty placeholder folders the Linux sandbox mounts while a command runs, and
  CLIO's own document preview folders (#2088).
- Shutting the server down stops a provider process still running under it, and
  a turn interrupted by shutdown says so instead of reporting that you
  cancelled it (#2088).
- Desktop and Web include gact-tui develop at de9a2709: the Linux lite AppImage
  finds its agent on a clean home (iowarp/gact-tui#1123), Office files open
  straight into their rendered preview with Export to PDF beside Download
  (iowarp/gact-tui#1122, iowarp/gact-tui#1124), and the ask to enable
  notifications sits in the bell instead of over the transcript
  (iowarp/gact-tui#1121).

## [0.9.6-beta.1.1] - 2026-11-11

### Fixed

- The LibreOffice download used by the document tools no longer stalls an
  install on a slow mirror. It races the published mirrors, keeps the fastest,
  and moves to another mirror when the transfer rate drops, resuming where it
  stopped; every byte is still checked against the pinned SHA-256 (#2077).
- `install.sh --desktop` now fails with the cause and the command to re-run when
  runtime preparation fails or the app executable is missing, instead of
  warning and exiting successfully (#2077, #2081).
- On Linux, fetching LibreOffice's supporting packages retries when
  snapshot.ubuntu.com returns temporary server errors (#2084).
- Document tools running inside the sandbox get a writable LibreOffice profile,
  so conversions no longer fail there (#2084).
- The reasoning timer in a conversation stops while a tool call waits for your
  permission (#2084).
- Listing a conversation's artifacts no longer stalls other requests (#2084).
- `clio stop` stops a server that has exited but was not yet cleaned up, and
  `clio restart` keeps Web running (#2084).
- `SHA256SUMS.web.txt` names the Web zip by file name instead of the build
  machine's path, so it can be checked with `sha256sum -c` (#2084).

### Changed

- The Linux one-line and `--source` installs download LibreOffice and pnpm,
  check out submodules and install clio-kit while clio-agent installs, and
  unpack LibreOffice in parallel, instead of doing each step in turn (#2080).

## [0.9.6-beta.1] - 2026-11-11

### Upgrading from 0.9.5.1 or earlier

**This release cannot open the data CLIO 0.9.5.1 or older saved.** Conversations,
memory and artifacts kept in CLIO's store (clio-core) by 0.9.5.1, or by an earlier
development build, do not show after the upgrade, and there is no converter. Files in
your workspaces are not affected.

- **The installer handles it.** `install.sh` and `install.ps1` check the store itself
  before changing it. If 0.9.5.1 or older wrote it, they say so, show where it will be
  kept, and ask "Move it aside now?" (yes by default). Without a terminal, or with
  `--reset-old-data` (`-ResetOldData`), they move it and print what moved where. If
  they cannot tell, they say so and move nothing unless you answer yes. If CLIO is
  running, they move nothing and tell you to stop it and run the installer again.
- **By hand**, for an upgrade made without the installer: stop CLIO (`clio stop`, or
  quit CLIO Desktop), then run `clio reset-store` (or `clio-agent reset-store`).
  `clio store-check` only says which version wrote your data. To do it without the
  command, rename the `cte` folder in CLIO's data folder (for example to
  `cte-before-<version>`) and any `sessions.json` the message names; `/v1/health`,
  `clio-agent doctor` and `clio store-check` print the exact paths.
- **Nothing is deleted.** The store is renamed on the same disk, to
  `<data dir>/cte-before-<version>-<date>/hosts/<host>` (or beside the folder set as
  `arc.cte.dir`); an old `sessions.json` conversation list, if there is one, is renamed
  beside itself so the new store does not list conversations whose messages moved. If
  a converter is ever written, the old data is still there; moved back, it opens
  in CLIO 0.9.5.1 again.
- **If CLIO starts on old data anyway**, it does not open it and writes nothing into
  it: `/v1/health` and `clio-agent doctor` show an `arc_store_format` row (reason
  `arc_store_format_old`) that says the data is from CLIO 0.9.5.1 or older and how to
  move it aside, and the conversation list answers with the same message.
  `clio-agent migrate` refuses such a store (exit 5).

### Reconnect Google Drive after upgrading

Drive sign-in has moved to a new Google client built into CLIO. If you connected
Google Drive with 0.9.5.1 or earlier, you may need to sign in to Drive again: open
**Connect data**, choose your Google account and select **Log in**. Your Drive
sources keep their folders and settings and work again once you have signed in;
nothing else needs to change. Distributors who set `CLIO_STORAGE_GOOGLE_CLIENT_ID` /
`CLIO_STORAGE_GOOGLE_CLIENT_SECRET` are not affected.

Google is still verifying the new client. Until it finishes, Drive sign-in works only
for Google accounts the CLIO team has added; if Google refuses your sign-in, ask your
CLIO contact to add your account.

Known issue: on a fresh install with no conversations yet, attaching a newly connected
Drive folder stops at "Choose a conversation to track this work"
([iowarp/gact-tui#873](https://github.com/iowarp/gact-tui/issues/873)). Start a
conversation first, then attach the folder. Signing in and existing Drive sources are
not affected.

### Added

- `POST /v1/sessions/{sid}/move` with `{"workspace_id": "<target>"}` moves a
  conversation or user branch to another workspace, keeping its session id, and
  answers the moved session (v2/v3) after publishing `session.updated`. Its delegated
  agent sessions and side sessions move with it, along with its tool-output folder.
  User branches, workspace files, artifacts and workspace grants stay where they are.
  Same workspace: `200`, nothing changes. Unknown session or workspace: `404
  not_found`. Agent or side session: `409 move_not_allowed`. Turn or task active:
  `409 session_has_active_work`. Advertised as `x_clio_session_move`.
- `clio-agent store-check` and `clio-agent reset-store [--yes]` (also `clio
  store-check` / `clio reset-store`): which CLIO wrote this machine's store, and moving
  it aside unchanged. Exit status of `store-check`: 0 nothing to do, 3 CLIO is running,
  4 the store would not open, 5 written by 0.9.5.1 or older, 6 cannot tell.
- `GET /v1/health` and `clio-agent doctor` carry an `arc_store_format` row; a server
  started on a store written by 0.9.5.1 or older refuses it typed
  (`arc_store_format_old`), and session reads answer `503 transcript_not_ready` with
  that reason and the same message.
- The workspace file viewer opens HDF5 files: `GET /v1/workspaces/{wid}/h5grove/`
  `meta`, `attr`, `data`, `stats` and `paths` serve h5grove's API from clio-agent
  itself (new dependency `h5grove`), advertised as `x_clio_hdf5_viewer`. Files
  resolve as `/files/read` does, without its whole-file size cap; each slice is
  bounded instead (`413 hdf5_selection_too_large`). External links, soft links and
  virtual datasets are followed only into the workspace
  (`403 hdf5_link_outside_workspace`, `hdf5_virtual_source_outside_workspace`)
  (#1834).
- `run_code(code, background=False, label="")`: the agent writes a Python script that
  calls its own tools (`await tools.<group>.<tool>(...)`) in a persistent kernel and
  reads only what it prints. Running a script is one approved action; its nested calls
  are decided by the permission gate under the script's grant (covered in the
  `code.covering_postures` modes; in `ask`, one question per script with the answer
  `allow_script`, "Allow for the rest of this script"). A script keeps the approval mode
  it was approved under. In plan mode it runs read-only where the sandbox enforces the
  write fence, else it is refused with `code_plan_mode_unconfined`.
- Background scripts: `run_code(background=True)` returns a task handle of kind `Code`
  at once. The task row reports elapsed time, nested calls, memory and `task.progress`;
  `task.notify` wakes the owning conversation at most once per
  `code.notify_min_interval_s` (30 s), coalescing and never dropping messages. A script
  outlives its turn and a child that started it; its questions never expire; a clean
  shutdown settles it as cancelled with its output kept, and it is not resumed.
- Streams, shipped as the builtin `streaming` plugin (required by `core`):
  `open_stream`, `read_stream`, `stop_stream` and a `stream` kernel binding. A stream
  is a workspace artifact `<name>.parquet` whose latest rows live in server memory,
  saved as versions on open, every `flush_s`, at stop and at a clean shutdown. Views
  bound to `artifact://<workspace>/<name>.parquet@latest` read it through
  `GET /v1/streams/{id}`, `POST /v1/streams/{id}/table-query` and a watch lease
  (`POST /v1/streams/{id}/watch`); `stream.updated` is announced only to watching
  sessions. A view names a live file as `artifact://<workspace>/<name>@latest`; a
  background script's file versions are paced by `artifacts.version_interval_s`.
- Deferred tools: some tools are named in the prompt without their schemas and loaded
  with `search_tools` (`tools.deferral`, `tools.defer_share`, `tools.defer_tokens`,
  `tools.defer_builtins`, `tools.never_defer`). Plugins declare `defer`, `callers` and
  `permission` on `tool` / `native_tool` and on `servers.<name>` in `plugin.json`, and
  `kernel_bindings` with optional `host` modules (`sdk.host_call`).
- Per-tool settings: `GET`/`PUT /v1/settings/tools` and
  `POST /v1/settings/tools/rules/remove` back a plugin's Tools tab; deployments set
  `tools.permissions` and `tools.callers`. A `deny` default removes the tool from the
  agent (`tool_permission_deny`).
- `recall_context(ids | query, limit)` returns the recorded steps a compaction replaced,
  or matching earlier steps; results above `tools.recall_result_chars` (16,000) go to a
  file the agent can search and read.
- The session plan: `plan_enter`, `plan_update` (whole plan, one passage, or status
  `done` / `abandoned`) and `plan_exit`, statuses `draft`, `approved`, `active`, `done`,
  `abandoned`; the Work rail shows it, and `PUT /v1/sessions/{sid}/plan` saves the
  person's edit, offered to the agent at its next step. A stale-plan note, an explore
  suggestion, session facts and child-report instructions join the reminders.
- Reminders are listed in Settings > Prompts and commands > Reminders, where each can
  be switched off, edited and previewed; required ones cannot be switched off.

### Changed

- **macOS releases are Developer ID signed and notarized.** CLIO Desktop for macOS,
  its sidecar and every binary in the bundled runtime (including native modules in the
  offline document wheels) are signed with CLIO's Developer ID, hardened runtime and a
  secure timestamp. The DMG and the app are notarized and stapled, so a downloaded DMG
  opens without an "Open Anyway" step. A release whose signing, notarization or
  Gatekeeper check fails is not published.
- `max_concurrency` caps how many of a workflow's steps are in flight
  (`0` means no step cap; model-call admission is separate),
  and `timeout_s` is that step's deadline. A deadline is offered to editors as
  `step_timeout`. A deadline on a tool target stalls `timeout_requires_task`.
  Merged `workflow_state` follows definition order, with
  `workflow_state_conflict` rows when two steps set the same key differently.
- **Breaking:** ARC stores every segment-list chunk as raw msgpack records with a
  length and CRC (`arc/chunk_records.py`) instead of base64 frames, and has no reader
  for the old format: a chunk written by v0.9.5.1 or an earlier development build fails
  typed `arc_chunk_format_unsupported`, and its transcript answers
  `503 messages_unavailable` with `cause: arc_store_format_old` and a message saying
  what to do. Move the old store aside as described in
  [Upgrading from 0.9.5.1 or earlier](#upgrading-from-0951-or-earlier).
- The compaction prompt is part of CLIO core (`gact/compaction_prompt.md`). A value
  still set for the removed `compaction.prompt_file` / `CLIO_COMPACTION_PROMPT_FILE`
  fails the compaction with `compaction_prompt_invalid`. What a compaction keeps
  verbatim is `compaction.keep.*`: the person's typed messages within `user_chars`
  (80,000), the open request, the newest step, the plan and the todos; session facts
  are offered again after it.
- Permission questions no longer expire after 600 s: a question waits until it is
  answered or its work is cancelled. An explicit deadline (`hooks.defer_timeout`) still
  expires with `permission_request_timeout`.
- The browser lets a navigation the person or the page makes load; before an agent
  call reads or acts on a page whose host it may not use yet, it asks. A page is
  blocked only for a refused scheme or a gate error.

- CLIO Desktop requires macOS 15 or newer (was 14). iowarp-core 2.4.0, now required,
  publishes macOS wheels for macOS 15 only; the installer, the bundle build
  (`MACOSX_DEPLOYMENT_TARGET=15.0`) and the release startup checks moved with it.

- `get_task_result` returns a result too big to inline as a file: `result` is
  `null`, `result_file` gives its path, size, media type and typed `reason`, and
  `result_excerpt` its beginning. The bound is
  `limits.agent_task_output_digest_chars`. Version-1 `next_cursor` values still
  read their pages; no new cursors are issued (#1844).
- One workspace per folder: creating a workspace on a folder another workspace
  pins, or moving one onto it, answers `409 workspace_root_conflict` naming that
  workspace. A rename that resends the current folder never does (#1771).
- A workspace root with a control or invisible format character is a
  `400 invalid_request`, the same as a root that cannot be created; POST trims
  surrounding whitespace from `root_path` (#1804).
- A mid-stream reload shows a streamed part only once `message.part.added` has
  announced it (#1772).
- **Breaking:** `clio-agent serve` without `--port` listens on **17800**, not 8100.
  The default port is one machine-wide setting, `gact.port` in the user
  `config.yaml`, shared by the server, the `clio` launcher, Desktop and Web.
  Precedence: `--port` > user `gact.port` > `CLIO_PORT` > 17800. A workspace
  `.clio-agent/shared/config.yaml` no longer moves the port.
  `python -I -m clio_agent.server_port` prints the resolved value. `clio --port N`
  overrides it for one invocation, and remote deployments pass it explicitly.
  Docker images and compose files keep their explicit `--port 8100`. Scripts that
  reached a bare `clio-agent serve` on 8100 must pass `--port 8100` or set
  `gact.port`.
- The clio-core daemon binds its RPC and data ports to loopback (`127.0.0.1`)
  instead of all interfaces. Only the clio-core child processes get
  `CLIO_BIND_ADDR`; the server's own environment is unchanged.
- `install.ps1 -Desktop` finishes a cold Windows install in under a minute (measured
  51.6 to 58.1 s, download included, Defender real-time protection on). The Windows
  setup carries only `gact-runtime.pack.json`; the runtime is a separate release asset,
  `gact-runtime-<version>-windows-x64.tar.zst`, that the setup unpacks while
  `install.ps1` downloads it, or fetches itself when run alone (#2063,
  iowarp/gact-tui#1087).
- The Load tools row names the tools it loaded, and count summaries read "1 file
  matches", not "1 files match" (#2072, #2073).

### Fixed

- macOS: `clio`, `clio start` and `clio --web` start the server without `setsid(1)`,
  and `clio stop` stops the whole process tree. CLIO never runs the `/usr/bin`
  Command Line Tools stubs (`python3`, `git`, `install_name_tool`), so first launch
  no longer asks to install developer tools. uv uses managed Python only, and
  local native services (SearXNG, web search, model router, monitoring) build on
  CLIO's own Python 3.14 instead of downloading a second CPython 3.12.
- macOS Desktop: nothing writes into the signed app bundle at runtime (bytecode,
  caches and installs go to `~/Library`). The bundled runtime is precompiled in
  full and slimmed, and its Mach-O files are listed for signing.
- Desktop bundles on all three OSes ship bytecode for the whole standard library and
  for every module the server loads while starting and serving its API, so no
  launch recompiles them in memory (about 1,500 modules, 1.4 s of CPU per launch,
  +34 MB).
- macOS: the Codex-based sandbox finds the bundled `codex` binary. When no write
  fence is available, `clio start` warns and asks for confirmation on a terminal,
  and `GET /v1/system/sandbox` reports `active`, a typed `reason`, a message and
  the next step for the UI's start-up banner.
- `/v1/health` reports readiness, and requests made while the server is starting
  answer `503` with `Retry-After` and a `starting` status.
- `install.sh --desktop` installs to `~/Applications` without a redundant DMG
  verify, checks the app signature once, and accepts `--desktop-package` for a
  local test DMG. `uninstall.sh` removes `libexec/clio` and, with `--purge-caches`,
  CLIO's caches. With `--purge` it also removes clio-core's unedited `~/.clio`
  seed and CLIO's perf stats there; clio-core children now keep that state in
  CLIO's runtime state directory (`CLIO_STORAGE_ROOT`). `--purge` also removes the
  host-wide clio-core records (`state/core-hosts`) unless that daemon is running,
  and finds the macOS config in `~/Library/Application Support/clio-agent/config`
  when no Agent is installed. New `--purge-data` removes the Agent data and state
  roots (conversations, workspaces, the clio-core store, service environments, a
  source install's clone), so `--purge --purge-caches --purge-data --desktop` leaves
  nothing of CLIO behind on macOS.
- `install.sh --source` never runs the macOS `/usr/bin/git` placeholder. It uses
  `CLIO_GIT`, a real git, or the git bundled with an installed CLIO Desktop, and says
  what to install when there is none. It checks out the recorded submodules with git
  plumbing when that git has no `git submodule` command, as with the git bundled in
  CLIO Desktop.
- NDP no longer points at a dead backend. With `NDP_API_URL` unset, CLIO's
  built-in NDP catalog advertised `http://155.101.6.191:8003` as its Endpoint,
  which was never public and no longer answers. It now advertises the public
  catalog, `https://nationaldataplatform.org/catalog`, which already served its
  searches. Pelican, OSDF and S3 resources now fail at once with the setting to
  add, instead of timing out against that host. Sources attached under the old
  default stay valid.
- The workbench file tree shows file sizes for local workspaces too. Uploads and
  remote sources already reported them; local folder listings left them out.
- NDP and EarthScope work without their MCP servers. The agents told the model it
  could search the National Data Platform, but CLIO withheld the search tools until
  a dataset or Endpoint was already attached, and EarthScope's skill needed the
  clio-kit `ndp` and `geo` servers, which often did not mount. Agents carrying the
  `ndp` plugin now always get NDP catalog search and organization lookup; Endpoint
  operations, requests and uploads still load once the workspace has an NDP dataset
  or saved Endpoint, and `connected_data_status` lists the configured NDP catalogs.
  The marketplace pin moves to a version that makes `ndp` the NDP package with the
  "Working with NDP" skill and an optional `run_code` NDP MCP server, adds an `ndp`
  agent, and rebuilds `earthscope` on top of it. The default `standard` agent no
  longer carries NDP search: choose the NDP agent or add the `ndp` plugin.
- Windows protected execution qualifies on machines with a mapped network drive
  or the OpenAI Codex app installed. The bundled Codex runtime moves to 0.167.0, and
  native MXC requires 0.166.0 or later: earlier clients rejected CLIO's policy when
  any mount could not be opened, and their legacy setup refresh failed while the
  Codex app was running. A failed check now reports each backend's typed reason with
  Codex's own error (`codex_mxc_launch_failed`, `codex_mxc_probe_timeout`, ...)
  instead of `codex_enforcement_unverified` alone. A timeout is reported as itself,
  not as a cleanup error. An explicit setup rechecks a cached failure. The installer
  prints the failure without a Python traceback. The MXC receipt records the
  installed Windows build.
- An unreadable stored transcript answers `503 messages_unavailable` with a
  `cause` (`storage_unreachable`, retryable; `transcript_corrupt`, not) on both the
  full and paged message reads, instead of a 500 (#1805).
- ALCF sign-in links open: the Globus request carries only the ALCF session
  policy. A signed-out provider's empty model list says why (#1885).
- A workspace's `mcp.yaml` is read from the workspace root, not the folder the
  server was launched from (#1803).
- An expert whose task inputs match nothing it was offered is refused with
  reason `expert_inputs_unmappable` (#1812).
- Flow runs record and report their concurrency bounds (#1903); one-line MCP
  commands on Windows keep their backslashes (#1904).

## [0.9.5.1] - 2026-10-28

### Changed

- Make Desktop and Web the supported installation paths. Bare `clio` opens Web;
  `clio attach` refuses to launch the frozen, unsupported terminal UI. Stop
  building, downloading and publishing TUI binaries and images while retaining
  the source and clearly marked integration notes for a future upgrade.
- Put the website and Desktop downloads first in the README, and update the
  installer, Docker and AI-assistant guidance for the current release.

### Fixed

- Recover once from a Windows Office verification timeout with a fresh private
  profile, preserving the 30-second probe deadline and installation failure
  when the retry cannot verify the renderer.
- Retry briefly when Windows retains handles on the verified Office staging
  image; fail explicitly if it still cannot be moved into the cache.
- Overlap Windows sandbox detection and the orphan census while retaining fence
  selection before agent startup and the protected-execution preparation barrier.

## [0.9.5] - 2026-10-28

### Added

- Assemble plugins, agent classes and flows with the Agent SDK and retain shared
  task results, permissions and recovery state across workflow steps.
- Fork conversations or workflow steps, and delegate with the caller's tools,
  plugins and model or the configured explore, planner and review roles.
- Link study questions, experiments, observations and conclusions to recorded
  calls; show live measurements in study views and export their data.

### Changed

- Read conversation history and older messages in bounded pages.
- Pin published GACT 0.11.3, Marketplace 0.7.0, Schemas 0.6.0 and Kit 2.11.1.
- Install with Python 3.14 and the verified MCP, HTTP and LiteLLM dependency set.

### Fixed

- Complete Windows bundled protected execution, supervise managed setup and
  retain ownership through desktop shutdown.
- Reduce source installation preparation and verify cold and repeat installation,
  agent startup and usable desktop workspaces on Linux and Windows.

## [0.9.5-beta.8] - 2026-10-21

### Added

- Observe, wait for and control background work through shared task handles.
  Inspect retained results, resume interrupted assignments and exchange authorized
  session messages, including queries over a selected observation period.
- Use an Endpoint's installed NDP streaming_v2 runtime to capture and continue
  authorized Kafka observations without requiring custom Endpoint stream routes.
- Inspect the assembled context by source and prompt section, with loaded skill
  instructions separated from their discovery descriptions.
- Connect National Data Platform datasets, select resources, filter publishers and
  sign in with the public device flow. Connect existing Endpoints by direct URL
  or saved SSH profile; query operations and retain bounded stream captures.
- Run generated HTML with WebGL and offline libraries. Adapt HTML/SVG previews
  to content and theme, render inline math, and attach configurable large pastes
  as clickable Sources.
- Offer Pele diagrams, explicit workspace-folder navigation and an image-based
  publish, inspect and revise workflow for diagrams and dashboards. Choose layouts
  according to content instead of imposing uneven columns.
- Configure concurrent subagents, per-agent workers and nesting depth, including
  Unlimited. Show model context limits and support filtering by context size.
- Present one navigable attention tray for permissions and questions, retain draft
  answers, and submit required question bundles together.
- Add details beside individual choices in a bundled question without losing the
  selected options or saved answer drafts.

### Changed

- Keep Session and Work in separate rails, with section order and visibility in
  Customize. Simplify file headers and preserve temporary navigation previews.
- Pin the published frontend, agent packs and schemas releases for this beta.
- Keep additional permitted folders visible in Files. Track hashes and versions
  for files used or written; request approval before accessing external folders,
  update grants and continue after access is effective.
- Open the model picker progressively, prioritize the selected provider, cache
  selected models and warm discovery at startup. Preserve provider and model names
  in the compact selector and show full names on hover.
- Separate native and container installation choices. Install llama.cpp without
  requiring a model, expose supported AMD acceleration and offer native service
  paths independently of a container runtime.
- Coordinate Desktop and its managed Agent update from one product action, while
  retaining explicit remote-service update ownership.
- Hide SSH hosts from pickers, or remove their saved CLIO entry after confirmation
  (#1780).

### Fixed

- Use CLIO Kit 2.11.0 for valid typed statistical distribution results. Keep NDP
  catalog browsing independent of optional MCP component installation.
- Reuse goal work clients across iterations and close checker-owned clients on
  success, failure or cancellation. Refresh credentials without leaking pools.
- Report waiting, reasoning and goal-judging activity; preserve steering order and
  distinguish model thinking from tool execution time.
- Preserve conversations and grants when editing workspace folders, accept typed
  folder paths directly and remove grants without deleting files.
- Extract native SearXNG sources correctly on Windows and resolve bundled Python
  launch paths. Keep native MCP runtime caches short, preserve MXC's private temp
  profile and pass the real workspace through the OS fence.
- End owned MCP processes when their runtime closes, including task-capable
  clients and shared proxy transports; keep borrowed clients under their owner.
- Keep exactly one active question-gallery panel during rapid tab switches.
- Reject release memory measurements when delegated tasks fail or remain active,
  even when their parent session is idle.
- Read approved connected-source data through shell analysis while the OS fence
  protects the original files; write derived results in the workspace.
- Explain invalid catalog or resource selections as local selection errors rather
  than attributing them to NDP access refusal. Resolve saved catalog connections
  consistently and keep discovery available before a dataset is attached.
- Connect the first NDP Endpoint in an empty workspace, inspect its operations,
  upload files using the deployed multipart schema and retain stream checkpoints
  separately from bounded response previews.
- Show tool purpose and readable returned content, distinguish skill instructions
  from reference reads and retain the original failure when a later request retries.
- Retain interactive chart sizing and selection and render saved map geometry in
  portable HTML conversations. Publish four multi-question NDP examples with
  complete recorded activity.

## [0.9.5-beta.7.2] - 2026-10-16

### Fixed

- Install the native Office renderer on older Linux x86-64 hosts with a private,
  checksum-pinned C/C++ runtime. Keep host libraries unchanged and support
  installation without root privileges (#1782).
- Recover exhausted CLIO-managed conversation stores by adding a journaled,
  bounded storage target. Preserve existing records and explicit storage limits;
  retry only the refused write. Require Core 2.3.2's capacity bindings (#1783).
- Allow the qualified Core 2.3.2 client to recover storage on a still-running
  Core 2.3.1 daemon during an upgrade. Preserve the daemon and other connected
  clients; retain strict refusal of unknown or unqualified version pairs.
- Deliver observed tool completion when durable trace recording fails. After a
  restart, show missing historical completions as Unknown, stop their elapsed
  timers, explain the uncertainty and retain captured output. Never replay a
  command to repair its history (#1783).
- Retry transient Office download and checksum failures with fresh, verified
  downloads under one bounded deadline. Retain Windows installer diagnostics
  even when setup fails before Desktop starts.
- Restore fresh desktop builds with the supported updater, a committed Rust
  dependency lock and signed Tauri v2 artifact support.

Native qualification covers glibc 2.28 Office installation and document
rendering, plus full Windows Core 2.3.2 store exhaustion, automatic growth and
byte-identical readback after restart, including two clients across the
2.3.1-to-2.3.2 upgrade. The reporter's exact storage placement
failure is not established from screenshots; other placement failures remain
explicit errors.

## [0.9.5-beta.7.1] - 2026-10-15

### Added

- Redesign all six Infrastructure views with the topology graph, consistent host
  selection, direct service actions, progressive configuration, searchable tools
  and filtered activity with actionable failures.
- Reuse model capability tags in discovery, show popular models and model cards,
  expose download progress, and safely remove owned downloads with audit receipts.
- Support native Windows SearXNG installation and service supervision through the
  existing compatibility launcher, independently of the optional PDF service.

### Fixed

- Include MAG, Minerva and Tara in Windows installer choices and preserve their
  visibility when migrating saved provider selections.
- Protect and round-trip long Windows credentials beyond the native single-value
  limit, including long MAG tokens.
- Send model-operation programs through stdin and use noninteractive SSH pipes
  for large command input instead of exceeding platform command-line limits.
- Restore question resizing/fullscreen, clear selection on reference/image entry,
  reference selected Mermaid text, and retain editable queued-message semantics.
- Queue on Enter and steer on Ctrl+Enter while running; send with either when
  paused, with the submit control reflecting the state and Ctrl key.

This beta retains beta.7's dashboards, knowledge bases, fork/rewind, LaTeX,
document previews, global search and media. Desktop/web/phone review and local
Windows/Homelab lifecycle evidence are retained. Google Drive sign-in and full
Ares/Polaris/Homelab topology acceptance remain unverified. Separate task-system
and diagnostic work remains excluded.

## [0.9.5-beta.7] - 2026-10-14

### Fixed

- Publish the merged Carousel/Video schema as clio-schemas0.6.0b9 and require
  that version in Python package metadata. Preserve the exact reviewed schema
  Git revision in the development uv source override and lockfile. PyPI rejects
  direct Git dependencies in published metadata; the versioned dependency is
  installable through the normal package index.
- Keep runtime, project and lock versions aligned at0.9.5b7.

Includes all beta.6 features below. Beta.6's runtime mismatch is corrected, and
beta.6.1's CLI smoke passed before PyPI rejected its direct schema dependency.
Both earlier tags remain unchanged. The user explicitly authorized this beta
without waiting for remaining test CI or live acceptance.

## [0.9.5-beta.6.1] - 2026-10-14

### Fixed

- Match the runtime and CLI version to the package version. Beta.6's package
  metadata was updated while its runtime constant still reported beta.5.2;
  the release smoke check correctly rejected that mismatch before PyPI upload.
- Add a source regression requiring runtime, project and lock versions to agree.

This beta includes all beta.6 features below. It supersedes beta.6 without
rewriting its tag. CI and remaining live acceptance are still deferred under
the user's explicit beta release approval; no unperformed checks are claimed.

## [0.9.5-beta.6] - 2026-10-14

### Added

- American Science Cloud MAG provider with project-specific model discovery,
  unchanged gateway model IDs and Personal Access Token authentication.
- ALCF Minerva and Tara using the existing shared Globus login. The model picker
  groups Sophia, Metis, Minerva and Tara under an expandable ALCF inference row
  while retaining separate server identities, model lists and status.
- Global search across workspaces, Settings, Infrastructure and Runs, with
  immediate keyboard focus, inline search model selection, guarded file handoff
  and temporary read-only agent search.
- Composable Carousel and Video views, documentation media guides and workflow
  images with accessible enlargement controls.

- Connect Obsidian vaults as knowledge sources, with a graph/files workbench,
  note reader, immutable chat attachments, and capability-gated knowledge tools.
  Local vaults default to read only; reviewed edits reuse the connected-source
  write pipeline. Optional official Headless Sync runs separately from indexing
  and note permissions, with private client setup on the CLIO host.

### Fixed

- Office binary transport, automatic PDF preview and retained conversion on
  Refresh; complete-page PDF fitting and document-scoped wheel zoom.
- Sign-in listener continuity, steering transcript anchors, aligned todo controls
  and one HTML Preview/Source/action toolbar.
- Async native search tools and Fleet lease acquisition no longer block the
  server event loop. Spill details retain the bounded prefix shown to the model.
- Distinguish a gateway network-policy block from a rejected MAG API key.
- Save long shell programs through builder files and retain required visual review
  guidance for generated documents.

- Resource derivative storage uses Windows extended paths throughout, so captured
  resources remain readable under deep workspace and custody paths.
- Windows protected execution prefers verified native MXC with bundled Codex
  0.162.1, avoiding sandbox account creation, elevation and runtime ACL scans on
  compatible devices. Filesystem exclusions and direct external-network denial
  are checked before activation; unavailable MXC retains the elevated fallback.
- The Windows installer explicitly requests protected execution setup. Legacy
  account creation shows the approval stage and uses UAC once; normal startup
  never creates accounts. Both accounts receive runtime access in one traversal.
- Desktop startup checks and reuses successful sandbox runtime grants when the
  directory identity and root permissions agree, instead of repeatedly scanning
  unrelated global uv environments. Changed permissions still require setup.
- Local deployment shows package progress and startup details, bounds an
  unresponsive Desktop request, and separates package setup from service readiness.
- Windows bundled runtime extraction uses bounded parallel file writes and
  avoids repeated per-file directory and metadata work. Integrity checking,
  staging, rollback and reuse of a prepared runtime remain in place.
- Tool-linked harness notices now fold into the activity chain at their recorded
  positions, with exact text still available. Turn-wide context stays separate,
  and evidence links open Full activity without a repeated display-state loop.
- Desktop release summaries bundle matching CLIO notes separately from the UI's
  own version history, avoiding unrelated old release entries. Product labels,
  clearer formatting and expandable details make both sources easier to read.

### Changed

- Use standard Python 3.14 with the GIL enabled for development, source installers,
  bundled Desktop runtimes, and containers. Keep Python 3.12 and 3.13 compatibility
  coverage, update msgspec for Python 3.14 annotation support, and update Uvicorn
  to avoid the deprecated legacy WebSocket implementation. Fail Python 3.14 CI
  tests on deprecation warnings.
- Update clio-core to 2.3.1, including Windows sparse backing files and storage
  correctness fixes.

### Beta qualification

- Released under explicit user approval without waiting for all GitHub checks or
  remaining live acceptance. CI continues; pending and failing results remain
  recorded separately from completed static and live verification.
- MAG catalog access succeeded with the user's token on another Windows machine.
  This machine is blocked by the gateway's current network restrictions; no MAG
  inference is claimed. ALCF authenticated Minerva/Tara acceptance remains for
  user testing with the appropriate access.
- Opt-in shared blueprint coordination needs a compatible Core package exposing
  the merged conditional-write API. This beta does not publish or install Core.

## [0.9.5-beta.5.2] - 2026-10-08

### Fixed

- Normalize Windows verbatim paths before invoking the managed Node/npm entry points, preventing fresh Desktop package setup from failing with EISDIR at the drive root.
- Show runtime preparation stages in the Windows installer details as they happen.

## [0.9.5-beta.5.1] — 2026-10-07

### Fixed

- Windows bundled installation extracts the private LibreOffice renderer correctly
  when managed storage contains spaces. MSI properties use Windows Installer quoting,
  avoiding error1639 and the unexpected Windows Installer help dialog.
- Beta container publication explicitly disables automatic `latest` tags, preserving
  the stable container channel. Already-published beta.5 version tags remain immutable.

### Changed

- Beta hotfix tags have distinct Python package and Desktop updater versions. An
  explicit beta-only release-check option can defer macOS Desktop qualification
  while retaining all Windows/Linux, web, CLI/TUI and updater requirements.

## [0.9.5-beta.5] — 2026-10-07

### Changed

- Release the integrated frontend from gact-tui main as v0.11.3-beta.7 before
  recording its exact tag in CLIO. Marketplace v0.6.11 and schemas 0.6.0b4 remain
  verified, published dependencies from their main branches.
- Require dependency publication, exact release pins, source/main qualification
  and preserved cleanup of completed owned work before CLIO publication. Published
  tags and packages stay immutable; corrections use a new version.

This forward correction supersedes the incomplete beta.4 release. It includes
that release's conversation, document, Settings and display improvements without
adding another backend contract change.

## [0.9.5-beta.4] — 2026-10-07

### Added

- Download a complete conversation as self-contained HTML. Effects exports include
  the selected session and its children; Full exports add the workspace snapshot.
  Recorded tool inputs/results, loaded skills, permissions and file checksums remain
  available in the portable review.
- Shared source/account access supports client-side sign-in and recovery of recorded
  context. GitHub release questions use published release metadata through managed gh.
- Runtime preferences expose timeouts, retries, compaction and saved reasoning/history
  with their effective scope. New session defaults use the shared provider/model picker.
- Recorded provider/model changes separate transcript segments. Compact activity and
  message footers show available status, token usage, cost and tool counts.
- Anchored context/work showcases, stronger composer contrast and saved interface size
  make the workspace easier to read across small and large displays.
- Paged directory browsing, consistent file preview controls and reviewed report/slide
  guides, including real document-generation recordings and larger-screen typography.

### Fixed

- Selecting a blueprint after session or workspace warm-up waits for the current
  preparation to finish, avoiding an idle-session data-access error.
- Windows bundle checks probe all five clio-core endpoints below the OS ephemeral
  range, preventing adjacent-port collisions during the relocated ARC startup check.
- Editable Word and PowerPoint outputs retain review PDFs as version-bound derivatives
  instead of duplicate user deliverables. Lineage starts from the editable source.
- Reasoning-effort saves reuse a verified model binding and end Saving on acknowledgement.
- Codex and Claude Code model filters report usable CLIO tools for their actual transports.
- Recorded activity avoids duplicate previews while preserving complete stored parts,
  causal order and navigation to exact tool details.
- Settings rows, popup anchoring, file card actions and narrow-window controls use a
  consistent layout and keep overlays clear of the composer.

Fresh local native Desktop, Microsoft Office launch, physical 4K-monitor and provider
acceptance remain separate from browser, build and native CI fixture evidence.
The pinned clio-core 2.2.1 omits the optional search indexer; ARC persistence works,
and indexed segment search reports that limitation.

## [0.9.5-beta.3] — 2026-10-05

### Added

- Default-agent workflows for PDF, Word, PowerPoint and Excel, with document
  skills, format-native inspection, creation/editing, rendered review and
  spreadsheet recalculation. Editable outputs and version-bound PDF previews
  are artifacts accessible from the workspace.
- Managed Python/uv and Node/pnpm tools are explained in the default-agent
  prompt. Installation provisions the locked document packages and Office
  renderer; agent-facing intermediates stay in workspace `.tmp` directories.
- Connected sources and reusable provider sign-in for local, SSH/SFTP, Google
  Drive, Globus and GitHub data. Download and link permissions are independent,
  and selected changes to originals pass through explicit review/publication.
- Infrastructure and model lifecycle controls, native vLLM preparation,
  configurable service storage, and independently selected Flowcept/CMF
  provenance services.
- Attention profiles and revision-bound evidence selections shared with
  SPOTTER, transcript navigation and retry-safe reviewer follow-ups.
- Marketplace identity, blueprint inspection/materialization, staged MCP
  validation, separate draft/publish/reload actions, rollback and durable receipts.
- Website guides and recorded file/source/productivity walkthroughs.

### Fixed

- Desktop bundles, remote installers, Docker images and release checks use
  Python 3.13. Open-ended Python selection no longer chooses Python 3.14, for
  which the pinned native core has no wheel.
- Document caches include interpreter and host identity so runtime upgrades
  cannot reuse an incompatible virtualenv.
- Bundled startup and package setup ignore host Python import paths and user
  packages, keeping the shipped dependency versions effective on developer PCs.
- Legacy source references retain immutable baseline bytes; explicit editable
  downloads snapshot current content without requiring a remote connection.
- Generated environment documentation and browser/native navigation checks
  match the integrated release behavior.

Fresh Delta GPU inference and both OPAL demonstrations remain live acceptance
work. Recorded replay and numerical parity do not constitute fresh inference.
The pinned clio-core 2.2.1 wheels omit the optional search indexer. ARC persistence
works; indexed segment searches report the missing-indexer limitation.

## [0.9.5-beta.2] — 2026-10-03

### Added

- CLIO namespace layout for local and remote Agent configuration, state, data,
  cache, workspace registration, and project sharing; explicit migration with
  backups and rollback preserves legacy installations.
- A2UI widget contracts from clio-schemas 0.5.3, linked selection, bounded table
  export and raster queries, registered visual artifacts, and selection-aware
  agent guidance.
- New owl branding and supplied icons across desktop profiles, installers, and
  the website, with interactive widget documentation and recorded walkthroughs.
- Workspace MCP warmup prepares tools without creating a saved session.
- **Enable beta updates** in Desktop Settings controls Agent and Desktop release
  checks, with an instability warning and a saved opt-in or opt-out.
- Checksum-verifying terminal Desktop installers for macOS and Windows.

### Fixed

- Remote deployments retain their Desktop SSH bridge, expose existing-agent
  lifecycle choices, and preserve namespace-managed state through replacement
  (#1612, #1613).
- Prerelease package versions resolve to valid GitHub release install URLs (#1614).
- Numbered beta updates are ordered correctly; draft releases are excluded and
  stable users remain on stable releases. Desktop beta 1 needs one manual upgrade
  to obtain the new channel-aware updater.
- macOS bundles select a compatible Rasterio wheel and preserve the app signature
  through first startup on macOS 14, 15 and 26. Fix BSD sed release-tag parsing.
- Website logos use the supplied vector artwork and mobile navigation exposes
  the full Docs index separately from the current page's headings.
- Production SVG logo and wordmark filenames retain the image extension so
  Desktop webviews and static servers display the supplied artwork correctly.
- Website download labels match the stable installers; beta downloads have an
  explicit link and instability warning.
- Unchanged legacy interactive forms retain typed input across rerenders.
- The entry composer stays temporary until first send; Settings navigation no
  longer creates sessions. Failed sends reuse the created session while the
  draft remains open.
- Damaged A2UI ledgers report partial projections, and lost native ARC clients
  are quarantined instead of silently continuing with corrupt context.
- A standalone `clio.approval.v1` card (the agent's own yes/no question, not
  bound to a real pending native permission) no longer 422s on Approve/Cancel.
  `approval.respond` only routes to the permission gate when its `context`
  structurally carries a `permission_id`; otherwise it delivers to the agent
  like any other action, with its resolved context (e.g. `{"approved":
  true}`) as the next turn's input. A `permission_id` that names no pending
  permission still gets a typed 404, never a silent reroute (#1549 #28).

## [0.9.5-beta.1] — 2026-10-02

### Added

- `POST /v1/server/shutdown`: the graceful stop of a server `clio_agent.serve` spawned
  (hidden unless the process was started with `CLIO_SERVE_MANAGED=1`). It takes the
  server's bearer in `Authorization` (loopback included; `401 authentication_required`
  otherwise) and answers `202 {status: "stopping", exit_path}` like
  `POST /v1/desktop/shutdown`. `serve.ensure_server` now starts the server with a
  one-use `CLIO_AUTH_TOKEN`, so such a server also requires that bearer from
  non-loopback peers (the token is in its owner-only credential record).
- Compaction is visible: `compaction.started` / `compaction.completed` /
  `compaction.failed` events (`session_id`, `compaction_id`, `scope`, `trigger`
  `auto|manual`, `turn_id`; completed adds `message_id`, `part_id`,
  `replaced_count`; failed adds `error {code, message}`, `message_id`, `part_id`),
  served on the event stream and as typed v3 events.
- A compaction is recorded as an `injection` part with `source: "summarization"`
  (`text`, `trigger`, `compaction_id`; `metadata.derived_from`), mid-turn inside the
  turn's assistant message, between turns as its own row. A failed one is a `notice`
  part (`source: "compaction_failed"`, `text`, `code`, `compaction_id`, `trigger`) the
  model is never told; v3 projects it as a `notice` block.
- `POST /v1/sessions/{sid}/compact?scope=` compacts one agent scope; the response is
  `{session_id, compacted, compactions: [...]}`.
- The `recall_context` agent tool returns compacted steps byte-exact.
- BestOfN / Refine on demand. The main agent has a `draft_alternatives(n, rubric,
  strategy, judge)` tool: `best_of_n` tries run in parallel, each a real agent run on
  its own clio-core scope (`<agent>#run<k>`); `refine` improves one draft at a time.
  `n` is capped by `variants.max_n` (`CLIO_VARIANTS_MAX_N`, default 4). An `injection`
  part (`source: variant_drafting`) tells the user drafts are being made.
- A human judge (`judge: user`, also as a spawn `strategy` or blueprint `module.judge`):
  the turn yields a `choice` question whose options are the drafts (`value`: the try's
  scope id, `description`: its final text) and whose `metadata.variants_id` names the
  run. Answer with `selected_options: [<draft id>]` (exactly one, else 422) and an
  optional `answer` (the comment; for `refine` it becomes the next draft's advice).
- GACT 0.3 frames for a run: `variant.try.upserted`, `variant.try.delta`,
  `variant.selected` (from the `variant.try` / `variant.try.delta` / `variant.selected`
  semantic events, all carrying `variants_id`); a try's other semantic events and
  injection blocks carry `variants_id` / `try_index`.
- A human-judged run that ends without a pick is a typed terminal state, recorded in
  clio-core, never a generic `failed`: run `status` `superseded` (a new turn started
  while the drafts question was pending: the user sent a new message instead),
  `cancelled` (the question was dismissed) or `expired` (the pick's window ended), with
  `closed_reason` `variant_pick_superseded|cancelled|expired`, `closed_at` and, when
  superseded, `superseded_by_message_id` -- on `GET /v1/sessions/{sid}/variant-runs`
  and on a new `variant.closed` event / v3 frame (entity `variants_id`; payload `status`,
  `reason`, `question_id`, `closed_at`, `candidates: [{try_index, scope, text}]`,
  `superseded_by_message_id`). A superseded question is `cancelled` with
  `metadata.variant_resolution: "superseded"` and `metadata.superseded_by_message_id`;
  a later answer to it is a 409 and nothing resumes. The session's `variant_pending`
  pointer is cleared, and the next turn's agent gets an `injection`
  (`source: variant_closed`) saying none of the drafts is in the conversation. The
  preference record of a closed run keeps its candidates (`status`, no pick).
- `draft_alternatives` takes `expiresInSeconds` (judge `user`; default none, as
  `ask_user`): the pick's window. A `POST /messages` naming a drafts question in
  `answers_question_id` is a 422 `drafts_question_needs_pick` (answer it with
  `selected_options: [<draft id>]`).

### Changed

- `variant.try` is now emitted when a try starts (`running`) and ends (`completed` with
  `text`, `tokens` and, when judged, `score`; or `failed` with `error`); every variant
  event and `variant_selection` carries the run's `variants_id`. A variant try's
  streamed text goes to its `variant.try.delta` tab, no longer into the turn's answer.
- MCP and clio-core waits are progress-based (#1577). An MCP connect, listing or
  `POST /v1/mcp/servers/{sid}/reconnect` waits while the server's own process tree
  works, up to `tools.mcp.max_wait_s` (180 s); a `tools.mcp.no_progress_s` window
  (default 30 s) with no answer and no server work is a typed failure. The reconnect
  route's `504 mcp_reconnect_timeout` carries `details.reason` (`no_progress` or
  `ceiling`) in place of `details.timeout_s`. A clio-core daemon still starting, a slow
  write, the native attach and `initialize_cte` are waited for while the daemon
  progresses (`arc.liveness.max_wait_s`); a daemon that cannot be located is
  `clio_core_daemon_pid_unresolved`, a daemon still starting at the ceiling is
  `clio_core_daemon_start_ceiling` and is left running for the next attach.
- `POST /v1/artifacts/{id}/table-query` is progress-based (#1577): the query runs on
  its own thread and is waited for while that thread consumes CPU, up to
  `artifacts.table_query_max_wait_s` (180 s); a `artifacts.table_query_no_progress_s`
  window (default 30 s) with no answer and no CPU work is a typed
  `504 table_query_stalled` (`details.reason` `no_progress` or `ceiling`,
  `details.waited_s`, `details.no_progress_s`), replacing `504 table_query_timeout`.
  A client disconnect still cancels the query (`499 table_query_client_disconnected`).
- `serve.stop_server` stops a server it spawned gracefully on every platform: it calls
  `POST /v1/server/shutdown`, so the lifespan teardown runs (turn drain, clio-core client
  release, flushes), and waits while the server's process tree progresses
  (`arc.liveness.stop_no_progress_s` window, `arc.liveness.max_wait_s` ceiling). A server
  that cannot be asked or stops progressing is killed and reported as `killed` with a
  typed `kill_reason`; a stop no longer starts with terminate-then-kill. A stop that lands
  during the boot clio-core attach waits for it, so the attached client is released.

### Removed

- `tools.mcp.setup_timeout_s`, `tools.mcp.cold_spawn_runaway_s`,
  `tools.mcp.launcher_cache_lock_timeout_s` and `limits.mcp_reconnect_timeout_s` (and
  their `CLIO_*` variables): replaced by the progress-based waits above. A leftover one
  is a typed `config_key_removed` error naming where it is set.
- `artifacts.table_query_timeout_s` (`CLIO_ARTIFACTS_TABLE_QUERY_TIMEOUT_S`): replaced
  by the progress-based table-query wait above. A leftover one is a typed
  `config_key_removed` error.

- `POST /v1/sessions/{sid}/context/compact` (use `POST /v1/sessions/{sid}/compact?scope=`),
  the `session.compacted` event and the `compaction` part: new compactions never write
  it, and a stored one is served as the summarization injection.
- The Codex SDK transport. The `codex` provider's only transport is `direct`
  (CLIO's own sign-in, else the Codex CLI login at `$CODEX_HOME/auth.json`):
  the Codex catalog row has no `transports` list, its models carry no
  `transport` tag and the row no `client` fact. A Codex `PUT /v1/providers/lm`
  naming any `variant` (`direct` included) is a 422, and a Codex message model
  reference naming one is a typed `400 model_transport_removed`. A leftover
  `lm.codex_variant` / `CLIO_CODEX_VARIANT` is a typed `config_key_removed`
  error naming where it is set; `providers.codex.stateful_capacity` and
  `limits.codex_sdk_progress_timeout_s` are gone. The Codex user-updatable
  component is the `openai-codex-cli-bin` runtime alone.
- The `model_reply_unparseable` turn error (0.9.4.24): the agent loop reads the
  model's reply typed, with no output-format parsing, so a reply with no tool call is
  the answer, shown as written, and an unreadable text tool-call block goes back to
  the model as a tool error it can correct.

### Fixed

- Without a CLIO sign-in, Codex direct reads the Codex CLI login from
  `$CODEX_HOME/auth.json`; it read `~/.codex/auth.json` whatever `CODEX_HOME`
  said.

## [0.9.4.24] — 2026-09-30

### Fixed

- A turn whose model reply is neither a tool call nor a readable answer (for
  example, the model announces its next step and stops) now ends with the
  recoverable error `model_reply_unparseable` instead of `empty_response`.
  `error_info.details` carries the raw reply (`raw_reply`), the parse message,
  the exception type and the step index, so the trace shows what the model said.

## [0.9.4.23] — 2026-09-30

### Fixed

- Deploying to a remote SSH host that already runs a healthy CLIO under a
  different install root or version no longer stops it without asking. The
  claim step now reports it as `found` (with its version and pid) instead of
  silently replacing it; `POST /v1/infrastructure/services/clio_agent/actions`
  fails with the typed `clio_deploy_version_conflict` reason (and a
  `conflict` record) until the caller re-issues the action with
  `configuration.on_conflict` set to `"connect"` (adopt it as-is) or
  `"replace"` (stop it and install this desktop's version) (#1528).

### Added

- A2UI `clio.chart.v1`: charts from presets or an Altair / Vega-Lite spec,
  rows from inline `data` or a `dataUri` narrowed with `dataQuery`
  (clio-schemas 0.5.1).
- Every data-carrying A2UI component (map, data table, workflow, code,
  mermaid, diff) accepts inline values or a `dataUri`; map and table take
  `dataQuery`, `*Field` column names and a `selectionField` for linked
  selection.
- `POST /v1/artifacts/{id}/table-query`: filter, aggregate, downsample, sort
  and page a registered table; `columns` omitted returns all columns.
- `create_a2ui_surface` accepts `components_path`, and every surface's final
  definition is stored as an artifact (reported in the tool result).
- `load_skill` accepts several `files` in one call; catalog skills list every
  component on one generated line (description and signature).

### Changed

- Claim of an existing remote CLIO reports a different version as `found`
  (with its version, pid and health) instead of stopping it; install/start
  take a one-time `on_conflict: connect | replace`.
- Provider plan limits and safety refusals reach the transcript as short,
  typed messages (`claude_code_plan_limit`, `codex_plan_limit`,
  `provider_safety_refusal`) and are never retried.

### Removed

- A2UI `clio.time-series.v1` (replaced by `clio.chart.v1`).

## [0.9.4.22] — 2026-09-29

No GACT-contract change. Desktop hotfix release: ships the desktop app 0.11.2.23
(deploying CLIO to a remote computer no longer fails at the final connect step).

## [0.9.4.21] — 2026-09-29

No GACT-contract change. Desktop hotfix release: ships the desktop app 0.11.2.22
(big screen zoom support and a What's new window after updates).

## [0.9.4.20] — 2026-09-27

## [0.9.4.19] — 2026-09-27

### Added

- Provider catalog model rows carry `model_facts` next to `capability_tags`:
  the model's description (raw text, plain text with markdown links reduced to
  labels, and the links), release date at the precision its source states,
  `recent` (released within six months, judged when the catalog is served),
  pricing per 1M tokens, and parameter count (total, plus mixture-of-experts
  active and expert counts when a source states them). Each fact names the
  sources that state it and is `null` when none does; a size is never read
  from a model's name. A price is `usd` with a number, or `variable` (it
  depends on the routed model) or `subscription` (Claude Code, Codex) with no
  number. What the endpoint charges comes first; a LiteLLM list price is used
  when the endpoint states none, and is otherwise listed as an alternative.
- Every provider-catalog model row carries `accepted_parameters`
  (`clio_schemas.AcceptedParameter`, clio-schemas 0.4.1): only the response
  settings that model and its endpoint accept -- temperature, top_p, top_k,
  min_p, presence/frequency/repetition penalty, seed, longest reply, and a
  local server's context size and parallel slots -- each with its kind, range,
  group, the default clio actually sends (the model's recommended value, or
  `null` for the provider's own) and the evidence behind it. Claude Code and
  both Codex transports accept none; an OpenRouter model lists exactly its
  route's `supported_parameters`.
- `PUT /v1/providers/lm` takes `frequency_penalty`, `repetition_penalty` and
  `seed`, refuses a value outside an accepted setting's range with a typed 422
  (`response_setting_out_of_range`), and `GET /v1/providers/lm` echoes every
  saved setting (`top_p`, `top_k`, `min_p`, the penalties, `seed`, `parallel`).

### Changed

- The per-token `pricing` field on provider catalog model rows is removed;
  `model_facts.pricing` replaces it.
- A saved setting the bound model does not accept is kept and never sent, and
  each drop is logged (`response_setting_not_sent`). Codex and Claude Code no
  longer receive sampling fields their SDKs ignore. Ollama's `top_k`, `min_p`,
  `repeat_penalty` and `num_ctx` now reach its `options`; LM Studio receives
  `top_k` and `repeat_penalty`; OpenRouter receives `top_k`, `min_p` and
  `repetition_penalty` where the route supports them.

### Fixed

- A model whose own id starts with its provider's name, such as OpenRouter's
  free router `openrouter/free`, reaches the provider unchanged. It was sent
  as `free`, and every turn failed with "No endpoints available".
- A provider's HTTP error (404, 401, 429, ...) fails the turn with one line in
  the provider's own words, such as `OpenRouter: User not found. (HTTP 401)`,
  instead of "live streaming failed before emitting output: ExceptionGroup[...]"
  or, on a non-streamed turn, "agent.forward raised: litellm.NotFoundError: ...".
  "Codex sign-in is required" and the Claude Code install message are only
  reported when Codex or Claude Code is the configured provider; any 401 used
  to be reported as a Codex sign-in.
- A message's model becomes the session's `model` when the message is
  accepted, whatever the turn then does, and a `session.updated` event carries
  it. The pick used to live only in the client, so a reload or a failed turn
  showed "Choose model" again.
- Security: a web page could make the user's browser change state on a local
  CLIO without a token (cancel turns, install provider support, run sandbox
  setup, reconnect MCP servers). A request without a valid bearer token that
  uses POST, PUT, PATCH or DELETE and names an untrusted `Origin` (or is marked
  `Sec-Fetch-Site: cross-site`) is now refused with `403 origin_not_allowed`
  and logged. Trusted origins are the Desktop WebView, `gact.cors.origins`, and
  the server's own loopback origin for the same-origin web UI. Clients that
  send no `Origin` (the Desktop's native bridge, curl, SDKs) and requests with
  a valid token are unaffected.
- Security: a foreign domain re-pointed at 127.0.0.1 (DNS rebinding) could read
  a local CLIO's sessions, messages and files without a token. Every request
  and WebSocket upgrade without a valid bearer token must now address
  `localhost`, `127.0.0.1` or `[::1]` (any port), or a host listed in the new
  `gact.allowed_hosts` (`CLIO_GACT_ALLOWED_HOSTS`) for a LAN or container
  deployment; others get `403 host_not_allowed`. The `clio-web` image's nginx
  now forwards the browser's `Host` with its port and the request scheme, so
  the same-origin web UI keeps matching its own origin.
- A provider served from its last-good model list (for example OpenRouter with
  no usable key) lost every fact except limits, tools, modalities and task, so
  its models showed no reasoning, structured output, router, free or pricing
  tags. The full records are now kept and restored.
- The Desktop SSH transport socket (`/v1/infrastructure/targets/{id}/transport`)
  says why it refused an attachment (#1478). A client that offers
  `clio.infrastructure.v2` gets the handshake, then a close frame with code
  4401/4403/4404/4409 and reason `authentication_required`,
  `origin_not_allowed`, `target_not_found` or `target_not_ssh`; an admitted v2
  client first receives `{"type": "attached", "target_id": ...}`.
  `clio.infrastructure.v1` clients keep the pre-handshake refusal, and every
  refusal is logged. The socket accepts a browser `Origin` only from the
  Desktop WebView (`tauri://localhost`, `http(s)://tauri.localhost`) or
  `gact.cors.origins`, and requires the bearer token from every peer,
  loopback included.
- A foreground server publishes `<runtime state dir>/gact-servers/<port>.json`
  (port, pid, the bearer token it enforces or `null`; owner-only) while it
  serves, so a Desktop that attaches to an already-running CLIO presents the
  real token instead of an empty one.
- `GET /v1/desktop/attach` answers 204 when the request may open the
  bearer-only surfaces (the SSH transport socket, desktop shutdown) and 401
  `authentication_required` when it may not. A desktop attaching to a CLIO that
  published no credential record asks here without a token to learn whether
  one is enforced (#1478).

## [0.9.4.18] — 2026-09-26

### Added

- Every provider-catalog model row carries `capability_tags`: input and output
  modalities, capabilities, model type and role, tasks, domains and free or
  router flags, each with the source and detail it came from. No tag is
  served for a fact no source states. OpenRouter lists every output modality,
  and non-chat models are tagged as surrogates and refused as the chat model.
- `GET/POST /v1/providers/servers`, `PATCH/DELETE /v1/providers/servers/{id}`
  and `POST /v1/providers/servers/{id}/check` keep local and self-hosted model
  server addresses without making them the default provider. Every change and
  check runs one live handshake and returns what it found.
- The `codex` provider has two transports: `sdk` (the Codex SDK with your own
  Codex sign-in) and `direct`, which talks to your ChatGPT subscription from
  CLIO's own process with browser, device code or paste sign-in and no Codex
  CLI. The provider is offered when either transport is usable, and the
  catalog lists each model once per transport. `POST
  /v1/providers/{id}/auth` (start, complete, status, logout) is one sign-in
  API for every provider that needs one, ALCF included.
- `view_image` and `view_pdf` results carry a `workspace_file` presentation
  block (`workspace_id`, `path`, `media_type`, `sha256`, `pages`) so clients
  can show the file the agent looked at.
- The v3 session projection carries `tokens_input`, `tokens_output` and
  `cost_usd`. Cost is `null` when no source reports one, never a made up
  `0.0`. `GET /v1/system/latest-release` returns the latest CLIO release.
- An uploaded resource becomes a citable source artifact when it is copied
  into the workspace, so deliverables can show it in their lineage.
- Model capability detection reads each server type directly (llama.cpp,
  vLLM, Ollama, LM Studio, OpenRouter, ALCF) plus Hugging Face repository
  data and a maintained model overlay; ALCF vision and embedding models are
  recognized.

### Changed

- A request sends sampling parameters only when you set them or the model's
  recommended settings name one; `temperature` defaults to unset. Reasoning
  is mapped per model and server type.
- The Claude Code provider keeps one SDK client per session across turns.
- A message that names a model runs its session on that model with no global
  provider apply first. A Codex pick carries its transport (`variant`).
- One clio-core daemon per machine: every CLIO on a machine shares one
  daemon, and the client attaches with the daemon's own configuration.
  clio-core state is kept per host (`~/.clio/hosts/<host>`, CTE data under
  `<data>/cte/hosts/<host>`), so nodes sharing a home directory do not
  collide; the old location is moved once on first start. A new
  `clio_core_attach` health row reports `starting`, `attached` or
  `unavailable` with a reason.
- clio-core (iowarp-core) is 2.2.1.
- A remote deploy installs exactly the CLIO version the desktop runs, adopts
  or stops a CLIO already on the remote port, and cleans up after a failed or
  cancelled deploy. Remote status comes from the node's `/v1/health`.

### Fixed

- A remote server answers `/v1/health` at once while it boots and attaches to
  the clio-core daemon it started. The launcher works behind a site HTTP
  proxy and on a home directory shared by login and compute nodes.
- SSH targets accept an unset key file or install location, and the
  infrastructure transport negotiates its WebSocket subprotocol.
- ALCF turns record token usage; Vertex AI and Bedrock name missing host
  credentials instead of asking for an API key.
- Ollama no longer returns 404, and providers that share a wire kind are no
  longer confused with each other.
- Model aliases such as `sonnet` get their model's image and PDF support.
- Writes under deep workspace paths work on Windows without long path
  support.
- A crashed or cancelled turn start reports its real cause.
- A session reports `idle` only once its turn has fully finished, so a
  message sent right after no longer becomes a steer or a `session_busy`
  409.
- Idle Claude Code CLI processes are released after their idle timeout,
  instead of staying resident until the next session starts.
- The assistant message is saved before `message.completed` and
  `turn.completed` are published, so fetching it right after the event no
  longer returns 404.
- Token counting works offline: the bundled tokenizer files are used as
  shipped instead of being downloaded again, and concurrent first loads no
  longer race.
- On Windows, a console or redirected output in a legacy code page no longer
  crashes the server or CLI on non-ASCII output; console streams are UTF-8.
- Default registry setup records its reasons again (the `stage` field
  collided with the audit envelope and the reason was dropped).

## [0.9.4.17] — 2026-09-24

### Changed

- Which A2UI catalogs an agent can produce against is now declared per agent.
  An agent's `a2ui_catalogs` is the complete list, in preference order, and
  nothing is implicit: the builtin `clio-workspace` and `basic` catalogs are
  available only to agents that list them by name, next to pack catalogs
  declared as `name: relative/dir`. A surface that names no catalog gets the
  first listed catalog the client supports, so it no longer defaults to Basic.
  `GET /v1/sessions/{sid}/a2ui/capabilities`, the session catalog route (whose
  producible rows now come first, in the agent's order), the agent rows'
  `a2ui_capabilities`, the catalog skills, and the producer tools all follow
  that list. An agent that lists no catalogs gets no A2UI producer tools and no
  catalog skills, and the session records `a2ui_no_catalogs_declared`. Basic
  is still installed and still renders existing surfaces. An unknown builtin
  name, a missing catalog directory, or two declarations of one name with
  different origins is a validation error. The built-in agent a session runs
  when no Agent Blueprint is active declares `clio-workspace`, and every
  shipped marketplace agent declares at least `clio-workspace`. The generated
  catalog skills state each catalog's id and which one is the agent's default.
- After an upgrade, the first start re-installs the default registry packs you
  have not edited, so installed packs pick up the new catalog declarations.
  Edited packs are left alone, and a failed re-install is retried on the next
  start.

### Fixed

- The A2UI catalog list omits empty sidecar fields instead of sending them as
  `null`, which made clients reject every catalog and show created surfaces as
  unavailable.
- A resource is copied into the workspace once, when its upload completes,
  instead of on every listing. A failed copy is recorded on that resource
  (`materialization`) and no longer fails the whole listing. Names that are
  unsafe as Windows filenames are mapped rather than rejected.
- `GET /v1/workspaces/{wid}/files` lists dot folders, `.clio` included, after
  the user's own entries, and reports `truncated` from the real walk. It
  accepts `include_hidden` and `exclude_service_storage`. Reading CLIO's own
  sandbox cache or the workspace `.clio/config.yaml` is refused.
- Shell and file tools default to the active workspace root, not the server's
  own working directory.
- Provider catalog: a provider's last confirmed models are kept and served
  stale while a live check is retried in the background. ALCF sign-in and
  "Check provider" refresh that provider. An ALCF answer that requires a new
  sign-in reports `argonne_reauthentication_required` and no longer looks
  ready, and a missing Globus package reports `argonne_sdk_missing`.
- Reasoning: each model reports its real levels, default, and source,
  including Claude effort levels up to `max` and Codex `minimal`, `max` and
  `ultra`. A message's `reasoning_effort` is applied to its turn, recorded in
  its provenance, and inherited by spawned children on the same model. A
  stored level counts only when a person chose it, and catalog rows carry
  model aliases with `resolved_model_id` on the LM configuration.
- Provider display names no longer include the sign-in method; it is reported
  separately as `auth_label`.

## [0.9.4.16] — 2026-09-23

### Fixed

- Updating CLIO from the desktop no longer leaves a service that cannot start.
  The bundled runtime shipped precompiled files that Python never rechecked
  against their source, and without the package records an in-place update
  needs to remove the previous version. After the update from 0.9.4.14 to
  0.9.4.15 the dependencies kept running their old code, and the desktop showed
  "launcher exited early" when it reconnected. New runtimes are built with
  checked precompiled files and keep their package records. A runtime already
  updated in place repairs itself the first time the new version starts: it
  removes the outdated precompiled files, package records and files the old
  versions left behind, and writes what it removed to the desktop's startup
  log.
- The desktop (gact-tui 0.11.2.17) now checks that an updated CLIO service
  loads before reporting the update as done, and reports a failed update with
  the error instead of failing later when it reconnects.

## [0.9.4.15] — 2026-09-23

### Added

- `view_pdf`: an agent on a PDF-capable model can attach a workspace PDF, or a
  page range of it, natively to its next step. Offered only when the model's
  discovered capabilities include `pdf` (today the Claude Code models; Codex
  reports text and image only). The built-in `work-with-pdfs` skill reads with
  it when available and falls back to conversion and rendered pages otherwise.

### Fixed

- Claude Code can be selected again with a current account. Its models,
  capabilities and default come from CLIO's published catalog (Fable 5.1,
  Sonnet 5, Haiku 4.5; default Sonnet 5), and sign-in is checked once with
  `claude auth status` instead of probing every model through the SDK.
- Shell commands run until they exit instead of being killed after 5 to 30
  seconds; a model can still pass its own timeout, and cancelling a turn stops
  the command and everything it started.
- `GET /v1/catalog/tools` no longer fails with a server error for the built-in
  agent's declared native tools.
- The A2UI update and delete surface tools build correctly again.

### Changed

- CLIO implements A2UI v0.9.1: the official message, capability, data-model and
  error schemas; the official Basic catalog plus blueprint-declared,
  pack-installed catalogs; catalog functions and checks; validated against the
  official conformance corpus in browser and desktop. Not supported: A2UI 1.0,
  inline catalogs, A2A transport, pack-shipped renderer code.
- Agent blueprints declare their A2UI catalogs the same way they declare MCP
  servers; installing a blueprint's pack now installs its catalogs too, and
  each catalog is disclosed to the agent as a catalog skill alongside its
  instructions.
- Interactive-surface actions (button presses, form submissions, selections)
  now carry catalog-declared functions and checks, and are recorded durably in
  the session transcript with idle, steer, and waiting-user delivery to the
  owning agent instead of a fire-and-forget acknowledgment.
- The client and server negotiate A2UI capabilities (supported catalogs,
  inline-catalog acceptance) on every session instead of assuming a single
  fixed catalog.
- An agent blueprint can declare a minimum required CLIO version
  (`requires.clio_agent`); a blueprint or pack that needs a newer CLIO is
  refused with a clear reason instead of installing into an unsupported
  runtime.
- The former fixed set of special client-side action names is gone. Every
  interactive-surface event is a single, agent-bound structured event, and its
  destination (the agent, a permission gate, or a run) is declared by the
  catalog rather than hard-coded.


## [0.9.4.14] - 2026-09-22

### Fixed

- Bundle Desktop v0.11.2.15 with front-door SSH jump-route editing, native
  interactive OpenSSH authentication semantics, and a real connection test
  that uses the deployment transport.

## [0.9.4.13] - 2026-09-22

### Added

- Make the active CLIO instance the durable owner of infrastructure targets,
  service records, external endpoints, lifecycle operations, progress, logs,
  connection strategies, and configurable installation roots.
- Materialize uploaded sources as safe working copies in the active workspace
  and provide executable visual PDF inspection workflows for agents.

### Changed

- Delegate only interactive SSH authentication and byte transport to Desktop,
  using the system OpenSSH client so host-key prompts, passwords, Kerberos,
  security keys, ProxyJump chains, Duo, and rolling passwords remain native.
- Render remote files by media type and keep binary/PDF previews outside the
  agent loop so workspace browsing cannot block an active session.

### Fixed

- Reuse one SSH connection for probes, lifecycle operations, and private
  forwards; restore transports after network loss without redeploying services
  or replaying destructive operations.
- Select loopback, directly reachable TCP/HTTPS, or SSH forwarding from the
  active CLIO's perspective and keep managed deployments distinct from
  connection-only external services.
- Keep composer behavior menus mutually exclusive, synchronize provider/model
  changes across live sessions, and preserve structured remote `@` references.

## [0.9.4.12] - 2026-09-20

### Fixed

- Apply the Deep Research execution mode as the real `deep-researcher`
  blueprint over the selected base agent, including every spawned researcher
  and critic, without changing the session's persistent base blueprint.
- Allow an agent to re-version its own artifact when it authored the target
  with an absolute workspace path.
- Bundle Desktop v0.11.2.13 and CLIO Web Search v0.3.1 for reliable remote
  general search and clean service shutdown.
- Preserve the documented image-input capability of Claude Code aliases in the
  provider catalog instead of reducing unrefreshed aliases to text-only.
- Consolidate version status and direct updates into the workspace bottom bar,
  and restore provider visibility management to the model picker's footer.

## [0.9.4.11] - 2026-09-20

### Fixed

- Keep the native desktop workspace inside the height remaining below the
  title bar, so Settings and version controls remain visible on short windows
  and route content scrolls within the window.

## [0.9.4.10] - 2026-09-20

This is the signed update target used to verify Desktop-only, CLIO-only, and
combined installed updates from the repaired v0.9.4.9 updater.

## [0.9.4.9] - 2026-09-20

### Fixed

- Managed CLIO updates now replace stale package code and metadata left by
  older bundled runtimes, purge cached bytecode, and verify the version Python
  actually imports before reporting success.

## [0.9.4.8] - 2026-09-20

### Fixed

- Keep the workspace navigation footer visible on short desktop windows so
  Settings and the version/update control stay reachable while the workspace
  list scrolls independently.

## [0.9.4.7] - 2026-09-20

This is the signed update target used to verify Desktop-only, CLIO-only, and
combined installed updates from v0.9.4.6.

## [0.9.4.6] - 2026-09-20

### Fixed

- Managed bundled CLIO updates now use the runtime's shipped `bin/uv`
  executable, so the individual CLIO and combined update actions perform the
  requested upgrade instead of failing before launch.

## [0.9.4.5] - 2026-09-20

### Fixed

- Keep the desktop's compact version and update control visible beside
  Settings, including on shorter windows.

## [0.9.4.4] - 2026-09-20

This intentionally minimal follow-up is the live acceptance target for the
independent Desktop-only, CLIO-only, and combined signed updater paths added in
v0.9.4.3.

## [0.9.4.3] - 2026-09-20

### Fixed

- Desktop and agent releases now expose truthful, independently actionable
  version state; the bundled Windows agent can update in place while desktop
  updates use the signed lightweight installer, with a combined one-restart
  path when both are behind.
- ALCF sign-in now installs missing Argonne/Globus support quietly on the
  connected agent and forces a fresh interactive login, instead of ending with
  a manual `pip install` instruction or reusing a token the gateway rejected.
- Provider catalogs now reuse their in-process snapshot, refresh in the
  background without replacing usable picker rows, broadcast explicit model
  refreshes to connected clients, and keep ready CLI-provider aliases usable.

## [0.9.4.2] - 2026-09-20

This maintenance release completes the desktop infrastructure and remote
deployment acceptance work begun in v0.9.4.1. It was live-verified by deploying
CLIO and CLIO Web Search from the Windows desktop to Ares, connecting the
service to that remote agent, and completing a Deep Research run through it.

### Added

- Remote deployments can keep CLIO data, runtime coordination, and clio-core
  CTE state under an explicit persistent installation root.
- Desktop-managed Web Search connections are stored as normal MCP
  configuration, including their deployment identity and advertised tool
  catalog.
- Missing optional provider dependencies can be installed by the desktop
  workflow instead of ending at an unactionable error.

### Changed

- The bundled Windows runtime is packed once for installation and unpacked
  atomically on first managed boot, substantially reducing install and
  uninstall time without moving initialization back into the user's first
  agent launch.
- Installed launchers root mutable agent and clio-core state under the selected
  installation, including non-system drives on Windows and custom persistent
  filesystems on Linux.
- Active turns receive a graceful drain window before a forced shutdown, while
  independent CLIO and MCP processes remain outside the desktop ownership tree.

### Fixed

- Desktop boot, shutdown, provider configuration, MCP fleet recovery, sandbox
  reporting, and clio-core capacity checks now preserve the intended lifecycle
  semantics across local and SSH-managed installations.
- Codex-backed remote runs retain their provider configuration without
  requiring an unrelated LM Studio endpoint.
- The release bundle preinstalls the Web Search adapter and Argonne/Globus
  support needed by installer-selected services and providers.

## [0.9.4.1] - 2026-09-19

This maintenance release repairs the bundled desktop first-launch path found
during external-user verification of v0.9.4, and adds signed desktop
auto-update alongside a set of desktop-panel and provider-handshake fixes.

### Added

- The desktop Quit action now stops the shared local core only when the
  quitting client is its last one, so a second open desktop window no longer
  loses its backend out from under it.
- Protected-execution (sandbox) setup can now be started from the desktop,
  instead of requiring a separate elevated command.
- Tool catalog rows now expose each tool's typed inputs/outputs and its
  domain, instead of an opaque name-only listing.
- A read-only marketplace update check reports when a newer version of a
  registered agent-blueprint source is available, without installing it.
- The desktop versions panel's blocks are now driven by the backend's
  reported capabilities, instead of a fixed, potentially stale list.
- Desktop bundles are now signed, and the app checks for and applies updates
  automatically.
- The Windows installer now carries CLIO's own wizard artwork and application
  icon instead of the packaging tool's defaults.

### Fixed

- A provider's first bind now carries the handshake-applied settings
  (including the thinking-level echo), instead of only taking effect on a
  later reconnect.
- Desktop quit latency is reduced: LM Studio discovery is interrupted
  immediately, and the stop-helper is reaped as soon as its port goes down
  instead of waiting out a fixed timeout.
- Installed blueprints are now found correctly through the Windows packaged
  install path's alias.
- Bundled desktop packaging now prepares Python bytecode before installation,
  so the first launch does not perform one-time import compilation or fall
  through to the manual service-address screen.
- Bundled desktop startup now launches the local service without eagerly
  selecting or authenticating a model provider; provider credentials are
  validated only after the app is available and the user chooses a provider.
- Windows bundles retain the Codex SDK's packaged executable while pruning
  generated Python launcher stubs, so the Codex subscription provider remains
  usable after installation.
- Managed Windows desktop launches keep the local backend process tree hidden
  while retaining its diagnostic boot log.
- Managed desktop sessions use a stable app-data workspace instead of
  inheriting whichever directory launched the executable.
- Managed desktop state is isolated from CLI and test profiles while the full
  marketplace blueprint catalog remains available on a fresh installation.
- Agent-less desktop startup defers loading DSPy's model runtime until a real
  tool is constructed, shortening the connection-critical launch path.
- The desktop connection indicator now explains its current health or degraded
  state on hover instead of relying on color alone.
- Windows upgrades and uninstalls stop only the managed CLIO process tree before
  replacing files, so the bundled runtime is removed cleanly; the standard
  opt-in checkbox still controls whether user data is also removed.
- Four-part CLIO maintenance versions such as `0.9.4.1` are translated to
  numeric SemVer build metadata for Tauri while public tags and asset names
  keep the CLIO release version.

## [0.9.4] - 2026-09-16

This patch release completes the v0.9.3 publication by repairing the CLIO TUI
container build while preserving the same qualified backend, GACT, Marketplace,
desktop, and website revisions.

### Fixed

- The `clio-tui` Docker build now receives the exact GACT submodule revision and
  commit time explicitly, so source-only Docker contexts retain truthful TUI
  version provenance without requiring copied `.git` internals.
- Cross-compiled TUI release binaries are now inspected with Go's portable
  binary metadata reader instead of being executed on the Linux build host.
- CLIO-branded desktop packages now inherit the CLIO release version, so the
  embedded application version and installer filenames match the release that
  produced them instead of exposing the independent GACT desktop-shell version.
- Provider context metadata now reads the catalog bundled with the pinned
  LiteLLM wheel instead of a mutable upstream branch, preventing release behavior
  and CI results from changing after a commit has already passed.

## [0.9.3] - 2026-09-16

This patch release updates the public REUI-first product site and repairs the
bundled desktop startup experience.

### Fixed

- The bundled desktop now explains that its private CLIO service is starting
  and will connect automatically. It no longer presents a manual connection
  address while the service selects its ephemeral localhost port.

### Changed

- The public site now leads with the web workspace, Desktop and Web access,
  current release downloads, and real EarthScope and Factorio Flat evidence
  captured during the v0.9.2 qualification campaign. The terminal UI remains
  available as an optional interface rather than the primary product view.

## [0.9.2] - 2026-09-13

This release pairs the agent runtime with the new GACT React workspace and
expands the bundled scientific blueprint catalog.

### Added

- A shared browser and desktop workspace for streamed conversations, file and
  artifact review, planning, attachments, child-agent navigation, workspace
  memory, workflows, and execution evidence.
- Native MCP Apps and MCP 2026-07-28 interactions, including elicitation,
  multi-round tool input, durable task progress, cancellation, and prompts.
- A2UI 0.9.1 surfaces with trusted components, persisted state, and structured
  actions returned to the owning agent.
- Provider discovery, secure configuration, native reasoning streams, and
  managed local or remote services for supported runtimes.
- New and expanded marketplace packs for EarthScope, Factorio Flat, phenotype
  analysis, and SPOTTER AI. Factorio Flat includes Daisy Quach's materials
  science, manufacturing, characterization, testing, fatigue, and data-analysis
  specialists.

### Changed

- Tool calls now carry server-declared semantic presentations with labeled
  arguments, bounded results, resource-aware layouts, and internal navigation.
- Child work uses explicit Spawn, Observe, Message, Wait, and Collect operations
  with stable task identity and resumable observation cursors.
- Goal completion uses the bounded model judge as its sole semantic authority;
  the former deterministic model-authored predicate remains removed.
- Direct ReAct completion no longer runs hidden forced-submit or repair model
  calls after the visible loop.

### Fixed

- Context compaction retains the complete human transcript while starting model
  materialization at the latest checkpoint, including repeated compaction and
  restart recovery.
- Tool-output chunks, external-input provenance, and finalization state retain
  their typed identities across streaming, reload, and interrupted turns.
- Resource conversion, workspace-memory search, and child-agent results identify
  their inputs and outcomes instead of exposing unlabeled transport payloads.

## [0.9.1.1] - 2026-08-20

Emergency hotfix for a real-user capability loss on 0.9.1.

### Fixed

- **Blueprint MCP servers could be permanently lost to one transient failure at activation.** The async blueprint mounting introduced in 0.9.1 cached a PARTIAL server fleet as final: a declared server that lost the launcher-cache lock race or exceeded the setup window on a slow filesystem (reported on an NFS-backed home with concurrent cold spawns - geo and pandas never mounted while plot and ndp did) stayed missing for the workspace's entire lifetime, and the resulting expert failures never named the unmounted server. Now: lock and setup waits are liveness-driven (they wait while the holder/process is genuinely alive, with only generous typed runaway backstops - no per-box timeout tuning required); a workspace whose mounted set does not match the blueprint's declared set is never a cached end-state (missing servers are re-attempted and the fleet converges); and a declared tool that is unavailable because its server failed to mount fails WITH the server name and the typed mount-failure reason.

## [0.9.1] — 2026-08-19

> **Note:** `0.10.0a1` was tagged from this same content on 2026-08-19 and
> then retracted (its GitHub tag/page were deleted) before it reached a
> default install; PyPI's `0.10.0a1` upload is orphaned and invisible to
> stable-ordering installs. The work itself was never wrong, only the
> version lane: the v0.10 program (MCP v2, federation, and the Session v3
> UI — `docs/design/v010-program-2026-08.md`, program umbrella #1096) does
> not cut its first real `0.10.0` tag until P5, once the paired gact-tui
> Session v3 UI lands and the program's composed gate is green. Until then
> `0.9.x` is the sanctioned release lane, so this content ships as `0.9.1`
> instead. MCP v2 (P0-P1) and relay federation (P2) below are complete and
> live; the Session v3 UI (P3-P5) has not started.

This release carries the MCP 2026-07-28 protocol upgrade, relay federation
(one spawn surface, remote MCP tools, JARVIS/Spack, execution-output
artifact fetch), live model-catalog discovery, document artifacts + human
review, the spotter-ai approval mode, a session-scoped async-processes
surface, a round of relay-surface fixes (wait-as-commitment, unlimited
turn default, catalog TTL refresh), and a serve-boot performance redesign
that landed since the 0.10.0a1 prep.

### Added — MCP protocol v2 (P0-P1, #1096)

- **Protocol upgrade to the 2026-07-28 line** (#1107). fastmcp 4.0.0b1 /
  mcp 2.0.0 replace the prior 2025-11-25 pin; a published compatibility
  matrix confirms both the new line and legacy (pre-2026-07-28) MCP
  servers round-trip. A `server/discover` handshake floor stamps
  per-request `_meta` capability flags and `clientInfo` on every call
  through one client factory (#1111).
- **Elicitation bridged into the HITL question pipeline** (#1113). A
  server-initiated elicitation (form or URL mode) now mints the same
  `UserQuestion` a native ask does — one answer surface, no parallel
  store — and parks the in-flight tool call on an async-safe future
  until the user answers, declines, or cancels.
- **Bounded multi-round tool-input retry (MRTR)** (#1114). A tool call
  that comes back `InputRequiredResult` is retried with the user's
  supplied inputs for a bounded number of rounds instead of failing
  outright, with a typed exhaustion reason if the rounds run out.
- **Durable, reconnectable tasks extension client** (SEP-2663, #1115).
  Long-running MCP tool calls get a durable, deduplicated task record
  that survives a reconnect (poll/resume by task id) instead of being
  tied to one connection's lifetime.
- **Foreground call cancellation** (#1116) and **`prompts/get` support**
  (#1117) round out the client surface.
- **MCP client auth** (#1118): custom headers on runtime-configured
  server specs, plus OAuth, for non-loopback and third-party MCP servers.
- **Typed protocol refusals + an extended degrade catalog** (#1112) so a
  version mismatch or unsupported result shape surfaces as a specific
  reason instead of a generic tool failure.
- Our own fs/shell/gateway MCP servers speak the new line, verified by a
  standing conformance suite pinned to the 2026-07-28 spec.

### Added — relay federation (P2, #1096)

- **One spawn surface, local or remote** (#1127). `spawn_agent_task` /
  `spawn_agents_parallel` take a `placement` parameter (`local` or
  `relay:<cluster>`, with a session-policy fallback) instead of separate
  local/remote tools; a `RelayExpertInvoker` (#1126) runs a spawned
  child on a remote cluster through the identical grammar (same
  `expert_handoff`/run-handle part shapes, same typed errors) a local
  child uses, verified by a parity suite parametrized over both
  implementations. A runs registry/API projects both uniformly.
- **`message-an-agent`, unified across the boundary** (#1128): steer,
  queue, and wake a spawned agent — local or remote — through one tool.
- **Remote MCP federation tools** (#1129): a remote application's tools
  are called as durable `mcp_call` jobs behind a handle-first surface;
  an oversized result fails with a typed reason instead of being
  silently truncated.
- **Curated JARVIS/Spack durable-job surface** (#1130): submit and query
  HPC application runs (e.g. ParaView, LAMMPS) over the relay transport;
  `jarvis_run` is handle-first (submit only), and `jarvis_get_execution`
  gives one unified lifecycle/progress/artifacts/services view.
- **Background-exit injection + live execution views** (#1131): a
  detached remote job's completion is injected back into the session
  exactly once, with a live progress view streamed over SSE.
- **`relay_fetch_artifact`**: transfers one bounded remote execution
  output into the local workspace as a first-class artifact (the
  execution-output artifact path on the clio-agent side).
- Relay's own state machine (`RELAY_STATE_MAP`) and schema shapes are
  shared via the new `clio-schemas` package (#1120, #1121), with
  cross-repo schema-equality CI guarding drift.

### Added — model catalog & provider governance

- **Live model-catalog discovery** (#1211): `codex` and `claude_code`
  provider catalogs are now discovered from the live CLI/account instead
  of hardcoded, with a `POST /v1/providers/models/refresh` overlay and
  the built-in `update-models` skill as the model-facing interface. A
  failed probe never clears a provider's prior discovered list.
- **Typed model-rejection classification** (#1184): a model the account
  no longer serves now raises a typed rejection on both the `codex` and
  `claude_code` bridges instead of being misclassified as a transient
  error and retried 2-3 times for nothing.
- `claude_code` defaults to Sonnet under the standing cost policy.

### Added — session surfaces

- **Session-scoped async-processes surface** (#1205): `GET
  /v1/sessions/{sid}/async-processes` unions spawned agent tasks with
  durable MCP task records (relay/JARVIS jobs included) into one tray,
  with live SSE updates and explicit retention/dismiss semantics.
- **Document artifacts + human review**: document production and
  rendition, plus routes for a human to review a generated document
  before it's finalized.
- **Spotter-ai approval mode**: a fifth `session.approval_mode` (grants
  no auto-approval of its own — behaves like `ask`) that arms a standing
  push-wake watcher child bound to its own Agent Blueprint; a generic
  `action_card` part and a `raise_alert_card` tool let an agent surface
  something that needs attention without a bespoke UI part per use case.
- Blueprint marketplace packs install by default (all packs, deduped
  discovery, durable uninstalls) instead of requiring manual selection.

### Changed

- **`wait_for_terminal` is honored as a real commitment** (#1224,
  #1225). The relay federation wrapper previously forwarded
  `wait_for_terminal` but always returned the same queued handle,
  forcing a second `relay_wait` call and roughly doubling agent tool
  calls; it now resolves through the durable task record, and the MCP
  executor no longer silently truncates an undeclared-budget wait at a
  30s per-tool default.
- **Unlimited turn budget is the default** (#1224, #1226). The ReAct
  loop's per-turn iteration cap no longer defaults to a deterministic
  formula that could starve a long-running orchestrator mid-task; a cap
  now survives only as an explicit, blueprint-declared opt-in. The
  provider-level session turn budget (`max_turns`) is likewise unlimited
  by default, bounding the SDK session rather than one query.
- **Relay's tool-surface catalog refreshes on a TTL** (#1224, #1227,
  default 300s) instead of being discovered once at boot and cached
  forever, so a tool that appears on the door later becomes usable
  without a restart.
- **A named-but-unprojected relay tool degrades per-tool, not per-agent**
  (#1224, #1228): if an agent's tool ACL names a relay tool the door
  advertises but clio hadn't projected (e.g. `relay_artifact_lineage`,
  `relay_status`), that one tool now degrades with a typed reason
  instead of bricking the whole agent build.
- **Provider chain-of-thought reaches the wire again**: a CLI default
  change had silently dropped every `claude_code` thinking delta: the
  SDK now requests summarized display explicitly, Sonnet gets the same
  conservative thinking floor Haiku already had, and a redacted delta is
  now a typed `provider_thinking_redacted` reason instead of a silent drop.
- **Serve boot is lazy and non-blocking** (#1232). The boot gateway now
  mounts only the active session's blueprint-declared MCP servers instead
  of every installed blueprint's, and lists every declared namespace
  concurrently with its own per-namespace deadline instead of serially —
  three dead namespaces, or one heavy unrelated science pack, no longer
  cost minutes of boot. A namespace that misses its deadline degrades
  typed and self-heals on a background probe; "agent ready" never waits
  on a declared MCP server.
- **Concurrent MCP launcher spawns no longer race the same cache**
  (#1232). A stdio MCP launcher spawn now takes a bounded, clio-owned
  lock before touching the shared uv cache, failing fast with a typed
  reason instead of hanging when the lock is wedged; a per-server
  `probe_timeout_retries` override no longer inflates every sibling
  server's connect budget.
- **Boot reaps provably orphaned MCP/CLI child processes** (#1232). A
  process-census pass now kills, not just reports, a child process whose
  parent is confirmed dead (re-checked at kill time); the daemon-owning
  clio-core process is never a candidate.

### Fixed

- **Ambient-relay turn poison** (#1229): a stale repo-root `.env` and a
  library's import-time dotenv load could leak relay endpoint
  environment variables into an unrelated turn, dialing a half-dead door
  and stalling for roughly 15 seconds. Fixed at the source (retired
  `.env`), at the discovery seam (never runs an ambient round trip
  inside a turn), and by test-fixture isolation.
- `/v1/sessions` no longer 500s on sessions written by an older server
  version.
- Server errors (5xx) now reach the browser as a real error instead of
  an opaque "Failed to fetch".
- A session no longer silently inherits a blueprint or expert-pack
  default it never activated.
- `POST /messages` with a missing `parts[]` returns a typed 400 instead
  of an internal error.
- A namespace-dispatch defect that mis-reported real backend tool
  failures as "unknown tool" is fixed.
- MCP tool-result plumbing: list/bool results reach the UI as JSON
  instead of a Python repr, typed MCP content blocks and tool titles are
  preserved end to end, and turn-end artifact rollups land every mint in
  a turn's tree on the parent message.
- **Relay task records bind to the live session, not the relay
  owner-session** (#1231, PR #1234). The production relay client is a
  boot-time singleton reused across many turns/sessions, so it previously
  stamped every task with the relay owner-session id, which no CLIO
  session store could ever resolve; task records now resolve the active
  gact session fresh at submit time. A job's bounded console tail also
  now folds into the session's live `mcp_task.*` event stream on every
  poll, so long-running remote jobs show real progress instead of going
  silent until completion.
- **Relay federation tools are usable on the first turn** (#1232
  follow-up). Lazy boot deferred the relay federation's projected tool
  definitions to a background pass, so any agent whose tool ACL named a
  relay tool before that pass completed bricked typed instead of working.
  Federation tools now seed synchronously alongside the built-ins, first
  discovery pushes onto the live agent (not only internal server state),
  and an unconfigured relay transport still stays a strict no-op (no
  ambient discovery leaking into an unrelated turn).
- **`relay_list_artifacts` and `relay_read_artifact` are reachable.** A
  remote job's produced (not only consumed) artifacts are now listed,
  and the tool that fetches their bytes is projected onto the agent
  surface — closing a gap where a remote job's minted output artifact
  was undiscoverable and, even once found, unreadable from any client
  tool.

## [0.9.0] — 2026-07-29

### Governance surfaces campaign (#1057)

Rebuilds three model-governance surfaces — planning mode, hooks, and
loop/goal/cron autonomy — as ONE declarative, priority-ordered, tighten-only
policy layer on the #1031 `grant_resolver`, plus the P0 permission-engine uplift
they all ride. Deletion-first: the hardcoded plan lock, both old hook systems,
and the `chat` session mode are removed, not extended. Live-gated end-to-end:
all 17 required gates pass on a real self-provisioned CTE (private port, zero
untyped degrade reasons) — plan write-deny, plan-exit approve with no phantom
re-approval, a PreToolUse hook firing on a live tool call, reserved-metadata
400, cron firing a scheduled turn, a loop tripping a sticky bound, and an
LLM-judge goal met + cleared.

### Added

- **New user commands `/loop`, `/goal`, `/cron` (+ `/schedule` alias)** (#1079-#1082).
  Model-callable tools land alongside: `loop_wakeup` (self-paced cross-turn
  iteration), read-only `goal_status`, `cron_create`/`cron_list`/`cron_delete`,
  and `write_todos` (execution-phase checklist). All auto-attached to react
  experts; `create_artifact` and `plan_exit` join the same auto-tool set.
- **Autonomous loop** (#1079). `loop_wakeup(delay_seconds, prompt, reason, stop)`
  arms at most one pending wakeup (delay clamped [60,3600], typed reason) with
  first-class typed bounds — `loop_max_iters` (default 100) and a
  `max_wallclock`/`max_tokens`/`max_usd` budget measured as delta since loop
  start. The first tripped bound ends the loop with a structured reason;
  end/cancel/delete cancels the pending wakeup (store row + daemon entry).
- **Goal conditions** (#1080). A goal is a built-in Stop-hook condition
  (`/goal` or a declared `set_goal` skill-effect only — never a model-callable
  set_goal, RULE 1) evaluated at turn-finalize by a bounded LLM judge and
  re-driven on the loop-inbox seam until met (`goal_met`) or a bound trips
  (`goal_max_iters`/`goal_budget`). The model gets only read-only `goal_status`.
- **Cron scheduler improvements** (#1081). Local-timezone/DST-correct `next_fire`
  (per-schedule IANA tz, system-local default), `run_at`/`delay_s` one-shots,
  exponential-backoff retry, anti-runaway clamps (min-interval, max-lifetime,
  max_fires/until — all typed), explicit overlap policy, and the
  `cron_create`/`list`/`delete` tool triad with cancel-both (store row + daemon
  deferred entry).
- **Planning mode, engine-backed** (#1062-#1068). Plan/architect read-only
  enforcement is now declarative `plan_acl` rows resolved through the one
  `grant_resolver`, structurally unbypassable by any user policy store. Adds: a
  clio-owned per-session plan-file lifecycle with a create-vs-edit reminder that
  survives compaction; the sole writable path is `<repo>/.clio/plans/*.md`; a
  `plan_exit` tool with an N-way approval flow (auto / interactive / exit-only /
  reject-with-feedback, decisionless = reject-safe); a built-in `planning` skill
  entry (declares `enter_mode:plan`); `plan_workflow`/`plan_small` variants that
  shape the reminder; skill-supplied operator playbooks with per-step
  `tools_allowed` allowlists (tighten-only through the resolver); save-and-reuse
  of an approved plan as a provenance-tracked, replayable playbook; and
  stall-triggered replanning suggestions injected next turn.
- **Declarative hooks — one new system** (#1069-#1075). A single subprocess
  hook system driven by `.clio/hooks.json` (user/project/managed scope, required
  stable id) on the industry exit-0 (allow/parse stdout) / exit-2 (deny + stderr
  to model) wire. Events: `PreToolUse`, `PostToolUse`, `PostToolBatch`,
  `UserPromptSubmit`, `Stop` (bounded block-to-re-drive, capped), `BeforeModel`/
  `AfterModel` (per-request LM wrapper: synthesize/route/modify), `SessionStart`/
  `End`, `SubagentStart`/`Stop`, `PreCompact`, `SemanticEvent`. Decisions rank
  most-restrictive-wins (deny > defer > ask > synthesize > modify > allow),
  reads are never gated, and a hook allow can never override a permission deny.
  Read-only `GET /v1/hooks` introspects every loaded hook (id/events/match/
  source/trust/enabled + recent audit); sha256 trust fingerprinting drops a hook
  whose config/script bytes changed (`hook_untrusted_content_changed`); `defer`
  is a durable first-class decision at every yield point including `PreToolUse`.
  Audit rides the semantic highway (`hook.invoked`, trace-only); a `hooks.*`
  config family replaces the old `CLIO_HOOKS_*`/`hooks.backend` keys.
- **Skill privileged-effects substrate** (#1062, #1082). A skill may declare a
  frontmatter-only, runtime-executed effect (never body text or model prose):
  `enter_mode`, `spawn_subagent_with_skill`, `loop`, `set_goal`, `schedule`,
  `plan_workflow`/`plan_small`. Every effect is bound to the same bounded infra
  and cannot escape a restrictive mode, over-grant, or evade the loop/goal/cron
  bounds; malformed/unknown effects raise typed errors.

### Changed

- **Permissions — engine uplift** (#1059-#1061). `resolve()` no longer returns on
  first match: it collects all matching rows, takes the highest-priority band,
  and breaks a same-band tie most-restrictively (deny > defer > ask >
  allow_workspace > allow_session > allow). Rows gain optional `modes` (session
  mode) and `on` (hook event) scope axes and the `plan_acl`/`hook` kind
  discriminators. Built-in fs/shell tools now declare MCP `ToolAnnotations`
  (readOnly/destructive/openWorld) as the single classification source of truth;
  absent/partial annotations are treated most-restrictively. Migration preserves
  legacy first-match behavior exactly.
- **Permissions — grant kind enforcement (#1057, B4).** A workspace domain grant
  is now resolved strictly on the domain axis: a host-bearing (`host_pattern`)
  policy row is stamped `kind="domain"` and no longer carries a stray
  `tool_name_pattern: "*"`, and the resolver admits a row into a resolve only
  when its kind shares the caller's axis. Previously a persisted domain grant's
  `"*"` tool glob bled into every `kind="tool"` resolve, so a fleet-egress allow
  authorized every tool call in the workspace. **Behavior change:** any
  deployment that relied on that domain→tool kind-bleed to authorize tool calls
  loses it — re-grant the tools explicitly. Persisted rows self-heal to the
  corrected shape on the next load/flush.
- **Reserved client-metadata keys are rejected** (#1057, B2). A client-supplied
  message `metadata` carrying an internal turn-control key (e.g.
  `hook_defer_resume`, plan-exit/stop-defer resume markers) is now rejected with
  a typed `400 reserved_metadata_key` — **breaking for any client that sent one**
  — across every client-writable ingest (`POST /messages`, `.../retry`,
  `/agent-tasks/{id}/steer`). Reject, not strip (no silent coercion).
- **Goal completion is LLM-judge only** (#1057, A4). The deterministic
  workflow_state predicate tier was removed as the halt authority — a predicate
  over model-authored state let the model grade its own homework (RULE 1). The
  bounded LLM judge is the sole completion decision; the typed loop/goal bounds
  remain the hard stops. A goal is armed only by the user (`/goal`) or a declared
  `set_goal` skill-effect.
- **Loop hard bounds are sticky** (#1057, A1). After a loop halts on a hard bound
  (`loop_max_iters`/`loop_budget`/session-ended), the model can no longer
  silently re-arm a fresh loop — `loop_wakeup` raises
  `loop_bound_tripped_rearm_denied`; only a user `/loop` clears it (the model's
  own `stop` is not sticky).

### Fixed

- **Plan-exit phantom re-approval** (#1057, B1, blocker). A resolved plan-exit
  request stored as `{}` read as a live request, so the resumed turn minted a
  second approval question and hijacked the turn. The pause seam now treats `{}`
  as absent.
- **Hook stdout multi-object parse** (#1057, B3, blocker). A JSON-shaped banner
  printed before a hook's real tagged-union output shadowed the decision (a real
  deny read as allow). The parser now scans every decodable object and resolves
  most-restrictively (tighten-only — a smuggled allow can never beat a real deny).
- **`create_artifact` in plan mode** (#1057). The content-write gate consulted the
  resolver without the resolved target path, so the `<plans>/*.md` carve-out
  never won over the plan-mode deny — the model could not write its designated
  plan file and `plan_exit` was unreachable end-to-end. The consult now carries
  the resolved path, making plan mode workable end-to-end.
- **`cron_delete` cross-session leak** (#1057, A5). `cron_delete` discarded the
  active session, so a model could cancel another session's schedule and use the
  return as an enumeration oracle. It now cancels only owned schedules (a
  wrong-owner request is indistinguishable from missing; typed
  `cron_delete_not_owner`). The HTTP delete route keeps its cross-session reach.
- **DST fall-back rapid re-fire** (#1057, A6). `next_fire` could return an instant
  before its reference during a fall-back overlap, rapid-refiring through the
  repeated hour. Every candidate is now floored at the reference instant.
- **Plan-ACL anti-lockout narrowed to `plan_exit`** (#1057, B5). A user's explicit
  deny of a plan-safe tool (`ask_user`/`web_fetch`) was overridden by the
  plan-mode allow-band. Only `plan_exit` now keeps the anti-lockout override so
  the user's denies are honored; the mode-aware denial message is shown only when
  leaving plan mode would actually unblock the call.
- **`PreToolUse` ordering** (#1070). The ported `PreToolUse` consumer now fires
  after the read-only fast-allow, fixing the prior reads-gated ordering bug.

### Removed

- **The `chat` session mode** (#1063). It was documented as no-destructive but no
  code enforced it; `mode="chat"` now **422s**. Default mode stays `edit`.
- **Both legacy hook systems** (#1069, #1070, #1075). The dead `/v1/hooks` CRUD +
  `declarative_hooks` registry, `runtime/hooks.py`, blueprint-packaged
  `load_hook_descriptors`, and the dead packaged-hook enable subsystem are
  deleted, replaced by the one declarative system above.
- **The deterministic goal-predicate tier** (#1057, A4) and the unreachable
  `loop_stalled` no-progress bound (#1057, A3) — see Changed for the goal rationale.

## [0.8.1] — 2026-07-24

### Added — post-#974 three-pillar redesign (#1031)

Unifies the permission model, adds a single async loop-inbox, and completes the
provenance DAG for cross-job reproducibility. All three pillars are live-gated
end-to-end (standalone + a composed multi-job/multi-workspace pipeline). GACT
surface:

- **Permissions (P1)**: one `GrantRecord` (subject × decision × scope × grantor)
  resolved by a single `grant_resolver`; reads are structurally never gated. A new
  `session.approval_mode` axis (`ask` · `auto-edits` · `bypass` · `ai-review`),
  orthogonal to the plan/architect read-only lock, set via
  `PATCH /v1/sessions/{sid}`; the unified `POST /v1/workspaces/{wid}/grants` `kind`
  body (`fs_root`/`domain`/`tool`). FS grants apply live at the loop boundary
  (stop→apply→restart). `ai-review` routes an un-granted write to an in-process
  reviewer that resolves the pending row (recorded `grantor=reviewer`; fail-safe →
  escalate to human). An explicit `deny`/`ask` policy always beats the mode.
- **Loop-inbox (P2)**: a single per-session inbox injects async child
  completions/failures AND mid-turn user messages into the running ReAct loop. A
  second POST while a turn runs is now a **202 steer** (the `409 session_busy`
  busy-path is deleted), surfaced mid-turn; a fire-and-forget child completing
  during the parent's turn injects into its next ReAct step (`loop_inbox.drained`)
  rather than only the next turn. Human-facing live handle:
  `GET /v1/agent-tasks/{id}/live` + `POST /v1/agent-tasks/{id}/steer`.
- **Provenance (P3)**: cross-JOB / cross-workspace lineage binds by global path
  identity (not sha) with revision-on-change; an executed `.py`/`.sh` is designated
  a SCRIPT artifact on use; single-artifact reproduce is transitive with a
  complete-closure export policy. `b = transform(a)` now reproduces across job
  boundaries (`used` `cross_workspace_bind`).

### Added — sandboxing campaign (#974)

OS-level write confinement for every process the agent spawns, a network chokepoint that
records all child egress, grants as first-class recorded events, and the provenance-tier
UPGRADES that make #966's honest floor enforcing. Backend ladder srt → Landlock → none;
srt is the Windows path (one-time `clio sandbox setup`). GACT-contract surface:

- **Events** (all trace-only, never on the SSE UI wire): `sandbox.state` (boot conformance),
  `net.egress` (per-child egress), `artifact.policy_violation` (fence-denied out-of-root
  write), and the `boundary.*` grant family.
- **Permissions**: a new `network_egress` request kind (deny-mode grant-on-first-domain)
  reusing the existing gate + policy store; a `host_pattern` domain vocabulary.
- **Routes**: `POST /v1/workspaces/{wid}/grants` — a recorded root or domain grant (a
  user/model decision, `boundary.granted` with grantor + sticky-policy provenance).
- **Provenance**: `gap → policy_violation` (`prevented`/`detected`); the per-edge
  `lease-window → fence_proven` upgrade on generated edges (fence proved output-territory
  exclusivity by construction; `contended` records stay unproven); egress →
  `used web:<domain>@<time>` ingest edges.
- **Doctor**: the `sandbox` row (fence mechanism + typed reason), the census `confinement`
  column (wrapped vs verifiably-excluded seams), and the `sandbox_conformance` row (the
  zero-untyped-degrade guarantee: a typed mechanism/reason per seam on every tier).
- **CLI**: `clio sandbox setup` (one-time self-elevating UAC on Windows) / `clio sandbox
  status`.

### Added — artifacts campaign (#966)

The first-class artifacts campaign lands `b = transform(a)` provenance and gives
every meaningful session output a durable, hash-pinned, versioned record. GACT
surface (vendor `x_clio_artifacts`, SPEC §6.26):

- **Artifact routes**: `GET /v1/sessions/{sid}/artifacts` (+ `?include_children`),
  `GET /v1/workspaces/{wid}/artifacts`, `GET /v1/workspaces/{wid}/artifacts/{name}`
  (`?ref=latest|vN|<alias>`), `GET /v1/artifacts/{id}`, `GET /v1/artifacts/{id}/bytes`
  (hash-verified), `POST /v1/sessions/{sid}/artifacts/pin`,
  `POST /v1/workspaces/{wid}/artifacts/{name}/aliases`,
  `GET /v1/artifacts/{id}/lineage`, `GET /v1/sessions/{sid}/transforms`,
  `GET /v1/transforms/{activity_id}`.
- **RO-Crate export (S7)**: `GET /v1/artifacts/{id}/export` and
  `GET /v1/sessions/{sid}/export/bundle` return an RO-Crate zip — File entities with
  PROV lineage, TransformRecords serialized as schema.org `CreateAction`s, gap
  versions attributed to an unknown Agent — plus a compiled `reproduce.py` /
  `reproduce.ipynb` that re-runs the lineage with executable per-stage `sha256`
  assertions and honest per-stage verdicts (deterministic / write-bytes /
  re-runnable / agentic-only / gap-break). Exports register their content hashes as
  CAS GC roots.
- **Events**: the `artifact.created` / `artifact.version.added` /
  `artifact.alias.moved` family on the SSE UI wire; `artifact.used` /
  `artifact.transform.recorded` trace-only. `artifact.proposed` keeps its payload.
- **Parts**: a `resource_link` part is emitted per generated artifact at turn
  finalize (a plot/report now has outbound wire identity instead of a path string).

### Changed — path-string mechanisms deleted (S7, #973)

- Answer grounding no longer disk-scans `workflow_state.artifact_paths`; it
  validates/rewrites a final answer's fabricated deliverable-path citations against
  the session's **registered artifacts** (registry-sourced, `include_children`
  reach). The `evidence.py` heuristics and the inert `structured_outputs.artifacts`
  field are deleted; a baseline-0 CI guard
  (`scripts/check_no_artifact_scraper_vocabulary.py`) keeps the retired vocabulary
  out. No wire-shape change (grounding is server-internal answer hygiene).

## [0.8.0] — 2026-07-21

The agents-creating-agents campaign (#948) accumulated its GACT-surface changes
per slice; the sub-headers below are slice-scoped so the whole surface story reads
top to bottom (S7 newest first, back to the S2–S3 substrate).

### Added (S6–S7)
- **The `ExpertInvoker` federation seam is minted** (#948 S7 / #671; internal
  infrastructure, no wire change today). `gact/agents/invoker.py` owns the
  transport-abstracted expert-execution boundary — an `ExpertInvoker` Protocol
  (`invoke`/`wait`/`check`/`cancel`) plus the in-process `InProcessExpertInvoker`
  that delegates to the exact spawn/registry/cancel primitives the spawn-runtime
  tools already use (the seam IS the substrate — no second execution pathway). Its
  serializable shapes (`TaskHandle`, `TaskResult`, `TaskEvent`, and the reused
  `TaskSpec`) are relay-compatible: `RELAY_STATE_MAP` records the 1:1 lossless
  mapping to clio-relay's durable job-record vocabulary so a later federation
  campaign swaps the executor BEHIND the seam, not in front of every caller. The
  model-facing tools keep calling the substrate directly in this slice; they
  migrate onto the invoker when federation lands. `TaskResult` carries a RESERVED
  `artifact_ref` (the #670 artifacts campaign fills it).
- **ARC/CTE runtime liveness is hardened with typed degrades** (#948 S7;
  operator-facing knobs). Every `ClioCoreStore` RPC (put/get/exists/scan/delete/
  clear/search) runs under a **progress-based** stall ladder in
  `arc/rpc_liveness.py` — never absolute wall-clock bounds (a call that answers on a
  later attempt succeeds; only a whole-RPC no-response counts as a stall). A stalled
  peer gets N reconnecting retries with growing backoff, then a typed
  `ClioCoreRuntimeLostError` (`reason=clio_core_rpc_stalled`) + gate quarantine so
  subsequent ops fast-fail instead of freezing the event loop (the S4 live-gate
  zombie-daemon incident). Config-first knobs with documented env overrides and
  fail-safe defaults: `CLIO_ARC_LIVENESS_STALL_AFTER_S` (30.0),
  `CLIO_ARC_LIVENESS_RETRIES` (3), `CLIO_ARC_LIVENESS_BACKOFF_INITIAL_S` (2.0),
  `CLIO_ARC_LIVENESS_BACKOFF_MAX_S` (15.0).
- **The memory budget is release-gated with background children active** (#948 S7 /
  #930 discipline; operator note, no wire change). The acceptance load in
  `scripts/mcp_mem_attribution.py` gained a `--children-pack` scenario: 3 concurrent
  claude-haiku sessions on the real CTE where session 0 fans out 2 background
  children (real child sessions via `spawn_agents_parallel`). Measured cold-max peak
  1.01 GB / settled final 0.73 GB (peak = cold max, final = median; 3 recorded runs
  + 1 gate-assert run), recorded in the
  `children` block of `scripts/mcp_mem_budget.json` per the ratchet contract
  (cold-max peak, median final, never raised to pass) — far under the 1.8/1.3
  campaign targets, with zero untyped degrades. Proven, not assumed: children cost
  bounded transcripts (`resident_ledgers`) + provider turns, and the #933 reaper
  cleans their fleets (`workspace_fleet_reaped reason=idle_ttl` every run).
- **Async spawn / wait / observe-later — the model decides** (#948 S6). Every
  model-driven spawn (`spawn_agent_task` / `spawn_agents_parallel`) is now
  fire-and-forget on ONE honest semantic: the handle returns IMMEDIATELY (`status`
  `queued|running` with the typed `queued_reason` at the concurrency cap) and the
  child turn is UNTIED to the spawning turn's lifetime — a parent turn ending never
  cancels its children (only cancelling the parent SESSION cascades). The model
  collects results three ways, and whichever reaches a finished task first CONSUMES
  it exactly once (`consumed_at` + an `agent.task.consumed` event, durable across a
  boot rebuild like `delegation_reported`): (a) `wait_agent_tasks` blocks on the
  children's completion; (b) `check_agent_tasks(task_ids?)` polls non-blocking and
  now returns finished tasks' bounded result excerpt + `message_ref` (+ reserved
  `artifact_ref`); (c) any completed-but-unconsumed child spawned in a PRIOR turn is
  injected as a bounded, clio-marked grounding block into the parent's NEXT turn
  input (task id, child expert, status, result excerpt, child session id) — the
  model reads it and decides; clio never auto-acts on the content. A FAILED child is
  observed-later and injected IDENTICALLY to a completed one (no branch on child
  output content anywhere in the runtime). The injection is bounded
  (`_MAX_NOTIFY_BLOCKS`); overflow stays pending for the following turn with a typed
  truncation note — never dropped.

### Changed (S6–S7)
- **Provider-summary serialization no longer warns every turn** (#948 S7; log
  noise, no wire change). The `PROMPT-CTX provider summary serialize failed` line
  fired each turn because `app.state.lm_config` is a plain dict fed to
  `dataclasses.asdict`; it is now serialized by shape (a `Mapping` directly, a
  dataclass via `asdict`, with the typed-repr fallback preserved for genuinely bad
  inputs).
- **`wait_agent_tasks` now REQUIRES `timeout_s`** (#948 S6 / #670) — BREAKING tool-arg
  change. A wait without a budget is a hang; the model passes its own budget and, on
  timeout, gets the current statuses and decides whether to keep waiting, keep
  working, or finish. The `spawn_agent_task` handle additionally carries the typed
  `queued_reason`. (The declared-workflow runner's internal step waits keep their own
  explicit per-step budgets.) The injected observe-later block is SERVER-composed
  grounding carrying the clio-owned `PENDING_TASK_NOTIFICATION_MARKER` (the #881
  marker discipline) so a presentation-model split keeps it out of the user-text
  lane; when that split machinery lands on this lineage, register the marker in its
  `_SERVER_APPENDED_CONTEXT_MARKERS` set.

### Added (S5)
- **Declared deterministic workflows** (#948 S5). A tier-1 orchestrator blueprint may
  declare a `workflow:` block — a `steps` list describing an `a -> b -> c` child pathway
  gated on typed `workflow_state` predicates (`when_state.<field>.exists` /
  `when_state.<field>.equals` / `when_child_completed`), reviving the retired
  continuation-contract shape. The runner (`gact/workflows.py`) executes the steps
  DETERMINISTICALLY in declaration order — each step is a real `spawn_child_turn` + wait
  with its own `AgentTask` record, evaluating its gate over the ACCUMULATED typed
  `workflow_state` (the declaration is the decision; the model is not in the loop for the
  declared steps). A gate that cannot be satisfied (missing field, a prior child that
  never completed) or a child that FAILS is a typed STALL — the run stops and returns
  `stalled{reason, step, predicate, observed}`, never a guess or a silent continuation.
  A react main enters the workflow via one `run_workflow` tool (present ONLY when a
  workflow is declared, mirroring the children-gated toolset); the tool returns the full
  run record (per-step task ids/results, accumulated `workflow_state`, terminal
  `completed | stalled`) and the model decides how to proceed from a stall. Invalid
  declarations (unknown child, dependency cycle, malformed predicate, an unproduced
  `when_child_completed`, or a `when_child_completed` produced by a LATER step — an
  acyclic-but-misordered workflow that would stall forever) are typed validation errors on
  the expert row that compose with the react-children hierarchy rules. A step whose child
  exceeds the step budget stalls with a distinct `workflow_step_timeout` reason (never the
  child-failed reason) and the orphaned child is cancelled so it stops holding a slot.
- **`fanout.max_workers` is now enforced** (#948 S5). A parent expert's declared
  `fanout: {enabled, max_workers}` bounds `spawn_agents_parallel`'s batch admission: at
  most `max_workers` of the parent's concurrent children at a depth RUN before the next
  spawn queues with the typed `concurrency_cap` reason (queue admission honors the bound
  too); the global per-depth cap remains the overall bound, and an absent/disabled
  declaration leaves the batch unbounded up to that cap.
- **Declarable `dspy.BestOfN` / `dspy.Refine` module variants** (#948 S5). A blueprint
  may widen its `module` from `{kind}` to `{kind, variant, n, threshold, reward}` — where
  `variant` is `best_of_n` or `refine` and `reward` declares an LM-as-judge signature
  (`instructions` + optional `inputs` + `target`). The inner `predict`/`chain_of_thought`/
  `react` program is wrapped in the REAL engine, whose reward is a generated source-backed
  scorer (an out-of-range/unparseable judge score clamps or degrades to `0.0` with a typed
  `variant.reward.parse_failed` log — never a crash). Invalid declarations (unknown
  variant, `n < 1`, missing/malformed reward or threshold) are typed validation errors
  surfaced on the expert row. The selected try's `winning_index` + `winning_score` (and
  every try's score) are stamped, additive, on the prediction as `variant_selection` — and
  carried across the expert boundary onto the assistant message metadata
  (`metadata.variant_selection`) so the winner is observable in the durable trace; each
  try emits a structured `variant.try` / `variant.reward` log. When EVERY try fails (total
  failure), the wrapper raises ONE typed error carrying the last try's real error + a
  per-try summary — identical for any `n` (previously the engine swallowed it to `None` for
  `n<=2` and raised only for `n>=3`). N in-process tries of one
  module in one session are partitioned per try on the ARC live plane + transcript-tap
  KEYS via a new `react_run` discriminator (folded only into keying, never attribution) so
  try N's model input never accumulates try N-1's trajectory.

### Fixed (S5)
- **The ensemble `run_index` now resets per parent turn** (#948 S5 / #953 [2][8]). The
  model-facing spawn paths (`spawn_agent_task` / `spawn_agents_parallel` and the declared-
  workflow runner) now stamp the active turn id on each spawn, so `run_index` restarts at 0
  each turn (it previously accumulated across the whole session because `parent_turn_id` was
  never populated).
- **The cancel cascade is now transitive** (#948 S5 / #953 [3]). Cancelling a parent turn
  cancels the whole descendant tree (grandchildren and deeper), depth-first and cycle-safe,
  so no nested child turn outlives the ancestor that spawned it.
- **Ensemble merge conflict rows carry `agent_id`** (#948 S5 / #953 [1]). Each `winner` /
  `loser_runs` attribution dict in a `workflow_state_merge_conflict` row now includes the
  child expert id, disambiguating a heterogeneous fan-out's same-`run_index` runs; the
  cross-expert tie-break (stable `run_index`, then wait-list order) is documented.

### Changed (S4–S5)
- **The legacy Tier-1 `ClioAgent` planner pathway is deleted** (#948 S4b). The
  planner loop (`ClioAgent.forward` / `_run_agent_loop` and its action-planner /
  answer-synthesizer / chat-tool-loop / ARC-persistence stack) and the turn
  engine's fall-through dispatch to it are gone; `ClioAgent` is now the runtime
  HOST only (provider identity, MCP tool fleet, ARC keystone, agent registry).
  Blueprint react mains are the only mains. This is an internal-engine change;
  the only wire-facing effect is a new typed `no_resolvable_agent` error (with
  `recovery_actions: [install_default_registry, activate_agent_blueprint]`) that
  a default/main session with **no** resolvable Agent Blueprint now returns —
  replacing the previous silent execution of the legacy planner.
- **The `CLIO_AGENT_ENABLE_LEGACY_NATIVE_EXPERTS` /
  `agents.enable_legacy_native_experts` knob is retired** (#948 S4b). It gated
  the deleted legacy native-expert runtime (routing Agent Blueprint experts to
  the tool/prompt user-agent runners instead of the blueprint runtime); with
  that runtime gone there is no configuration under which a blueprint agent
  routes anywhere else, so the flag no longer exists. Setting it now has no
  effect and it is dropped from `docs/ENVIRONMENT.md` / `.env.example`.
- **Mains are react agents; the settle/synthesis layer is deleted** (#948 S4 /
  #952). A tier-1 main runs the retained ReAct loop and its `answer` IS the
  user deliverable; it routes by CALLING the spawn-runtime tools
  (`spawn_agent_task` / `wait_agent_tasks` / `check_agent_tasks` /
  `spawn_agents_parallel`) over real child turns. The wire-facing
  `blueprint.delegation.{started,completed,failed,parent_resumed}` /
  `blueprint.fanout.started` events are re-emitted by the spawn runtime (event
  types unchanged); `parent_resumed` fires once per terminal child so the TUI
  active-agent indicator re-pins to the parent. The spawn runtime also appends
  the `expert_handoff` Parts the deleted sync-delegate path appended — one
  `delegate.started` header Part per spawn and one terminal return Part per
  child (success AND failure conclude on `stage: delegate.completed` with the
  outcome on `status`, #882) — so the canonical transcript renderer shows the
  delegation header / nesting / return row instead of a bare tool row. The
  completed payload now carries `task_id` / `message_ref` / `error_reason`
  alongside `output` / `workflow_state` / `stage` and no longer carries
  `return_to` / `tools_called` / `structured` (those live on the AgentTask
  record and the `agent.task.*` events).
- **Concurrent same-child ensembles + deterministic request-order merge** (#948
  S5 part 1 / #953). The SAME declared child may now be spawned N times
  concurrently in one parent turn (an ensemble): each run mints its own child
  session + `AgentTask` record and runs as its own concurrent child turn on the
  per-depth pool (up to `CLIO_MAX_CONCURRENT_AGENT_TASKS`). Wire-additive shape
  changes (nothing removed):
  - A new `run_index` integer field (0, 1, 2… in spawn order per
    `(parent_turn, child expert)`, durable on the record) rides the `AgentTask`
    record, the `agent.task.*` event payloads, the `blueprint.delegation.started`
    / `.completed` / `.failed` / `.parent_resumed` payloads, the `expert_handoff`
    started/return Part metadata, and the `spawn_agent_task` /
    `spawn_agents_parallel` tool return. It disambiguates an ensemble's otherwise
    identical child-id rows (the ARC `react_scope` deliberately stays the bare
    agent id per the S5 spike — run identity is a field, never a scope suffix).
  - `wait_agent_tasks` now returns two new keys alongside `results`:
    `merged_workflow_state` (the collected runs' typed `workflow_state` merged in
    REQUEST ORDER = `run_index` order, NOT completion order, so the merge is
    timing-independent) and `workflow_state_conflicts` — a list of typed
    `workflow_state_merge_conflict` rows (`{reason, key, winner:{run_index,
    task_id}, loser_runs:[…]}`), one per top-level key two-or-more runs set to
    different values. No silent last-writer: every collision is surfaced on the
    payload and logged structurally for the model to arbitrate.
- Typed blueprint validation: an expert with declared children must declare
  `module.kind: react` (children are reachable only via the spawn-runtime
  tools); `predict` / `chain_of_thought` remain valid for leaf experts only.
- Blueprint expert `answer` output is REQUIRED again — the optional-answer
  default existed so an orchestrator could defer its deliverable to a
  synthesis child; that pathway is deleted.
- Session agent-overlay export now round-trips the `module:` declaration
  (previously dropped, so an exported react parent re-loaded as `predict` and
  failed validation).
- An empty blueprint/prompt-agent `answer` is now a typed failure (raises into
  the `agent_error` ladder like the tool-agent path) instead of returning a
  silent empty deliverable with a "runtime settlement / declared-child handoff
  repair" rationale — the settle layer that consumed those empty answers is gone.
- The `subagents` capability flag is re-keyed to the spawn substrate: it still
  advertises child-agent support, now provided by real agent-task child sessions
  (`session_type=agent_task`) + `blueprint.delegation.*` events rather than the
  retired nanoagent subsessions / `subagent.*` events.

### Removed (S4)
- The settle/synthesis orchestration internals (#948 S4 / #952): the settle
  loop + parent re-invoke resume prompts (`turn_delegation.py`,
  `turn_delegation_arc.py`), the `final_responder` synthesis-child adoption
  (`turn_terminal.py`) and its degradation reasons, `answer_stream_visible`,
  the nanoagent post-hoc materialization (`turn_nanoagents.py`), the
  `next_expert`/`next_task` typed routing signature fields (internal, never
  wire fields), and the inline per-child delegate / fan-out tools. Marketplace
  packs are migrated (mains → react, synthesis children deleted) and the
  submodule pin updated. A baseline-0 CI guard
  (`scripts/check_no_settle_vocabulary.py`) keeps the vocabulary out.
- Fan-out terminal + nanoagent events retired (#948 S4 / #952, no silent
  retirement): the deleted inline fan-out tool emitted both
  `blueprint.fanout.started` AND `blueprint.fanout.completed`, and the deleted
  nanoagent path emitted `subagent.{started,completed}` (with
  `session_type: nanoagent`). The spawn runtime re-emits only
  `blueprint.fanout.started`; the per-child `blueprint.delegation.*` events are
  now the terminal signal for a fan-out batch (`fanout.completed`/`failed` had
  no wire consumer), and the delegation path uses `agent.task.*` with
  `session_type: agent_task` in place of `subagent.*`. Clients that reloaded the
  session list or raised a notification on `subagent.started` should key on
  `agent.task.started` / `blueprint.delegation.started` instead.
- Deletion closure for the settle removal (#948 S4 / #952): the orphaned
  answer-substitution machinery (`substitute_answer_from_delegation_evidence`,
  `_fallback_answer_from_delegation`, the `answer_substituted_from_delegation_evidence`
  turn-degradation reason and its now-unused per-session ledger), the stream-only
  parent-resume duplicate suppressor (its `parent.resumed` Part producer died with
  the settle loop), the dead sync-delegate prompt/state helpers
  (`_delegated_expert_prompt`, `_delegated_expert_public_prompt`,
  `_should_execute_delegated_handoff`, `_delegated_expert_agent_id`,
  `_failed_child_delegation_workflow_state`, `_append_session_workflow_state_context`,
  `_delegate_started_row`, `_public_task_from_composed_prompt`, and their app.py
  re-exports), and the orphaned Tier-3 nanoagent spawn primitive
  (`runtime/nanoagent.py`). The finalize-time stream-provenance assembler
  (formerly `turn_degradation.assemble_stream_and_degradation_metadata`) is
  retained as `turn_stream.assemble_stream_metadata`.

### Added (S2–S3 substrate)
- Child-turn substrate (#948 S3 / #951): `spawn_child_turn` spawns a declared child
  expert as a REAL turn in a REAL child session (projected as an `AgentTask`), on a
  dedicated executor pool (never the default), with depth/declared-child guards,
  FIFO queue admission at the concurrency cap, a completion hook that records the
  child's result, HITL-in-child typed failure, and a parent→children cancel cascade.
  The `#671` federation seam (`TaskSpec` serializable in/out).
- Agent-task API + event family (#948 S2 / #950): `GET /v1/sessions/{sid}/agent-tasks`,
  `GET /v1/agent-tasks/{task_id}`, `POST /v1/agent-tasks/{task_id}/cancel`, and the
  `agent.task.{queued,started,completed,failed,cancelled,consumed}` events
  (published on both the parent and child session channels). The `AgentTask`
  record projects over a child session's metadata (`session_type=="agent_task"`)
  — no new store — and its registry is rebuilt at boot from `sessions.json`.
  The paths are `agent-tasks`: `/v1/sessions/{sid}/tasks` + `/v1/tasks/{tid}`
  remain the #18 per-session manual task CRUD; S2's original same-path claim
  shadowed that GET by registration order (fixed in S4).

## [0.7.12] — 2026-07-17

### Fixed
- **Diagnosable desktop boot failures** (gact-tui#317, pinned via gact-tui
  v0.9.8). A bundled-MSI boot could fail with "sidecar did not report ready
  within 30s" and leave *zero* backend output in `backend-boot.log`, making
  the cause impossible to see. Now the sidecar launcher logs which backend it
  resolved before exec and forces `PYTHONUNBUFFERED` so the backend's boot
  transcript is captured in real time, and the supervisor records *why* the
  probe gave up (launcher exited early vs. never bound) instead of silently
  killing.

### Added
- **Inline, copyable boot log on the failure card** (gact-tui#317): a new
  `read_logs` desktop command surfaces the boot-log transcript inline with a
  Copy button, so a failed boot can be captured without leaving the app (the
  OS "Open logs" reveal stays as a secondary action).

### Changed
- The desktop splash renders the CLIO brand's real logo image instead of the
  placeholder "C" glyph (gact-tui#317). Desktop app 0.7.1 → 0.7.2.

## [0.7.4] — 2026-07-15

### Added
- Skill semantics with progressive disclosure (#916): experts get a tier-1
  skill *metadata* block plus a model-invoked `load_skill` tool (full bodies
  load on demand, never eagerly); `skill.loaded` provenance events stream on
  the wire, and turn provenance carries `resolved_skills` /
  `skill_resolution` so clients can render declared-skill status
  (gact-tui#315 is the client half).

### Removed
- **Legacy-path deletion** (#775 no-accretion; the strangler flags
  became the only semantics): the classic `_RetainingReAct` expert loop
  (`CLIO_REACTV2`), the parallel working-set write (`CLIO_ARC_WORKING_SET_FOLD`),
  the legacy transcript regime + per-session pin (`CLIO_TRANSCRIPT_PROJECTION`),
  the stateful-delta kill-switches (`CLIO_CLAUDE_CODE_STATEFUL_DELTA`,
  `CLIO_CODEX_STATEFUL_DELTA`), the claude_code `exec` batch transport
  (one `claude -p` per call), the codex `exec`/`sdk` batch transports, and
  the codex app-server kill-switch (`CLIO_CODEX_APP_SERVER`) with its
  `app_server_kill_switch` downgrade reason. All six env knobs are gone
  from `docs/ENVIRONMENT.md` / `.env.example`.

### Changed
- `PUT /v1/providers/lm`: `transport` accepts only `sdk` (claude_code) /
  `app_server` (codex); a deleted transport value returns a typed 400
  (`removed in the v0.8.0 cleanup`), never a silent downgrade. The route
  no longer leaked the codex transport default into non-codex binds, and
  the codex catalog preset's registry marker moved `codex://exec` →
  `codex://app-server` (the stale marker silently steered provider swaps
  onto the deleted batch path).
- `turn.completed` durable payloads never embed `final_message` on an
  ARC-backed server (atoms are the only transcript regime); the embed
  survives only in the no-ARC structural case.
- Typed-output repair for react experts now re-drives a forced `submit`
  over the retained History (the V2 repair) from the builders repair
  ladder; the classic extract-only re-run is gone.
- MCP fleets are memory-bounded (#930, #942; server-internal, no wire
  change, noted for operators): namespaces spawn on first tool call, boot
  reads tool definitions from a launcher-anchored cache (warm boots spawn
  zero server processes; cold boots list one namespace at a time), idle
  workspace fleets are reclaimed (TTL + LRU, typed reap reasons), stable
  clio-kit launchers respawn as direct venv interpreters, and the
  3-session acceptance load is budget-gated at release time
  (3.57 GB → 1.42 GB cold peak / 0.72 GB settled).

## [0.7.3] — 2026-07-14

### Fixed
- Portable-runtime prune, final pass: `python*-config` symlinks removed
  (the macOS leg died on a dangling `python3-config` after its target was
  pruned — and the GNU-only `-xtype` sweep silently no-opped on BSD find,
  our own silent-fallback class; the sweep is now portable), and
  distlib/setuptools Windows launcher stubs are pruned from site-packages
  (a 180KB `t64-arm.exe` inside the packed runtime masqueraded as the
  bundled installer and failed the 60MB payload floor on the linux legs).
  Linux validation in-tree before tagging: relocated boot green, zero
  dangling links, zero stray exes.

## [0.7.2] — 2026-07-14

### Fixed
- Portable-runtime prune left dangling `bin/` symlinks (e.g. `2to3` after
  its `2to3-3.12` target was deleted) that failed Tauri's resource walk on
  the unix bundled legs; the prune now removes non-interpreter symlinks
  and sweeps any dangling link. Validated end-to-end on Linux (WSL):
  relocated boot + `/v1/capabilities` green before tagging.

## [0.7.1] — 2026-07-14

### Fixed
- Release engineering: v0.7.0's tag pinned gact-tui at v0.9.6 (a rejected
  tag-fetch silently aborted the &&-chained pin checkout), so its bundled
  desktop legs failed loudly on the retired `clio-runtime` resources glob
  — the guard doing its job. v0.7.1 pins gact-tui **v0.9.7** (verified
  gitlink) and re-ships the identical payload; PyPI 0.7.0 artifacts were
  unaffected (wheel/sdist carry no submodule content).

## [0.7.0] — 2026-07-13

The second resource-usage campaign release (#893): the unified-ARC
highway ships as the default, the desktop bundle works on a fresh
computer end-to-end, and clio-agent's memory is hard-bounded. Pairs
with gact-tui **v0.9.7** and marketplace **v0.5.4**.

### Changed
- **Hard memory budget** (#906, release-gating): clio-core's storage
  runs a disk-only desktop topology — ONE pre-created RAM arena bounded
  at the user's memory budget (`arc.cte.ram_capacity` /
  `CLIO_ARC_CTE_RAM_CAPACITY`, default 1GB) as working memory, and ONE
  file tier at the user-designated dir (`arc.cte.dir`) holding all data.
  "Use 1GB of RAM, and whatever you want of disk." clio-core's own `0g`
  default (up to 80% of system DRAM — an HPC compute-node default) can
  no longer be inherited silently: boot-time typed warnings
  (`clio_core_ram_uncapped`, `clio_core_tier_topology`) and doctor rows
  flag unbounded arenas, legacy two-arena shapes, and undersized final
  layers. Live gate evidence: daemon peak 574MB under the 1GB bound
  through three full EarthScope sessions.
- clio-core blob writes ride a bounded, typed-loud retry
  (`clio_core_put_retry`, 3 attempts): transient PutBlob refusals (an
  eviction race, a post-restart container-restore gap, disk exhaustion —
  all caught live on the #893 gate) no longer turn one failed write into
  a failed turn under the atoms regime's must-succeed ingest.
- The unified-ARC highway regimes are the shipped defaults (#737, #893):
  the working-set fold (`CLIO_ARC_WORKING_SET_FOLD`) and the transcript
  projection (`CLIO_TRANSCRIPT_PROJECTION`) default ON — new sessions run
  single-copy on the canonical `_events` log (byte-equality proven per
  surface; reload==live green on the full real-session corpus). `=0` opts
  back into the legacy regime; existing sessions keep their pinned regime
  and their wire stays byte-identical.
- Stateful session-delta transports default ON for `claude_code` (SDK
  transport) and `codex` (app-server): `CLIO_CLAUDE_CODE_STATEFUL_DELTA` /
  `CLIO_CODEX_STATEFUL_DELTA` `=0` opt out. Live acceptance: delta TTFT
  1.79s vs 7+s cold (claude), 2.95s vs 7.37s (codex), 76.7% cached-input;
  every fallback-to-full-send is a typed reset reason.
- Boot-time environment conformance (#906): clio-core backend init inspects
  the EFFECTIVE `cte.yaml` and emits a typed `clio_core_ram_uncapped`
  warning when the ram cap is unbounded/unparseable/missing (the stale-0g
  incident shape); the doctor ram-cap row also reports the ram bdev
  capacity.

### Fixed
- The bundled desktop runtime is machine-portable (#909): the embedded
  clio-agent now ships its own interpreter (uv's standalone CPython copied
  into the runtime, wheel installed directly — no venv) and self-describes
  via a generic `runtime.json` manifest, invoked as `python -m
  clio_agent.gact`. The previous venv-based runtime hard-pointed
  `pyvenv.cfg home` at the CI runner's Python and could never start on a
  user's machine. `install/build-gact-runtime.{sh,ps1}` build it (moved
  here from gact-tui — the brand owns its runtime) and prove portability
  by booting a relocated copy; the bundle workflow builds the runtime from
  the released checkout and gates on the manifest being present.
- Desktop bundles ship their sidecar launcher again (#907): the CLIO branding
  overlay now declares `bundle.externalBin`, and the bundle workflow asserts
  the merged Tauri config + built launcher before packaging. Every desktop
  installer since v0.5.18 (first post-de-clio gact-tui pin) was missing the
  launcher and failed at boot with "sidecar launcher missing". Pairs with the
  gact-tui lookup fix (iowarp/gact-tui#309) — the installed sidecar is
  triple-stripped by the Tauri bundler. Known residual: the Windows-on-ARM
  leg publishes a raw `--no-bundle` exe with no launcher beside it and
  remains unfixed (noted in #907).

## [0.6.1] — 2026-07-13

### Fixed
- Release container images actually publish: the Docker workflow now runs on
  `v*` tags (its push-to-ghcr step was tag-gated but the workflow had no tag
  trigger, so release images were silently never pushed). v0.6.0's images
  ship under this tag.

## [0.6.0] — 2026-07-13

The resource-usage campaign release. Pairs with gact-tui **v0.9.6**
(pinned submodule) and marketplace **v0.5.4**.

### Added
- `PUT /v1/providers/lm` accepts `thinking_level` (`off|low|medium|high`;
  out-of-vocabulary values are a structured 422). `GET`/`PUT` responses
  report `thinking_level` and the resolved `thinking_effective`
  (including the typed `unsupported (<reason>)` form). SPEC §6.12 (#895).
- `LMProviderInfo.transport` may now report `app_server` — the codex
  warm app-server transport (#896).

### Changed
- The expert loop is dspy ReActV2 (append-only History; provider prompt
  prefix byte-stable across iterations). The SSE wire, semantic-event
  stream, and tree view are contract-identical (byte-equality suites on
  both paths); `CLIO_REACTV2=0` selects the classic loop (#901).
- Typed degradation reasons and doctor probe names that referred to the
  clio-core system as "CTE" are renamed `clio_core_*` (`CTEStore` →
  `ClioCoreStore`, `cte_daemon_not_listening` →
  `clio_core_daemon_not_listening`, etc.). CTE now names only the
  actual clio-core component (config artifacts unchanged).

### Fixed
- Blueprint install from `file:///C:/...` marketplace URIs works from
  native Windows processes (#903).
- The earthscope pack no longer misreports geo-filter tool failures as
  "no coverage"; the no-coverage terminal requires structural filter
  evidence (marketplace v0.5.4, #904).

## [0.5.18] — 2026-07-09

The grounding-demo release. Pairs with gact-tui **v0.9.5** (pinned
submodule) — #233 render parity + #232 protocol convergence on the
client side, matched by the contract-surface changes below on the
server side.

### Added
- `GET /v1/sessions/{id}/messages` now honors pagination
  (`before` / `limit` / `include_system`) and `GET /v1/sessions`
  honors the `parent_session_id` filter. These params were previously
  accepted but ignored (unbounded payloads; subsession UIs saw every
  session); they are now a normative contract with conformance
  coverage on the gact-tui side (#232, #872).

### Changed
- Compaction emits a **structured compaction part** (a typed part
  carrying the summary + metadata) instead of `[compact summary]`
  prose, so clients render it as a first-class part rather than
  scraping text (#832, #873).

### Removed
- Retired the legacy Codex HTTP bridge process. Switch
  `provider=codex` to the LiteLLM CustomLLM path; no bridge process is
  needed. Users pointing at `:18900/v1` should re-pick the `codex`
  preset so config resolves through the registered provider.

> **Tracking gap:** releases `0.3.2` through `0.5.17` were shipped
> without a CHANGELOG entry. For those versions, see the GitHub release
> notes at https://github.com/iowarp/clio-agent/releases. This file is
> owned by the release skill going forward (see
> `.claude/skills/release-clio/SKILL.md`).

## [0.3.1] — 2026-04-27

The "every advertised capability actually works" release. Every flag
in `/v1/capabilities` that's `true` has been verified end-to-end with
either an integration test, a curl trace, or a screenshot — see
`docs/archive/CAPABILITIES_MATRIX.md` for the full matrix. **No silent
downgrades anywhere; if a flag is true, it works.**

### Added
- **Third-party MCP install + use endpoints** (#13).
  - `POST /v1/mcp/servers` (stdio: npx/uvx/raw command, OR http URL).
  - `POST /v1/mcp/servers/{id}/call` (invoke a tool on the installed server).
  - `DELETE /v1/mcp/servers/{id}` (uninstall).
  - `GET /v1/mcp/servers` returns BOTH bundled (fs/hdf5/parquet) AND
    installed third-party servers in one list.
  - Verified end-to-end against `@modelcontextprotocol/server-everything`:
    13 tools enumerated, `echo` + `get-sum` round-tripped via stdio.
- `docs/archive/CAPABILITIES_MATRIX.md` — one row per advertised capability with
  the proof for each (curl evidence / screenshot / integration test).
- New screenshots: `clio_mcp_servers.png` (bundled + third-party), 
  `clio_diff.png` (apply/reject path).

### Fixed
- **Generic tool observer (#2 closed strict).** `_call_tool_function`
  fires the global tool_observer for EVERY tool path — bundled
  in-process, ReAct via MCPToolBridge, AND third-party MCPs. SSE
  events `tool.call.started`/`completed` now arrive before
  `message.completed` for every tool call. `tools_called` metadata
  populated automatically.
- **Context files actually influence answers (#5 closed strict).**
  Removed silent workspace-root filter on attached files (user
  explicitly attached → trust them; write gates still apply via
  `_apply_edit_to_disk`). Binary files (parquet/hdf5) now inlined as
  schema summaries via the bundled tool inspectors instead of useless
  raw bytes.
- **Streaming deltas verified arriving in lifecycle order (#6 closed strict).**
  ClioAgent.acall added so streamify uses `is_async_program=True`
  instead of asyncify-in-executor (which was stripping the send_stream
  ContextVar). Single StreamListener bound to `answer` for clean chat
  output. Live per-token timing depends on the upstream provider —
  some OpenAI-compatible gateways buffer, OpenRouter passes through.
- **Permission audit trail (#7 closed strict).** `_apply_edit_to_disk`
  records an auto-approved permission row (action=allow,
  reason=`user_clicked_apply`) for every diff/apply. `/v1/permissions`
  has a complete audit trail of every destructive operation.
- **Plan mode + edit_modes thread into agent.** `ClioAgent.forward`
  gains `session_mode` + `session_edit_mode` kwargs; `_direct_edit_answer`
  shapes the file_diff Part by mode (diff: unified_diff,
  whole: new_content only, patch: both).
- **Explicit-edit short-circuit.** `_looks_like_explicit_edit` detects
  "propose an edit to /path/file.ext" and bypasses the router so the
  edit handler always fires regardless of which expert the file's
  extension would otherwise pick.
- **fs_server validate signature.** `validate_non_empty_string` was
  being called positionally where it declared `field` as keyword-only.
- **Edit-intent honored across providers.** `_direct_chat_completion`
  timeout 60s → 180s for slower providers.
- **Test infra reliability.** `tests/test_integration_contract/conftest.py`
  httpx client timeout 30s → 90s to absorb proxy tail latency.

### Performance
- Full integration_contract suite is 16/16 strict in ~95s (was ~25min before
  the streaming + adapter fixes earlier in this release cycle).

### Removed
- All `@pytest.mark.xfail` decorators in
  `tests/test_integration_contract/test_real_capabilities.py`. Suite is
  now strict-only.

## [0.3.0] — 2026-04-25

### Added
- GACT contract v0.2 implementation (28/30 capabilities supported;
  only LSP + voice intentionally out of scope).
- Workspaces — group sessions by project root (#12).
- Backend-provided slash commands (#14) and provider listing (#15).
- Session export to JSON (#16) + per-session task tracking (#18).
- Dynamic agent registry — POST/PUT/DELETE on `/v1/agents` (#19).
- User-defined hook subsystem (`pre_tool`, `post_tool`,
  `pre_message`, `post_message`, `on_error`) loaded from
  `~/.config/clio-agent/hooks/<event>.py` (#20).
- Scheduled session turns via cron expressions (#21).
- Session sharing with TTL tokens (#22).
- Skills extraction from past sessions (#23).
- DSPy reasoning trace surfaced as `thinking` Parts (#17).
- LM provider preset for direct OpenAI / ChatGPT (`gpt-4o-mini`
  default) — most-asked-for setup in lab usage.
- `/doctor` Capabilities scorecard tab on the TUI side, sourced
  from `/v1/capabilities`.
- TUI `lm_config` modal exposes Temperature + Max tokens fields
  alongside provider/model/key.

### Changed
- DSPy LM cache is now disabled by default (`cache=False`). Real
  serving wants accurate token accounting; identical-prompt cache
  hits were short-circuiting `dspy.settings.usage_tracker` and
  reporting zero. Trade-off: identical prompts cost real money each
  time. Filed as a setup note in `docs/SETUP.md`.
- `dspy.configure(...)` async-task-ownership guard side-stepped on
  PUT `/v1/providers/lm` so the LM can be swapped mid-session
  (haiku → sonnet → openrouter) without a server restart. Verified
  with cost-meter delta confirming the swap took effect at the LM
  call layer.
- ChatAdapter (with JSONAdapter fallback for cloud providers) wired
  at boot + on PUT `/v1/providers/lm`. Without it, Claude often
  returns plain text and DSPy's default JSONAdapter chokes with
  `LM Response cannot be serialized to a JSON object`.
- Streaming now uses `dspy.streaming.StreamListener` filtered to the
  `answer` field. Previously the user-visible text Part included
  ChatAdapter delimiter markers (`[[ ## answer ## ]]`,
  `[[ ## reasoning ## ]]`) and the router's chain-of-thought trace
  bleeding through.
- Token + cost accounting now snapshots `lm.history` across every
  known LM (main + `_router_lm`) and diffs the slice per turn.
  Required because DSPy contextvars don't propagate to asyncio
  executor threads, so the per-turn `UsageTracker` was unreliable
  from the request handler.
- `message.part.completed` event payload now ships `final_text` so
  the TUI can replace the streamed buffer (which still carries
  upstream markers from the underlying litellm chunks) with the
  parsed clean answer once the part is done growing.

### Fixed
- Router LM occasionally returned malformed Literal values
  (`"None"` as a string, empty strings) which crashed the dispatch
  with "I encountered an issue with the None expert". Coerced to
  one of the known buckets (data/analysis/visualization/none/chat),
  defaulting to chat.
- Doubled provider prefix (`openai/openai/claude-haiku-4-5`) when
  the API was sent a model id that already included the prefix.
  Strip + reapply once.
- 5 of 16 integration tests in `tests/test_integration_contract/` were
  flaking on proxy tail latency. Bumped LM-driven turn timeouts
  from 120s to 300s. Suite is now 11 passed + 5 honest xfails (each
  xfail links the GitHub issue tracking the gap).

### Performance
- Integration suite runtime dropped from ~25 minutes to ~6 minutes
  end-to-end after the streaming + adapter fixes — likely because
  StreamListener avoids buffering router noise + ChatAdapter
  prevents JSON-parse retries.

### Removed
- Old `selected = (None or "chat")` fragility that produced "the
  None expert encountered an issue" answers — see Fixed.

## [0.2.0] — 2026-04-22

Initial v0.2 contract scaffolding:
- `src/clio_agent/gact/` Python module wrapping `ClioAgent` as a
  GACT v0.2 server. FastAPI + SSE.
- `clio-agent-gact` console script (`uv run clio-agent-gact --port
  17800`).
- v0.2 capabilities flipped on as features landed: `sessions`,
  `agent_routing`, `memory`, `structured_errors`,
  `integration_health`, `tool_telemetry`, etc.

(Full details in the gact-tui integration plan items #1–#23.)
