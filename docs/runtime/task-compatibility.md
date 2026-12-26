# Task tool compatibility

New agent catalogs use `query_tasks`, `observe_tasks`, `wait_tasks`,
`cancel_tasks`, `get_task_result` and `send_agent_message`. Existing agents may
explicitly request these shipped aliases for one Tasks release cycle:

| Legacy tool | Shared operation |
| --- | --- |
| `wait_agent_tasks(task_ids, timeout_s=None)` | `wait_tasks(tasks, return_when="all", timeout_s)`; results are returned under `results` |
| `observe_agent_tasks(task_ids, cursor=1, limit=40, pattern=None, include_state=True)` | Shared observation, with honest cursor migration below |
| `get_agent_task_output(task_id)` | `get_task_result(handle)` |
| `message_agent(task_id, message)` | `send_agent_message(target, message)` |

`cancel_agent_tasks` was an unfinished branch addition, not a shipped alias in
the selected compatibility baseline. Use `cancel_tasks`.

Native model-facing `wait_tasks` defaults `interrupt_on_mail` to true. An
authorized, eligible peer message, live human input, or question answer can
return `interrupted="mail_received"` with the tasks still going listed under
`unfinished`, each with its recorded `status` and `activity`.
This does not satisfy `return_when="all"`, settle/cancel a child, or consume mail.
The existing model-input commit delivers the addressed input before the next
model decision. Already committed messages do not interrupt a later wait;
task-result notices alone do not turn an all-wait into any-wait. Explicit false
keeps an outcome-only wait. The shared `TaskOperations.wait` API keeps false as
its default, so authored flow waits retain their existing control-flow contract.

An MCP-to-native Shell handoff retains the original approval for one exact
observer invocation. It does not create a session or workspace grant. Changed
arguments, app/session/workspace/assignment ownership, approval posture, applicable
policies or active playbook restrictions require the normal gate again. Reuse is
one-shot; current folder/source/symlink policy and SPOTTER clearance still apply
before native submission. PreToolUse interception remains at its original boundary;
a hook that changes the command cannot inherit approval for the old arguments.

`spawn_agent_task` takes `agent`, `task`, `placement`, `input_task_ids` and
`strategy`; `agent` names a defined subagent of the session's agent or an
installed agent (`marketplace/id`). The former `blueprint_id` argument is gone
with the blueprint system. `spawn_agents_parallel` preserves `spawns` and
`placement`; each entry uses the same agent, evidence and strategy preparation
as a single spawn. Invalid members return independent errors. Omitted or local
placement works. Special relay placement is explicitly rejected; configure an
ordinary MCP server instead.

Observation cursor `1` starts the new Core history epoch with an explicit
`legacy_history_unavailable` notice. Old numeric SSE resume positions cannot be
translated and return `legacy_observation_history_unavailable`. Returned string
cursors resume Core history. `limit` counts changed task rows, not old SSE events.
`include_state` exposes actual retained workflow state when available, never a
substitute task status. Missing state is explicit.

Output pages use a task-local Core namespace, newest chunks first, with per-chunk
offsets and continuations that retain omitted bytes. Omitted tasks receive
priority over new changes on already-served tasks in the next page. JSON fragments must be
concatenated before parsing. Pattern observation searches disclosed output and
progress messages, not descriptions or identity metadata. It scans available
pages before waiting; `search_start_cursor` identifies where that pattern search
began so earlier nonmatching output can be read independently. Matching searches
the complete integrity-checked logical output chunk, independently of its page
boundaries. A matching excerpt includes its exact span and an explicit truncation
marker; it does not pretend a partial excerpt is the entire match. No background
poller or mutable cursor store is added.

Historical IDs resolve only when unambiguous. Result reads return pending state
or the stored content with its exact reference. A result too large for the
parent's remaining context is not returned inline: it is
written once to the reading session's spill folder (deleted with the session)
and the read returns `result_file` (path, size, media type, typed `reason`)
and the head of the content in `result_excerpt`, with `result: null` (#1844).
A string result is saved as text, anything else as indented JSON. Long multiline
fields also get Markdown files in `result_file.text_files`. After a workspace
move the model sees the current `path`, `text_files` and `read_with` for those
saved results. Recorded observations retain the original paths. Ordinary file
references and read permissions do not change. A move retires source files only
after storage confirms the conversation and its owned sessions. A
`503 session_move_write_failed` is retryable; `restore_unconfirmed: true`
means both file locations are retained because storage has not confirmed
the restore. Retry the same destination even if the conversation already
appears there: the move checks its owned sessions and workspace index too.
After a confirmed repair, CLIO removes leftover hard links for sessions already
at the destination. Deletion uses each session's own workspace, even before
repair. In other move locations it removes only matching hard links, not
independent files with the same name or contents.

Conversation and workspace deletion check for active work before erasing any
sessions. An erase failure can still leave a partial deletion. On
`503 transcript_erase_failed`, `503 session_erase_failed` or
`502 mcp_app_cleanup_failed`, `details.session_id`
identifies the failed session. When present, `details.deleted_session_ids`
lists records already deleted by this request, in deletion order. Retrying the
original deletion finishes the remaining work; it does not restore those
records. Surviving sessions can accept new turns.

If storage does not confirm the final session deletion, `503 session_erase_failed`
identifies the affected session (possibly a child) and `store: session_records`.
`restore_unconfirmed: false` confirms restoration of the session record and
index only. With `true`, even that restoration is uncertain. Messages and
other data may already be gone in either case. Retry deletion when storage
is available; managed result files remain until deletion is confirmed.
When the store reports an explicit write refusal, `clio_core_writes_refused`
keeps its recovery instructions and includes this context under `details.session_erase`.

Version-1
`next_cursor` values from earlier releases still read paginated fragments at
`result.preview`, identified by `chunk_field`; no new cursors are issued. Explicit
collection is acknowledged through the recipient-input commitment used by
automatic delivery. Readable results remain available afterward.

`get_task_result(handle, select=["/workflow_state/delivery"])` reads selected
RFC 6901 JSON Pointer paths into a pointer-keyed result object. Escape `/` in a
dictionary key as `~1` and `~` as `~0`; array positions use canonical zero-based
indices. Missing paths fail explicitly. Selection does not change the immutable
source reference or authorization; both normal and committed delegated-evidence
reads retain their original scope. A selected value too large to return inline
is saved to a file the same way. Unselected dictionary reads include bounded
`result_keys` metadata.
The REST result route accepts repeated `select` query parameters.

`input_task_ids` selects readable finished task results in the spawning session's
own same-human tree, including a child's completed tool results. A read grant
for an unrelated peer does not make its result shareable. The
child receives bounded quoted evidence and the source handle to read with
`get_task_result`. That read returns only the exact snapshot in its confirmed delegation input,
including after a successor continues the stable session. It grants no sibling
task rights and cannot consume the source's completion notification. A separate
task grant changing later cannot silently switch those pinned result bytes.

Aliases are excluded from newly generated default catalogs. Remove them after
the first released Tasks compatibility cycle. Old registries, drivers and
mailboxes are not restored for compatibility.
