# Implementation map: plugin-hooks-plan.md
Read-only study of clio-agent 0a28603f2, gact-tui 122003bc5 and marketplace 61d88f5. Nothing was run. SA = `/home/user/clio-agent/src/clio_agent`, SC = `/home/user/clio-agent/src/clio`, TUI = `/home/user/gact-tui/web/src/components/clio`, MK = `/home/user/clio-agent-marketplace`. Section names in quotes are the plan's.

**Three findings that change the plan**
- **Read confinement is not new.** SA/runtime/read_rules.py (about 560 lines) already denies the vault and stored sign-ins to every fenced child under the Codex fence (`secret_roots` :228, `fence_read_spec` :473, applied at SA/runtime/sandbox_codex_profile.py:117). Missing: Landlock, the rest of CLIO's folders, SSH/cloud/browser keys, and a per-spawn profile.
- **Verdict-only gate callers ignore a hook's change, and run the real call when the hook "answered".** For an answered call the gate has also skipped the folder question (SA/gact/permission_gate.py:722-727). The plan mentions these callers, but not as a defect live today.
- **An approved `defer` returns before the folder and rule steps** (permission_gate.py:715; SA/gact/hooks/defer.py `park_pretool_defer`), including when the approver supplied new arguments. Not in the findings table.

## 1. Sections: today, missing, corrections
**Hook engine today**: SA/gact/hooks/, 17 files, about 5,300 lines. dispatcher.py 800, wire.py 786, turn_approval.py 561, stop_loop.py 506, adapters.py 353, config.py 317, defer.py 316, intercept.py 210, trust.py 191, plugin_hooks.py 184, user_prompt.py 175, claude_code_hooks.py 142, audit.py 142, answer.py 117, script_hooks.py 117. SDK side: SC/hooks.py 227, SC/definition/hooks.py 95. `src/clio_agent/hooks/` does not exist.

**Points**
| Point | Fires today at | Missing |
|---|---|---|
| session_start / session_end | SA/gact/sessions.py:803 / :941 | context is dropped; the receipt logic (:783-824) must survive |
| session_fork | routes/session_fork.py:19; rewind at routes/sessions.py:539 | everything, plus a question with no turn running |
| prompt_submit | hooks/user_prompt.py:50, called from turn_start_offloop.py:222 | fires at turn start on `state.enriched_text`, not at admission on typed text; no change, answer, `ev.source` or context |
| prompt_expansion | user_command_turn.py:33,89 | change, ask |
| turn_start | nothing. `injections.fire("turn_start")` (agents/clio_react.py:365) is a different thing with the same name | everything. Must run before `_Loop.__init__` (:304-317), and survive `list_loaded` :443 and `_refresh_tools` :458 |
| before_model / after_model | lm/hooked_lm.py (627), chosen once when the LM is wrapped (:603) | typed view, purpose, routes. Deltas reach the person first (agents/clio_react_stream_call.py:55-66), so `shows="after"` needs a hold there |
| model_failed | nothing (agents/clio_react_recovery.py is the seam) | everything |
| tool_call | permission_gate.py:666 only | see section 2 |
| tool_result | tools/tool_hooks.py `assemble_model_observation`, called only from tools/execution.py:670,830 | never fires for native tools, raised errors (:741-772) or raw view calls (:818) |
| step_end | turn_finalize.py:534-547 (whole turn) | seam: clio_react.py `_one_step` :574-580 |
| pre_compact / post_compact | compaction.py:583 (counts only, outcome ignored) / nothing | seam: `_summarize_record_fold`; keep rules in compaction_policy.py |
| subagent_start / subagent_stop | conversation_assignments.py:169-199 (observe only, outcome ignored) | must move to before admission, and to before the caller reads |
| stop / answer | stop_loop.py:357 / answer.py:49 | port as they are |
| turn_settled | nothing | seam: end of turn_finalize publication steps (~:576) |

**Actions, two passes**: `HookOutcome.merge` wire.py:566. Order comes from plugins/resolve.py:359 `_order_hooks`; plugin hooks run before `hooks.json` (dispatcher.py:105-110). Administrator entries are not run last: configured entries are sorted by id (:89).

**Model's view**: missing. Reuse `fold_steps`/`request_messages` (agents/clio_react_record.py, clio_react_wire.py) and the store operations in arc/working_set_fold.py:580 and arc/context_view.py.

**Replacing a tool**: not found anywhere.

**Commands**: a plugin command naming code is refused (`command_handler_not_builtin`, plugins/commands.py:117). Handlers are in runtime/command_handlers.py, the table in runtime/command_table.py.

**PluginHost, `clio.testing`, FakeHost**: not found. `clio.Question` is taken (SC/setup_check.py:92), and `Artifact` exists in SA/client/results.py:109 with another meaning.

**Powers**: `HookSpec` (SC/hooks.py:123) has no `may`, `title`, `timeout`, `purposes` or `shows`. A static decorator reader exists in plugins/authored.py:303-374.

**Worker**: the base to copy is code_mode/kernels.py:180 `start` (JSON lines, `wrap_confined`, scrubbed environment, read-only mode). The host list exists: `restrict_child_hosts` runtime/net_child_hosts.py:17.

**Card**: SA/plugins/authored.py:400 `review`, SA/plugins/inspection.py (145), SA/gact/plugin_offer.py (1010), and in the app plugin-review-dialog.tsx.

**On/Watch/Off**: not found. `/v1/hooks` is routes/system.py:653.

**Deleted**
- The plan's `HookedLM` user list is stale: `messaging.py` does not use it, now or at b967f953e. Actual users: secondary.py:79, session_clients.py:131, fleet_settings.py:267, clio_react_recovery.py:88, compaction_summarizer.py:239.
- `http`/`prompt` types: accepted at config.py:213, then fail in adapters.py:313.
- The plan's list of verdict-only callers omits `_gated` (runtime/tool_permission_layers.py:215), routes/mcp.py:416, authored_trust.py:87. `connector_setup.py` is only a wrapper that passes the decision on.
- `capture_approval` is in tools/task_call_context.py:179. It binds the original arguments (execution.py:618) before the gate runs.

**Rework dependencies** (`plans/rework/` is not in the repository, so plan against today's code): the intro ("contract for the `hooks` module of the rework"), "PluginHost" (`sdk.md`, `native_tool` removal), "Classes" (module placement).

## 2. "What is wrong today", row by row
| # | Row | Verdict and evidence |
|---|---|---|
| 1 | `ask` does not ask | Still true. permission_gate.py:674-727 handles denied, defer, modify and synthesize only. But the plan's own rule (Yes, automatic, on `bypass`) keeps the quoted `bypass` example as `allow`; test the fix in `ask` mode and with `always` |
| 2 | Reads never reach hooks | Still true. Read branch :640-653 returns before :666 |
| 3 | Native tools skip the gate's hooks | Still true. tool_permission_layers.py:198-201, `_layered` :231. Also true for tool_result |
| 4 | Checks judge the agent's arguments | Partly different. Network :614, outside-sandbox :616, read-only :640 and Spotter :654 judge the originals. Folders (:725) and rules (:731) do judge the rewritten arguments |
| 5 | Model rewrite breaks after a tool | Still true by reading. hooked_lm.py:215-224; the TypeError was not reproduced |
| 6 | Route never followed | Still true. No caller of `install_model_route_resolver` (:86) |
| 7 | `@hook` returns limited | Still true. plugin_hooks.py:123-139 |
| 8 | Context dropped | Still true. Only tool_result (intercept.py:149), expansion (user_command_turn.py:89) and stop read it |
| 9 | Two changes conflict | Still true. Two modifies deny, wire.py:592-609; first result wins :642 |
| 10 | tool_batch once, names only | Still true. turn_finalize.py:534, intercept.py:184 |
| 11 | /v1/hooks omits plugins | Still true. dispatcher.py:240 and :268 read `_entries` only |
| 12 | Python hook in the server process | Still true. plugin_hooks.py:142-184 |

**Not in the table**
- (a) Verdict-only callers, as above.
- (b) An approved defer skips the folder and rule steps.
- (c) `hooks.json` and Claude Code commands run unfenced with the server's whole environment (adapters.py:219-222 returns None; claude_code_hooks.py:119 copies `os.environ`).
- (d) `HookDeniedModelCall` has no handler anywhere, so a refusal surfaces as a generic failure.

## 3. Work packages
**H0. Gate defects. First, shippable alone.** Medium, ~700 lines plus tests.
- Goal: rows 1-4 and new findings (a) and (b).
  - The gate returns a `GateDecision` with final arguments.
  - Hooks fire before every check, for reads and native tools too; the checks then judge the final arguments from the start.
  - `ask` asks.
  - Verdict-only callers pass `changeable=False`, which refuses a change or answer with `hook_change_unsupported`.
  - Approval is captured after the change. A resolved defer re-enters the checks.
- Owns: permission_gate.py, runtime/tool_permission_layers.py, permission_context.py, permission_outside_sandbox.py, tools/execution.py, tools/tool_hooks.py, tools/task_call_context.py, hooks/intercept.py (deleted), hooks/defer.py, external_agents/permission_relay.py, code_mode/dispatch.py and tool.py; storage/connect_tool.py, storage/ndp_endpoint_tools.py, builtin_boundary.py, fleet/guard.py, authored_trust.py, routes/mcp.py; the `_call` lines of clio_react.py (:655-670).
- New: SA/gact/gate_decision.py.
- Needs a rule for old hooks and reads (section 5).
- Test: `tests/test_gact/test_gate_hooks.py` on the real gate with real subprocess hooks (tests/test_gact/_hook_fixtures.py), and `e2e/test_hooks.py` with `hooks.json` and the scripted model.

**H0b. Hook commands run in the fence with a scrubbed environment.** Small, ~150 lines. Owns adapters.py, claude_code_hooks.py. Fixes (c). Shippable, but it changes behaviour for operators' hooks that write elsewhere or use tokens: changelog entry. Test: a fence contract test. Parallel with H0.

**H1. Contract types, no behaviour. Before H2-H12.** Medium, ~900. Owns SC/hooks.py (to become a package), new SC/host.py, SC/command.py, SC/testing.py; SA/hooks/_points.py, _events.py, _actions.py, _view.py. Test: the point table drives a contract test over accepted actions and released return forms; view validity is tested against provider message rules.

**H2. Chain, dispatcher, transports, modes, records.** Large, ~2,500, much of it moved. Owns SA/hooks/ (rest) and deletes SA/gact/hooks/. Also owns policy.py `KNOWN_*` references, semantic_events.py, app.py:1164-1190, script_calls.py, client/script_host.py, plugins/script_declarations.py. Fixes rows 7-9. Needs H1. Test: three changing hooks chained; Off with an administrator's hook; `clio.testing.run_hook` equals the server's result.

**H3. Gate on the new chain.** Medium, ~600. Same owner and files as H0. Adds one question per call, options and comments, the call ledger's original/final arguments, tool_result for all paths, and `replaces=`. Needs H2.

**H4. Model boundary.** Large, ~1,200. Owns lm/hooked_lm.py (deleted), new lm/model_points.py, secondary.py, session_clients.py, fleet_settings.py, clio_react_recovery.py, clio_react_stream_call.py, compaction_summarizer.py. Fixes rows 5 and 6. Needs H1 and H2. Test: e2e with parallel calls plus an image; a no-hooks golden request must be byte-identical (take it before H4 starts).

**H5. Turn and session points.** Large, ~1,300. Best split in two:
- H5a: clio_react.py, prompt_basis.py, turn_rebuild.py, agents/tool_settings.py (turn_start, step_end).
- H5b: turn_finalize.py, turn_start_offloop.py, message_submission.py, user_command_turn.py, sessions.py, compaction.py, compaction_policy.py, conversation_assignments.py, routes/session_fork.py, routes/sessions.py.
- Fixes rows 8 and 10. Needs H2. Test: e2e journeys.

**H6. Fence reads.** Medium, ~600, highest risk. Owns runtime/read_rules.py, sandbox.py, sandbox_landlock.py, landlock_exec.py, sandbox_codex.py, sandbox_codex_profile.py, sandbox_conformance.py.
- Adds a general `read_profile` argument to `wrap_confined`; today's `projected_reads` works only on Linux with Codex.
- Adds the protected-folders list and a Landlock read allow list.
- Needs nothing. **Start on day one, in parallel with H0**, with the Windows team. Test: tests/test_runtime/test_sandbox_fence.py style, per OS.

**H7. Worker process.** Large, ~1,300. New SA/hooks/_worker.py and worker_main.py. Needs H2, H6, and from the files plan the plugin environment and a stdlib+pydantic `clio`. Test: a hook that kills its process; Stop on a hook that never returns; vault, undeclared host and token probes.

**H8. PluginHost.** Large, ~1,600. New SA/plugin_host/, one module per capability, plus FakeHost in clio/testing. Needs H1; parallel with H4/H5; reaches a worker through H7. Test: one suite run against both the fake and the real host.

**H9. Commands that run a function.** Small, ~300. Owns plugins/commands.py, runtime/command_table.py, command_handlers.py, routes/commands.py. Needs H7 and H8.

**H10. Card record, `/v1/hooks`, settings.** Medium, ~600. New SA/plugins/card.py; owns routes/system.py, config.defaults.yaml, serve.py/launch_settings.py (`--hooks`), a new SC/run_settings module. Needs H1 and the class reader. Row 11. The one-line `/v1/hooks` fix could ship earlier.

**H11. App.** Large, ~1,500 (section 6). Can start on fixtures once the wire shapes are fixed.

**H12. Docs, builder references, nine pi ports, live acceptance.** Large, ~1,500. Last.

**Order**: H0, H0b, H1, H6 together. Then H2. Then H3, H4, H5a, H5b, H8, H10, H11 together. Then H7, H9. Then H12.

**Shared with the files plan**: plugins/loader.py, resolve.py (`_hook_dict` :404, which must carry `may`, title, timeout, purposes, shows), authored.py, check.py, records.py, SC/definition/. Let the files plan own them; H1 gives it the field list.

## 4. Interfaces to fix first
| Interface | Proposed home |
|---|---|
| `GateDecision(verdict, arguments, answered, result, message, decided_by, note, hook_records)`. Must still compare equal to `"allow"`/`"deny"`, because callers use `decision != "allow"` | SA/gact/gate_decision.py |
| `native_gate` yields a `GateDecision`, not a string (used by clio_react.py:658 and dispatch.py:260) | tool_permission_layers.py |
| `HookPoint` table, payload dataclasses, action types | author-facing in SC/hooks/, table in SA/hooks/_points.py |
| `HookSpec` fields: `title, may, timeout, purposes, shows, fail_closed` | SC/hooks/ |
| `HookDispatcher.fire(point, payload, cancel) -> HookOutcome`; `HookRecord` | SA/hooks/__init__.py |
| `ModelView` and its operations (serializable, for trace and worker) | SC/hooks/view.py |
| `PluginHost` protocols and return types; settle the `Question`/`Artifact` name clash | SC/host.py |
| Worker messages: JSON lines with id, `call`, `cancel`, `host_call`, `result` | SA/hooks/_worker.py |
| `wrap_confined(read_profile=ReadProfile(denied, roots, strict))` | SA/runtime/read_rules.py |
| Card record: typed lines (`can_see`, `can_change`, `goes_online`, `installs`, `hands_work_to`...), not English, because the app translates | SA/plugins/card.py, decoded in gact-tui packages/core/src/v3 |
| `GET /v1/hooks?session_id=`, the mode-setting route, the "behavior acted" transcript part, new permission-row fields (plugin, question, options, before/after) | GACT wire types plus gact-tui contract/SPEC.md |

## 5. Risks and unknowns
**Decisions to make**
- Does an old hook with `tools=".*"`, or a `hooks.json` entry with no `match`, see reads? "Names a read tool" is ambiguous. Suggest: only when the pattern matches this tool but not every name.
- Should `ask` from `hooks.json` on `bypass` be an automatic Yes, like `hook.ask`? docs/HOOKS.md does not say.
- "Other plugins' data" must be unreadable, but `runtime_read_roots` (read_rules.py:369) keeps the plugin store, CLIO's cache and service data readable even in strict mode. The worker needs a narrower list.
- The person can delete the "Block stored secrets" rule, so a worker must not rely on that rule alone.
- Not placed by the plan: where the mode is stored, and who decides for a child conversation.
- `prompt_submit` at admission: today a deferred prompt resumes through `approved_input` (turn_approval.py:541), tied to an already admitted input.

**Conflicts with code landed since b967f953e**
- Note mode (prompt_basis.py, +118 lines): "Hooks always follow the pinned resolution", and listed tools stay the basis's. turn_start changes must use this delivery. Narrowing under a note cannot remove a tool from the list, only refuse the call.
- `search_tools` now lists tools from note-added plugins, so narrowing must filter it too.
- ACP and A2A now run on their SDKs. permission_relay.py is unchanged in shape and still declines a changed call. Nothing on the A2A path calls the gate: hooks see the send, not the peer's own tool calls.
- runtime/managed_runtimes.py: the wait for a runtime must come after the gate, so a refused call does not wait.

**Cannot be verified on Linux alone**
- Codex read-deny on macOS (Seatbelt) and Windows (MXC and the setup-based fence); Windows read denial of a user's own profile folders; killing the worker's process tree on Windows; Landlock on real Ubuntu hosts.
- CI has no fence job on macOS: ci.yml has contract tests on ubuntu only, e2e on ubuntu and windows, and macos-15 only for the coder package.
- Host limits on the Landlock rung are cooperative (environment proxy; sandbox_landlock.py:7-8), so "opens an undeclared host gets nothing" fails there. The card must then say the plugin is not confined.

**Need a live model or desktop build**: all nine pi ports; Composition 2 (every provider family) and 5 (desktop). Security 1-7 and 9-12 can run with the scripted model on Linux; 8 needs all three systems.

**Prompt cache and speed**: before_model hooks run on every request. "No hooks means byte-identical" must be guarded from H4 on.

## 6. gact-tui and marketplace
**gact-tui**
- Card: replaces the parts list in plugin-review-dialog.tsx (338 lines; hook rows :182-190), plugin-explorer.tsx (789; :330-335, :548), agent-plugin-tree.tsx (586; :496), settings-plugins.tsx (:150-154), marketplace-manager.tsx (:377-378). Coordinate with the files and views planners: one card component, one owner.
- Questions: permission-response.tsx (371), permission-request-text.ts. In-turn sentences: conversation-harness-injection.tsx (471), answer-hook-notice.tsx (116).
- Plugin activity: a new panel beside agent-window.tsx/workbench.tsx. `hooks()` already exists in packages/core/src/v3/administration-repository.ts:313; no caller found in web/src.
- On/Watch/Off control and header note: new.
- Words rule: about 194 matching lines in web/src `t` strings (`MCP`, `hook`, `capability`, `payload`...), most in settings-tools.tsx, permission-request-text.ts and extension-registry-section.tsx. "MCP" is used widely in connection settings, so the rule reaches far beyond plugins; confirm the scope. Four translated catalogs (el, en, es, ja) follow. The repository forbids tests of copy, so make this a static script check in CI.
- contract/SPEC.md:257: `x_clio_hook_backend` still lacks `declarative`.
- Tests: extend journey-decisions.spec.ts (runs against a pinned real clio-agent).

**Marketplace**
- `science-log`: plugins/science-log/ai.iowarp.clio/hooks/study_recorded.py returns the mapping form and reads `ev.payload["stop_hook_active"]`; both must keep working. It imports `clio_agent.gact.science_log.finish_state`, so it can only run in the server process (allowed for the pinned marketplace).
- `hook-smoke`: testing/plugins/hook-smoke/ai.iowarp.clio/hooks/pre_message.py raises `PermissionError` on prompt_submit; `ev.prompt` today is the enriched text and becomes the typed text.
- testing/plugins/commands-fixture/hooks/hooks.json exercises the Claude Code dialect. H0b affects it.
- No other hook found in the marketplace or built-in plugins. examples/sdk/own_tools.py uses `tool_call` and `stop`.
- Docs to rewrite: docs/HOOKS.md (215 lines; says "reads are never gated"), builder's references/hook.md, site python/tools-and-hooks.mdx, sdk/plugins.mdx, sdk/build-a-plugin.mdx, and the guide copies.

### Critical Files for Implementation
- /home/user/clio-agent/src/clio_agent/gact/permission_gate.py
- /home/user/clio-agent/src/clio_agent/gact/runtime/tool_permission_layers.py
- /home/user/clio-agent/src/clio_agent/gact/hooks/dispatcher.py (with wire.py)
- /home/user/clio-agent/src/clio_agent/lm/hooked_lm.py
- /home/user/clio-agent/src/clio_agent/runtime/read_rules.py (with sandbox.py)
