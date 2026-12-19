# Checks on the science log: ledger

The ledger of `plans/science-checks-plan.md` (the contract) as changed by the brief
`briefs/science-checks.md` (decisions SL1 to SL14, rows SQ1 to SQ21). Both documents are in
the handoff folder, which is not in any repository. Evidence a row rests on is under
`docs/design/evidence/science-checks-2026-12/<row id>/`.

## Header

| Repository | Branch | Started from |
| --- | --- | --- |
| clio-agent | `claude/pensive-carson-bs4jtd-checks` | `2a18fc34` (an earlier builder's unreviewed commit) on the integration branch `36e8db76` (develop `554c7f55` plus submodule pins) |
| gact-tui | `claude/pensive-carson-bs4jtd-checks` | `5ee0b518` (the integration branch; nothing of this plan yet) |
| clio-agent-marketplace | `claude/pensive-carson-bs4jtd-checks` | `11eef7a` (an earlier builder's one-line commit) on `f4ddb9c` |
| clio-schemas | `claude/pensive-carson-bs4jtd-checks` | `28b932d` (the integration branch; nothing of this plan yet) |

Integration branch: `claude/pensive-carson-bs4jtd` in every repository. Transferred from Claude Code (`session_01BHQAwsP6ido38KV6CcmvFu`) to Copilot coordinator session `5a32ca74-d260-460a-ba4a-f7494fb045ff`.

**Execution rules on this Windows host (superseding cloud-session defaults in the handoff):**

- **Static checks only locally; zero local test runs.** No `pytest`, `pnpm test`, or `e2e/` runs on this machine (contract and journey suites run in CI at the end). Allowed local checks: `ruff check`, `ruff format --check`, `mypy src/`, `pnpm typecheck`, `pnpm lint`, `clio-agent plugin check`, `export-docs-markdown.mjs --check`. Proof during build is live qualification rows against a running CLIO.
- **Native Windows only; nothing on `C:`.** No WSL or Docker. Stack homes (`CLIO_AGENT_HOME`), runtime state (`CLIO_RUNTIME_STATE_DIR`), workspaces, `uv` and `pnpm` caches, and downloads live under `D:\scratch-verif-checks\` (cleaned up at completion; durable evidence lives under `docs/design/evidence/science-checks-2026-12/<row id>/`).
- **Dedicated stack ports & RAM cap.** Agent `18801`, Web UI `18802`, fixture `18803`, fixture TLS `18804` (never touching `8787`, `5174`, `8100`, `5993`, `9413`, `18993`). At most one stack running at a time, started only for live rows and stopped by owned PID immediately afterward.
- **CLIO's own model provider.** Provider `copilot`, seeded via `StorageAuth` with OS keyring store (never file-mode downgrade). SL13's weaker/stronger pair is Copilot's Claude Sonnet and Claude Opus; mechanism/UI rows run on Copilot's strongest model (`copilot/gpt-6.2-sol`). Every qualification row records both `provider_id` and `model_id` verified at the start of the take, with HTML export (`Export -> Download HTML`) plus screenshots at `1440×900` and `390×844`.

## Critical audit & `develop` reconciliation plan

**Audit of existing `claude/pensive-carson-bs4jtd-checks` commits:**

- **Keep (`clio-schemas` `62108752`, `clio-agent` CK1–CK11, CK13–CK14, SL9/SL12/SL14):** Schema validation, derived check outcomes/facts (`science_log/checks.py`), conclusion gate, person-approval prompts (`approval.py`), cross-study `builds_on`, and plan checklist binding (`plan_checks.py`, `plan_checklist.py`, `session_plan.py`) match the contract and keep all routing/judgement out of deterministic core.
- **Fix on `clio-agent`:**
  1. `science_log/entries.py`: accept optional `"answer"` string on `conclusion` so a study's direct headline answer (e.g. `large-study/study.json`'s `"Yes, at 2.2 m span..."`) stands above its quantitative `claims` without duplicating `claims[0]`.
  2. `science_log/tools.py`: list `"checks"` in `table_source_uri`'s docstring alongside `"measurements"`, `"entries"`, and `"records/<name>"`.
  3. `scripts/cloud/seed_study.py`: register `wing.step` versions `v1`–`v7` across the wing iterations and attach `used` artifact lineage to the seeded `TransformRecord`s so `checks.py::_used_versions` derives the multi-version `wing.step` fact line from real lineage, and pass `study["answer"]` on the conclusion.
  4. Build **SL10** (`gact/side_sessions.py` report-writer posture + `POST /v1/sessions/{sid}/science-log/report` with server-compiled checks table, frontmatter `entries_at_write`, waiver attribution, and `unvalidated`), **CQ20** (`session_export.py` + `session_export_document.py` study & checks section), and **CK16** (`scripts/scripted_model_server.py` call-arg expansion + `e2e/` journey + `docs/design/sdk/science-ledger.md` citation repairs).
- **Fix on `external/gact-tui` (`d926a5fb`):**
  1. Keep `science-study-view.ts`, `science-map*.tsx`, `science-findings.tsx`, `science-checks-grid.tsx`, `science-how-we-know.tsx`, and `science-log-tab.tsx` structure; fix duplicate `claims[0]` headline when `answer.fields.answer` is absent, replace arbitrary `text-[Npx]` classes with visual-language scale tokens where appropriate, replace `.join(', ')` on translated clauses with `joinClauses`, wrap all member/call expressions inside `t` macros with `ph({ ... })` per `docs/i18n.md`, extract catalogs, and author complete `es`, `ja`, and `el` translations passing `pnpm lint` (including `check_el_placeholder_articles.mjs`).
  2. Wire **SL10** in `ScienceLogTab` (`Write report` / `Open report` / `Update report`), extend `markdown-content-reference.ts` + `markdown-content-link.tsx` + `PresentationNavigation` so `[entry:e_...]` citations in `studies/<study>/report.md` render as human-named chips (`StudyView.nameOf`, never raw `e_...`) that open the entry in the Science log tab, and render an out-of-date banner offering `Update report` when `study.entries.length > entries_at_write` in `WorkspaceTextView` / `FileReadView` (which wraps Markdown in `WorkspaceFileComments` / `WorkspaceDocumentView`).

**Integration merge (`claude/pensive-carson-bs4jtd` into `claude/pensive-carson-bs4jtd-checks`, `--no-ff`) & `develop` science-log reconciliation (completed):**

- **Merged nested-first and pushed:**
  1. `clio-schemas`: merged `164c69ae` -> **`0f6536ce`** (`0.9.14`, normalized LF bytes so `HASHES.json` matches Linux CI, verified `export --verify`, `vendor_a2ui_spec.py --verify`, `tsc`, `ruff`, `pyright`).
  2. `external/gact-tui`: merged `0cc1e7f74` -> **`1a15284b5`** (pinned `clio-schemas` `0f6536ce`, regenerated TS/Zod schemas and Lingui catalogs via `pnpm --filter @clio/workspace i18n:extract`, `pnpm typecheck` clean).
  3. `external/clio-agent-marketplace`: merged `92b7d54a` -> **`beaf901e`** (`plugins/science-log` `1.4.0`).
  4. `clio-agent`: merged `e062b258c` (`--no-ff`), repinned submodules + `clio-schemas==0.9.14` (`0f6536ce`) in `pyproject.toml` and `uv.lock`.
- **Both `static` CI failures from `develop` diagnosed and fixed (`uv run mypy --platform linux src/` = 0 issues across 2120 files; `plugin check` = 98/98; `export-docs-markdown.mjs --check` = clean):**
  1. Fixed all 8 `mypy` errors across 5 files (`raster_overlay.py:72`, `child_wait_notice.py:86`, `grant_sync.py:97`, `storage/boundary.py:144`, `inference_bridge.py:178`).
  2. Regenerated `src/clio_agent/plugins/builtin/guide/docs/sdk/available.md` via `node site/scripts/export-docs-markdown.mjs` so the bundled guide docs match the bumped marketplace versions.
- **Unified conclusion gate + plan binding + `stop_decision` / `unsettled` (`science_log/unsettled.py`, `science_log/finish_state.py`):**
  - Kept `checks.py::gate_conclusion` (write-time conclusion gate) and `plan_checks.py` (`plan_update(status="done")` check gate), combined with `tools.py` returning `unsettled` and `not_closed` on accepted conclusions.
  - Removed `"conflict": {"open"}` from `unsettled.py::UNSETTLED` so an honest unresolved `Conflict` kept `open` at conclusion (per `run-a-study` and SL6/SL14) never traps `undecided_after_conclusion` in an infinite hold, while keeping `question: open`, `hypothesis: open`, and `experiment: planned|running` held until settled with `set_status`.
  - Replaced `finish_state.py`'s broad non-read-only hold with `empirical_calls_since(messages, since)` using `NON_EMPIRICAL_TOOLS`, `tool_result` failure status, and `Part.call_id` / `metadata.parent_call_id` nesting for `run_python` / `run_code`. Reopening views, updating A2UI dashboards, taking browser screenshots (direct or via `run_python`), updating plans/todos, and calling `ask_user` no longer trigger `work_after_last_entry`, while real post-entry computations and mutating shell/tool runs still hold once. Covered in `tests/test_gact/test_science_log_contract.py::test_finish_state_unifies_unsettled_and_narrows_work_after_last_entry`.

**Cross-stream fix: structured `run_python`, `shell_bash` JSON `stdout`, and native task-envelope reading (`lineage.py`):**

- **Root causes verified:**
  1. `code_mode/kernel_main.py::_execute` serialized the final expression only as `repr(result)` in `"value"`, turning `True` into `"True"`, `"pass"` into `"'pass'"` (`outcome_value_invalid`), and `{"ok": True}` into a string (`measurement_field_unknown` on `value.ok`).
  2. `native_code.py::native_run_code` omitted `"value"`, `"value_repr"`, `"output"`, `"error"`, and `"duration_ms"` from settled background `run_python` payloads.
  3. `tools/servers/shell_output.py` emits `stdout` as raw `str` (spilling large streams to `stdout_spill.path`), and `NativeTools` wraps foreground `shell_bash`, `wait_tasks`, `get_task_result`, and `TaskHistory` entries inside a 3-layer `ClientGetTaskResult` / `CallToolResult` envelope (`result.result.structuredContent`); `structured_wire_bound._envelope` also dropped `handle` and small `value` payloads when verbose `stdout`/`output` exceeded 32 KiB.
- **Unified design implemented once where values are produced and read:**
  - `code_mode/kernel_main.py`, `code_mode/tool.py`, `code_mode/presentation.py`, `native_code.py`: `_execute` emits a cycle-safe, `allow_nan=False`-clean JSON-structured `"value"` (primitives, `PathLike`, `numpy` scalars and small arrays `<=256` elements, dicts/lists/tuples) alongside `"value_repr"` across both foreground and settled background `run_python`; `model_text` and human presentation render `"value_repr"`.
  - `structured_wire_bound.py`: `_envelope` preserves `handle`, `status`, `exit_code`, and compact `value` (`<=8 KiB`) when verbose `output`/`stdout` triggers the 32 KiB wire cap.
  - `tool_execution_projection.py` + `science_log/lineage.py`: `resolve_call_structured_result`, `decode_task_observer_result`, and `unwrap_call_tool_result` in `tool_execution_projection.py` provide one shared unwrap path (reusing `_inlined_call_tool_result` and `settled_tool_result`) across projection and science-log lineage for foreground `TaskAwareClient` envelopes, settled background tasks in `app.state.task_history` (including bare `{"handle": "task_..."}` receipts backed by `ClientGetTaskResult`), and still-running tasks (refused with `call_still_running: call:... is still running; its result is not in yet` rather than `measurement_field_unknown`); `_field` also reads saved `result_path` / `result_file.path` JSON files and `stdout_spill` / `stderr_spill` files, parses JSON strings on sub-field walks (`stdout.no_match`, `stdout.by_entry.0.matching`), and coerces integer `exit_code` at leaf (`0 -> "pass"`, non-zero `-> "fail"`).

## Where this stands

Updated after completing all code, UI, i18n, recipe, export, and journey tracks on `claude/pensive-carson-bs4jtd-checks` across `clio-schemas`, `external/gact-tui`, `external/clio-agent-marketplace`, and `clio-agent`. No plan text was changed.

**Implemented and statically verified across all four repositories** (`ruff check`, `ruff format --check`, `mypy --platform linux src/`, `clio-agent plugin check` 98/98, `export-docs-markdown.mjs --check`, `pnpm typecheck`, and `pnpm lint` including `check_i18n_catalogs` and `check_el_placeholder_articles` all exit 0):

- **CK1 to CK11, CK13, CK14, SL9, SL12, SL14 (`clio-agent` + `clio-schemas` `0f6536ce`):** Check entries, cited-call outcomes, multi-idea outcomes (`SL14`), person approval on supersede/withdraw/waive (`CK4`/`CK5`/`SL9`), conclusion gate + reader facts + `ConclusionFields.answer`, plan checklist binding (`CK9`–`CK11`), `study://<study>/checks` table source (`CK13`), cross-study `list_studies` / `query_log(study=...)` / `builds_on` (`SL12`), unified `finish_state.stop_decision` + `unsettled` (`develop` reconciliation), and structured `run_python` / `shell_bash` / native task-envelope reading (`lineage.py`).
- **SL10 (`clio-agent` + `gact-tui`):** Ephemeral `study-report-side` report writer (`science_log/report.py`, `side_sessions.py`, `plan_acl.py`, `session_tool_posture.py`, `POST /v1/sessions/{sid}/science-log/report`) writing `studies/<study>/report.md` through `ArtifactKind.REPORT` (`v1`, `v2`, ...) with `<!-- clio-study-report: {...} -->`, raw `e_...` prose scrubbing, `science-entry://<study>/<entry_id>` citation chips rendered via `StudyView.nameOf`, server-compiled `## Checks` table from `study://<study>/checks`, `Version {v}` / `from # log entries` FrameBar facts, and `StudyReportOutOfDateBar` (`Write again`) in the ordinary commentable document viewer.
- **CK12, SL1–SL12, SL14 (`gact-tui`):** Plain-English SL1 vocabulary (`science-study-view.ts`), four modes (`Map`, `Findings`, `Checks`, `Explore`), `StudyHeader` (`SL3`), two-axis scrollable `ScienceMap` with `Behind the answer` scope and minimap (`SL4`/`SL5`), `ScienceFindings` with `Needs you` question card and `Builds on` (`SL6`/`SL9`/`SL12`), `ScienceHowWeKnow` (`SL7`), sticky `ScienceChecksGrid` with `RunDrawer` (`SL8`), keyboard/mouse/double-click `PaneResizeHandle` and `.clio-scrollbar` (`SL11`), Science log tool operation presentation (`tool-operation-contract.ts`, `catalog-toolset.tsx`), dead `study-graph*` / `science-log-views.tsx` / `study-tree.tsx` removed (`SQ13`), and all 12,475 locale entries translated across `en`, `es`, `ja`, and `el` (`0` missing).
- **CK15 & SL13/SL14 (`clio-agent-marketplace`):** Method guidance in `plugins/science-log/skills/run-a-study/SKILL.md`, `plugins/science-log/ai.iowarp.clio/prompt/method.md`, and `plugins/scientific-method/skills/experimental-design/SKILL.md`, plus `check-held-out-prediction` (`plugins/hidden-law-bench`) and `check-run-as-configured` (`plugins/clio-relay`), with zero hardcoded study numbers or solver units (`CQ21`).
- **CK16 & CQ20 (`clio-agent`):** Call-reference and JSON/regex tool-result expansion in `scripts/scripted_model_server.py`, end-to-end check-gate journey `e2e/test_science_checks_journey.py`, repaired test citations in `docs/design/sdk/science-ledger.md`, session export `science_log` JSON + `<section id="science-log">` HTML (`session_export.py`, `session_export_document.py`), and `seed_study.py` writing `wing.step` `v1`–`v7` artifact lineage for the 50-run large study.

**Remaining work:**

- Run live qualification rows on the isolated Windows stack (ports `18801`–`18804`, provider `copilot`): re-verify `CQ1` and run `CQ2`–`CQ20` and `SQ1`–`SQ12`, `SQ14`–`SQ21` (with `CQ11`–`CQ15`, `SQ15`–`SQ18`, and `SQ21` on both Copilot's Claude Sonnet and Claude Opus per SL13, and `CQ16` on the relay site).
- Update the site's Science log page and following-work session plan section with captures from the live runs and re-export `src/clio_agent/plugins/builtin/guide/` (Done 5).

**Waiting on.** Nothing.

## Decisions

One row per decision.

| ID | Implemented in | Evidence |
| --- | --- | --- |
| CK1 | `science_log/entries.py` (`CheckFields`, `LINKS["check"]`, `STATUSES["check"]`) | `tests/test_gact/test_science_log_contract.py::test_a_check_is_refused_without_basis_serves_or_with_two_statements`, `::test_the_log_read_carries_every_entry_type` |
| CK2 | `entries.py` (`Outcome`, the `check` link), `store.py::_check_outcome_pair`, `lineage.py::_outcome`, `outcome_value`, `code_mode/kernel_main.py` | `::test_an_outcome_is_copied_from_a_cited_call_and_never_typed`, `::test_lineage_reads_structured_run_python_json_stdout_and_native_task_envelopes` |
| CK3 (as SL14 reads it) | `science_log/checks.py::check_facts`, applied by `ScienceLog.effective` through `derive` | `::test_a_check_keeps_every_outcome_under_its_idea`, `::test_a_check_written_after_its_run_says_so` |
| CK4 | `store.py::_record_superseded_locked`, `approval_for_write`, `_check_supersede`; `science_log/approval.py` | `::test_superseding_asks_only_after_an_outcome` |
| CK5 | `store.py::approval_for_status`, `_check_status`; `tools.py::set_status`; `approval.py::ask_person` | `::test_a_waive_carries_the_persons_answer` |
| CK6 | `lineage.py` keeps the author-or-delegate rule for every cited call, the outcome's call included | `::test_the_refusals_that_guard_links_citations_and_sources` (`lineage_call_outside_branch`) |
| CK7 | No limit exists in code; the budget charge in `store.py::_charge` is unchanged | `::test_a_budget_is_charged_by_every_observation` |
| CK8 (rules two and three as SL14 reads them) | `checks.py::gate_conclusion`, called from `ScienceLog.write`; `ConclusionFields.unvalidated` and `ConclusionFields.answer` | `::test_the_conclusion_gate_names_the_checks_and_records_each_stop`, `::test_a_failed_evidence_check_informs_and_does_not_refuse`, `::test_no_run_overtakes_another_across_ideas` |
| CK9 | `store.py::_bind_plan_item` (`plan_missing`, `plan_item_unknown`, `check_statement_with_plan_item` in `entries.py`) | `::test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it` |
| CK10 (as SL14 reads it) | `gact/plan_checks.py::bound_items`, `plan_checklist.rows_with` and `refuse_bound_evidence` (`plan_evidence_bound`) | `::test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it` |
| CK11 (as SL14 reads it) | `session_plan.update_plan` (`plan_checks_open`, recorded as a stop), `plan_reminder._reminder_text`, `goal_evidence._working_state`, `goal._JUDGE_INSTRUCTIONS`, `science_log/finish_state.py`, `science_log/unsettled.py` | `::test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it`, `::test_finish_state_unifies_unsettled_and_narrows_work_after_last_entry` |
| CK12 (as SL1–SL11 redesign it) | `gact-tui`: `packages/core/src/v3/science-log.ts`, `web/src/components/clio/science-{study-view,log-tab,log-filter-bar,map,map-layout,findings,checks-grid,how-we-know,marks}.tsx`; `clio-agent`: `session_export.py`, `session_export_document.py` | `tests/test_gact/test_science_log_contract.py::test_session_export_renders_science_log_and_checks_section`; live in `SQ1`–`SQ12`, `CQ20` |
| CK13 | `clio-agent`: `science_log/sources.py::_check_rows`, `routes/study_sources.py`; `clio-schemas` `0f6536ce` (`0.9.14`); `gact-tui`: `table-query-rows.ts` | `::test_the_study_sources_have_their_rows`; live in `CQ19` |
| CK14 | `tools.py::query_log` (entries come from `effective`, so a check carries `derived`; `type` accepts `check`) | `::test_the_log_read_carries_every_entry_type`, `::test_a_study_reads_another_study_of_its_workspace_and_cites_only_its_own` |
| CK15 | `clio-agent-marketplace`: `plugins/science-log/skills/run-a-study/SKILL.md`, `plugins/science-log/ai.iowarp.clio/prompt/method.md`, `plugins/scientific-method/skills/experimental-design/SKILL.md`, `plugins/hidden-law-bench/skills/check-held-out-prediction/{SKILL.md,scripts/check_held_out.py}`, `plugins/clio-relay/skills/check-run-as-configured/{SKILL.md,scripts/check_run_as_configured.py}` | `clio-agent plugin check` 98/98; `CQ21/search.txt`; live in `CQ11`–`CQ16`, `SQ15`–`SQ18`, `SQ21` |
| CK16 | `scripts/scripted_model_server.py` (`tool_outcomes`, `{{call_ref:...}}`, `{{tool_json:...}}`), `e2e/test_science_checks_journey.py`, `docs/design/sdk/science-ledger.md` | `ruff check`, `mypy --platform linux src/`; CI journey suite |
| SL1 | `gact-tui`: `science-study-view.ts` (`StudyView`, `nameOf`, SL1 entry/state vocabulary), `science-log-model.ts`, `locales/{en,es,ja,el}/messages.po`; `clio-agent`: `science_log/report.py`, `session_export_document.py` | `pnpm lint` (`check_i18n_catalogs`, `check_el_placeholder_articles`); live in `SQ12`, `SQ21` |
| SL2 | `gact-tui`: `science-log-filter-bar.tsx`, `science-log-tab.tsx` (`Map`, `Findings`, `Checks`, `Explore`); `study-graph*`, `science-log-views.tsx`, `study-tree.tsx` deleted | `SQ13/search.txt`; live in `SQ1`–`SQ6` |
| SL3 | `gact-tui`: `StudyHeader` in `science-log-filter-bar.tsx`, `StudyHeaderFacts` in `science-study-view.ts` | Live in `SQ1`, `SQ9`, `SQ10` |
| SL4 | `gact-tui`: `science-map-layout.ts`, `science-map.tsx` (columns by question -> ideas -> runs -> answer, two-axis `.clio-scrollbar`, zoom, minimap, opens at answer) | Live in `SQ1`, `SQ2` |
| SL5 | `gact-tui`: `Behind the answer` / `Whole study` scope toggle and card count in `science-map.tsx` and `science-map-layout.ts` | Live in `SQ3` |
| SL6 | `gact-tui`: `science-findings.tsx` (Answer, Targets, Evidence checks, Ideas, Open questions & disagreements, Stopped attempts) | Live in `SQ4` |
| SL7 | `gact-tui`: `science-how-we-know.tsx` (claim -> run -> tool call, workspace files, other checks on that run) | Live in `SQ5` |
| SL8 | `gact-tui`: `science-checks-grid.tsx` and `RunDrawer` (sticky names/states, opens at newest run, cell selects run + field) | Live in `SQ6` |
| SL9 | `clio-agent`: `store.py::_record_stop_locked`, `stops`, `answered_by`, `routes/science_log.py`; `gact-tui`: `Needs you` question card in `science-findings.tsx`, `Stops` row in `science-checks-grid.tsx` and `science-map.tsx` | `::test_the_conclusion_gate_names_the_checks_and_records_each_stop`, `::test_a_waive_carries_the_persons_answer`; live in `SQ8`, `SQ9` |
| SL10 | `clio-agent`: `science_log/report.py`, `side_sessions.py`, `runtime/plan_acl.py`, `agents/session_tool_posture.py`, `routes/science_log.py`; `gact-tui`: `use-science-log.ts`, `study-report-banner.tsx`, `file-text-view.tsx`, `workspace-text-view.tsx`, `markdown-content-reference.ts`, `markdown-content-link.tsx` | `::test_compile_study_report_replaces_raw_ids_and_appends_server_checks_table`, `::test_save_study_report_versions_artifact_and_detects_out_of_date`, `::test_report_writer_acl_allows_reads_and_write_study_report_only`; live in `SQ10`, `SQ11` |
| SL11 | `gact-tui`: `PaneResizeHandle` in `science-marks.tsx`, `science-checks-grid.tsx`, `science-log-tab.tsx`, `.clio-scrollbar` across scrolling regions | Live in `SQ7` |
| SL12 | `clio-agent`: `tools.py::_study_to_read`, `list_studies`, `store.py::workspace_studies`, `_check_cross_study`, `entries.py` (`builds_on`); `gact-tui`: `Builds on` in `science-findings.tsx` and `science-map.tsx` | `::test_a_study_reads_another_study_of_its_workspace_and_cites_only_its_own`; live in `SQ14`, `SQ15` |
| SL13 | `clio-agent-marketplace`: `run-a-study/SKILL.md`, `science-log/ai.iowarp.clio/prompt/method.md`, `experimental-design/SKILL.md` | Live across Copilot Sonnet and Opus in `CQ11`–`CQ15`, `SQ15`–`SQ18`, `SQ21` |
| SL14 | `clio-agent`: `checks.py` (`check_facts`, `conclusion_facts`, `gate_conclusion`, `open_checks`), `entries.py` (`arises_from`), `scripts/cloud/seed_study.py`; `gact-tui`: `science-study-view.ts`, `science-findings.tsx`, `science-map.tsx` | `::test_a_check_keeps_every_outcome_under_its_idea`, `::test_no_run_overtakes_another_across_ideas`; live in `CQ3`, `CQ6`, `SQ18`–`SQ21` |

## Qualification rows

One row per qualification row, with commands, session ids, entry ids, the model, and the
evidence path. Judgement rows and SQ15 to SQ18 and SQ21 have an entry per model.

| ID | Model | Result | Commands, sessions, entries | Evidence |
| --- | --- | --- | --- | --- |
| CQ1 | `copilot/gpt-6.2-sol` | Passed (mechanism verified with a tool-directed prompt; not evidence of agent judgement) | session `sess_62fb21e9854d` (`model.provider_id="copilot"`, `model.model_id="gpt-6.2-sol"`), study `e_2b3054409d4a`; refusals `entry_fields_invalid` (no `basis`), `entry_links_invalid` (no `serves`), `check_statement_with_plan_item` (both `plan_item` and `statement`); nothing written for the three (`entries: 2`, only question + plan) | `CQ1/{1440,390}-map.png`, `CQ1/sess_62fb21e9854d.html`, `CQ1/{session,science-log,messages,study-checks}.json` |
| CQ3 | `copilot/gpt-6.2-sol` | Passed (mechanism verified with a tool-directed prompt; not evidence of agent judgement) | session `sess_1bcd1e662c35` (`model.provider_id="copilot"`, `model.model_id="gpt-6.2-sol"`), study `e_1f8dcd3de0c1`, check `e_cf150ae7a7b5`; resolved 3 times under idea `e_1bf5b58359be` (`run_python` `False` -> `fail`, `TaskAwareClient` `shell_bash` `exit 1` -> `fail`, MCP `write_file` `created: true` -> `pass`): `state: "mixed"`, `runs: 3`, outcomes `[fail, fail, pass]` | `CQ3/{1440,390}-{map,checks}.png`, `CQ3/sess_1bcd1e662c35.html`, `CQ3/{session,science-log,messages,study-checks}.json` |
| CQ21 | n/a (static diff scan) | Passed | Diff scan of `clio-agent/src/` and `external/gact-tui/{packages,web/src}` against `origin/claude/pensive-carson-bs4jtd` for domain solver names, units, or hardcoded tolerances: 0 matches | `CQ21/search.txt` |
| SQ2 | `copilot/gpt-6.2-sol` (session + report writer) | Passed | Seeded 50-run study (`scripts/cloud/seed_study.py --agent http://127.0.0.1:18801`, session `sess_37f93d08d6ec`, study `e_9acbec452516`, 160 entries); `ui_check.mjs` at `1440×900` and `390×844 --touch`: opens on `Map` with Answer card in view (`3388×1548` scroll plane, `.clio-scrollbar` on both axes), minimap visible and drags viewport, 0 day labels, 0 idea-to-idea lines, 0 console/request errors | `SQ2/{1440,390}-map-open.png`, `SQ2/{1440,390}-map-top-left.png`, `SQ2/telemetry-{1440,390}.json`, `large-study/sess_37f93d08d6ec.html` |
| SQ3 | `copilot/gpt-6.2-sol` | Passed | `sess_37f93d08d6ec` (`e_9acbec452516`) at `1440×900` and `390×844 --touch`: switching `Whole study` (`69 cards`) to `Behind the answer` prunes map to only cards on a path to cited entries and updates toolbar count to `23 cards` | `SQ3/{1440,390}-behind-answer.png`, `SQ2/telemetry-{1440,390}.json` |
| SQ4 | `copilot/gpt-6.2-sol` (large study half; `CQ11` half pending) | In progress (large study verified) | `sess_37f93d08d6ec` (`e_9acbec452516`) at `1440×900` and `390×844 --touch`: `Findings` scrolls as one list in SL6 order (Answer with multi-version `wing.step` v6/v7 fact line -> Targets -> Evidence -> Open -> Not checked -> Ideas tried -> earlier question groups); clicking a row opens `How we know` | `SQ4/large-{1440,390}-findings-top.png`, `SQ4/large-{1440,390}-findings-earlier-question.png`, `SQ4/large-{1440,390}-how-we-know.png` |
| SQ6 | `copilot/gpt-6.2-sol` | Passed | `sess_37f93d08d6ec` (`e_9acbec452516`) at `1440×900` and `390×844 --touch`: `Checks` grid opens at newest run (`Run 50`, `scrollLeft: 1105/1115` on desktop; `Runs 48–50` visible beside clamped sticky check column on `390×844`), scrolls back to `Run 1` with sticky names/states fixed (`x: 57 -> 57`), and selecting a cell opens `RunDrawer` showing check, measured value, `the result's field ok`, timing, and actions | `SQ6/{1440,390}-checks-newest.png`, `SQ6/{1440,390}-checks-first-run.png`, `SQ6/{1440,390}-checks-run-drawer.png` |
| SQ7 | `copilot/gpt-6.2-sol` | Passed | `sess_37f93d08d6ec` (`e_9acbec452516`) at `1440×900`: `How we know` separator (`432 -> 516` drag `-> 892` keys `-> 432` double-click), `Checks` name separator (`420 -> 480` drag `-> 496` ArrowRight `-> 160` Home `-> 720` End `-> 420` double-click), and `RunDrawer` top separator (`260 -> 310 -> 326 -> 140 -> 640 -> 260`) all resize and reset cleanly | `SQ7/1440-how-we-know-{resized,reset}.png`, `SQ7/1440-checks-{resized,reset}.png`, `SQ2/telemetry-1440.json` |
| SQ12 | `copilot/gpt-6.2-sol` (large study + report half; `CQ11` + `es`/`ja`/`el` pending) | In progress (large study + report verified) | `sess_37f93d08d6ec` (`e_9acbec452516`) + `POST /v1/sessions/sess_37f93d08d6ec/science-log/report` (`version: 1`, `artifact_c6374ac3bb164a94a1b93a7901dfd440`, 160 entries): 0 raw `e_...` IDs in tab or report prose; SL1 words (`Idea`, `Run`, `Answer`, `Target`, `Met`, `Evidence`, `Passed`, `Failed`, `Not checked`, `Question changed`) used throughout; clicking `[Lift run]` chip in `report.md` opens `Run 45, Lift 121 N` on the Map at `1440×900` and `390×844` | `SQ12/large-{1440,390}-explore.png`, `SQ12/large-{1440,390}-report-open.png`, `SQ12/large-1440-report-checks-table.png`, `SQ12/large-{1440,390}-citation-entry-opened.png`, `SQ12/large-report.md` |
| SQ13 | n/a (static code scan) | Passed | File and import scan across `external/gact-tui/{web,packages}` for `study-graph*`, `science-log-views.tsx`, and `study-tree.tsx`: 0 files, 0 imports/references | `SQ13/search.txt` |
| CQ-L1 | n/a | Run by a person on a site this session cannot reach | | |

## Changes to the plan's text

None yet.

## Notes on choices the plan leaves open

- Withdrawing a check that already has an outcome asks the person, as superseding one does
  (CK4's reason: a criterion is not set aside after its result without someone seeing it).
  Withdrawing a check with no outcome asks nothing.
- A person's "no" to a waive or a changed criterion is a `stop` entry with the reason
  `not_approved` and who answered; a "yes" is on the status entry it allowed (SL9).
- A conclusion in a study with no check at all needs an `unvalidated` line
  (`validation_missing`), which is CK8's third rule read literally.
