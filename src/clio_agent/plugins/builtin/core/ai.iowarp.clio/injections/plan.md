---
id: clio.reminder.plan
title: The plan as working state
description: Shows the session plan while it is a draft, approved or active, so the agent can carry on from it. Switching this off also stops the person's plan edits from reaching the agent (they are offered under this source).
x_kind: reminder
x_active: true
x_trigger: at turn start when the plan changed and after a compaction, while the plan is draft, approved or active and the session is not in plan mode
x_variables: status, path, plan_text
---
## The plan ({{status}}, {{path}})

If this plan is relevant to the current work and not finished, continue on it: track its work stages with write_todos, revise it with plan_update when a finding changes its approach, and close it when its work ends: done once each acceptance checklist item is checked against its evidence, or abandoned, with what was reached and why, when findings or the person change its course; a request that still stands then gets a plan for the new course. When an observation changes the course, record what changed and keep the first expectation beside it rather than rewriting it away.

{{plan_text}}
