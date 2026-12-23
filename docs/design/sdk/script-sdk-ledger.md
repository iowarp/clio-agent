# Script SDK ledger

What was built for `script-sdk-plan.md`, phase by phase: what was run, the result, and
whether a live result came from a plain request or a tool-directed one. A plain request
names no tool and no steps; only that kind is evidence of the agent's own choices
(`CLAUDE.md`, "What a live scenario proves"). A journey runs a real `clio-agent serve`
with the scripted model (`e2e/`), so it proves the mechanism and never the agent's
judgement.

Where the code contradicted the plan, the entry says what was done instead.

## Phase 1: define and run

Built by five agents running as `claude-opus-5-6`, merged and verified by the session that
wrote the plan.

### What was built

| Part | Where |
| --- | --- |
| Additive `plugins`, `without`, identity defaults, checks at the class statement, `Agent.wire()`, instance settings | `src/clio/agent.py`, `src/clio/settings.py` |
| The importable default marketplace, generated, with a `--check` in CI | `src/clio/marketplace/`, `scripts/generate_marketplace_module.py` |
| `SpotterAI` and `BareboneAgent` written with `without` | marketplace `agents/spotter_ai.py`, `agents/barebone.py` |
| A script agent as an installed agent plus changes (S1) | `src/clio_agent/plugins/script_agents.py`, `plugins/service.py` |
| A session's effort applied when a message names none (S16) | `src/clio_agent/gact/turn_reasoning.py` |
| A server with its own home may read another home's vault (S17) | `CLIO_HOME_VAULT_DIR`; `src/clio_agent/vault/`, `paths.py` |
| `Local` (its own process, or the script's), `Remote(url)`, the version check, the model check, `Secret` | `src/clio_agent/client/deploy.py`, `inprocess.py`, `model_check.py`, `secret.py`, `connection.py` |
| Files and images, stop, steer, rewind, retry, fork, export; results | `src/clio_agent/client/control.py`, `results.py`, `uploads.py`, `session_api.py`, `run.py`, `run_api.py` |

### What was run

Static checks on the phase's last commit: `ruff check` and `ruff format --check` clean;
`mypy src/` reports the 6 errors that `develop` has and no other; the generated-file
checks pass (`generate_marketplace_module.py --check`, `gen_env_reference.py --check`,
`export-docs-markdown.mjs --check`, `compile_model_overlay.py --check`).

| "Done when" (plan 16.2, item 1) | What was run | Result | Kind |
| --- | --- | --- | --- |
| `examples/sdk/triage.py` fixes its demo bug through `Triage.run(...)` from a cold start, and its own check passes | `python examples/sdk/triage.py` on `claude_code/claude-sonnet-5-5`, no server running, no CLIO home | Exit 0 in 28 s; the server started in 7.5 s; the script's check passed (2 tests, `parse_duration('1h30m') = 5400`); $0.22 | Live, plain request: the prompt is the bug report and the test command |
| The same with `on=Local(in_process=True)`, with no `clio-agent serve` process started | the same script after `clio.use(Local(in_process=True))`, sampling the process list every second | Exit 0 in 32 s; CLIO started inside the process in 5.4 s; no `clio-agent serve` process at any sample; $0.23 | Live, plain request |
| A script that names its model runs against a server with no default model | `tests/test_client/test_connect.py`; both live runs above also started from an empty home | Passed | Contract test; live |
| `timeout` returns `cancelled` | `e2e/test_script_agent.py::test_a_run_that_runs_out_of_time_is_cancelled` | Passed | Journey (scripted model): mechanism |
| A file outside the workspace reaches the agent; `Triage2(Triage)` with `without` runs and the session's agent lacks the dropped plugin | `e2e/test_script_agent.py::test_a_script_runs_its_agent_and_reads_back_what_it_did` | Passed | Journey: mechanism |
| An artifact's bytes come back | `tests/test_client/test_run_inputs_results.py` (more than one page of artifacts, bytes downloaded) | Passed | Contract test |
| The example is what the website shows | `e2e/test_script_agent.py::test_the_triage_example_runs_and_is_what_the_website_shows` | Passed | Journey: mechanism |

Also run: `tests/test_client`, `tests/test_serve` and
`tests/test_core/test_shared_home_vault.py`, 212 passed.

Not run in this phase: the whole `tests/` suite in one invocation and the other `e2e`
journeys beyond `test_first_chat.py`; anything on macOS or Windows; the OS keyring path
of the shared vault (only the service name is tested); a remote server.

One live model call was made by accident while a package was being built: a server left
without a model chose the signed-in Claude account by itself and ran one turn of
`clio-agent -q` (reported as $0.16). Later packages were told to always give the scripted
model.

### Where the code contradicted the plan

| Plan | Code | What was done |
| --- | --- | --- |
| 1.2, 11.3: compare versions through `/v1/health` | `/v1/health` carries no version | The check reads `GET /v1/capabilities`, `versions.clio_agent`. Two commits of one development version count as the same |
| 6.1: read `/v1/fleet` and the sign-in subject for the model check | `/v1/fleet` does not say why an account is missing, and the subject keeps its first answer | The check reads `GET /v1/providers/{id}`, then refreshes that provider's models when a sign-in is unconfirmed (no model call) |
| 6.5: a script's key for a server it starts | A key saved in the vault wins over a key in the environment (`providers/credentials.py::resolve`) | Logged as `saved_key_used_over_script_key`; honouring the script's key is part of S12 |
| 8.3: `result.changes` from the session's diffs, subagents included | `gact/routes/diffs.py::list_session_diffs` covers one session, records file-tool writes only, and never reports a deletion | The client asks each subagent's session too. Writes made by shell commands are not in `changes` |
| 7.4: `cancel` keeps the server's default | The server's default keeps subagents running | The client's `cancel()`, a timeout, Ctrl-C and closing all stop subagents too |
| 3.1: every check at the class statement | A class name that gives no valid id, and `bare` changed below a shipped agent | Those two are refused when the agent is sent |
| 4.2: the relay plugin is `relay` | Its id is `clio-relay`, so its generated name is `clio_relay` | `relay` is a second name for it in the generated module |
| 11.2: in the script's process | The storage client cannot re-attach | An in-process server can be started once per process; a second start raises `ServerStartFailed` |
| 8.1: `result.text` is the final answer | The final message's text includes what the agent said before its tool calls | Left as it is; a follow-up narrows it |
| 7.6: `Scratch()` is under the server's scratch root | No route gives that folder | The folder is made in this machine's temp folder, and `Scratch()` is refused on a remote server |
| 7.1: `session(id=...)` continues a conversation started in the app | Such a conversation is attended, and the server cannot make an existing session unattended | The client warned in phase 1; a follow-up refuses it unless the script gives callbacks (7.8) |
| 1.2: four sources for a value | Some values are filled by the script's side with nothing given (the current folder, a title from the prompt) | A fifth source, `default` |
| 11.2: in the script's process | The server's log lines go to the script's stderr, one of them naming the engine | A follow-up sends them to the server's log file |

### Effects outside the SDK

- **The app's "Default" effort.** The composer sends no effort when a person picks
  "Default". A conversation with a stored effort now runs on the stored one in that case
  (S16). Returning to the model's own default needs the app to clear the session's effort.
- **A third-party agent's role.** A marketplace class with a docstring and no `role` now
  takes the docstring's first sentence as its role, so its stored checksum changes. No
  shipped agent is affected.
- **A bad plugin reference in a marketplace agent** now fails that module's import
  (`agent_import_failed`); before it was reported as `agent_invalid`.

### Server defects found and not fixed

Both were fixed in the second wave (see "Fixes between the waves").

1. A Stop during a turn's preparation leaves the session `running` with no
   `message.completed` (`gact/turn_finalize.py::settle_failed_finalize`).
2. After such a Stop, the cancelled message appears to be delivered again with the
   session's next message.

### Release steps still owed (plan 3.2, section 18 item 1)

The marketplace branch raises neither `min_clio_version` nor does this branch raise
`DEFAULT_MARKETPLACE_COMMIT`. Both need the release number, which is not known. With this
code and the marketplace commit before the change, `spotter-ai` and `barebone` would gain
`memory`, `guide` and `builder`.

## Second wave: phases 2, 3, 4, 6, 10, 11 and 12

Each phase was built by one or two agents running as `claude-opus-5-6` on a branch of its
own, then merged into `sdk-work` and verified there by the session that wrote the plan.
No agent called a live model: everything an agent ran used the scripted model. The live
runs below were made on the merged tree with `claude_code`.

### What was run on the merged tree

- **Static checks:** `ruff check` and `ruff format --check` clean; `mypy src/` reports the
  6 errors that `develop` has and no other; `generate_marketplace_module.py --check`,
  `gen_env_reference.py --check`, `export-docs-markdown.mjs --check`,
  `compile_model_overlay.py --check` and `check_no_middle_dot_copy.py` pass.
- **Contract tests:** `tests/test_client`, `tests/test_serve`,
  `tests/test_core/test_launch_settings.py`, `tests/test_core/test_shared_home_vault.py`:
  310 passed.
- **Journeys** (scripted model, one file at a time): 13 files, 32 cases, all passed:
  `test_script_agent` 3, `test_typed_result` 3, `test_script_settings` 4, `test_barebone`
  2, `test_script_own_content` 3, `test_script_attended` 4, `test_own_server` 3,
  `test_run_limits` 2, `test_example_scripts` 2, `test_manage_server` 1,
  `test_remote_ssh` 3, `test_first_chat` 1, `test_restart` 1.
- **Not run:** the whole `tests/` tree in one invocation, the website build, macOS and
  Windows, a real HPC login node, a sign-in that needs a browser.

| Phase | "Done when" (plan 16.2) | What was run | Result | Kind |
| --- | --- | --- | --- | --- |
| 1 | The triage example still fixes its bug after every merge | `python examples/sdk/triage.py`, cold start, `claude_code/claude-sonnet-5-5` | Exit 0 in 54 s; the script's own check passed; $0.22 | Live, plain request |
| 2 | `output_schema=Report` returns a `Report` whose file and line match the demo's bug; corrections over ten runs | `python examples/sdk/typed_result.py`; then the same agent and request ten times | The example passed in 40 s. Ten of ten runs returned `durations.py`, line 10, with 0 corrections in every run; about $0.05 a run after the first ($0.19) | Live, plain request |
| 2 | A schema the task cannot meet ends in `output_schema_unmet` after the retries | `e2e/test_typed_result.py` | Passed | Journey: mechanism |
| 3 | A plain request loads the skill it is relevant to, and uses the server from `McpServer.stdio` | `python examples/sdk/own_content.py`: "write up run42", naming neither | Exit 0 in 45 s; the report follows the skill's headings and its numbers come from the script's stats server; the script's own check of the numbers passed | Live, plain request |
| 3 | The script plugin is not in `GET /v1/plugins` and is in the session's composition | `e2e/test_script_own_content.py`, `tests/test_client/test_script_content.py` | Passed | Journey and contract test |
| 4 | `Barebone` answers in one model call; the request has the role as its only system text and no tools | `e2e/test_barebone.py` (reads the request the model received) | Passed | Journey: mechanism |
| 4 | The same, on a real model | `python examples/sdk/barebone.py`, `claude_code/claude-haiku-5-5` | Exit 0 in 28 s; a two-sentence answer | Live, plain request |
| 6 | `ToolPolicy(deny=[shell.tools.shell_bash])`: the request has no `shell_bash` | `e2e/test_script_settings.py` | Passed | Journey: mechanism |
| 6 | The same on a real model, and the agent says so | `python examples/sdk/settings.py` | Exit 0; the reviewer changed nothing and said it executed nothing. It gave its role as the reason, not a missing tool | Live, plain request |
| 6 | `ToolPolicy(model=None, code=All)`: the request lists `run_code` and no other tool; a plain request is solved through code | `e2e/test_script_settings.py`; `python examples/sdk/settings.py --code-mode` | Journey passed. Live: exit 0 in 36 s, a per-site table computed from the demo file | Journey: mechanism. Live, plain request |
| 6 | `fast_model=`: the session's title call is recorded on that model | `e2e/test_script_settings.py` | Passed | Journey: mechanism |
| 6 | `sandbox=False` on a server the script did not start is refused with `SettingRefused` | `e2e/test_own_server.py` | Passed, and not skipped: the fence works on this machine | Journey: mechanism |
| 10 | Each namespace's methods against the journey server | `e2e/test_manage_server.py`, `tests/test_client/test_server_namespaces.py`, `test_policy_rules.py` | Passed | Journey and contract tests |
| 11 | `Remote(Ssh(...))` against an SSH server on loopback: absent, it installs, starts, forwards and runs; present, it connects and does not stop it | `e2e/test_remote_ssh.py` against a real OpenSSH `sshd`; by hand, a real install of 0.9.7.8 from PyPI (232 s) | Passed. A real login node, second factors and a real jump host were not exercised | Journey: mechanism. Not verified live on an HPC system |
| 12 | A request for a file outside the workspace reaches the permission callback and its refusal is what the agent sees; a callback that never returns is a refusal; one callback missing is a `TypeError` | `e2e/test_script_attended.py`, `tests/test_client/test_attended.py` | Passed | Journey and contract test |
| 12 | The same on a real model | `python examples/sdk/attended.py` | Exit 0 in 49 s; the agent reported that the copy outside its folder was declined, quoted the script's reason, and did not try another route | Live, plain request |

### Where the code contradicted the plan

| Plan | Code | What was done |
| --- | --- | --- |
| 8.2: error wording like Pydantic's | The server validates against JSON Schema | Messages are JSON Schema's ("'forty' is not of type 'integer'") |
| 8.2: one failure code | A value can fit the schema and still be refused by the Python type | Two client codes beside `output_schema_unmet`: `output_invalid` and `output_missing` |
| 5.6: a generated module for a script's subagents | The server imports no Python from a script | A data form, `ai.iowarp.clio/subagents/<id>.json` |
| 5.5: `cwd` for a stdio server | `plugins/servers.py::server_declarations` ignores it | Not offered |
| 5.5: a per-server call timeout | Two packages added one each (`timeout_s`, `call_timeout_s`) | Merged into one manifest key, `servers.<name>.timeout_s`, with `.tools.<tool>.timeout_s` |
| 3.4: core's injections do not fire without `core` | The first build kept the ones that say something was cut or changed | Removed on the lead's word: an injection belongs to its plugin, so none of core's fire. An agent without `core` that has tools is told nothing when a long tool result is cut |
| 3.5: conversation mode adds plugins to any agent | It would give `Barebone` two plugins in science mode | An agent defined with no plugins gets none from the mode (accepted by the lead) |
| 9.2: a `settings` block per session | No route changes it after creation | Fixed at creation in this wave; the third wave adds the route |
| 9.3: a session's `allow` | The server's own `deny` in `tools.permissions` | A server denial holds; a session cannot lift it |
| 9.7: telemetry headers in configuration | No config key holds them | They travel as `OTEL_EXPORTER_OTLP_HEADERS`, which the agent's commands can read until the sandbox phase |
| 11.4: a development build over SSH | The server deploys one from source | The SDK refuses, as the plan says |
| 11.5: `Local` and `Ssh` both implement the launcher protocol | `Local`'s steps map to it but go through other code | `Ssh` implements it; no adapter was written for `Local` that nothing would call |
| 7.1: a script continues a conversation started in the app by forking it | A fork of an attended conversation is attended too | The refusal (`SessionAttended`) says to continue in the app or start a new session; with `attended=` the script may continue it |
| 7.8: a question waits for its answer | `ask_user` returns at once, so the turn can end first | The run follows the turn the answer starts, so `result.text` is the reply to the answer |
| 7.8: a plan's review reaches the callbacks | The review is posted after the turn completes | An attended plan run ends with the plan |
| 12: `PUT /v1/policies` for one rule | It replaces the whole list | `POST /v1/policies` and `DELETE /v1/policies/{id}`. An added deny goes above every rule and an added allow or ask below (accepted by the lead) |

### Effects outside the SDK

- **Trust.** An unattended run trusts each plugin its agent needs, one by one, and records
  each; before, it trusted only the agent's own marketplace (accepted by the lead: the
  trust comes from the person naming it in their code).
- **`Barebone` sends its role** as the system prompt; it sent none. A subclass with
  `role = ""` sends none. `bare` is removed; a stored spec that carries it still loads.
- **A Stop before the model is reached** settles as `cancelled` with
  `execution_cancellation="turn_boundary"`; the old error code
  `turn_cancelled_during_prologue` is in `details.reason` only.
- **A message stopped before it was read** is withdrawn by the person's next message and
  is never seen by the model.
- **`servers.<name>.timeout_s`** is new for a plugin's MCP server; an agent's MCP calls had
  no time limit in the server before.
- **`serve.py::ensure_server`** waits up to the start timeout for a managed server that is
  still starting; it used to stop one that did not answer for about 3 seconds.
- **`gact/native_storage.py::download`** compared its arguments without `site` and
  `destination_path`, so a download without a site was refused. Fixed.
- **`fleet_settings.py::model_route`** ignored the running provider's configured address.
  Fixed.
- **`plugins/local_export.py`** now writes `without`; an exported agent used to regain the
  default plugins.

### Fixes between the waves

- A Stop during a turn's preparation now settles, and a stopped message is no longer run
  with the next one (`gact/turn_finalize.py`, `conversations.py`, `turn_runner.py`,
  `session_input.py`). The client's workaround is removed.
- `result.text` is the final answer; `result.transcript_text` is everything said.
- An in-process server logs to a file. Text that clio-core's native code prints at
  interpreter exit still reaches the script's stderr.
- The client's "is a server there?" check allowed 2 seconds; a busy server now gets 30.

### Left for the third wave

Client defects: `ClioClient.session(id=...)` continues an attended conversation;
`attended=` on an unattended session is refused after the session was changed; `retry()`
straight after a run can be refused with `session_busy`; raw transport errors from
`Local` and `Remote(url)`; `connect()` prints its own line and takes no workspace;
`without = ["guide"]` silently keeps `guide`; a plugin of the same name from another
marketplace is silently dropped; a misspelled tool name in a policy shows only in the
server log; a `traceparent` on a message (S14) and `result.trace_id`;
`retry(timeout=)`; `CLIO_LAUNCH_SETTINGS` missing from the environment reference; a
top-level optional string written as `null` on `claude_code`.

Server defects: session import accepts reserved metadata unchecked; a refused tool call
reaches the agent as a traceback; an unattended plan run may keep replanning; a script's
answer is recorded as `human`; deleting a session leaves its schedules; a download
started outside a turn blocks deleting its conversation; `AgentInfo.title` is empty; a
client registered without a pid is never dropped; `end_timeout_stop` leaves the stop
token set and `cancel_attempts` is never written; `mcp.yaml`'s `timeout` has no reader; a
server's detached document download outlives its stop.

`result.changes` lists only what the file tools wrote. The lead refused a git comparison
and asked for change tracking on artifacts (a content hash for small files, a metadata
hash for large ones); an agent is finding where that drifted.

### Release steps still owed

- Raise `min_clio_version` in the marketplace's `ai.iowarp.clio/marketplace.json` (now
  0.9.7) to the CLIO release that carries this work, before the marketplace commit reaches
  `main`: an older CLIO refuses the new `BareboneAgent`.
- Raise `DEFAULT_MARKETPLACE_COMMIT` to that marketplace commit in the same release.
- `CHANGELOG.md`: agents may drop `core`; `bare` is removed; `Barebone` sends its role.
- gact-tui: `GET /v1/settings/runtime` can return the source `launch`, and a child's model
  choice the source `script`.

