# CLIO Hooks

The hook system lets an operator run their own code at governance boundaries of a
CLIO turn — before a tool runs, before a model request leaves, at the prompt/stop
boundaries, and on every observed event. It is **one** declarative dispatcher over a
small set of transport adapters. Hooks may only **tighten** (a hook's `allow` never
lifts a caller's `deny`), a hook infrastructure failure is distinct from a user/hook
rejection, and a hook changes a call before any of CLIO's own checks, which then judge
the call it left.

This document is the wire contract, the config schema, the trust model, the event
set, and the audit surface.

---

## Configuration

Hooks are a **flat JSON array**, each entry keyed by a **required stable `id`**
(never positional — the identity is the id). The config is discovered, in ascending
precedence, from three scopes:

| scope     | location                              | wins on id-collision |
| --------- | ------------------------------------- | -------------------- |
| `user`    | `<user_config_dir>/hooks.json`        | lowest               |
| `project` | `<cwd>/.clio/hooks.json`              | middle               |
| `managed` | `hooks.managed_config` (admin, opt-in)| highest              |

`CLIO_HOOKS_CONFIG` (or `hooks.config`) points at a single explicit file instead of
user+project discovery. A malformed entry is dropped with a diagnostic naming its
`id`; the rest of the file still loads.

### Plugin hooks

A session's resolved plugins contribute hooks too: SDK `@hook` functions in a
plugin's `ai.iowarp.clio/hooks/*.py`, which run in process, and the commands of
an imported Claude Code plugin's `hooks/hooks.json`, which use the subprocess
contract below. They come from the session's pinned resolution, ordered child to
parent and by `before`/`after`, and the dispatcher runs them ahead of the
`hooks.json` entries above. Their scope label is `plugin:<plugin id>` and their
trust comes from the plugin's marketplace trust step rather than a content
fingerprint. See [PLUGINS_AND_FLOWS.md](PLUGINS_AND_FLOWS.md#hooks).

The agent writes files itself with `fs_write_file` and `fs_edit_file`, so a
`PreToolUse` hook sees every write before it happens. A Claude Code plugin's
matcher `Write|Edit` maps to those two tools, and its script reads the input it
was written for: `tool_name` `Write` or `Edit` and `tool_input` with `file_path`,
`content`, `old_string`, `new_string` and `replace_all`. A deny blocks the write
and its reason reaches the agent.

### Config knobs (file → env → default)

| config key                 | env                             | meaning                                                        |
| -------------------------- | ------------------------------- | -------------------------------------------------------------- |
| `hooks.config`             | `CLIO_HOOKS_CONFIG`             | single explicit config file (overrides user+project discovery) |
| `hooks.managed_config`     | `CLIO_HOOKS_MANAGED_CONFIG`     | the admin/managed hook file (highest precedence)               |
| `hooks.allow_managed_only` | `CLIO_HOOKS_ALLOW_MANAGED_ONLY` | `allowManagedHooksOnly` lockdown — drop every non-managed source |
| `hooks.trust_store`        | `CLIO_HOOKS_TRUST_STORE`        | override the trusted-fingerprint store path                    |
| `hooks.defer_timeout`      | `CLIO_HOOKS_DEFER_TIMEOUT`      | bounded park for a PreToolUse `defer` (default 24h)            |

### Entry schema

```jsonc
{
  "hooks": [
    {
      "id": "secret-scanner",           // REQUIRED stable id
      "on": ["PreToolUse"],             // one or more event names (below)
      "match": {                         // optional; absent ⇒ matches everything
        "tool": "hdf5_write",           // ANCHORED regex on tool name (^…$)
        "annotations": {"destructive": true},  // capability match on wire annotations
        "argsPattern": "secret|token"   // (unanchored) regex on JSON tool_input
      },
      "run": {                           // the transport adapter + params
        "type": "command",              // "command" | "http" | "prompt"
        "command": "/usr/bin/python3",
        "args": ["/opt/hooks/scan.py"]
      },
      "env": ["LAB_TOKEN"],              // server variables it is given: names, never values
      "timeoutMs": 30000,               // per-hook timeout (subprocess-enforced)
      "failClosed": false,              // deny-capable event ⇒ infra failure denies
      "enabled": true,
      "loopLimit": 0                     // Stop hooks only: per-hook re-drive cap
    }
  ]
}
```

`env` holds whole variable names. The value comes from the server's environment when the
hook runs, and CLIO never writes it to a record or a log. An entry that names one of CLIO's
own credentials (`CLIO_AUTH_TOKEN`, `CLIO_SECRET_*`, `CLIO_CRED_*`), or uses `*`, is dropped
with a diagnostic, like any malformed entry. Changing `env` changes the entry's fingerprint.

The `tool` match is **anchored** (`^…$`) so `Edit` does not match `NotebookEdit`.
`annotations` matches the wire `tool_annotations` block (`readOnly`/`destructive`/
`openWorld`), which is fail-safe for MCP tools nobody enumerated (an absent/malformed
annotation reads as the most-restrictive shape).

---

## Events

| event              | deny-capable | notes                                                                 |
| ------------------ | ------------ | --------------------------------------------------------------------- |
| `PreToolUse`       | ✔            | before every tool call and every check on it, see below               |
| `PostToolUse`      | —            | after a result (`payload.result`), CLIO's built-ins included; `deny` is feedback, `updatedToolOutput` rewrites view |
| `PostToolBatch`    | —            | after a turn's tool round resolves (observation)                      |
| `UserPromptSubmit` | ✔            | prompt boundary; `deny` vetoes the turn, `defer` suspends it          |
| `UserPromptExpansion` | ✔         | a typed slash command expanded, before its turn; the matcher runs against `payload.command_name` (`plugin:command`); `deny` stops the command, added context reaches the model with it |
| `Stop`             | — (bounded)  | completion gate; `deny` re-drives one more turn, bounded by `loopLimit` + a global cap |
| `Answer`           | —            | the settled answer, before persist (`payload.answer`); `note`, `check` `{passed,text}` and `updatedAnswer` + `reason` land as `answer_hook` notices / a visible revision (`gact/hooks/answer.py`) |
| `SessionStart` / `SessionEnd`         | — | session lifecycle observation                          |
| `SubagentStart` / `SubagentStop`      | — | child-turn lifecycle observation                       |
| `PreCompact`       | —            | before a transcript is compacted (observation)                        |
| `SemanticEvent`    | —            | fires on every emitted semantic event (observability)                 |
| `BeforeModel`      | ✔            | per LM request; `synthesize`/`model_override`/`request_patch`/`deny`  |
| `AfterModel`       | —            | per LM response; may rewrite `llm_response` before it enters context  |

### `PreToolUse`: which calls, and what happens to them

The hooks of a call run first, before any check, for MCP tools, CLIO's built-in tools and
plugins' Python tools alike.

* **Read-only calls** reach only the hooks whose `match.tool` names the tool: a pattern
  that matches it and does not match every name. `fs_read_file` and `fs_.*` see reads of
  files; `.*`, or an entry with no `match.tool`, see none. When a hook turns a read into
  something else, the other hooks then see that call.
* **`modify`**: the network, sandbox, read-only, Spotter, folder, rule and approval checks
  all judge the changed arguments, an approval binds to them, and the agent is told.
* **`synthesize`**: the tool does not run. The call must still be allowed.
* **`ask`**: the person gets the question (`reason`) once, on a card that shows the call as
  it would run, with Allow and Deny. A yes is also the ordinary approval of that exact
  call; access to a folder, leaving the sandbox and trusting code are still asked. In the
  `bypass` approval mode the answer is yes, recorded with the reason
  `hook_ask_approval_mode_bypass`; `"always": true` asks even there. Where nobody can
  answer, a question that must be asked refuses the call.
* **`defer`**: the call waits for an approval from any client, in every mode. The approver
  may give other `input` or a `result`; the call they leave is then judged like any other.
* Some callers can only run a call as it is or not at all: a call an outside agent makes,
  and CLIO's own questions about one exact action (connect this source, trust this plugin,
  run this script). A `modify` or `synthesize` there refuses the call with
  `hook_change_unsupported`.

`submit`, with which an agent ends its turn, is not a tool call: `Stop` and `Answer` hear it.

---

## The wire contract (exit-0 / exit-2 subprocess adapter)

The `command` adapter is the industry **exit-0/exit-2** wire, run with **no
controlling terminal** (no TTY): the JSON **envelope** is written to the hook's
stdin, stdout/stderr are captured.

* **exit 0** → parse stdout as the tagged-union decision object (empty stdout ⇒
  `allow`). A shell-profile banner before the JSON is tolerated (the first decodable
  `{…}` object is used). Exit 0 with non-JSON stdout ⇒ `allow`, recorded with the
  typed reason `hook_unparseable_stdout` (never a silent fail-open).
* **exit 2** → `deny`; stderr becomes the model-facing reason.
* **any other exit / timeout / missing binary** → a **hook infrastructure failure**
  (`HookInfraError`), which is deliberately DISTINCT from a `deny`. For a deny-capable
  event a `failClosed` hook denies with a message that says it is a hook failure (not
  a user rejection); otherwise it is non-blocking. Every such path records a typed
  reason (`hook_timeout` / `hook_crashed` / `hook_missing_binary`, and the ones below).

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
and the variables its entry names in `env`. An imported plugin cannot name any.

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

### Envelope (stdin)

```jsonc
{
  "schema_version": 1,
  "hook_id": "secret-scanner",
  "hook_event_name": "PreToolUse",
  "session_id": "…", "turn_id": "…", "cwd": "…",
  "tool_name": "hdf5_write",
  "tool_input": { … },
  "tool_annotations": {"readOnly": false, "destructive": true, "openWorld": false}
  // model_request:{model,messages,params,tools} for BeforeModel/AfterModel
}
```

### Decision (stdout)

```jsonc
{
  "decision": "allow",   // allow | deny | ask | modify | synthesize | defer
  "reason": "…",
  "always": false,                   // ask: also in the bypass approval mode
  "additionalContext": "…",         // concatenated across hooks
  "input": { … },                    // modify: mutated tool input
  "result": { … },                   // synthesize: fabricated tool result
  "updatedToolOutput": "…",          // PostToolUse: rewrite the observed output
  "llm_response": …, "model_override": "…", "request_patch": { … }  // model events
}
```

Merge is **most-restrictive-wins**: `deny > defer > ask > synthesize > modify >
allow`. Two `modify` decisions on one event is an **error** (the call is blocked,
never an arbitrary writer-wins). When one hook asks or defers and another changes or
answers the call, the person is asked about the call as changed.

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

## Audit (on the semantic highway)

**Every** hook invocation — the decision (`allow`/`deny`/`ask`/`modify`/`synthesize`/
`defer`), a denial reason, a hook error/timeout, and a pre-execution rejection —
emits **exactly one** `hook.invoked` semantic event. It rides the semantic-event
highway (captured FULL on the durable trace + ARC, queryable after the fact) — **not**
a new JSONL store (RULE 4 / #737). `hook.invoked` is trace-only substrate: it never
appears on the live UI wire. `SemanticEvent`-event invocations are the one exception
(auditing them would recurse on the highway) — they are still captured in the bounded
recent-invocation ring surfaced by `GET /v1/hooks`.

## Introspection — `GET /v1/hooks`

The read-only inspection surface (the `/hooks`-command analog; it replaced the CRUD
deleted in P2.1). It lists **every loaded hook** — including disabled and
content-untrusted ones — with its `id`, the events it runs `on`, its `match`
predicate, its source scope label (`user`/`project`/`managed`), its content `trust`
state, whether it is `enabled` (and a `runs` flag = enabled ∧ trusted), the names in its
`env`, and `sandbox` (whether its command runs in one, with the typed reason), plus the
bounded recent `hook.invoked` audit records.

---

## Cross-repo contract note

The gact-tui `contract/SPEC.md` `x_clio_hook_backend` enum does **not** yet include
`declarative` (the backend name this build reports on `GET /v1/capabilities`). Adding
`declarative` to that enum is a tracked cross-repo contract-sweep item; it is **not**
papered over on the CLIO side (the backend name is reported honestly).
