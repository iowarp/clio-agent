---
name: planning
title: Plan for the person's approval before acting
description: Use when the person asks to plan something, or before work that is costly or hard to undo, runs through several dependent stages whose details must be worked out first, has several sound approaches, or depends on what the person wants where their answer changes the work (Plan Mode with plan_enter, plan_update and plan_exit). Enter Plan Mode before asking anything; the plan's questions are asked there. In work that needs no plan, a single missing detail is a question for ask_user, and a list of steps you carry out yourself is not a plan; keep it with write_todos.
---

# Planning

A plan is what the person approves before anything changes: what will be made, how,
and how each result will be checked. `plan_enter` puts the session in **Plan Mode**.
There the project, the deliverables and outside systems (jobs, installs, remote state)
stay unchanged, and `plan_update` is the one write. Everything that finds things out
stays open: reading and searching, the web and literature, `run_python` in its scratch
folder, child agents and `ask_user`.

Planning pays when the person asks for a plan, or when the work is costly or hard to
undo, runs through several dependent stages whose details must be worked out first, has
several sound approaches with real trade-offs, depends on intent the person has not
stated where their answer changes the work, or reaches across much of the project. Work
the person already authorized, with one obvious way to do it, needs none; that includes
routine reports, slides and other deliverables, and its single missing detail is a
question for `ask_user`, not a reason to plan. When there is a plan to make, enter Plan
Mode first and ask from there.

## Find out before you propose

A plan is only as good as what was found before it. Look at the real thing: the files,
the data, the tool's own documentation and its tracker, the site's records. Establish
what exists and how it behaves now; the request may already be met, or the obvious
approach may be known to fail. Report what exists or a demonstrated gap; do not invent
work to match the request's wording.

- In a checkout, `fs_list_directory` shows the real layout before you guess paths, and
  `fs_search_text` finds definitions, callers and tests. A truncated search cannot
  establish absence; narrow it. Tests can exercise a feature without naming its helpers,
  so read their bodies before calling coverage missing.
- `run_python` in scratch settles what a calculation, a parse or a small trial can answer:
  sizes, formats, whether a file reads, how long a step takes on this machine.
- When the work spans several areas that each need judgement to read, `explore` children
  (one per area, in one `spawn_agents_parallel` call with `wait=true`) read them in
  parallel and report back. A survey a script can do is faster as one script; a small
  task in one place needs neither.
- If no available tool can inspect a needed part, name that gap; do not claim what you
  have not seen.

## Ask what only the person can answer

A question is for intent, preference or a trade-off the environment cannot settle, and
it is asked with `ask_user`, after grounding, so it is informed. A fact a lookup or a
calculation can answer is not a question for the person, and neither is the plain
meaning of the request. Put what you need now in one `ask_user` call, as several
questions if there are several. Give each question whose answers you can foresee as
options with the one you recommend marked. What you can propose yourself (a date, a
size, a budget, a goal) is offered as that recommendation, not left as an open field;
the person can still write their own. For large or open-ended work the direction is
one of these questions, and a later round asks only what the answers newly open.

## Write the plan as you go

Write the plan file early with `plan_update` and keep it current (`old` and `new` replace
one passage). It is your working memory, it survives compaction, and the person can
follow it while you investigate. Early writes hold the objective, the findings and the
questions; the approach comes once the findings support it.

Each unknown ends before approval as one of four things: a finding with its reference,
the person's answer, an assumption with the default you took and what changes if it is
wrong, or a stage of the work whose measurement decides a later choice, stated with the
rule for choosing. That last kind is real: a test run decides whether an approach holds,
a pilot job's readings pick a production layout, a trial query decides whether a source
is usable, a render decides a layout. Nothing else is left open for after approval.

The parts of a plan, each scaled to the task and left out when it has nothing to say:
- **Objective**: what is asked and the problem or question it answers, what a complete
  result contains, and what is left out, so the work does not grow past the request.
- **What stays as it is**: the behaviour, files, data, settings or conditions the work
  must not change. Naming them keeps the work from breaking what it passes through, and
  gives the checklist its regression items.
- **Findings**: each a claim with its reference (a path and line, a source, a call, a
  child's handle), including what already exists that the work can reuse.
- **Names**: when the work introduces, renames or tells apart things that are easy to
  confuse, the one name each goes by and what it means.
- **Decisions and assumptions**: what the person decided; what you assumed, its default,
  and what changes if it is wrong.
- **Approach**: the way chosen, the alternatives weighed, and why this one. When the
  result has distinct parts, describe each as it will be: what it holds, where it meets
  the others, how it fails.
- **Work**: the stages in the order they run, each one item you could track and check on
  its own. Each says what it changes or produces and where, which stages it needs first
  (or that it can run beside others), and how its result is checked. After approval these
  stages are what the todos track. When the work touches many places, one list of what it
  changes, creates and only reads shows its reach.
- **Acceptance checklist**: the end results that show the whole request is met, each
  with the evidence that will show it: a test result, a job's final state and its
  output, a figure or page inspected, a measurement with its analysis, a citation
  checked. It includes that what stays as it is still holds. A stage's check shows one
  step worked; this list shows the result does what was asked.
  An item that a run can decide (a script, a solver, a tool or an instrument returns
  whether it holds) is written so it can become a check of the study: one statement of
  what must hold, with every number it depends on and where that number comes from.
- **Risks**: what can go wrong while carrying it out, how you would notice, and what you
  would do.

When the work answers a question by measurement or tests a hypothesis, the plan is built
on that question: the competing explanations, each with the result it predicts and the
result that would refute it, and the experiments that tell them apart, with what is held
fixed and how large each is. Its checklist says each explanation was tested and how, not
which one wins. `experimental-design` and, with the science log, `run-a-study` cover this
in depth when the session has them. An observation that changes the course does not
erase the plan's first expectation: the plan records what changed (refuted, superseded,
a new question, a branch pursued beside the first) and keeps the original for comparison.

A Mermaid diagram can clarify dependencies, a protocol or a workflow; the active Mermaid
component entry documents its syntax and `create-diagram` covers selection and review.
A list or prose is often clearer.

A plan is complete when someone with none of your context could carry it out without
guessing. Before handing it back, read it as that person: every stage they would have to
guess at, every output a later stage reads that has no name, every number without a
source, every pair of numbers for the same thing that disagree, every check that does
not say what passing looks like, every checklist item without the evidence that will
show it, is still open.

## Hand it back

Call `plan_exit` with a short summary; the approval the person sees carries the plan
itself. `riskNotes` are for execution risks the approver should
weigh, such as cost, queue time or convergence; a question for the person goes to
`ask_user` before the exit, not into the notes.

The recommended posture is about how the person wants to oversee the work, not about
what the plan left unsettled:
- `ask`: the person approves each edit or command.
- `auto-edits`: workspace edits go ahead, and commands still ask.
- `ai-review`: an AI reviews each action before it runs.
- `spotter-ai`: an AI agent watches the session as it runs.
- `bypass`: the work runs without asking.
- `exit_only`: the person wants to leave Plan Mode without starting yet.

## Close it

The plan is done when its checklist is: each item checked against its evidence, then
`plan_update` with status `done`. In a study, after the plan is approved, each item a
run can decide is logged as a check with `plan_item` set to its number: the check takes the
item's approved text as its statement, the item's evidence is then the check's recorded
runs, and the plan closes when the study's checks are resolved. An item not yet shown is work still to do: keep at it,
ask the person about a real blocker with `ask_user`, or link the running work it waits on
with `plan_update(waiting_on=[...])`. A plan is `abandoned` only when the work changes
course from it (a finding changes the question, or the person redirects it), with what
was reached and why the plan no longer holds. Abandoning a plan does not end the
request: while the person's request still stands, plan the new course and hand it back.