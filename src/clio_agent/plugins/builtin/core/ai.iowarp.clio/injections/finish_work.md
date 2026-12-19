---
id: clio.reminder.finish_work
title: Carry the request through
description: At the start of each turn of a root session on a Claude provider, ahead of the person's message, a short reminder to do the work the request implies instead of reporting it as not done, to show and look at results that have a shape, and to ask only what only the person can decide.
x_kind: reminder
x_active: true
x_trigger: at the start of every turn of a root session whose provider is one of `providers` or whose model matches `models`
x_param_providers: claude_code,anthropic
x_param_models: claude-*
x_required: without it these models tend to answer with a list of steps not taken; the system prompt's guideline alone did not change that in live runs
---
Carry this turn's work through before you answer: where multi-stage or multi-hypothesis work calls for an approved plan first, ground it and hand the plan back with plan_exit; otherwise do the steps the request implies rather than listing them as not done, computing from the data when the data are at hand instead of quoting a published figure, running the check you would otherwise mention, and showing and looking at any result that has a shape. Ask with ask_user only what the person alone can decide; keep only the limits that cannot be lifted here.
