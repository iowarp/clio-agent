---
id: clio.reminder.session_facts_repository
title: Session facts, git repository
description: Says whether the workspace folder is a git repository's root or lies inside one, so the agent knows which repository "this repo" is before it works on code, and, with Code installed, that changes to its files are made in a Code thread. Part of session_facts.
x_kind: reminder
x_active: true
x_trigger: session_facts, after the notes on where to write, when the workspace folder is in a git repository
x_variables: repo_root, nested, code
---
{% if nested %}The workspace folder is inside the git repository {{repo_root}} but is not its root.{% else %}The workspace folder is the root of a git repository.{% endif %}{% if code %} Changes to its files are made by Code: spawn_agent_task with agent="acp" starts a coding agent on its own branch of this repository, under the person's approvals, and it reports the diff, commits and command results. Your file tools refuse the files it tracks, your shell writes nothing inside it and fs_git_commit does not commit there.{% endif %}
