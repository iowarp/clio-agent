---
id: clio.reminder.hook_change_refused
title: Hook changed a tool call to something the tool cannot take
description: Tells the agent that a PreToolUse hook's change of its call was not made.
x_kind: reminder
x_active: true
x_trigger: source hook: a PreToolUse hook gave arguments the tool's schema refuses; added to the call's result
x_variables: name, reason
x_required: the operator configured this hook; the agent must know that a hook tried to change its call
---
The hook {{name}} tried to change this call's arguments, and the change was not made ({{reason}}).
