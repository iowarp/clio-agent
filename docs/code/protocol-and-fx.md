# ACP Protocol, fx Boundary, and Event Reference

This document details the JSON-RPC 2.0 ACP wire protocol spoken by `AcpJsonRpcClient` and `worker.py`, the exact `fx_adapter.py` boundary, the dual-pin `fx` conformance strategy, the complete `code.*` SSE event catalog, and the backend `ToolPresentation` contract.

## 1. ACP JSON-RPC 2.0 Session and Turn Lifecycle

CLIO speaks ACP v1 over newline-delimited JSON-RPC 2.0 on the child process's `stdin` and `stdout` (`src/clio_agent/gact/acp/jsonrpc_client.py`).

### Client Capabilities Advertised on `initialize`

```json
{
  "protocolVersion": 1,
  "clientInfo": {"name": "clio-agent", "version": "1.0"},
  "clientCapabilities": {
    "fs": {"readTextFile": false, "writeTextFile": false},
    "terminal": false,
    "session": {"notices": {}},
    "elicitation": {"form": {}, "url": {}}
  }
}
```

The engine owns its own file and terminal tools inside the OS write fence; CLIO advertises `session.notices` and `elicitation` (`form` and `url`) so engine notices and MCP elicitations route through CLIO's shared conversation and question dock.

### Session Open, Resume Without Replay, Load With Image Replay, and List Reconciliation

1. **Capability detection**: from `initialize`, CLIO inspects `agentCapabilities.sessionCapabilities` (`resume`, `list`), `agentCapabilities.loadSession`, and `_meta.fx.steering` (or `_meta.steering.supported` for `_session/steering`).
2. **Reopening a saved `acp_session_id` (`worker._reopen`)**:
   * If `sessionCapabilities.list` is advertised, CLIO paginates `session/list` (up to 20 pages) and runs `reconcile_engine_sessions` against all held Code threads and recorded rewind `fork_id` entries. Untracked engine sessions emit `code.session.reconciled` and are cached in `metadata.code_engine.reconciliation`. If the saved id is confirmed absent (`held_present is False`), CLIO emits `code.worker.resume_failed` (`acp_session_not_listed`) and falls through to `session/new`.
   * If `sessionCapabilities.resume` is advertised, CLIO calls `session/resume` (no transcript replay).
   * Otherwise, if `loadSession` is `true`, CLIO calls `session/load` with `handle.loading = True`. Historical `session/update` frames are counted (`replayed_updates`) without re-appending duplicate text, while session-level frames (`available_commands_update`, `usage_update`, `session_info_update`) still apply and any replayed `user_message_chunk` image blocks are extracted (`engine_model.replayed_image`), emitted as `code.session.replayed_image`, and deduplicated by SHA-256 digest / `acp_message_id` into the transcript (`turn_ledger.record_replayed_images`).
3. **Creating a fresh session (`session/new`)**: passes `cwd`, `mcpServers`, `_meta.fx` (`{"hooks": {"captureContent": false}}`, plus `"profileMcpServers": true` when approved servers were staged), and for `fx` appends CLIO's worktree/approval `systemPrompt` (`systemPromptMode: "append"`).
4. **Settings synchronization (`engine_model.apply_engine_settings`)**: enforces the engine's asking mode (`fx`: `ask`, `claude-code`: `default`) via `session/set_config_option` or `session/set_mode`, applies native model selection when `auth_mode == "native"`, and applies user-chosen settable `engine_options` (such as `effort`) while rejecting CLIO-owned options (`provider`, `model`, `mode`).

### Prompt, Mid-Turn Steer, Withdrawal, Durable Queue, and Cancellation

* **Prompt**: `session/prompt` carries `sessionId` and `prompt: [{"type": "text", "text": text}, *images]`. Image blocks are validated by `routes/code_images.py` (max 8 images, 5 MiB each, PNG/JPEG/GIF/WebP, engine `supports_images`, and evidenced model image modality) and carry `_meta.clio` provenance.
* **Mid-turn steering (`steering.py`)**:
  * For `fx` (`fx.steering`), sends `session/prompt` with `_meta.fx = {"steer": true, "inputId": "<id>"}` (validated against `^[0-9A-Za-z._-]{1,128}$`).
  * For generic engines (`_session/steering`), sends `_session/steering` with `_meta.steering = {"idleBehavior": "promptRequired"}`.
  * `AcpSupervisor` passes `_STEER_WINDOW_S = 0.5` (`supervisor.py`) to `steering.deliver_steer`, which waits that long for an immediate outcome. Correlation with streamed `user_message_chunk` updates uses `_meta.fx.steering.requestId` or `inputId`. Steers that arrive after the turn finishes (`dropped` / `turn_ended`) are queued onto `handle.resend` and drained as a follow-up turn unless the user cancelled.
  * **Withdrawal (`DELETE /v1/code/sessions/{sid}/steers/{steer_id}`)**: sends `$/cancel_request` for that steer's `req_id` and waits up to 2.0 s (`_WITHDRAW_WINDOW_S` in `routes/code_sessions.py`) for `-32800` / `dropped` confirmation (`409 steer_already_consumed` if the engine already absorbed it, `steer_not_withdrawn` if it kept it).
* **Durable prompt queue (`prompt_queue.py`)**: uses the same session mailbox (`routes/mailbox.py`) as the Agent composer. When a turn settles cleanly (and the session is neither paused, autostart-suspended, nor user-cancelled), `prompt_queue.promote_next` automatically promotes the head queued prompt unless its delivery is `held`. `prompt_queue.promote` steers with `input_id = queued_message_id` when the thread is active and starts a turn otherwise, then publishes `queued_message.promoted`. A promotion that fails for any reason other than `run_locked` holds the item and publishes `queued_message.promotion_failed` (`cause`, `recoverable`).
* **Bidirectional `$/cancel_request`**:
  * **Outbound (CLIO -> engine)**: `AcpJsonRpcClient.cancel_request(req_id)` fires on user stop (`supervisor.cancel`, alongside `session/cancel` and a 10 s forced-stop timer), on steer withdrawal, and on RPC timeouts or task cancellations.
  * **Inbound (engine -> CLIO)**: when the engine sends `$/cancel_request` with `params.requestId`, `AcpJsonRpcClient._dispatch_message` cancels the matching in-flight inbound handler task (`session/request_permission` or `elicitation/create`), which immediately retires the open approval or question card in CLIO's dock and replies with JSON-RPC error `-32800`.

### Inbound Permission Relay and MCP Form/URL Elicitation

* **`session/request_permission` (`permission_relay.py`)**:
  1. CLIO fleet MCP tools (`clio-*`, excluding `clio-bridge`) are auto-approved at the ACP layer because CLIO's own tool runtime enforces their policies.
  2. Non-mutating `clio-bridge` calls (`clio_workspace_context`, `clio_memory_search`, `ask_user_question`) pass without prompting.
  3. CLIO path policies (`permission_gate._policy_action_for_tool`) evaluate every location in the request: any `deny` denies and all `allow` (`allow`, `allow_session`, `allow_workspace`) allows, both settling immediately. Any `ask` falls through to the posture checks below with no automatic edit grant.
  4. Under `approval_mode == "bypass"`, or `approval_mode == "auto-edits"` (the Code default, `CODE_APPROVAL_DEFAULT`) for `edit`/`delete`/`move` strictly inside `worktree_path` when no path policy matched, the call is approved.
  5. Headless unattended sessions refuse interactive asks (`unattended.REASON_NO_PERSON`) and emit `code.permission.refused`.
  6. Interactive asks block on `permission_gate._ask_and_wait`, persist an open-ask breadcrumb in `metadata.code.open_asks` (so crashes reconcile on restart), and emit `code.permission.resolved` or `code.permission.cancelled`.
* **`elicitation/create` and `elicitation/complete` (`bridge_questions.py`)**:
  * Supports `mode: "form"` (translating `requestedSchema` via `elicitation_schema.translate_form_schema`) and `mode: "url"` (validating URL trust via `classify_url_trust(url, trusted_origins())`).
  * Both post a standard `QuestionDefinition` (`source = ELICITATION_QUESTION_SOURCE`) to CLIO's shared question dock and map the user's reply to `{"action": "accept", "content": ...}`, `{"action": "decline"}`, or `{"action": "cancel"}`.
  * Engine `elicitation/complete` notifications match `elicitationId` in `handle.pending_elicitations`, retire any still-open question card, and emit `code.elicitation.completed`.

## 2. The `fx_adapter.py` Boundary and Dual-Pin Strategy

`src/clio_agent/gact/acp/fx_adapter.py` (704 lines) concentrates every `fx`-specific behavior outside plain ACP:

* **Isolated `FX_HOME`**: `prepare_fx_home` builds `<instance_home>/fx/sessions_home/<sid>/` with `settings.json`, `cache/`, and `tmp/`, setting `FX_PROVIDER=clio_proxy`, `FX_MODEL`, `FX_PERMISSION_MODE=ask`, `NO_PROXY=127.0.0.1,localhost`, and `"permission": {"ask_user_question": "deny"}` when `CodeBridge` is attached (preventing duplicate question tools).
* **Model metadata injection**: feeds CLIO's resolved `context_window`, `max_output_tokens`, `supports_vision`, and protocol-specific `reasoning_efforts` into `settings.json` (`model_metadata`).
* **Context settings**: resolves `code.fx.auto_compact_percent` (`10..80`, env `CLIO_CODE_FX_AUTO_COMPACT_PERCENT`) and `code.fx.context_limits` (11 byte-cap keys, env `CLIO_CODE_FX_CONTEXT_LIMITS`).
* **Approved-only `profileMcpServers`**: `approved_profile_mcp_names` reads `code.fx.profile_mcp_servers` / `CLIO_CODE_FX_PROFILE_MCP_SERVERS` and per-thread `profile_mcp_servers`, rejecting wildcards (`*`) and `"all"`. `stage_profile_mcp_servers` copies only approved entries from `~/.fx/mcp.json` (or `CLIO_FX_PROFILE_MCP_PATH`) into `fx_home/mcp.json` and returns their loopback ports for OS fence carving.
* **Content-free `libfx/hook` telemetry**: CLIO requests `_meta.fx.hooks = {"captureContent": false}` on session creation. Incoming `libfx/hook` frames are validated by `hook_frame`: any frame where `contentCaptured` is not explicitly `False` is rejected with `{"reason": "hook_content_not_disabled"}`, and valid frames retain only `{event, step, timestamp}` across 19 allowed hook kinds (`_HOOK_KINDS`: `turn.*`, `step.*`, `model.start|admitted|output_start|end`, `tool.start|end|result`, `permission.*`, `wait.*`, `mcp.start|request|end`, and `delegation`).
* **Native checkpoints (`fork_session`)**: runs `fx session fork --id <source> --json` inside a network-denied confined shell (`sandbox.NET_DENY`) and verifies `kind == "session_fork"`, `files_complete is True`, `workspace_root`, and `history_turns >= 1`.
* **Profile slash commands (`manage_profile`, `fx_management.py`)**: exposes `/mcp`, `/workspace`, and `/skills` (using `O_DIRECTORY | O_NOFOLLOW` descriptor-safe operations for `SKILL.md`), releasing the idle worker after modifications.

### Dual `fx` Pin Strategy

| Pin Role | Version / Commit | Definition File | Purpose |
| --- | --- | --- | --- |
| Shipped release pin | `v0.0.18` | `src/clio_agent/gact/acp/fx_packaging.py` | Default user binary downloaded from `vercel-labs/fx` releases with archive + binary SHA-256 verification for `linux-x86_64`, `linux-arm64`, `darwin-arm64`, `darwin-x86_64`. Cached at `paths.user_cache_dir()/fx/0.0.18/<platform>/` (`fx_cache_dir`). |
| Dev conformance pin | `903704f61dd67351afb4824f3c6e6e0645453c56` | `scripts/build_fx_dev.sh` | Local Zig `0.17.1` build (Linux x86_64 only, binary SHA-256 `bf0cc358...` checked on every run) in the shared clone `.cloud-run/fx-dev/src-903704f61dd6/`; `bash scripts/build_fx_dev.sh --path` prints the binary for `CLIO_FX_BIN`, which drives `tests/test_gact/test_fx_conformance.py` against newer `fx` protocol additions (`elicitation/create`, `session/list`, `inputId` steering, `session/load` image replay). |

**Why pin bumps stay cheap.** The SDK plan (`docs/design/sdk/megachange-plan.md`, Phase 1 step 8) puts everything CLIO knows about fx's wire (settings layout, `_meta.fx` keys, steer, retry frames, MCP server metadata) in `fx_adapter.py`. A bump changes `FX_RELEASE_VERSION` and the asset SHA-256 pairs in `fx_packaging.py`, runs `test_fx_conformance.py` against the new binary, and fixes that one module. Running the same suite against the dev pin first shows which adapter lines a bump will touch before the release exists.

```bash
export FX_SRC=/path/to/fx  # local clone containing the dev pin, needed for the first build
CLIO_FX_BIN="$(bash scripts/build_fx_dev.sh --path)" \
  uv run pytest tests/test_gact/test_fx_conformance.py -m integration -v
```

## 3. Complete `code.*` SSE Event and Timeline Catalog

Every `code.*` event flows through `app.state.bus` (SSE) and turn-scoped events are recorded onto `TurnAccumulator.timeline`, persisted on the assistant message's `metadata.code_timeline`, and replayed via `GET /v1/code/sessions/{sid}/live` on reconnect.

| Category | Event Type | Key Payload Fields |
| --- | --- | --- |
| Worker & Session | `code.worker.started` | `engine_id`, `acp_session_id`, `resumed`, `replayed_updates`, `steering`, optional `replayed_images`, `model_facts`, `engine_switched_from`, `notice` |
| Worker & Session | `code.worker.resume_failed` | `acp_session_id`, `reason` (`engine_cannot_reopen`, `acp_session_not_listed`, `acp_session_not_found`), `detail`, `notice` |
| Worker & Session | `code.worker.released` | `reason` (`idle_timeout`, `evicted`, `fx_profile_changed`, `released`), `acp_session_id` |
| Worker & Session | `code.worker.exited` | `reason` (`process_exited`, `engine_stop_forced`, `server_shutdown`), `exit_code`, `engine_id` |
| Worker & Session | `code.worker.error` | `reason` (`update_routing_failed`, `response_routing_failed`), `detail` |
| Worker & Session | `code.session.closed` | `method` (`session/close`), `closed`, `acp_session_id`, `reason`, optional `detail` |
| Worker & Session | `code.session.reconciled` | `held_session_id`, `held_present`, `untracked[]`, `complete` |
| Worker & Session | `code.session.replayed_image` | `message_id`, `mime_type`, `data` or `uri` |
| Worker & Session | `code.thread.rewound` | `turn_id`, `mode` (`paired`, `files`, `summary`), `archive_id` |
| Turn & Stream | `code.turn.started` | `turn_id`, `acp_session_id`, `origin` (`prompt`, `steer`, `task`, `command`), `prompt`, optional `input_id` |
| Turn & Stream | `code.message.delta` | `text` (consecutive deltas coalesce in `TurnAccumulator.timeline`) |
| Turn & Stream | `code.thought.delta` | `text` (consecutive deltas coalesce in `TurnAccumulator.timeline`) |
| Turn & Stream | `code.tool.update` | Raw ACP tool fields + `tool` (projected v3 `ToolInvocation` with `presentation`) or `internal: true` |
| Turn & Stream | `code.subagent.status` | `agent`, `status`, optional `current_call`, `work_id`, `outcome`, `cause` |
| Turn & Stream | `code.turn.steered` | `text`, `delivery` (`absorbed`, `next_turn`, `next_prompt`, `queued`, `new_turn`, `steer`), optional `steer_id`, `input_id` |
| Turn & Stream | `code.steer.settled` | `text`, `outcome`, `reason`, `detail`, `resent_as_prompt`, optional `input_id`, `notice` |
| Turn & Stream | `code.turn.completed` | `turn_id`, `message_id`, `stop_reason`, `error`, optional `reason`, `checkpoint` (`files`, `summary`, `ready`, `reason`, `detail`) |
| Turn & Stream | `code.run.finished` | `session_id`, `state` (`finished`), `result` (`clio.code.run` v1 document published by `gact/code_runs.py`) |
| Turn & Stream | `code.turn.cancelled` | `acp_session_id` + `permissions_cancelled`, or `reason` (`turn_cancelled`, `server_shutdown`) |
| Turn & Stream | `code.turn.refused` | `reason`, `error`, `details` |
| Engine State | `code.context.update` | `used`, `size`, `percent`, optional `cost` |
| Engine State | `code.compaction.progress` | `compaction_id`, `status` (`completed`, `failed`), `origin` (`manual`, `auto`), `before_tokens`, optional `after_tokens`, `summary`, `error` |
| Engine State | `code.engine.commands` | `commands[]` (`name`, `description`, `hint`) |
| Engine State | `code.engine.session_info` | `title`, `updated_at` |
| Engine State | `code.engine.options` | `options[]` (`id`, `name`, `category`, `type`, `current`, `values[]`, `settable`) |
| Engine State | `code.engine.option` | Applied `method`/`configId`/`value`, or refusal `reason`, `detail`, `engine_id`, `notice` |
| Engine State | `code.engine.model` | Applied `method`/`modelId`, or refusal `reason`, `detail`, `engine_id`, `notice` |
| Engine State | `code.engine.hook` | `{event, step, timestamp}` or `{reason}` (`engine_hooks_not_negotiated`, `hook_content_not_disabled`, `unsupported_hook_frame`) |
| Engine State | `code.plan.update` | `entries[]` (`content`, `status`, `priority`) |
| Engine State | `code.notice` | `severity`, `title`, optional `reason` |
| Permissions & Elicitations | `code.permission.resolved` | `permission_id`, `tool_call_id`, `action`, `status`, optional `grantor`, `comment`, `tool` (updated `ToolInvocation`) |
| Permissions & Elicitations | `code.permission.cancelled` | `permission_id`, `tool_call_id`, `title`, `reason` |
| Permissions & Elicitations | `code.permission.refused` | `tool_call_id`, `title`, `kind`, `reason` (`unattended_no_person`) |
| Permissions & Elicitations | `code.elicitation.accepted` | `mode`, optional `tool_call_id`, `elicitation_id`, `url` |
| Permissions & Elicitations | `code.elicitation.declined` | `mode`, `reason`, optional `tool_call_id`, `elicitation_id`, `url` |
| Permissions & Elicitations | `code.elicitation.cancelled` | `mode`, `reason`, optional `tool_call_id`, `elicitation_id`, `question_id` |
| Permissions & Elicitations | `code.elicitation.completed` | `elicitation_id`, `matched` |
| Proxy & Config | `code.model.retry` | `state`, `attempt`, `message`, `cause`, `need` (from `_meta.fx.modelResponseRecovery`) |
| Proxy & Config | `code.model.failed` | `reason`, `status`, `message`, `provider_id`, `model_id`, optional `transient`, `upstream_code`, `retry_after_s`, `in_stream`, `notice` |
| Proxy & Config | `code.config.model_unverified` | `verified: false`, `provider_id`, `model_id`, `reason`, `detail` |
| Bridge & MCP | `code.bridge.unavailable` | `reason` (`bridge_requires_proxy_auth`, `bridge_requires_local_engine`) |
| Bridge & MCP | `code.tools.unavailable` | `reason` (`fleet_unresolved`, `mcp_server_unavailable`), `error` or `servers` |
| Bridge & MCP | `code.mcp.profile_skipped` | `reason` (`profile_mcp_server_not_found`, `profile_mcp_requires_isolated_home`), `servers[]` |
| Browser Preview | `code.preview.published` | `port`, `page_id`, `reason` (emitted by `gact/browser/preview.py`) |
| Browser Preview | `code.preview.unpublished` | `port`, `page_id`, `reason` (`requested`, `shell_closed`, `page_closed`) |

The catalog lists 44 event types: 41 named literally in `src/clio_agent/gact/acp/`, `code.elicitation.{accepted,declined,cancelled}` built as `f"code.elicitation.{ev}"` in `bridge_questions.py` (only `declined` has no literal), and the two preview events built as `f"code.preview.{state}"`. Every event passes through `turn_ledger.publish_code_event`, which attaches a presentation `notice` via `tool_presentation.with_notice`. The shared queue also publishes `queued_message.promoted` and `queued_message.promotion_failed` on the same bus.

## 4. Backend `ToolPresentation` Contract (`tool_presentation.py`, 713 lines)

Wave 2 Pass 3 moved all ACP tool and bridge presentation logic from `gact-tui` to `src/clio_agent/gact/acp/tool_presentation.py`, validating every projected presentation with `clio_agent.gact.tool_result_presentation.ToolPresentation`:

* **Stateful merging (`merge_tool_state` + `project_tool_frame`)**: merges streaming `tool_call` / `tool_call_update` frames by `toolCallId`, hides `_meta.fx.toolCall.internal == true` frames (`row["internal"] = True`), and attaches `row["tool"]` as a v3 `ToolInvocation`.
* **Rich kind-specific blocks**:
  * **Execute (`Run`)**: relative working folder (`working_folder`), `terminal` block with command, output, `exit_code`, `timed_out`, and byte truncation summary (`<shown> of <total> bytes shown`).
  * **Edit / Write (`Edit`, `Write`)**: locates the actual starting line number in the live worktree file (`_locate_edit_start_line`) and builds a unified diff hunk (`replacement_diff`) plus a clickable `file-link`.
  * **Read (`Read`)**: strips `<content>` tags and `N\t` line prefixes, computes `start_line` and syntax `language`, and renders a `code` block with `file-link`.
  * **Search (`Find files`, `Search text`)**: renders `query` and matched `code` output.
  * **CLIO Bridge (`present_bridge_call`)**: formats `clio_workspace_context`, `clio_memory_search`, `ask_user_question`, and archived `clio_session_transcript` directly from the bridge's served result cache (`CodeBridge.take_served`), preserving raw JSON in `output` as technical evidence.
  * **CLIO Fleet MCP tools**: forwards `clio_result.presentation.blocks` produced by `observe_mcp_result` directly, or unwraps standard MCP envelopes (`_MCP_ENV`).
* **Permission footers and open-tool closure**: `apply_permission_resolution` appends a `Decision` block (`Allowed once`, `Allowed for this thread`, `Allowed for this workspace`) or flips state to `denied`; `close_open_tools` closes any dangling `pending`/`in_progress` tool call at turn end as `cancelled` or `interrupted`.

## 5. Verification and Conformance Suites

| Suite | File (Lines) | Scope |
| --- | --- | --- |
| Fast deterministic Code acceptance suite | `tests/test_gact/test_code_acceptance.py` (1,984) | 7 end-to-end tests driving `fake_acp_server.py` (896 lines, via `CLIO_FX_BIN`) through the real loopback `AcpModelProxy` (wrong token 401, session token 200) against the real `build_app()` REST, WebSocket, and MCP APIs. Commit `3a98e55fe` folded 5 redundant suites into it; its docstring claims all 22 Code capabilities offline. |
| Dual-pin `fx` conformance suite | `tests/test_gact/test_fx_conformance.py` (494) | 4 opt-in `@pytest.mark.integration` tests driven against a real `CLIO_FX_BIN` binary (`0.0.18` or dev `903704f61`): single question tool, ACP/fx capabilities and context limits, `session/load` image replay, and `profileMcpServers` + elicitation conformance. |
| Focused ACP unit/seam suites | `tests/test_gact/test_acp_*.py` (8 files, 3,587 lines) | `test_acp_seams.py` (25 tests, 714), `test_acp_model_proxy.py` (13, 598), `test_acp_m3_bridge_and_packaging.py` (10, 799), `test_acp_fx_capabilities.py` (8, 479), `test_acp_wsl_route.py` (8, 153), `test_acp_engine_activity.py` (5, 393), `test_acp_fleet_call.py` (5, 156), `test_acp_tool_presentation.py` (4, 295). |
| Git, terminal, runs, and preview suites | `tests/test_gact/test_code_*.py` | `test_code_git_service.py` (22 tests, 24 collected cases), `test_code_runs.py` (8), `test_code_preview.py` (3). The `test_code_mode*.py`, `test_code_foreground.py`, `test_code_dispatch_close.py`, `test_code_task_records.py`, and `test_code_task_notify_windows.py` suites share the prefix but cover the separate Python code-mode kernel (`gact/code_mode/`), not CLIO Code. |
| Frontend Playwright E2E suite | `external/gact-tui/web/e2e/code-surface.spec.ts` (173) | 6 browser E2E scenarios against the deterministic Code fixture (`code-fixture.mjs`): review thread approval + git gating, live turn edit/commit/land, confirmation policy + `@` mentions + steer + stop, fenced PTY terminal + clipboard, unlanded delete guard, and 390x844 phone layout. |
