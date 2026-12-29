---
id: clio.reminder.plugin_change_added
title: Plugin change, added plugin
description: Names one added plugin, and each agent it brings to hand work to (a subagent, or a peer); the plugin's instructions follow it in the note.
x_kind: reminder
x_active: true
x_trigger: plugin_change, once per plugin the pending change added, ahead of that plugin's instructions
x_variables: plugin, agents
x_required: when a plugin change is applied as a note, this is the only way the agent learns of it until the next compaction; without it the agent keeps using removed plugins and never sees an added plugin's instructions, skills or tools
---
Added: {{plugin}}.{% for agent in agents %} It brings the agent {{agent.id}}{% if agent.description %} ({{agent.description}}){% endif %}, which you can hand work to: call spawn_agent_task with agent="{{agent.id}}".{% endfor %}
