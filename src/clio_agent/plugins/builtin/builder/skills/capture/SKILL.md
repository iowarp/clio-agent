---
name: capture
description: Make a plugin for the person, or change one - a new tab or page in CLIO, a viewer for a file type, a rule CLIO must keep, a command, a tool, a skill. Use when they ask for a part of CLIO that is not there ("make me a tab for my notes", "show my .cif files in 3D", "plot the loss live beside the chat", "ask me before you delete anything", "add a button that...", "never write to raw/"), for /capture and /optimize, and when work of a session should be reusable - "make this reusable", "I want to do this again next week", "teach CLIO this", "save this as a tool", "next time do it this way".
---

# Make a plugin

A plugin is one Python file, `plugin.py`, with a class that lists what it brings, or a small
folder with the pages and texts that file names. You write it and give it to `make_plugin`,
which checks it and asks the person on a card. The person never writes a file and never has to
know which kind of part it became: no file, code or term of this skill in what you tell them,
unless they ask.

Two ways in:

- **They ask for something that is not there yet** ("make me a tab for my notes", "ask me before
  sudo"): follow "Asked for directly".
- **Work of a session should be reusable** (/capture, "save this"): follow "From a session".
  For `/optimize`, read `optimize.md` first: it is the same procedure from another start.

## Which part, and what to load

Load `references/plugin-file.md` and the files of the part, all in one call:
`load_skill("capture", files=["references/plugin-file.md", "references/view.md",
"examples/notes-tab/plugin.py", ...])`. Start from the example and change it: the examples work.

| What is wanted | Part | Load |
| --- | --- | --- |
| Something that stays on screen beside the conversation, or a page of its own | Tab, page | `references/view.md`, `examples/notes-tab/plugin.py`, `examples/notes-tab/views/notes.html`, `examples/notes-tab/views/notes.js` |
| A chart that fills as the work goes on | Tab | `references/view.md`, `examples/live-plot/plugin.py`, `examples/live-plot/views/plot.html`, `examples/live-plot/views/plot.js`, `examples/live-plot/views/plot.css` |
| Seeing or editing a kind of file | Viewer | `references/view.md`, `examples/table-viewer/plugin.py`, `examples/table-viewer/views/table.html`, `examples/table-viewer/views/table.js` |
| A service that needs a key, or a tool that asks a model | Tab, tool | `references/view.md`, `references/access.md`, `examples/tracker-tab/plugin.py`, `examples/tracker-tab/views/issues.html`, `examples/tracker-tab/views/issues.js` |
| The same drawing of a file each time | Skill that draws a view | `references/view.md`, `examples/training-curves/plugin.py`, `examples/training-curves/skills/training-curves/SKILL.md` |
| A rule that must hold ("never write to raw/", "ask me before sudo") | Behavior | `references/hook.md`, `examples/ask_first.py` |
| The same computation again | Tool | `references/tool.md`, `examples/beam_profile.py` |
| A procedure the person walked the agent through | Skill | `references/skill.md` |
| Something the agent needs to know every time | Instructions, reminder | `references/instructions.md` |
| A way to start it by typing `/name` | Command | `references/command.md` |
| Work handed to a specialist | Subagent | `references/subagent.md` |
| A fixed sequence with fan-out, checks or loops | Flow | `references/flow.md` |
| A service behind a saved MCP connection | Connection | `references/connection.md` |
| Another system's own screen | MCP App | `references/app.md` |
| The set of plugins the person works with | Agent (**Save as agent**) | `references/agent.md` |

Hosts, keys, Python packages and what the card says are in `references/access.md`.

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
2. Load the references and the closest example, write the plugin, and call `make_plugin`
   ("Write and check", below).
3. Say what became of it, from the result's `state`, and how to use it, in their words.
4. When they come back with "make the labels bigger", change it: read it with `plugin_files`, and
   call `make_plugin` with the same name and every file.

## Write and check

Call `make_plugin(name, files)` with every file. Name it for the person's field, in lowercase
with hyphens, and the class for that name: `BeamNotes` is `beam-notes`.

- `check_failed`: nothing was saved. Each finding has the file, the line and the fix. Correct
  them yourself and call it again; do not show the person a finding.
- `name_taken_by_file`: a file of that name holds another plugin of theirs. Pick another name.
- `name_used_in_other_conversations`: the person has a plugin of that name which this
  conversation does not use. Pick another name, or add that one here first if it is what they mean.
- `name_taken_by_marketplace`: write the person's variation under a new name, with
  `variation_of="<marketplace>/<plugin>"`. The original is never edited.

The call then waits while the person reads the card: what the plugin can see, change, stop and
reach, or, for a new version, what is different. Its `state` says what they decided, and
`message` what that means. Say no more than it does; `opens` has the types of file that open with its viewer now:

| `state` | It means |
| --- | --- |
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

`make_plugin` has asked already: do not ask about trust yourself, and do not call `offer_plugin`
after it, except for a plugin of text alone that `message` says to offer.

## From a session

Every stage is a conversation with the person: go one stage at a time and wait for them where a
stage asks.

### 1. Read the session

Call `session_record` (no arguments for this conversation; the ids of sessions the
person named with `@`). It writes each session's full record, children and flows
included, to a file and returns the paths with a summary. Read the files in
`run_python`, never into the conversation: load the JSON and pull out

- which tools ran and in what order (`tool_records`), and what each produced;
- `run_python` written more than once for the same computation;
- the corrections and refusals the person gave, and the questions you asked them;
- the subagents and flows that ran (`children`), the connections and sources used;
- what was produced (files, figures, answers);
- how the person rated your answers (`ratings`: each answer they gave a thumb or a
  comment, with its prompt). A thumbs-down, with its comment, is their objection to how
  that answer was reached, and what led to it is not carried over; a thumbs-up marks a
  way of working they accepted. Their ratings outweigh your own reading of the session;
- what the session itself marked as not good enough: what your own answers reported as
  not checked, as a shortcut or as done another way than a loaded skill or a tool's
  refusal said ("I did not...", "ran it on the login node", "the skill calls for..."),
  and what the person objected to.

A session is a record of what happened, not of what should happen again. A step the
session flagged that way is evidence of a gap, and writing it into a skill teaches the
next conversation the shortcut.

If the session used a plugin the person owns (its `.agent.json` lists the plugins its
agent carried; a `private-local` one is theirs), say so and offer `/optimize` for that
plugin before proposing a new one.

### 2. Say what you found

Before any question, show the procedure you saw as a `clio.steps.v1` view (one step per
thing that was done, in order), then three short lists: what looks general (would be
done the same way next time), what looks like a one-off, and what will not be carried
over because the session itself flagged it, each with the way it should be done instead
when a loaded skill, a refusal or the person said one. Ask questions only for what the
record cannot answer.

### 3. Separate constants from variables

For every concrete value in the procedure (a path, a dataset, a threshold, a station
or sample id, a unit, a model), ask whether it is fixed for this lab or changes per
run. Group related values for readability, but let the person decide each one
independently. A lab might keep its site while changing the dataset and path, or
keep a unit while changing a threshold. Use a `ChoicePicker` per value or a short
list that lets the person name exceptions to a shared answer. Fixed values go into
the plugin's text. Changing values become a skill's inputs, a flow's options or a
command's arguments. Do not decide this alone:
it is the step most likely to be wrong.

### 4. Propose the parts

Show a plan: one row per part with what it does in the person's words and why it is that kind of
part (the table above), and below it the kinds you chose not to use and why. Use a
`clio.mermaid.v1` diagram when the parts call each other.

- A plot the session drew in code and saved as an image is a view of the person's data, not a
  computation: the reusable part is a skill that draws it from the file, or a tab. A tool that
  redraws an image fits only when the person needs the image itself (a figure for a paper).
- Before proposing a skill, read the skills this conversation already lists and name each one
  that covers a step. A description that repeats an installed skill's trigger words takes its
  place in every later conversation. Relying on another plugin's skill makes this one depend on
  it: tell the person, and choose with them between listing it in `requires` and writing the
  guidance here.

Write nothing until the person approves the plan.

### 5. Detail each part with the person

Load the reference and the example of each part. For each, ask only the questions that change the
file: when should this skill be used (its description is its trigger, so use the person's words),
what should the behavior say when it refuses, which steps of the flow need their approval. One
part at a time.

### 6. Write and check

As in "Write and check" above.

### 7. Review

Start the `capture-reviewer` subagent with the plugin's name and the names and descriptions of
the skills this conversation lists, and not the session. It reads every file itself with
`plugin_files`, so do not retell them: the review is for what your reading missed. A review that
could not read the files is not a review: say so to the person. Correct what it reports with
`make_plugin` again (same name: a new version, which the person is asked about), and say in one
line what changed because of the review.

### 8. Try it

Offer a trial; a person who says "skip it" skips it. It needs a version the person accepted. Take
one or two tasks from the session and restate each as a new person would ask it, without the
answers. Run each twice as children, together (`spawn_agents_parallel` with `wait=true`): once as
this conversation is, and once without the plugin:

- `{"task": ..., "name": "with <plugin>", "plugins": {"add": ["private-local/<plugin>"]}}`
- `{"task": ..., "name": "without <plugin>", "plugins": {"remove": ["private-local/<plugin>"]}}`

Show the two answers side by side (a `Tabs` or two columns) and ask which is right. If the plugin
loses, ask why, correct it and offer the trial again. A tab or a viewer is tried on screen: say
where it is, look at it with `look_at_view` once it is open, and ask. Without spawn tools in this agent, say the trial needs the `delegation`
plugin and skip it.

### 9. Hand over

An accepted plugin already applies from the next message, where `applies_to` says; there is nothing
left to add. For work they will do again in other conversations, say that its page under
**Plugins** has it used in all of them. Say in one line what it does from now on, where its tab, viewer or command is, and how to change it later:
ask for the change, or run `/optimize <name>` after using it. It is under **Plugins**,
where they can turn it off, choose where it is used, go back to an earlier version or share it. When their agent
plus this plugin is what they will start from, offer **Save as agent** (`references/agent.md`).
