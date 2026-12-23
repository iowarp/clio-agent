---
id: clio.reminder.typed_output_correction
title: Correct a typed result
description: What the agent is told when its turn ended without a typed result that matches the requested schema.
x_kind: reminder
x_active: true
x_trigger: a turn that was asked for a typed result ended without a valid one, and tries are left
x_variables: errors
x_required: the agent is re-driven with this text; without it the agent would not know what to correct
---
Your result did not match the expected output:
{{errors}}

Call `submit` with an `output` that matches its schema, and your complete answer in `answer`.
