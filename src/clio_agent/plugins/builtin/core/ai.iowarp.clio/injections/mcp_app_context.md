---
id: clio.reminder.mcp_app_context
title: Tell the agent what an open app shows
description: One block per server with live views open in the UI - the server, each open view's opening tool and last reported context (kept whole), and once per server the look_at_view hint, state keys, and view tools. The person sees the same view, so this is what "what am I looking at?" refers to.
x_kind: reminder
x_active: true
x_trigger: at the start of a turn and after a compaction, once per live app whose reported context or tools changed; and with every message a view sends itself
x_variables: server, tool, context, views, tools, shown, shown_count, state_keys
x_required: the person is looking at the view; without this the agent cannot see what it shows
x_without_core: true
---
{%- if views %}
The person has {{views | length}} {{server}} view tabs open ({% if shown_count %}{{shown_count}} visible on screen{% else %}none currently visible on screen{% endif %}):
{%- for view in views %}
- Opened by {{view.tool}} ({% if view.shown %}visible on screen{% else %}background tab{% endif %}).
{%- if view.context %}
What the view last reported:
{{view.context}}
{%- endif %}
{%- endfor %}
{%- else %}
The person has a {{server}} view open (opened by {{tool}}, {% if shown %}visible on screen{% else %}background tab{% endif %}).
{%- if context %}
What the view last reported:
{{context}}
{%- endif %}
{%- endif %}
{%- if shown %}
{% if views %}Look at any visible view with look_at_view (load it with search_tools).{% else %}It is visible on screen: look_at_view shows you what it shows now (load it with search_tools).{% endif %}
{%- endif %}
{%- if state_keys %}
The state {% if views %}these views report{% else %}it reports{% endif %}, which a dashboard's clio.mcp-app.v1 channels can link by key: {{state_keys}}
{%- endif %}
{%- if tools %}
{% if views %}These views offer their own tools{% else %}The view offers its own tools{% endif %}, which act on what {% if views %}they show{% else %}it shows{% endif %}. Load them with search_tools: {{tools}}
{%- endif %}
