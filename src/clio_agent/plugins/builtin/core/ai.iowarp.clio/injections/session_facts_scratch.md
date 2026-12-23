---
id: clio.reminder.session_facts_scratch
title: Session facts, scratch folder
description: Names the session's own scratch folder for temporary files. Part of session_facts.
x_kind: reminder
x_active: true
x_trigger: session_facts, last, when the session has a scratch folder
x_variables: folder, publish_folder
---
Scratch folder for this session: {{folder}}. It is yours alone and private — the person never sees it and files there are never exported to views. Use it for temporary files and intermediates; it is removed after the session.{% if publish_folder %} When the workspace is not writable (such as Plan mode) and you generate files to show in a view (`create_a2ui_surface`), write those publishable outputs into `{{publish_folder}}` (also in `CLIO_PUBLISH_DIR`).{% endif %}
