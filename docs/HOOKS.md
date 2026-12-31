# CLIO hooks

A hook is code CLIO calls as an agent works: before a tool runs, before a request goes to a
model, when a turn wants to end. It can look, refuse, ask the person, change what passes, or
answer in its place. It cannot grant anything: CLIO's own checks come after it and judge what it
left.

There is one engine (`src/clio_agent/hooks/`) for every hook, whoever wrote it:

| A hook from | is | and runs |
| --- | --- | --- |
| a plugin | a `@hook` function in `ai.iowarp.clio/hooks/*.py` | in a process of the plugin's own, held to what its card says; for CLIO's own plugins in the server's |
| an imported Claude Code plugin | a command of its `hooks/hooks.json` | in the conversation's sandbox, on Claude Code's wire |
| a script | a `@hook` function in `hooks = [...]` of its agent | in the script |
| `hooks.json` | an entry of the person, the project or the administrator | in the conversation's sandbox, on the wire below |

Plugins and scripts are described in [PLUGINS_AND_FLOWS.md](PLUGINS_AND_FLOWS.md#hooks) and in
the Python documentation. This page is about how hooks come together, `hooks.json` and what is
recorded.

## Several hooks on one point

The hooks of the conversation's plugins come first, child to parent and as `before` and `after`
say; then the entries of `hooks.json` by `id`; then the administrator's. A point runs in two
passes over that order.

1. **Shape.** Hooks that may change what passes, answer in its place, or route or repeat a
   request. Each one gets what the one before it left. An answer ends the pass. The last route
   counts.
2. **Judge.** Every other hook, on the final form. A refusal ends the pass. Every question is
   collected, and the person is asked once.

An administrator's hooks run last and always, also after a refusal or an answer. A refusal goes
before an answer.

A program of `hooks.json` says what it does only when it runs, so it runs in the first pass. When
a later hook then changes or answers the event, the program runs once more, on the final form.

A Python hook lists what it does in `may=`. One without it may do what hooks could before `may`
existed: refuse, add text, change a tool's result, and note, check or revise an answer. An action
that `may` does not list, or that the point does not take, is refused with a reason
([below](#what-is-recorded)); nothing is dropped silently.

## Points

| event in `hooks.json` | `On.` | when | what a hook may do |
| --- | --- | --- | --- |
| `SessionStart` | `session_start` | A conversation is created | `add` |
| `SessionFork` | `session_fork` | Before a fork or rewind | `deny`, `ask` |
| `SessionEnd` | `session_end` | A conversation is closed | it only looks |
| `UserPromptSubmit` | `prompt_submit` | A message is accepted, before anything is added to it | `deny`, `ask`, `change`, `answer`, `add` |
| `UserPromptExpansion` | `prompt_expansion` | A command became its prompt | `deny`, `ask`, `change`, `add` |
| `TurnStart` | `turn_start` | Before the prompt and tools of the turn are built | `change`, `add` |
| `BeforeModel` | `before_model` | Every model request | `deny`, `change`, `answer`, `route` |
| `AfterModel` | `after_model` | Every reply, before it is shown or recorded | `change`, `again` |
| `ModelFailed` | `model_failed` | A request failed after the provider's own retries | `route`, `again` |
| `PreToolUse` | `tool_call` | Every tool call | `deny`, `ask`, `change`, `answer` |
| `PostToolUse` | `tool_result` | Every result, raised errors included | `change`, `add` |
| `StepEnd` | `step_end` | A step is recorded, before the next request | `add`, `compact`, `finish` |
| `PreCompact` | `pre_compact` | Before a compaction | `deny`, `change`, `add` |
| `PostCompact` | `post_compact` | After a compaction succeeded or failed | `add` |
| `SubagentStart` | `subagent_start` | Before a child starts | `deny`, `ask`, `change`, `add` |
| `SubagentStop` | `subagent_stop` | A child finished, before its caller reads the answer | `deny`, `change`, `add` |
| `Stop` | `stop` | The agent wants to end the turn | `deny` |
| `Answer` | `answer` | The final answer, before it is saved | `note`, `check`, `revise` |
| `TurnSettled` | `turn_settled` | After the turn is published | `follow_up` |
| `SemanticEvent` | none | Every semantic event | it only looks |

`PostToolBatch` (`tool_batch`) is the released name of `StepEnd`, for steps that called a tool.
The table in `src/clio_agent/hooks/_points.py` is what the engine reads, and a test compares this
one with it. A program of `hooks.json` does there what the [answer](#answer-stdout) has a form for.

* **`UserPromptSubmit`** runs when a message is admitted, also while the agent works, on the text
  as it was typed. A refusal accepts nothing: the request is answered `403 hook_denied` with the
  reason. A change is what the conversation has and shows as sent; `metadata.hook_prompt` of the
  message says what was typed and which behaviors changed it. A question lets the message wait
  for the person, who allows or denies it, and an answer replies without a model; both give the message a turn of its
  own, after the one that runs. A schedule's text, another agent's and a queued message that goes
  by itself are judged as their turn begins, where a refusal ends the turn and keeps the message;
  a schedule's text that joins a turn which runs already is not judged. News that starts a turn,
  such as a task that ended, is nobody's message. The text of a command is changed on
  `UserPromptExpansion`.
* **`TurnStart`** runs once a turn. Text with a `section` goes at the end of the system prompt,
  and `tools` narrows the turn's tools; without a `section` it is read beside the message. The
  front of a request is what a provider caches, so a change after the first turn is stated in a
  note and the cached prompt stays, unless `hooks.turn_start` says `now` (the prompt is written
  again) or `compact` (with the next compaction). It is a setting of the conversation too. A
  hook that says the same as last turn adds nothing. A tool that was left out is refused at once,
  in scripts too (`tool_left_out`). An agent with a flow of its own reads sections beside the
  message, and its tools cannot be narrowed.
* **`StepEnd`** runs after each reply and its calls, before the next request, with the calls'
  whole records. `finish` ends the turn and the person reads the reason; it goes before
  `compact`. After the last step what is added waits for the next turn.
* **`PreCompact`** runs once a compaction is planned. A hook sets its focus, the records that stay
  word for word, or the summary, in which case no model is asked. A refused one is a
  `403 hook_denied` when the person asked for it; by itself CLIO tries again when more room is
  used up. One because a request no longer fitted cannot be refused.
* **`SubagentStart` and `SubagentStop`** run in the conversation that gives the work out.
  A refusal at the end sends the subagent back with the reason, as often as
  `hooks.stop_loop_cap`. Of one that failed or was stopped a hook only hears.
* **`SessionFork`** runs before a fork, a rewind or an undo changes anything, with the message
  whose turn it goes back to: the `message_id` of its `TurnStart`. The request waits for the
  person's answer.
* **`TurnSettled`** runs when everything about a turn is saved and shown. `follow_up` starts
  another turn, which says who started it. After `hooks.plugin_turns` in a row the person is
  asked; nobody there means no. After Stop nothing follows.
* **`PreToolUse`** runs before every check on a call, for MCP tools, CLIO's own and plugins'
  alike. The network, sandbox, folder, rule and approval checks then judge the final arguments,
  and an approval binds to them. A call that only reads reaches a hook that says what it `may`
  do, and of the others those whose `match.tool` names its tool: `fs_read_file` and `fs_.*` see
  reads of files; `.*`, or no `match.tool`, see none.
* **Changed arguments** are checked against the tool's schema. One the tool cannot take is not
  made (`hook_change_invalid`): the call goes on as it was and the agent is told, or it is refused
  when the hook fails closed.
* **`PostToolUse`** runs once for every call that ran or was answered: with the text of the error
  for one that failed or raised, and for a call a page makes too, where there is no agent to add
  context for.
* **A question** goes to the person once, on a card with the call as it would run. When several
  hooks ask, the card has each question with its own answers, and the call runs when every one
  got a yes. The agent reads the answer that was chosen and the person's comment. A yes is also
  the ordinary approval of that exact call; a folder, leaving the sandbox and trusting code are
  still asked. In the `bypass` approval mode and in a script's run nobody is there, and the
  setting `trust.unattended` answers ([Trust when nobody is there](PERMISSIONS.md#trust-when-nobody-is-there)).
  Its yes has the reason `hook_ask_approval_mode_bypass` or `hook_ask_unattended`. A question with
  `always` is asked in `bypass` too, and one with `unattended` set to `deny` is refused in a script's
  run. Neither lifts a setting that refuses.
* **Some calls cannot be changed**: one an outside agent makes, and CLIO's own questions about
  one exact action. A change or an answer there refuses the call with `hook_change_unsupported`.
* **`Stop`** does not run when the person stopped the turn. `submit`, with which an agent ends
  its turn, is no tool call: `Stop` and `Answer` hear it.
* **`SemanticEvent`** hooks run beside the turn, one after the other, and no turn waits for them.
  When they are slower than the events come, the oldest waiting runs are left out and
  `hook_events_dropped` is recorded.

Stop ends a hook that is running: a program with every process it started, an `async` function by
cancelling it, and a plain function by no longer waiting for it.

## On, Watch and Off

| mode | effect |
| --- | --- |
| `on` | the hook acts |
| `watch` | it runs, nothing it returns is applied, and its record has what it would have done |
| `off` | it does not run |

The person sets this for a conversation, and it holds for its subagents. It is the setting
`hooks.mode` of the conversation, and it can change while a turn runs:

```http
PATCH /v1/sessions/{id}/settings
{"hooks.mode": {"conversation": "on", "plugins": {"lab-safety": "watch"}, "behaviors": {"secret-scanner": "off"}}}
```

`{"hooks.mode": "off"}` is short for the whole conversation, and `null` clears it. The quietest
mode that covers a hook is its mode, the server's own (`hooks.mode`, `CLIO_HOOKS`) included, so
`CLIO_HOOKS=off` starts a server that a hook keeps from working. A project's configuration file
cannot set it. A managed policy that locks `hooks.mode` decides alone. An administrator's hooks
ignore all of this.

## `hooks.json`

A flat list of entries, each with an `id` that stays the same. Three files are read, and an entry
takes the place of one with its `id` in an earlier file:

| scope     | file                                |
| --------- | ----------------------------------- |
| `user`    | `<user_config_dir>/hooks.json`      |
| `project` | `<cwd>/.clio/hooks.json`            |
| `managed` | what `hooks.managed_config` names   |

```jsonc
{
  "hooks": [
    {
      "id": "secret-scanner",
      "on": ["PreToolUse"],
      "match": {                            // optional; without it, every event
        "tool": "hdf5_write",               // a whole tool name, as a regular expression
        "annotations": {"destructive": true},
        "argsPattern": "secret|token"       // searched in the JSON of the arguments
      },
      "run": {"type": "command", "command": "/usr/bin/python3", "args": ["/opt/hooks/scan.py"]},
      "env": ["LAB_TOKEN"],                 // variables of the server it is given: names only
      "timeoutMs": 30000,
      "failClosed": false,                  // true: a failure stops what it was asked about
      "enabled": true,
      "loopLimit": 0                        // Stop only: how often it may send a turn back
    }
  ]
}
```

`tool` names whole tools: `Edit` does not match `NotebookEdit`. For `UserPromptExpansion` it names
the command (`plugin:command`). `annotations` reads what a tool says of itself (`readOnly`,
`destructive`, `openWorld`); one that says nothing counts as the riskier of the two.

`env` holds whole variable names. The value comes from the server's environment when the hook
runs, and CLIO never writes it to a record or a log. One of CLIO's own credentials
(`CLIO_AUTH_TOKEN`, `CLIO_SECRET_*`, `CLIO_CRED_*`) cannot be named.

An entry CLIO cannot use is left out and the rest of the file loads. `GET /v1/hooks` lists it
under `findings`, with what to do. `run.type` takes `command` only.

### Configuration

| config key                 | env                             | meaning                                                        |
| -------------------------- | ------------------------------- | -------------------------------------------------------------- |
| `hooks.mode`               | `CLIO_HOOKS`                    | `on`, `watch` or `off` for this server ([below](#on-watch-and-off)) |
| `hooks.config`             | `CLIO_HOOKS_CONFIG`             | one file in place of the user's and the project's              |
| `hooks.managed_config`     | `CLIO_HOOKS_MANAGED_CONFIG`     | the administrator's file                                       |
| `hooks.allow_managed_only` | `CLIO_HOOKS_ALLOW_MANAGED_ONLY` | only the administrator's entries run                           |
| `hooks.trust_store`        | `CLIO_HOOKS_TRUST_STORE`        | where the trusted fingerprints are kept                        |
| `hooks.defer_timeout`      | `CLIO_HOOKS_DEFER_TIMEOUT`      | how long a held tool call waits for an answer (24 hours)       |
| `hooks.stop_loop_cap`      | `CLIO_HOOKS_STOP_LOOP_CAP`      | how often `Stop` hooks may send one turn back (8)              |
| `hooks.turn_start`         | `CLIO_HOOKS_TURN_START`         | how a change of the prompt reaches the model: `note`, `now`, `compact` |
| `hooks.plugin_turns`       | `CLIO_HOOKS_PLUGIN_TURNS`       | how many turns in a row plugins start without asking (5)       |

## The wire of a command

The event is written to the program's stdin as JSON. It has no terminal.

* **Exit 0**: go on, with the answer in stdout, if there is one. A banner before the JSON is
  ignored. Of several answers the strictest counts. Output that is no JSON means go on, and
  `hook_unparseable_stdout` is recorded.
* **Exit 2**: refuse. What the program wrote to stderr is the reason the agent reads.
* **Any other exit, a time limit, a missing program**: the hook failed. That is no refusal. With
  `failClosed` it stops what the hook was asked about, and the message says that a check failed
  and nobody refused. On `PostToolUse` and `AfterModel`, where it already happened, the agent
  reads that the content was withheld.

### Where a command runs

A command of `hooks.json`, or of an imported Claude Code plugin, runs in the same sandbox as
a shell command of its conversation: it writes the conversation's folders and temporary
space, reads what the read rules allow, and reaches the network under the conversation's
rules. A hook outside a conversation is held to its workspace. A `hooks.json` command starts
in the server's folder, where its relative paths are read; an imported plugin's starts in
the workspace.

It does not see the server's environment. It gets what any program needs to start (`PATH`,
`HOME`, the locale, the temporary folder, the proxy and certificate settings), what its
protocol defines (`CLAUDE_PROJECT_DIR` and `CLAUDE_PLUGIN_ROOT` for a Claude Code plugin)
and the variables its entry names in `env`.

A hook that fails because of this says so in its record:

| reason | the record says | what to do |
| --- | --- | --- |
| `hook_sandbox_denied` | it could not write outside the workspace, with the path | write inside the workspace, or permit the folder |
| `hook_env_withheld` | the variable is not passed to hooks | name it in the entry's `env` |
| `hook_fence_failed` | its sandbox could not be set up, so it did not run | see the `sandbox` row of `clio doctor` |
| `hook_unfenced` | this server has no working sandbox, or `sandbox.enabled` is off | the hook runs with the server's own access to files, as a shell command does there |

A command that exits 0 after a write the sandbox stopped keeps its decision, and
`hook_sandbox_denied` is recorded. Starting a command in the sandbox takes longer than
starting it alone, which counts most for a `SemanticEvent` hook: it runs for every event.
A `SemanticEvent` hook is not started for a network refusal while its own command is
running (`hook_own_refusal_skipped`), because the refusal may be its own.

### Event (stdin)

```jsonc
{
  "schema_version": 1,
  "hook_id": "secret-scanner",
  "hook_event_name": "PreToolUse",
  "session_id": "…", "turn_id": "…", "cwd": "…",
  "tool_name": "hdf5_write",
  "tool_input": { … },
  "tool_annotations": {"readOnly": false, "destructive": true, "openWorld": false}
  // prompt for a message or an expansion; payload for the rest, with the event's own fields,
  // model_request: {model, messages, params, tools} for BeforeModel and AfterModel
}
```

### Answer (stdout)

```jsonc
{
  "decision": "allow",       // allow | deny | ask | modify | synthesize | defer
  "reason": "…",
  "always": false,           // ask: also in the bypass approval mode
  "additionalContext": "…",
  "input": { … },            // modify: the tool's new arguments
  "result": { … },           // synthesize: the result in the tool's place
  "updatedToolOutput": "…",  // PostToolUse
  "updatedAnswer": "…",      // Answer, with reason; also note, and check {passed, text}
  "llm_response": "…",       // synthesize on BeforeModel; the new text on AfterModel
  "model_override": "…",     // modify on BeforeModel
  "request_patch": {"messages": [ … ], "params": { … }}
}
```

`defer` holds a tool call, a message or the end of a turn until somebody answers, from any client
and in every approval mode. The approver of a call may give other `input` or a `result`.

`request_patch.messages` with the messages of the request in their order sets their texts;
everything that is not text stays. Any other list takes the place of the conversation.

An unknown decision, or `modify` and `synthesize` without what they need, is a failure of the hook
(`hook_result_invalid`).

---

## Trust (content fingerprints)

A hook is operator-declared **code**. Trust answers one question: *has the content of
a previously-seen hook changed since it was last trusted?* — the threat being a
repo-shipped hook silently rewritten by a `git pull`.

On load, each hook gets a **content-hash fingerprint** (its declarative config + the
resolved command/script bytes), keyed by its stable `id`, compared to a persisted
trusted fingerprint stored **next to the hook config** (`hooks.trust.json` — it is
hook config, not agent state, so it is not a new store):

* fingerprint **unchanged** → `trusted` (the hook runs);
* fingerprint **changed** → `untrusted` — the hook **does not run** (dropped from
  matching), and the typed reason `hook_untrusted_content_changed` is recorded so the
  change is queryable. Re-approval = re-persisting the new fingerprint.
* fingerprint **unseen** → trust-on-first-use: `trusted` + persist. (A brand-new hook
  the operator just authored is not a "change".)

`allowManagedHooksOnly` (`hooks.allow_managed_only`) is the admin lockdown: it drops
every non-managed (`user`/`project`) source, so only managed/admin hooks run.

---

## What is recorded

Every run of a hook is one `hook.invoked` event in the conversation's trace, which the live
stream does not carry: the hook, its plugin and title, the mode, what it returned, what was
applied, the values before and after a change (of a request, the operations on its view), the hook
whose route or revision took the place of its own, how long it took, and `failure` with a
`message`. Runs on `SemanticEvent` are not recorded there, since the record is such an event.

| `failure` | meaning |
| --- | --- |
| `hook_raised` | its code raised something other than `PermissionError` |
| `hook_result_invalid` | what it returned is not an action |
| `hook_action_unsupported` | the point, or its call site, does not take the action |
| `hook_power_not_declared` | its `may` does not list the action |
| `hook_change_invalid` | the changed value is not valid there |
| `hook_timed_out` | it passed its time limit |
| `hook_cancelled` | the turn was stopped while it ran |
| `hook_crashed` | its program exited with something other than 0 and 2 |
| `hook_missing_binary`, `hook_spawn_failed` | its program is not there, or could not be started |
| `hook_fence_failed`, `hook_sandbox_denied`, `hook_env_withheld` | [above](#where-a-command-runs) |
| `script_hooks_offline` | its script is not running |

`GET /v1/hooks` lists every hook in the order they run, also those that do not, with their mode,
`match`, trust, whether they run in the sandbox, and `runs`; the entries that were left out
(`findings`); and the last records (`recent_invocations`). With `?session_id=` the hooks of that
conversation's plugins and script are among them, and the records are its own.

`GET /v1/sessions/{id}/plugin-activity` is what the app's Plugin activity shows: of a conversation
and its subagents, every run that did something, would have done something or failed, the newest
first, from those same events. A row has the hook's record, what it `did`, what it `would` have
done, and the person's `answer` to its question; `runs` counts every run of each hook. It is read
from the trace, so it goes back as far as the conversation.

## Trying a hook

`clio.testing.run_hook` runs a `@hook` function through the same chain, with no server:

```python
from clio.hooks.events import ToolCallEvent
from clio.testing import run_hook

event = ToolCallEvent(tool_name="shell_bash", tool_input={"command": "rm -r run_04"})
after, actions = await run_hook(confirm_delete, event)
```
