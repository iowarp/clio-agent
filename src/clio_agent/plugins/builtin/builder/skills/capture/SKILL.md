---
name: capture
description: Make a plugin for the person, or change one - a new tab or page in CLIO, a viewer for a file type, a rule CLIO must keep, a command, a tool, a skill. Use when they ask for a part of CLIO that is not there ("make me a tab for my notes", "show my .cif files in 3D", "plot the loss live beside the chat", "ask me before you delete anything", "add a button that...", "never write to raw/"), for /capture and /optimize, and when work of a session should be reusable - "make this reusable", "I want to do this again next week", "teach CLIO this", "save this as a tool", "next time do it this way".
---

# Make a plugin

A plugin is one Python file, `plugin.py`, with a class that lists what it brings, or a small
folder with the pages and texts that file names. You write it and give it to `make_plugin`,
which checks it. You try it, and when it is right the person is asked on a card, once. The person never writes a file and never has to
know which kind of part it became: no file, code or term of this skill in what you tell them,
unless they ask.

Two ways in:

- **They ask for something that is not there yet** ("make me a tab for my notes", "ask me before
  sudo"): follow "Asked for directly".
- **Work of a session should be reusable** (/capture, "save this"): load `session.md`, and follow
  it. For `/optimize`, load `optimize.md` and `session.md`: it is the same procedure from another
  start.

## Which part, and what to load

Load `references/plugin-file.md` and the files of the part, all in one call:
`load_skill("capture", files=["references/plugin-file.md", "references/view.md",
"examples/notes-tab/plugin.py", ...])`. Start from the example and change it: the examples work.
One row is enough, the closest to what they asked for: what another example shows of a page is in
`references/view.md`, a chart too.

| What is wanted | Part | Load |
| --- | --- | --- |
| Something that stays on screen beside the conversation, or a page of its own | Tab, page | `references/view.md`, `examples/notes-tab/plugin.py`, `examples/notes-tab/views/notes.html`, `examples/notes-tab/views/notes.js` |
| A page that needs a library: typeset formulas, a code editor, 3D | Tab | `references/view.md`, `examples/formula-tab/plugin.py`, `examples/formula-tab/views/formula.html`, `examples/formula-tab/views/formula.js` |
| A chart that fills as the work goes on | Tab | `references/view.md`, `examples/live-plot/plugin.py`, `examples/live-plot/views/plot.html`, `examples/live-plot/views/plot.js`, `examples/live-plot/views/plot.css` |
| Something several agents write to while the person watches: a board, a shared list, claims | Tab, tools | `references/records.md`, `references/view.md`, `examples/task-board/plugin.py`, `examples/task-board/views/board.html`, `examples/task-board/views/board.js` |
| Seeing or editing a kind of file | Viewer | `references/view.md`, `examples/table-viewer/plugin.py`, `examples/table-viewer/views/table.html`, `examples/table-viewer/views/table.js` |
| A service that needs a key, or a tool that asks a model | Tab, tool | `references/view.md`, `references/access.md`, `examples/tracker-tab/plugin.py`, `examples/tracker-tab/views/issues.html`, `examples/tracker-tab/views/issues.js` |
| The same drawing of a file each time | Skill that draws a view | `references/view.md`, `examples/training-curves/plugin.py`, `examples/training-curves/skills/training-curves/SKILL.md` |
| A rule that must hold ("never write to raw/", "ask me before sudo") | Behavior | `references/hook.md`, `examples/ask_first.py` |
| The same computation again | Tool | `references/tool.md`, `examples/beam_profile.py` |
| A procedure the person walked the agent through | Skill | `references/skill.md` |
| Something the agent needs to know every time | Instructions, reminder | `references/instructions.md` |
| Naming things of theirs with `@` in a message, or a place inside a file | Mention | `references/mention.md`, `examples/sample_log.py` |
| A way to start it by typing `/name` | Command | `references/command.md` |
| Work handed to a specialist | Subagent | `references/subagent.md` |
| A fixed sequence with fan-out, checks or loops | Flow | `references/flow.md` |
| A service behind a saved MCP connection | Connection | `references/connection.md` |
| Another system's own screen | MCP App | `references/app.md` |
| The set of plugins the person works with | Agent (**Save as agent**) | `references/agent.md` |

Hosts, keys, Python and npm packages, and what the card says are in `references/access.md`.

- One answer drawn as a chart or a table is no plugin: draw it.
- Never write an MCP server for what a `@tool` does, and none for a service that has a saved
  connection.
- Require an installed plugin (`workspace`, `hdf5`, `slurm`...) instead of copying its parts.
- Facts about the person belong to long-term memory, not to a plugin.

## Asked for directly

1. Say in one sentence what you will make and where they will find it. Ask only what changes the
   result and that you cannot see for yourself; one question is usually enough, and often none.
   When it is about a file of theirs, look at the file first: a viewer for a format you have not
   seen is a guess.
2. Load one row of the table, write the plugin, try it and correct it ("Write, try, ask", below).
3. Say what became of it, from the result's `state`, and how to use it, in their words.
4. When they come back with "make the labels bigger", change it: read the file with `plugin_files`
   if you do not have it any more, and send the changes.

## Write, try, ask

**Write** it once: `make_plugin(name, files)` with every file. Name it for the person's field, in
lowercase with hyphens, and the class for that name: `BeamNotes` is `beam-notes`. Nobody is asked
yet, and nothing of it runs. If you wrote the files to disk to try something in them, hand over the
folder: `make_plugin(name, from_folder="<your scratch folder>/beam-notes")`. Never send as an argument
what is on disk already. The folder holds the plugin's files and nothing else.
The calls of one step run at the same time, so call `make_plugin` in the step after the one that writes
the folder, or in the same script: `await tools.make_plugin(name=..., from_folder=...)`.

**Correct** it with changes, never by sending the files again. CLIO holds what you sent, also when a
finding kept it from being saved:

```text
make_plugin(name="beam-notes", changes=[
  {"path": "views/notes.js", "old_string": "row.txt", "new_string": "row.text"},
  {"path": "views/notes.css", "content": "..."},       a new file, or one written anew
  {"path": "views/old.js", "remove": true}])
```

**Try** each tab and viewer before you ask: `try_plugin_page(plugin, file=..., data=...)` shows the page
in CLIO's own browser, in both looks, and says what went wrong in it. It takes `from_folder` too, for
files you have on disk and not given yet. Never build a page, a stand-in for the page library or a
browser script for that.

- A viewer: a real file of theirs, and once a file it cannot read, when they may have such files.
- A tab: what its data function returns, in `data`; and once with nothing, `{"notes": []}`. Data that a
  script made goes straight in, not typed again: `await tools.try_plugin_page(plugin=..., data=...)`
  in the script, and its picture comes with the script's result.
- A value to point at, a button: `steps`. A narrow pane: `width: 360`.
- Look at the picture as the person would, and read `errors` and the page's `view.state` lines.
  Correct everything you see in one call with several changes, and try once more.

**Ask** once, when it is right: the last changes with `ask: true`, or only the name and `ask: true`. A
plugin without a page (a behavior, a tool, a command) has nothing to try: write it with `ask: true`.
Say with `use_in` where the person asked for it. The card proposes that place, and they choose:

| They said | `use_in` |
|---|---|
| Nothing of where, or "here", "for this" | leave it out: this conversation |
| "In this workspace", "in this project", "for everyone who works on this" | `workspace` |
| "Always", "from now on, everywhere", "in all my conversations" | `every_conversation` |

"From now on" alone names no place: leave it out, and say that the card lets them choose more.

- `check_failed`: nothing was saved. Each finding has the file, the line and the fix. Correct them
  yourself with changes; do not show the person a finding.
- `change_not_applied`: none of the call's changes was made. The finding says where the text differs.
- `name_taken_by_file`: a file of that name holds another plugin of theirs. Pick another name.
- `name_used_in_other_conversations`: the person has a plugin of that name which this
  conversation does not use. Pick another name, or add that one here first if it is what they mean.
- `name_taken_by_marketplace`: write the person's variation under a new name, with
  `variation_of="<marketplace>/<plugin>"`. The original is never edited.

A plugin with a page and its own records needs no other review than this. **One** that goes online,
uses a sign-in or a secret, runs its code outside CLIO's confined process (an MCP server of its own,
a card that says "runs with your own access") or changes files beyond its own records is read once
by a second agent before you ask: start `capture-reviewer` with the plugin's name, correct what it
finds, and do not start it again.

With `ask` the call waits while the person reads the card: what the plugin can see, change, stop and
reach, or, for a new version, what is different. Its `state` says what they decided, and
`message` what that means. Say no more than it does; `opens` has the types of file that open with its viewer now:

| `state` | It means |
| --- | --- |
| `written` | Saved, and they were not asked: you left `ask` out |
| `accepted` | In effect from the next message, where `applies_to` says (below). In this turn its tools cannot be called and its tab is not there yet: the app opens it once this turn ends |
| `accepted_here` | The same, in this conversation only, because it approves everything by itself |
| `declined` | Nothing of this version runs. `comment` has their words: answer those, and change it if they asked for that |
| `waiting` | Nobody has answered. Nothing of this version runs |
| `refused` | It cannot be used; `error` says why |

A new plugin is for the conversation it was made in, unless the person chose more on the card. Say
where it is used only as `applies_to` has it:

| `applies_to` | It is used |
| --- | --- |
| `here` | In this conversation (and in others they add it to), and in no other. Never say that all their conversations have it |
| `workspace` | In the conversations of this project. Its file is in the project's folder, for whoever shares it |
| `every_conversation` | In all their conversations |

They change that later on its page under **Plugins**, or by asking in another conversation: "use my
notes tab here" is `offer_plugin(plugin="notes-tab", asked_for=true)`, which adds it with no card
because they asked for it by name. When it is your idea, leave `asked_for` out: they are asked.

**Look** at the rest behind them, not on their screen. After their yes `look_at_view("run_2.scan")` shows
you any file the viewer opens. A new tab is not there before this turn has ended: do not look for it
now. In a later turn `look_at_view("beam-notes/notes")` shows it, with the plugin's own functions. CLIO shows it to itself: no tab opens and none comes forward. `show_in_workbench` is for
showing the person something: at the end, once, and only when that is what they asked to see.

If you find a mistake after their yes, in the same turn, send the change: it is taken under that yes
as long as the card would say the same, and `message` says so. Where the card would say more, they
are asked again with the difference.

`make_plugin` has asked already: do not ask about trust yourself, and do not call `offer_plugin`
after it, except for a plugin of text alone that `message` says to offer.
