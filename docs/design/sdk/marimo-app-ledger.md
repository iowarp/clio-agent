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

Updated 19 December 2026 (Windows live qualification complete; site and `guide` plugin docs
updated).

- **Submodule & branch commits tested on `claude/pensive-carson-bs4jtd-marimo`.**
  - `external/clio-agent-marketplace`: frozen at `893b4946` (coordinator's trigger update on
    `marimo.use`, `use-marimo`, and `build-marimo-app` v1.1.0, after merging
    `origin/claude/pensive-carson-bs4jtd`).
  - `external/gact-tui`: `b6af4fe4c` (merged `origin/claude/pensive-carson-bs4jtd` +
    `browser_screenshot(width=)` showcase in `tool-operations`, verified at `1440×900` and
    `390×844` in `docs/design/evidence/marimo-app-2026-12/showcase/`).
  - `clio-agent`: live qualification rerun from clean on `768670082` (`fix(sandbox): preserve
    Windows USERPROFILE reads via home-state overlay`), building on `15f6ea625` (Windows MXC
    sandbox loopback splice in `fence_loopback_resolve.py`) and `d8224548d`
    (`presentation_observer.py` string `"presentation"` preservation, `select_option`
    timeout/spec fix, and `serve_web_build.mjs` `/v1/*` WebSocket upgrade proxy).
- **Windows sandbox root cause & `768670082` fix.**
  - Under Windows MXC confinement, `marimo._code_mode` auto-save initially failed because
    marimo writes session/lock state under `~/.marimo` while real `USERPROFILE`
    (`C:\Users\...`) is read-only inside the AppContainer. Redirecting `USERPROFILE`
    (`7ed3bb580`) broke `Path.home()` / `~` reads of existing user credentials (`~/.ssh`,
    `~/.aws`, `~/.globus*`, `~/.netrc`, etc.). Commit `768670082` (`fence_container_env.py`,
    `_fence_site/sitecustomize.py`, `sandbox.py`) keeps `USERPROFILE` on the real user profile
    (verified: confined child reads real home dotfiles via `Path.home()` and refuses writes to
    real home) while redirecting confined Python writes to non-excluded dot-folder subpaths
    under `~` into `CLIO_FENCE_HOME_STATE` without shadowing real host files; secret/blocked
    exclusions are passed via `CLIO_FENCE_HOME_EXCLUDED` from
    `read_rules.overlay_excluded_paths()` and `report_redaction.secret_locations()`.
  - Codex MXC (`mxc-sdk` `ProcessContainer`) enforces via Windows `processmodel.dll` PSEC path
    modes (`read`/`write`/`deny`/`enumerate`) with no bind-mount, path-redirect, or union-layer
    primitive, so non-Python `~` writers remain read-only while `_fence_site` covers confined
    Python children.
- **Coordinator `plugin_change` harness question answered with evidence.**
  - Inspected `src/clio_agent/gact/agents/prompt_basis.py:258-267` and
    `src/clio_agent/gact/plugin_offer.py:480-499`: when `offer_plugin` applies mid-session
    with `apply="note"`, `plugin_change_note()` injects both the added plugin's prompt
    fragments and `- {id}: {description}` for every newly added skill (matching `<skills>`).
    Confirmed live in both `sess_f7e2dbbad4c0` and `sess_09c80dec75d6`: immediately after the
    person accepted `offer_plugin("marimo")`, `gpt-6.2-sol` called `load_skill` on
    `use-marimo` and `build-marimo-app` without starting a new session. No code change needed.
- **Qualification complete (`MQ1`–`MQ12`).**
  - All ten decisions (`MR1`–`MR10`) are `passed (live)`, `MQ1`–`MQ10` and `MQ12` are
    `passed (live)` from clean runs on `768670082` + `893b4946` + `b6af4fe4c` (`copilot` /
    `gpt-6.2-sol`, marimo `0.26.1`), and `MQ11` is `static` per `acceptance-ledger.md`.
  - Second-window check: opening a second UI window simultaneously renders `View only` with
    `0` 403 rate-limit errors (`MQ12/00-second-window-view-only-no-403.png`,
    `MQ12/phone-metrics.json`).
- **Site and `guide` plugin docs.**
  - `site/src/content/docs/docs/browser.mdx` documents app presentation and the `marimo`
    pairing/app mode, slow cells, and export workflows with four unmodified `1440×900`
    captures under `site/src/assets/captures/browser/` (documented in
    `site/src/assets/captures/README.md`). Exported to `plugins/builtin/guide/` via
    `node site/scripts/export-docs-markdown.mjs` and verified with `--check`.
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
| MR1 | Two ways to open one notebook | marketplace `plugins/marimo/skills/use-marimo/SKILL.md` (`893b4946`), "Two ways to open one notebook"; one server section with `MODE` as `edit` or `run` | `clio-agent plugin check external/clio-agent-marketplace/plugins/marimo`: `ok plugin marimo@1.1.0`. Live (`copilot` / `gpt-6.2-sol`, `768670082`, `sess_f7e2dbbad4c0`): MQ1, MQ2 | passed (live) |
| MR2 | The app server | the same skill, "Server, page and kernel": `marimo run ... --headless --host 127.0.0.1 -p PORT --token-password-file TOKEN_FILE --watch`, `--sandbox` for a script header; Windows loopback splice in `src/clio_agent/runtime/fence_loopback_resolve.py` (`15f6ea625`) | Live (`sess_f7e2dbbad4c0`): `marimo run oscillator_app.py --headless --host 127.0.0.1 -p ... --token-password-file ... --watch` (`MQ1/`, `MQ10/listeners-mq1.json`, `MQ10/summary.json`) | passed (live) |
| MR3 | Both at once | the same skill, "Both at once"; Windows home-state overlay (`src/clio_agent/runtime/fence_container_env.py`, `_fence_site/sitecustomize.py`, `sandbox.py`, `read_rules.py::overlay_excluded_paths`) redirects non-excluded `~/.*` state writes to `CLIO_FENCE_HOME_STATE` while preserving real `USERPROFILE` reads | Live (`sess_09c80dec75d6`, `ws_2e2e72e805d9`): `marimo run --watch` and `marimo edit` open together; pairing edit via `cm.get_context()` auto-saves `oscillator_app.py` (`ff19c99a0d28 -> 12bd22aa3d46`) and live-updates the app with `0` `fs_write_file`/`fs_edit_file`/`shell_bash`/reload calls (`MQ2/`, `MQ3/verification.json`) | passed (live) |
| MR4 | The page | the same skill, "The page": `browser.open(url, label=..., presentation="app")`; marketplace `plugins/browser/ai.iowarp.clio/kernel/browser.py::Browser.open`; clio-agent `gact/browser/presentation_observer.py` (`d8224548d`) | Live (`sess_f7e2dbbad4c0`): `browser_open` opens `Oscillator decay` in `[data-presentation="app"]` with `?access_token=[redacted]` and hidden address row (`MQ1/`, `MR4-width/`, `showcase/`) | passed (live) |
| MR5 | The fragment | marketplace `plugins/marimo/ai.iowarp.clio/prompt/use.md` (`893b4946`), one added sentence | `clio-agent plugin check` passes with no fragment budget warning for `marimo.use`; agent spontaneously calls `offer_plugin("marimo")` on plain MQ1 request and loads `use-marimo` + `build-marimo-app` mid-session via `plugin_change_note()` (`MQ1/00-offer-marimo-plugin-card.png`, `sess_f7e2dbbad4c0`, `sess_09c80dec75d6`) | passed (live) |
| MR6 | The layout skill | marketplace `plugins/marimo/skills/build-marimo-app/SKILL.md` (`893b4946`), "Layout" and "Review it as the person sees it"; clio-agent `gact/browser/tools.py::browser_screenshot(width=)` (P3); gact-tui `tool-operations` showcase (`b6af4fe4c`) | Live (`sess_f7e2dbbad4c0`): `mo.sidebar` holds damping control; agent inspects desktop (`1440 px`) and phone (`390 px`) screenshots (`MQ1/`, `MQ12/`, `MR4-width/`, `showcase/`) | passed (live) |
| MR7 | A slow computation is a task that writes a file | the same skill, "Slow cells: a task writes, the app reads", with the worked pair of cells (P2) | Live (`sess_f7e2dbbad4c0`): `26,400`-refit (`8,800`/damping, `172.53 s`) background bootstrap writes `public/oscillator_bootstrap.json` via atomic replacement; `mo.watch.file` keeps showing previous stored result + timestamp (`2026-12-19T12:51:17+00:00`) + progress (`227 / 800`) during rerun and updates in place (`2026-12-19T12:58:32+00:00`) with `0` reloads (`MQ4/01`–`05`, `MQ4/verification.json`) | passed (live) |
| MR8 | A page for outside CLIO | the same skill, "Export: a page for outside CLIO" (P1) | Live (`sess_f7e2dbbad4c0`): `oscillator-web/` folder export verified over HTTP (`1440×900` and `390×844`, `public/oscillator.csv` + `public/oscillator_bootstrap.json`, `0` errors) and `oscillator-email.html` (`104,555` bytes) verified from `file://` (`0` errors) (`MQ5/`, `MQ6/`) | passed (live) |
| MR9 | A page has a presentation | clio-agent `gact/browser/page_presentation.py`, `service.py` (`PageRecord.presentation`, `framenavigated`), `tools.py::browser_open`, `live.py` (`show-address` route); gact-tui `web/src/components/clio/browser-frame.tsx`, `browser-surface.tsx`, `packages/core/src/v3/browser-repository.ts` (`b6af4fe4c`, P4) | Contract tests + live MQ9 (`sess_09c80dec75d6`: **Show the address** switches `app -> browser` showing `http://127.0.0.1:59805/`, `0` errors) + live MQ8 (`sess_655d9fa4871b`: external link navigation from `file://` to `http://127.0.0.1:18813/` switches `app -> browser` automatically at desktop and phone) | passed (live) |
| MR10 | HTML files open as content | clio-agent `gact/browser/page_presentation.py::choose` (`file:` defaults to `app`), `gact/browser/file_pages.py`, `live.py::_open_for_person`, `tools.py::browser_open` | Contract test's `p3` + live MQ7 (`sess_655d9fa4871b`, `ws_d72024afc4a7`): `three_scene.html` WebGL 3D phase torus opens from Files in `[data-presentation="app"]` (`Reload`, `Comments`, `More actions` only; no address bar) with region comment `S1` attached cleanly (`MQ7/01`–`04`, `MQ7/verification.json`) | passed (live) |

## Qualification

Live qualification runs on Windows against the isolated stack (`18811`/`18812`), provider
`copilot`, model `gpt-6.2-sol`, `clio-agent` `768670082`, `gact-tui` `b6af4fe4c`,
`clio-agent-marketplace` `893b4946`, marimo `0.26.1`; the requests in MQ1 to MQ6 are typed
verbatim from the plan and name no tool and no steps.

| ID | Scenario | Run | Evidence | Status |
| --- | --- | --- | --- | --- |
| MQ1 | "Build me an app from oscillator.csv where I pick the damping and see the fitted decay rate." | `copilot` / `gpt-6.2-sol`, `ws_7cefa967f2e3`, `sess_f7e2dbbad4c0` (`768670082`, `893b4946`, marimo `0.26.1`) | Offer card accepted mid-session; app opens in `[data-presentation="app"]` (`Oscillator decay`, no address row, no code). `mo.sidebar` holds Damping (`0.02 -> 0.1251 s⁻¹`, `0.05 -> 0.3151 s⁻¹`, `0.10 -> 0.6199 s⁻¹`); changing it updates chart and rate live. `MQ1/00-offer-marimo-plugin-card.png`..`04-damping-0.10-sidebar-closed-desktop.png`, `MQ1/export.html`, `MQ1/session.json`, `MR4-width/` | passed (live) |
| MQ2 | "Show me the code behind it." | `copilot` / `gpt-6.2-sol`, `sess_f7e2dbbad4c0` (and `sess_09c80dec75d6`) | Opens `oscillator_app.py` via `marimo edit` in a second browser page showing editable cells and code while `Oscillator decay` stays open and live alongside it. `MQ2/01-marimo-edit-second-page-desktop.png`, `MQ2/02-app-still-live-alongside-editor-desktop.png`, `MQ2/03-marimo-edit-second-page-phone-390x844.png` | passed (live) |
| MQ3 | While both are open: "Fit an exponential with an offset instead." | `copilot` / `gpt-6.2-sol`, `ws_2e2e72e805d9`, `sess_09c80dec75d6` (`768670082`, `893b4946`) | `0` `fs_write_file`/`fs_edit_file`/`shell_bash`/reload calls; `oscillator_app.py` auto-saved (`ff19c99a0d28 -> 12bd22aa3d46`) via pairing kernel `cm.get_context()` (enabled by `768670082` home-state overlay) and live-updated via `--watch` to `C + A exp(-kt)` (`0.1210 s⁻¹`, offset `+0.00218` at damping `0.02`). `MQ3/01-before-mq3-app-1440x900.png`..`04-after-mq3-phone-390x844.png`, `MQ3/export.html`, `MQ3/verification.json` | passed (live) |
| MQ4 | "Add a bootstrap of the decay rate with enough resamples that it takes a few minutes." | `copilot` / `gpt-6.2-sol`, `ws_7cefa967f2e3`, `sess_f7e2dbbad4c0` (`26,400` refits = `8,800` per damping, `172.5 s` in background) | Background task writes `public/oscillator_bootstrap.json` via atomic replacement; app stays responsive, and live rerun verified showing previous stored result + timestamp (`2026-12-19T12:51:17+00:00`) + progress (`227 / 800`) and updating in place (`2026-12-19T12:58:32+00:00`) with `0` reloads (`0` desktop/phone errors). `MQ4/01-conversation-mq4-summary-1440x900.png`..`05-bootstrap-result-phone-390x844.png`, `MQ4/verification.json` | passed (live) |
| MQ5 | "Give me a version I can put on a web page." | `copilot` / `gpt-6.2-sol`, `ws_7cefa967f2e3`, `sess_f7e2dbbad4c0` | `oscillator-web/` folder export (`public/oscillator.csv`, `public/oscillator_bootstrap.json`) verified over `http://127.0.0.1:18817/` at `1440×900` and `390×844` (`0.1251 s⁻¹` -> `0.6199 s⁻¹`, bootstrap histogram rendered from `public/`, `0` console/HTTP errors); agent warned not to open `index.html` from disk (`told_open_from_disk: false`). `MQ5/01-mq5-conversation-1440x900.png`..`05-folder-export-http-bootstrap-histogram-1440x900.png`, `MQ5/export.html`, `MQ5/verification.json` | passed (live) |
| MQ6 | "And one I can email." | `copilot` / `gpt-6.2-sol`, `ws_7cefa967f2e3`, `sess_f7e2dbbad4c0` | `oscillator-email.html` (`104,555` bytes) created via `--single-file` and verified from `file://` (`0` console/HTTP errors); agent stated internet access is required to load the runtime. Behavioural note (`MQ6/verification.json`): because `oscillator.csv` was external and `--single-file` carries no `public/` folder, `gpt-6.2-sol` staged `oscillator_email.py` embedding both `oscillator.csv` and the 6.2 KB `oscillator_bootstrap.json` as Python byte literals so the attachment runs standalone, reporting that saved bootstrap results were embedded rather than omitted. `MQ6/01-mq6-conversation-and-email-app-1440x900.png`..`03-single-file-opened-from-disk-1440x900.png`, `MQ6/export.html`, `MQ6/verification.json` | passed (live) |
| MQ7 | Open a workspace HTML file that draws a three.js scene, from Files | `copilot` / `gpt-6.2-sol`, `ws_d72024afc4a7`, `sess_655d9fa4871b` | `three_scene.html` WebGL 3D phase torus opened from Files in `[data-presentation="app"]` (`Reload`, `Comments`, `More actions` only; no address bar); region comment `S1` attached cleanly (`0` desktop/phone errors). `MQ7/01-threejs-app-presentation-1440x900.png`..`04-threejs-region-mark-attached-1440x900.png`, `MQ7/verification.json` | passed (live) |
| MQ8 | In MQ7's page, follow a link to an outside site | `copilot` / `gpt-6.2-sol`, `ws_d72024afc4a7`, `sess_655d9fa4871b` | Clicking the external link in `three_scene.html` navigated `p1` from `file://` to `http://127.0.0.1:18813/`, automatically switching presentation from `app` to `browser` and showing `http://127.0.0.1:18813/` at `1440×900` and `390×844` (`0` errors). `MQ8/01-after-link-click-1440x900.png`..`03-browser-presentation-phone-390x844.png`, `MQ8/verification.json` | passed (live) |
| MQ9 | In the app of MQ1, choose **Show the address** | `copilot` / `gpt-6.2-sol`, `ws_2e2e72e805d9`, `sess_09c80dec75d6`, page `Oscillator decay` | Choosing **…** -> **Show the address** switched `app -> browser` (`http://127.0.0.1:59805/`, `0` console/HTTP errors); `oscillator-token.txt` verified against the `browser_open` token and HTTP `303` cookie exchange (`P5`). `MQ9/01-app-menu-show-address.png`..`03-browser-presentation-phone-390x844.png`, `MQ9/verification.json` | passed (live) |
| MQ10 | List listening sockets while MQ1 to MQ6 run, and search the plugin | `copilot` / `gpt-6.2-sol`, `768670082`, `893b4946` | `0` non-loopback marimo or splice listeners across all 5 snapshots (`listeners-mq1.json`, `listeners-mq2-run-and-edit.json`, `listeners-mq3-clean.json`, `listeners-mq4.json`, `listeners-mq5-mq6.json`); `0` occurrences of `--no-token` or `0.0.0.0` in `plugins/marimo` outside vendored `skills/marimo-pair/`. `MQ10/summary.json` | passed (live) |
| MQ11 | Search clio-agent and gact-tui for "marimo" | static audit on `claude/pensive-carson-bs4jtd-marimo` | `0` `"marimo"` occurrences in `clio-agent` Python (`src/`, `tests/`) and `external/gact-tui` TypeScript (`*.ts`, `*.tsx`); showcase fixtures use generic copy (`site/` and `plugins/builtin/guide/` are user-facing documentation where `marimo` is documented by name per Done #5). `MQ11/marimo-search.json`, `MQ11/literal-audit.json` | static |
| MQ12 | MQ1 at 390 by 844 | `copilot` / `gpt-6.2-sol`, `ws_7cefa967f2e3`, `sess_f7e2dbbad4c0` (`390×844`, `hasTouch: true`, `isMobile: true`) | Sidebar collapses to `≡`; chart and rate are legible; tapping `≡` opens `mo.sidebar` and changing Damping updates the fit live (`0` phone console/HTTP errors), plus simultaneous second-window `View only` check with `0` 403 rate-limit errors. `MQ12/00-second-window-view-only-no-403.png`..`04-phone-damping-0.05-updated-390x844.png`, `MQ12/phone-metrics.json` | passed (live) |
