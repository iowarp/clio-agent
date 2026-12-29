---
id: clio.reminder.plugin_change_added
title: Plugin change, added plugin
description: Names one added plugin, and each agent (a subagent, or a peer), flow and workflow it makes available, with the call that starts it; the plugin's instructions follow it in the note.
x_kind: reminder
x_active: true
x_trigger: plugin_change, once per plugin the pending change added, ahead of that plugin's instructions
x_variables: plugin, agents, flows, workflows
x_required: when a plugin change is applied as a note, this is the only way the agent learns of it until the next compaction; without it the agent keeps using removed plugins and never sees an added plugin's instructions, skills or tools
---
Added: {{plugin}}.{% for agent in agents %} You can hand work to the agent {{agent.id}}{% if agent.description %} ({{agent.description}}){% endif %}: call spawn_agent_task with agent="{{agent.id}}".{% endfor %}{% for flow in flows %} You can run the flow {{flow.id}}{% if flow.description %} ({{flow.description}}){% endif %}: call run_flow with flow="{{flow.id}}".{% endfor %}{% for workflow in workflows %} You can run the workflow {{workflow.id}}{% if workflow.description %} ({{workflow.description}}){% endif %}: call run_workflow with workflow="{{workflow.id}}"{% if workflow.inputs %} and inputs for {{workflow.inputs}}{% endif %}.{% endfor %}
