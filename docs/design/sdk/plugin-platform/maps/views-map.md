# Views plan: implementation map
Read at clio-agent 0a28603f2, gact-tui 122003bc5 and marketplace 61d88f5. Nothing was run or changed. Path short forms: `gact/` = /home/user/clio-agent/src/clio_agent/gact/, `clio/` = /home/user/gact-tui/web/src/components/clio/, `core/` = /home/user/gact-tui/packages/core/src/v3/, `mkt/` = /home/user/clio-agent-marketplace/. Statements marked (engine) are my knowledge of browsers, not tested here.

**Five findings that change the plan**
- **Acceptance 1 has almost no tests to be equal to.** `web/e2e/` has no spec that opens a Science log, STEP or STL. HDF5 has one, `hdf5-viewer-desktop-origin.spec.ts` (Chromium, recorded data, stand-in host). Baseline journeys must be written first.
- **The request table lacks things the current views do**: exports, Copy contents and facts, data reads for A2UI components, A2UI actions, and region comments (see 4b).
- **HDF5 cannot use the React kit.** h5web is on React 18.3.1 (`packages/hdf5-viewer/package.json:19`), the app on 19.3.1. The kit needs a client and theme without React.
- **An opaque frame can still call out from a loopback server.** `origin_guard.py` admits token-less GETs on loopback, so the content policy is the only barrier between a page and the API.
- **The offline archive cannot hold a page today.** Its policy is `default-src 'none'` with hashed scripts only (`gact/session_export_viewer.py:45-50`).

**`plans/rework/`**: `plans/` is absent from clio-agent. The views plan depends on it once ("the server side goes in its `surfaces` module"). The other two defer to it as well: `sdk.md` `annotations`, the `hooks` module, `00-architecture.md`. Plan a new package `gact/views/`, which could be renamed later.

## 1. What exists

| Item | Today (lines) | Missing or corrected |
|---|---|---|
| Tabs, navigation | `gact/plugin_tabs.py` (1216), `plugin_pages.py` (420), `plugin_page_fleet.py` (446), `routes/plugin_tabs.py` (66), `routes/plugin_pages.py` (72). App: `clio/plugin-tab-view.tsx` (182), `plugin-page-view.tsx` (491), `web/src/lib/a2ui/plugin-tab-store.ts` (646), `core/plugin-tab-contract.ts` (280) | Every row assumes an MCP server: `_mounted_tabs` (`plugin_tabs.py:213-245`) walks mounted servers. A `page` tab has none, so it needs its own source of rows. No `tabs` in the marketplace; `navigation` only in `clio-relay/plugin.json:34` |
| Manifest | `src/clio_agent/plugins/manifest.py`: keys `:39-61`, `_TAB_FIELDS :65`, checks `:239-280`, normalising `:396`; `host_semantics.py:72` keeps only tabs of one server | `viewers`, `network`, `data`, `page` absent. `resource` must start `a2ui://`. `clio-schemas` has no plugin schema at all |
| `Tab`, `Viewer` | Not in `src/clio/`; `clio/definition/` has 7 modules, none for views | New `clio/definition/views.py` (owned by the files plan) |
| MCP App frame | `gact/mcp_app_sandbox.py` (288), `mcp_app_sandbox_origin.py`, `mcp_app_routes.py:166`; `clio/mcp-app-surface.tsx` (746, iframe `:621`), `mcp-app-bridge.ts` (275) | Reference correct. It is a separate-origin frame with `allow-same-origin`, inline and eval; a pattern to copy, not code to reuse. Leave unchanged |
| Asset serving | `gact/plugin_assets.py`: only `assets/`, only plugins of the session's agent, normal auth | Page route is new |
| Viewer choice | `clio/workspace-file-view.tsx` holds the workspace-file chain (`cad`, `hdf5`, `office`...), and `clio/resource-viewers.tsx` (478) the artifact chain | Correction: the plan names `resource-viewers.tsx` only. Both chains need the registry. HDF5 is not offered for artifacts today. No Open with chooser for viewers |
| Shell | `clio/file-viewer-shell.tsx` (500), `file-viewer-actions.tsx` (214), `file-viewer-action-context.ts` (52), `file-viewer-facts.ts` (62), `viewer-toolbar.tsx`, `primitives/frame-modes.ts` | All registries exist and are the right place for `clio/controls` |
| Look, state, comments | `gact/file_views.py` (287), `file_view_routes.py` (125), `documents/file_view_comments.py` (190); `clio/client-file-view.tsx` (177), `file-view-look.ts`, `file-view-snapshot.ts` | Needs a conversation. Snapshot clones the DOM, impossible across origins: use `clio/look`. State has no owner field: add the plugin. Limits are 64 lines of 600 characters |
| Byte reads | `routes/workspaces.py:719` via `FileResponse` (Range), `workspace-file-repository.ts:71` | The whole file must be under the 1 GiB cap even for a range (`workspace_file_read.py:40`, `tools/file_policy.py:27`), so a 20 GB range read is refused with 413. Use `whole_file=False` |
| HDF5 | `routes/workspace_h5grove.py` (117), `gact/hdf5_view.py` (367), `packages/hdf5-viewer/src` (protocol 234, main 241, modes 268, memory 184, bridge 137, tests), `clio/hdf5-viewer-frame.tsx` (461), `hdf5-viewer-location.ts`, `web/vite-plugin-hdf5-viewer.ts`, `desktop/src-tauri/src/viewer_origin.rs`, `use-hdf5-viewer-supported.ts`, `x_clio_hdf5_viewer` (`parts.py:103`, `lazy_routes.py:483`, `routes/system.py:628`) | `hdf5_view.object_summary` also serves `@file.h5::/path` references (`context_reference_hdf5.py`) and must stay in core. Classic NetCDF check is in `workspace-file-view.tsx` |
| 3D | `cad-*.ts(x)`: 23 files, 3,460 lines (plan's 3,500 is right). `mesh-viewport-*`: 9 files, 1,972. Also shared: `orbit-camera-controls.ts`, `a2ui-mesh-view-state.ts`, `surface-export.ts` | `a2ui-mesh-viewport.tsx` (842) and `a2ui-steps.tsx` import mesh code. `occt-import-js.wasm` is 7.6 MB |
| Science log, app | `science-*` and `study-*`: 20 files, 8,652 lines, plus `use-science-log.ts` (232), `streaming/science-log-updates.ts` (89), `lib/study-report.ts` (86), `core/science-log.ts` (253) | Larger than the plan suggests. About 25 other app files refer to it, among them workbench strip, storage, open requests, `markdown-content-link.tsx`, `offline-review.tsx`, `session-export/archive-*` |
| Science log, server | `gact/science_log/` (7,822), `routes/science_log.py` (267), `routes/study_sources.py` (106) | Store, tools and stop hook stay native. `science_log_view` becomes the data function. Report generation is a route, not an agent tool (tools are `log_entry, link, set_status, query_log, list_studies, export_measurements`): a report tool is new |
| Data functions, worker | None. Nearest: `code_mode/kernels.py` (549, has `read_only`) | From the hooks plan |
| Editing | Undo only (`file_change_revert.py`); version minting `artifacts/minting.py:163,692`; change notes `artifacts/change_tracking.py` | No route saves person-edited bytes, no save of several files as one version, no conflict check. `made_by` knows `agent` and `unknown`: add `person` |
| Tool call from a view | `mcp_app_tools.py` (781), `view_call_ledger.py`, `view_call_transcript.py`, `view_call_cancel.py` | Bound to an MCP App record; ledger and cancel are reusable |

## 2. The sandbox
**Today.** Outer document at `s<digest>.mcp-apps.localhost`, inner frame same-origin with it, HTML sent by message and written with `document.write`. Its `frame-src` allows `'self' data: blob:`. Authentication is waived by host name (`auth.py:265,280`; `origin_guard.py:141`).

**What the new frame needs**
1. `POST .../views/openings` makes an unguessable opening: plugin, version digest, view, workspace, session, file and companions. It ends on close, plugin off or a lease running out.
2. `GET /v1/views/{opening}/frame` (outer) and `GET /v1/views/{opening}/page/{path}` (assets and kit). A frame cannot send a bearer header, so both path patterns need exemption in `auth.py` and `origin_guard.py`, for GET only. Everything else goes by message through the app's own transport.
3. Asset replies need `Access-Control-Allow-Origin: *`, because module scripts and wasm loaded from an opaque origin are CORS requests (engine). They must never redirect: a policy's path is ignored after a redirect (engine). Send `Referrer-Policy: no-referrer`, `nosniff`, `X-DNS-Prefetch-Control: off`.
4. Page policy: `default-src 'none'`; scripts, styles, fonts and images from the opening's address; `'wasm-unsafe-eval'`; `worker-src blob:`; `frame-src 'none'`; `form-action 'none'`; `base-uri 'none'`; `connect-src` the opening's address plus declared hosts; `webrtc 'block'`. h5web also needs `'unsafe-eval'` (`viewer_origin.rs` VIEWER_CSP): either allow it for every page (it adds no reach in an opaque origin) or add a declared key. Refuse loopback hosts as `_safe_sources` does. Name the full address rather than relying on `'self'` in an opaque document.
5. The outer document must itself be opaque (`sandbox allow-scripts`), because it is served from the API's address. It holds only a relay; its `frame-src` is the page address. Messages are checked by `event.source` and the opening, because the origin is `"null"`.
6. The desktop's own policy already allows `frame-src http: https:` (`tauri.conf.json:27`).

**Engines.** WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux; any browser for the web build and phones. Remote agents reach the desktop through a forward on `127.0.0.1` (`ssh_transport_forward.rs:48`), so the same address scheme works.

**Where the argument rests on Chromium**: `frame-src` applying when the child navigates itself; `webrtc 'block'` (support varies; nothing in either repository uses it); path matching. Not covered by any policy: DNS prefetch and preconnect, and CPU use. Removing `RTCPeerConnection` by script is not a barrier, since a nested `srcdoc` frame gets a new one.

**To test per engine**: self-navigation by location, meta refresh and link; image, script, style, font, fetch, beacon, WebSocket, WebRTC, prefetch and preconnect to an undeclared host; calls to `/v1/*` on loopback; storage; `window.top`, `parent.document`, `__TAURI_INTERNALS__`; popup, form, download; messages with another view's opening; oversized or unknown messages; save without a click; module, wasm and blob worker load, and ArrayBuffer transfer (these must succeed).

**Automation**
- One hostile page and two local listeners (one declared, one not); pass is decided by what the listeners recorded.
- `web/e2e/view-containment.spec.ts` with new Playwright projects for Firefox and WebKit. CI installs Chromium only (`apps.yml:143`). Playwright's WebKit is not Safari or WebKitGTK.
- WebKitGTK: extend `desktop/tests/webview-e2e.test.mjs`. CI already runs it under Xvfb. This container has WebKitGTK 2.52.6, `WebKitWebDriver`, `tauri-driver` and Chromium, but no built desktop app.
- WebView2: the same file supports msedgedriver, but CI only builds on Windows. macOS: tauri-driver has no WKWebView support, so it needs a self-running test page in the built app that posts its results to a listener, or a manual run.

## 3. Work packages
S is up to 500 lines, M up to 1,500, L up to 4,000, XL more. "Needs" excludes V0, which everything needs.

| ID | Goal, and files owned | Needs | Test | Size |
|---|---|---|---|---|
| **V0** Contracts | gact-tui: `core/plugin-view-contract.ts`, `core/view-protocol.ts`. clio-agent: `gact/views/contract.py`, shared golden JSON | Files `Tab`/`Viewer`, hooks `PluginHost`, agreed | Both sides decode the same fixtures | S |
| **V1** Baselines | gact-tui: `web/e2e/journey-science-log.spec.ts`, `journey-cad.spec.ts`, `journey-hdf5.spec.ts`, fixtures. Run against today's views | none (not V0) | Is the test | M |
| **V2** Openings and routes | `gact/views/{openings,routes,policy,frame_document}.py`; exemptions in `auth.py`, `origin_guard.py`; `openapi`/lazy route registration | Plugin version folder from files plan | Server contract tests: headers, traversal, expiry, auth | M |
| **V3** Containment proof | `web/e2e/view-containment.spec.ts`, `web/playwright.config.ts`, `apps.yml`, `desktop/tests/view-containment*` | V2 (a 200-line spike can precede it) | Section 2 | M |
| **V4** Declarations | `plugins/manifest.py`, `host_semantics.py`, page rows in `plugin_tabs.py`/`plugin_pages.py`, viewer listing `gact/views/catalog.py` | Files class reader. `manifest.py` is shared with both other plans: one owner | Manifest accept and refuse | M |
| **V5** App host | new `web/src/components/clio/plugin-view/` (frame, bridge, one handler per request), `core/view-repository.ts` | V2 | Bridge contract test, journey with a fixture plugin | L |
| **V6** Tab and Open with | `plugin-tab-view.tsx`, `plugin-page-view.tsx`, `workbench-tab-content.tsx`, `workspace-file-view.tsx`, `resource-viewers.tsx`, new `viewer-registry.ts` | V4, V5 | Journey for acceptance 4 and 7; visual QA at 1440 and 390 | L |
| **V7** Data functions | `gact/views/data.py`, follow and dependency tracking, plugin data event | Hooks `PluginHost`, worker, `@view_data` | Contract: read-only, follow, cancel, bytes, worker dies | L |
| **V8a** Kit core, no React | `packages/view-kit/src/{client,theme}`, build and serving of the kit | V2 | Client against the V0 fixtures | M |
| **V8b** Kit React | `packages/view-kit/src/react`: button, menus, table, tabs, tooltip, state views, frame text; app imports from it | V8a | App builds and looks the same; visual QA | L |
| **V8c** Kit mesh | `mesh-viewport-*`, `orbit-camera-controls`, `a2ui-mesh-view-state` moved | V8a | V1 CAD plus `webgl-preview.spec.ts` | M |
| **V8d** Kit A2UI | `a2ui-*` (68 files) and `lib/a2ui`, together 25,250 lines, 18 files tied to repository, router or store. Put an `A2uiHost` interface between them | V8b, V0 A2UI requests | `a2ui-corpus.spec.ts`, `journey-a2ui.spec.ts` | XL |
| **V9** Save | `gact/views/save.py`, person as author in change tracking, note to the agent before its next step, conflict dialog | V5; hooks delivery path for the note | Contract: atomic, conflict, versions, no save without click | L |
| **V10** HDF5 | `mkt/plugins/hdf5` page and data function; delete the frame, package, vite plugin, Rust origin, h5grove routes, capability | V5, V7, V8a | V1 journey | M |
| **V11a** CAD view | `mkt/plugins/cad` page from `cad-*`; delete from app | V5, V6, V8b, V8c | V1 journey | L |
| **V11b** `cad_build`, dimensions, parts | plugin tool, constants reader, edit interface | V9, V11a | Acceptance 2 | L |
| **V12a** Science log view | plugin page and `study` data function, report tool with progress | V5, V7, V8b, V8d | V1 journey | XL |
| **V12b** Science log out of the app | 25 referring files, tab kind, routes, live updates, links to `clio/open` | V12a, V13 | `journey-*`, export journey | L |
| **V13** Offline export | `session_export*.py`, `session-export/archive-*`, `offline-review.tsx` | V5, V7 | `journey-workbench.spec.ts` extended | L |
| **V14** Making one | builder references, scaffold for a page without a build step | V6, V8b, files `make_plugin` | Acceptance 3 with a real model | M |

- **Order.** V0 and V1 first, together with a V2/V3 spike on Chromium and WebKitGTK: if WebKitGTK fails containment, the frame design changes for everyone. Then V2, V4, V8a in parallel; then V5, V7, V8b, V8c; then V6, V9, V10; then the rest.
- **Move HDF5 first.** It is already a page with a message protocol, needs only the kit without React, and proves bytes, controls, memory and selection. Then CAD without editing. Science log last.
- **Kit needed before each move.** HDF5: client, theme colours, controls, export. CAD: also V8b (button, slider, checkbox, toggle group, dropdown) and V8c. Science log: also tooltip, badge, tabs, state views, frame bar, icons, locale and clock formatting, V8d.
- **Parity.** V1 runs before the move, and the same spec must pass after it with only the frame locator changed. Science log: seed studies through the entry fixtures behind `tests/test_gact/test_science_log_contract.py` (about 25 cases, stays green) and `e2e/test_science_checks_journey.py`; compare every section and filter, entry focus, sources, report. CAD: each format, parts, measure, section, explode, three exports, comment, look. HDF5: modes, tree, slices restored after maximise, NPY/TIFF/CSV export, `@file::/path` opening, linked files, classic `.nc`.
- **Single owners.** `workbench-tab-content.tsx` and `workbench-shared.ts`: V6, then V12b. Message catalogs (`web/src/locales/*/messages.po`): regenerate at merge, never by hand in parallel. `core/index.ts`, `repository.ts`: V5 registers everything.

## 4. Interfaces to fix first
**a. Manifest**, under `extensions."ai.iowarp.clio"`:
- `tabs[]`, `navigation`: existing fields, with exactly one of `resource` (plus `server`) or `page`; `icon`, `titles` as today.
- `viewers[]`: `id, title, titles?, icon?, files[], companions[]?, page, edits?`. Patterns match the file name, ignoring case.
- `network[]`: exact https hosts, no loopback, shared with the hooks plan's worker. Decide whether page and worker can differ.
- `data[]`: names only, as the class reader found them.
- Location: checks in `plugins/manifest.py`, written up in `docs/PLUGINS_AND_FLOWS.md`; wire rows in `core/plugin-view-contract.ts`.
- `clio-schemas` holds no plugin or view schema and is pinned separately in both repositories (`pyproject.toml:414`, `apps.yml:51`). Adding one there means three coordinated releases. I suggest golden JSON committed in clio-agent and copied to `core/fixtures/`, as `backend-golden-frames.json` is, and clio-schemas later.

**b. Page protocol** (`core/view-protocol.ts`, zod): JSON-RPC 2.0, `ui/initialize` with protocol version, theme, locale, capabilities and view context.
- `clio/data {name, args, follow?}` gives `{value | bytes, revision}`, then `clio/data/changed`; cancel with `notifications/cancelled`.
- `clio/file/read {file: "main" | companion name, start, length}` gives `{bytes, size, version}`. Never a path.
- `clio/file/propose {files:[{name, bytes}], summary}` gives `{proposal}`; later `saved`, `refused` or `conflict`.
- `clio/controls {buttons, modes, menu, facts}`, back `clio/control {id, value}`. `clio/state {lines}` with the limits of `file_views.py`. `clio/selection {label, reference, text}`. `clio/memory {value}` with a size limit. `clio/open {kind, id, ...}`, `clio/draft {text}`. From CLIO: `clio/focus`, `clio/look` with the reply shape of `file_view_routes.py`.
- **Missing from the plan, needed for parity**: `clio/export` (CLIO asks for bytes in a declared format, for the shell's Export to); `clio/contents` for Copy; data references for A2UI components (`artifact://`, workspace paths) and A2UI actions from study views; `clio/link` for an external link; locator in the opening. Region comments can use `clio/look`, drawn over the frame by CLIO.

**c. Data function**: `@view_data(name)`, `async (request: dict, host: PluginHost)`, returns JSON or `bytes` with a media type. It is refused if not listed. Dependencies recorded are record kinds, call references, tasks, artifacts and the open file. A failure carries `{reason, message}`. Server types in `clio/` (hooks plan), route in `gact/views/data.py`.
- Study state also changes without a record: `use-science-log.ts:16-37` re-reads every 10 s while a run is live, and every 3 s during a report. Either task reads trigger the follow, or an interval stays.
- `host.records` holds a plugin's own records, while the study lives in CLIO's `science_log` store. Being built in, the plugin can import it, but then it uses something a third party lacks, against the plan's finishing condition. **Needs a decision.**

**d. Viewer selection** (one function, `viewer-registry.ts`; candidates from the server): person's choice for the extension, then CLIO's default, then installed and trusted plugins in a stable order, then text. "Only when I pick it" plugins and those not from the pinned marketplace appear only in Open with. Project plugins only in their workspace. Store the choice on the server, so desktop, browser and phone agree. Undefined in the plan: what "CLIO's default" is once cad and hdf5 are plugins (I suggest a default flag honoured only for the pinned marketplace), `.tar.gz`-like names, and files opened as an artifact version rather than by path.

## 5. Risks and unknowns
- **Decisions needed.** Where page sources and their build live: the marketplace has no JavaScript build, and `plugins/*` holds no `package.json`. I suggest sources in gact-tui `packages/view-*`, built output committed to the plugin with a digest check. Also: how the kit reaches a server started without the web app; kit version compatibility between a new desktop and an old remote agent; whether page text is translated (Lingui catalogs for kit and pages).
- **Missing plugins.** Both viewers now depend on a marketplace install. A fresh offline install would open STEP as text. Bundle `cad` and `hdf5`, or make them built in. Agents without the `science-log` plugin lose the tab, as tabs come from carried plugins.
- **Performance, desktop.** Bytes cross Tauri's bridge as base64 inside JSON (`tauri-transport.ts:17`, `gact_http.rs`), then a message to the frame, twice with the outer relay. Transfer ArrayBuffers, and measure 1, 10 and 100 MB. Alternatives: a transferred MessagePort straight to the page, or bytes served at the opening's address.
- **Large HDF5.** Reading through h5py slices, as now, handles 20 GB. "Byte range" reading in the page is neither needed nor planned for HDF5. One slice may still be up to 1 GiB: set a lower limit for pages. Each request reopens the file; the worker can keep it open.
- **Links.** HDF5 external links and virtual datasets reach files outside "the open file and its companions". Today workspace files are allowed (`hdf5_view.Roots`). The worker's read confinement must match, or linked files break.
- **Large meshes.** Files are read whole, and above 8 MiB the person is asked first (`runtime-limits.ts:384`). STEP conversion runs on the page's main thread; use a blob worker. Moving a frame in the DOM reloads it (seen in `hdf5-viewer-frame.tsx`), so maximise re-parses a STEP. Keep the frame in `WorkbenchEmbedHost`.
- **Offline export.** The archive opens from `file://` with hashed scripts. A page needs every script inlined and hashed or an embedded frame whose policy behaves in each engine; prove it early. HDF5 is excluded today (`vite.offline.config.ts`), and "last data received" for it is one slice. Rewound content is filtered by `active_science_log_view` (`session_export.py:465`): raw last data from a page could bring removed content back into an export.
- **No browser storage.** h5web keeps its settings in localStorage. It falls back without it, so settings must go through `clio/memory`.
- **Phone.** At 390 wide the CAD panels and the 8 Science log sections need layouts. Touch and keyboard focus across a frame, and app shortcuts while the page has focus, are not in the plan.
- **View outside a conversation.** Look, comments, `tools/call` and "Add to message" have no session. State which are off.
- **Not verifiable in headless Linux here**: WebView2, WKWebView, Safari on a phone, real GPU performance, Windows worker fence. WebKitGTK can be tested here after a desktop build.
- **Hardware per case.** 1 needs a desktop build and a remote agent. 2 and 3 need a real model and a desktop build. 5 needs all three desktop systems, a phone and a second computer. 6 needs a remote machine with a 20 GB file. 4 and 7 can run in Playwright. The plan's opening line also asks a phone and second computer for every case that shows a view.

## 6. Marketplace
- **`science-log`** (1.5.2, 245 lines): skill, one hook (`study_recorded.py`, imports `clio_agent.gact.science_log.finish_state`), six `native_tool` entries, no tab. Needs `plugin.py` with a `Tab` and `study` data function, `views/`, and a report tool.
- **`cad`** (0.1.2, 93 lines): only the `cadquery` skill, no code. Needs the viewer and `cad_build`: script path, values by constant name, outputs, and part changes for STEP. CadQuery can stay out of CLIO's environment. The skill warns of a download of several hundred MB and gives the tested command, `cadquery>=2.8`; a pinned `requirements` lock (files plan) would replace `uv run --with`.
  - The plan puts pinned marketplace plugins in the server process, while a third party's run in a worker with their `requirements`. CadQuery cannot be imported into the server, so `cad_build` must start a process with that environment, or `cad` must use a worker. **Decide with the hooks planner.**
  - Constants: read literal assignments at the top of the script with `ast`. Provenance from model to script exists only if the script was registered as used (`artifacts/lineage.py:125`); a model made by hand shows no dimensions.
- **`hdf5`** (1.2.3): MCP server through clio-kit, skill with 21 references, `tools.json`. Add the viewer (`*.h5, *.hdf5, *.nxs, *.nc` to match today's detection in `resource-media-types.ts`) and the data function around `hdf5_view.py`.
- **Checks to extend**: `tests/static/test_static.py`, `ci.yml` (built page matches its source, page size limit), `schemas/`. The submodule pin `external/clio-agent-marketplace` and gact-tui's `CLIO_AGENT_REF` must move together, or CI tests the old views.
- **Builder** is in clio-agent, not the marketplace: `src/clio_agent/plugins/builtin/builder/skills/capture/references/view.md` and `app.md`, with triggers in `SKILL.md:3,84-89`. In `view.md`, replace the end of section 1 and all of section 2. `app.md` needs only its pointer in the first paragraph changed. `docs/design/sdk/meta-clio-ledger.md` rows 12 and 17 record the old answer as passing and become history.

### Critical Files for Implementation
- /home/user/clio-agent/src/clio_agent/plugins/manifest.py
- /home/user/clio-agent/src/clio_agent/gact/plugin_tabs.py
- /home/user/clio-agent/src/clio_agent/gact/origin_guard.py
- /home/user/gact-tui/web/src/components/clio/workspace-file-view.tsx
- /home/user/gact-tui/web/src/components/clio/hdf5-viewer-frame.tsx
