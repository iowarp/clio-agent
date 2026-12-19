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

Updated 19 December 2026 (Windows live qualification in progress).

- **Integration branch merged.** `origin/claude/pensive-carson-bs4jtd` (carrying `develop`)
  was merged (`--no-ff`) into `claude/pensive-carson-bs4jtd-marimo` across
  `external/clio-agent-marketplace` (`f142055`), `external/gact-tui` (`b6af4fe4c`), and
  `clio-agent` (`892fd1682`).
- **Live runtime fixes verified on Windows.**
  - Windows MXC sandbox loopback splice (`15f6ea625` in `clio-agent`): `fence_loopback_resolve.py`
    publishes fenced `127.0.0.1` listeners (such as `marimo run` and `marimo edit`) to a host
    loopback port and rewrites `browser_open` URLs while preserving the agent-facing subject.
  - Browser presentation, `select_option`, and WebSocket live proxy (`c7dc3a2` in
    `clio-agent-marketplace`, `d8224548d` in `clio-agent`): `presentation_observer.py` preserves
    string `"presentation"` fields (`"app"` / `"browser"`) on `browser_open`; `Locator.select_option`
    and `browser_act(action="select")` accept `label=` / `index=` / dict specs with a bounded
    `QUIET_S * 1000` timeout; `serve_web_build.mjs` forwards `/v1/*` WebSocket upgrades.
- **Passed live (`copilot` / `gpt-6.2-sol`, `sess_22118d978216` in `ws_b26370439af2`).**
  - **MQ1, MQ2, MQ3, MQ4, MQ9, MQ10, MQ11, MQ12** all passed live (`MR1`–`MR7` verified live,
    including `browser_screenshot(width=1440)` and `browser_screenshot(width=390)`).
  - Second-window check: opening a second UI window simultaneously renders `View only` with
    `phoneConsoleErrors: []` and `phoneHttpErrors: []` (no `403 rate limit exceeded`).
- **In progress.** MQ5, MQ6 on `sess_22118d978216`, followed by MQ7, MQ8, and site / `guide`
  plugin docs.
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
| MR1 | Two ways to open one notebook | marketplace `plugins/marimo/skills/use-marimo/SKILL.md`, "Two ways to open one notebook"; one server section with `MODE` as `edit` or `run` | `clio-agent plugin check external/clio-agent-marketplace/plugins/marimo`: `ok plugin marimo@1.1.0`. Live (`copilot` / `gpt-6.2-sol`, `sess_22118d978216`): MQ1, MQ2 | passed (live) |
| MR2 | The app server | the same skill, "Server, page and kernel": `marimo run ... --headless --host 127.0.0.1 -p PORT --token-password-file TOKEN_FILE --watch`, `--sandbox` for a script header | Live (`sess_22118d978216`): `marimo.exe run oscillator_app.py --headless --host 127.0.0.1 -p 28147 --token-password-file ...\marimo-token --watch` (`MQ10/listeners-mq1.json`, `MQ1/`) | passed (live) |
| MR3 | Both at once | the same skill, "Both at once" | Live (`sess_22118d978216`): `marimo run --watch` (`p1`) and `marimo edit` (`p4`/`p5`) open together; pairing edit updates `p1` with 0 `browser_navigate` calls (`MQ2/`, `MQ3/`) | passed (live) |
| MR4 | The page | the same skill, "The page": `browser.open(url, label=..., presentation="app")`; marketplace `plugins/browser/ai.iowarp.clio/kernel/browser.py::Browser.open`; `presentation_observer.py` preserves string `"presentation"` | Live (`sess_22118d978216`): `browser_open` returns `"Opened p1 as an app"` with `?access_token=[redacted]`; `[data-presentation="app"]` hides address row (`MQ1/`, `MR4-width/`, `showcase/`) | passed (live) |
| MR5 | The fragment | marketplace `plugins/marimo/ai.iowarp.clio/prompt/use.md`, one added sentence | `clio-agent plugin check` passes with no fragment budget warning for `marimo.use`; agent spontaneously calls `offer_plugin("marimo")` on plain MQ1 request (`MQ1/turns-mq1-mq3.json`) | passed (live) |
| MR6 | The layout skill | marketplace `plugins/marimo/skills/build-marimo-app/SKILL.md`, "Layout" and "Review it as the person sees it"; clio-agent `gact/browser/tools.py::browser_screenshot(width=)` (P3) | Live (`sess_22118d978216`): agent uses `mo.sidebar` for damping and calls `browser_screenshot` at `1440 px wide` and `390 px wide` (`MQ1/`, `MQ12/`, `MR4-width/`) | passed (live) |
| MR7 | A slow computation is a task that writes a file | the same skill, "Slow cells: a task writes, the app reads", with the worked pair of cells (P2) | Live (`sess_22118d978216`): 61,500-resample background bootstrap (`2m56s`) writes `public/oscillator_bootstrap_status.json` + `public/oscillator_bootstrap.json` via `os.replace`; `mo.watch.file` updates live with `0` reloads while showing previous result + timestamp during reruns (`MQ4/`) | passed (live) |
| MR8 | A page for outside CLIO | the same skill, "Export: a page for outside CLIO" (P1) | Probe on 0.26.1: a folder export served from `http.server` and a single-file export opened from disk both run the pair of cells; the folder shows the `public/` result, the single file opens without it. Live: MQ5, MQ6 | static |
| MR9 | A page has a presentation | clio-agent `gact/browser/page_presentation.py`, `service.py` (`PageRecord.presentation`, `framenavigated`), `tools.py::browser_open`, `live.py` (`show-address` route); gact-tui `web/src/components/clio/browser-frame.tsx`, `browser-surface.tsx`, `packages/core/src/v3/browser-repository.ts` (P4) | Contract tests + live MQ1 (`[data-presentation="app"]`, address hidden) + live MQ9 (**Show the address** switches to `[data-presentation="browser"]` with full frame row); MQ8 pending | tests only |
| MR10 | HTML files open as content | clio-agent `page_presentation.choose` (a `file:` address is `app`), used by `live.py::_open_for_person` and `browser_open` | the contract test's `p3`. Live: MQ7 pending | tests only |

## Qualification

Live qualification runs on Windows against the isolated stack (`18811`/`18812`), provider
`copilot`, model `gpt-6.2-sol`, marimo `0.26.1`; the requests in MQ1 to MQ6 are typed
verbatim from the plan and name no tool and no steps.

| ID | Scenario | Run | Evidence | Status |
| --- | --- | --- | --- | --- |
| MQ1 | "Build me an app from oscillator.csv where I pick the damping and see the fitted decay rate." | `copilot` / `gpt-6.2-sol`, `ws_b26370439af2`, `sess_22118d978216` (marimo `0.26.1`) | App opens in `[data-presentation="app"]` (`Oscillator decay`, no address row, no code). `mo.sidebar` holds Damping (`0.02 -> 0.1168 s⁻¹`, `0.05 -> 0.2806 s⁻¹`, `0.10 -> 0.5521 s⁻¹`); changing it updates chart and rate live. `MQ1/01-app-desktop-1440x900.png`, `MQ1/02-sidebar-open-desktop.png`, `MQ1/03-damping-0.02-updated-desktop.png`, `MQ1/turns-mq1-mq3.json`, `MR4-width/` | passed (live) |
| MQ2 | "Show me the code behind it." | `copilot` / `gpt-6.2-sol`, `sess_22118d978216` | Opens `oscillator_app.py` via `marimo edit` in a second browser page (`Oscillator decay source`, `[data-presentation="browser"]`) showing editable cells and code while `Oscillator decay` stays open. `MQ2/01-marimo-edit-second-page-desktop.png`, `MQ1/turns-mq1-mq3.json` | passed (live) |
| MQ3 | While both are open: "Fit an exponential with an offset instead." | `copilot` / `gpt-6.2-sol`, `sess_22118d978216` | Agent edits `fit_decay` through the `marimo edit` pairing kernel (`ke(...)` + save); `--watch` app page `p1` updates live to `C + A exp(-k Δt)` (`0.02 -> 0.1251 s⁻¹ / +0.0270`, `0.05 -> 0.3151 s⁻¹ / +0.0289`, `0.10 -> 0.6199 s⁻¹ / +0.0281`) with `0` `browser_navigate`/reload calls. `MQ3/01-before-offset-fit-app.png`, `MQ3/03-live-watch-update-in-flight.png`, `MQ3/02-after-offset-fit-app-no-reload.png`, `MQ3/04-paired-editor-cell-updated.png` | passed (live) |
| MQ4 | "Add a bootstrap of the decay rate with enough resamples that it takes a few minutes." | `copilot` / `gpt-6.2-sol`, `sess_22118d978216` (`61,500` refits = `20,500` per setting, `176.3 s` in background) | Background task writes `public/oscillator_bootstrap_status.json` + `public/oscillator_bootstrap.json` via atomic `os.replace`; app stays responsive, shows live progress (`21,750` -> `27,750` -> `33,000` -> `61,500`), displays previous stored result + `completed_at` (`2026-12-19T08:43:45+00:00`) while rerunning, and updates live to new `completed_at` (`2026-12-19T08:47:45+00:00`) with `0` reloads. `MQ4/01`–`05`, `MQ4/oscillator_bootstrap.json` | passed (live) |
| MQ5 | "Give me a version I can put on a web page." | pending | — | open |
| MQ6 | "And one I can email." | pending | — | open |
| MQ7 | Open a workspace HTML file that draws a three.js scene, from Files | pending | — | open |
| MQ8 | In MQ7's page, follow a link to an outside site | pending | — | open |
| MQ9 | In the app of MQ1, choose **Show the address** | `copilot` / `gpt-6.2-sol`, `sess_22118d978216`, page `p1` | Choosing `…` -> **Show the address** switches `p1` from `[data-presentation="app"]` to `[data-presentation="browser"]` (`consoleErrors: []`, `failedRequests: []`), revealing Back, Forward, Reload, address `http://127.0.0.1:55354/`, `@`, Comments, Downloads, Open, and `…`; `browser_open` token matches `marimo-token` (`P5`). `MQ9/01-app-menu-show-address.png`, `MQ9/02-browser-presentation-address-shown.png`, `MQ9/verification.json` | passed (live) |
| MQ10 | List listening sockets while MQ1 to MQ4 run, and search the plugin | `copilot` / `gpt-6.2-sol`, `sess_22118d978216` (MQ1–MQ4) | Every marimo server (`marimo run` on `127.0.0.1:28147`, `marimo edit` on `127.0.0.1:28148` and `127.0.0.1:28149`) and sandbox splice socket bound strictly to `127.0.0.1` across MQ1–MQ4; `0` occurrences of `--no-token` or `0.0.0.0` in `plugins/marimo` outside vendored `skills/marimo-pair/`. `MQ10/listeners-mq1.json`, `MQ10/listeners-mq2-run-and-edit.json`, `MQ10/listeners-mq4.json`, `MQ10/summary.json` | passed (live) |
| MQ11 | Search clio-agent and gact-tui for "marimo" | static audit on `claude/pensive-carson-bs4jtd-marimo` | `0` matches in `clio-agent` (`src/`, `tests/` `*.py`) and `external/gact-tui` (`*.ts`, `*.tsx`); showcase fixtures use generic copy (`MQ11/marimo-search.json`, `MQ11/literal-audit.json`) | passed (live) |
| MQ12 | MQ1 at 390 by 844 | `copilot` / `gpt-6.2-sol`, `sess_22118d978216` (`390×844`, `hasTouch: true`, `isMobile: true`) | Sidebar collapses to `≡`; chart and rate are legible; tapping `≡` opens `mo.sidebar` and changing Damping updates the fit live (`0.02 -> 0.05`, `0.2806 s⁻¹`), with `phoneConsoleErrors: []` and `phoneHttpErrors: []` (plus simultaneous second-window `View only` check with zero 403s). `MQ12/00-second-window-view-only-no-403.png`..`04-phone-damping-0.05-updated-390x844.png` | passed (live) |
