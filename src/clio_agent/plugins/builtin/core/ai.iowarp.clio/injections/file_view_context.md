---
id: clio.reminder.file_view_context
title: Tell the agent what an open file view or plugin tab shows
description: One block per view on screen that the person's browser draws. It is a file (a 3D model of a STEP, STL, 3MF, OBJ, PLY or glTF file, or a file in a plugin's viewer) with the kind of view, or a plugin's tab with its title, and the view state it reports (camera, section, selected and visible parts, measurements, or what the tab says it shows). The person sees the same view, so this is what "the model I have open" or "the tab" refers to.
x_kind: reminder
x_active: true
x_trigger: at the start of a turn and after a compaction, while the view is on screen and its state changed
x_variables: path, page, kind, state
x_required: the person is looking at the view; without this the agent cannot know what part, section, entry or measurement they see
---
{%- if page %}
The person has the tab {{page}} open on screen ({{kind}}). The state below is the page's own text report. look_at_view returns the picture the person sees, with this state (load it with search_tools).
{%- else %}
The person has the {{kind}} view of {{path}} open on screen. The state below is the viewer's own text report; it does not show the model's shape or what a section or the camera reveals. look_at_view returns the picture the person sees, with this state (load it with search_tools).
{%- endif %}
{%- if state %}
The view state it reports:
{{state}}
{%- endif %}
