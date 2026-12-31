---
title: "Science log"
description: "Ask CLIO to answer a question by experiment, then follow its ideas, runs, checks, findings and report in the Science log."
source: https://clio.iowarp.ai/docs/science-log/
---

# Science log

Ask CLIO to answer a question by experiment, then follow its ideas, runs, checks, findings and report in the Science log.

Some questions are answered by experiment: running code, taking measurements, comparing conditions. An agent with the science log treats such a question as a study. It records what it learns in the study's **science log** as typed, linked entries, and you follow the study in the **Science log** tab. Each claim in the log points to the entries it rests on, each measurement points to the recorded tool calls that produced it, and each check records its outcome directly from the run that decided it.

## Ask for a study

Start a conversation with the **CLIO Science** agent, or with an agent built on it. See [Pick an agent for a conversation](https://clio.iowarp.ai/docs/agents-and-plugins/#pick-an-agent-for-a-conversation). To give another agent a science log, [add the `science-log` plugin](https://clio.iowarp.ai/docs/agents-and-plugins/#add-or-remove-plugins). It comes with CLIO's own marketplace and needs the `delegation` and `orchestration` plugins. An agent without it has no Science log: the tab is not offered, links to entries in a conversation are plain text, and what a study already holds is kept for when the plugin is back.

Then ask your question in your own words. This study started from a plain request:

```text
On the bench, find an arm length whose ten-cycle time is 18.0 seconds, to
within 0.15 seconds, and tell me how far I can trust it.
```

The agent is given a study method that works in any domain. It asks the agent to:

- write the question, declare the target and evidence checks before the runs that decide them, and form one hypothesis (**Idea**) for each competing explanation;
- run separate hypotheses on separate branches or as a [workflow](docs/flows.md#workflows) when independent exploration helps, or in the conversation itself for a compact study;
- in each branch, design the experiment, run it, and log every **Result** as an observation that cites the calls behind its measurements and check outcomes;
- analyze the measurements in its own code, record the evidence for or against each idea, and write a new idea (`arises_from`) when a run reveals behaviour no earlier idea predicted;
- close with an **Answer** (conclusion) whose claims cite the runs they stand on and explicitly name anything **Not checked** (`unvalidated`).

## What the log records

The tools record entries under their log names, while the **Science log** tab and written report show plain reader words:

| In the log | In the tab | What it holds |
|---|---|---|
| **Question** | **Question** | The statement, its scope, optional budget, and optional **Builds on** link to an earlier study in the same workspace. |
| **Hypothesis** | **Idea** | A testable claim, what result would refute it, an optional formula, and any runs or ideas it came from. Its status and reason appear as its **Verdict**. |
| **Experiment** | **Experiment** | The method and intended sample size under an idea. |
| **Check** | **Target** or **Evidence** | A criterion declared before the run that decides it, naming its role (`objective` target or `evidence` check), how it is tested, and where its criterion came from (`basis`), or binding an approved session plan item (`plan_item`). |
| **Observation** | **Result** | One run's measurements, conditions, recorded tool calls, and optional check outcome copied from a named field of a cited call's result. |
| **Evidence** | **Evidence** | The agent's reading of one or more runs, how strong it is, and which ideas it supports or refutes. |
| **Reframe** | **Question changed** | Why the question should change, linking the old question, the new one and the evidence. |
| **Conflict** | **Conflict** | A disagreement between results (including repeats on the same inputs) that the study did not resolve, linking both sides. |
| **Conclusion** | **Answer** | The direct answer, claims that cite entries, confidence, caveats, and any **Not checked** (`unvalidated`) lines. |

Nothing in the log is edited in place. When an idea is supported or refuted, or a check is replaced or waived, the log appends a status entry with its reason and who approved it.

## Checks, the conclusion gate, and what is not checked

Checks separate a goal the work was tuned to reach from an independent test of whether the result holds up:

- **Targets (`objective`)** state conditions the answer must meet, such as a period within `18.0 ± 0.15 s` or a defect fraction below a specification limit. A target reads **Met**, **Not met**, or **No result**.
- **Evidence checks (`evidence`)** test whether the finding can be trusted—an invariant, grid or mesh convergence, reproduction of a known case, a second solver, or a prediction at held-out conditions not used to fit the model. An evidence check reads **Passed**, **Failed**, **Inconclusive**, or **No result**.

**Verdicts come from recorded runs, never from prose.** When an agent resolves a check on a run, it names the cited call and the result field (`ok`, `verdict`, `exit_code`, or a nested JSON field). CLIO copies `pass`, `fail`, or `inconclusive` straight from that recorded call result. Every outcome is kept under the idea its run belongs to, so a failure under another idea never overwrites a passing run, and a lucky run elsewhere never hides a failing repeat on the same inputs.

**Changing or waiving a check asks you.** Before a check has any outcome, the agent can supersede it freely. Once a check has recorded an outcome, replacing or withdrawing it—or waiving a check at any time—pauses and asks you first. Your decision (`yes` or `no`) and attribution are recorded in the log; while the question waits, the header reads **Needs you** and **Findings** places the question at the top. Checks written after their run had already started (`declared_after_run`), changed after an outcome (`changed_after_outcome`), or bound from an approved session plan (`approved_in_plan`) carry fact icons explaining their history on hover.

**The conclusion gate.** When the agent writes a conclusion, CLIO checks three rules over the active question's checks:

1. **No check left open (`check_unresolved`)**: every standing check on the question has at least one recorded outcome (unless waived with your approval).
2. **Every target met (`objective_unmet`)**: for every standing target check, a claim in the conclusion cites a standing run under its idea whose outcome on that target is `pass`.
3. **Validation or explicit limits (`validation_missing`)**: either at least one evidence check has a settled `pass` or `fail` outcome, or the conclusion includes **Not checked** (`unvalidated`) lines naming what was not validated and why.

A failed evidence check **informs** the study and never blocks an honest conclusion—for example, refuting a textbook law or narrowing the temperature range over which a setting holds. When a conclusion attempt is refused by the gate (or a session plan is closed early with `plan_checks_open`), CLIO records the stop in the log and shows it in plain words on the **Map**, in **Findings**, and in **Checks**.

> **Note**
>
> When a question asks about conditions outside what the apparatus or solver can test—such as extrapolating beyond the bench's longest arm or omitting gust loads—the agent does not invent a fake check. Instead it records what could not be tested under **Not checked** (`unvalidated`), which satisfies `validation_missing` honestly and appears on the Answer card and in the report.

**Every conversation in the study is a branch.** Workflow steps, delegated children, and forks each write their own entries while reading the whole study. Across conversations in the same workspace, a new study can list earlier studies (`list_studies`), read their entries and checks (`query_log(study=...)`), and link its question to an earlier study with **Builds on**, while still citing only its own runs as outcomes and evidence.

## Open the Science log

1. Open the conversation that runs the study, or any step, child or fork in it.

2. Choose **Open workspace canvas** at the right of the session header.

3. Choose **Science log** in the bar at the canvas's side. A link to an entry, in a message or a report, opens the tab at that entry. Before the first question is written the tab says **No study yet**.

Below the research question, the header summarizes the study in one line: its status (**Concluded**, **Needs you**, or **In progress**), targets met, evidence checks passed, items **not checked**, and open conflicts, with **Write report** (or **Open report**) on the right.

The tab has four modes:

- **Map**: the study drawn left-to-right from recorded links—questions, ideas, experiments with their runs and outcome marks, verdicts, stops, and the answer.
- **Findings**: one scrolling reader list—any question waiting on you, the answer and its claims, **Targets**, **Evidence**, **Open** conflicts, **Not checked**, and **Ideas tried**.
- **Checks**: a matrix of every target and evidence check against every run in time order, with stops and decisions marked above.
- **Explore**: the study's live dashboards and views, plus branch-by-branch entry exploration.

## Read the Map

The study opens on **Map** with the **Answer** (or the newest card while running) in view. Each question forms a band: its targets sit on the question card, each **Idea** forms a column below it with its experiment cards and runs in time order, and the idea's **Verdict** sits beneath its runs. Lines connect experiment cards to the **Answer** when its claims cite runs in them. Switch between **Whole study** and **Behind the answer** to prune the map to only the cards on a path to cited entries, choose **Fit the whole study** for an overview, or drag in the minimap to move across large studies.

![Science log Map view maximized to 100% showing question bands, ideas, runs, and verdicts](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*Map view maximized to 100%, tracing how tested and replaced ideas lead to the study's verdict.*

## Inspect Findings and How we know

Choose **Findings** to read the outcome from top to bottom: the **Answer** and its reader facts (which idea and runs met the targets, whether multiple versions of a file were used, and whether repeats failed elsewhere), followed by **Targets**, **Evidence**, **Open** conflicts, **Not checked**, and **Ideas tried**.

Select any claim or check row to open **How we know** beside the list. It walks from the claim to the measured run, the check and basis that decided it, the exact tool call and duration that produced the verdict, any workspace files written, and other checks or earlier runs on the same check.

![CLIO at 50% split view showing the conversation on the left and the Science log Findings tab on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Findings at 50% split view beside the conversation, summarizing the answer, evidence checks, and ideas tried.*

## Compare results in Checks

Choose **Checks** to inspect every check across every result. Check names and state tags stay pinned on the left while results scroll horizontally, opening at the newest result. Stops and approval decisions appear on the timeline row above the checks. Select any cell to open that result in the drawer below—showing the measured value, which result field supplied the verdict, whether the check was written before its run or approved in a plan, and links to **Open result**, **How we know**, and **Show in conversation**. Every divider between panes drags, steps with arrow keys, and resets on double-click.

![Science log Checks matrix maximized to 100% showing passed, failed, inconclusive, and unrun checks across results](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*Checks matrix maximized to 100%, comparing every target and evidence check across results.*

## Write and comment on a study report

Choose **Write report** in the Science log header to have a model write `studies/<study>/report.md` from the log, without adding turns to your conversation or entries to the log. The report explains what was asked, the answer, what was tried, the checks, and what was not checked in plain reader language:

- Every result sentence carries clickable citation chips (such as **Answer**, **Idea 2**, **Result 3**, **Evidence 1**) that focus that entry in the **Science log** tab.
- The **Checks** table at the foot of the report is compiled directly from `study://<study>/checks`, never hand-typed by the model.
- The report opens in CLIO's ordinary Markdown viewer, so you can select any sentence and send comments back to the agent. When entries are added to the study afterward, the tab's header shows **Out of date** and offers **Write again** to save a new version.

![CLIO at 50% split view showing the conversation on the left and the generated study report.md in the workbench on the right](plugin-asset://guide/captures/porosity-ti64-report-50.webp)
*The generated study report opened in the workbench at 50% split view with clickable entry citations.*

## Node folders

The study method can run workflows with node folders so branches running side by side do not overwrite each other's files. The run gets `runs/<run-id>/` in the workspace, and each step gets `runs/<run-id>/<step>/`. A fork gets `<step>~1/` beside its step and starts with a copy of its step's folder. A child's folder is nested in its parent's.

A node's shell starts in its folder, and the node may write only there while reading the whole workspace.

> **Caution**
>
> Node folders rely on CLIO's write confinement. When it cannot confine writes on your computer, a workflow that asks for node folders does not start, and the agent is told why. Confinement covers what the agent and its shell write, and output paths it passes to tools. A plugin's tool server that writes files on its own is not confined to one node.

## Explore views and the current law

Choose **Explore** to view the dashboards a study's agent built and attached, or to browse branches directly. A view's charts and tables read the study's live sources—`study://<study>/measurements`, `study://<study>/entries`, `study://<study>/checks`, and `study://<study>/records/<view>`—updating automatically as runs and check outcomes land without republishing the surface.

When an idea states a law as a formula written in the data's own names, such as `ten_cycles_s = 20 * sqrt(arm_length_m)`, the newest live formula is evaluated safely as the study's current law so charts can plot the law beside the readings.

## Set a budget and approve forks

If you give the study a limit, such as a number of measurements or simulations, the agent records it on the study's question as an amount and a unit. Every run states its cost in that unit, and the log refuses a run that would overspend the budget (`budget_exhausted`).

By default a study's workflow grows on its own; ask for approval in your request (for example, "ask me before the study forks or adds a step") if you want each fork or added step to wait for your confirmation. See [Fork a step](docs/flows.md#fork-a-step).

## Export a study

Export the conversation from the session's **⋯** menu with **Export -> Download HTML**, as described in [Save and share your work](https://clio.iowarp.ai/docs/exports/#export-the-conversation). The exported HTML opens offline in any browser and includes the study's questions, ideas, runs, targets and evidence checks with their states and outcomes, stops and decisions, and the answer's check summary. The study also reads without scripts, as a section of the page.

- [Follow work in progress](docs/following-work.md#follow-the-session-plan): How acceptance items in an approved session plan become bound study checks.
- [Flows and workflows](docs/flows.md): How a study's workflow runs its steps, forks and editors.
- [Subagents](docs/subagents.md): A copy of the agent, the read-only explore, planner and review roles, and forks.
- [Try another approach](https://clio.iowarp.ai/docs/branch-and-rewind/): Branch a conversation yourself, and see the forks the agent makes.
