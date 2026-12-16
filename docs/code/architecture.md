# CLIO Code Architecture

This document covers the process topology, SDK subagent integration, git worktree isolation, confinement boundaries, REST surface, and module ownership of CLIO Code on `coding/coder-agent` (`clio-agent` `0e70ab634`).

## 1. System and Process Topology

CLIO Code runs inside the existing GACT FastAPI/SSE service (default port `:17800`, configured via `--port`, `gact.port`, or `CLIO_PORT`) alongside CLIO's main Agent runtime and the `clio-core` ARC daemon (default port `:9413`, defined as `_DEFAULT_CTE_CORE_PORT` in `src/clio_agent/arc/clio_core_config.py`, configurable via `arc.core_port` / `CLIO_CORE_PORT`).

`src/clio_agent/gact/code_boot.py` wires the Code subsystem into `app.state` during server startup:

* `app.state.acp_supervisor` (`AcpSupervisor`, `src/clio_agent/gact/acp/supervisor.py`): owns live `AcpWorkerHandle` instances, per-session file locks (`<instance_home>/acp/locks/<sid>.lock`), turn execution, steering (`_STEER_WINDOW_S = 0.5`), cancellation (`_CANCEL_GRACE_S = 10.0`), idle eviction (`CLIO_ACP_IDLE_TIMEOUT_S`, default 600 s, armed in `worker.arm_idle_timer`), and shutdown.
* `app.state.acp_tasks` (`AcpTaskOwner`, `src/clio_agent/gact/acp/tasks.py`): owns delegated `spawn_agent_task` / `ctx.call("code")` executions, deadline timers, `TaskHistory` settlement, and bidirectional Agent/Code handoffs.
* `app.state.code_terminals` (`CodeTerminalOwner`, `src/clio_agent/gact/code_terminal.py`): owns per-session fenced PTY shells served over `/v1/sessions/{sid}/terminal/stream` and explicit localhost port previews (`/v1/code/sessions/{sid}/previews`).
* `app.state.code_interactive` (`CodeInteractiveOwner`, `src/clio_agent/gact/acp/interactive.py`): owns exclusive server-PTY interactive `fx` leases (`POST`/`GET`/`DELETE /v1/code/sessions/{sid}/interactive`) streamed over `/v1/sessions/{sid}/terminal/stream?lease_id=...`.
* Startup reconciliation (`_reconcile_when_ready` in `code_boot.py`): once transcript boot finishes, recovers any `code_rewind_pending` threads (`threads.recover`), clears stale `metadata.code.interactive_lease` markers left by a dead server process (`interactive.reconcile_stale_leases`), and resolves orphaned permission prompts (`permission_relay.reconcile_interrupted_asks`).

### Process supervision and reaping

`AcpJsonRpcClient.start` spawns the engine with `asyncio.create_subprocess_exec` on piped stdin/stdout/stderr after `sandbox.wrap_confined(..., pdeathsig=True)` has wrapped the command, so the kernel signals the engine if the GACT server dies. An SSH route writes its secret preamble to stdin before the first frame. Two reader tasks (`acp-stdout`, `acp-stderr`) parse newline-delimited JSON; a stdout EOF while the client is still open fails every pending request with `process_exited` and the stderr tail as detail. `AcpJsonRpcClient.close` fails pending futures (`process_closed`), cancels inbound handler tasks, sends SIGTERM, waits 3 s, escalates to SIGKILL, reaps with `wait()`, cancels the readers, and releases the confined spawn. `AcpSupervisor._settle` then classifies the exit as `engine_stop_forced`, `server_shutdown`, or `process_exited`, cancels open dock waits, fails the open turn, and emits `code.worker.exited`. Requests default to a 120 s timeout (`request_timeout`); lifecycle RPCs such as `session/close` use 10 s.

Each active proxy-authenticated Code thread brings up at most three local process-plane pieces:

1. **ACP engine subprocess (`fx acp` by default, or native `claude-agent-acp` / `claude-code-acp`)**: communicates over stdio JSON-RPC 2.0 via `AcpJsonRpcClient` (`src/clio_agent/gact/acp/jsonrpc_client.py`).
2. **`AcpModelProxy` (`src/clio_agent/gact/acp/model_proxy.py`)**: ephemeral per-worker loopback HTTP server on `127.0.0.1:0` authenticated by a 32-byte URL-safe bearer token (`CLIO_ACP_PROXY_TOKEN`). It injects fresh CLIO provider credentials, forwards `/v1/chat/completions`, `/v1/responses`, and `/v1/messages`, meters token usage and cost, enforces session spend/token gates (`proxy_session.py`), and pins OpenAI Responses reasoning items (`ReasoningPin`).
3. **`CodeBridge` (`src/clio_agent/gact/acp/bridge_mcp.py`)**: process-wide loopback Starlette/FastMCP HTTP server on `127.0.0.1:0` with per-session bearer tokens. Mounts `clio-bridge` at `/mcp` (`BRIDGE_TOOLS`: `clio_workspace_context`, `clio_memory_search`, `ask_user_question`, `clio_ask_agent`) and `clio-tools` at `/tools/mcp` (`FleetProvider` exposing CLIO's science and data MCP tool groups, leaving out `fs`, `shell`, and `web_fetch` with reasons recorded in `fleet_tools.LEFT_OUT`).

## 2. Agent and Code SDK Integration

Coding engines are declared as defined subagents rather than a parallel dispatch stack.

### Declaration (`sdk/subagent.py` and `plugins/builtin/code/`)

`CodingEngine` in `src/clio_agent/sdk/subagent.py` subclasses `Subagent` with `kind = "coding_engine"`, `flow = ""`, and `CODE_CONTRACT = {"input": "CodeTask", "output": "CodeReport", "module": "clio_agent.gact.acp.code_contract"}`.

The built-in `code` plugin (`src/clio_agent/plugins/builtin/code/ai.iowarp.clio/subagents/code.py`) ships the default declaration carried by every Agent (removable by an agent delta):

```python
from clio_agent.sdk import CodingEngine

code = CodingEngine("code", engine="fx", description="...")
```

### Typed Contract (`src/clio_agent/gact/acp/code_contract.py`)

* **`CodeTask` (Pydantic `extra="forbid"`, `populate_by_name=True`)**:
  * `task: str = ""` (accepts alias `prompt`)
  * `title: str = ""`
  * `repo_path: str = ""`
  * `branch_name: str = ""`
  * `base_ref: str | None = None`
  * `create_worktree: bool = True`
  * `acceptance: list[str] = []`
  * `context: list[str] = []`
  * `files: list[str] = []`
  * `constraints: list[str] = []`
  * `approval_mode: Literal["ask", "auto-edits", "bypass"] | None = None`
* **`CodeReport` (Pydantic)**:
  * `status: Literal["completed", "failed", "cancelled"] = "completed"`
  * `reply: str = ""`, `session_id: str`, `link: str = ""`, `title: str = ""`, `approval_mode: str = ""`
  * `repo_root`, `worktree_path`, `branch`, `base_branch`, `base_commit`, `head_commit` (all `str = ""`)
  * `files: list[CodeFile]` (`path`, `status`, `additions`, `deletions`), `files_total: int`, `additions: int`, `deletions: int`
  * `commits: list[CodeCommit]` (`sha`, `subject`)
  * `commands: list[CodeCommand]` (`command`, `status`, `exit_code`, `output`)
  * `acceptance: list[str]`, `requests: list[str]`
  * `diff: str = ""`, `diff_truncated: bool = False`, `changes_unavailable: str = ""`

`CodeTask.thread_title` falls back to the first non-empty line of `task`, cut to 57 characters plus `...` when it is longer than 60 (`_TITLE_CHARS`). `task_report.py` bounds the report: at most 60 files (`_MAX_FILES`), 20 commits (`_MAX_COMMITS`), the last 12 commands (`_MAX_COMMANDS`) with 600-character output tails (`_OUTPUT_CHARS`), and a 24,000-byte diff (`_DIFF_BYTES`).

### Unified Dispatch Flow (`subagent_dispatch.py` to `AcpTaskOwner`)

Both `spawn_agent_task` (with target `"code"` or alias `"acp"`, or `strategy={"owner": "acp"}`) and flow `ctx.call("code", ...)` / workflow Code steps route through `Conversations.spawn` into `maybe_dispatch_coding_subagent` (`src/clio_agent/gact/acp/subagent_dispatch.py`):

1. **Resolution**: `session_coding_engine` checks the caller's pinned plugin resolution for a declared `coding_engine` subagent. Plugin overrides (`plugins={"add": ...}`) and unknown `strategy` keys are rejected with typed errors.
2. **Normalization**: `build_code_task` validates a `CodeTask`, mapping, plain string, or workflow step dependency dict (`{"task", "instructions", "inputs"}`) into `(CodeTask, existing_code_session_id)`. Upstream workflow step outputs in `inputs` become `From step <name>:` entries prepended to `context`.
3. **Preflight and idempotency**: derives deterministic handle `task_<sha256(caller.session_id + "\0" + invocation_id)>`, verifies the caller holds an active owning assignment, and returns an existing task snapshot if already spawned.
4. **Pre-launch HTTP wire check (`task_setup.proxy_model`)**: before allocating any git worktree or branch, `AcpTaskOwner._create_thread` resolves the proxy model and runs `wire_protocol(provider_id)`. Incompatible providers fail cleanly with a typed `AcpError` and leave zero orphaned worktrees.
5. **Posture capping (`capped_posture`)**: child approval posture is capped by the parent conversation's posture rank (`ask`/`ai-review` = 0, `auto-edits`/`spotter-ai` = 1, `bypass` = 2). A child can never escalate above its parent.
6. **Repository approval (`task_setup.approve_repository`)**: if `code_task.repo_path` points to a git repository outside the workspace's root and granted folders, CLIO prompts the person via `request_folder_access` before branching.
7. **Execution and typed report (`AcpTaskOwner._run_worker` and `_settle_with_report`)**: runs `acp_supervisor.run_turn`, builds `CodeReport` from the live git worktree diff, commit log (`base..HEAD`), and recorded execute commands (`task_report.py`), writes `{"answer": markdown, "code": report}` to `TaskHistory`, and mails the parent task notice.

## 3. Git Worktrees, Object-Store Fencing, and Rewind

`src/clio_agent/gact/code_git/` (8 modules, 2,246 lines) owns all repository operations:

* **Isolated worktrees (`worktrees.py`)**: threads allocate their own branch and worktree under `<instance_home>/code-worktrees/`, keeping the user's primary checkout untouched. `new_thread_branch` names the branch `clio/code-<8 hex>/work`, alone in its own ref directory so `commit_fence` can grant exactly that ref; a delegated `CodeTask.branch_name` becomes the leaf (`clio/code-<8 hex>/<branch-name>`, via `task_setup.thread_branch`), while the REST create route takes a person-supplied `branch_name` verbatim. Unheld non-git workspace folders are bound directly (`bind_folder`) when allowed.
* **Commit object-store fence (`object_store.py`)**: confined engines run with `commit_fence(Path(cwd))`, which redirects git object writes into a per-worktree alternate object directory so the engine never needs write access to the parent repo's shared `.git/objects`. At turn completion, `object_store.absorb_or_report` folds newly created objects back into the repository store.
* **Landing and publishing (`landing.py`, `publish.py`)**: supports `squash`, `auto`, and `ff_only` landing onto `base_branch`, direct commits, pushes, and PR creation via `gh`, all serialized by `locks.run_lock` and blocked while a turn is active (`code_turn_running`).
* **Paired checkpoints and Rewind (`threads.py`, `turn_ledger.py`)**: after every clean turn on an owned local worktree, `_checkpoint` captures a git ref snapshot (`object_store.capture`) paired with an `fx session fork --id <source> --json` snapshot and the `fx` binary SHA-256 pin. `POST /v1/code/sessions/{sid}/rewind` supports three modes (`paired`, `files`, `summary`), acquires the session run lock and quiesces the terminal (`code_terminals.quiescent`), validates the binary pin and history turn count, and records a recovery marker (`code_rewind_pending`) so crashes mid-rewind recover automatically on boot.

## 4. Security, Confinement, and Boundary Invariants

| Boundary | Enforcement Mechanism | Primary File(s) |
| --- | --- | --- |
| OS write fence (engine subprocess) | `sandbox.wrap_confined(..., profile=PROFILE_SHELL, pdeathsig=True, allow_connect_ports=...)` restricting writes to `[worktree, workspace_cache, engine_homes, fence.roots, fx_home, temp]`. Linux falls back to Landlock ABI net rules when another rung cannot carve loopback ports; macOS uses Seatbelt (`sandbox_acp_seatbelt`); Windows routes `fx` through WSL2 or SSH. | `src/clio_agent/gact/acp/jsonrpc_client.py`, `worker.py`, `transport_routing.py` |
| Engine environment (review item) | The engine inherits the GACT process environment (`{**os.environ, **overlays}` in `AcpJsonRpcClient._prepare_spawn`). CLIO injects no provider credential (model calls go through `AcpModelProxy`), but any key already exported to the server process is visible to the engine. | `src/clio_agent/gact/acp/jsonrpc_client.py` |
| Code-owned repository guard | When the Code engine is installed, `tool_code_owns_repositories_context(True)` sets `_CODE_OWNS_REPOSITORIES`. `code_owned_refusal` blocks the main Agent's file tools and drops git worktrees from the Agent shell's OS write roots, directing edits through `spawn_agent_task` (`agent="acp"`). | `src/clio_agent/tools/write_scope.py` |
| Worktree path confinement for CLIO fleet tools | `fleet_call.in_worktree` resolves relative paths against the thread worktree and raises `PermissionError("fleet_path_escapes_worktree: ...")` on any path traversal outside it. | `src/clio_agent/gact/acp/fleet_call.py` |
| Posture capping | `capped_posture(requested, parent)` enforces `rank(child) <= rank(parent)` across `ask` (0), `auto-edits` (1), and `bypass` (2). | `src/clio_agent/gact/acp/code_contract.py` |
| Approved-only `profileMcpServers` | `approved_profile_mcp_names` rejects empty entries, wildcards (`*`), and `"all"` with `engine_setting_invalid`. Only explicitly named servers are staged into `fx_home/mcp.json`, and only their loopback ports are carved in the OS fence. | `src/clio_agent/gact/acp/fx_adapter.py` |
| MCP URL elicitation trust classification | `bridge_questions.relay_elicitation` classifies every URL via `elicitation_schema.classify_url_trust(url, trusted_origins())`, declining invalid or disallowed URLs before opening a question card. | `src/clio_agent/gact/acp/bridge_questions.py` |
| Destructive action and auth guards | Rewind and `/mcp`, `/workspace`, `/skills` profile mutations call `guard_direct_destructive_action`. Terminal WebSockets enforce browser origin checks (`browser_origin_allowed`) and bearer/cookie auth (`_refusal`). | `src/clio_agent/gact/routes/code_sessions.py`, `code_terminal.py`, `fx_management.py` |
| No silent fallback | Every refusal, resume failure, model mismatch, skipped profile MCP server, or stream interruption emits a typed `reason` and structured event (`code.worker.resume_failed`, `code.model.failed`, `code.mcp.profile_skipped`, `code.bridge.unavailable`, `code.tools.unavailable`, `code.config.model_unverified`). | Across `src/clio_agent/gact/acp/` |
| Zero DSPy in `gact/acp/` | Verified: zero references to `dspy` anywhere under `src/clio_agent/gact/acp/`. | `src/clio_agent/gact/acp/` |

## 5. REST and WebSocket Route Catalog

### Code Session and Lifecycle (`src/clio_agent/gact/routes/code_sessions.py`, 516 lines)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/code/engines` | List configured ACP engines (`fx`, `claude-code`, custom), resolved binary paths, capabilities, and auth state. |
| `GET` | `/v1/code/models` | Return the Code model catalog (`?refresh=false&provider=`). |
| `POST` | `/v1/code/sessions` | Create a Code thread, bind repository/worktree, set model, approval mode, and optional spend/token budgets. |
| `GET` | `/v1/code/sessions` | List Code threads (`?workspace_id=&repo_root=`), returning flat `sessions` and `by_repo` grouping. |
| `GET` | `/v1/code/sessions/{sid}/engine-sessions` | Reconcile engine `session/list` against CLIO's held Code threads (`live`, `cached`, or `unavailable`). |
| `POST` | `/v1/code/sessions/{sid}/turns` | Run a prompt turn synchronously (`wait=true`) or asynchronously (`wait=false`, HTTP 202), admitting up to 8 images (5 MiB max each). |
| `GET` | `/v1/code/sessions/{sid}/live` | Return active turn id, in-flight `code.*` timeline frames, and current EventBus cursor for live hydration. |
| `POST` | `/v1/code/sessions/{sid}/steer` | Deliver mid-turn steering text (optional `input_id`) or start a turn when idle. |
| `DELETE` | `/v1/code/sessions/{sid}/steers/{steer_id}` | Request withdrawal of an unconsumed steer via `$/cancel_request` within a 2.0 s window. |
| `POST` | `/v1/code/sessions/{sid}/cancel` | Cancel active turn, pending steers, and open approval/question waits (`$/cancel_request` + `session/cancel` + 10 s forced-stop grace). |
| `PATCH` | `/v1/code/sessions/{sid}/config` | Update engine, model, approval mode, auth mode, settable engine options (rejecting CLIO-owned `provider`/`model`/`mode`), or run budgets. |
| `POST` | `/v1/code/sessions/{sid}/rewind` | Rewind thread (`paired`, `files`, or `summary`) under run lock and terminal quiescence. |
| `DELETE` | `/v1/code/sessions/{sid}` | Retire thread, close worker and terminal, remove worktree/branch (guarding unlanded work unless `discard=true`), and erase transcript/home. |
| `POST` | `/v1/code/sessions/handoff` | Hand off from an Agent conversation to a new Code thread (`CodeTask` + `source_session_id`, optional `start_turn`). |
| `POST` | `/v1/code/sessions/{sid}/handoff` | Send a Code thread's typed `CodeReport` back to an Agent conversation (named target, origin conversation, or new conversation). |

### Git Operations (`src/clio_agent/gact/routes/code_git.py`, 308 lines)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/code/repos/inspect` | Inspect a local repository (`?path=...`): root, HEAD, branch, dirty state, branches, worktrees. |
| `GET` | `/v1/code/sessions/{sid}/git/status` | Worktree git status against thread `base_commit`. |
| `GET` | `/v1/code/sessions/{sid}/git/diff` | Unified diff (`?path=&against_base=true&include_untracked=true&max_bytes=512000`). |
| `POST` | `/v1/code/sessions/{sid}/git/revert` | Revert named paths or all worktree changes (locked, blocked during active turn). |
| `POST` | `/v1/code/sessions/{sid}/git/land` | Land thread branch onto `base_branch` (`squash`, `auto`, or `ff_only`) and advance `base_commit`. |
| `POST` | `/v1/code/sessions/{sid}/git/commit` | Stage and commit changes in the thread worktree. |
| `POST` | `/v1/code/sessions/{sid}/git/push` | Push thread branch to remote (default `origin`, optional `set_upstream`). |
| `POST` | `/v1/code/sessions/{sid}/git/pr` | Open a pull request via `gh` (`title`, `body`, `base`, `draft`, `remote`). |

### Headless Runs, Schedules, References, Previews, Terminal, and Shared Routes

| Method | Path | Source File | Purpose |
| --- | --- | --- | --- |
| `POST` | `/v1/code/runs` | `routes/code_runs.py` (65) | Start a headless unattended Code run (`wait=true` or HTTP 202). |
| `GET` | `/v1/code/runs/{sid}` | `routes/code_runs.py` | Read headless run status and report record. |
| `POST` | `/v1/code/runs/{sid}/cancel` | `routes/code_runs.py` | Cancel a running headless Code run. |
| `POST` | `/v1/code/schedules` | `routes/code_runs.py` | Create a cron or one-shot scheduled Code job. |
| `GET` | `/v1/code/schedules` | `routes/code_runs.py` | List scheduled Code jobs. |
| `GET` | `/v1/code/sessions/{sid}/references` | `routes/code_files.py` (30) | Worktree `@` mention search (retained route alongside unified workspace references). |
| `POST` | `/v1/code/sessions/{sid}/previews` | `routes/code_previews.py` (41) | Publish an open localhost port from the thread terminal to the Browser tab. |
| `DELETE` | `/v1/code/sessions/{sid}/previews/{port}` | `routes/code_previews.py` | Unpublish a previewed localhost port (HTTP 204). |
| `GET` | `/v1/sessions/{sid}/terminal` | `routes/code_terminal.py` (220) | Inspect open session PTY terminal metadata. |
| `DELETE` | `/v1/sessions/{sid}/terminal` | `routes/code_terminal.py` | Close the session PTY terminal. |
| `WS` | `/v1/sessions/{sid}/terminal/stream` | `routes/code_terminal.py` | Bidirectional fenced PTY stream (`clio.terminal.v1`, binary output + JSON `input`/`resize`; accepts optional `lease_id` for an interactive `fx` lease). |
| `POST` | `/v1/code/sessions/{sid}/interactive` | `routes/code_terminal.py` | Acquire an exclusive interactive `fx` PTY lease, returning `lease_id` and `stream_path`. |
| `GET` | `/v1/code/sessions/{sid}/interactive` | `routes/code_terminal.py` | Inspect the active interactive `fx` PTY lease on a Code thread. |
| `DELETE` | `/v1/code/sessions/{sid}/interactive` | `routes/code_terminal.py` | Close the interactive `fx` PTY lease, roll up proxy usage, and release the session lock. |
| `GET` | `/v1/sessions/{root_session_id}/interactions` | `routes/interactions.py` (767) | Shared pending permission and question projection consumed by both Agent and Code docks. |
| `POST` | `/v1/sessions/{root_session_id}/interactions/{interaction_id}/respond` | `routes/interactions.py` | Shared response endpoint answering ACP approvals, `ask_user_question`, and MCP elicitations. |
| `GET` | `/v1/workspaces/code:<sid>/references` | `routes/references.py` (69) | Unified `@` reference search routed into the Code thread's worktree when `wid` starts with `code:`. |

## 6. Backend Module Ownership and Verified Line Counts

### `src/clio_agent/gact/acp/` (33 files, 9,768 lines)

| File | Lines | Responsibility |
| --- | ---: | --- |
| `turn_ledger.py` | 732 | `TurnAccumulator`, `OpenTurn`, `apply_acp_update`, `finalize_turn_ledger`, checkpoint capture, and paired Rewind. |
| `tool_presentation.py` | 713 | Backend v3 `ToolPresentation` builder for shell, edit (with worktree start-line lookup), read, search, MCP, bridge calls, and notices. |
| `fx_adapter.py` | 704 | Everything `fx`-specific beyond plain ACP: isolated `FX_HOME`, `settings.json`, `_meta.fx`, hooks, steering markers, profile MCP staging, `session fork`, and `/mcp` `/workspace` `/skills` management. |
| `worker.py` | 627 | `AcpWorkerHandle`, launch planning, OS-confined client launch, `open_acp_session`, resume/load, and `session/list` reconciliation. |
| `supervisor.py` | 621 | `AcpSupervisor`: per-session worker lifecycle, run locks, early steers, cancel with 10 s forced-stop grace, idle timers, and shutdown. |
| `tasks.py` | 599 | `AcpTaskOwner`: `spawn`, `message`, `cancel`, deadline timers, `TaskHistory` settlement, and Agent/Code handoffs. |
| `jsonrpc_client.py` | 401 | Async JSON-RPC 2.0 stdio client, OS fence + Landlock/Seatbelt port carving, bidirectional `$/cancel_request`, and inbound permission/elicitation dispatch. |
| `bridge_mcp.py` | 361 | `CodeBridge` HTTP FastMCP server (`clio-bridge` + `clio-tools`), per-session tokens, `clio_ask_agent`, and served-result cache for presentation. |
| `transport_routing.py` | 354 | Local, Windows WSL2 (`wsl.exe`), and remote SSH (`-R` reverse port forward + stdin secret preamble) execution routing. |
| `engine_model.py` | 330 | Model capability facts, effort parameter mapping, `session/update` state frames, `configOptions` tracking, and `apply_engine_settings`. |
| `steering.py` | 327 | `fx.steering` and `_session/steering` delivery, withdrawal, `user_message_chunk` correlation, and follow-up turn draining. |
| `subagent_dispatch.py` | 317 | Unified `CodingEngine` resolution, `CodeTask` normalization (including workflow `inputs`), and `Conversations.spawn` hook. |
| `engines.py` | 306 | Built-in engine specs (`fx`, `claude-code`), binary discovery, auth inspection, and model route resolution. |
| `permission_relay.py` | 306 | Bridges `session/request_permission` to CLIO policies, worktree `auto-edits`, unattended refusal, interactive dock, and restart reconciliation. |
| `model_proxy.py` | 302 | `AcpModelProxy`: loopback HTTP proxy for OpenAI Chat/Responses and Anthropic Messages with token/cost metering and transient retry budget. |
| `task_report.py` | 275 | Child prompt assembly, command history extraction, worktree diff/commit reporting, and Markdown `report_answer`. |
| `proxy_wire.py` | 271 | Protocol-aware `UsageMeter`, upstream error/quota classification, in-stream error detection, and `ReasoningPin`. |
| `wsl_discovery.py` | 267 | WSL2 distro probing, `fx` provisioning inside WSL, and distro-side state home resolution. |
| `bridge_questions.py` | 265 | Shared question dock integration for `ask_user_question`, ACP `elicitation/create` (form + URL with trust check), and `elicitation/complete`. |
| `fx_packaging.py` | 251 | Pinned `fx 0.0.18` release manifest, archive + binary SHA-256 verification, cache resolution, and CLI installer. |
| `fleet_tools.py` | 235 | `FleetProvider` exposing CLIO's science and data MCP tool groups to `fx` while excluding `fs`, `shell`, and `web_fetch`. |
| `types.py` | 235 | Typed dataclasses (`AcpEngineSpec`, `AcpUsage`, `AcpTurnResult`, `AcpSteerResult`, `AcpSessionReconciliation`) and usage rollups. |
| `task_setup.py` | 169 | Pre-launch `proxy_model` wire check, repository approval prompt, and worktree/folder binding. |
| `proxy_session.py` | 145 | Per-session proxy route resolution, delegation spend guard, spend/token gate, and user-facing failure notices. |
| `prompt_queue.py` | 131 | Durable prompt queue backed by the shared session mailbox (`promote` and idle `promote_next`). |
| `fleet_call.py` | 130 | Worktree-relative path confinement (`in_worktree`) and MCP-deadline-bounded task waiting (`wait_for_engine`). |
| `code_contract.py` | 100 | `CodeTask`, `CodeReport`, `CodeFile`, `CodeCommit`, `CodeCommand`, and `capped_posture`. |
| `fx_management.py` | 82 | `/mcp`, `/workspace`, and `/skills` command rows, authorization guards, and idle worker release after profile edits. |
| `engine_state.py` | 74 | Persists durable `metadata.code_engine` fields (commands, context usage, auto-title, reconciliation, pending compaction). |
| `embedded_server.py` | 61 | `LoopbackService` base class managing ephemeral `127.0.0.1:0` uvicorn threads for `AcpModelProxy` and `CodeBridge`. |
| `locks.py` | 43 | Cross-platform non-blocking per-session `FileLock` (`run_lock`). |
| `__init__.py` / `__main__.py` | 27 / 7 | Package exports and `python -m clio_agent.gact.acp` installer entrypoint. |

### Supporting GACT Code Modules

| Directory / File | Lines | Responsibility |
| --- | ---: | --- |
| `src/clio_agent/gact/code_git/` (8 files) | 2,246 | `worktrees.py` (513), `diff.py` (388), `threads.py` (329), `landing.py` (299), `object_store.py` (287), `publish.py` (266), `__init__.py` (89), `files.py` (75). |
| `src/clio_agent/gact/code_terminal.py` | 414 | `CodeTerminalOwner`, PTY session lifecycle, output ring buffer, preview publisher, and rewind quiescence. |
| `src/clio_agent/gact/code_runs.py` | 380 | Headless unattended Code runs and status records. |
| `src/clio_agent/gact/acp/interactive.py` | 292 | `CodeInteractiveOwner`, `InteractiveLease`, MCP staging, usage rollup, and restart cleanup for `clio code -i`. |
| `src/clio_agent/ui/code_cli.py` | Headless CLI client (`clio code`) over REST and SSE (`ClioClient` + `EventStream`). |
| `src/clio_agent/ui/code_interactive.py` | Raw-TTY WebSocket attach client for `clio code -i`. |
| `src/clio_agent/ui/code_render.py` | Terminal renderer, `--json` JSONL sink, and TTY approval/question prompts. |

## 7. Headless CLI (`clio code`)

`install/clio` routes `clio code` directly to `python -P -m clio_agent.ui.code_cli`, bypassing the full `clio-agent` entry point so `--help` stays under 200 ms. The client always talks to a CLIO GACT server (auto-started by the launcher unless `--url` is given).

### Commands

* `clio code "<prompt>"` (or piped stdin): creates a new Code thread on an isolated worktree branch for the git repository containing the current directory and streams the turn live.
* `clio code --continue [prompt]` (or `-c`): resumes the newest thread for the current repository.
* `clio code resume <thread> [prompt]`: sends a follow-up turn on an existing thread (accepts unique ID prefixes; `--model`, `--engine`, `--approval`, and budget flags patch config before the turn).
* `clio code ls [--repo PATH]`: lists Code threads newest first with state, branch, repository, and title.
* `clio code attach <thread>`: hydrates `GET /v1/code/sessions/{sid}/live` and streams an in-progress turn over `GET /v1/sessions/{sid}/events`.
* `clio code cancel <thread>`: cancels a running thread.
* `clio code diff <thread> [--stat] [--path P]`: prints the unified diff or diffstat against the thread base.
* `clio code land <thread> [--strategy squash|auto|ff_only] [--commit] [-m MSG]`: lands the thread branch onto its base branch via `POST /v1/code/sessions/{sid}/git/land`.
* `clio code run --repo R --prompt P [...]` and `clio code schedule create|list|delete`: unattended runs returning the `clio.code.run` version 1 JSON document and scheduled Code jobs.

### Streaming, Approvals, and Output Modes

* **Live rendering (default for `clio code "<prompt>"`):** streams assistant text deltas as they arrive, hides model thoughts unless `--show-thoughts` is set, prints one compact `ToolPresentation` row per tool call (never raw JSON), and finishes with an outcome, branch, worktree, diffstat, usage, and duration summary. Respects `NO_COLOR` and non-TTY streams.
* **Approvals and questions:** on an interactive TTY, permission and question interactions prompt in the terminal and post replies to `POST /v1/sessions/{sid}/interactions/{id}/respond`. Non-TTY runs follow `--approval` (`auto-edits` by default) and refuse interactive asks with exit code `3`.

## 8. Interactive Terminal Sessions (`clio code -i`, Stage 1)

`clio code -i [--continue | resume <thread>]` opens `fx`'s own interactive TUI on a Code thread. The `fx` process runs fenced on the CLIO server inside a PTY and speaks to CLIO's loopback `AcpModelProxy`; the CLI attaches the local TTY over WebSocket (`clio.terminal.v1`) in raw mode, forwarding raw keystrokes (including `Ctrl-C`) and `SIGWINCH` resize frames, and restores the terminal on exit or disconnect.

### Lease Lifecycle and Confinement

* **Exclusive lease (`CodeInteractiveOwner`):** `POST /v1/code/sessions/{sid}/interactive` acquires the session's `run_lock` for the full lifetime of the TUI, releases any idle ACP worker (`supervisor.release_idle`) so `fx` does not collide on its own session lock, and writes `metadata.code.interactive_lease` (`lease_id`, `who`, `since`, `pid`) onto the thread so Web, Desktop, and `clio code ls` can show that the thread is open in a terminal.
* **Conflict refusal:** while a lease is held, server prompts, steers, landing, revert, commit, rewind, config updates, deletion, and second interactive leases fail with HTTP `409` and typed reason `code_interactive_open`.
* **Fenced spawn and MCP staging:** `CodeTerminalOwner` launches CLIO's pinned `fx` binary (`fx --resume <acp_session_id>` when the thread already has an ACP session) in the thread worktree under `sandbox.wrap_confined` with loopback port carving for the model proxy, `CodeBridge`, and approved profile MCP servers. `prepare_fx_home` writes `settings.json` with `providers.clio_proxy` (`bridge_questions=False`), and bridge/fleet/profile MCP servers are staged into `fx_home/mcp.json` using `bearer_token_env` so bearer tokens stay in process environment variables rather than on disk.
* **Release, usage rollup, and crash recovery:** proxy token and cost usage rolls into `Session.usage_by_model` via `on_usage` and reconciles on release. The lease ends when the PTY process exits, on `DELETE /v1/code/sessions/{sid}/interactive`, or on server shutdown; `reconcile_stale_leases` clears orphaned `interactive_lease` metadata on server restart. Windows hosts refuse interactive leases with typed reason `terminal_unsupported`.

### Stage 1 Limits

* **Transcript import is deferred to Stage 2:** turns run inside the `fx` TUI are not yet imported into the CLIO Code message transcript (the lease retains `fx_home`, `cwd`, and `acp_session_id` so Stage 2 can import via `session/load` on release).
* **Native permissions:** `fx` asks tool permissions and questions directly inside its own TUI rather than routing through CLIO's web/desktop dock.
* **No Rewind checkpoints for TUI turns:** CLIO captures paired git and `fx` checkpoints only after ACP turns, so Rewind has no checkpoints for work performed inside an interactive TUI session.
* **No ACP `systemPrompt` append:** `fx 0.0.18` accepts `systemPrompt` only on ACP `session/new`, not via `settings.json` or CLI flags, so CLIO does not inject an ACP system prompt or modify `AGENTS.md` in the worktree.
* **Machine output:** `--json` emits JSON Lines (`thread`, `turn.started`, `text.delta`, `thought.delta`, `tool`, `notice`, `interaction`, `turn.completed`, `result`, `error`). `--output-format json` emits the single final `clio.code.run` v1 JSON document.
* **Cancellation:** the first `Ctrl-C` cancels the active turn and waits for its settled result (exit `130`); a second `Ctrl-C` quits immediately with exit `130`.
| `src/clio_agent/gact/code_jobs.py` | 177 | Scheduled cron/one-shot Code jobs. |
| `src/clio_agent/gact/code_boot.py` | 97 | Boot/shutdown wiring and restart reconciliation. |
| `src/clio_agent/gact/routes/code_*.py` (7 files) | 1,215 | REST and WebSocket route handlers (`code_sessions.py`, `code_git.py`, `code_terminal.py`, `code_images.py`, `code_runs.py`, `code_previews.py`, `code_files.py`). |
| `src/clio_agent/plugins/builtin/code/` (3 source files) | 40 | `plugin.json` (9), `plugin.py` (11), `subagents/code.py` (20). |
| `src/clio_agent/sdk/subagent.py` | 139 | `Subagent`, `PromptFile`, `CodingEngine`, and `CODE_CONTRACT`. |
