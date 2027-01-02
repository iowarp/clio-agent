# Plan: plugins as classes, behaviors, views and the documents helper, built on one branch

## Context

Four plans are to be implemented together: `plugin-files-plan.md` (a plugin is one Python
class, read without running, used in the next message), `plugin-hooks-plan.md` (hooks at
every step of the loop, powers, a worker process, `PluginHost`, the plugin card),
`plugin-views-plan.md` (tabs and file viewers as sandboxed pages; the Science log, 3D and
HDF5 views become plugins) and `plugins-documents.md` (the private LibreOffice is replaced
by a Node.js documents helper). The four plans are beside this file, and `maps/` holds
the study of each against the code.

The owner's decisions that bind this plan:

- Everything is built at once on one branch of `develop` and merged when it is done. No
  phased releases. The order below is dependency order inside that one branch.
- The rework (`plans/rework/`) is for 1.0-rc1 and is not built now: build on the code as it
  is, at the module paths the plans give for `develop`.
- The Agent Plugins package stays the shared form; the class generates it.
- Reads: by default a plugin's worker cannot read the vault, CLIO's own folders or the
  person's keys; managed policy can make it strict.
- LibreOffice is deleted, not parked; the commit that removes it is named in the changelog.
- What a loaded plugin needs is prepared in the background; a tool that needs it waits.
- A person can build something like the Science log. The boundary is what a plugin
  declares: its own records in clio-core (`host.records`) and read access to the
  conversation's calls, tasks, artifacts and context through listed capabilities. No
  plugin, pinned or not, has an API others lack. So the Science log moves onto
  `PluginHost` entirely, and whatever it needs that the capabilities lack is added for
  everyone.
- The branch merges to `develop` when it works: every acceptance case that can run here
  passes, the documents comparison included. There is no fallback path and none is planned.
- What cannot run on Linux is handed over as prompts for the other systems, as with
  today's Windows brief.
- Fixed words are names, never strings; nothing is ignored silently; no dead code kept.
- Security never silently wins over a feature the person asked for. Where a protection
  cannot be given (an engine that cannot fully contain a page, a machine with no fence
  for a worker), CLIO says so and asks; the person's trust decides, and a "no" is the
  person's choice. A view or a plugin is never refused only because the engine or the
  fence is weaker.
- What a person must know to trust a plugin is said at the moment of trust and nowhere
  else: on the plugin's card in the app, and on the permission question when the agent
  asks to load one. That is where "Have CLIO review it" lives (the agent reads the
  plugin's files and reports what they do) and where the card says what a page could do
  on this engine. Once the person trusted it, a tab appears live with no further warning:
  a person asks CLIO for a new tab, accepts once, and it is there.
- A page or a plugin's code that tries a host its plugin did not declare is blocked, and
  the person is asked at once whether to add that host to the approved sites. Approved
  hosts are stored with the person's trust of the plugin and shown on the card apart
  from the declared ones.
- Blocked means elevated to the person, not refused: where a limit stops something a
  plugin or the agent tried (another host, another method, a file of CLIO's own), the
  person is asked and their answer decides.
- When nobody is there (the approval mode that accepts everything, or a script's run),
  trust follows one run setting, as permissions do: by default everything is accepted and
  recorded on the run, and a script or the person can set it to refuse or to ask. Two
  things stay closed whatever it says: the vault and CLIO's own server.
- The comparison of documents with Microsoft Office's own PDFs runs when the documents
  helper changes, not on every release; faults of the library are reported to it, and a
  patch corrects each one only until CLIO moves to a release that does.

Four read-only studies mapped the plans onto the code (clio-agent `0a28603f2`, gact-tui
`122003bc5`, marketplace `61d88f5`). What they found changes the plans in places, listed
under "Corrections".

## Before the branch is cut

1. Bring `develop` to green with the two finished fixes. Both are merged on `sdk-work`
   (`98de26b6a`, pushed): downloads start with the server, outlive it in their own
   low-priority process, and shutdown does not wait; the SSH stop no longer kills
   clio-core's flush helper; CLIO's A2A client no longer drops an answer that replaces
   text already shown (the Windows failure). Static checks and the contract suite pass
   (1,346 passed) and the journeys are running. When they finish: push `develop`, wait for
   CI on all systems, and send the updated Windows brief.
2. Record the baseline that acceptance needs **before** any loader or plugin changes
   (package F2): for every plugin of the marketplace and every built-in, the canonical
   record (ordered tools with schemas, hooks, prompt, subagents, flows, peers) and a golden
   model request of a conversation with no hooks. Commit both.
3. Cut `plugin-platform` from `develop` in clio-agent, gact-tui and the marketplace. I merge
   `develop` into it as `develop` moves; nothing is rebased or forced.

## Contracts, written first by one owner each (no behaviour)

Parallel work starts only when these exist as code and fixtures both sides decode.

| Contract | Where |
| --- | --- |
| `PluginDeclaration` (parts with kind, name, powers, title, file:line; hosts, capabilities, requirements, runtimes, secrets, peers) and `Finding` (code, message, file, line, fix) | `src/clio_agent/plugins/declaration.py`, `findings.py`; `Diagnostic` gains defaulted fields |
| Definition-module contract for `Agent` and `Plugin` (`ATTRIBUTES`, `APPLIES_TO`, `check`, `content`, `describe`, `read(node)`) | `src/clio/definition/__init__.py` |
| Points, payloads, actions, `HookSpec` fields (`title, may, timeout, purposes, shows, fail_closed`), `ModelView` | `src/clio/hooks/` (author side), `src/clio_agent/hooks/_points.py` |
| `GateDecision` (verdict, final arguments, answer, records; still equal to `"allow"`/`"deny"`) | `src/clio_agent/gact/gate_decision.py` |
| `PluginHost` protocols and value types; settle the name clash with `clio.Question` and `client.results.Artifact` | `src/clio/host.py` |
| Worker messages (JSON lines: id, call, cancel, host_call, result) | `src/clio_agent/hooks/_worker.py` |
| `ReadProfile(denied, roots, strict)` for `wrap_confined` | `src/clio_agent/runtime/read_rules.py` |
| Card record as typed lines (the app translates; no English on the wire) | `src/clio_agent/plugins/card.py`, `packages/core/src/v3` |
| Manifest keys under `ai.iowarp.clio`: `tabs`, `viewers`, `network`, `data`, `runtimes`, `requirements`, `capabilities`, `roles`, `settings`; rule for unknown keys and `min_clio_version` | `src/clio_agent/plugins/manifest.py` (one owner for all three plans) |
| Page protocol (requests of the views plan plus `clio/export`, `clio/contents`, `clio/link`, A2UI data and actions) and the opening | `packages/core/src/v3/view-protocol.ts`, `src/clio_agent/gact/views/contract.py`, shared golden JSON |
| `@view_data` contract and what a followed function depends on | `src/clio/` (author), `src/clio_agent/gact/views/data.py` |
| Viewer selection rule, stored on the server | `web/src/.../viewer-registry.ts`, `gact/views/catalog.py` |

## Work packages

Each package has one owner agent, a list of files it owns, and a brief with the contracts
it uses. Sizes: S under 500 changed lines, M to 1,500, L to 4,000, XL more.

### Gate and behaviors (hooks plan)

| ID | Goal | Main files | Size |
| --- | --- | --- | --- |
| H0 | The gate: `ask` asks; reads and native tools reach hooks; every check judges the final arguments; verdict-only callers refuse a change; an approved defer re-enters the checks | `gact/permission_gate.py`, `runtime/tool_permission_layers.py`, `tools/execution.py`, `tools/tool_hooks.py`, the verdict-only callers | M |
| H0b | `hooks.json` and Claude Code hook commands run in the fence with a scrubbed environment | `gact/hooks/adapters.py`, `claude_code_hooks.py` | S |
| H1 | Contract types | `src/clio/hooks/`, `host.py`, `command.py`, `testing.py`, `src/clio_agent/hooks/_points,_events,_actions,_view` | M |
| H2 | Chain (shape, then judge), dispatcher, transports, On/Watch/Off, records; `gact/hooks/` deleted | `src/clio_agent/hooks/` | L |
| H3 | Gate on the chain: one question per call, ledger with original and final arguments, `tool_result` everywhere, `replaces=` | as H0 | M |
| H4 | Model boundary: typed view, routes, `shows=`; `HookedLM` deleted | `lm/model_points.py`, `clio_react_stream_call.py`, the five `HookedLM` users | L |
| H5a/b | Turn and session points (`turn_start`, `step_end`, `prompt_submit` at admission, compaction, subagents, fork, `turn_settled`), delivered through `prompt_basis.py` | `agents/clio_react.py`, `turn_finalize.py`, `message_submission.py`, `compaction.py`, `routes/session_fork.py` | L |
| H6 | Read rule on every fence: protected folders, Landlock allow list, strict profile | `runtime/read_rules.py`, `sandbox*.py`, `landlock_exec.py` | M |
| H7 | Worker process, built like the `run_code` kernels | `hooks/_worker.py`, `worker_main.py` (reuse `code_mode/kernels.py`, `restrict_child_hosts`) | L |
| H8 | `PluginHost`, one module per capability, with `FakeHost` passing the same suite | `src/clio_agent/plugin_host/`, `clio/testing` | L |
| H9 | Commands that run a function | `plugins/commands.py`, `runtime/command_*` | S |
| H10 | Card record, `/v1/hooks`, `--hooks`, settings | `plugins/card.py`, `routes/system.py` | M |
| H11 | App: the card, questions, "what happened" sentences, Plugin activity, On/Watch/Off, the words rule as a CI script | `plugin-review-dialog.tsx` and the five other card sites, `permission-response.tsx` | L |
| H12 | Docs from the point table, builder references, nine pi ports | `docs/HOOKS.md`, `examples/pi-ports/` | L |

### Writing, loading and sharing (files plan)

| ID | Goal | Main files | Size |
| --- | --- | --- | --- |
| F1 | SDK split: the authoring layer of `clio` imports only the standard library and pydantic; `clio/__init__` becomes lazy; `names`, `Secret`, base errors move into `clio/`; `clio.Flow` without the engine | every `src/clio/*.py`, `client/{names,secret,errors}.py` | L |
| F3 | `Plugin` class and its attributes, including `runtimes`, `Skill.text`, `Reminder`, `Role`, `Setting` | `clio/plugin.py`, `clio/definition/*` | M |
| F4 | `PluginSource` and `PluginClassReader`; the three partial `ast` readers folded into one | `plugins/source.py`, `class_reader.py`, `scripts/generate_marketplace_module.py` | L |
| F5 | Loader on the reader; nothing imports an unaccepted file (`plugin check` does today) | `plugins/loader.py`, `check.py` | L |
| F6 | Packager; generated manifests validated against the pinned Agent Plugins schemas, copied into clio-agent with a CI match | `plugins/packager.py` | M |
| F7 | Environments for `requirements` (wheels only, locked, with hashes) | `plugins/environments.py` (reuse `runtime/document_wheels.py`, `install_lock.py`) | M |
| F8 | `runtimes` attribute replaces `PLUGIN_RUNTIMES`; card size | `runtime/managed_runtimes.py`, `gact/agent_runtimes.py` | S |
| F9 | Secrets from the vault per plugin; a server no longer inherits CLIO's environment | `tools/mcp_config.py`, `mcp_environment.py`, `plugins/plugin_secrets.py` | M |
| F10 | First-party plugins move to the class as packages with `ai.iowarp.clio/source/plugin.py` (27 marketplace plugins with Python parts, 7 built-ins) | marketplace repository, `plugins/builtin/` | M |
| F11 | My plugins and project plugins: the two places, watching, snapshots, the move from `private-local` | `plugins/personal.py`, `store.py`, `service.py` | L |
| F12 | Next message, the card in the conversation, the difference, Accept future edits too, Undo | `gact/authored_trust.py`, `plugin_authoring.py`, `agents/resolution.py` | L |
| F13 | A `Plugin` class on a script's agent; `ScriptPlugin` replaced by the packager; script peers carried over | `clio/script_plugin.py`, `plugins/script_*`, `external_agents/script_peers.py` | M |
| F14 | Fences deny writes to the plugin places and trust records | `runtime/sandbox_roots.py`, the gate's targets | M |
| F15 | `plugin new`, `check`, `export`; builder and `make_plugin` write the new form | `plugins/cli.py`, `gact/plugin_authoring.py` | M |
| F16 | App: My plugins, the card's new lines, mistakes with their line | the `private-local-*` and `extension-library*` files, `packages/core/.../plugin-*` | L |
| F17 | Docs: `build-a-plugin` starts with one file | `site/.../sdk/`, guide export | M |
| F18 | npm packages (`npm_requirements`): locked with the registry's SHA-512, fetched and unpacked without Node.js, served to the plugin's pages with an import map, found by its Node.js programs, on the card, in the exported package and in the desktop bundle | `clio/_npm.py`, `plugins/npm_*.py`, `plugins/installations.py`, `gact/views/page_packages.py`, `install/build_plugin_npm.py`; gact-tui: the card, `use-view-opening.ts`, `saved-page.ts` | L |

### Views (views plan)

| ID | Goal | Main files | Size |
| --- | --- | --- | --- |
| V1 | Baseline journeys for the Science log, 3D and HDF5 views as they are today (almost none exist) | `web/e2e/journey-{science-log,cad,hdf5}.spec.ts` | M |
| V2 | Openings and the two read-only routes with their content policy | `gact/views/{openings,routes,policy,frame_document}.py`, `auth.py`, `origin_guard.py` | M |
| V3 | Containment proof per engine, automated: a hostile page and two listeners | `web/e2e/view-containment.spec.ts`, `desktop/tests/` | M |
| V4 | Declarations: page tabs, viewers, listing | `plugins/manifest.py`, `plugin_tabs.py`, `gact/views/catalog.py` | M |
| V5 | App host: frame, bridge, one handler per request | `web/src/components/clio/plugin-view/` | L |
| V6 | Tabs and Open with in both viewer chains | `workspace-file-view.tsx`, `resource-viewers.tsx`, `viewer-registry.ts` | L |
| V7 | Data functions: read-only, follow, cancel, bytes | `gact/views/data.py` | L |
| V8a-d | `clio-view-kit`: client and theme without React, React parts, mesh, the A2UI renderer behind an `A2uiHost` interface | `packages/view-kit/` | M, L, M, XL |
| V9 | Save: proposals, versions, the person as author, conflict | `gact/views/save.py`, `artifacts/change_tracking.py` | L |
| V10 | HDF5 as a plugin view (first to move: already a page) | marketplace `hdf5`, deletes `hdf5-viewer-frame.tsx`, `viewer_origin.rs`, `workspace_h5grove.py` | M |
| V11a/b | 3D as a plugin view; `cad_build`, dimensions, parts | marketplace `cad`, the 23 `cad-*` files | L, L |
| V12a/b | Science log as a plugin view; out of the app (25 referring files) | marketplace `science-log`, `science-*`, `study-*` | XL, L |
| V13 | Offline export carries a page with its last data | `session_export*.py`, `session-export/archive-*` | L |
| V14 | Making one by asking | builder references | M |

### Documents (documents plan)

Editing these documents in CLIO, by a person and the agent together, is part of this
branch: its packages E0 to E10 are in [document-editor-plan.md](document-editor-plan.md).
Only the cloud sync server is later.

The helper, fonts, recalculation, the deletion and the install changes need nothing of the
rework. Comment resolvers, `composer` and moving `DocumentStore` do, and stay as today's
code (`gact/documents/anchor_*`, `office_map.py`, `comment_*`).

| ID | Goal | Main files | Size |
| --- | --- | --- | --- |
| D0 | Names and contracts; the installer download functions other code borrows move out of `document_stack/office.py` | `runtime/installer_downloads.py`, the helper's request and result types | S |
| D1 | The documents helper: one Node.js process per conversion on `ooxml-core`, pinned exactly, built once into a single bundle (the package is 267 MB unpacked; the bundle about 12 MB); the nine faults fixed in its TypeScript source as numbered patches, each with a test that fails without it; CI fails when a patch no longer applies | `tools/document-helper/` | L |
| D2 | Fonts: a pinned pack (Carlito, Caladea, Liberation, which today come only inside LibreOffice), an index of installed fonts, characters with no font reported to the view | `runtime/document_fonts.py` | M |
| D3 | Comparison corpus and its checks (pages, text per page, pictures, black areas, recalculated values) | `tests/fixtures/documents/`, a pinned release file for the large ones | M |
| D4 | The server uses the helper behind today's `render_pdf` and `cli.py`; LibreOffice deleted in the same change, with nothing of it left; Markdown and HTML become PDF through the browser CLIO already manages (today they use LibreOffice whenever `pandoc` is not on the computer, a path the documents plan does not mention and the deletion would break); the helper gets no network (`restrict_child_hosts`, since `net_policy` is only recorded) and a narrow read profile | `gact/documents/renditions.py`, `runtime/document_stack/*`, `document_runtime.py`, `document_install.py`, `sandbox.py` | L |
| D5 | Installers, bundles, uninstallers, the update path (the old private copy is removed), CI | `install/**`, `scripts/release_install_plan.py`, the bundle workflows | L |
| D6 | App: installer and runtime-pack code and texts that name it | `installer_runtime_stop.rs`, `runtime_pack.rs`, `use-office-preparation.ts` | S |
| D7 | The nine document plugins in the class form, with `runtimes` | marketplace `document-runtime`, `pdf`, `docx`, `pptx`, `xlsx`, `opendocument`, `latex`, `document-production`, `documents` | M |
| D8 | The CI search with its allowlist, docs, the changelog naming the deleting commit | CI script, `docs/document-runtime.md` | S |

CLIO owns the helper as `Runtime.documents` (the server needs it with no plugin loaded, for
previews), and nothing of a plugin runs to install it. D1, D2, D4 and D5 merge into the
branch together.

### The Science log on the public API (part of V12)

There is no separate store of studies: an entry is a `science.entry` event in the event log
of the conversation that wrote it (`gact/science_log/store.py`, through `TaskHistory`), and
a study is derived from its root Question. `host.records` is built on that same mechanism,
so the Science log's entries become the plugin's records and its 7,800 lines (`entries`,
`store`, `lineage`, `checks`, `measurements`, `report`, `finish_state`, the tools and the
stop hook) become the plugin's own code in the marketplace, written against `PluginHost`
only. Entries in conversations people already have are read through one mapping in the
records layer (the old event name read as the plugin's record kind); nothing is rewritten
on disk.

## Order

One branch, dependency order, at most five agents at a time (the machine has four cores;
more made tests time out earlier today).

1. Contracts; F1 (SDK split); H0, H0b; H6; V1; a V2/V3 spike on Chromium and WebKitGTK,
   because a failed containment changes the frame for everyone; D0, D1, D3.
2. H1, H2; F3, F4, F6, F7, F8, F9; V2, V4, V8a.
3. H3, H4, H5, H8, H10; F5, F11, F13, F14; V5, V7, V8b, V8c; D2.
4. H7, H9; F12, F15; V6, V9, V10, V8d; D4, D5.
5. F10 (first-party migration), V11, V12, V13, V14, H11, F16, H12, F17.

## How it is run

- Opus agents, one package each, in a worktree on a local branch; briefs name the owned
  files and the contracts; shared files (`manifest.py`, the card component, the message
  catalogs, `workbench-shared.ts`) have one named owner.
- I merge each package, run what CI runs with CI's flags (the validation script now does),
  and keep the branch green. No live model in an agent; I run the live cases.
- A finding outside a package's files is dispatched, not listed.

## Corrections to the plans, from the studies

- Reads are already denied for the vault under the Codex fence (`read_rules.py`); H6
  extends that, it is not new.
- Live today and not in the findings table: verdict-only gate callers run the real call
  when a hook answered for it; an approved defer skips the folder and rule steps; hook
  commands run unfenced with the server's environment; `plugin check` imports an
  unaccepted folder.
- First-party plugins cannot be a top-level `plugin.py`: other hosts read the repository,
  so `plugin.json`, `skills/` and `mcp.json` stay where they are and the class lives in
  `ai.iowarp.clio/source/`.
- `cad_build` needs CadQuery, which cannot be imported into the server: a pinned plugin
  with `requirements` runs that tool in a worker.
- The 20 GB HDF5 case fails today on a 1 GiB whole-file cap even for a range read.
- HDF5's page is on React 18 and the app on 19: the kit needs a client without React.
- The offline archive allows only hashed inline scripts: a page in it needs a proof early.
- The request table lacks what today's views do (Export to, Copy, A2UI data and actions).

## What a person supplies, and what goes to the other systems

- From you: PDFs exported once from Microsoft Office on Windows for the corpus (with the
  Office version and fonts noted), workbooks last saved by Excel, real `.doc`, `.xls` and
  `.ppt` files, one file per listed fault, and the decks, report and workbooks of the
  2026-12-25 comparison, all free to commit. Without them D3 can check structure but not
  fidelity against Office.
- Prompts I write for your agents on the other systems: the macOS and Windows fences and
  read rule, the worker's process tree on Windows, WebView2 and WKWebView containment, a
  phone and a second computer's browser, a remote agent with a 20 GB file, the installers
  and the update path without LibreOffice, and the pi ports side by side with pi on a
  desktop build.

## Verification

- Per package: contract tests at the boundary it changes and journeys with the scripted
  model, run with CI's flags; the app's four gates; live visual checks at 1440 and 390.
- Mechanical: acceptance 12 of the files plan against the committed baseline; a no-hooks
  conversation sends byte-identical requests; generated manifests validate against the
  standard's schemas; the search for LibreOffice finds nothing.
- Live, by me, with a real model: the security cases of the hooks plan on Linux; the
  example plugin from a script, as a personal file and as an exported package; a viewer
  made by asking; the nine pi ports' behaviour on Linux.
- Containment on Chromium and WebKitGTK here; the other engines by brief.
- CI green on all three repositories before the branch is merged to `develop`.

## Critical files

`src/clio/__init__.py`, `src/clio/definition/__init__.py`,
`src/clio_agent/plugins/{loader,store,manifest}.py`,
`src/clio_agent/gact/permission_gate.py`, `runtime/tool_permission_layers.py`,
`gact/hooks/dispatcher.py`, `lm/hooked_lm.py`, `runtime/read_rules.py`,
`gact/plugin_tabs.py`, `gact/origin_guard.py`,
`web/src/components/clio/workspace-file-view.tsx`, `hdf5-viewer-frame.tsx`,
`runtime/document_stack/`.
