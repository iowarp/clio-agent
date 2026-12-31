# A plugin from a session

Every stage is a conversation with the person: go one stage at a time and wait for them where a
stage asks.

## 1. Read the session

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

## 2. Say what you found

Before any question, show the procedure you saw as a `clio.steps.v1` view (one step per
thing that was done, in order), then three short lists: what looks general (would be
done the same way next time), what looks like a one-off, and what will not be carried
over because the session itself flagged it, each with the way it should be done instead
when a loaded skill, a refusal or the person said one. Ask questions only for what the
record cannot answer.

## 3. Separate constants from variables

For every concrete value in the procedure (a path, a dataset, a threshold, a station
or sample id, a unit, a model), ask whether it is fixed for this lab or changes per
run. Group related values for readability, but let the person decide each one
independently. A lab might keep its site while changing the dataset and path, or
keep a unit while changing a threshold. Use a `ChoicePicker` per value or a short
list that lets the person name exceptions to a shared answer. Fixed values go into
the plugin's text. Changing values become a skill's inputs, a flow's options or a
command's arguments. Do not decide this alone:
it is the step most likely to be wrong.

## 4. Propose the parts

Show a plan: one row per part with what it does in the person's words and why it is that kind of
part (the table of `SKILL.md`), and below it the kinds you chose not to use and why. Use a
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

## 5. Detail each part with the person

Load the reference and the example of each part. For each, ask only the questions that change the
file: when should this skill be used (its description is its trigger, so use the person's words),
what should the behavior say when it refuses, which steps of the flow need their approval. One
part at a time.

## 6. Write, try, ask

As "Write, try, ask" of `SKILL.md` says, the review by a second agent only for the plugins it names.
Give that agent the names and descriptions of the skills this conversation lists too, and not the
session. A review that could not read the files is not a review: say so to the person.

## 7. Offer a trial

Offer a trial; a person who says "skip it" skips it. It needs a version the person accepted. Take
one or two tasks from the session and restate each as a new person would ask it, without the
answers. Run each twice as children, together (`spawn_agents_parallel` with `wait=true`): once as
this conversation is, and once without the plugin:

- `{"task": ..., "name": "with <plugin>", "plugins": {"add": ["private-local/<plugin>"]}}`
- `{"task": ..., "name": "without <plugin>", "plugins": {"remove": ["private-local/<plugin>"]}}`

Show the two answers side by side (a `Tabs` or two columns) and ask which is right. If the plugin
loses, ask why, correct it and offer the trial again. For a tab or a viewer, look at it
with `look_at_view`, which changes nothing on their screen, say where it is, and ask. Without spawn tools in this agent, say the trial needs the `delegation`
plugin and skip it.

## 8. Hand over

An accepted plugin already applies from the next message, where `applies_to` says; there is nothing
left to add. For work they will do again in other conversations, say that its page under
**Plugins** has it used in all of them. Say in one line what it does from now on, where its tab, viewer or command is, and how to change it later:
ask for the change, or run `/optimize <name>` after using it. It is under **Plugins**,
where they can turn it off, choose where it is used, go back to an earlier version or share it. When their agent
plus this plugin is what they will start from, offer **Save as agent** (`references/agent.md`).
