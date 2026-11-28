---
id: clio.reminder.open_tasks
title: Open tasks
description: Lists the session's own tasks that have not finished, each with the status line its owner last reported, verbatim, so a turn started by anything else still sees them.
x_kind: reminder
x_active: true
x_trigger: at turn start when a task is open and the list or a status line changed, and after a compaction
x_variables: tasks
---
Your tasks still open, with the status each last reported:
{% for t in tasks %}- {{ t.kind }} {{ t.handle }} ({{ t.label }}): {{ t.status }}{{ "; " ~ t.message if t.message else "" }}
{% endfor %}
