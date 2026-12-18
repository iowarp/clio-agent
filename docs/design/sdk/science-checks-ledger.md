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

Integration branch: `claude/pensive-carson-bs4jtd` in every repository. Coordinator:
session `session_01BHQAwsP6ido38KV6CcmvFu`.

## Where this stands

Updated 18 December 2026.

- **Done.** Setup: clio-agent and gact-tui checked out on the branch; the handoff folder
  unpacked to `/home/user/handoff/clio-verification-handoff/` with untouched copies in
  `plans.orig/` and `briefs.orig/`; the brief and the plan read in full.
- **Done.** The earlier builder's commit `2a18fc34` was read against the plan and SL14 and
  kept: it implements CK1 to CK8 and CK14 with SL14's reading, the record of stops (SL9),
  reading another study (SL12) and the checks source rows (CK13, clio-agent side). Its
  contract test had one wrong assertion (the error envelope's key), now fixed. 14 tests
  pass; `ruff check`, `ruff format --check` and `mypy src/` are clean.
- **Done.** Plan binding (CK9 to CK11): `gact/plan_checks.py`, `plan_checklist.rows_with`,
  `session_plan.update_plan`, `plan_reminder`, `goal_evidence`, `goal.py`, the core
  `planning` skill. Contract test `::test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it`.
- **Done.** CK13 in clio-schemas (`62108752`, version 0.9.12, `study://<study>/checks` in the
  A2UI source pattern, corpus row `DataTable-study-checks-source`), pinned from clio-agent.
- **Done.** CQ1 on Sonnet, live (evidence `CQ1/sonnet-turn.txt`, session `sess_91bb59200b0f`).
- **In progress.** The redesigned tab in gact-tui (SL1 to SL8, SL11): core schema, a study
  model in the person's words, the Map layout (a port of `Draw` in `build_scale.py`),
  Findings, Checks grid, How we know. Nothing of it is committed yet.
- **Next, in this order.** The tab; deleting the Lineage mode (SQ13); the export's checks
  section (CK12); the report writer (SL10: a side-session posture in clio-agent plus the
  viewer in gact-tui); the method text and the two recipes in the marketplace (CK15); the
  `e2e/` journey (CK16; the scripted model needs a way to put an earlier call's id into a
  later call's arguments); `science-ledger.md` corrections; the large-study fixture written
  through the log's write path; every CQ and SQ row; the site pages (Done 5).
- **How to run.** Stack: `bash scripts/cloud/stack.sh start` detached (it holds stdout);
  the UI build needs `pnpm --filter @clio/hdf5-viewer build` once in `external/gact-tui`.
  Live turns: `.claude/skills/verifier-clio/scripts/agent.py` (`workspace`, `session
  --agent clio/science --add hidden-law-bench --approval bypass`, `say`).
- **Waiting on.** Nothing. All four repositories are attached with push access.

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
