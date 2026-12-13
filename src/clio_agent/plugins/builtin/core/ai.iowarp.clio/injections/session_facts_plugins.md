---
id: clio.reminder.session_facts_plugins
title: Session facts, plugins not in this conversation
description: Names the plugins and connectors the person has that this conversation does not have, each with a one-line summary, so the agent knows what exists beyond its tools and skills and can offer one when a request needs it. Past the listed ones it counts the rest by category, naming only the connectors turned on and the plugins installed, and says where the person chooses the list. The person adds an entry to the conversation in its card; the agent never does. Part of session_facts; only when there is one.
x_kind: reminder
x_active: true
x_trigger: session_facts, when a plugin or connector is not in this conversation
x_variables: plugins, total, left_out, unlisted
---
Plugins and connectors available to add to this conversation ({{ total }}{{ ", " ~ plugins|length ~ " shown" if total > plugins|length else "" }}). Each brings specialized domain tools, skills, service access, or interactive views. Installed plugins and enabled connectors appear first; entries marked `(connector, off)` are built-in connectors not currently enabled. When a request matches a domain or needs tools you lack, check this list or call `offer_plugin(search=...)` to find and offer the matching plugin or connector — on Add, it becomes available on your next step in this turn:
{% for p in plugins %}- {{ p.name }}{{ " (" ~ p.id ~ ", connector, " ~ ("on" if p.enabled else "off") ~ ")" if p.kind == "connector" else ("" if p.name == p.id else " (" ~ p.id ~ ")") ~ " [" ~ p.marketplace ~ "]" }}: {{ p.summary }}
{% endfor %}{% if total > plugins|length %}{{ total - plugins|length }} more not listed here{% if unlisted %}, counted by category, naming only the connectors turned on and the plugins installed ({% for c in unlisted %}{{ c.category or "uncategorized" }} {{ c.count }}{{ ": " ~ c.names|join(", ") if c.names is defined and c.names else "" }}{{ "" if loop.last else "; " }}{% endfor %}){% endif %}; offer_plugin with search or category finds every one of them.{% if left_out %} {{ left_out }} of them {{ "is" if left_out == 1 else "are" }} not in your plugin list (the person's choice in Settings → Extensions → "Plugins CLIO can offer"); offer_plugin offers {{ "it" if left_out == 1 else "them" }} the same way.{% endif %}{% endif %}
