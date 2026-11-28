---
id: clio.reminder.skills_changed
title: Skills changed since read
description: Names the skills read in this conversation whose text has changed since (a plugin update, an upgrade, an edit), so the agent reads the current text instead of relying on the old one.
x_kind: reminder
x_active: true
x_trigger: at turn start when a skill read earlier in the conversation now loads different text, and after a compaction
x_variables: skills
---
Skills you read earlier in this conversation have changed since, so what you read is out of date. Read each again with load_skill before relying on it:
{% for s in skills %}- {{ s }}
{% endfor %}
