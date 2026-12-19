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
  - `science_log/lineage.py`: `find_call` and `_field` transparently unwrap `NativeTools` 3-layer `ClientGetTaskResult` / `CallToolResult` envelopes, settled `TaskHistory` receipts (`accepted: True`, `backgrounded`, `moved_to_background`, or bounded task handles), saved `result_path` / `result_file.path` JSON files, and `stdout_spill` / `stderr_spill` files; parse JSON strings on sub-field walks (`stdout.no_match`, `stdout.by_entry.0.matching`); coerce integer `exit_code` at leaf (`0 -> "pass"`, non-zero `-> "fail"`); and return plain-English `FieldLookupError` messages when a task is still running, non-JSON `stdout` is sub-indexed, or a field is missing.

## Where this stands

Updated 19 December 2026, at a save-and-stop the coordinator asked for (the work moves to
another tool). Everything below is committed and pushed. No plan text was changed.

**Implemented and tested** (contract test `tests/test_gact/test_science_log_contract.py`,
16 passed; `ruff check`, `ruff format --check`, `mypy src/` clean in clio-agent):

- CK1 to CK8 and CK14 with SL14's reading; the record of stops (SL9, log side); reading
  another study and `builds_on` (SL12, log side); `arises_from` (SL14).
- CK9 to CK11, plan binding: `gact/plan_checks.py`, `plan_checklist.py`, `session_plan.py`,
  `plan_reminder.py`, `goal_evidence.py`, `goal.py`, the core `planning` skill.
- CK13: `study://<study>/checks` rows in clio-agent; the URI pattern in clio-schemas
  `62108752` (0.9.12; its `pytest`, `ruff`, `pyright`, `export --verify` and `tsc` pass),
  pinned from clio-agent's `pyproject.toml` and `uv.lock`.
- CQ1 on Sonnet, live.

**Implemented, not tested and never seen in a browser** (gact-tui `d926a5fb`; `pnpm typecheck`
passes; `pnpm lint` passes up to the catalog check, which fails because the 143 new
messages have no Spanish, Japanese or Greek translation yet; no screenshot was taken):

- Core schema: `packages/core/src/v3/science-log.ts` (`check`, `derived`, `status_by`,
  `stops`, `builds_on`, `questions`); the `checks` source in `table-query-rows.ts` and
  `session-export-snapshot.ts`.
- `web/src/components/clio/science-study-view.ts`: the study in SL1's words (ideas and runs
  numbered, check states, header facts, `nameOf`, the answer's facts line).
- `science-map-layout.ts` and `science-map.tsx` (SL4, SL5): a port of `Draw` from
  `build_scale.py`, scope, zoom, minimap, opening at the answer.
- `science-findings.tsx` (SL6, the waiting question of SL9, Builds on of SL12),
  `science-how-we-know.tsx` (SL7), `science-checks-grid.tsx` with `RunDrawer` (SL8),
  `science-marks.tsx` (`PaneResizeHandle` for SL11, marks, state tags).
- `science-log-filter-bar.tsx` (`StudyHeader`, SL3, four modes of SL2) and
  `science-log-tab.tsx` rewired. `ENTRY_TYPE_LABELS` now uses SL1's words.
- The Lineage mode is deleted: `study-graph.tsx`, `study-graph-layout.ts`,
  `study-graph-model.ts` and `science-log-views.tsx` are gone and nothing imports them
  (SQ13 not yet recorded as a row).
- `scripts/cloud/seed_study.py` and `docs/design/evidence/science-checks-2026-12/large-study/study.json`
  (the large study of `build_scale.py` as data). The seeder ran once with the agent stopped
  and wrote 50 runs, 20 ideas, 18 checks, 2 questions, a reframe, 2 conflicts and an
  accepted conclusion through the tools; the log read returned them after a restart
  (session `sess_21ac53974520`, study `e_41ca8b825472`, on this machine only). It records
  no artifact versions, so the board's "wing.step v6, v7" line has nothing behind it yet.

**Known loose ends in that code:** `t` macros with member expressions need `ph` names
(docs/i18n.md); `science-how-we-know.tsx` has one over-long `t` expression in the
"cites no run" branch; `onWriteReport` is a prop of `StudyHeader` with nothing behind it;
the Map estimates card heights from text length and clamps lines; `StudyTree`
(`study-tree.tsx`) is imported by nothing, so CK12's "Study tree" bullet is met by the
Map's question card (targets as named marks) and not by that component.

**Not started:**

- SL10, the report writer (a side-session posture in `gact/side_sessions.py`, the
  server-filled checks table, the viewer's labels, version, Out of date and Write again).
- CK15: the method text in `run-a-study`, `science-log.method`, `experimental-design`, and
  the recipes `check-held-out-prediction` (`hidden-law-bench`) and `check-run-as-configured`
  (`clio-relay`). The marketplace branch holds only the earlier one-line commit `11eef7a`.
- CK16's `e2e/` journey (the scripted model has no way to put an earlier call's id into a
  later call's arguments; that needs adding to `scripts/scripted_model_server.py`) and the
  `science-ledger.md` corrections.
- The translations and `ph` names for the new copy; the SL11 handle on any pane not listed.
- Every qualification row except CQ1 on Sonnet: CQ2 to CQ21, SQ1 to SQ21, on both models
  where SL13 asks. CQ16's relay site was not attempted. The site pages (Done 5).

**How to run.** Stack: `bash scripts/cloud/stack.sh start`, detached (it holds stdout);
the UI build needs `pnpm --filter @clio/hdf5-viewer build` once in `external/gact-tui`.
Live turns: `.claude/skills/verifier-clio/scripts/agent.py` (`workspace`, `session --agent
clio/science --add hidden-law-bench --approval bypass`, `say`). Large study:
`stack.sh agent-stop`, `uv run --no-sync python scripts/cloud/seed_study.py <study.json>
--workspace <id>`, `stack.sh agent-start`.

**Waiting on.** Nothing.

## Decisions

One row per decision. Empty rows are not yet implemented.

| ID | Implemented in | Evidence |
| --- | --- | --- |
| CK1 | `science_log/entries.py` (`CheckFields`, `LINKS["check"]`, `STATUSES["check"]`) | `tests/test_gact/test_science_log_contract.py::test_a_check_is_refused_without_basis_serves_or_with_two_statements`, `::test_the_log_read_carries_every_entry_type` |
| CK2 | `entries.py` (`Outcome`, the `check` link), `store.py::_check_outcome_pair`, `lineage.py::_outcome`, `outcome_value` | `::test_an_outcome_is_copied_from_a_cited_call_and_never_typed` |
| CK3 (as SL14 reads it) | `science_log/checks.py::check_facts`, applied by `ScienceLog.effective` through `derive` | `::test_a_check_keeps_every_outcome_under_its_idea`, `::test_a_check_written_after_its_run_says_so` |
| CK4 | `store.py::_record_superseded_locked`, `approval_for_write`, `_check_supersede`; the question in `science_log/approval.py` | `::test_superseding_asks_only_after_an_outcome` |
| CK5 | `store.py::approval_for_status`, `_check_status`; `tools.py::set_status`; `approval.py::ask_person` | `::test_a_waive_carries_the_persons_answer` |
| CK6 | No rule added: `lineage.py` keeps the author-or-delegate rule for every cited call, the outcome's call included | `::test_the_refusals_that_guard_links_citations_and_sources` (`lineage_call_outside_branch`) |
| CK7 | No limit exists in code; the budget charge in `store.py::_charge` is unchanged | `::test_a_budget_is_charged_by_every_observation` |
| CK8 (rules two and three as SL14 reads them) | `checks.py::gate_conclusion`, called from `ScienceLog.write`; `ConclusionFields.unvalidated` | `::test_the_conclusion_gate_names_the_checks_and_records_each_stop`, `::test_a_failed_evidence_check_informs_and_does_not_refuse`, `::test_no_run_overtakes_another_across_ideas` |
| CK9 | `store.py::_bind_plan_item` (`plan_missing`, `plan_item_unknown`, `check_statement_with_plan_item` in `entries.py`) | `::test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it` |
| CK10 (as SL14 reads it) | `gact/plan_checks.py::bound_items`, `plan_checklist.rows_with` and `refuse_bound_evidence` (`plan_evidence_bound`) | same test |
| CK11 (as SL14 reads it) | `session_plan.update_plan` (`plan_checks_open`, recorded as a stop), `plan_reminder._reminder_text`, `goal_evidence._working_state`, `goal._JUDGE_INSTRUCTIONS` | same test; live in CQ14 |
| CK13 | clio-agent `science_log/sources.py::_check_rows`, `routes/study_sources.py`; clio-schemas `a2ui/v0_9_1/components.py`, `a2ui/catalog_bounded.py` at `62108752` | `::test_the_study_sources_have_their_rows`; clio-schemas `pytest` 709 passed |
| CK14 | `tools.py::query_log` (entries come from `effective`, so a check carries `derived`; `type` accepts `check`) | `::test_the_log_read_carries_every_entry_type`, `::test_a_study_reads_another_study_of_its_workspace_and_cites_only_its_own` |
| SL9 (the record; the tab's part is not built) | `store.py::_record_stop_locked`, `stops`; a `stop` meta entry; `answered_by` on the status entry; `routes/science_log.py` (`stops`, `questions`) | `::test_the_conclusion_gate_names_the_checks_and_records_each_stop`, `::test_a_waive_carries_the_persons_answer` |
| SL12 (tools and the cross-study link; the tab's part is not built) | `tools.py::_study_to_read`, `list_studies`; `store.py::workspace_studies`, `_check_cross_study`; `entries.py` (`builds_on`) | `::test_a_study_reads_another_study_of_its_workspace_and_cites_only_its_own` |
| SL14 (the log's part) | `checks.py` (`check_facts`, `conclusion_facts`, `gate_conclusion`, `open_checks`); `entries.py` (`arises_from`) | `::test_a_check_keeps_every_outcome_under_its_idea`, `::test_no_run_overtakes_another_across_ideas` |

## Qualification rows

One row per qualification row, with commands, session ids, entry ids, the model, and the
evidence path. Judgement rows and SQ15 to SQ18 and SQ21 have an entry per model.

| ID | Model | Result | Commands, sessions, entries | Evidence |
| --- | --- | --- | --- | --- |
| CQ1 | claude-sonnet-5-5 | Passed (mechanism verified with a tool-directed prompt; not evidence of agent judgement) | session `sess_91bb59200b0f`, study `e_2999737c9113`; refusals `entry_fields_invalid` (no basis), `entry_links_invalid` (no serves), `check_statement_with_plan_item`; nothing written for the three (the accepted check is `e_4fdea497b98a`) | `CQ1/sonnet-turn.txt` |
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
