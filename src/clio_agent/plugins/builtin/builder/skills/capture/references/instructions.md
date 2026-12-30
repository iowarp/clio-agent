# Instructions and reminders

Something the agent could not infer and needs in every request: a data layout, a naming rule, a
unit convention. It is part of every request, so it is one to three sentences, always relevant.
Longer material is a skill. Load `examples/lab-checks/plugin.py`.

```text
instructions = "Energies in this lab's files are in keV, even where an axis has no units."
```

Write facts, not orders: "Energies are in keV" rather than "ALWAYS convert to keV". Do not claim
that the plugin is the only way to do something. A rule that must hold is a behavior
(`references/hook.md`).

A reminder is text given at a moment instead of always:

```text
Reminder("raw-data", On.turn_start, "raw/ holds the only copy of the instrument's files.")
Reminder("after-export", On.tool_result,
         "{% if tool == 'cad_export' %}Check the export before you go on.{% endif %}")
```

Only those two moments. The text is a template; one that comes out empty is not sent.
