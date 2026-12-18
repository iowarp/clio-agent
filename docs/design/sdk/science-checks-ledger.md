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
- **In progress.** Reading the earlier builder's commit `2a18fc34` against the plan and SL14.
- **Next.** CK1 to CK8 and CK14 with SL14's reading, the contract test, push, report to the
  coordinator. Then plan binding, the study source, the tab, stops and decisions, the report
  writer, reading another study, the method text and recipes, the journey, the site pages
  and every qualification row.
- **Waiting on.** `iowarp/clio-agent-marketplace` and `iowarp/clio-schemas` could not be
  attached to this session (the attach was denied on 18 December), so nothing can be read
  from or pushed to them yet. clio-agent and gact-tui are attached.

## Decisions

One row per decision. Empty rows are not yet implemented.

| ID | Implemented in | Evidence |
| --- | --- | --- |

## Qualification rows

One row per qualification row, with commands, session ids, entry ids, the model, and the
evidence path. Judgement rows and SQ15 to SQ18 and SQ21 have an entry per model.

| ID | Model | Result | Commands, sessions, entries | Evidence |
| --- | --- | --- | --- | --- |
| CQ-L1 | n/a | Run by a person on a site this session cannot reach | | |

## Changes to the plan's text

None yet.
