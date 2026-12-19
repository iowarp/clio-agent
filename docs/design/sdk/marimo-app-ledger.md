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

Updated 19 December 2026 (Windows continuation).

- **Integration branch merged.** `origin/claude/pensive-carson-bs4jtd` (carrying `develop`)
  was merged (`--no-ff`) into `claude/pensive-carson-bs4jtd-marimo` across
  `external/clio-agent-marketplace` (`f142055`), `external/gact-tui` (`08e4762e8`), and
  `clio-agent`.
- **Implemented and statically checked (not yet run live).**
  - MR9 and MR10: page presentation in clio-agent `gact/browser/` and the app row in
    gact-tui.
  - Browser tool presentation & showcase: `src/clio_agent/gact/browser/presentation.py`
    (human subjects, app presentation, width screenshots), `src/clio_agent/gact/browser/redact.py`
    (URL redaction), and the `gact-tui` `tool-operations` showcase (`web/tests/review/tool-operations*`,
    `web/vite.config.ts`) built with `CLIO_REVIEW_FIXTURES=1`. `pnpm typecheck`, `pnpm lint`,
    `ruff check`, `ruff format --check`, and `mypy src/clio_agent/gact/browser/` are clean.
  - MR1 to MR8 in the marketplace: `plugins/marimo` 1.1.0 and `plugins/browser` 1.1.0.
    `plugins/marimo/skills/use-marimo/SKILL.md` was reworded so `--no-token` and `0.0.0.0`
    no longer appear anywhere in `plugins/marimo` outside `skills/marimo-pair/` (resolving
    the MQ10 literal check). `clio-agent plugin check` passes on both plugins.
- **Checks & harness.** `docs/design/evidence/marimo-app-2026-12/checks/ask.mjs` and
  `scripts/cloud/ui_check.mjs` were updated for the live qualification runs.
- **Qualification.** No MQ row has passed yet. MQ1–MQ12 are ready to run against the live
  Windows CLIO stack on ports `18811`/`18812`. The fixture generator
  `fixture/make_oscillator.py` writes `oscillator.csv` (600 readings, sha256 in
  `fixture/oscillator.csv.sha256`).
- **Not started.** The site's browser page and "Web apps on your computer" section, and the
  `guide` plugin's copy.
- **Open points.**
  - Confirm `consoleErrors` stays empty during live UI runs (earlier cloud run logged a
    403 rate-limit error on a second window).
  - `browser.use` in `plugins/browser` is about 162 tokens against the 150-token fragment
    budget (`clio-agent plugin check` warns; fragment was unchanged by this work).
- **Waiting on.** Live MQ1–MQ12 qualification runs.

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

## Decisions

| ID | Decision | Where it is implemented | Evidence | Status |
| --- | --- | --- | --- | --- |
| MR1 | Two ways to open one notebook | marketplace `plugins/marimo/skills/use-marimo/SKILL.md`, "Two ways to open one notebook"; one server section with `MODE` as `edit` or `run` | `clio-agent plugin check external/clio-agent-marketplace/plugins/marimo`: `ok plugin marimo@1.1.0`. Live: MQ1, MQ2 | static |
| MR2 | The app server | the same skill, "Server, page and kernel": `marimo run ... --headless --host 127.0.0.1 -p PORT --token-password-file TOKEN_FILE --watch`, `--sandbox` for a script header | Probe on 0.26.1: the command serves the app and `/health` answers. Live: MQ1, MQ10 | static |
| MR3 | Both at once | the same skill, "Both at once" | Probe: an edit to the file reloads a `--watch` app without a page reload. Live: MQ3 | static |
| MR4 | The page | the same skill, "The page": `browser.open(url, label=..., presentation="app")`; marketplace `plugins/browser/ai.iowarp.clio/kernel/browser.py::Browser.open` | Live: MQ1 | static |
| MR5 | The fragment | marketplace `plugins/marimo/ai.iowarp.clio/prompt/use.md`, one added sentence | plugin check passes with no fragment budget warning for `marimo.use` | static |
| MR6 | The layout skill | marketplace `plugins/marimo/skills/build-marimo-app/SKILL.md`, "Layout" and "Review it as the person sees it"; clio-agent `gact/browser/tools.py::browser_screenshot(width=)` (P3) | Live: MQ1, MQ12 | static |
| MR7 | A slow computation is a task that writes a file | the same skill, "Slow cells: a task writes, the app reads", with the worked pair of cells (P2) | Probe on 0.26.1: the pair shows a result that appears later and one renamed over, in app mode, with no reload. Live: MQ4 | static |
| MR8 | A page for outside CLIO | the same skill, "Export: a page for outside CLIO" (P1) | Probe on 0.26.1: a folder export served from `http.server` and a single-file export opened from disk both run the pair of cells; the folder shows the `public/` result, the single file opens without it. Live: MQ5, MQ6 | static |
| MR9 | A page has a presentation | clio-agent `gact/browser/page_presentation.py`, `service.py` (`PageRecord.presentation`, `framenavigated`), `tools.py::browser_open`, `live.py` (`show-address` route); gact-tui `web/src/components/clio/browser-frame.tsx`, `browser-surface.tsx`, `packages/core/src/v3/browser-repository.ts` (P4) | `tests/test_gact/test_browser_page_presentation.py` 3 passed; gact-tui `browser-page-presentation.test.ts` 4 passed, both on the one fixture. Live: MQ1, MQ8, MQ9 | tests only |
| MR10 | HTML files open as content | clio-agent `page_presentation.choose` (a `file:` address is `app`), used by `live.py::_open_for_person` and `browser_open` | the contract test's `p3`. Live: MQ7 | tests only |

## Qualification

No row has been run to a result yet (see Where this stands). Rows run against a freshly
restarted stack, provider `claude_code`, model `claude-sonnet-5-5`; the requests in MQ1 to
MQ6 are typed as the plan gives them and name no tool and no steps.

| ID | Scenario | Run | Evidence | Status |
| --- | --- | --- | --- | --- |
