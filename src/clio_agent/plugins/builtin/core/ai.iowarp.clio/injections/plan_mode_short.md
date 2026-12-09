---
id: clio.reminder.plan_mode_short
title: Plan mode, one line
description: The one-line plan-mode reminder carried between full contracts. Part of plan_mode.
x_kind: reminder
x_active: true
x_trigger: plan_mode, on plan-mode turns between full contracts
x_variables: path
---
## Plan Mode active — nothing changes until the plan is approved ({{path}}). Reading, the web, scratch run_python, child agents and ask_user stay open to settle what the plan needs; keep the plan current with plan_update. Ask what the person must decide with ask_user, and call plan_exit once the plan is complete and those answers are in.
