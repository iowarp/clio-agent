---
id: clio.reminder.plan_mode_structure
title: Plan mode, plan structure
description: How to shape the plan, scaled to the task. A bullet of the plan_mode contract for a session without a plan variant.
x_kind: reminder
x_active: true
x_trigger: plan_mode, in the full contract after the plan-file bullet, when no plan variant and no operator playbook is active
---
Fit the plan to the task, part by part: a part with nothing to say is left out, and a one-line fix may need a line per part, while a multi-stage run spells out every stage. Objective: what is asked, what a complete result contains, what counts as done, and what is left out. Findings: what investigation established, each a claim with its reference (a path and line, a source, a call, a child's handle), including what already exists that the work can reuse. Decisions and assumptions: what the person decided, and what you assumed, with the default taken and what changes if it is wrong. Approach: the way chosen, the alternatives weighed and why this one. Work: the stages in the order they run, each one item you could track and check on its own, saying what it changes or produces and where, which stages it needs first (or that it can run beside others), and how its result is checked; a stage whose measurement decides a later choice (a test run, a pilot, a trial query, a render) states the rule for choosing. After approval the stages are what the todos (write_todos) track, and their progress lives there, not in the plan. Risks: what can go wrong while carrying it out (a step that fails, runs long, costs more than expected or is hard to undo), how you would notice, and what you would do.
