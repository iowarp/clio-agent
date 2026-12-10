# As-built XCT in CLIO: ledger

This ledger holds the decisions and acceptance evidence for [the as-built plan](as-built-plan.md),
one section per stage. Decisions follow the plan's prefixes (`AB`, `CT`, `SL`, `SV`, `SP`, `SR`,
`ME`, `FV`, `PP`, `CX`); scenarios are `XQ`. A decision made while building is suffixed `-D`.

Status vocabulary: `passed (live)`, `passed (local)`, `tests only`, `done`, `open`, `blocked` with
the reason. "Live" means a running CLIO stack driven through the browser. A scenario driven by a
prompt that names a tool is marked "mechanism"; only plain requests count as evidence of the
agent's choices.

# Stage 1

Everything that needs no site, on one Linux node. Done 2026-12-10.

## Header

| Repository | Branch | Base (`develop`) | Head |
| --- | --- | --- | --- |
| clio-kit | `claude/admiring-archimedes-dmpilo` | `968b602` (as the plan) | `1583a1d` |
| clio-agent-marketplace | same | `d71b2a9` (the plan names `5cc5d2d`) | `8b641df` |
| clio-agent | same | `ddb6a5cc` (the plan names `86094c0`) | this commit |
| gact-tui | same | `6502857f` (the plan names `1e1690f2`) | `0c897c39` |
| clio-schemas | same | `e76b951` (not in the plan; PP3 needs it) | `07b8024` |
| clio-jarvis | same, **local only** | `691f573` | `4dfac85`, not pushed (see Blocked) |

The session branch sat on `main` in every repository and held no work; it was restarted from
`origin/develop`. clio-relay is not touched in stage 1.

## The machine

| What | Version or source | Note |
| --- | --- | --- |
| Host | Ubuntu 24.04.5, 4 vCPU, 15 GB, no GPU | Offscreen rendering through Mesa (EGL, llvmpipe) |
| System packages added | `libegl1 libegl-mesa0 libgl1-mesa-dri libosmesa6` | The engine needs EGL on Linux; the server refuses with a typed reason without it |
| uv, Node | uv 0.11.32, node 22.23.5 | |
| Engine pins | trame-slicer 2.1.1, slicer-core 5.11.0.6, trame-rca as trame-slicer requires | Installed on first use into `<CLIO_KIT_CACHE_DIR>/slicer3d` |
| Mesher pin | `pytetwild==0.4.2` | In the script's inline requirements |
| Solver | CalculiX 2.24 from conda-forge, through micromamba | The plan said 2.23; conda-forge ships 2.24 |
| Relay half | jarvis-cd `relay_ready` from `grc-iit/jarvis-cd` | For XQ25 only |

## Measures

| Measure | Value | From |
| --- | --- | --- |
| Front ready, tools listed | 1.1 to 1.2 s | acceptance XQ1 |
| First `open_view`, engine environment absent | 8.6 s on a warm uv cache (cold, the download of about 830 MB decides) | acceptance, `--fresh` |
| `open_view`, environment present | 2.7 s | acceptance |
| First frame in the page after connect | 3.0 to 3.4 s | acceptance XQ4 |
| Engine install size | 996 MB reported, 1019 MB on disk | acceptance; `du` |
| Meshing the block (128³ voxels at 0.02 mm, 68 pores), edge 0.08 mm | 311,364 C3D4, 60,449 nodes, 109.6 s (107.2 s in the mesher), peak 0.53 GB | `coupon.report.json` |
| Volume against labels, cavities | +0.036 %, 68 of 68 paired | same |
| Linear static solve of that mesh | 31.6 s on 4 threads, peak 2.7 GB | live XQ24 |
| Pore statistics at 1001³ (ground-truth labels; 420 pores) | 110 s, peak 7.9 GB | `timed.py` around the script |
| Recipe on the 1001³ grey scan, with three sensitivity passes | 822 s, peak 11.2 GB | same |
| Meshing NIST | not meshed in stage 1 (XQ16 is on the block) | |

## Decisions

| ID | Decision | Where | Evidence | Status |
| --- | --- | --- | --- | --- |
| AB1 | `as-built` is a pack of `ct-volumes`, `slicer3d`, `ftetwild` | marketplace `plugins/as-built` | plugin check; XQ19 | done |
| AB2-D1 | **`as-built` and `ndp` are in Factorio's plugin list, not in `requires`.** In the resolver, removing a requirement removes what requires it, and XQ13 removes `ndp`. Plan amended | `agents/factorio.py`, `plugins/factorio/plugin.json` | resolver test; XQ13 ran with `ndp` removed | done |
| AB3, AB4 | The scan is a local file; the method (`image-based-fe`) is in `fea-methods` and names no program | `fea-methods/skills/image-based-fe` | skill-literal lint; XQ20 | done |
| CT1 to CT3 | `ct-volumes` with `read-ct-volume`, `segment-ct-volume`, `pore-statistics`, `run-many-scans`; one label-volume reader/writer (x, y, z order, spacing, segment names) | `plugins/ct-volumes` | plugin tests; XQ12, XQ26 | done |
| SL1 to SL10 | The `slicer3d` server: a light front and an engine in its own environment, start or attach, bearer guard, one engine and one scene per workspace, typed memory report with `confirm_memory`, `.mrb` autosave and reopen, six tools | clio-kit `mcp-servers/slicer3d` | 21 tests; acceptance 12 of 12 | done |
| SL4-D1 | **Progress on the call, not a task.** CLIO registers an app's view from the opening call's own result; as an MCP task that result is the task receipt, so the tab had no route and the final result, with port and token, reached the model through `wait_tasks`. `open_view` is now a plain call that reports progress. Plan amended | `server.py` (`8927133`) | the tab draws; the token is not in the transcript | done |
| SL4-D2 | State lives under `CLIO_KIT_CACHE_DIR`: CLIO fences a connector's server and the platform's state folder was not writable. Plan amended | `config.py` (`f5b89cf`) | server starts under the fence | done |
| SL5-D1 | The front reaches the loopback engine without the environment's proxy | `engine_link.py` (`957af10`) | acceptance on this node, which sets a proxy | done |
| SV1 to SV3 | A wrapper page; context reported at most ten times a second; Kitware's segmentation application as shipped | `view.html`, `engine/` | XQ4, XQ13 | done |
| SV3-D1 | **Carried on trame-slicer, no fork.** (a) A script's edits are grouped into one undo step (`_ScriptGroup`). (b) A slice view follows a page resize (`ResizeSliceNode` after `update_size`, which raises no event). (c) `capture_view` draws at 800 by 800 with its own fit and restores the view. These use private attributes (`_view_node`, `_logic`, `_slicer_app`, `_load_files_logic`) | `engine/scene.py`, `engine/main.py` | `test_a_capture_leaves_the_view_as_it_was`; XQ7; live capture read by the agent | open: three upstream issues to file (owner); pins hold meanwhile |
| SP1 to SP3 | One free script tool, undo-grouped and state-scoped, `script_error` leaves the scene; the plugin follows the connector; memory guidance in the skill | `server.py`, `plugins/slicer3d` | XQ5 to XQ8, XQ10 | done |
| SR1, SR3 | A `slicer3d` service package in clio-jarvis running the same engine files (pinned by hash), token made on the node and reported as protected endpoint data | clio-jarvis `clio_jarvis/slicer3d` | 136 passed, 12 skipped; XQ25 | passed (local); not pushed |
| SR1-D1 | The contract schema gains `protection.token`; `jarvis ppl install` needs `+allow_local` with no scheduler; a plain `jarvis ppl stop` does not find the engine, the documented snapshot form does | clio-jarvis README | XQ25 | done; `+submit` not exercised (stage 2) |
| ME1 to ME3 | `ftetwild`: marching cubes, `pytetwild`, node order fixed, `.vtu` and flat `.inp`, a report with volume, cavities, quality, time and memory | `plugins/ftetwild` | plugin tests; XQ16 | done |
| ME2-D1 | The mesher runs in a temporary working directory (it writes scratch files beside itself) | `f0297e1` | plugin tests | done |
| FV1 to FV5 | One exporter in `visuals/skills/fe-mesh-view`; `abaqus` requires `visuals`; `SETUP` node field for the load case; `X`, `Y`, `Z` cell fields for cuts | marketplace `97171a3` | XQ16, XQ18, XQ21 | done |
| PP1, PP2 | `ct-prepass` and its A2UI slice view | `plugins/ct-prepass` | XQ23 | done |
| PP2-D1 | **The slider and the view bind to one coordinate path** (`/slice/z`). With the slider writing `/selection/<key>/values/0`, the view bound to `/selection/<key>` did not query again. The viewport takes a bare number or string selection as the frame. Plan amended | marketplace `5530c5a`, gact-tui `1d10d05f` | XQ23: query `select.z` 1.28 then 0.5 | done |
| PP3-D1 | **The overlay touches three repositories:** the prop in clio-schemas (0.9.5), a second integer variable in clio-agent's raster query with a typed refusal, the drawing in gact-tui. One optional prop, no domain named. Plan amended | clio-schemas `07b8024`; clio-agent `e86fbd35`, `5094fb7b`; gact-tui `7575023d`, `3a9abfda` | tests in each; screenshots at both widths | done |
| CX1 to CX3 | `calculix`, labelled small-scale; an estimate before every solve that never refuses; `ccx` through micromamba; `ccx_to_glb.py` | `plugins/calculix` | XQ22, XQ24 | done |
| XQ20-D1 | The search in clio-agent and gact-tui is over Python and TypeScript (rule 8): this plan and ledger name the programs. Plan amended | plan | XQ20 | done |
| Logo | 3D Slicer's logo is a registered mark with its own use policy (slicer.org, "Logo usage"), so `catalogs/connectors/slicer3d.svg` is ours: three stacked slices, drawn for CLIO, unlike the mark. The name stays as text | clio-agent `catalogs/connectors` | connector logo test | open (owner: ask for the real mark if wanted) |

## References to the old exporter path removed (FV1)

`fea_glb.py` and `render_view.py` moved from `plugins/abaqus/skills/abaqus-visualization/scripts/`
to `plugins/visuals/skills/fe-mesh-view/scripts/`. Every reference was updated in
`abaqus/skills/abaqus-visualization/SKILL.md`, `abaqus/skills/abaqus/SKILL.md`,
`abaqus/skills/visualize-topology-optimization/SKILL.md`,
`abaqus/ai.iowarp.clio/a2ui/abaqus-topology/{catalog.json,catalog.clio.json,instructions.md}`,
`abaqus/ai.iowarp.clio/prompt/{capabilities.md,views.md}`, `abaqus/plugin.json` (requires
`visuals`), `odb_to_glb.py` (takes `--exporter`), and `tests/test_fea_glb.py` moved to `visuals`
with `abaqus/tests/test_odb_to_glb.py` added.

## Scenarios

XQ1 to XQ12 ran with `mcp-servers/slicer3d/acceptance/run.py` (the real front over stdio, a
stand-in host in headless Chromium) at 128³ after every engine change and at 256³ with `--fresh`:
12 of 12 each time. The live rows ran on a freshly restarted stack (`up.sh`), in CLIO's
`ai-review` approval mode, from the browser, with plain requests.

| ID | Result | Evidence |
| --- | --- | --- |
| XQ1 | passed (local) | ready in 1.1 s with 6 tools, nothing heavy installed |
| XQ2 | passed (local, live) | progress messages on the call, engine with no window, service key in the result |
| XQ3 | passed (local) | 401 on the page, health and command routes without the token |
| XQ4 | passed (local, live) | four views draw; a slice scroll streams frames; the token never reaches the browser |
| XQ5 | passed (local) | the script's voxel count equals the generator's mask; the page shows the segment |
| XQ6 | passed (local, live) | the script reads the painted voxels (live: +37,749 voxels after a brush stroke) |
| XQ7 | passed (local) | one undo removes the whole script's change |
| XQ8 | passed (local) | `script_error`, scene unchanged |
| XQ9 | passed (local) | `engine_gone` with the exit code, then a fresh engine |
| XQ10 | passed (local) | both numbers and the alternatives; loads with `confirm_memory` |
| XQ11 | passed (local, live) | after a CLIO restart, Reopen brought `void` back by name in a fresh engine |
| XQ12 | passed (local) | equal voxel for voxel in x, y, z order, with spacing and names |
| XQ13 | passed (live) | Factorio without `ndp`, "how much porosity is in this scan": the tab opened by itself, threshold 24000 proposed from the histogram and applied, 1.50 % and 68 pores (mask: 0.015030, 68). No program named in the request |
| XQ14 | passed (live) | after a brush stroke in the tab, "and now?" gave 4.19 %, 63 pores, and the agent questioned the change; after undo in the tab the number returned |
| XQ15 | passed (local) with a calibrated threshold; an uncalibrated one under-counts (F13) | NIST simulated set, 1001³ at 3.63 µm. The statistics on its ground-truth labels give 4,088,340 void voxels in 420 pores, NIST's own figures. The grey scan through `run-many-scans` at 32250 (set on the central 400³ block against its reference): 4,013,024 void voxels (-1.8 %), 421 pores, void fraction 0.00912 against 0.00929 over the same part, equivalent diameter median 0.0747 against 0.0767 mm, 90th percentile 0.1350 against 0.1347, largest 0.1494 against 0.1489; the reference lies inside the sensitivity band the skill reports (0.00854 to 0.00964). Live, Factorio with a plain request on the 400³ block: half-way threshold 30000 chosen from the histogram and explained, 0.556 % in 25 pores against a reference 0.590 % in 33, with the caveat that pores under about 0.05 mm are not resolved (the 8 missing are those). Screenshots read at both widths |
| XQ16 | passed (live) | the mesh report read out (311,364 C3D4, +0.04 % volume, 68 of 68 pores); held and loaded faces coloured by `SETUP` before any solve |
| XQ17 | passed (live), as exercised | fTetWild's volume difference on the block stayed at 0.04 to 0.16 %, under the suggested 0.5 %, so the person set the mark at 0.02 %: the agent reported +0.095 %, said what it means, did not solve, and went on when told to |
| XQ18 | passed (live) | "only the material above 120 MPa" showed rings of stress around the pores inside the block; "cut the block in half across x" showed the cut face with a slider on `X`. Screenshots read |
| XQ19 | passed | Factorio's resolved list has `as-built` and `ndp`, and neither `ct-prepass` nor `calculix` |
| XQ20 | passed, as scoped | no data source's name in the plan's plugins; no Slicer, trame or tool name in clio-agent's Python or gact-tui's TypeScript outside `catalogs/connectors/` |
| XQ21 | passed | `abaqus-visualization`'s tests pass from the new path |
| XQ22 | passed | each says small-scale in its first sentence, in the store card and the skill list |
| XQ23 | passed (live) | the standard agent with `ct-prepass`, "give me a quick first look": the slice view with labels over the scan; moving the slider changed the query from `z` 1.28 to 0.5 and the picture, at 1440 by 900 and 390 by 844 |
| XQ24 | passed (live) | The standard agent with `calculix`, plain requests. A 0.1 % pull on the block's mesh: the load case shown first, the estimate given (14 s, 0.75 GB), solved in 31.6 s after the person's yes, and the stress view opened (mean 70.3 MPa against a nominal 70). The same pull with yielding: the agent reported that the estimate is only a lower bound for plasticity, called it beyond a small local check, offered Abaqus on a cluster, waited, and ran it when the person said to (10 increments, 888 s, 2.85 GB). Screenshots read at both widths |
| XQ25 | passed (local) | `jarvis ppl install` built the venv with method `pip`; ready record written; 401 without the token; the MCP half attached through the endpoint record; the threshold script counted 3,724 voxels; `scene.mrb` (4.0 MB) written on stop |
| XQ26 | passed (local) | a recipe (threshold 24000) from seed 21 applied to seeds 22 to 25: void fractions 0.015932, 0.018802, 0.016954, 0.013389 and 33 pores each, equal to the masks |

## Qualification

The live rows ran on freshly restarted stacks (`up.sh`), the last at `20261210T101849Z`, with
clio-kit and clio-schemas installed editable and the marketplace and UI from the sibling
checkouts. Skill text and the statistics script changed between runs (PP2-D1, F8, F13); the
scenario each change touches was run again after it. Every screenshot cited was read.

| Repository | Gate | Result |
| --- | --- | --- |
| clio-kit | root `pytest tests`, ruff, format, mypy, file size | 748 passed; clean |
| clio-kit | `mcp-servers/slicer3d` pytest, ruff, format; acceptance | 21 passed; clean; 12 of 12 |
| clio-kit | `verify_marketplace_install.py --all-servers` | 88 passed (run before the last three engine fixes, which do not touch packaging) |
| marketplace | `unittest`, model pins, skill literals, `clio-agent plugin check .` | 32 passed; OK; OK; 96 of 96 |
| marketplace | every plugin's tests | 501 passed, 4 skipped, 1 failed: `alembic::test_connector_plugins_follow_their_connector` (the `ase` plugin's title), unchanged from `develop` |
| clio-schemas | `export --verify`, pytest | canonical; 1100 passed, 1 failed (`test_catalog_declares_current_components...`, 42 against 40), the same on `develop` |
| gact-tui | typecheck, build | pass |
| gact-tui | lint | the branch's files are clean; the chain fails on `develop` too (17 files over the size limit, brand, colour, icon and middle-dot checks, oxlint warnings in other files). `widget-gallery-demos.ts`, already over the limit, gains one line for the overlay demo |
| gact-tui | tests | the viewport and overlay tests pass (13); `pnpm test` fails on `develop` with the same 52 web tests in 20 files and one core test, none in this branch's files |
| clio-agent | ruff on `src/` and `tests/`; format on the branch's files | clean |
| clio-agent | raster query and overlay tests | pass |
| clio-agent | `tests/test_connectors` | 227 passed; 5 failed and 7 errors in probe, service, grounds and offer-search tests, the same with the new entry removed |
| clio-jarvis | pytest with jarvis-cd `relay_ready` | 136 passed, 12 skipped |

Not run: GitHub CI (the branches were pushed at the end; the acceptance workflow's first run is
on the draft PR), Windows and macOS (F12).

Cleanup: every scratch session and workspace was deleted through the API, the stack and all
engines were stopped, and the session's scratch data was removed. The node keeps the EGL system
packages, the engine cache under `~/.cache/clio-kit/slicer3d`, the editable installs in
clio-agent's environment and the `slicer3d` connector switched on in the local CLIO config; all
of it goes with the container.

## Findings

| # | Finding | Owner |
| --- | --- | --- |
| F1 | **clio-agent core:** an app tool run as an MCP task registers its view from the task receipt, so the view has no service route, and the final result (port, token) is delivered to the model. Worked around in the server (SL4-D1); the host should register from the task's result and strip the service declaration there too | clio-agent |
| F2 | A conversation driven only over REST has no A2UI client: `create_a2ui_surface` answers `a2ui_client_capabilities_unknown` and the agent then avoids views. Scenarios with views must be sent from the browser | verification |
| F3 | One transient 502 on the service route (`service_unreachable`, one asset) recovered on reload | clio-agent, watch |
| F4 | At phone width the segmentation page shows its controls but the slice views have no size: the upstream page's layout, not the wrapper | trame-slicer |
| F5 | The mesher is not repeatable run to run, and its volume difference rarely passes the suggested 0.5 %; the mark is a suggestion the person can set (XQ17) | stage 2: revisit the default on real scans |
| F6 | `render_view.py` assumes Y is up; the mesh viewport is also y-up, so a z-loaded part shows its loaded face sideways. The agent said so each time | visuals |
| F7 | A2UI data model: a write to `/a/b/values/0` does not make a view bound to `/a/b` query again (PP2-D1 works around it with one scalar path) | gact-tui / `@a2ui/web_core` |
| F8 | `pore-statistics` took whole-volume distance and centroid passes and was killed at 1001³ on this 15 GB node. Fixed: every per-pore number is taken inside the pore's own box, and the depth below the surface from a neighbourhood that grows until it is exact (a lower bound past 2²⁷ voxels, said in the summary). The labels are still one `int32` volume, four bytes a voxel | done; stage 2: size jobs at about 9 bytes a voxel |
| F9 | The CalculiX estimate is low on this node: 14 s and 0.75 GB expected, 31.6 s and 2.7 GB measured at 60,449 nodes on 4 threads; with plasticity 888 s (the estimate says it is a lower bound there) | calculix: add a reference run |
| F10 | `ct-prepass` labels the air around the part as void (Otsu on the whole volume). It is a first look, and says so | ct-prepass |
| F11 | The cut view's tool row read "degraded" although the surface was ready and drew | clio-agent, watch |
| F13 | **A threshold from the histogram under-counts small pores.** On the NIST scan the surface that matches the reference sits about 65 % of the way from air to material, not half-way: Otsu's value (28416) gives -11.5 % void volume and 456 pores, half-way on a block -5.7 %. The segmentation skills now say where a threshold goes, why Otsu under-counts sparse pores, and to give the smallest pore size the count can be trusted for; the agent did all three live. A reference object or a person's correction is what closes the rest | stage 2: compare against the Utah sample's own values |
| F14 | In the live XQ15 run the agent answered with a plain threshold script and did not open the tab (XQ13's wording did). Both are in the skill as choices; it said which it used | watch on real scans |
| F12 | Windows and macOS acceptance is in the workflow as `continue-on-error`; neither was reachable here | stage 4 |

## Blocked

| What | Why | Effect |
| --- | --- | --- |
| clio-jarvis push and draft PR | Attaching `iowarp/clio-jarvis` with push access was declined in this session | The package and its tests are committed locally only (`4dfac85` on `691f573`); the three commits must be re-applied from a session that can push. XQ25 passed against the local checkout |
| Answering CLIO's permission prompts for the agent | Declined in this session as approving another agent's actions | Live runs used `ai-review`; one escalation was declined, and the "Add CalculiX to this conversation?" card in Factorio was left unanswered, so XQ24 ran in the standard agent with `calculix` added at creation, as the plan has it |
| An hourly "continue" task | Declined in this session | None: the work ran in one sitting |

## Merge order and pins

1. clio-schemas 0.9.5 (the overlay prop), then publish.
2. clio-kit (the `slicer3d` server), then release.
3. clio-agent-marketplace.
4. clio-agent: pin clio-schemas 0.9.5 and the clio-kit release; the connector entry needs both.
5. gact-tui: re-vendor the 0.9.5 catalog.
6. clio-jarvis: after the clio-kit release, since it pins the engine files by hash.

Stage 1 ran on sibling checkouts (clio-kit and clio-schemas installed editable into clio-agent's
environment, `CLIO_DEFAULT_MARKETPLACE` and `CLIO_UI_DIR` pointing at the checkouts).

## What stage 2 needs to know

- Start from the pushed branches; re-apply clio-jarvis from this ledger's description or a patch.
- The engine needs EGL on the node (`libegl1` and a Mesa driver, or a GPU's); the package's
  install does not add system libraries.
- `jarvis ppl install` needed `+allow_local` here; `+submit` and a scheduler were not exercised.
- Statistics and loading are memory-bound well below the node's size (F8, SL8): size the Ares
  job from `view_status`'s numbers, not from the file size.
- The attach path (SL3) was exercised on one node through the endpoint record; through relay it
  is untested.
- File the three trame-slicer issues (SV3-D1) before moving the pin.
