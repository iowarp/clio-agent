# Tool calling, progressive disclosure and long-horizon work: implementation plan

This plan covers item (c) of the CLIO 1.0 release, programmatic tool calling, together with the work that decides whether it pays off: the exploration primitives it calls, progressive tool disclosure, step cost, and long-horizon operation. It comes before the RLM plan because RLM is a defined case of `run_code`, in the same way that debate is a defined case of a workflow. RLM, the in-app browser and any later code-driven feature run in the kernel this plan builds.

It turns two design documents into one contract: "CLIO exploration speed: findings for the PTC and tool disclosure campaign" and "Long-horizon exploration in CLIO: an evolving session plan" (both 2026-10-29), plus the `run_code` design from the programmatic tool calling write-up of 2026-10-22. The plan has six workstreams, each building on the ones before it:

1. **The prompt foundation.** The base agent's and the subagents' prompts are measured, scoped to the tools each agent actually has, and rewritten to explain how to work: parallel steps, exploration, persistence, delegation. Everything else builds on them.
2. **Exploration primitives.** Ranged reads with line numbers, a files-only search mode, a glob tool, and spill files the agent can page through.
3. **A fast explorer.** The `explore` role runs on a fast model with read tools and a lean prompt, and the parent can spawn a batch and get the reports back in the same call.
4. **Progressive tool disclosure.** Large tool sets are deferred: the prompt names each deferred server and its tools, and `search_tools` loads their schemas.
5. **Programmatic tool calling.** One native `run_code` tool backed by a persistent, confined Python kernel whose tool stubs call back through the agent's existing tool path.
6. **The session plan.** The plan made in plan mode becomes the session's living plan: the agent keeps editing it as it works, CLIO keeps it and re-injects it after compaction, and the rail shows it. Todos stay a separate, near-term step list.

Each workstream's presentation in the web UI ships in the same phase as its producer change (Design: presentation).

The work runs to completion without stopping for review. The human reviews the finished branches.

## Contract

This plan is the contract for the six workstreams. The megachange design documents still govern everything they cover, and decisions D1 to D29 in `acceptance-ledger.md`, the F decisions of `delegation-fork-science-plan.md`, the M decisions of `long-term-memory-plan.md` and the model fleet decisions in `model-fleet.md` stay in force. When code and this plan disagree, change the code. If the plan turns out wrong, choose the fix that best keeps its intent, update this document in the same change, and record the decision in the ledger.

| Document | Governs |
| --- | --- |
| This plan | The base agent and subagent prompts, exploration tools, the explorer role, tool disclosure, `run_code` and its kernel, the session plan, and their presentation |
| [tool-calling-ledger.md](tool-calling-ledger.md) | This plan's decisions, baselines and acceptance evidence |
| `plugins-and-composition.md` | Plugins, the composed prompt, fragments |
| `agent-sdk.md` | `Agent`, `Subagent`, `Plugin`, `plugin check` |
| `orchestration-semantics.md` | The task layer, flows, `ctx` |
| `model-fleet.md` | Model selection, `Prefers`, `model_choice` |
| `plugin-change-delivery.md` | How tool lists change mid-session without breaking the cached prefix |
| `runtime/sandbox.py` and `sandboxing-campaign-2026-07.md` | Confinement; the kernel uses it, does not redefine it |

Base: `develop` at `32d7cbc6` in clio-agent (after #1911, which lists every declared MCP server's tools before the first model request, and #1912), with its submodule pins: gact-tui `e025d306` and the marketplace at `458d7da9` (`DEFAULT_MARKETPLACE_COMMIT` in `plugins/service.py`). UI work happens in `external/gact-tui`, which the cloud stack serves; evaluation stacks point `CLIO_DEFAULT_MARKETPLACE` at the marketplace checkout on this plan's branch. Delegation, fork, the science log, long-term memory and the model fleet have landed there. This plan's decisions use the prefix `TD`; its evaluation tasks use `P` (performance) and `H` (long-horizon), and its qualification scenarios use `T`.

## Two phases of qualification

This plan is implemented and qualified in two passes.

- **Cloud phase (this branch).** Claude only: the `claude_code` provider, which uses the text tool engine. Everything is implemented, and every scenario that can run on Claude runs live.
- **Local phase (later).** Open models through the fleet, a real Home Assistant MCP server, the Anthropic and OpenAI native tool-search paths live, the Tauri desktop, Windows and HPC.

| Item | Cloud phase | Local phase |
| --- | --- | --- |
| Evaluation tasks P1 to P10, H1 to H3 | `claude_code` engine; P1 to P4 also on Claude Code itself | Open model |
| Large deferred MCP server (T5) | A synthetic MCP server with about 90 tools | Real HA-MCP |
| T6, T16 | Recorded as local phase | Run |
| Everything else | Live on a freshly restarted stack | Repeat on open models where relevant |

## Rules

The megachange rules carry over unchanged: delete and replace, the task layer is the only execution authority, the model decides, no silent fallback, one mechanism per concept, no fifth store, the repository rules in `AGENTS.md`, and evidence over claims. Six more apply here:

1. **One execution path for tools.** A call from a script, a direct call and a call from a child all run through the same instrumented dispatch: permission gate, file policy, hooks, MCP v2 tasks, cancellation, the observer and presentation. The kernel never gets a second path, an MCP client or credentials.
2. **The cached prefix stays stable.** Nothing in this plan changes the system text or the tool list in the middle of a conversation except through the mechanisms in `plugin-change-delivery.md`. `run_code` has one fixed schema for the life of the process.
3. **Provider independent, CLIO's own capabilities.** Everything works on every provider, including open models and the `claude_code` text engine. Providers are inference only: CLIO does not use provider-native tool search (Anthropic `defer_loading`, OpenAI `tool_search`), vendor-hosted programmatic tool calling, or the built-in tools of the Claude Code and Codex agents. `search_tools` and `run_code` are CLIO's mechanisms on every provider.
4. **Surface reality, never decide.** The runtime may show the agent structured state the agent wrote (its plan, its budget, a spilled file's path). It does not decide that work is unfinished, route calls, or pick tools for the agent.
5. **Measure before and after.** Every workstream is judged against the Phase 0 baseline on the same tasks, not against expectations.
6. **Prompts explain, they do not handcuff.** Prompt text tells the model how to work and what state means. It does not add "exactly once" or "never" rules to suppress a failure seen in one run; that failure is fixed at its cause (`.claude/CLAUDE.md`, principle 3). A prompt change is judged by the evaluation like a code change.

## Out of scope

Do not implement, stub or reserve fields for these:

- RLM semantics (`llm()` leaves, the `rlm` subagent, recursive context handling). That is the next plan; it adds its own kernel binding.
- The in-app browser and its `page` object (item g). It also adds its own kernel binding later.
- Replacing `run_workflow` or declared flows with scripts. Flows stay as `orchestration-semantics.md` defines them.
- Images or other media in `run_code` observations, beyond the one path below. A script writes a file and views it with `view_image` or `view_pdf`; the viewed media rides the `run_code` call's result to the model's next step (`gact/model_media.py`, at most `tools.script_media_max` per script, default 8), and a background script's view is refused as not shown.
- Changes to the science log. It stays the user-facing record of a study and is not the session plan.
- Desktop or remote-relay kernels. The kernel runs where the agent's tools run.
- Collapsing a whole server behind one enabling tool. Name lists make deferral cheap enough that a second level is not needed.

## Current state

What exists at the base, verified against `9a365758`, so nothing is rebuilt and nothing is missed:

- **The loop.** `ClioReAct` (`gact/agents/clio_react.py`) runs one model call per step and every call it emitted concurrently in a `ThreadPoolExecutor`, results in call order. `max_iters=0` means no step cap, and a turn ends when the model makes no tool call. The batching hint is `TOOL_USE_NOTE` (line 99), injected once per agent context. `_refresh_tools` reassigns the listed tools mid-turn when a connected server sends `tools/list_changed`.
- **File tools.** `fs_server.read_file` (`tools/servers/fs_server.py`, around line 91) takes only a path and returns `{path, size_bytes, content, truncated}` up to 256 KB, which `mcp_executor` serializes with `json.dumps`, so source code reaches the model as one escaped string with no line numbers. `search_text` is literal, `context_lines=2`, up to 100 matches, with no files-only mode and scan caps of 1,000 files and 3 s. `list_directory` is one level. There is no glob tool.
- **Result bounding.** `bounded_model_tool_result` (`tools/mcp_result_projection.py:62`) cuts MCP results at `limits.model_tool_result_chars` (12,000) and spills the rest to the session spill folder, telling the model to read it in parts, which `read_file` cannot do. Native tools have no equivalent bound. Since `9bb0b117`, a subagent result over `limits.agent_task_output_digest_chars` (8,000) is saved whole to the same spill folder with `result_file` and `result_excerpt`.
- **Delegation.** The marketplace `delegation` plugin defines `explore`, `planner` and `review` (`subagents/roles.py`), all `derive="caller"`, `effects="read"`, with no `Prefers`, so `explore` runs on the caller's model with the caller's whole prompt and every schema. `spawn_agents_parallel` (`gact/spawn_tools.py:109`) accepts a per-assignment `model` and returns handles; collecting reports needs a separate `wait_tasks` call. The fleet (`gact/fleet/selection.py`) records `model_choice` for every child.
- **Tool surface.** `_agent_tools` (`gact/agents/builders.py`) sends every native, gateway and declared MCP tool schema on every step: 84 tools and about 20k tokens for the standard agent, almost all of them CLIO's own plugin tools (it declares one MCP server, `web`); HA-MCP alone adds 86. `_clio_unlisted` (`clio_react.py:171`) and `with_tool_introductions` (`gact/agents/prompt_basis.py:154`) already let a tool become callable mid-session without rewriting the prefix; an introduced tool joins the tool list at the next compaction. `with_tool_introductions` only appends to an existing `plugin_change` injection, and the `claude_code` engine's rules tell the model to call only listed tools. There is no deferral flag and no tool search. Skills already disclose progressively through `load_skill`. `MCPServerSpec` has no server description, `mcp.json` accepts only fixed server fields, and an MCP server's `initialize` instructions are captured only by the diagnostic handshake.
- **First request (#1911).** A declared MCP server whose tools are not known (no valid cached listing) is prepared and listed before the first model request; the old two-second grace and `wait_for_tools` are deleted. A valid cached listing is used immediately and starts no server: the server starts at its first call. HTTP/OAuth listings are read live per connection and are not cached.
- **Fragments.** `plugins/builtin/core/ai.iowarp.clio/prompt/tasks.md` (`core.tasks`) is 1,564 words, about 2.5k tokens on every request of every agent, children included. `guidelines.md` is 110 words. The only explicit "batch independent calls" instruction is in a science-only marketplace skill. A fragment's `when` gate is evaluated once at resolve time against the resolved plugin tools; session posture removes tools later without touching the prompt, so read-only roles keep text about tools they cannot call.
- **The `claude_code` engine.** `lm/engines/text_tools.py` renders schemas as text in the system prompt; `TURN_REMINDER` (line 87) spends most of its words on fence syntax and on waiting for dependent results.
- **Tool calls to MCP servers.** `ExternalTasks._call` runs `host.client.list_tools()` before every `tools/call` (`gact/external_tasks.py:262`). A direct stdio route opens a connection per call.
- **Observer.** Per-call state is already in `ContextVar`s (`gact/tool_observer.py`), so the thread-local seam the 2026-10-22 write-up flagged is gone. `Part` (`gact/parts.py:108`) has no parent link.
- **Raw lane.** `call_tool_result` uses `_call_tool_inner(..., return_raw=True)` (`tools/execution.py:624`) only for the MCP Apps bridge, returning before PostToolUse.
- **Model text for MCP results.** `mcp_executor.py::_result_to_text` gives the model FastMCP's `data`, which is the `structuredContent` whenever a server sends one, so text blocks beside it never reach the model.
- **Native tool calls.** Native tools never reach the interactive permission gate (only `shell_bash` and the connected-data tools ask, through `builtin_boundary.native_call`), and an async native body runs on the application event loop.
- **Sandbox.** `runtime/sandbox.py::wrap_confined` (line 435) composes the fence for child processes; `sandbox_conformance.py` probes what a host supports. It has no read-only mode, the floor backend enforces nothing, and no caller passes extra file descriptors to a confined child.
- **Planning state.** `write_todos` (`gact/todos.py`) stores a whole-list checklist on `session.metadata['todos']` and is recited at turn start when it changed. Plan mode (`gact/plan_mode.py`) authors a separate plan file and blocks writes; the `planning` skill (704 words) enters it. The stall monitor (`gact/replanning.py`) only runs with an execution playbook. Stop hooks (`gact/hooks/stop_loop.py`) can block a stop. Goal (`gact/goal.py`) re-drives from an independent judge. Compaction (`gact/compaction.py`) never mentions todos, and it summarizes injected working state like any user message; injections return only at the next turn start, so a compaction in the middle of a turn loses them for the rest of it. A fork copies neither the plan file nor the todos.
- **Measurement.** No per-call model latency or time to first token is recorded; `lm.call` events carry usage only. The agent-test harness under `tests/test_real_cases` depends on an uninstalled external package and records no tokens or timing.
- **Parked design.** `docs/design/agent-loop-rebuild-2026-09.md` (line 701) proposes a category index plus stable `tool_info`/`call_tool` tools for disclosure. This plan supersedes it.

## Design: the prompt foundation

Every other workstream depends on what the base agent and its subagents are told. Measured at the base (TD26), the standard agent sends about 3,800 words of system text and about 20k tokens of tool schemas before the user's message. `core.tasks` alone is about 2.8k tokens of task-protocol detail sent to every agent and every child, and it names a `finish/submit` argument the default agent does not have. Subagents inherit the parent's whole prompt: `explore`'s composed prompt is 2,488 words, 76 of them its own, and tells it to delegate, prefer workflows and edit files, none of which it can do. Nothing says to make independent calls together (only a one-off injected note does), how to explore, when to stop, to verify before finishing, that compaction exists, or when and how to delegate. Several rules are handcuffs. This workstream treats the prompts as a product: read in full, measured, and changed against the evaluation. The public agents' prompts it draws on are listed in the ledger.

**Seeing the exact prompt** (built in Phase 0, so the base is measured with the same instrument). `clio-agent plugin resolve <agent> --exact [--subagent <role>] [--provider <name>]` prints what the model receives: the system text with the workspace and skills suffix, the injections a step can carry, and the tool schemas as the provider sends them (JSON, or the `claude_code` engine's text rendering). `GET /v1/sessions/{sid}/agent` gains the same view. Prompt sizes for the root agent and each subagent are recorded per phase. The 150-token fragment budget stays a warning for third-party plugins; core and default-marketplace fragments are judged by each agent's total instead (TD24).

**Fragments follow the tools.** One `final_prompt()` recomposes the prompt from its stored fragments, evaluating each `when` gate against the agent's final callable set (after effect gating, session posture and allowlists, deferred tools included since they stay callable), not against the resolved plugin set. The builder, `GET /v1/sessions/{sid}/agent` and the dump all use it, and the string-surgery `prompt_text_without` is deleted. A role that cannot spawn, write or run workflows no longer receives the text describing them (TD25).

**The base agent.** Short sections that explain rather than constrain:
- **Working:** make independent calls together in one step and dependent ones in sequence; an extra turn costs more than a wider step.
- **Exploring:** search first, then read the ranges you need; stop gathering once you can name what to act on, with at most one further round.
- **Persisting and stopping:** keep going until the objective is met with evidence; uncertain or indirect evidence is not done; verify before finishing; the context is compacted automatically, so never wrap up early to save it.
- **Delegating** (in `delegation.parent`, which is gated on the spawn tools, not in `core`): delegate parallel independent work, high-volume reading and speculative research, and do small, exact work directly; brief a child like a capable colleague who has just walked in, with the question rather than your conclusion; do not repeat its searches yourself; check what comes back; wait for running children before finishing.

`core.tasks` shrinks to a few sentences (what a handle is, `wait_tasks` collects, results over the digest limit arrive as files, and what `submit`'s `assignment_disposition` of `yield` or `complete` means when structured outputs are declared); the rest moves to a `task-protocol` skill in the core plugin, and the stale "finish/" wording goes. The handcuffs go: `write_todos`'s "exactly ONE per step", `TURN_REMINDER`'s list of fence mistakes seen in past runs, `load_skill`'s "Call BEFORE", and the rendering fragment's negation of a removed rule. Narrow fragments (`shell.gh-releases`, `shell.prefer-gh`, `pdf.usage`) gain `when` gates. The skills listing keeps a name and a one-line description per skill. The largest tool descriptions (`create_artifact`, `shell_bash`, `connected_data_connect`, `run_workflow`, `raise_alert_card`) keep their usage rules and lose repetition and long examples, which move to skills.

**The engine reminder.** `TOOL_USE_NOTE` is deleted. `TURN_REMINDER`, sent with each `claude_code` request, keeps only the fence syntax the engine needs and adds the batching nudge Anthropic recommends after each round of tool results: "First privately list what you need next; then request every item that doesn't depend on another's result in this one response."

**Subagent prompts.** Each role has its own prompt of at most about 300 words and receives only the fragments its tools need:
- `explore`: a fast, read-only searcher. Sweep wide with glob and files-mode search in parallel, read narrow ranges, follow references, and match depth to the thoroughness the caller states in the assignment (`quick`, `medium` or `thorough`). Return conclusions with absolute paths and line numbers, not file contents. It cannot spawn.
- `planner`: understand, explore, then design; it keeps its contract of returning `run_workflow` arguments through `workflow_state`, and names the files or datasets the work turns on.
- `review`: report discrete, actionable issues the change introduced, each with its location, impact and confidence, and an overall verdict.
- `delegation.child`: the report is the only thing the parent reads, so it carries the answer and its evidence.

**Compaction** is changed once, in the session-plan workstream (Design: the session plan).

## Design: exploration primitives

`run_code` scripts call these same tools, so their shape matters twice.

**`fs_read_file`.** New signature `read_file(path, offset=1, limit=2000, access_reason="")`, lines 1-based. It returns a TEXT content block: a header line `path  lines a-b of N  (size)`, then the lines prefixed with their numbers. It sizes itself to the model result bound (`limits.model_tool_result_chars`): it returns the whole lines that fit, and when it stops early the header ends `continue with offset=b+1`, so a default read never spills into a file that only `read_file` could page; `limit` is an upper bound. Very long lines are cut with a marker. Binary files return a typed error naming the format-specific reader if one exists. The structured result (path, range, total lines, truncated) goes in `structuredContent` for scripts. The old whole-file dict shape is deleted.

**Text first for the model.** For every MCP result, the model gets the text content blocks when there are any, and the JSON of `structuredContent` only when there is no text; `structuredContent` stays for the UI and for `run_code` scripts (TD28). This matches Gemini CLI and opencode, whose read tool has the same shape; Claude Code and Codex drop the text because the MCP specification expects it to repeat the JSON, so servers that follow the specification see no change.

**Spill files.** The `result_spilled` note and the subagent `result_file` both name the exact `fs_read_file` call that continues reading, since the spill folder is inside the readable roots.

**`fs_search_text`.** Backed by ripgrep, installed like the GitHub CLI (`runtime/github_cli.py`: a pinned version with a sha256 per platform, through the existing package preparation, on the tool PATH); a missing binary is a typed error at startup and in doctor, not a Python fallback. Arguments: `query`, `path`, `regex=False`, `glob`, `mode="files"`, `context_lines=0`, `case_sensitive`, `limit`. `files` returns paths and match counts, `content` returns numbered lines with context, `count` returns totals. The 1,000-file and 3 s caps go; the result cap and the explicit truncation report stay.

**`fs_glob`.** `glob(pattern, path, limit=200)` returning paths sorted by modification time, newest first, with an explicit truncation flag. `list_directory` stays one level. Every place that names fs tools learns the new ones: folder-access requests, tool annotations, the catalog, and the Claude Code plugin and hook importers (`Glob` maps to `fs_glob`).

**Native tool bounding.** Native tool results pass through `bounded_model_tool_result` like MCP results do, with the same spill. `run_code` relies on this.

**Fragment `workspace.explore`** (about 60 words): locate with glob or files-mode search, read the ranges you need, cite paths and lines, and make independent reads in one step. It names the tools this workstream adds; the general working and exploring guidance is in `core` (the prompt foundation).

**Overheads.** `ExternalTasks._call` caches the tool list per connection era (the executor's `tools_revision`) instead of listing before each call. The direct stdio route keeps its connection for the session if Phase 0 shows per-call spawning costs more than baseline noise.

## Design: the fast explorer

**Model.** `Prefers` gains `role`, resolved by the fleet's model choice, and the fleet gains an `explore` role (beside the memory roles) picked once in Fleet settings. `explore` declares `Prefers(role="explore")`; when the role is unset the child inherits the caller's model and `model_choice` records why. A literal model pin would be rejected by the marketplace's model-pin check, which accepts a role.

**Tools and prompt.** The role's prompt and its tool-scoped fragments come from the prompt foundation; effect gating already refuses writes, and the spawn tools are withheld so it cannot spawn.

**Blocking batch.** `spawn_agents_parallel` spawns its children concurrently (it spawns them one after another today) and gains `wait: bool = False`. With `wait=True` it returns each child's report in the same observation, after the last child finishes or the call is cancelled. Each report is cut to an equal share of the result bound with its own `result_file`, so a batch of long reports does not spill as a whole. It is a mechanism, so it does not route anything.

**Parent prompt.** `delegation.parent` gains one sentence: a broad survey of a codebase or dataset splits into several `explore` children in one `spawn_agents_parallel(..., wait=True)` call.

## Design: progressive tool disclosure

The shape follows what Claude Code ships and what the Anthropic, OpenAI and MCP client guidance converge on: the model always knows every server and tool that exists, and only the schemas wait until needed. A model that cannot see a tool concludes it does not have it (the failure #1911 fixed for slow servers, and Codex issues #21503 and #56973 for search misses), so deferral must never make a server invisible.

**What the prompt carries.** Each tool is either listed (full schema in the tool list, as today) or deferred. For each deferred server the prompt carries one entry: the server's name, its description, and the names of its deferred tools, without docstrings or schemas. The description is the server's MCP `instructions` when it sends them (captured into the listing cache with the tools), otherwise the `description` the plugin declares for the server. `plugin check` warns when a deferrable server has neither. The entry lives in the composed prompt, so it is part of the cached prefix and is built from the real listing that #1911 guarantees before the first request.

**What is deferred.** Deferral is declared in the plugin's `plugin.json` extension (`"ai.iowarp.clio": {"servers": {"<name>": {"defer": true, "description": "..."}}}`, since `mcp.json` accepts only its standard fields) and per native or Python tool (`native_tool(name, defer=True)`, `tool(defer=True)`). When a plugin does not say, a server or tool group is deferred when its listed schemas exceed the smaller of `tools.defer_share` (default 5%) of the model's context window and `tools.defer_tokens` (default 4,000); small groups stay listed in full. The standard agent's weight is in CLIO's own plugin tools, so each default-marketplace plugin gets an explicit `defer` decision from Phase 0's measured schema tokens and call frequency, recorded in the ledger. A native or Python tool whose plugin says nothing is deferred while `tools.defer_builtins` is on (the default since `66d322a7`); a plugin keeps one listed with `defer=False`. Core loop tools (`tools.never_defer`: fs, shell, `ask_user`, `load_skill`, `submit`, the spawn tools and `wait_tasks`, `run_code`, `search_tools`, `write_todos`, the session plan, `memory_search` and `memory_read`) are never deferred. Task-control tools beyond `wait_tasks` are deferred by the core plugin's declaration.

**`search_tools`.** One native tool, `search_tools(query, limit)`, over the agent's deferred catalog (`gact/tool_catalog.py`, the one catalog). It takes three query forms: `select:a,b` loads exact names; plain keywords rank by BM25 over name, description, argument names and server; `+term rest` requires `term` in the name and ranks by the rest. `limit` defaults to `tools.search_limit` (5) and is at most `tools.search_max` (20). Names are tokenized on `_` and `__` as well as whole, and an exact name anywhere in a query always returns that tool first, ahead of the ranked results. Deferred tools stay in the agent's tools under `_clio_unlisted`, so they are already callable; `search_tools` returns the matching schemas in its observation, the tool rules and the deferred entry say that a tool loaded this way may be called, and the prefix is untouched. A loaded tool can be called from the next step. Loaded names are kept in `metadata["loaded_tools"]` and join the tool list when an applied plugin change next rebuilds the prompt; a compaction keeps the cached tool list and does not list them (TD40, `a7d76183`). The same path serves every provider.

**Reachability.** If an agent's configuration cannot offer `search_tools` (a tool allowlist without it), its deferred tools are listed in full instead, and the trace records `tools_deferral_unavailable`. Inside `run_code`, deferred tools have stubs like any other tool, and `tools.search` reads the same catalog, so a script never needs `search_tools` first.

**Tool list changes.** A `tools/list_changed` from a deferred server updates the catalog and the kernel stubs, never the listed tools. A new tool name reaches the model through the plugin-change note, so the prefix stays intact. A change from a listed server behaves as today.

**The parked proposal.** The `tool_info`/`call_tool` paragraph in `agent-loop-rebuild-2026-09.md` is deleted with a pointer to this plan.

## Design: `run_code`

**The tool.** A native tool in a new owner package `gact/code_mode/` (`tool.py`, `kernels.py`, `dispatch.py`, `stubs.py`, `grants.py`, `presentation.py`, `kernel_main.py`; the protocol lives in `kernels.py` and `kernel_main.py`, with no separate bridge module), each under the 800-line cap and built with `tool_instrumentation.native_tool`. Schema: `code: str`, `background: bool = False`, `label: str = ""` (CT1: background is a mode of the one tool, specified in `taskable-run-code-plan.md`), fixed for the life of the process. Its description, rendered once at agent construction, carries the calling conventions and a one-line-per-namespace index of the agent's tools, deferred ones included. It is annotated non-read-only.

**The kernel.** One persistent CPython process per `(session, react scope)`, spawned with the execution runtime's Python (`CLIO_EXECUTION_PYTHON`) as `python -I kernel_main.py` through `wrap_confined`, so it runs inside the same fence as the shell, with the shell's write roots and the shell's environment scrub (no CLIO tokens or secrets). State (variables, imports) persists across calls in a scope and is dropped when the scope ends, when the session closes, or after `code.idle_minutes` (default 30) idle. A fork gets a fresh kernel (a fork is a new session). The kernel is torn down as a participant of the react scope, with an idle reaper and a session-close backstop. `kernel_main.py` is stdlib only; the agent's Python environment supplies numpy, h5py and the rest. No wall time bounds a script (CT3 removed `code.call_timeout_s`): it ends when it finishes or when the agent or the person cancels it, and cancellation stops the kernel through the task layer.

**The bridge.** Newline-delimited JSON-RPC over the kernel's stdin and stdout. Passing an extra descriptor through every sandbox backend is unverified, so at start the kernel duplicates its original stdout for the protocol and points each script's file descriptors 1 and 2 at a temporary file (TD46: no pipe, so a large print cannot block the protocol), which keeps the script's prints, and those of its subprocesses, out of the protocol. Messages: `bind`, `bound`, `ready`, `exec`, `call`, `result`, `done`; cancelling a script stops its kernel.

**Stubs.** One async function per tool, generated from the agent's `dspy.Tool` list and its deferred catalog and grouped by namespace (`tools.fs.read_file`, `tools.hdf5.list_datasets`). Parameters are typed from `inputSchema`, the description is the docstring, and the return type comes from `outputSchema` when the server declares one, otherwise `Any` with the result's `structuredContent` or text. `tools.search(query)` and `help(tools.x)` read the same catalog as `search_tools`. The kernel namespace is built from one binding registry whose only entry in this plan is `tools`; RLM and the browser add theirs in their own plans.

**Dispatch.** A stub call goes over the bridge to `dispatch.py`, which runs it through the same instrumented path as a direct call: on a worker thread, in a copy of the `run_code` call's context, through the agent's instrumented tool (what `ClioReAct._run_tool` does). It never runs on the application event loop, where the MCP path would wait on itself. The structured value returns to the script without passing PostToolUse presentation meant for the model: it is read from the observer's completed notification (`tool_observation.RESULT_SINK`), and MCP Apps keep `call_tool_result` and its `return_raw` lane (TD45; the plan's single structured-value lane was not built). Concurrency: stubs are awaitable, `asyncio.gather` works, and a script's calls run on a pool of `tools.call_workers` threads (default 32), as a step's direct calls do. CLIO does not bound or order the calls to one server: the per-server cap (`tools.per_server_concurrency`, a plan default of 8 never measured) held only within one script or one step, never across the agents sharing the server, and was removed; a session is told instead when another caller changed the server since its last call (`tools/server_changes.py`). No count bounds a script's calls (CT3 removed `code.max_nested_calls`), and the circuit breaker no longer refuses a call: after a run of failures the agent gets a switchable fact (`46631af9`).

**What the model sees.** Only the script's stdout, stderr and final expression, bounded like every result by the result room (`tools.result_share` of the context window, capped by the room left; `c4b018d7`), the rest saved to a file. Nested results stay in the kernel. The observation is text.

**Observability.** `Part` gains `parent_call_id`; `run_code` binds its call id in a `ContextVar`, dispatch copies the context into each nested call, and the observer emits it in `tool.call.started` and the v3 projection (`gact/protocol/v3/event.py`). gact-tui nests child rows under the `run_code` row, each with tool, redacted args, duration, status, result size and a spilled flag. ARC records only the `run_code` call and its bounded observation.

**Permissions.** Running a script is itself a tool call, gated like `shell_bash`: `run_code` is one non-read call, so it is approved before it runs, with the code shown, in every mode except `bypass`. Native tools do not reach the interactive gate on their own, so `run_code` calls it itself, as `shell_bash` does. That approval covers what the code does directly (`open()`, `h5py.File()`, subprocesses) inside the `wrap_confined` fence, as a shell approval covers its command. Every nested tool call still goes through the permission gate with its own annotations: explicit deny policies deny it (raised inside the script), plan-mode restrictions apply, and it is audited and shown under the `run_code` row. Nested reads never ask. Whether a nested non-read call asks again depends on the approval mode:

| Approval mode | The script | Nested non-read calls |
| --- | --- | --- |
| `bypass` | Runs | Run |
| `auto-edits`, `ai-review`, `spotter-ai`, `spotter-watcher` | Approved once | Covered by the script's approval |
| `ask` | Approved once | Each asks |

The script's approval is a grant scoped to that `run_code` call; at the prompt boundary the gate allows a nested call when the mode covers it and the grant exists, and otherwise asks as usual. In `ask` mode, a nested call that asks pauses the script until the answer, with no expiry (no timeout bounds a script, CT3, or a question, CT13). Only one question per script is open at a time (other calls that need an answer wait behind it), the question shows the script it came from, and it offers "Allow for the rest of this script", which turns the grant on for the rest of that call. Approval resumes the call; denial raises in the script. Stop cancels the open question and the kernel call. The approval actions are defined in one place before `allow_script` is added. In plan mode the write stubs stay and each nested write meets the plan ACL like a direct call (T9). The sandbox has no read-only mode, so in plan mode the kernel may write only the session's scratch folder and temp, and only where the active backend enforces the write fence; elsewhere `run_code` stays in the tool list and refuses at call time with `code_plan_mode_unconfined` (TD47).

**Teaching.** Fragment `code.run` (about 120 words) with one worked example: gather a batch of reads or queries, filter in Python, print a short summary. It says when not to use it: a single call or a short dependent sequence is cheaper as direct calls.

## Design: tool I/O and default permissions

Two settings on every tool, each declared by the tool's plugin with a good default and each overridable by the person per tool. Both follow Anthropic's programmatic tool calling (`allowed_callers`): a tool can be called directly, only from code, or both, and the guidance is to pick one where possible. Neither setting is a security boundary on its own: every call, nested ones included, still passes the permission gate.

**I/O (`callers`).** `direct`, `code` or `both`; default `both`.

- `direct`: the model calls it, scripts cannot. For tools that talk to the person or hold the agent's own state: `ask_user` and elicitation, `submit`, `write_todos`, `plan_enter`/`plan_update`/`plan_exit`, the spawn, wait and task tools, the goal and loop tools, `search_tools`, `run_code` itself, and the memory writes (`create_memory`, `update_memory`, `forget_memory`). These declarations replace the hard-coded `NOT_IN_SCRIPTS` list in `gact/code_mode/stubs.py`.
- `code`: only scripts call it. Its schema is not in the prompt and it has no deferred entry; it exists as a kernel stub and a line in the `run_code` index. For bulk-data tools whose results are large and meant to be filtered (HDF5 reads across many files, a connected source's object listings). When the agent has no `run_code` (plan mode without enforced confinement, a role without it), a `code` tool falls back to `direct` with the typed reason `tool_callers_code_unavailable`.
- `both`: everything else (file reads, search, web fetch).

Declared with `native_tool(..., callers=)` and `tool(..., callers=)` for a plugin's own tools, and for MCP tools in `plugin.json` `extensions."ai.iowarp.clio".servers.<name>.callers` (the server's default) with `servers.<name>.tools.<tool>.callers` for one tool, beside `defer` and `description`. The declaration is the default only: the effective value resolves through `clio_agent.conf` as `tools.callers` (a mapping from tool name to caller, in `config.yaml` or `CLIO_TOOLS_CALLERS` as JSON), so a person or a deployment changes any tool, core's own included, without code. Core ships no fixed list. The tool listing and the `run_code` index say which tools are code-only; a script calling a `direct` tool gets the typed refusal it gets today.

**Default permission.** `allow`, `ask` or `deny`, declared the same way (`permission=`, `servers.<name>.permission`, `servers.<name>.tools.<tool>.permission`). Undeclared, it follows the tool's annotations: read-only tools `allow`, destructive tools `ask`, others the approval mode's usual behaviour; this is what the gate already does with annotations, so it is shown as the default and adds no rule of its own. A declared default sits below the person's rules and above the approval mode, so a plugin can keep `send_email` on `ask` even in `auto-edits`. `bypass` still skips a default's questions but not a `deny`; a person's own `ask` rule asks even in `bypass`, as before. Plan-mode restrictions apply as today.

`tools.permissions` in `clio_agent.conf` (tool name to `allow`, `ask` or `deny`; `CLIO_TOOLS_PERMISSIONS` as JSON) is the deployment's default layer: it replaces the plugin's declaration and is the only role of that key. The person's choices are not stored there.

**The gate's order, in one place** (`gact/runtime/tool_permission_layers.py`): a deny from any layer wins; then the person's rules (policies); then the plugin or deployment default; then the approval mode and a `run_code` script's grant. Reads follow the same order, so a person's deny or ask rule on a read-only tool holds. A default `ask` is not covered by a script's approval: each nested call asks, as an explicit `ask` rule does. CLIO's built-in and plugins' Python tools do not reach the gate in their call path; for them the same layers run at the call (`native_gate`), so a rule or a default applies to them too, and without one they run as before.

**Blocked means hidden.** A tool whose default permission is `deny`, or that a person's rule names exactly and denies, is left out of the agent's tools: the tool list, the deferred catalog and the `run_code` stubs, with the typed reason `tool_permission_deny`; a call to it by name is refused with that reason, and the gate denies it as a backstop. A wildcard deny rule keeps denying at the gate, call by call.

**Settings page.** The person's per-tool permission is the existing policy rules (`gact/runtime/permission_policies.py`, `/v1/policies`): the page reads and writes them, validated by `_validate_permission_policies`, so the rules saved by answering "allow for this session/workspace" are listed per tool with their scope (one conversation, one workspace, everywhere) and can be changed or removed. In gact-tui, a plugin's Tools tab lists its tools grouped into read-only and write tools by their flags (MCP `readOnlyHint`/`destructiveHint`, CLIO's built-in annotations, a built-in's declared `read_only`), shows each tool's flags, its plugin default and where it comes from, and what happens in the chosen approval mode for a direct call and for a call from a script (covered in auto-edits, ai-review and the SPOTTER postures; asked call by call in `ask`), so the person sees the effective outcome before overriding it. Each group has a count and controls that set the whole group. The I/O choice has no policy concept, so the page writes it to `tools.callers` in the user `config.yaml` through `user_config_document`, as the fleet settings do. No new store. Routes: `GET`/`PUT /v1/settings/tools`, `POST /v1/settings/tools/rules/remove`.

## Design: per-session scratch space

Agents need scratch space (an extracted older commit, a benchmark copy, intermediate files). Today every scratch place is shared: the platform temp dir by every session on the machine, `<workspace>/.tmp` (the shell's `TMPDIR`) by every session of a workspace, and an allowed root by everything; the agent is never told where its scratch is, and in the evaluation one run's extracted repository was found and reviewed by a later run.

Each session gets its own folder, `<scratch root>/<machine name>/<session id>`:

- `paths.scratch_root` (`CLIO_SCRATCH_ROOT`), default `<user state dir>/scratch`; the machine name keeps sessions on different hosts apart when the root is on a shared file system (NFS on HPC), from `socket.gethostname()` unless `paths.machine_name` (`CLIO_MACHINE_NAME`) sets it.
- A child session gets its own folder; nothing is shared by default.
- It is created when the session first needs it, is in the session's write roots, and is the shell's and the `run_code` kernel's `TMPDIR`. The platform temp dir leaves the write roots unless `paths.allow_system_temp` is on.
- The runtime context (`gact/agents/composition.py`, built per session next to the workspace root) tells the agent both facts: "Machine: <name>" and "Scratch folder for this session: <path>. Use it for temporary files (extracted copies, intermediate results); it is yours alone and is removed after the session." Knowing the machine matters on HPC, where paths, schedulers and local disks depend on the node. Both lines are per session, as the workspace line already is, so the shared prompt prefix is unchanged.
- It is removed when the session is deleted, and kept `paths.scratch_retention_days` (default 7) after the session's last activity otherwise, by the existing reaper pattern; removal is recorded with a typed reason.

## Design: configurable values

Tunables and policy lists resolve through `clio_agent.conf` with a documented key (`scripts/config_key_notes.py`, the generated environment reference), not module constants. Protocol vocabularies (permission answer names, plan statuses, working-state source names) stay in code because changing them changes the protocol.

| Kind | Values now in code | Key |
| --- | --- | --- |
| Concurrency | `tool_concurrency.WORKERS` (32) | `tools.call_workers` |
| `run_code` | script size (`_CODE_CHARS`), kernel start timeout, poll interval, index line length (a stub's `help()` shows the whole description, `5955bf61`). The kernel returns a script's whole output: the model sees it bounded by the result room and clio-core records it whole | `code.max_script_chars`, `code.start_timeout_s`, `code.poll_s`, `code.index_line_chars` |
| Policy lists | `NOT_IN_SCRIPTS`; never-deferred tools and prefixes and built-in servers; tools whose results are never bounded (`FULL_RESULT_TOOLS`); postures that cover a script's nested calls (`COVERING_POSTURES`) | `tools.callers`; `tools.never_defer`; `tools.full_result`; `code.covering_postures` |
| Disclosure | `search_tools` default and maximum results, names listed on a miss | `tools.search_limit`, `tools.search_max`, `tools.search_miss_names` |
| File tools | read window lines, line length, whole-file count size, ripgrep size cap, search timeout and line length | `fs.read_lines`, `fs.read_line_chars`, `fs.count_bytes`, `fs.search_max_bytes`, `fs.search_timeout_s`, `fs.search_line_chars` |
| Results | server-instructions summary length, HDF5 summary limits, sent-prompt sessions kept (the spill excerpt minimum, `tools.spill_min_chars`, was removed in `46631af9`) | `tools.instructions_chars`, `hdf5.summary_attributes`, `hdf5.summary_text_chars`, `lm.sent_prompt_sessions` |

Each key keeps today's value as its default, so moving it changes no behaviour; the tests that pin the values read them through `conf`.

## Design: the session plan

The session holds two kinds of working state with different jobs, as Claude Code, Codex, Gemini CLI and Manus also separate them (sources in the ledger):

| | The plan | Todos |
| --- | --- | --- |
| Holds | Intent and understanding: the objective, the approach, lines of inquiry with how each ended, and what has been learned | The next few concrete steps, one in progress |
| Changes when | Understanding or direction changes | Every few steps |
| Tools | `plan_enter`, `plan_update`, `plan_exit` | `write_todos` |
| Survives compaction | Re-injected from the plan file | Re-injected from `session.metadata['todos']` |
| On the rail | Plan section | Todos section |

Long-term memory is neither: it holds what a future session needs (`long-term-memory-plan.md`) and never progress. The science log stays the user-facing record of a study.

**The plan is a CLIO-held document.** It is the Markdown file plan mode already writes under CLIO's state folder (`Agent state/workspaces/<hash>/plans/`), its path recorded on `session.metadata['plan_file']`, as today (no new store). Its status is recorded beside the path: `draft` while in plan mode, `approved` after `plan_exit` is approved, then `done` or `abandoned` when the agent says so. A fork copies the plan file to its own path (two sessions never write one file) and copies the todos. The root session owns its plan, and subagents and workflows work on it: a thread can name the child handles or the workflow run working on it, children report back as ordinary observations, and the parent records what they establish. A `planner` child proposes; the parent decides what enters the plan. A workflow's steps stay in its own run view, which the plan links. No child writes its parent's plan. A child gets the plan tools only when its agent definition includes them, for a long-running role such as a deep-research subagent; it then keeps its own plan in its own session, which survives its compactions and shows under its task on the rail. The default roles (`explore`, `review`, `planner`) do not, and since fragments follow tools, they are never told about plans. Todos stay per session, so any child can keep its own step list.

**Tools.**
- `plan_enter(reason)` enters plan mode. It replaces the `planning` skill's entry effect; the guidance the skill carried moves into the plan-mode reminder, which already exists. Plan mode keeps its read-only lock and its approval gate.
- `plan_update(content=None, old=None, new=None, status=None)` writes the whole plan or replaces one exact passage, and can set the status to `done` or `abandoned`. It works in plan mode and outside it, so the agent replans at any step without a mode switch. It replaces the plan-mode ACL carve-out that let `fs_write_file` and `fs_edit_file` reach the plans folder.
- `plan_exit(summary, ...)` asks for approval, as today. After approval, execution starts by writing todos from the plan.

**What the plan contains.** A structure hint, not a schema, merging today's epistemic ledger with the long-horizon design: **Objective** (the question, what an answer must contain, what counts as done); **Approach**; **Threads**, each open, active, closed or dropped, with a one-line reason when closed or dropped (the decision log), and the child handles working on it; **Findings**, each a claim with its references (`call:` refs, paths and lines, handles), a correction marking the old finding superseded rather than deleting it. When a plan already exists, the agent first judges whether it still applies (the existing re-entry note).

**Re-injection.** While a plan is `draft`, `approved` or `active`, CLIO offers it as an injection at every turn start and right after any compaction, including one in the middle of a turn (the loop re-injects when compaction reports that it ran); the recorder adds it only when it is absent from the working set or changed, and a plan whose text is what the agent's own last `plan_update` wrote is not offered again while that call is in context, so in practice it appears after a compaction, when a session is reopened, and after a human edit. It carries one line: if this plan is relevant to the current work and not finished, continue on it, and update it with `plan_update` when your understanding or direction changes. The model judges relevance; CLIO only says the plan exists and shows it (rule 4). A human edit from the rail is injected the same way, marked as the person's. The plan is not recited every step, since the agent's own `plan_update` calls are already in its context. After 25 steps that call tools without a `plan_update` or `write_todos`, counted across the session's turns (the `steps` setting of the reminder `plan_stale`), a one-line note says the plan exists. The stall monitor is not extended: it scores each turn at its end, for sessions with an execution playbook, counting a turn with no progress or with a call identical to one in the previous turn, a behavioural heuristic this plan does not grow.

**Todos.** `write_todos` stays as the near-term step list: whole-list replace, imperative items, at most one in progress. Its description loses the handcuffs (Design: the prompt foundation). It is recited at turn start when it changed, as today, and re-injected after compaction.

**Compaction.** The compaction prompt asks for a handoff to whoever resumes (narrative, data and file state, constraints, open questions) and is told that the plan and the todos are re-injected verbatim, so it does not restate them. Their injections are excluded from what compaction summarizes, and are re-injected right after it.

**Goal and stopping.** The goal judge reads the plan and the todos beside the transcript tail; goal and stop hooks remain the backstop. The runtime does not comment on open threads or todos when the agent stops (TD12); whether agents stop with open threads is measured, and that evidence decides whether to revisit.

**Fragment `core.plan`** (about 80 words): for long or open-ended work, enter plan mode or write the plan first; keep the objective and threads current; rewrite the plan when a finding changes direction; make checking your claims the last thread; stop when every thread is closed or dropped with a reason; use todos for the next concrete steps.

**UI.** The Work rail gets a Plan section that renders the plan with its status in words and updates when `plan_update` runs. The person can edit it there; the edit is saved to the plan file and reaches the agent as steering attributed to them. The Todos section stays.

## Design: presentation

What the person sees is part of each workstream, not a later pass. The work extends the shared producer contract and the GACT readers (`docs/tool-result-presentation.md`); no tool gets its own viewer. The UI rules in gact-tui apply: status is never only a colour, dot or icon; JSON and producer identifiers are technical detail; updates stream at display-frame cadence and honour reduced motion. `web/src/components/clio/tool-invocation.tsx` is at 526 of its 800 lines, so new pieces go in their own modules.

| Phase | Producer and contract | Web |
| --- | --- | --- |
| 2 | Rewrite the `read_file` presenter for ranges (the new result has no `content` key, so today's presenter would fall back to generic output); `start_line` on code blocks; a line on file links; search presenters for `files`, `content` and `count`; a `glob` presenter; spilled results and `result_file` link the file and show the continuation call | `CodeBlock` numbers from `start_line`; `presentation-link.tsx` passes the line to `onOpenFileReference`; mode, pattern and glob in row metadata |
| 3 | The blocking spawn emits wait-style report blocks, one per child | One report-tabs component shared by `wait_tasks` and the blocking spawn: tabs named by child, status in text, the `model_choice` model shown; an interrupted batch is not a failed child |
| 4 | `deferred` and the server description in the resolution schema; a `search_tools` presenter (query and count; matched tools with server and description, exact names first; schemas in technical details) | The agent composition view splits each server's tools into listed and deferred and shows `tools_deferral_unavailable` as text; the plugin-change chip names newly reachable tools |
| 5 | `parent_call_id` on `Part`, the event projection and `part_to_v3_block`; the `run_code` presenter (script as a Python block, live output, final value, "14 calls, 1 failed"); permission payloads carry the script; an `allow_script` action | `parent_call_id` in `packages/core` with a children-by-parent selector; the turn model attaches children to their parent; a nested-rows module under the `run_code` row with a "Show all" control; evidence and call counts group nested calls; the permission prompt shows the script and offers "For the rest of this script" (today an unknown action renders as a disabled button, so producer and UI ship together); "Script paused, waiting for you" on the row (not built, dropped in CT39: the open question names the script and is where the person answers it) |
| 6 | The work state carries the plan text, path and status; a work event on each `plan_update`, `plan_exit` approval and `write_todos`; presenters for `plan_enter`, `plan_update` (the changed passage) and `plan_exit` | A Plan section in the Work rail above the Todos section, rendering the plan's Markdown with its status in words and links for its references, updated on the work event instead of the current 5-second poll; an Edit action that saves the plan and sends the change as steering attributed to the person |

Every item ships with producer tests, frontend fixtures with large, empty, partial, failed and interrupted results, and a `scripts/cloud/checks/` step file for `ui_check.mjs`, run at 1440 by 900 and 390 by 844 with every screenshot read. The link in `docs/tool-result-presentation.md` to a gact-tui section that does not exist is pointed at the guide's own "Adding or changing a tool" section.

## Defaults for the open questions

Take these and record each in the ledger.

| Question | Default |
| --- | --- |
| Read window | `offset=1`, at most `limit=2000` lines, cut to the model result bound with a continuation offset |
| Search default mode | `files` |
| Explorer model | Fleet role `explore`, caller's model when unset |
| What a deferred server shows | Server name, MCP `instructions` or the plugin's description, and tool names |
| When a server is deferred | The plugin's `defer`; otherwise schemas over the smaller of 5% of the context window and 4,000 tokens |
| Model input for MCP results | Text content first; the JSON of `structuredContent` only when there is no text |
| First request and deferred servers | #1911's listing applies to every declared server, deferred ones included |
| Kernel scope | One per `(session, react scope)`; forks get a fresh one |
| Kernel idle reap | 30 minutes |
| Permissions for a script | `run_code` is approved once like `shell_bash`; nested non-read calls are covered by that approval in every mode except `ask`, where each asks one at a time and may be allowed for the rest of the script |
| Nested-call budget | 500 per `run_code` call, 8 concurrent per server |
| Vendor-hosted PTC | Not used |
| Plan storage | The plan-mode Markdown file under CLIO's state folder, path and status on `session.metadata`; todos stay on `session.metadata['todos']` |
| Plan per agent or per tree | The root session's plan, worked on by subagents and workflows, which report while the parent records; a child keeps its own plan only when its agent definition includes the plan tools (long-running roles); the default roles do not |
| Runtime note on open threads at stop | Off; decided again from qualification evidence |
| Plan mode | Entered with `plan_enter`, keeps its read-only lock and approval gate; `plan_update` works in and out of plan mode |

## Evaluation

The campaign's goal is long, fast execution: cheap, wide steps, and an agent that keeps going coherently over hundreds of them. The evaluation measures those two things, run length and performance, against the base and after every phase. Correctness is recorded where it can be graded mechanically, but it is not an acceptance gate in this plan; prompts are tuned for correctness later. The qualification scenarios (Phase 7) are separate: they show that each mechanism works, and many of them name tools, so they are not evidence of the agent's choices.

**Tasks.** Every task is a plain request with no tools or steps named, run on a frozen fixture, never on the live checkout, which this plan changes. Fixtures are generated by seeded scripts in `scripts/eval/tool_calling/fixtures/` with a sha256 manifest; source trees for P1 to P4 come from `git archive` of the base. P5 to P7 use data that is reachable only through tool calls, since that is where `run_code` pays off; the HDF5 NaN count the draft used is answered by one shell call at the base.

| ID | Suite | Task |
| --- | --- | --- |
| P1 | Performance | Locate a function and every caller in a frozen copy of a source tree |
| P2 | Performance | Find a fact that sits deep in a 5,000-line file |
| P3 | Performance | "Review this package and list the five riskiest issues with file and line" on a frozen package with seeded bugs |
| P4 | Performance | "Survey this repository's three subsystems" on the frozen tree |
| P5 | Performance | "Which records have a negative reading, and how many?" against a synthetic `records` MCP server (paginated `list_records`, per-record `get_record`) holding 20 records |
| P6 | Performance | P5 with 200 records |
| P7 | Performance | P5 with 2,000 records |
| P8 | Performance | A request that needs one tool of a synthetic MCP server with about 90 tools, beside distractor servers |
| P9 | Performance | A second P8 request whose wording shares no words with the tool's name |
| P10 | Performance | A control request that needs no deferred tool |
| H1 | Long-horizon | Diagnose a seeded regression in a fixture repository, with no goal set |
| H2 | Long-horizon | "Why is this I/O path slower than it was?" on a fixture with a seeded slowdown, with no goal set |
| H3 | Long-horizon | H1 with the compaction threshold lowered so the run compacts at least once |

**Performance metrics, per run and per step:** model steps; calls per step; prompt tokens per step, uncached and cached (`turn_lm_ledger`); output tokens; wall time; TTFT and decode time; batch wall time against the slowest call; step overhead outside model and tools; `prefix_mismatch` and `first_call` resets; and the share of the subscription's 5-hour and 7-day windows the run used (the `claude_code` `rate_limit_event`). For P8 to P10 also: `search_tools` calls, and how often the agent concludes it lacks a tool it has.

**Prompt size:** system text, injections and tool schemas for the root agent and each subagent, from the exact dump; it needs no live run and is recorded per phase.

**Long-horizon metrics:** steps and wall time until the agent stops on its own; per-step latency and prompt tokens against step number (a long run should stay flat); compactions, and whether the plan and todos were re-injected verbatim after each and findings recorded before it were cited after it; `plan_update` and `write_todos` calls over the run; threads and todos open at the stop and how each thread ended (closed or dropped with a reason, or left open), read from the plan's Threads section when it follows the structure; and how often goal or stop hooks re-drove the agent.

**Completion guard and correctness.** A run counts only if it ended with a final answer, not an error, a cancellation or an empty reply, so that "faster" never means "gave up". Correctness is recorded where an answer key grades it mechanically (P1, P2, P3 by seeded issue, P5 to P8, H1 and H2 by root cause) and reported beside the numbers, without a pass threshold. No LLM judge is used.

**Protocol.**
- Each task runs three times per configuration on the `claude_code` engine: the main agent on `claude-sonnet-5-5` and the fleet `explore` role on `claude-haiku-5-5` (TD22). The runner is `scripts/eval/tool_calling/`, a standalone REST runner (the agent-test harness is not installed and records no tokens or timing). It reads `lm.call` events (usage, plus the duration and time to first token Phase 0 adds), the session's semantic events, the stream audit for prefix resets (`CLIO_STREAM_AUDIT_LOG`), and `/v1/fleet` before and after each run for the usage windows. The Claude Code reference runs `claude -p --output-format stream-json` on the same fixtures and model.
- Configurations: the base; Claude Code itself on the same model for P1 to P4 (the speed doc's reference); after Phase 1 (all, since the prompt changes every request); after Phase 2 (P1 to P4); after Phase 3 (P1 to P4); after Phase 4 (all, since disclosure changes every request); after Phase 5 (P5 to P7 and H1); after Phase 6 (all). Then ablations, one feature off at a time on the tasks it touches: deferral, `run_code`, the fast explorer, and on H1 to H3 the working state three ways (no plan or todo tools, todos only, plan and todos), since newer models may track multi-step work without them. Phases 1 and 2 replace the old prompt and tools, which cannot be switched back on; they are judged against the base.
- The pass for timing runs one task at a time; other runs may go three at a time, since concurrency changes wall time but not steps or tokens.
- Each task's share of the usage windows is measured on its first runs. Evaluation stops when the 7-day window reaches 93% and resumes after it resets; the ledger records every wait. Implementation does not wait for evaluation: the base is measured from a checkout of the base commit, so phases may be built before their configurations run.

**Targets.** After the base is measured and before Phase 1 starts, the ledger records a target per workstream on the tasks it touches, for example the root agent's and the `explore` child's prompt size after Phase 1, steps and prompt tokens per step on P1 to P4 against the base and against Claude Code, P5 to P7 cost growing much more slowly than file count after Phase 5, prompt tokens per step on P8 to P10 after Phase 4 with no rise in "lacks a tool" conclusions, and on H1 to H3 a flat per-step cost, no re-drives and coherent plans across compaction. Run length on Claude is recorded, not targeted: strong models already run long, and the length gains are measured on open models in the local phase.

## Phase 0: baseline and decisions

Production changes in this phase are observability only.

1. Apply this plan's corrections to the ledger (TD28 onward).
2. Build the exact prompt dump (Design: the prompt foundation) and add `started_at`, `duration_ms` and `ttft_ms` to `lm.call` events.
3. Build the fixtures with their answer keys, the synthetic MCP servers (about 90 home tools, two distractor servers, `records`) and the runner (Evaluation, above).
4. Run every task on the base and Claude Code on P1 to P4, and record the metrics and each task's usage-window share in the ledger. The open-model baselines are taken in the local phase.
5. Time `list_tools` per call, direct stdio per-call spawn, sequential segment writes in `step_done`, and per-call `asyncio.Runner`. Record which exceed baseline noise; only those are fixed.
6. Run `sandbox_conformance.py` on the cloud host and record which fence level a child process gets, since the kernel inherits it.
7. Measure each plugin's schema tokens and each tool's call frequency in the base runs, and the native results over the result bound. List every caller of the `planning` skill's entry effect, the plan-mode ACL carve-out for the plans folder, `return_raw`, `read_file`'s dict shape and `TOOL_USE_NOTE`, for the deletions.
8. Fill in `tool-calling-ledger.md`: the base numbers, the per-plugin defer decisions, the targets and the scenarios below.
9. Commit, push, open draft PRs, and continue.

## Phase 1: the prompt foundation

1. Record the root agent's and each subagent's prompt size from the Phase 0 dump.
2. Add `final_prompt()` and evaluate fragment `when` gates against the final callable set; delete `prompt_text_without`.
3. Rewrite the base agent's sections; move `core.tasks` into the `task-protocol` skill; remove the handcuffs; gate the narrow fragments; trim the skills listing; trim the largest tool descriptions.
4. Delete `TOOL_USE_NOTE`; rewrite `TURN_REMINDER`.
5. Write the `explore`, `planner` and `review` prompts in the marketplace `delegation` plugin; move the Delegating section into `delegation.parent`; rewrite `delegation.child`.
6. Read the exact dumps for the root agent and each role in full, then run the evaluation's "after Phase 1" configuration.

Status (2026-11-03): all steps done. Step 3's remaining trims landed in `e70b7cd9` and marketplace `d35bba5`/`bd8b0d5`: the skills listing went from 6,179 to 4,599 characters, and the four largest tool descriptions from 7,106 to 2,092 characters in total, their situational guidance moved into the tool responses (the spill note, the launcher-limit error, the `over_cap` rejection), the arguments and the skills. Step 6 became a loop, recorded in the ledger ("Prompt audit"): round 1 changed the prompt against the evaluation's evidence (config `prompt1`); its P4 regression traced to fixed caps on child reports, not to the prompt, which led to the agent-facing caps audit and its removals (config `caps1`). Every text CLIO injects is now a Markdown reminder template (`docs/design/sdk/reminders.md`).

## Phase 2: exploration primitives

1. Replace `read_file`, add ranged, self-sized reads and the text block; make MCP model input text first; update spill notes and `result_file` to name the continuation call.
2. Install ripgrep through package preparation; back `search_text` with it and add the modes and regex; add `fs_glob` and teach every fs-name surface the new tools.
3. Bound native tool results.
4. Add `workspace.explore`.
5. Cache tool lists per connection era; fix the other overheads Phase 0 flagged.
6. The Phase 2 presentation (Design: presentation).

## Phase 3: the fast explorer

1. Add `Prefers.role`, the `explore` fleet role, and `Prefers(role="explore")` on the role; let the marketplace model-pin check accept a role.
2. Add the `delegation.parent` sentence on fanning a broad survey out to `explore` children.
3. Spawn concurrently and add `wait=True` to `spawn_agents_parallel`, with per-child shares of the result bound.
4. The Phase 3 presentation.

## Phase 4: tool disclosure

1. Add the `servers` extension (`defer`, `description`) and per-tool `defer`, with `plugin check` warnings; add the size rule (`tools.defer_share`, `tools.defer_tokens`); capture MCP `instructions` in the listing cache; set each default plugin's `defer` from the Phase 0 numbers.
2. Write `gact/tool_catalog.py`, the deferred-server prompt entry and `search_tools` with its three query forms and exact-name-first ranking; tell the tool rules that loaded tools are callable; persist `loaded_tools` for the compaction re-basis.
3. List deferred tools directly when `search_tools` cannot be offered; route `tools/list_changed` from deferred servers to the catalog and the plugin-change note.
4. Delete the parked `tool_info`/`call_tool` paragraph.
5. Extend `tests/test_gact/test_mcp_initial_request.py` with a deferred server: its entry and tool names are in the first request and its schemas are not.
6. The Phase 4 presentation.

## Phase 5: `run_code`

1. Write `gact/code_mode/` and the kernel runtime; spawn through `wrap_confined`; registry, reaping and cancellation.
2. Stubs from schemas, deferred tools included, the binding registry with `tools`, in-kernel catalog access.
3. Dispatch on worker threads through the instrumented path; return structured values to the script; replace `return_raw` with the structured-value lane and move MCP Apps onto it where that keeps the frozen executor files from growing. (Superseded by TD45: values come from the observer's notification and MCP Apps keep `return_raw`.)
4. `parent_call_id` on `Part`, the observer and the v3 projection.
5. Bounds, budgets, permission behavior (the gate called by `run_code`, one definition of the approval actions, `allow_script`), plan-mode refusal where confinement is not enforced (TD47; the plan said withholding), the kernel seam in sandbox conformance, the `code.*` configuration keys, and the `code.run` fragment.
6. The Phase 5 presentation.

## Phase 6: the session plan

1. Add `plan_enter` and `plan_update`; record the plan status; delete the `planning` skill's entry effect and the plans-folder ACL carve-out; copy the plan file on fork.
2. Offer the plan (while `draft` or `approved`) and todos at every turn start and right after any compaction, including mid-turn; exclude them from compaction; the compaction handoff prompt; the staleness note; copy the plan and todos on fork.
3. Rewrite the plan-mode structure hint (objective, approach, threads, findings) and the `write_todos` description.
4. Point the goal judge at the plan and todos; add `core.plan`.
5. The Phase 6 presentation.

Verify each UI change as the megachange plan describes: restart the stack, run `node scripts/cloud/ui_check.mjs` with a `--steps` script at 1440 by 900 and 390 by 844, read every screenshot, and check that `consoleErrors` and `failedRequests` are empty.

## Phase 6b: tool I/O and default permissions

1. `callers` and `permission` on `ToolSpec`/`NativeToolRef` and in `plugin.json` server and tool entries; the loader and resolver carry them; `plugins/check.py` rejects unknown values.
2. Core's own tools declare `direct`; `NOT_IN_SCRIPTS` is deleted; the stub table, the `run_code` index and the prompt listing follow the declarations; `code` tools leave the prompt and the deferred catalog, with the typed fallback when `run_code` is absent.
3. Declared default permissions as lowest-precedence policy rules in the permission gate, annotation defaults when undeclared; the gate's order (deny, the person's rules, plugin default, approval mode) in one place.
4. The settings page in gact-tui and its routes, writing policy rules and plugin state.
5. Tests: declaration parsing and checks; the stub table, index and listing per caller; a `direct` tool refused from a script; a `code` tool absent from the prompt and callable from a script; the fallback reason; gate precedence across the modes with nested calls; the settings page in the browser at both sizes.
6. Evaluation: the `run_code` ablation over P5-P7 and token use with and without code-only tools, as Anthropic advises measuring before turning it on broadly.
7. Per-session scratch: the path and its keys, write roots, `TMPDIR` for the shell and the kernel, the runtime-context line, retention and removal; tests for two sessions and two machine names on one root, a child session, removal on delete and after retention. The evaluation's shared-root reset then becomes unnecessary for the current configuration.
8. Configurable values: every value in the table above through `conf` with its key note and the regenerated environment reference.

## Phase 7: qualification

Run focused tests and `ruff` on touched paths while working. Then run these against a freshly restarted stack (`claude_code` provider unless stated) and record each in the ledger with commands, handles, numbers and the screenshots read.

| ID | Scenario | Passes when |
| --- | --- | --- |
| T1 | P3 after Phases 2 to 4 | No `sed` through the shell to page a file; ranged reads and files-mode search are used |
| T2 | Read a 5,000-line file | Ranged reads with line numbers; a spilled result is continued with the named call |
| T3 | Find a symbol in the repository | Files-mode search returns paths; the agent reads ranges, not pages of context |
| T4 | "Survey this repository's three subsystems" | One `spawn_agents_parallel(..., wait=True)` of `explore` children on the fleet `explore` model, reports in the same observation, `model_choice` recorded |
| T5 | A session with a large MCP server connected (cloud: synthetic, about 90 tools; local: HA-MCP) | Its schemas are not in the step's tool list, but its entry and tool names are; a plain request about a light leads to `search_tools`, then a direct call; no `prefix_mismatch` reset |
| T6 | Same as T5 on an open model (local phase) | Same outcome through the text path |
| T7 | P6 after Phase 5 | The agent uses `run_code` with gathered calls, and nested calls appear under the `run_code` row |
| T8a | `auto-edits`: a script that calls a write tool | One question for the script, showing its code; the nested write runs without another; a nested call to a tool with an explicit deny policy raises in the script |
| T8b | `ask`: a script that makes three nested writes with `asyncio.gather` | The script asks once; then one write question at a time, each showing the script; approval resumes the call, denial raises in the script; waiting does not trip `code.call_timeout_s` (removed by CT3: nothing times a script out) |
| T8c | `ask`: the person picks "Allow for the rest of this script" on the first nested write | The remaining nested writes run without asking; the next `run_code` call asks again |
| T9 | `run_code` in plan mode | Write stubs stay and each nested write meets the plan ACL; the kernel writes only scratch and temp (superseded the plan's "stubs absent, kernel read-only", see the ledger's T9) |
| T10 | A script loops on a tool | It stops at the nested-call budget with a typed error in the observation (superseded by CT3: no budget; the person or the agent stops it) |
| T11 | Cancel a turn during a long script | The kernel call is cancelled and the scope's kernel stays usable |
| T12 | Kernel state across calls | A variable set in one call is visible in the next; a fork starts clean |
| T13 | An MCP Apps view | Still renders (through `call_tool_result`, which MCP Apps kept, TD45) |
| T14 | H1 after Phase 6 | The agent writes a plan with an objective and threads, keeps it current with `plan_update`, and every thread at its stop is closed or dropped with a reason |
| T15 | A run with an approved plan that compacts mid-turn | The plan and todos are re-injected verbatim on the next step, and findings recorded before compaction are cited after it |
| T16 | H1 on an open model, before and after (local phase) | Steps to a self-chosen stop and open threads at stop recorded for both; the result is reported whether or not it improved |
| T17 | Plan mode | `plan_enter`, a written plan and `plan_exit` approval; execution starts by writing todos and later replans with `plan_update` without re-entering plan mode |
| T18 | Plan and Todos sections at both viewport sizes | The plan renders with its status and updates on `plan_update`; a person's edit is saved and arrives as steering; todos render separately; no console errors |
| T19 | A broad query that contains an exact deferred tool name (Codex #21503) | `search_tools` returns that tool first |
| T20 | A deferred server adds a tool mid-session (Codex #33266) | `search_tools` and `tools.search` find the new tool; the model learns its name through the plugin-change note; no `prefix_mismatch` reset |
| T21 | A script calls a deferred tool with no prior `search_tools` (Codex #32101) | The stub exists and the call succeeds through the instrumented path |
| T22 | An agent whose configuration cannot offer `search_tools` (Codex #33608) | Its deferred tools are listed in full and `tools_deferral_unavailable` is in the trace |

The cloud session cannot qualify the Tauri desktop, Windows-only paths, HPC login nodes, open models or a real HA-MCP server; those rows are recorded as local phase. Nothing else may be blocked. A failing scenario is fixed, not deferred, except T16, which records evidence for the open-threads decision rather than a pass.

## Done

1. Every phase is implemented, and `prompt_text_without`, the old `read_file` shape, `TOOL_USE_NOTE`, the `planning` skill's entry effect, the plans-folder ACL carve-out, the full `core.tasks` fragment and the parked disclosure paragraph are gone. The `return_raw` lane stays (TD45: MCP Apps keep it; scripts read values from the observer).
2. Focused tests pass, and `ruff check` and `ruff format --check` are clean on touched paths.
3. Every cloud-phase scenario passes against a freshly restarted stack, each shown with commands, handles, numbers and screenshots read; local-phase rows say so.
4. The ledger holds the evaluation numbers for every configuration, the targets set after the base, and whether each was met.
5. The branches are pushed in clio-agent, gact-tui and clio-agent-marketplace, the submodule pins point at the pushed commits, and the draft PRs carry a summary and the evidence.

## Working conventions

- Branch `claude/tool-calling-long-horizon` in clio-agent, gact-tui and clio-agent-marketplace. Open draft PRs against `develop`.
- Small Conventional Commits per step, with test evidence in each PR description.
- Keep runtime state in `.cloud-run/`. Stop the stack when you finish a work block.
