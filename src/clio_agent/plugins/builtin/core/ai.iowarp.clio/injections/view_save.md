---
id: clio.reminder.view_save
title: A file the person saved from a view
description: Tells the agent which files the person changed and saved in a plugin's view, before its next step.
x_kind: reminder
x_active: true
x_trigger: at the agent's next step after the person presses Save in a view of a plugin
x_variables: files, view, plugin, summary, over, beside
---
The person saved {{files}} from the {{view}} view: {{summary}} (in the words of the plugin {{plugin}}).{% if over %} They chose it over the changes made to {{over}} since the view read it, which are its earlier version.{% endif %}{% if beside %} {{beside}} had changed since the view read it and stays as it is; what they edited is beside it.{% endif %}
