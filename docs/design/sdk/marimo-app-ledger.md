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

**Stack.** `AGENT_PORT=8821 UI_PORT=5221 FIXTURE_PORT=8921 FIXTURE_TLS_PORT=8922
CLIO_CLOUD_ISOLATE=1`, run from the root of the worktree. Servers this work starts itself
take ports 22000 to 22999. Raw evidence is under `/home/user/evidence/marimo/<row id>/`.

## Where this stands

Updated 18 December 2026.

- **Done.** The worktree is set up and this ledger is started.
- **In progress.** MR9 and MR10 (app presentation in the Browser tab) in clio-agent and
  gact-tui, then MR1 to MR8 in the marimo plugin.
- **Next.** The contract test for `presentation`, `clio-agent plugin check` on the plugin,
  then the report that MR1 to MR10 are pushed. After that the qualification rows MQ1 to
  MQ12, the site page and the `guide` plugin's copy.
- **Waiting on.** Nothing.

## Decisions

| ID | Decision | Where it is implemented | Evidence | Status |
| --- | --- | --- | --- | --- |

## Qualification

| ID | Scenario | Run | Evidence | Status |
| --- | --- | --- | --- | --- |
