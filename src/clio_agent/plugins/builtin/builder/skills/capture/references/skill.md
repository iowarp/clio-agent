# Skill

A procedure the person walked the agent through, written so the agent can follow it next time
without them. The agent sees only the name and description until it loads it, so the
description decides whether it is ever used.

In the class, `Skill.dir("skills/check-a-run")` for a folder, or
`Skill.text("name-a-run", description, text)` for a short one. Load
`examples/lab-checks/plugin.py` and `examples/lab-checks/skills/check-a-run/SKILL.md`.

- `name`: lowercase letters, digits and single hyphens, the same as the folder. Choose one
  specific to the person's field: two skills of one name do not fit one agent.
- `description`: at most 1024 characters. What it does and when to use it, in the words the
  person used ("check a run's units"), not the tool names.
- Body: numbered steps. Write the changing values as inputs ("the run file the person names",
  "the threshold, 0.5 unless they say otherwise"), never the one-off values of the session.
- Files beside `SKILL.md` (references, small scripts, templates) travel with it and are read with
  `load_skill("<name>", file="...")` when needed.
- A step the session flagged as a shortcut or left unchecked is written the way it should have
  been done, or left out and named as open.
- A step an installed skill covers can name that skill, with only what this procedure adds. That
  makes this plugin depend on the other one, which someone else may not have: tell the person,
  and list it in `requires`, or write the guidance here.
