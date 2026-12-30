# Contracts of the plugin platform

What packages build against, written before the behaviour. The code is the contract; this
page says where it is and what it does not say by itself.

## Hooks and the host

| Contract | Where |
| --- | --- |
| Points (`On`), events, actions, `HookSpec`, `@hook`, `ModelView`, the fixed words | `src/clio/hooks/` |
| `PluginHost`: a protocol per capability, its value types, `Capability`, `HostError` | `src/clio/host.py` |
| `@command` and what a command returns | `src/clio/commands.py` |
| `run_hook`, `FakeHost` (signatures) | `src/clio/testing.py` |
| The table of points | `src/clio_agent/hooks/_points.py` |
| Events, actions and view operations as JSON; released return forms; how several hooks come together | `src/clio_agent/hooks/_events.py`, `_actions.py`, `_view.py` |
| `HookDispatcher.fire`, `HookOutcome`, `HookRecord`, `HookFailure` | `src/clio_agent/hooks/_outcome.py` |
| Messages between the server and a plugin's process | `src/clio_agent/hooks/_worker_messages.py` |

All of it needs the standard library and pydantic only, and `clio.hooks` and `clio.host` not
even pydantic. `tests/test_gact/test_hook_contract.py` loads it in a process with nothing
else and runs a hook there.

### Names

- `clio.Question` (what a set-up asks for) and `clio.Artifact` (a file of a finished run) keep
  their names. `host.questions.ask` takes its question as plain arguments and returns an
  `Answer`; an artifact of the host is an `ArtifactVersion`. The action `hook.answer` makes is
  `StandIn`, because `Answer` is the person's.
- The module of `@command` is `clio.commands`. A module `clio/command.py` would take the place
  of the decorator as `clio.command` once anything had imported it.
- `On.tool_batch` stays a member. A hook on it runs at `step_end` (`RENAMED`), and its event
  is a `StepEndEvent` whose `event` is `PostToolBatch`.

### Events

- Each point has one frozen class, and all are a `HookEvent`, so an old annotation still holds.
- `ev.payload` is not stored: it is made from the typed fields, in the form released hooks
  read. The JSON of an event does not carry it.
- `hook.change(x=...)` replaces the field the table names (`HookPoint.changes`): `text` is
  `prompt` on `prompt_submit`, `result` is `output` on `tool_result`. `changed(event, change)`
  is the one place that does it and checks the value. `params` are added to those there are;
  everything else takes the old value's place.
- `stop` does not fire when the person stopped the turn.

### The view

- Every part has the `id` of its context record; the texts, thoughts and media of one record
  share it. A part of a request that is not in the context gets an id of the server's own.
- What a hook gives back, and what the trace keeps, is `view.changes`: the operations. The
  server makes them again on its own view and then on the provider's request, addressed by
  record id, kind and position. So a picture's bytes and a provider's signatures never leave
  the server, and `MediaPart` holds no content.
- A thought whose text was changed has `signed=False`: the server must not send the provider's
  proof with it, and leaves the thought out where the provider takes no unsigned one.
- A dropped call takes its result along, and the reverse. What is left of a reply that is only
  thoughts or empty text goes too. A request that would be empty, or would start or end with
  a reply when the original did not, is a `ViewError` (`hook_change_invalid`).

### Actions

`HookPoint.actions` says which a point takes. Several at once: `PASSES` (shape, then judge)
and `MERGES` (chained, ends the pass, last wins, collected, joined).

| A hook written before the actions returns | It means |
| --- | --- |
| `None`, `hook.allow()`, `{"decision": "allow"}` | `Allow` |
| `hook.allow(text)`, `additional_context`, `additionalContext` | `Add(text)` |
| `hook.deny(reason)`, `"decision": "deny"`, exit code 2, a raised `PermissionError` | `Deny(reason)`; on `tool_result`, `Add(reason, objection=True)`, since the result stands |
| `deny` with context where the point takes no `add` (`stop`) | `Deny`, with the context after the reason |
| `"decision": "ask"` with `reason` | `Ask(reason)` |
| `"decision": "defer"` with `reason` | `Defer(reason)`, from `hooks.json` only |
| `"decision": "modify"` with `input` | `Change(arguments=input)` |
| `"decision": "synthesize"` with `result` | `StandIn(result)` |
| `hook.replace(output)`, `output`, `answer`, `updatedToolOutput`, `updatedAnswer` | `Change(result=output)`; on `answer`, `Revise(output, reason)` |
| `note`; `check: {passed, text}` | `Note(note)`; `Check(passed, text)` |
| `"decision": "synthesize"` with `llm_response` on `before_model` | `StandIn(its text)` |
| `llm_response` on `after_model` | `Change(text=its text)` |
| `"decision": "modify"` with `model_override` | `Route(model_override)` |
| `"decision": "modify"` with `request_patch: {messages, params}` | `Change(view=..., params=...)`; `messages` that match the view's one by one set their texts, any other list takes the place of the conversation |
| an unknown decision, `modify` or `synthesize` without its value, or a value with another decision | `hook_result_invalid` |
| `systemMessage` | nothing: no code ever read it |

`hook.allow`, `hook.deny` and `hook.replace` still make these mappings, because the engine in
`gact/hooks/` reads nothing else. `read_returned` reads both forms.

A Python hook with no `may` has `released_powers(point)`. It then answers what it always could,
and at points where a refusal had no effect before (`subagent_start`, `pre_compact`) it has one.

### Records

`host.records` holds what the Science log needs, and a discussion board needs the same.

- A record is never edited: a change is another record that links to it.
- A `group` is a set of records across conversations (one study). A record written with
  `group=OWN_GROUP` starts one that has its id. Reading a group finds every record of it in the
  workspace, whichever branch wrote it. `groups()` finds the groups of a conversation or of
  the workspace.
- `key` makes writing the same twice one record. Without one, it is the tool call and the
  place in it.
- A decision that rests on earlier records (what is left of a declared budget, an open check)
  is made safely with `revision`: read the page, decide, and `append(..., revision=page.revision)`
  writes nothing when the group changed in between (`records_changed`: read again).
  `append_all` writes several or none.
- What was written in a part of the conversation the person rewound or cleared is not
  returned, unless `undone=True`.
- An entry of the Science log is a record: `type` (`kind`), `fields` (`body`), `id`, `branch`
  (`conversation`), `study` (`group`), `created_at`, `invocation` (`call`) and `links` map one
  to one.

### Messages of a worker

One JSON object a line. The server sends `call` and `cancel`, the process sends `host_call`
while a call runs, and either side answers `result` or `error` under the id it was asked with.
A cancelled call is still answered (`cancelled`). A hook's result is a list of actions; an
unreadable return is an `error` with `not_data`. Bytes travel as base64.
