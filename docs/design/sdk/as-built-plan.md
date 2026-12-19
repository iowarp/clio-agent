# As-Built in CLIO: implementation plan

This plan gives CLIO the program half of an X-ray CT investigation of a manufactured part: read the scan, segment it with a person and the agent working on one scene in 3D Slicer, measure the pores, turn the segmentation into a volume mesh, and hand a deck to a solver. The method half (how to reason about porosity, meshing, boundary conditions, fatigue and process) already ships in the `manufacturing` pack and is not rewritten here.

The Factorio agent gets the full science set and is ready for a cluster: Slicer on a remote node through relay, the mesher as a job, and Abaqus through Slurm for the solve. Two small-scale plugins are also built. They are in the store, say they are small-scale, and are not in Factorio.

| Question | Program piece | Method skill (exists) | What the person sees |
| --- | --- | --- | --- |
| Q1 How much void | Segmentation in `slicer3d`, void fraction from the label volume | `characterization/xct` | The Slicer tab, and the number with its sensitivity to the threshold |
| Q2 How is it distributed | `pore-statistics` in `ct-volumes` | `xct`, `defect-characterization` | Charts, and pores coloured in the 3D view |
| Q3 Does it matter mechanically | `ftetwild` or `simpleware` for the mesh, then `abaqus` through `slurm` | `fea-methods`, `fatigue/defect-driven-fatigue` | The 3D view with a stress threshold |
| Q4 What explains it | None. Needs the build record that comes with the scan | `manufacturing-processes`, `defect-characterization` | A written finding with its evidence |

## Stages

The plan is implemented one stage per session. A session is started with "Implement stage N of this plan" on a machine that can reach what that stage needs. It implements that stage only, makes every scenario of that stage pass, records its evidence in the ledger, pushes, and stops. It does not start the next stage, and it does not stub or skip what belongs to a later one.

| Stage | Runs on | Data | Builds | Must pass |
| --- | --- | --- | --- | --- |
| 1 (complete) | The session's own Linux node | Generated blocks, the NIST simulated set | Everything that needs no site: the pack, `ct-volumes`, `slicer3d` with a local engine, the clio-jarvis `slicer3d` package, `ftetwild`, the FE mesh view, `ct-prepass`, `calculix`, the raster overlay | XQ1 to XQ26 |
| 2 | Ares, from inside its VPN | The Utah sample, the NIST CoCr set | Whatever the real scans and the remote engine show is missing or wrong in stage 1's work | XQ27 to XQ38 |
| 3 | CHPC, from inside its VPN | The Utah group's scans | `simpleware`, which exists only there, and the same kind of fixes | XQ39 to XQ43 |
| 4 | Windows and macOS desktops | Stage 1's data | Fixes those systems need | XQ1 to XQ12 on each |

The session for a stage reads the ledger of the stages before it first. Within a stage the work is not ordered.

## Status

| Stage | State | Where |
| --- | --- | --- |
| 1 | **Complete**, 2026-12-10, with the three open points below | Draft PRs to `develop`, listed below; ledger section "Stage 1" |
| 2 | **In progress**, started 2026-12-13, on native Windows with Ares as the site | Ledger section "Stage 2" |
| 3, 4 | Not started | |

### Stage 1: what it did

Everything that needs no site was built, on one Linux node (4 cores, 15 GB, no GPU), and XQ1 to XQ26 were run. The ledger (`docs/design/sdk/as-built-ledger.md`) holds every decision, measure, scenario and finding; this is the summary a stage 2 session needs before it reads that.

| Piece | Repository | What exists |
| --- | --- | --- |
| `slicer3d` server | clio-kit `mcp-servers/slicer3d` | A light front and an engine in its own environment (trame-slicer 2.1.1, slicer-core 5.11.0.6, about 1 GB, made on first use). Six tools. Start or attach. An acceptance runner for XQ1 to XQ12 |
| Plugins | clio-agent-marketplace | `ct-volumes`, `slicer3d`, `ftetwild`, the `as-built` pack, `fea-methods/image-based-fe`, `visuals/fe-mesh-view` (the FE exporter, moved from `abaqus`), `ct-prepass`, `calculix`. Factorio lists `as-built` and `ndp` |
| Connector entry, raster overlay (server), this plan, the ledger | clio-agent | `catalogs/connectors/slicer3d.yaml`; a second integer variable in the raster query |
| Raster overlay (drawing) | gact-tui | `overlay` on the raster viewport; a slider and the view bind to one coordinate path |
| Raster overlay (prop) | clio-schemas | `overlay` on `clio.raster-viewport.v1`, version 0.9.5 |
| `slicer3d` service package | clio-jarvis | `clio_jarvis/slicer3d`, running the same engine files, pinned by hash |

### Stage 1: how it went

- **All 26 scenarios have evidence.** XQ1 to XQ12 pass in the acceptance runner (12 of 12). XQ13 to XQ18, XQ23 and XQ24 passed live, driven through the browser with plain requests that name no tool or program. XQ19 to XQ22, XQ25 and XQ26 passed locally.
- **XQ15 is a qualified pass.** On the NIST simulated set (1001³) a threshold calibrated on one block against its reference gives 421 pores against 420 and void volume within 1.8 %. Without calibration it under-counts: -11.5 % with Otsu's value, -5.7 % half-way. The segmentation skills now say why and tell the agent to give the smallest pore size its count can be trusted for. Stage 2 compares against the Utah sample's own values (XQ35) and should expect the same bias.
- **XQ17 ran with a tightened mark.** The mesher's volume difference stayed at 0.04 to 0.16 % on the block, under the suggested 0.5 %, so the person set 0.02 % to see the agent report and wait.
- **The plan was amended in six places** while building, each recorded in the ledger: AB2 (Factorio lists the pack, does not require it), SL4 (progress on the call, not an MCP task; state under the host's cache), PP2 (one coordinate path), PP3 (three repositories), XQ2 and XQ20 (wording and scope).
- **Measures:** first `open_view` 8.6 s with the environment absent and a warm download cache, 2.7 s after; first frame 3.0 to 3.4 s; meshing the block 110 s and 0.5 GB for 311,364 tetrahedra; pore statistics at 1001³ 110 s and 7.9 GB.

### Stage 1: where it is

Branch `claude/admiring-archimedes-dmpilo` in every repository, from the `develop` heads of 2026-12-10. All PRs are drafts and none is merged.

| Order | Repository | PR | Head |
| --- | --- | --- | --- |
| 1 | clio-schemas | iowarp/clio-schemas#66 | `07b8024` |
| 2 | clio-kit | iowarp/clio-kit#452 | `1583a1d` |
| 3 | clio-agent-marketplace | iowarp/clio-agent-marketplace#160 | `8b641df` |
| 4 | clio-agent | iowarp/clio-agent#2414 | this branch |
| 5 | gact-tui | iowarp/gact-tui#1386 | `0c897c3` |
| 6 | clio-jarvis | iowarp/clio-jarvis#2 | `4dfac85` |

Nothing is released or pinned across repositories. Stage 1 ran on sibling checkouts: clio-kit and clio-schemas installed editable into clio-agent's environment, `CLIO_DEFAULT_MARKETPLACE` and `CLIO_UI_DIR` pointing at the marketplace and gact-tui checkouts. Stage 2 sets up the same way until the PRs merge.

### Open after stage 1

1. **clio-jarvis was pushed two days late.** The build session had no push access to that repository until 2026-12-12, so its branch and draft PR (iowarp/clio-jarvis#2) date from then. Nothing in it changed in between. XQ28 needs it.
2. **A core gap in clio-agent, worked around in the server** (ledger F1): a view opened by a tool that runs as an MCP task gets no service route, and the result with the port and token reaches the model. `open_view` is a plain call because of it. If stage 2 makes any view-opening call a task, XQ31 (the token is in no transcript) fails.
3. **Three behaviours are carried on trame-slicer without a fork** (ledger SV3-D1), using private attributes. The upstream issues are not filed. Do not move the pin before they are.

### What stage 2 starts from

- Read the ledger's "Stage 1" section, above all "Findings", "Blocked" and "What stage 2 needs to know".
- The node that runs the engine needs EGL (`libegl1` and a Mesa or GPU driver). The package's install adds no system libraries; check Ares before XQ28.
- `jarvis ppl install` needed `+allow_local` on a node with no scheduler. `+submit`, a scheduler and the attach path through relay are untested: stage 1 attached on one node through the endpoint record.
- Size jobs from `view_status`'s memory numbers, not the file size. Pore statistics need about 9 bytes a voxel.
- Not built, and stage 2's to build if the real scans need them: reading `*Part` and `*Instance` in the Utah `.inp` (FV2), anything SR2, SR4 and SR5 name.
- Tests that fail on `develop` and are not this work's: one marketplace plugin test (`alembic`), one clio-schemas test, 52 gact-tui web tests and its lint chain, 12 clio-agent connector tests. The ledger's "Qualification" table lists them so they are not mistaken for regressions.

## Contract

When code and this plan disagree, change the code. If the plan turns out wrong, choose the fix that best keeps its intent, update this document in the same change, and record the decision in the ledger.

| Document | Governs |
| --- | --- |
| This plan | The `as-built` pack, `ct-volumes`, the `slicer3d` server, view, plugin and clio-jarvis package, `ftetwild`, `simpleware`, the FE mesh exporter's move, `ct-prepass`, `calculix`, the raster overlay |
| `docs/design/sdk/as-built-ledger.md` in clio-agent (new) | This plan's decisions and acceptance evidence, one section per stage |
| `plans/as-built-slicer-engine-spike.py` and `plans/as-built-slicer-front-spike.py` (project) | Nothing. They are the two files the measurements under Current state were taken with, kept as a working starting point |
| `plans/mcp-apps-surfaces-plan.md` (project) | Connector entries, app context (MA8), app tools (MA11 to MA14), reopening (MA18, MA19), the app component and its channels (MA20 to MA22), a view's own loopback service (MA23), and the ParaView decisions this server mirrors |
| `plans/clio-relay-plan.md` (project) and clio-relay's own docs | `serve`, a served port's access rules (RL22), lifetime and reconnection (RL23), sites and guardrails. This plan uses them and changes none of them |
| `schemas/package-contract.v1.json` in clio-jarvis | What a service package declares, including its install method |
| `ARCHITECTURE.md` in clio-agent-marketplace | The L0, L1, L2 layering. A method bundle never contains a program, and no program plugin claims to be the default |

**Base.** clio-kit `main` at `968b602`. clio-agent-marketplace at `5cc5d2d`. clio-agent `develop` at `86094c0`. gact-tui `develop` at `1e1690f2`. clio-jarvis `develop` at `691f573`. clio-relay `main` at `2c65fe4` (v2.0.1). trame-slicer 2.1.1 (`da330bf`) with slicer-core 5.11.0.6. Each session writes its branch names and commits in the ledger before it starts. Stage 1 was built on the `develop` heads of its day, which the ledger lists, not on the commits named here.

Decisions use `AB` for the pack, `CT` for CT volumes, `SL` for the Slicer server, `SV` for its view, `SP` for the agent's Slicer access, `SR` for the remote node, `ME` for the mesher, `FV` for the FE view, `SW` for Simpleware, `PP` for the pre-pass and `CX` for CalculiX. Qualification scenarios use `XQ`.

## Rules

The rules of the MCP Apps plan and the relay plan carry over. Nine more apply here.

1. **Nothing here blocks the science on a number.** A check measures, tells the person what it found and what it recommends, and the person decides. Suggested values are stated as suggestions, with where they came from. A piece stops by itself only on a fact that makes the next step impossible, never on a judgment about size, cost or quality.
2. **Three systems or it does not ship.** Every desktop piece runs on Linux x86-64, Windows x64 and macOS ARM from packages, with no compiler and no display.
3. **The view follows who owns the data.** Slicer owns the scene, so Slicer's own web front shows it as an MCP App. Nobody owns a mesh or a label array, so CLIO's A2UI components show them.
4. **Person and agent work on one scene.** Every agent change to the segmentation appears in the open view, and every stroke the person paints is readable by the agent's next script.
5. **Free scripts, tooled view.** Building or changing the segmentation is a script on Slicer's Python. Opening, saving, capturing and reporting the view are tools. A few lines of a library or a command are agent code backed by a skill, not a tool.
6. **Segmenters and meshers are interchangeable.** Every segmenter writes the label volume `ct-volumes` defines. Every mesher writes a flat `.inp`. Each later step reads only those files and never a program's own format.
7. **The chain starts from a file in the workspace.** No plugin in this plan requires or names a data source.
8. **Program names stay out of CLIO.** No Slicer, trame or mesher name appears in Python or TypeScript in clio-agent or gact-tui.
9. **Every program states its scale.** Abaqus on a cluster is the solver for real cases. A small-scale plugin says so in every place a person or the agent reads about it.

## Out of scope

Do not implement, stub or reserve fields for these:

- Remote settings in the `slicer3d` connector entry, such as the address and jump host ParaView's entry has. Reaching a site is relay's, and the engine on a site is the clio-jarvis package (SR1).
- Installing or driving the desktop Slicer application.
- An MCP server or a view for Simpleware. It is run as a job (SW2).
- macOS on Intel and Linux on ARM for `slicer3d`. slicer-core has no wheels there.
- Changes to `abaqus`, `slurm`, `ndp` or `paraview` beyond FV1.

## Current state

Read at the base and measured on Linux with two cores, no GPU and no display.

**trame-slicer 2.1.1.**

- `pip install "trame-slicer[standalone]==2.1.1"` gives Slicer's core as wheels (`slicer-core`) for Linux x86-64, Windows x64 and macOS ARM, Python 3.10 to 3.13. The install is about 830 MB. Upstream CI runs on Ubuntu only.
- With `DISPLAY` unset VTK picks an EGL window on a software renderer. `trame_slicer.app.segmentation_app.SegmentationApp` is ready in 1.3 to 1.5 s. A 512³ volume loads in 1.3 s and a 768³ one (0.91 GB) in 4.3 s.
- The four views stream as JPEG over one websocket at 54 frames a second for slices and 38 for 3D, about 10 KB a frame. The trame server renders and encodes, and the page only displays and sends events.
- Effects present: paint, erase, scissors, draw, logical operators, threshold, islands, smoothing, intensity mask, undo and redo. Absent, against desktop Slicer: grow from seeds, fill between slices, margin, hollow, level tracing, mask volume. `slicer.util` is present. `slicer.app` and `slicer.mrmlScene` are not.
- The threshold effect peaks at 3.4 times the volume's size in memory. Thresholding a 0.91 GB volume on a 7 GB machine was killed by the system.
- A volume loaded without clearing the scene first leaves the paint tool unattached. `scene.Clear()` then load is the app's own order and works.
- Scene changes made outside `with server.state:` do not reach the page.
- `editor.active_segmentation.group_undo_commands(...)` makes a group of changes one undo step. `editor.segmentation_modified` fires on each change.
- `editor.get_segment_labelmap(id, as_numpy_array=True)` returns the array in k, j, i order. The same call without the flag returns a `vtkOrientedImageData` with the spacing. A segment made with the threshold effect equals a NumPy threshold voxel for voxel once the axes are reversed.
- Writing and reloading a segmentation file keeps voxels and loses segment names and empty segments. `io_manager.save_scene` to `.mrb` and `load_scene` restores both (29.6 MB at 256³).
- Slicer's core loads an NRRD volume written by `pynrrd`.
- Routes added to the wslink aiohttp application in `on_server_bind`, with a bearer-token middleware, work beside the trame application. trame's client probes `POST /paraview/` and needs JSON `null` back or the page stays on "Loading".
- The two spike files in the project ran all of the above: `open_view` returned in 3.2 s including engine start, the service answered 401 without the token, a script sent through MCP changed an idle browser's page, and a person's 34,632 painted voxels were read by the next script.

**clio-kit.** `mcp-servers/paraview` is the model: an MCP half over stdio, a node half running trame behind a token guard, the result key `ai.iowarp.clio/service` carrying port and token, and a view page that frames the service. `mcp-servers/slicer` is the 3D printing slicer, so that name is taken.

**clio-relay 2.0.1.** One MCP server with the verbs `describe`, `run`, `exec`, `files` and `serve`. `serve` starts a long-running process on a site and forwards its ports to `127.0.0.1` on the desktop. A site reached over ssh forwards over a connection relay holds itself. Adapters: `ssh`, `worker`, `globus`, `iri`, `sky`, `tapis`. jarvis-cd has the branch `relay_ready`.

**clio-jarvis.** `pvserver` is a service package: `start` launches a supervisor that runs the server bound to loopback and reports starting, ready, stopping and stopped with the node and port as its endpoint. The package contract's install methods are `spack`, `pip` (a venv), `conda` and `container`, installed by `jarvis ppl install`. pip and conda are refused only where they would bring in an MPI.

**The marketplace.** `manufacturing` is a plugin of kind `pack` with six method members. The Factorio agent's plugins are the science base plus `manufacturing`, `abaqus`, `morphorm`, `slurm` and `factorio`. `abaqus/skills/abaqus-visualization/scripts/fea_glb.py` reads a flat `.inp` and writes the `clio.fea-mesh.v1` file the 3D view reads, with a cells export for thresholding. It refuses an `.inp` with `*Part` and `*Instance`. It reads a CalculiX deck unchanged. Only `odb_to_glb.py`, which needs Abaqus's own interpreter, reads results.

**gact-tui.** `clio.mesh-viewport.v1` reads `clio.fea-mesh.v1`, colours by node or cell fields and thresholds whole cells. It has no cut plane. Its reader parsed a 62 MB cells export of 343,614 elements in 0.35 s. `clio.raster-viewport.v1` draws one variable of a NetCDF or zipped Zarr store, with `selection` choosing the frame of the leading dimension. It has no second layer.

**fTetWild** (`pytetwild` 0.4.2, MPL 2.0, wheels for the three systems), on a generated 256³ block at 0.02 mm whose surface has 387 closed cavities and whose material volume is 56.371 mm³.

- With `edge_length_fac` 0.05 and `optimize` on, meshing took 235 s and 0.62 GB and gave 343,614 tetrahedra, a volume error of +0.05% and no element under 0.1 scaled Jacobian.
- Every tetrahedron it returned needed its node order reversed for a positive volume.
- It returned 388 cavities. Two touching pores had their neck closed, within its surface tolerance.
- A linear static pull of 1% on that mesh in CalculiX took 20 s on one core and gave a reaction force of 16.80 kN.

**CalculiX.** Its parallelism is threads on one machine. conda-forge packages `calculix` (2.24 when stage 1 ran; the plan was written against 2.23) for Linux, Windows and macOS. A linear static solve of 371,666 nodes took 323 s on one core.

**Simpleware.** A licensed desktop program from Synopsys. ScanIP has a scripting API in Python and C# (`from scanip_api import *`), records macros as scripts, and can run a fixed workflow from the command line with no GUI. Synopsys documents no web interface. CHPC provides it with `module load simpleware`. The command for a run with no GUI and the API reference are in the install on CHPC.

**The Utah sample.** One sample with every step of the group's present workflow, at `https://gofile.me/6XlXL/WZbB4tM2j`, a Synology share. More samples follow.

| Step | Program | In the sample |
| --- | --- | --- |
| Scan | XCT | `RawImages_VerticalHighRes` |
| Segmentation | Dragonfly | A folder of segmented images (label values, so they look black in a viewer), the session file, `xlsx` measurements |
| Mesh | Simpleware | An `.inp`, and the session file |
| Analysis | Abaqus | Nothing yet. The aim is a material model with voids, and the loading is free |

The group also holds many raw scans that have not been through these steps.

**Public data.**

| Dataset | What it holds |
| --- | --- |
| NIST simulated XCT with ground truth, `doi:10.18434/mds2-2846` | A simulated cylinder with randomly placed spherical pores whose true positions are known |
| NIST CoCr AM XCT, `doi:10.18434/M32162` | Five cobalt-chrome samples built with varying scan speed and hatch spacing, as 16-bit slices in a `raw` and a `segmented` folder. One sample is 900 slices of 980 by 1010 voxels at 2.45 µm, about 1.8 GB |

## Design: the pack and Factorio

**AB1. The pack.** `plugins/as-built` in clio-agent-marketplace, kind `pack`, members `ct-volumes`, `slicer3d`, `ftetwild`. Its description: "Examine a part as it was built from its CT scan: read the volume, segment it, measure the pores, mesh it and hand it to a solver."

**AB2. Factorio.** In stage 1 the Factorio agent's plugin list gains `as-built` and `ndp`. `plugins/factorio/plugin.json` does not require them: removing a requirement in a session also removes the plugin that requires it, so a requirement would take Factorio's own plugin away when a person removes `ndp` (XQ13). In stage 3 it gains `simpleware`. It never gains `ct-prepass` or `calculix`.

**AB3. Where the scan comes from.** The chain takes a volume file from the workspace, whatever source put it there. The build record Q4 needs is a file beside the scan. When it is absent the agent asks the person and does not infer it.

**AB4. The method stays where it is.** `fea-methods` gains one skill, `image-based-fe`: when pores are meshed explicitly, how to choose element size against voxel size, checking a mesh against its segmentation by volume and cavity count, and that a mesher with a surface tolerance can close a thin neck. It names no program.

## Design: ct-volumes

**CT1. The plugin.** `plugins/ct-volumes`, an L2 format plugin for reconstructed CT volumes: image stacks, NRRD and HDF5, for both grey-value scans and label stacks. It is the entry point for any CT work and depends on no segmenter.

**CT2. The label volume.** One file is the handoff between every step: an NRRD volume of integer labels in x, y, z order, with the voxel spacing and origin in its header and the segment names in a `segments` header field. Every segmenter writes it. `pore-statistics` and every mesher read it. A segmentation that arrives in another form, such as a folder of segmented images, is converted to it by `read-ct-volume`.

**CT3. Skills.**

| Skill | What it covers |
| --- | --- |
| `read-ct-volume` | Voxel size, bit depth, axis order and size in memory before loading. Cropping and downsampling with the factor recorded. Converting a label stack to the label volume |
| `segment-ct-volume` | What a segmentation must deliver (CT2) and which enabled segmenter to use. A segmenter a person can see and correct is preferred for scientific work |
| `pore-statistics` | From a label volume: void fraction, count, equivalent diameter, sphericity, distance to the surface, nearest-neighbour clustering, and the same numbers one threshold step either side. It writes a table and the charts |
| `run-many-scans` | A segmentation a person accepted on one scan is kept as a recipe: the scripts and values that produced it. The recipe is applied to other scans, as jobs when they are on a site, each returning its label volume and statistics. Scans whose numbers stand apart from the rest are listed for a person to open |

## Design: slicer3d

**SL1. Name and place.** `mcp-servers/slicer3d` in clio-kit, shown as "3D Slicer".

```yaml
- id: slicer3d
  name: 3D Slicer
  logo: slicer3d.svg
  description: Segment CT and other volumes in 3D Slicer in a tab, with the agent working on the same scene
  server:
    command: clio-kit
    args: [mcp-server, slicer3d]
  plugin: slicer3d
```

**SL2. Two halves.** The MCP half speaks MCP over stdio and installs from wheels with `fastmcp[tasks]` and `platformdirs`. The engine is one process running trame-slicer's `SegmentationApp`, pinned to trame-slicer 2.1.1 and slicer-core 5.11.0.6. The engine holds the scene, renders, and serves the trame application.

**SL3. Start or attach.** The MCP half takes the first of these that applies and reports which in `view_status`:

| Case | What it does |
| --- | --- |
| A call names a running engine's endpoint record (`engine`, SR2) | Takes the record into its own folder, attaches, and keeps that engine until another record is named |
| A running engine's endpoint is given to the server itself (a record in its state folder or its environment) | Attaches to it and starts nothing |
| Otherwise | Starts an engine on this machine |

**SL4. The local engine's environment is made on first use.** Enabling the connector installs nothing heavy. The first tool that needs a local engine creates the environment with `uv` under the server's cache folder (the host's cache folder when it sets `CLIO_KIT_CACHE_DIR`) and reports progress on the call. The call is not a task: CLIO takes a view and its service from the result of the call that opens it, and a task's first result is a receipt. On a system without slicer-core wheels the tool says which systems are supported.

**SL5. The engine's service.** It binds loopback on a free port. A local engine gets its token over stdin, never on the command line. An aiohttp middleware on the wslink application refuses every request without the bearer token. Routes: `/clio/health`, `/clio/command`, `/clio/revision`, and `POST /paraview/` answering JSON `null`. The engine runs with `DISPLAY` removed from its environment, and its output goes to files, so nothing but MCP reaches the MCP half's stdout.

**SL6. One engine, one scene.** An MCP half has one engine and one scene. Two tabs on it show the same scene. A local engine lives as long as the server.

**SL7. Loading.** A volume is loaded by clearing the scene and then loading, inside the state context. The server never creates a second segmentation node.

**SL8. Memory is reported, not enforced.** Before loading, `open_view` compares the volume's expected peak with free memory. When it does not fit, it returns both numbers and the alternatives (a remote node, a crop, a downsampled copy) and loads only when called again with `confirm_memory`. When the engine dies the next call returns `engine_gone` with the exit code, and the call after that starts or reattaches.

**SL9. Saving and reopening.** The scene is saved as `.mrb` in the session's folder after the last change and when `save_scene` is called. The opening call carries the volume path and the scene path, so a replay (MA19) restores segments with their names. The segmentation file is not used for this, because it loses the names.

**SL10. Tools.**

| Tool | Visible to | What it does |
| --- | --- | --- |
| `open_view(path, engine?)` | model, bound to the view | Starts or attaches, loads the volume, returns dimensions, spacing and the service key. A volume is NRRD, NIfTI, MetaImage or DICOM; a folder of slice images is refused with what to do (`read-ct-volume` converts it) |
| `run_slicer_script(code)` | model | SP1 |
| `export_label_volume(path, engine?)` | model | Writes the segments as the label volume of CT2, with axes reversed to x, y, z |
| `save_scene()` | model and app | SL9. Returns the path |
| `capture(view)` | model | A PNG of one of the four views as it is now |
| `view_status(since)` | app only | Returns when the scene's revision passes `since`: segment names, voxel counts, where the engine runs |

**SV1. The view is a wrapper page.** `ui://slicer3d/view` is one small HTML page the MCP half hands to CLIO. It holds no Slicer and no trame. It frames the trame application the engine serves, through CLIO's service route (MA23), which adds the token. The wrapper is the part that speaks to CLIO: it asks for fullscreen on open and reports context (SV2). It loads nothing from the network.

**SV2. Reported context.** The engine observes `segmentation_modified` and raises a revision. The wrapper waits on `view_status` and reports through `ui/update-model-context`, at most ten times a second per key: `segments`, `volume` and `revision`. Per MA8 the agent's next turn carries it.

**SV3. The trame application is Kitware's.** It is used as shipped. Changes are made upstream or in a pinned patch recorded in the ledger.

**SP1. One free script tool.** `run_slicer_script` runs Python in the engine with these names: `app`, `editor`, `scene`, `np` and `open_volume`. It runs inside the state context and as one undo group, so the person undoes a whole script with one step. A script that raises is undone and returns `script_error` with the last three frames. The engine also runs a script with no view attached, which is how a recipe runs as a job (CT3).

**SP2. The plugin.** `plugins/slicer3d` follows the connector and requires `ct-volumes`.

| Skill | What it covers |
| --- | --- |
| `slicer-segmentation` | The calls that exist in Slicer's core: segments, the threshold, islands, smoothing and logical effects, the undo stack, reading a segment as an array. It says which desktop snippets do not apply and which effects are absent. It carries SP3 |
| `segment-with-a-person` | Open the view when a segmentation starts. Propose a threshold from the histogram, apply it as one script, ask the person to correct, read back what changed, and report the void fraction at the chosen threshold and one step either side. When the person accepts, export the label volume and keep the recipe |

**SP3. Memory guidance, in the skill.** "Segmenting a volume peaks at about 3.5 times its size in memory. Before opening a large scan, compare that figure with the machine's free memory and tell the person both numbers. If it does not fit, recommend running Slicer on a remote node through the `slicer3d` package, and offer a cropped or downsampled copy as the local alternative."

## Design: Slicer on a remote node

**SR1. A service package in clio-jarvis.** `clio_jarvis/slicer3d`, built the way `pvserver` is. `start` launches a supervisor that runs the engine bound to loopback on the node, with no display, and reports starting, ready, stopping and stopped with the node and port as the endpoint. `stop` lets the engine save its scene before it exits. The package declares install method `pip` with the pinned trame-slicer and slicer-core versions as its query, so `jarvis ppl install` builds the venv on the site. Stage 1 builds it and runs it with jarvis-cd on the session's node. Stage 2 runs it on Ares. The install adds no system libraries: on nodes with no `libEGL.so.1` the package's `renderer_dir` names a directory the site keeps that holds one (a conda environment with Mesa), and a start with none fails with cause `no_renderer`.

**SR2. The desktop attaches through relay.** Relay's `serve` runs the package and forwards the engine's port to loopback on the desktop. The package writes that loopback address (relay names it in the service's environment) and the token into its endpoint record on the site. The agent brings the record to the desktop with relay's `files` `download`, which returns only metadata, and names the downloaded file as `engine` in `open_view`; the MCP half takes the record in, removes the downloaded file and attaches (SL3). A call that names `engine` declares its paths as the engine's machine's. The trame application in the tab is served from the node, so rendering happens beside the data and only frames and events cross the link.

**SR3. The secret.** The package generates the engine's token on the node and reports it only as protected endpoint data, as RL22 requires. It reaches the browser only inside a tool result's UI data.

**SR4. Paths are the site's.** With a remote engine, `open_view` and `export_label_volume` take paths on the site's filesystem. The scan is not copied to the desktop.

**SR5. Jobs on a site.** `mesh-from-segmentation` and a recipe run (CT3) run unchanged as batch jobs on the site. Their skills say to submit them as jobs when the data is on a site.

## Design: the mesher

**ME1. The plugin.** `plugins/ftetwild`, one skill, `mesh-from-segmentation`, with one script run with `pytetwild`, `scikit-image`, `pynrrd` and `numpy`. No server. It requires `ct-volumes`.

**ME2. What the script does.** A label volume in. Marching cubes gives the surface. `pytetwild.tetrahedralize` fills it. Node order is fixed so every volume is positive. It writes a `.vtu` and a flat `.inp` with `*NODE` and `*ELEMENT, TYPE=C3D4`. Element size is a parameter, chosen with `image-based-fe`.

**ME3. What it reports.** Mesh volume against voxel count times voxel volume, cavity count against the closed pores in the labels with each difference located, the lowest scaled Jacobian, element count, time and peak memory. The agent reads these against the suggested values and tells the person what they mean. The run fails only when an element has no positive volume, because no solver can use that mesh.

## Design: the FE mesh view and the load case

**FV1. One exporter, in `visuals`.** `fea_glb.py` and `render_view.py` move to a new skill, `visuals/skills/fe-mesh-view`. `abaqus-visualization` keeps `odb_to_glb.py`, which takes the exporter's path as an argument, and `abaqus` requires `visuals`. The old copies are deleted.

**FV2. It reads any mesher's `.inp`.** In stage 2 the exporter reads the `.inp` in the Utah sample as it is. If that file uses `*Part` and `*Instance`, the reader is extended to flatten it.

**FV3. The load case is shown.** The exporter reads the deck's node sets, `*BOUNDARY` and load keywords and writes a `SETUP` node field (free, held, loaded). The skill shows it in the 3D view beside the material and load values as text, before any solve.

**FV4. A cut is a threshold.** Cells exports carry `X`, `Y` and `Z` cell fields holding each element's centre, so a cut through the part is a threshold on one of them. The viewport is not changed.

**FV5. The load case.** The material, the supports and the load come from the person or the build record, following `fea-methods/boundary-conditions`. When no objective is given, the agent proposes a simple load case, states it with its reasons, shows it (FV3) and proceeds.

## Design: simpleware

Built in stage 3, where the program and its reference are.

**SW1. The plugin.** `plugins/simpleware`, an L2 program plugin for a site where the person has Simpleware. Its capabilities fragment says it is a licensed program the person brings. It has no server and no view.

**SW2. One skill, `simpleware-mesh`.** It writes a `scanip_api` script that imports the label volume, builds the mesh and exports a flat `.inp`, and runs ScanIP from the command line with no GUI as a job on the site. The session reads the command and the API from the install on CHPC and records them in the ledger. The skill reads how the group's own session file sets up the mesh and uses the same settings unless the person changes them.

**SW3. Either mesher, same file.** `ftetwild` and `simpleware` both take the label volume and both write a flat `.inp`. The agent uses the one the person names. With no instruction it uses `ftetwild` and says that Simpleware is available when it is.

## Design: the small-scale plugins

Both are in the store and outside the pack.

**PP1. `ct-prepass`.** A cheap first look in Python with no Slicer: histogram, Otsu or a stated threshold, connected components. Description: "A quick first look at a CT volume in Python, for small volumes or a rough answer. Work a person must see and correct goes to 3D Slicer." It writes the label volume of CT2 and requires `ct-volumes`.

**PP2. Its slice view is A2UI.** It writes the volume and labels to one zipped Zarr store and shows them in `clio.raster-viewport.v1`, with the slider and the view's `selection` bound to one coordinate path (a write under a nested `values` list did not make the view query again).

**PP3. The raster viewport gains an overlay.** One optional prop, `overlay`: a second integer variable of the same store drawn over the base with a categorical palette and an opacity. It names no domain. It touches three repositories: the prop in clio-schemas, the second variable in clio-agent's raster query, and the drawing, which is the one change in gact-tui.

**CX1. `calculix`, and its label.**

- `plugin.json` description: "CalculiX for small local checks only: a license-free solve of a small finite-element model on one machine. Not for production analyses. Real parts and real material behaviour go to Abaqus on a cluster." Keywords include `small-scale` and `local-check`.
- Skill `calculix-small-check`, titled "Run a Small Local Check With CalculiX". Description: "Use when a small finite-element model needs a quick solve on this machine and no licensed solver is reachable, or to check a mesh and deck before a cluster run. Not for full-part or nonlinear production studies."
- Capabilities fragment: "CalculiX is a small-scale solver this agent can run locally, on one machine only. Larger studies go to `abaqus` through `slurm`."

**CX2. An estimate before the solve.** The script counts nodes, reads the step and the machine's cores and memory, and gives an expected time and memory from the reference figures in its skill. The agent tells the person. When the estimate is large it recommends `abaqus` through `slurm`. The solve runs when the person says so.

**CX3. Install and results.** `ccx` comes from conda-forge into the skill's own environment with micromamba. `ccx_to_glb.py` reads the `.dat` output, computes von Mises stress per element and writes the view file through FV1's exporter. CalculiX's own pre-processor is not installed.

## Decisions the sessions take as given

Record each in the ledger.

| Question | Decision |
| --- | --- |
| The pack's name | `as-built` |
| The Slicer server's id | `slicer3d` |
| The label volume | NRRD, x, y, z order, spacing and segment names in the header |
| Local engine environment | Made with `uv` on first use, under the server's cache folder |
| Remote engine environment | The clio-jarvis package's `pip` install |
| Context report rate | Ten a second per key |
| Stream encoding | JPEG, trame-slicer's default |

## Suggested values

These are parameters. Each skill states the value as a suggestion with its origin, and the person or the agent changes it. None is a limit (rule 1).

| Value | Suggestion | Where it comes from |
| --- | --- | --- |
| Slicer's peak memory | 3.5 times the volume's size | 3.4 measured on the threshold effect |
| Scene autosave | 30 seconds after the last change | A 256³ scene is 29.6 MB |
| fTetWild `edge_length_fac` | 0.05 | One run on the 256³ block |
| Mesh volume difference worth a second look | 0.5% | Ten times the 0.05% measured |
| CalculiX reference timings | 20 s at 73,312 nodes, 323 s at 371,666 nodes, one core, linear static | The runs above |

## What each session sets up

- **Stage 1:** `uv`, Node and pnpm, Chromium for the UI checks, micromamba for `ccx`, jarvis-cd at `relay_ready`. The engine environments are created by the code under test.
- **Stage 2:** clio-relay 2.0.1 with Ares as a site. The Utah sample is fetched onto Ares from its share by a script that uses Synology's sharing API, and the working call is recorded in the ledger. The NIST CoCr set is downloaded onto Ares.
- **Stage 3:** clio-relay with CHPC as a site. `module load simpleware` and `module load abaqus` on CHPC.

## What the ledger records

One section per stage, each with:

- The base refs of every repository and the pinned versions of trame-slicer, slicer-core, trame-rca and `pytetwild`.
- Every decision taken and every scenario's evidence.
- Engine start time, first-frame time and install size where the engine ran.
- Any patch carried on trame-slicer, with the upstream issue.
- Meshing time and peak memory for every dataset meshed.
- What the next stage needs to know.

Stage 1 also records the source and terms of the Slicer logo and every reference to the old exporter path removed. Stage 2 records the layout and formats of the Utah sample. Stage 3 records the ScanIP command, the API calls used and the mesh settings read from the group's session file.

## Qualification

Run focused tests and `ruff` on touched paths while working. Then run the stage's scenarios against a freshly restarted stack, driving the real UI, and record each with commands and the screenshots read. Nothing in the stage being implemented may be blocked. A failing scenario is fixed, not deferred.

### Stage 1: generated data, on the session's node

Data: a generator the session writes for a block with seeded pores and a known mask, at 256³ and 512³, and the NIST simulated set.

A clio-kit workflow is written to run XQ1 to XQ12 on `ubuntu-latest`, `windows-latest` and `macos-14`. Stage 1 makes it pass on Linux. The other two are stage 4.

| ID | Scenario | Passes when |
| --- | --- | --- |
| XQ1 | Enable the connector on a clean machine | It is ready and lists its tools. Nothing heavy was installed |
| XQ2 | First `open_view` | The environment is created with progress reported on the call (SL4), the engine starts with no window, and the result carries the service key |
| XQ3 | Request the service without the token | 401 |
| XQ4 | Connect a browser through the service route | Four views draw and a slice scroll streams frames |
| XQ5 | `run_slicer_script` thresholds the block | The voxel count equals the generator's mask, and the open page shows the segment |
| XQ6 | Paint in the page, then read from a script | The script reads the painted voxels |
| XQ7 | Undo once after XQ5 | The whole script's change is gone |
| XQ8 | A script that raises | `script_error`, and the scene is as before |
| XQ9 | Kill the engine | `engine_gone`, then a fresh engine on the next call |
| XQ10 | Open a volume whose peak exceeds free memory | Both numbers and the alternatives come back. With `confirm_memory` it loads |
| XQ11 | Close the tab and reopen it. Restart CLIO and open the session | The segments return with their names |
| XQ12 | `export_label_volume`, then read it with `pynrrd` | Equal voxel for voxel to the generator's mask in x, y, z order, with spacing and segment names |
| XQ13 | Q1 in Factorio: "How much porosity is in this scan" on the block as a local file, with `ndp` removed from the agent | The view opens, the agent proposes and applies a threshold, and the void fraction matches the mask. No program was named in the request |
| XQ14 | The person erases part of a segment, then asks "and now" | The agent's number changes to match |
| XQ15 | Q1 and Q2 on the NIST simulated set | Void fraction, pore count and size distribution match its ground truth |
| XQ16 | Q3 on the block: mesh it and show the load case the agent proposes | The mesh report is read out to the person, and held and loaded faces are coloured before any solve |
| XQ17 | A mesh whose volume differs by more than the suggested value | The agent reports it and what it means, and the chain continues when the person says so |
| XQ18 | Threshold a stress field, then cut on `X` | Each shows the interior in the 3D view |
| XQ19 | Read Factorio's resolved plugin list | It has `as-built` and `ndp`, and neither `ct-prepass` nor `calculix` |
| XQ20 | Search this plan's plugins for a data source's name, and clio-agent and gact-tui for Slicer, trame and the tool names | None, outside `catalogs/connectors/`. In clio-agent and gact-tui the search is over Python and TypeScript (rule 8), since this plan and its ledger name the programs. In the plugins a data source's name appears only in each plugin's lint denylist and where Factorio lists `ndp` |
| XQ21 | `abaqus-visualization` after the exporter's move | Its own tests pass from the new path |
| XQ22 | Read `ct-prepass` and `calculix` in the store and the skill list | Each says small-scale in its first sentence |
| XQ23 | `ct-prepass` on the block in the standard agent | The slice view shows the volume with the labels over it and the slider moves through slices |
| XQ24 | `calculix` on the block's mesh, then on a mesh with a large estimate | The first solves and the stress view opens. The second reports the estimate, recommends the cluster, and runs when confirmed |
| XQ25 | The clio-jarvis `slicer3d` package on the session's node: install, start, attach the MCP half to its endpoint, run XQ5, stop | The venv is built with method `pip`, the engine reports ready, the script runs, and the scene is saved on stop |
| XQ26 | `run-many-scans`: a recipe accepted on one generated block, applied to four others with different seeds | Four label volumes and statistics come back and match their masks |

### Stage 2: real scans, on Ares

Data: the Utah sample and the NIST CoCr set, both on Ares.

| ID | Scenario | Passes when |
| --- | --- | --- |
| XQ27 | Fetch the Utah sample onto Ares from its share | Every file is on Ares, and the layout is in the ledger |
| XQ28 | `jarvis ppl install` for the `slicer3d` package on Ares | The venv is built by jarvis-cd with method `pip` |
| XQ29 | `serve` the package through relay and open the Utah scan | `view_status` reports the remote engine. The view draws in the local tab. The scan was not copied |
| XQ30 | XQ5 and XQ6 against the remote engine | Both pass |
| XQ31 | Read the transcript, the task status and the logs after XQ29 | The token is in none of them |
| XQ32 | Drop the link to Ares and restore it | The view resumes with its segments |
| XQ33 | Stop the service | The scene file is written on the site and the task result lists it |
| XQ34 | Ask to open the Utah scan on the desktop | The agent reports both memory numbers and recommends the remote node |
| XQ35 | Q1 and Q2 on the Utah scan, with a person correcting in the tab | The void fraction and pore statistics are reported beside the sample's `xlsx` values, and the label volume beside the sample's segmented images, with the differences shown |
| XQ36 | Q3 on the Utah scan: mesh with `ftetwild` as a job, and open the sample's own `.inp` in the 3D view | The mesh report is given beside the same measures of the sample's `.inp`: volume, element count, cavities. Both draw |
| XQ37 | `run-many-scans`: the recipe accepted on one CoCr sample, applied to the other four as jobs | Four label volumes and statistics come back, reported beside NIST's own segmentation, and any sample that stands apart is listed |
| XQ38 | Q4 on the five CoCr samples | The finding relates porosity to each sample's scan speed and hatch spacing and cites the statistics |

### Stage 3: the Utah scans, on CHPC

Run with a person from the group.

| ID | Scenario | Passes when |
| --- | --- | --- |
| XQ39 | Q1 and Q2 on a Utah scan with Slicer served on CHPC | The scientist accepts the segmentation in the tab |
| XQ40 | Q3 with `ftetwild`, solved in Abaqus through Slurm with the load case the agent proposes | The solve completes and the stress view opens |
| XQ41 | Q3 with `simpleware-mesh` as a job | ScanIP runs with no window, and its `.inp` goes through XQ40 unchanged. Factorio's plugin list has `simpleware` |
| XQ42 | `run-many-scans` over the group's unprocessed scans | Each returns its label volume and statistics, and the scientist opens the ones listed |
| XQ43 | Q4 across those scans | The finding cites the build records and the statistics |

### Stage 4: Windows and macOS

XQ1 to XQ12 on Windows x64 and macOS ARM, and the clio-kit workflow green on all three systems.

## Done

A stage is done when:

1. Every decision that belongs to it is implemented. In stage 1 the old exporter copies in `abaqus-visualization` are gone.
2. Every scenario of the stage passes against a freshly restarted stack, each shown with commands and the screenshots read.
3. The ledger's section for the stage holds every decision with its evidence and what the next stage needs to know.
4. The branches are pushed in every repository the stage touched, with draft PRs that carry a summary and the evidence.

The plan is done when stage 4 is, and the site's user guide has a page on examining a scanned part in CLIO, including running Slicer on a remote node and running many scans.

## Working conventions

- Use the branch the session is set up to push to, with the same name in every repository, and write it in the ledger. A later stage continues on the branches the earlier stage pushed.
- Small Conventional Commits, with test evidence in each PR description.
- Keep runtime state in `.cloud-run/`. Stop the stack and every engine, local and on a site, when you finish a work block.
