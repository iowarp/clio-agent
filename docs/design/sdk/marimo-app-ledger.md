# marimo app view ledger: app mode, the layout skill, export and app presentation

Rows follow the plan "marimo notebooks as apps in CLIO: implementation plan"
(`plans/marimo-app-view-plan.md` in the handoff folder, kept outside the repositories).
Status values are the ones [acceptance-ledger.md](acceptance-ledger.md) defines
(`passed (live)`, `tests only`, `static`, `done`, `open`, `blocked`).

Decisions use the prefix `MR`, qualification scenarios `MQ`.

**Branch.** `claude/pensive-carson-bs4jtd-marimo` in clio-agent, gact-tui and
clio-agent-marketplace, cut from the integration branch `claude/pensive-carson-bs4jtd`.

**Start.** clio-agent `36e8db76` (`develop` `554c7f55` plus the submodule pins), gact-tui
`5ee0b518`, clio-agent-marketplace `f4ddb9c` (a merge whose tree is `develop` `75628fe`).

**The plan's base against the start.** The plan was written at clio-agent `ad7d5770`,
gact-tui `d583776` and marketplace `1b4f141`. `git diff --stat` between each of those and the
start is empty for `src/clio_agent/gact/browser/`, for `browser-frame.tsx`,
`html-in-browser.tsx` and `use-open-file-in-browser.ts`, and for `plugins/marimo` (still
version 1.0.2). gact-tui's `develop` moved four commits past the `1c528ba` the brief read;
none of them touches those three files. The plan's Current state section describes the code
this work starts from.

**marimo.** 0.26.1, which `uv run --no-project --with "marimo>=0.21.1" marimo --version`
resolves on 18 December 2026, on Python 3.14.6. It is the version the plan was written
against.

**Stack.** Originally started on the cloud stack (ports 8787/5173/8790–8791, provider
`claude_code`, model `claude-sonnet-5-5`). Continued on Windows in an isolated workspace
under `D:\scratch-verif-marimo\` (zero `C:` state; ports: agent `18811`, UI `18812`,
fixture `18813` / TLS `18814`, marimo servers `18815–18819`, `CLIO_CORE_PORT=28811`),
provider `copilot`, model `gpt-6.2-sol`, with `GH_TOKEN` seeded via `StorageAuth` into the
OS store. The marketplace the agent loads is the `external/clio-agent-marketplace` checkout
on this branch. Evidence is committed under
`docs/design/evidence/marimo-app-2026-12/<row id>/`; the step files that drive the UI are in
its `checks/` folder and the fixture's generator in `fixture/`.

**This machine.**
- **Windows verification rule (coordinator policy):** No local test suites (`pytest`,
  `pnpm test`, `vitest`, `playwright test`) are run on this machine. Local verification uses
  static checks (`ruff check`, `ruff format --check`, `mypy`, `pnpm typecheck`, `pnpm lint`,
  `clio-agent plugin check`) plus live proof from MQ1–MQ12 against the running CLIO stack;
  contract suites run in CI at the end.
- **UI build prerequisite:** `pnpm --filter @clio/hdf5-viewer build` must be built once in
  `external/gact-tui` before building the web bundle (`CLIO_REVIEW_FIXTURES=1 pnpm --dir
  external\gact-tui\web build`).
- *(Earlier cloud session note: Chromium needed `/root/.ccr/ca-bundle.crt` added to
  `$HOME/.pki/nssdb` via `certutil` so WebAssembly exports could reach PyPI hosts through
  the egress gateway.)*

## Where this stands

Updated 20 December 2026 (HiDPI shared-browser rendering across every page at the viewer's
`devicePixelRatio` — `BrowserLiveView` reports `scale` immediately on connect and on resize/DPI
changes, `BrowserService` launches at `device_scale_factor = 2.0`, and `gact/browser/live.py`
applies CDP `Emulation.setDeviceMetricsOverride`, streams smooth motion JPEGs up to `2560px` at
quality `85`, and upgrades settled frames to full device-pixel lossless PNGs via
`Page.captureScreenshot` with compositor-echo suppression — proven live at 100% panel width on
`Exoplanet Explorer` at `2678 × 1620` physical pixels for a `1339 × 810` CSS view (`dpr: 2`), on
top of shared transcript/browser UI fixes on `sess_7df399d96c4a` without adding turns, Altair
chart legend contrast & major-only log gridlines in `clio_marimo_theme.py`, duplicate right-panel
tab fix, clean single-turn `MQ13` rerun on frozen skill prose `e7cd8cf`, built-in file-reader
provenance fix, clean live rerun of `MQ1`–`MQ6`, `MQ9`, `MQ10`, `MQ12`, plugin-neutral CLIO theme
bridge, and recaptured site + `guide` plugin docs).

- **Submodule & branch commits tested on `claude/pensive-carson-bs4jtd-marimo`.**
  - `external/clio-agent-marketplace`: `c254386` (`clio_marimo_theme.py` registers and enables
    Altair theme `"clio"` via a `marimo.kernel.lifespan` entry point in `marimo.toml`
    `[runtime] pythonpath` using declarative Vega-Lite theme `config` only — zero Altair
    monkey-patching — with `axisQuantitative.tickCount = 5`, `axis.gridOpacity` conditioned on
    non-empty tick labels, visible `0.40`-alpha midtone major gridlines, high-contrast legend
    swatches, transparent chart background, and CLIO typography & category palette across dark
    and light modes, picked up by existing running notebooks on page reload; skill `.md` prose
    untouched from `e7cd8cf`).
  - `external/gact-tui`: `7c468aebc` (`BrowserLiveView` reports `window.devicePixelRatio` as
    `scale` in `{ type: "resize", width, height, scale }` immediately on mount and on container
    resize or `matchMedia("(resolution: ...dppx)")` DPI changes, and `openBrowserLive` queues
    early messages sent during `WebSocket.CONNECTING`; on top of `8219f171c` settled
    `ConversationActivityLane` folding, `4px` spacing after `PluginChangeInjection`, clickable
    plugin links in `"Plugins changed"`, shared 30 px `ReplyChip` for opened browser tabs, and
    loopback `launch_url` preservation; plus `29a977c1e` closed browser-tab pruning and
    `d43deaa40` / `79c3a7bd8` `HostThemePublisher` + `browser_screenshot` `width=` showcase).
  - `clio-agent`: general HiDPI shared-browser rendering across `gact/browser/live.py`,
    `service.py`, and `settings.py` (`browser.device_scale_factor = 2.0`,
    `browser.frame_width = 2560`, `browser.frame_quality = 85`, per-page CDP
    `Emulation.setDeviceMetricsOverride` matching the viewer's `scale` bounded to `4096px`,
    `window` `'resize'` notification when `scale` changes so `<canvas>` charts re-rasterize, and
    lossless full-DPR `Page.captureScreenshot` settle upgrade `140ms` after `page.screencast`
    motion stops with byte-exact compositor readback echo suppression), on top of `d29bb41c1`
    unified localhost app-token policy, `e4f17b580` (`shell_bash(background=True)` settles tool
    rows on launch and drops the oversized `MQ13/export.html` from git), `c5f635462` (built-in
    file-reader provenance), `113348767` (plugin-neutral `/v1/host/theme` + `CLIO_THEME_FILE`),
    and `768670082` (Windows home-state overlay).
- **Plugin-neutral CLIO theme bridge (`MQ1`, `MQ2`, `MQ5`, `MQ6`, `MQ13`).**
  - `gact-tui` publishes resolved CLIO CSS design tokens (`mode`, `bg`, `surface`, `text`,
    `accent`, `--font-sans`, `--font-serif`, `--font-mono`, radii, borders) via
    `POST /v1/host/theme` (`runtime/theme_tokens.py` -> `CLIO_THEME_FILE`), and `BrowserService`
    applies `emulate_media(color_scheme=...)` live to open shared-browser contexts whenever the
    person switches CLIO between Dark and Light.
  - `plugins/marimo/skills/use-marimo/scripts/clio_marimo_theme.py` reads `CLIO_THEME_FILE` and
    writes `theme = "system"` plus CSS `light-dark(...)` custom properties into `.marimo.toml`
    and `clio-marimo.css`, so marimo apps, `marimo edit`, and HTML-WASM exports open in CLIO's
    colors and typography on startup and follow live Dark <-> Light switches in place without
    restarting marimo (`MQ1/03-live-light-theme-switch-1440x900.png`,
    `MQ13/06-systems-trappist1-light-1440x900.png`,
    `MQ13/07-explore-scatter-light-1440x900.png`). Zero `"marimo"` references exist in
    `clio-agent` or `gact-tui` (`MQ11`).
- **Evidence audit & fixes resolved from clean runs (`sess_f7c6b21b3f75`, `sess_7df399d96c4a`).**
  - **Layout at panel width (`MQ1`):** `build-marimo-app` guides inline controls above/beside
    content rather than `mo.sidebar` overlays that cover ~500–700 px Browser panels; `MQ1` keeps
    controls and the fitted curve + decay rate visible simultaneously at `1440×900` (`532 px`
    panel) and `390×844` (`345 px` panel).
  - **Editor cells (`MQ2`):** `MQ2` shows the live `marimo edit` notebook itself with editable
    Python cells (`MQ2/01`–`03`) open alongside the running app.
  - **Bootstrap agreement (`MQ4`):** `MQ4` captures both genuine in-flight progress
    (`31,771 / 106,750 refits (30%), 66 s elapsed`) and the settled `106,750`-refit (`211 s`)
    state where the assistant reply and the live app agree (`0.1226–0.1275 s⁻¹`, `0` failed).
  - **Distinct folder vs single-file exports (`MQ5`, `MQ6`):** `MQ5` verifies `oscillator-site/`
    over `http://127.0.0.1:18817/` (`Damping 0.02 -> 0.10`, saved bootstrap histogram from
    `public/bootstrap-results.json`); `MQ6` verifies its own `oscillator-decay.html` (`89,159`
    bytes) opened from `file:///D:/scratch-verif-marimo/ws-oscillator/oscillator-decay.html`
    with the `file://` address visible (`MQ6/02`, `MQ6/03`).
  - **Clean single-turn scientific exploration (`MQ13` on frozen `e7cd8cf`):** Because commit
    `fde53c0` updated `build-marimo-app/SKILL.md` with narrow-panel `mo.hstack` guidance, `MQ13`
    was rerun from scratch on the frozen skill set (`e7cd8cf`, zero further skill edits) in a
    fresh workspace (`ws_4db87c95bef2`, containing only `exoplanets.csv`) and fresh session
    (`sess_7df399d96c4a`, `copilot` / `gpt-6.2-sol`, `memory.enabled = false`,
    `memory.session_search = true`) using the exact plain prompt naming zero widgets or tools
    and zero follow-up messages (`2` messages total). `gpt-6.2-sol` offered `marimo`, ran
    `clio_marimo_theme.py`, and built **Exoplanet Explorer** (`exoplanet_explorer.py`, `16,692`
    bytes) with `mo.stat` summary cards (`6,083` planets, `4,518` hosts, `10` discovery
    methods), four tabs (`Explore` with linked Altair brush selection driving `Matching catalog
    rows`, `Compare` with independent Cohort A vs Cohort B step-ECDF curves and quantiles,
    `Planets` inspecting `TRAPPIST-1 e` and siblings, and `Systems` inspecting `TRAPPIST-1`'s
    seven-planet orbital ordering and host directory), all fitting cleanly within panel width on
    the first try with phone controls clear of marimo's `"…"` cell menus (`MQ13/01`–`10`) and
    no unasked calculated-mass provenance banner overfitted into the skill (in the earlier
    review session `sess_648425d73c4b`, asking `"what is the yellow line?"` as the person
    verified that the agent accurately identifies NASA Exoplanet Archive calculated mass–radius
    locus values when asked).
  - **Built-in file-reader provenance contracts (`view_image`, `view_pdf`, `prepare_document`,
    `latex_*`, `browser_act`):** Registered missing built-in file readers in
    `src/clio_agent/gact/artifacts/external_inputs.py` (`_KNOWN_EXTERNAL_READERS` and
    `_NON_CONSUMING_PATH_TOOLS`), added `file_paths` array extraction in
    `src/clio_agent/gact/provenance/normalization.py`, and aligned read-only inspection tier
    sets in `src/clio_agent/gact/provenance/tiers.py`. Verified live in `sess_7df399d96c4a`: all
    `5` `view_image` calls extracted `provenance_inputs` (`evidence: "schema-arg"`), producing
    `0` degraded tool results and green `✓` checkmarks in the UI
    (`MQ13/08-used-tools-clean-view-image-1440x900.png`).
  - **Site & `guide` plugin captures (present tense, zero `"Development build"` notes):**
    `site/src/content/docs/docs/browser.mdx`, `site/src/assets/captures/browser/` (`18`
    captures), `site/src/assets/captures/README.md`, and
    `src/clio_agent/plugins/builtin/guide/` (`node site/scripts/export-docs-markdown.mjs`) show
    every browser app-presentation and marimo capability from the clean runs (`sess_7df399d96c4a`
    showing only the person's original question and CLIO's first app), with zero `"Development
    build"` notes; `astro check`, `astro build` (with `starlight-links-validator`), and local
    rendering on `127.0.0.1:18821` (`1440×900` and `390×844`, `22` images, `0` broken images or
    page errors) all passed.
  - **SHA-256 uniqueness:** All `87` files under `docs/design/evidence/marimo-app-2026-12/` have
    `87` distinct SHA-256 digests (`0` duplicate blobs), and every screenshot was visually
    inspected.
- **Windows sandbox root cause & `768670082` fix.**
  - Commit `768670082` (`fence_container_env.py`, `_fence_site/sitecustomize.py`, `sandbox.py`)
    keeps `USERPROFILE` on the real user profile while redirecting confined Python writes to
    non-excluded dot-folder subpaths under `~` into `CLIO_FENCE_HOME_STATE` without shadowing
    real host files; secret/blocked exclusions come from `read_rules.overlay_excluded_paths()`
    and `report_redaction.secret_locations()`.
  - Codex MXC (`mxc-sdk` `ProcessContainer`) enforces via Windows `processmodel.dll` PSEC path
    modes (`read`/`write`/`deny`/`enumerate`) with no bind-mount, path-redirect, or union-layer
    primitive, so non-Python `~` writers remain read-only while `_fence_site` covers confined
    Python children.
- **Coordinator `plugin_change` harness question answered with evidence.**
  - `src/clio_agent/gact/agents/prompt_basis.py:258-267` and
    `src/clio_agent/gact/plugin_offer.py:480-499` inject both the added plugin's prompt
    fragments and `- {id}: {description}` for every newly added skill on `apply="note"`,
    confirmed live in `sess_f7c6b21b3f75` and `sess_7df399d96c4a`.
- **Open points.**
  - `browser.use` in `plugins/browser` is about 162 tokens against the 150-token fragment
    budget (`clio-agent plugin check` warns; fragment predates and was unchanged by this work).

## The earlier builder's saved work

An earlier session was stopped by a usage limit and saved one unreviewed commit in
clio-agent (`cd5cf7c3`) and one in gact-tui (`73b3967b`). Both were read against the plan
and run through the checks on 18 December, and kept as they were:

- clio-agent: `gact/browser/page_presentation.py` (the rule), `PageRecord.presentation`,
  `browser_open(presentation=)`, the `show-address` route, the page list and live state
  carrying the field, and `tests/test_gact/test_browser_page_presentation.py`. The test
  passes (3 passed), and ruff, ruff format and mypy are clean on `gact/browser`.
- gact-tui: `BrowserFrame`'s app row, `BrowserSurface` reading the presentation and calling
  `showBrowserAddress`, the decoder with its fixture and test, and regenerated catalogs.
  `pnpm typecheck`, `pnpm lint` and the decoder test (4 passed) are clean.

## Changes to the plan's text

The plan says what to do when its text is wrong: keep the intent, change the plan's copy and
record it here. The handoff folder is not pushed, so each passage is given old and new.

**P1. The export is not told apart by `mo.app_meta().mode` (MR8).** Found by running a
notebook that prints the mode in a folder export made with `--mode run` on marimo 0.26.1:
it prints `edit`.

- Old: "The skill has the agent make such a cell read its stored result when
  `mo.app_meta().mode` is not `edit` and the result exists, so one notebook serves both."
- New: "The skill has the agent make such a cell read its stored result when it runs in the
  export and the result exists, so one notebook serves both. The export is told apart by
  `sys.platform == "emscripten"`: in marimo 0.26.1 `mo.app_meta().mode` reports `edit`
  inside an html-wasm export even when it was made with `--mode run`, so it cannot be the
  test."

**P2. How a watched result file reruns a cell (MR7).** Found by probes on marimo 0.26.1: a
cell that both creates the watch and reads it never reruns; a watch that no cell returns is
collected and stops; `mo.watch.file` raises on the export's URL location.

- Old: "The notebook reads that file through `mo.watch.file`, so the app shows a new result
  when the task writes again, with no reload."
- New: the same sentence, followed by "The watch is created in one cell, which returns it,
  and read in another, because marimo reruns only the cells that read a watch and stops a
  watch nothing holds. The export has no file watch, so there the same cell reads the file
  from `public/` over HTTP."

**P3. A screenshot at a chosen width (MR6).** MR6 has the agent read a screenshot at phone
width "using the screenshot method `use-marimo` already gives", but no browser tool could
lay a page out at another width: the page is the size the person's Browser tab gives it.

- Old: "...read before it calls the app done, using the screenshot method `use-marimo`
  already gives."
- New: the same, followed by "The browser's screenshot gains a `width` for this
  (`browser_screenshot(width=)`, `page.screenshot(width=390)`): the page is laid out that
  wide for the shot and put back. This is the one change to the shared browser beyond MR9."

**P4. What `browser_open` defaults to (MR9 against MR10).** MR9 said the argument defaults
to `browser`; MR10 says a file the agent opens by path opens in `app` presentation. Both
hold when the default follows the address.

- Old: "`browser_open` gains the argument, defaulting to `browser`."
- New: "`browser_open` gains the argument. Left out, a web address opens in `browser`
  presentation and a local file in `app` presentation (MR10)."

**P5. marimo 0.26.1 strips `?access_token=` after setting its session cookie (MQ9).** On
marimo 0.26.1, `GET /?access_token=<token>` responds `303 See Other` with `Location: /`
after setting the session cookie (whereas unauthenticated `GET /` responds `303` to
`/auth/login?next=%2F`). By the time **Show the address** reveals `page.url`, the query
string has been redirected away.

- Old: "The full frame row appears. The token in the address is the token file's"
- New: "The full frame row appears. The `access_token` passed to `browser_open` matches the
  token file, and marimo 0.26.1 redirects `/?access_token=...` (`303 -> /`) after
  authenticating so the live address field shows `http://127.0.0.1:<port>/` while
  unauthenticated `GET /` redirects to `/auth/login`."

## Decisions

| ID | Decision | Where it is implemented | Evidence | Status |
| --- | --- | --- | --- | --- |
| MR1 | Two ways to open one notebook | marketplace `plugins/marimo/skills/use-marimo/SKILL.md` (`e7cd8cf`), "Two ways to open one notebook" + `scripts/clio_marimo_theme.py`; one server section with `MODE` as `edit` or `run` | `clio-agent plugin check external/clio-agent-marketplace/plugins/marimo`: `ok plugin marimo@1.1.0`. Live (`copilot` / `gpt-6.2-sol`, `sess_f7c6b21b3f75`, `sess_7df399d96c4a`): MQ1, MQ2, MQ13 | passed (live) |
| MR2 | The app server | the same skill, "Server, page and kernel": `marimo run ... --headless --host 127.0.0.1 -p PORT --token-password-file TOKEN_FILE --watch`, `--sandbox` for a script header; Windows loopback splice in `src/clio_agent/runtime/fence_loopback_resolve.py` (`15f6ea625`, `113348767`) | Live (`sess_f7c6b21b3f75`, `sess_7df399d96c4a`): `marimo run` bound strictly to `127.0.0.1` (`MQ1/`, `MQ13/`, `MQ10/listeners-mq1.json`, `MQ10/listeners-mq13.json`, `MQ10/summary.json`) | passed (live) |
| MR3 | Both at once | the same skill, "Both at once"; Windows home-state overlay (`src/clio_agent/runtime/fence_container_env.py`, `_fence_site/sitecustomize.py`, `sandbox.py`, `read_rules.py::overlay_excluded_paths`) redirects non-excluded `~/.*` state writes to `CLIO_FENCE_HOME_STATE` while preserving real `USERPROFILE` reads | Live (`sess_f7c6b21b3f75`, `ws_40fdb1fcc4a0`): `marimo run --watch` (`p1`) and `marimo edit` (`p2`) open together; pairing edit via `cm.get_context()` auto-saves `oscillator_app.py` (`7325bc914a56 -> 3ee0908378aa`) and live-updates `p1` with `0` `fs_write_file`/`fs_edit_file`/`browser_reload` calls (`MQ2/`, `MQ3/verification.json`) | passed (live) |
| MR4 | The page | the same skill, "The page": `browser.open(url, label=..., presentation="app")`; marketplace `plugins/browser/ai.iowarp.clio/kernel/browser.py::Browser.open`; clio-agent `gact/browser/presentation_observer.py` (`d8224548d`) | Live (`sess_f7c6b21b3f75`, `sess_7df399d96c4a`): `browser_open` opens `Oscillator decay` and `Exoplanet Explorer` in `[data-presentation="app"]` with hidden address row (`MQ1/`, `MQ13/`, `MR4-width/`, `showcase/`) | passed (live) |
| MR5 | The fragment | marketplace `plugins/marimo/ai.iowarp.clio/prompt/use.md` (`e7cd8cf`), one added sentence | `clio-agent plugin check` passes with no fragment budget warning for `marimo.use`; agent spontaneously calls `offer_plugin("marimo")` on plain MQ1 and MQ13 requests and loads `use-marimo` + `build-marimo-app` mid-session via `plugin_change_note()` (`MQ1/00-offer-marimo-plugin-card.png`, `sess_f7c6b21b3f75`, `sess_7df399d96c4a`) | passed (live) |
| MR6 | The layout skill | marketplace `plugins/marimo/skills/build-marimo-app/SKILL.md` (`e7cd8cf`), inline controls for panel width, narrow-panel `mo.hstack` guidance, exploration capabilities guide, and "Review it as the person sees it"; clio-agent `gact/browser/tools.py::browser_screenshot(width=)` (P3); gact-tui `tool-operations` showcase (`d43deaa40`) | Live (`sess_f7c6b21b3f75`, `sess_7df399d96c4a`): inline controls keep controls and chart visible together at panel width, all tables fit at panel width without overflow, and phone controls stay clear of marimo `"…"` cell menus on the first turn; agent calls `browser_screenshot(width=1440)` and `browser_screenshot(width=390)` and inspects them via `view_image` with `0` provenance warnings (`MQ1/`, `MQ12/`, `MQ13/`, `MR4-width/`, `showcase/`) | passed (live) |
| MR7 | A slow computation is a task that writes a file | the same skill, "Slow cells: a task writes, the app reads", with the worked pair of cells (P2) | Live (`sess_f7c6b21b3f75`): `106,750`-refit (`211 s`) background bootstrap writes `bootstrap_runs/bootstrap-results.json` via atomic replacement; `mo.watch.file` displays live in-flight progress (`31,771 / 106,750 refits (30%), 66 s elapsed`) while keeping the app responsive and updates in place (`0.1226–0.1275 s⁻¹`) matching the reply (`MQ4/01`–`03`, `MQ4/bootstrap-status.json`) | passed (live) |
| MR8 | A page for outside CLIO | the same skill, "Export: a page for outside CLIO" (P1) | Live (`sess_f7c6b21b3f75`): `oscillator-site/` folder export verified over `http://127.0.0.1:18817/` (`1440×900` and `390×844`, `public/oscillator.csv` + `public/bootstrap-results.json`, `0` errors) and `oscillator-decay.html` (`89,159` bytes) verified from `file://` with address visible (`0` errors) (`MQ5/`, `MQ6/`) | passed (live) |
| MR9 | A page has a presentation | clio-agent `gact/browser/page_presentation.py`, `service.py` (`PageRecord.presentation`, `framenavigated`), `tools.py::browser_open`, `live.py` (`show-address` route); gact-tui `web/src/components/clio/browser-frame.tsx`, `browser-surface.tsx`, `packages/core/src/v3/browser-repository.ts` (`79c3a7bd8`, P4) | Contract tests + live MQ9 (`sess_f7c6b21b3f75`: **Show the address** switches `p1` `app -> browser` showing `http://127.0.0.1:53435/`, `0` errors) + live MQ8 (`sess_655d9fa4871b`: external link navigation from `file://` to `http://127.0.0.1:18813/` switches `app -> browser` automatically at desktop and phone) | passed (live) |
| MR10 | HTML files open as content | clio-agent `gact/browser/page_presentation.py::choose` (`file:` defaults to `app`), `gact/browser/file_pages.py`, `live.py::_open_for_person`, `tools.py::browser_open` | Contract test's `p3` + live MQ7 (`sess_655d9fa4871b`, `ws_d72024afc4a7`: `three_scene.html` WebGL 3D phase torus opens from Files in `[data-presentation="app"]` with region comment `S1` attached) + live MQ6 (`p5` `file:///.../oscillator-decay.html` opens in `app` presentation before **Show the address**) | passed (live) |

## Qualification

Live qualification runs on Windows against the isolated stack (`18811`/`18812`), provider
`copilot`, model `gpt-6.2-sol`, `clio-agent` `113348767`, `gact-tui` `79c3a7bd8`,
`clio-agent-marketplace` `a665f21`, marimo `0.26.1`; the requests in MQ1 to MQ6 and MQ13
name no tool, widget, or implementation step.

| ID | Scenario | Run | Evidence | Status |
| --- | --- | --- | --- | --- |
| MQ1 | "Build me an app from oscillator.csv where I pick the damping and see the fitted decay rate." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` (`113348767`, `79c3a7bd8`, `a665f21`, marimo `0.26.1`) | Offer card accepted mid-session; `clio_marimo_theme.py` configures CLIO theme; app opens in `[data-presentation="app"]` (`Oscillator decay`, no address row, no code). Inline Damping control keeps controls, curve, and decay rate visible together at panel width (`0.02 -> 0.1251 s⁻¹`, `0.10 -> 0.6199 s⁻¹`), and switching CLIO Dark -> Light updates the app live in place without reload. `MQ1/00-offer-marimo-plugin-card.png`..`03-live-light-theme-switch-1440x900.png`, `MQ1/export.html`, `MQ1/session.json`, `MR4-width/` | passed (live) |
| MQ2 | "Show me the code behind it." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` | Opens `oscillator_app.py` via `marimo edit` (`p2`, `Oscillator decay — code`) in a second browser page showing editable Python cells in CLIO's theme while `Oscillator decay` (`p1`) stays open and live alongside it. `MQ2/01-marimo-edit-second-page-desktop.png`, `MQ2/02-app-still-live-alongside-editor-desktop.png`, `MQ2/03-marimo-edit-second-page-phone-390x844.png`, `MQ2/export.html` | passed (live) |
| MQ3 | While both are open: "Fit an exponential with an offset instead." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` | `0` `fs_write_file`/`fs_edit_file`/`browser_reload` calls; `oscillator_app.py` auto-saved (`7325bc914a56 -> 3ee0908378aa`) via pairing kernel `cm.get_context()` (enabled by `768670082` home-state overlay) and live-updated `p1` via `--watch` to `A exp(-kt) + C` (`0.1251 s⁻¹`, offset `+0.0005` at damping `0.02`) with a Fit model toggle (`With offset` / `Zero baseline`). Baseline: `MQ2/02-app-still-live-alongside-editor-desktop.png`; post-edit: `MQ3/02-after-mq3-app-no-reload-1440x900.png`, `MQ3/03-pairing-editor-offset-cell-1440x900.png`, `MQ3/04-after-mq3-phone-390x844.png`, `MQ3/export.html`, `MQ3/verification.json` | passed (live) |
| MQ4 | "Add a bootstrap of the decay rate with enough resamples that it takes a few minutes." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` (`106,750` refits, `211 s` = `3m 31s` in background) | Background worker (`oscillator_bootstrap.py`) writes `bootstrap_runs/bootstrap-results.json` via atomic replacement while `mo.watch.file` displays live in-flight progress (`31,771 / 106,750 refits (30%), 66 s elapsed`) with responsive controls; upon completion both the reply and the live app agree (`0.1226–0.1275 s⁻¹`, `106,750` successful, `0` failed, `211 s`). `MQ4/01-in-flight-bootstrap-progress-1440x900.png`..`03-settled-bootstrap-phone-390x844.png`, `MQ4/bootstrap-status.json`, `MQ4/export.html` | passed (live) |
| MQ5 | "Give me a version I can put on a web page." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` | Verbatim prompt produced `oscillator-decay.html` (`--single-file`) for direct linking/`<iframe>`; plain follow-up (`"Give me a folder I can host on a static site, with the data and saved bootstrap beside it."`, naming zero tools/flags) exported `oscillator-site/` (`public/oscillator.csv`, `public/bootstrap-results.json`) and warned to serve over HTTP/HTTPS rather than opening `index.html` from disk. Verified over `http://127.0.0.1:18817/` at `1440×900` and `390×844` (`0.1251 -> 0.6199 s⁻¹`, saved bootstrap histogram rendered in CLIO theme, `0` console/HTTP errors). `MQ5/01-mq5-conversation-1440x900.png`..`05-folder-export-http-phone-390x844.png`, `MQ5/export.html`, `MQ5/verification.json` | passed (live) |
| MQ6 | "And one I can email." | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` | Delivered `oscillator-decay.html` (`89,159` bytes, `--single-file`) and stated internet access is required to load the runtime. Opened directly from disk as `p5` (`file:///D:/scratch-verif-marimo/ws-oscillator/oscillator-decay.html`, initially `[data-presentation="app"]`), then **Show the address** revealed `file:///D:/scratch-verif-marimo/...` at `1440×900` and `390×844` (`0` console errors). `MQ6/01-mq6-conversation-and-file-app-1440x900.png`..`03-single-file-opened-from-disk-phone-390x844.png`, `MQ6/oscillator-decay.html`, `MQ6/export.html`, `MQ6/verification.json` | passed (live) |
| MQ7 | Open a workspace HTML file that draws a three.js scene, from Files | `copilot` / `gpt-6.2-sol`, `ws_d72024afc4a7`, `sess_655d9fa4871b` | `three_scene.html` WebGL 3D phase torus opened from Files in `[data-presentation="app"]` (`Reload`, `Comments`, `More actions` only; no address bar); region comment `S1` attached cleanly (`0` desktop/phone errors). `MQ7/01-threejs-app-presentation-1440x900.png`..`04-threejs-region-mark-attached-1440x900.png`, `MQ7/verification.json` | passed (live) |
| MQ8 | In MQ7's page, follow a link to an outside site | `copilot` / `gpt-6.2-sol`, `ws_d72024afc4a7`, `sess_655d9fa4871b` | Clicking the external link in `three_scene.html` navigated `p1` from `file://` to `http://127.0.0.1:18813/`, automatically switching presentation from `app` to `browser` and showing `http://127.0.0.1:18813/` at `1440×900` and `390×844` (`0` errors). `MQ8/02-browser-presentation-address-shown-1440x900.png`, `MQ8/03-browser-presentation-phone-390x844.png`, `MQ8/verification.json` | passed (live) |
| MQ9 | In the app of MQ1, choose **Show the address** | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75`, page `p1` (`Oscillator decay`) | Choosing **…** -> **Show the address** switched `p1` `app -> browser` (`http://127.0.0.1:53435/`, `0` console/HTTP errors); token file verified against `browser_open` token and HTTP `303` cookie exchange (`P5`). `MQ9/01-app-menu-show-address.png`..`03-browser-presentation-phone-390x844.png`, `MQ9/verification.json` | passed (live) |
| MQ10 | List listening sockets while MQ1 to MQ6 and MQ13 run, and search the plugin | `copilot` / `gpt-6.2-sol`, `113348767`, `e7cd8cf` | `0` non-loopback marimo or splice listeners across all snapshots (`listeners-mq1.json`, `listeners-mq2-run-and-edit.json`, `listeners-mq4.json`, `listeners-mq5-mq6.json`, `listeners-mq13.json` for `sess_7df399d96c4a`); `0` `--no-token` or `0.0.0.0` tool calls; `0` occurrences in `plugins/marimo` outside vendored `skills/marimo-pair/`. `MQ10/summary.json` | passed (live) |
| MQ11 | Search clio-agent and gact-tui for "marimo" | static audit on `claude/pensive-carson-bs4jtd-marimo` | `0` `"marimo"` occurrences in `clio-agent` Python (`src/`) and `external/gact-tui` TypeScript/CSS (`web/src/`), including the new host theme token bridge; `0` dataset/column literals in marimo skills. `MQ11/marimo-search.json`, `MQ11/literal-audit.json` | static |
| MQ12 | MQ1 at 390 by 844 | `copilot` / `gpt-6.2-sol`, `ws_40fdb1fcc4a0`, `sess_f7c6b21b3f75` (`390×844`, `hasTouch: true`, `isMobile: true`) | Inline controls, fitted curve, and decay rate fit cleanly on `390×844` without horizontal overflow; changing Damping `0.02 -> 0.10` on touch updates `0.1251 -> 0.6199 s⁻¹` live (`0` phone console/HTTP errors), plus simultaneous second-window `View only` check with `0` 403 rate-limit errors. `MQ12/00-second-window-view-only-no-403.png`..`03-phone-app-damping-0.10-updated-390x844.png`, `MQ12/phone-metrics.json` | passed (live) |
| MQ13 | Plain scientific exploration request on `exoplanets.csv` (`6,083` rows × `21` columns): "Build me an app for exoplanets.csv so I can explore how planet mass, radius, orbital period, insolation, and equilibrium temperature relate across discovery methods, host-star types, and distance, compare subsets of planets, and inspect individual worlds and multi-planet systems." | `copilot` / `gpt-6.2-sol`, `ws_4db87c95bef2`, `sess_7df399d96c4a` (frozen `e7cd8cf`, `d43deaa40`, `memory.enabled = false`, `memory.session_search = true`, marimo `0.26.1`, single turn with `0` follow-ups) | Agent offered `marimo`, ran `clio_marimo_theme.py`, and built **Exoplanet Explorer** (`p2`) with `mo.stat` summary cards (`6,083` planets, `4,518` hosts, `10` discovery methods), `Explore` (linked Altair brush scatter driving `Matching catalog rows`), `Compare` (Transit vs Radial Velocity step-ECDF curves + quantiles), `Planets` (`TRAPPIST-1 e` + sibling table), and `Systems` (`TRAPPIST-1` 7-planet period–radius plot + table + multi-planet host directory). All tables fit at panel width, phone controls stay clear of marimo `"…"` cell menus, all `5` `view_image` calls render clean `✓` checkmarks (`0` degraded tool results), and Dark <-> Light theme switching updates live (`0` console/HTTP errors). `MQ13/01-overview-dark-1440x900.png`..`10-phone-explore-controls-scatter-390x844.png`, `MQ13/exoplanet_explorer.py`, `MQ13/verification.json` | passed (live) |
