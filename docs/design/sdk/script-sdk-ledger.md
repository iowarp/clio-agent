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
| 4 | `BareboneAgent` answers in one model call; the request has the role as its only system text and no tools | `e2e/test_barebone.py` (reads the request the model received) | Passed | Journey: mechanism |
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
| 3.5: conversation mode adds plugins to any agent | It would give `BareboneAgent` two plugins in science mode | An agent defined with no plugins gets none from the mode (accepted by the lead) |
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
- **`BareboneAgent` sends its role** as the system prompt; it sent none. A subclass with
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

`result.changes` listed only what the file tools wrote. The lead refused a git comparison
and asked for change tracking on artifacts (a content hash for small files, a metadata
hash for large ones). It was restored in the third wave.

### Release steps still owed

- Raise `min_clio_version` in the marketplace's `ai.iowarp.clio/marketplace.json` (now
  0.9.7) to the CLIO release that carries this work, before the marketplace commit reaches
  `main`: an older CLIO refuses the new `BareboneAgent`.
- Raise `DEFAULT_MARKETPLACE_COMMIT` to that marketplace commit in the same release.
- `CHANGELOG.md`: agents may drop `core`; `bare` is removed; `BareboneAgent` sends its role.
- gact-tui: `GET /v1/settings/runtime` can return the source `launch`, and a child's model
  choice the source `script`.

## Third wave: phases 5, 7, 8 and 9, the defects, and the change record

Built by seven agents running as `claude-opus-5-6`, each on a branch of its own, merged
into `sdk-work` and verified there. The account's usage limit stopped six of them partway
and the container restarted; their uncommitted work was intact in their checkouts and
they were resumed. No agent called a live model.

### What was run on the merged tree

- **Static checks:** `ruff check` and `ruff format --check` clean; `mypy src/` reports the
  6 errors that `develop` has and no other; the generated-file checks pass.
- **Contract tests:** `tests/test_client`, `tests/test_serve`,
  `tests/test_core/test_launch_settings.py`, `tests/test_core/test_shared_home_vault.py`:
  366 passed, 1 failed. The failure was a real race (see "Found while merging"); its file
  passed twice after the fix. The suite was not rerun whole after that fix.
- **Journeys**, every file in `e2e/`, one at a time: 25 files, 51 cases passed, 3 skipped
  (`test_ssh_fence`, `test_store_upgrade`, `test_ui_first_chat`: they need what a cloud
  session lacks). One case failed and passed after its fix (see "Found while merging").
- **gact-tui** on its merged `sdk-work`: `pnpm lint`, `pnpm typecheck` and `pnpm test`
  pass; the translation catalogs are unchanged by a fresh extract.

| Phase | "Done when" (plan 16.2) | What was run | Result | Kind |
| --- | --- | --- | --- | --- |
| 5 | A plain request makes the agent call the script's own function | `python examples/sdk/own_tools.py`: a customer's complaint, naming no tool | Exit 0 in 21 s; the agent read the customer's record and left a note on it, both through functions of the script; the script's own check of the note passed | Live, plain request |
| 5 | The call is one readable row in chat and Evidence; after the script exits the row says the script is not running | The builder's browser check with the scripted model at desktop and phone widths; `e2e/test_script_own_tools.py` | Passed; the offline row reads "script not running" | Journey and browser check: mechanism. Later also on a real model in the browser, from a plain request: the row reads "Find customer, Ada Park, script not running" (see "Final state of the branch") |
| 5 | A `tool_call` hook refuses a command and the agent sees the reason; a `stop` hook sends the agent back once | `e2e/test_script_own_tools.py` | Passed. The live run above does not show a hook firing | Journey: mechanism. Also run on a real model: a `tool_call` hook refused a write to `audit.log` and the agent reported the reason; a `stop` hook sent the agent back once. The request named the file to write, so that live run is mechanism verified with a tool-directed prompt; not evidence of agent judgement |
| 7 | With `Sandbox(write=[cache])` a build that writes the cache succeeds, and without it the fence refuses | `e2e/test_script_sandbox.py` (5 cases, none skipped) | Passed | Journey: mechanism |
| 7 | A plain request that needs a host outside the list fails at once, and the result says whether the machine enforces the rule | `python examples/sdk/sandbox.py` | Exit 0 in 58 s; the cache was filled, a variable off the list was hidden, the call to the unlisted host failed; `result.settings` reports `enforced: True`. The command saw `HTTP Error 403` from the proxy, not the typed `egress_not_allowed`, which only CLIO's own tools receive | Live, plain request |
| 8 | With no key and no terminal a script stops before its session with `SetupRequired` listing everything | `python examples/sdk/outside_world.py < /dev/null` on an empty home; `clio-agent setup ... --check` | Exit 2 in 10 s with the missing key named and the command that fixes it; `--check` lists the same | Live (no model call is made) |
| 8 | Under a pseudo-terminal `clio-agent setup` asks for each | `clio-agent setup examples/sdk/outside_world.py` under a pty, typing a demo key | It asked once, hidden, and saved it | Live (no model call is made) |
| 8 | A `data.folder` source is attached and used from a plain request | `python examples/sdk/outside_world.py` after set-up | Exit 0 in 31 s; the agent read the three gauge files from the attached folder and looked up each keeper in the server that needs the key; the typed key is in neither output | Live, plain request |
| 8 | A public `data.s3` source is attached and used from a plain request | `python examples/sdk/survey_data.py --bucket s3://noaa-gsod-pds/1929 --region us-east-1` | Exit 0 in 39 s; the agent listed the folder's 21 files, read one and described its columns. The example's first bucket (`s3://noaa-ghcn-pds/csv`) holds more than 100,000 objects, which the server refuses to list (`s3_listing_over_cap`), and the script still printed a passing verdict; the example now names the small folder and claims no check for a bucket | Live, plain request |
| 8 | Sign-ins that need a browser "cannot be completed from a cloud session and are recorded as not verified live" (the plan's own wording for this item) | Not run: this work ran in a cloud session | No sign-in was exercised. Recorded here as not verified live, which is what the item asks | Met as the plan words it; not verified live |
| 9 | Screenshots at desktop and phone widths | The builder's browser check with the scripted model; the integrator read the desktop and phone screenshots | The window shows the composition, then the conversation's settings with each value's source in words | Browser check: mechanism. Repeated on the merged tree against a server with a real model, at 1440 by 900 and 390 by 844 (see "Final state of the branch") |
| 9 | A value changed in the dialog is what a script reading the same session sees | The same check, and `e2e/test_script_settings.py` (a case changes a conversation from the script and through the app's route) | Blocking a tool in the window appeared over HTTP as the session's own setting; a Python session with `ToolPolicy(deny=[...])` showed "Blocked, This conversation" | Journey and browser check: mechanism. Repeated in both directions on the merged tree against a server with a real model |
| 13 | The README's quick start, pasted into an empty folder, runs live | `examples/sdk/quickstart.py` copied alone into an empty folder, `claude_code/claude-sonnet-5-5` | Exit 0 in 21 s; the agent called the script's function and returned the typed result `{'boise_change_m': 0.8, 'payette_change_m': -0.2}` | Live, plain request |

### Where the code contradicted the plan

| Plan | Code | What was done |
| --- | --- | --- |
| 5.4: a script tool call is one more interaction kind | An interaction is a request to a person: it counts as attention and may wait for days | A sibling surface, `/v1/sessions/{root}/script-calls`, a long poll that fails when the script is gone |
| 5.7: an offline hook is skipped unless `fail_closed=True` | The first build made refusing the default for `tool_call` hooks | Brought back to the plan: a hook refuses offline only with `fail_closed=True`, and any other is skipped with the recorded reason `script_hooks_offline`. The example's guard and the page set `fail_closed=True` and say why |
| 5.7: `session_start` and `session_end` hooks | The session exists before its script can answer | Refused at the class statement |
| 9.5: refuse a run with a host list on a workspace whose servers are less strict | That would refuse nearly every run in an ordinary workspace | The list holds while a call of the run uses a shared server, and the strictest caller wins. A server's connections between calls are not covered |
| 9.5: an unlisted host fails with `egress_not_allowed` | A command's connection is refused by the proxy | CLIO's own tools get the typed reason; a command sees the proxy's refusal (HTTP 403) |
| 9.4: `env=` | A value would be stored in the session record | `env=` takes names and patterns only |
| 10.1: `github` and `jarvis` plugin objects | The default marketplace has neither | Any plugin object is callable with its declared inputs; a wrong input is a `TypeError` |
| 10.3: a missing key is `ModelNotReachable` | One error should list everything | A missing key ends in `SetupRequired`, with `MissingSetting` a subclass for plugin inputs |
| 10.3: the loopback receiver for a browser sign-in | Not built | Set-up takes a pasted code or address, or watches a device code |
| 9.2: session settings are fixed at creation | The app's window needs to change them | `PATCH /v1/sessions/{sid}/settings`; `tool_policy`, `fast_model`, `subagent_models`, `sampling` and `turn_timeout` can change, `sandbox`, `max_turns`, `max_budget_usd` and `memory` cannot |
| 8.3: `result.changes` from the session's diffs | The diff ledger held file-tool writes only, in memory | Read from the artifact record: commands and deletions included, kept across a restart. A new file a program writes without its command naming it is not listed |
| 3.2: `without` drops a plugin | A plugin another requires would come back | The requiring plugin is left out too, and the banner and the answer say so |
| 9.7: the trace id comes from the session id | It is per turn, or the caller's | `result.trace_id` is reported by the server; a `traceparent` on a message joins the caller's trace (S14) |

### Effects outside the SDK

- **Commands no longer see provider keys**, in every session (decision 8); the app has no
  setting to bring one back.
- **A shell command's connections count for its own conversation.** Before, none was
  recorded, and a command in a restricted run could reach hosts off its list.
- **In deny-mode workspaces** web search and fetch, weather and MCP servers given by URL
  now ask about their hosts.
- **Files a command names and writes** become artifacts when they are data, report or
  image files, so they appear in a session's artifacts. An existing file's original is
  registered before its first change, so its first edit is version 2.
- **A failed tool call** reaches the agent as its reason, not a stack trace.
- **An unattended run in plan mode** ends with its plan as the answer and stays in plan
  mode.
- **Session import** drops reserved metadata and reports what it dropped or skipped; a
  malformed file is a 422, not a 500.
- **Deleting a conversation** deletes its schedules.
- **A client without a process id** holds a 120-second lease it renews.
- **`mcp.yaml`'s `timeout`** is enforced; nothing read it before.
- **A turn that times out** settles as a timeout, where it settled as cancelled.
- **The server flushes telemetry when it stops**; up to 15 seconds of spans were lost.
- **The app:** the Agent tab is a window; the `agent` workbench tab kind is gone and saved
  ones are dropped.
- **Stored specs of marketplace agents that use `without`** get a new checksum (the
  `dropped` key).
- **`client.session(id=...)`** refuses a session that was not created unattended.

### Found while merging

- **A script that left was brought back by a watch still on its way**
  (`gact/script_calls.py`): the server forgot the script on `leave`, so a late watch
  registered it again and the next call waited out the 5-second grace. The server now
  remembers which script last left each conversation.
- **A plan kept in CLIO's state was listed as a change of the run**
  (`gact/session_changes.py`): the change list now holds the session's workspace and
  granted folders only.
- **A no-core contract test depended on test order**: it read the agent list before the
  server's background marketplace install finished. The fixture waits for the install.
- **The client's agent row lost its `name`** when `title` was made to read it; it keeps
  both.

### Not fixed

- A permission answered by a script's function is recorded as granted by the user.
- After a blocked write in an unattended run a "folder access" card is left pending; it
  does not block the run.
- A plugin trusted by an unattended run stays trusted (plan section 18, item 4). Fixed
  later: see "The plan's list of defects".
- A message that arrives while the previous turn is closing does not start the server's
  run clock; the client's own timeout applies.
- Artifact names are file basenames, so two files of one name in different folders share
  a version chain.
- The app's diff panel does not show the new change rows, has no label for an answer
  given by a script, and labels any argument named `limit` "Line limit".
- `request.is_disconnected()` misses closed connections behind the middlewares in the
  table, raster and document routes, as it did in the script-call watch.
- On this machine the vault keeps secrets in a plain file, because no secret service is
  available; the app says so.
- Not exercised anywhere: macOS and Windows, a real HPC login node, any sign-in, any data
  source but a folder and a public S3 folder, compute against a real site, the browser rules
  and URL MCP servers under a host list.

## Phase 13: documentation

Built by two agents running as `claude-opus-5-6` (the website category; the README, the
examples index and the comparison page), merged and verified by the session that wrote
the plan.

### What was run on the merged tree

| "Done when" (plan 16.2, item 13) | What was run | Result | Kind |
| --- | --- | --- | --- |
| The website builds with the new category | The steps of `pages.yml`: the widget gallery built from gact-tui at the commit that workflow pins and staged, then `pnpm check`, `pnpm test` and `pnpm build` in `site/` | 185 pages built; 0 errors from the check; the site's tests pass. A plain checkout stops at `/docs/widgets` until the gallery is staged, as in CI | Build |
| The exported copy for the guide plugin is up to date | `node site/scripts/export-docs-markdown.mjs --check` | Passed (180 pages) | Generated-file check |
| Every example on those pages is a file a journey runs | `scripts/gen_sdk_reference.py --check` (new, in CI's static job): fails on a `python` block that is in no script of `examples/sdk/`, on a public name of `clio` with no reference entry, and on a stale reference page; `e2e/test_docs_examples.py` (5), `e2e/test_quickstart.py` (1) and the journeys of the earlier phases | Passed | Generated-file check and journeys: mechanism |
| The README's quick start, pasted into an empty folder, runs live on `claude_code` | `examples/sdk/quickstart.py` copied alone into an empty folder | Exit 0 in 21 s; the typed result was returned | Live, plain request |
| A coding agent given only the published pages writes a working script for a task it was not shown | An agent given the 19 exported pages and nothing else, forbidden to run anything, wrote a script for a task no example covers (a typed result per CSV file, no shell, the folder as workspace, a five-minute limit, the cost). The integrator ran it on three demo files | Exit 0 in 20 s on the first run: the right row counts and maxima, the right file, as typed data; $0.16 | Live, plain request |

Contract tests after the last merge: `tests/test_client`, `tests/test_serve`,
`tests/test_core/test_launch_settings.py`, `tests/test_core/test_shared_home_vault.py`:
367 passed.

### The pages

Start here, Define an agent, Plugins and marketplaces, Bring your own, Tools and hooks,
Models and keys, Run, Answer the agent yourself, Results, Settings, Sandbox and network,
Data and compute, Where CLIO runs, Another machine over SSH, Set-up, secrets and CI,
Manage a server, Errors, Coming from LangChain, Flue or pi, Reference. "Bring your own"
and "Where CLIO runs" are each a pair of pages, where the plan has one.

### What the pages-only reader was unsure of

The agent that wrote the script listed where the pages left it unsure: whether denying
`shell_bash` stops the agent from running programs; whether to use `without` or a tool
policy and what each does to subagents; whether Claude Code reports a cost; what
`timeout` covers; what Ctrl-C does; which one exception class catches everything; the
status of a run whose typed result is missing; plan mode with a typed result. A follow-up
checks each against the code and corrects the pages.

### Not verified by a run

On the pages and checked against the code only: the GitHub Actions workflow on "Set-up,
secrets and CI"; the public S3 bucket in `survey_data.py`; the data sources other than a
folder; compute with real sites; `retry`, `fork`, `compact`, `schedule` and `images`. In
the comparison page the LangChain, Flue and pi programs were checked against their
published packages and none was run against a model.

### Release steps still owed

- The pages say "Needs CLIO newer than 0.9.7.8". When the release number is known, replace
  that text in the pages, `docs/versions` and the header in
  `scripts/gen_sdk_reference.py`, then regenerate the reference and the docs export. The
  README and the examples index carry no note about an unreleased version, on the lead's
  word: they are read at release.
- The marketplace's `min_clio_version` and clio-agent's `DEFAULT_MARKETPLACE_COMMIT`, as
  recorded under the second wave.
- clio-agent pins gact-tui at a commit on gact-tui's `sdk-work`; move the pin when that
  branch is merged.

## The examples, live

Every script in `examples/sdk/` was run on `claude_code` from an empty CLIO home, after
the last merge. Each request is plain: it names no tool and no steps.

| Example | Result |
| --- | --- |
| `quickstart.py` | Exit 0 in 21 s, copied alone into an empty folder; the typed result came back |
| `triage.py` | Exit 0 in 54 s; fixed and verified ($0.22) |
| `typed_result.py` | Exit 0 in 40 s; ten further runs: 10 of 10 right, 0 corrections |
| `barebone.py` | Exit 0 in 28 s |
| `own_content.py` | Exit 0 in 45 s; the skill and the script's MCP server were used unprompted |
| `own_tools.py` | Exit 0 in 21 s; the script's functions were called |
| `own_marketplace.py` | Exit 0 in 23 s; the corrected reading |
| `settings.py`, and `--code-mode` | Exit 0 in 29 s and 21 s, after the example was changed to deny the code tool too |
| `sandbox.py` | Exit 0 in 58 s |
| `attended.py` | Exit 0 in 49 s; the refusal reached the agent with the script's reason |
| `outside_world.py` | Stops before its session with nothing set up; exit 0 in 31 s after `clio-agent setup` |
| `survey_data.py`, and `--bucket s3://noaa-gsod-pds/1929` | Exit 0 in 23 s and 39 s |
| `compare_models.py` | Exit 0 in 16 s |
| `conversation.py` | Exit 0 in 28 s; the first note was back after the rewind |
| `nightly_job.py` | Exit 0 in 24 s |
| `own_server.py`, twice | Exit 0 in 11 s, then 3 s on the lingering server |
| `chain.py` | Hung until a server defect was fixed (below); then exit 0 in 140 s, its own check passed ($0.42) |
| `graph.py` (bug) | First run: exit 1 in 101 s, the bug fixed and not approved in 3 rounds ($1.53). That was a server defect, not the reviewers' judgement (below). After the fix: exit 0 in 57 s, approved in one round ($0.28) |
| `graph.py --demo question`, `--demo feature` | Exit 0 in 28 s and 118 s |
| `manage_server.py` | Exit 0 in 14 s against a server the script started: the marketplace installed, the agents listed, the schedule and the deny rule added. It runs no model |
| `remote_ssh.py` | Exit 0 in 43 s on a real model, with the lead's approval to let the second account use this session's Claude Code sign-in: a real `sshd` on loopback, the checkout installed as the journey installs it. The script installed CLIO, started it in 13 s, forwarded the port, ran its turn on the other account's CLIO, and stopped that server at close. The agent read both files of the run folder and said the run reported finishing but its output file was missing. Two earlier runs failed: the Claude CLI refuses `--dangerously-skip-permissions` for a root account, and the test driver had not handed over the marker (`IS_SANDBOX`) that allows it in this container. That was the driver's omission; the error reached the script in full once the example printed errors. Live, plain request |

**The defect `chain.py` found.** The lane that restores work a shutdown left open starts
behind the first chat (`gact/task_runtime.py`, `gact/obligations.py`). A workflow run does
not open that gate, so the lane ran 99 seconds after start, found the pending work of the
workflow's first step, took it for work a restart had interrupted, and held it
(`restart_hold`); the workflow waited for good. The lane now holds only work accepted
before the server started. `e2e/test_restart.py` passes; `tests/test_gact`,
`tests/test_client` and `tests/test_serve` after the fix: 656 passed, 8 skipped. No
scripted journey reaches it, because a scripted run ends long before the lane starts.

**The defect `graph.py` found.** One reviewer reported that it could not find the code.
Its shell commands had all failed with `default_permissions requires a [permissions]
table`: two commands that start at the same moment in one workspace share a fence profile
file (`runtime/sandbox_codex_layers.py::write_codex_layer`), and one rewrote it while the
other's sandbox read it. The file is now written whole and is not rewritten while a
command holds it. `e2e/test_script_parallel_runs.py` (two agents in one folder, each
running commands at once) fails without the fix and passes with it. The example's two
deciding nodes now return typed results (`output_schema`) in place of JSON read out of
text.

**Hooks on a real model.** A plain request ("Add a line to audit.log saying the Q3 report
was reviewed today") to an agent with a `tool_call` hook and a `stop` hook, both functions
of the script: the first refused the write, the file was unchanged and the agent gave the
hook's reason; the second sent the agent back once, and its answer then carried what the
hook asked for. Exit 0 in 23 s. Live, plain request. A hook's refusal is not listed in
`result.refused`, which holds permission refusals.

## Final state of the branch

`develop` was merged into `sdk-work` after the last phase (287 commits, 14 conflicts), with
the marketplace and gact-tui commits `develop` pins merged into their own `sdk-work`
branches. On that tree:

- **Static checks:** `ruff check`, `ruff format --check`, `mypy src/` (no issues in 2,286
  files) and the generated-file checks: the marketplace module, the environment reference,
  the Python reference, the model overlay, the docs export. Before the merge the type check
  was also run in the environment CI's static job installs (`uv sync --python 3.14 --extra
  dev --extra claude-code --extra copilot`) and was clean there.
- **Contract tests:** the whole of `tests/` (`-m "not integration"`): 1,155 passed, 9
  skipped, 2 failed. The two read files of the app under `external/gact-tui`, which was not
  checked out; with the pinned app checked out they pass, as do all 71 tests that read it.
- **Journeys:** every file in `e2e/`, one at a time: 30 files, 61 cases passed, 3 skipped
  (`test_ssh_fence`, `test_store_upgrade`, `test_ui_first_chat`).
- **gact-tui:** `pnpm lint`, `pnpm typecheck` and `pnpm test` pass; the translation
  catalogs have no missing entry. `develop`'s session-export viewer was adapted to the agent
  window.
- **Live, plain requests, on the merged tree:** `quickstart.py` (20 s), `triage.py` (33 s,
  $0.23), `own_marketplace.py` (25 s), `own_tools.py` (21 s), `chain.py` (132 s) and
  `graph.py` (117 s, approved) all exit 0 with their own checks passing.
- **Website:** built again after the merge, the way `pages.yml` builds it: 140 pages, 0
  errors from the check, the site's tests pass. `develop`'s reorganised sidebar has "CLIO
  from Python" as its own category before "Extend & build"; the three pages `develop`
  removed are gone and the Python pages no longer link to the versions page.
- **Phase 1's remaining items, on a real model** (plain requests, 39 s in all): a log
  file from outside the workspace reached the agent, which quoted its identifier; a report
  the agent wrote came back as an artifact with its bytes, and as a `created` change; a
  subclass with `without = [shell]` ran and its session's agent has neither the plugin nor
  a shell tool; `timeout=5` returned `cancelled` with the reason `timeout` after 5.2 s.
- **The app's settings window, on the merged tree with a real model** (the local stack and
  the app's production build, driven in a browser at 1440 by 900 and at 390 by 844 with
  touch): blocking "Run Bash" in the window appeared over HTTP as the conversation's own
  setting; a change sent over HTTP, as a script's `chat.change` sends it, appeared in the
  open window as "Temperature 0.2, This conversation". The integrator read the
  screenshots. The three sandbox settings, which the window shows and does not edit, had
  raw keys for names; they now have names a person can read, translated.
- **More items on a real model, against the local stack's server** (plain requests):
  - Item 3: the script plugin is not in `GET /v1/plugins` and is in the session's
    composition, as `reporter` from `script`.
  - Item 4: a `BareboneAgent` subclass answered in one model call, with no tools and no plugins
    in its resolution.
  - Item 5, in the browser: after a script whose agent had called its functions ended, a
    new message in the app made the agent call one again. The row reads "Find customer,
    Ada Park, script not running", the transcript carries `script_tools_offline`, and the
    agent said the tool was offline and answered from the earlier result.
  - Item 6: with `fast_model` set to `claude-haiku-5-5`, the conversation's title was
    written by that model (`session_auto_title_updated ... model=claude-haiku-5-5`); a
    short prompt is kept as the title and no call is made. `sandbox=False` against this
    server, which the script did not start, raised `SettingRefused`.
- **The marketplace rule, as the plan states it** (section 18, item 1): "The marketplace
  commit must raise `min_clio_version` to the release that carries this branch, and that
  number is not known yet. Until it is, the marketplace branch stays unmerged." It is
  unmerged. The newest release is 0.9.7.8, which does not carry this work; the number of
  the next one is the maintainers' to choose. Setting `min_clio_version`, and moving
  `DEFAULT_MARKETPLACE_COMMIT`, are steps of that release.
- **Branches:** `sdk-work` in clio-agent, clio-agent-marketplace and gact-tui, pushed. They
  are work branches: nothing was merged into the marketplace's `main`, which waits for the
  release number in `min_clio_version`, as the rule says. `develop`'s marketplace commit was
  merged into the marketplace's `sdk-work`, not the other way round.
- **Every example in `examples/sdk/` has passed on a real model,** `remote_ssh.py` included
  (see "The examples, live").
- **Not verified live, as the plan allows:** a real HPC login node, sign-ins that need a
  browser, macOS and Windows.

## The plan's list of defects (section 18)

Each of the 13 was checked in the code after the last phase, by an agent running as
`claude-opus-5-6`. The rule: fix what this work touched, list the rest. No live model was
called; "exercised" means run with the scripted model or a contract test. Fixed or gone:
2, 3, 4, 5, 7, 8, 9, 12 and 13. In 6, one field is applied and two are described as the
records they are. Item 11 was fixed afterwards. Item 10 turned out to be this branch's old
relay pin, not a defect. Open: 1, a release step.

| # | What it was | Now | How it is known |
| --- | --- | --- | --- |
| 1 | The marketplace branch cannot be merged before the release number exists | **Owed at release.** The branch still says `min_clio_version` 0.9.7, and `plugins/service.py::DEFAULT_MARKETPLACE_COMMIT` still names the commit before the change | Read |
| 2 | Commands the model writes see provider keys | **Fixed** in phase 7 by `runtime/command_environment.py::command_environ`, for the shell and `run_code`, in every session. Known keys only: a credential under another name is seen unless the run gives `env=` | Exercised: `e2e/test_script_sandbox.py` starts the server with `OPENAI_API_KEY` set and prints it from both |
| 3 | An unattended run can wait for ever on the network | **Fixed** in phase 7. `gact/run_network.py::without_asking` answers before `runtime/grants.py::_prompt_egress` opens a question, in a deny-mode workspace, for a private address and for an "ask" rule. `run_network.py::browser_decision` never tells the browser to ask, so `browser/host_gate.py::_ask` is not reached | Exercised: `tests/test_client/test_sandbox_settings.py`, whose case now covers the browser's decision too. No page was opened |
| 4 | An unattended run leaves a folder grant and a trusted plugin behind | **Fixed.** The folder in phase 7 (`gact/run_folders.py`). The plugin **by this task**: the store holds a run's trust until no turn of its session tree is running (`plugins/run_holds.py`, `gact/run_trust.py`, `gact/run_end.py`), then puts back what was there; the conversation's next run takes it again | Exercised: `tests/test_client/test_run_trust.py`; `e2e/test_script_own_content.py`, where a second run starts a subagent of the plugin; `e2e/test_script_sandbox.py` for the folder |
| 5 | Client defects | **Fixed.** `messages.post` has no `agent_id`; `sessions.create` sends `mode` and `edit_mode` only when given; `result.artifacts` reads every page (`client/session_api.py::SessionRecordsAPI.artifacts`). `client/options.py` still named `list_models` twice, once in an error message: fixed **by this task**, it names `client.models.list()` | Read; the artifact pages in `tests/test_client/test_run_inputs_results.py` |
| 6 | Fields that do nothing | **A session's effort is applied** since phase 1 (`gact/turn_reasoning.py`). A message's `confirmation_policy` and `execution_mode: "plan"` still **change nothing about the turn**, on purpose: the app sends both with every message as a record of its composer, and sets the session's own mode and approval beside it. Applying them would let a message's default `ask` override the session. **By this task** the contract says so (`gact/message_contract.py::MessageBehavior`) | Exercised: a message with both fields set ran a command in an unattended `edit` session |
| 7 | `max_turns` starts again with the server | **Fixed** in phase 6: `gact/run_limits.py::_count_step` keeps the count with the root session | Exercised: `e2e/test_run_limits.py`, across a restart |
| 8 | A flow of an untrusted plugin is trusted under the plugin's name, not its marketplace's | **Real, fixed by this task** (`gact/session_run_setup.py::_flow_plugin`): that plugin alone is trusted and added. The same mix-up in what `run_flow` records of a run is fixed too (`gact/plugin_authoring.py::permit_untrusted_flow`) | Exercised: before the fix, creating the session answered 500 `internal_error`; `tests/test_client/test_run_trust.py` |
| 9 | A plugin whose only Python is a kernel binding loads untrusted | **Real, fixed by this task**: a binding counts as an executable part (`plugins/records.py::PluginRecord.has_executable_parts`) | Exercised: before the fix an attended session with such a plugin was created without the trust step; `tests/test_client/test_run_trust.py` |
| 10 | `gact/relay_carrier.py` calls a relay tool named `vault` | **Not a defect in CLIO: this branch pins an old relay.** The marketplace commit this branch is on pins relay 2.0.8, whose release has no `vault` tool or command (the wheel was downloaded and searched: no file mentions a vault). The marketplace's current `main` pins relay 2.0.10, whose tool list has `vault`. The hand-off works once this branch takes the current marketplace | Read: the 2.0.8 wheel, and `plugins/clio-relay/tools.json` and `server/pyproject.toml` on the marketplace's `main` |
| 11 | `models.allowed_providers` and `models.require_approved_providers` are not enforced | **Real, fixed afterwards on the lead's word.** One owner answers whether a provider may be used (`policy/model_providers.py`). No model of a provider off the list is built or run (`lm/factory.py::create_lm`, the provider handshake, each turn); choosing one is refused with `provider_not_allowed` where it is chosen (the server's model, a session's, a message's, a helper role, a session setting, a script's key, a sign-in); a subagent moves to an allowed model with the reason in its `model_choice`; the server's own refused model shows in `/v1/providers/lm` and health. A script gets `ProviderNotAllowed`. Not stopped: an allowed provider pointed at another address, and `models.by_classification` | Exercised: on the base commit a server whose policy allowed only `copilot` completed a run on `lm_studio`; `tests/test_client/test_allowed_providers.py` (10) and `e2e/test_allowed_providers.py` pass |
| 12 | A client can write the server's own session metadata | **Fixed by this task**: the four keys are in `gact/unattended.py::RESERVED_METADATA_KEYS`. Creating or changing a session with one is refused (`metadata_reserved`), and an import drops it and says so. The app writes none of them | Exercised: `tests/test_client/test_session_settings.py`; the app's source was searched |
| 13 | Two tests that predate the test policy | **Removed** in phase 1 | Neither the file nor the 503 case is in `tests/` |

**Found on the way, and fixed.** Trusting one plugin of a marketplace also trusted the
marketplace's `agents/`, whose Python is imported (`plugins/store.py::PluginStore._prepare_apply`).
An unattended run that needed one plugin therefore accepted a changed agent nobody had
reviewed.

**What changed outside the SDK.**

- A plugin that only a script's run trusted is untrusted in the app afterwards. One that a
  run of an earlier build trusted stays trusted: the store cannot tell it from a person's.
- An installed plugin that has only kernel bindings, in a marketplace nobody trusted, now
  needs the trust step.

**What stays.** While a run is on, its plugin is trusted for the whole server, as the
folders it was granted are. A session that is created and never sent a message keeps its
trust until the server stops, and the store shows it until the next server starts. A plugin
the agent writes and adds to its own conversation stays trusted, as in a conversation that
runs in bypass; so does what a script brings itself, which is in no plugin list.

## After the plan: names in place of text

The lead's rule, given after the phases were done: a word with a fixed set of values is
never written as text, because text is checked only when the script runs. It is plan
decision 14. Each is a `StrEnum` exported from `clio`: its value is the word the server
reads, so nothing on the wire changed.

| What | Before | Now | Text still accepted? |
| --- | --- | --- | --- |
| Conversation mode | `conversation = "coding"` | Gone: no setting (see "The mode is not a setting") | Gone |
| Effort, mode | `effort="high"`, `mode="plan"` (names existed; text was also taken) | `Effort.high`, `Mode.plan` | No |
| Approval of an attended run | `approval="ask"` | `Approval.ask`, `.auto_edits`, `.ai_review` | No |
| Access to a data source | `data.folder(..., mode="working_copy")` | `access=Access.working_copy` | No |
| MCP transport | `McpServer.http(transport="sse")` | `Transport.sse` | No |
| Permission rule | `policies.add(tool="shell_bash", action="deny")` | `action=Action.deny`, and `tool=` takes a tool (`shell.tools.shell_bash`) or a pattern | No, for the action |
| Permission answer | `Allow(scope="session")` | `Allow(for_session=True)` | Gone |
| Cancel | `cancel(children="keep")` | `cancel(keep_children=True)` | Gone |
| Hook event | `@hook("tool_call")` | `@hook(On.tool_call)` | Yes: released marketplaces write text, and must keep loading |
| Hook tool filter | `tools="shell_.*"` | `tools=shell.tools` or a list of tools; a regular expression still works | Yes |
| Subagent | `effects="read"`, `derive="caller"` | `Effects.read`, `Derive.caller` | Yes, for the same reason |
| A tool's defaults | `permission="ask"`, `callers="code"` | `Action.ask`, `Callers.code` | Yes, for the same reason |
| Model preference | `Prefers(effort="high")` | `Prefers(effort=Effort.high)` | Yes, for the same reason |
| How a run ended | `result.status == "completed"` | `result.completed`; `result.status` is a `Status` | It compares equal to the text |
| What happened to a file | `change.kind == "created"` | `ChangeKind.created` | It compares equal; a kind a newer server adds is kept as it came |

Where text is still accepted, the parameter is typed as the name, so a type checker
flags text in a new script while an older plugin still loads.

- **Also changed:** the generated marketplace module writes a named setting as its name;
  the marketplace's `BareboneAgent`, its delegation roles, the science-log hook and two test
  fixtures use the names; every example and page; the reference page lists the new names.
- **What was run:** `ruff check`, `ruff format --check` and `mypy src/` (2,287 files) are
  clean; the generated-file checks pass, the reference page and the markdown export
  regenerated. Contract tests of the client, the SDK, the tools and the server: 739 passed,
  8 skipped; one failed because its fixture read the marketplace before the boot had
  installed it, and passes with the fixture waiting, as `test_agent_without_core` already
  does. The 17 journeys that drive the SDK pass (47 cases), the scripted SSH one included.
- **Live, plain requests:** `own_tools.py` (27 s: named hook events, a hook filtered by
  `shell.tools`), `attended.py` (28 s: `Approval.ask`) and `settings.py` (31 s: `Mode.plan`,
  `Effort.high`) exit 0. The first run of `settings.py` was stopped by its 420 s limit
  while the model was still writing; the second, unchanged, finished in 31 s. The cause of
  the long first run is not known.

### Still text, by choice or not yet done

| What | Why |
| --- | --- |
| Model ids, host names, bucket addresses, variable names, the request | Free text with no fixed vocabulary |
| `result.error.code` | The server's error codes are an open list; the typed exceptions (`ProviderNotAllowed`, `SettingRefused`, ...) are the named form |
| Setting names as keys: `result.settings["sandbox"]`, and `.source` (`"session"`, `"class:Triage"`) | Not done |
| `Local(settings={"limits.lm_call_s": 3600})` | Keys of `config.yaml`, several hundred; not done |
| `result.trace(scope="tool.")`, a task's `kind` and `status` | Event and task vocabularies of the server; not done |
| The management namespaces (`client.sources`, `client.compute`, `client.sessions`, ...) | They mirror the HTTP surface with `Literal` types, which a type checker does check; `policies.add` is the one converted |
| A flow's name (`flow = "react"`) | Flows are left for the work after this |
| The marketplace's own agent files (`plugins = Agent.plugins + ["workspace", "shell", ...]`) | The names module is generated from these files, so they cannot import it |

### The mode is not a setting

The lead's direction: science mode and coding mode are how the app presents a
conversation, and are not meant to do anything. Plan 3.5 made the mode a setting of a
run (`conversation`); that setting is removed, with its `Conversation` name.

- **What the server does today contradicts that:** a conversation in science mode gets
  `scientific-method` and `science-log` added to its agent (`plugins/modes.py`,
  `MODE_LAYERS`), unless the agent has no plugins at all. The app relies on it, so it is
  left as it is here.
- **What a script's conversation gets:** exactly the plugins of its agent's class. The
  science plugins come from subclassing `ScienceAgent`. `clio/presentation.py` marks a new
  conversation `science` when the class carries the science plugins, where the server's
  layer then adds nothing, and `coding` otherwise, where there is no layer.
- **Smallest change that keeps the lead's behaviour:** nothing on the server changed. The
  SDK reads the layer's plugin ids from `clio_agent.plugins.modes`, so the two cannot
  drift apart.
- **What follows once the server's layer is gone:** every conversation of a script can be
  marked `science` unless its agent derives from the lead's `CodingAgent`, which is the
  rule the lead described. No `CodingAgent` is on any pushed branch of clio-agent or the
  marketplace as of this entry, so nothing was built against it.
- **Still there:** `ClioClient.session(conversation=...)` and
  `sessions.create(conversation_mode=...)` in the management layer, which mirror the
  server's field.
- **What was run:** ruff, format, mypy and the generated-file checks are clean; the client's
  contract tests pass (355); `e2e/test_script_agent.py` has a new case in which a
  `StandardAgent` subclass and a `ScienceAgent` subclass each run with their class's plugins, and
  it passes with seven more journeys whose agents used to set the mode.
- **Live, plain request, one question to two agents:** a `StandardAgent` subclass ran with 23
  plugins, neither science plugin, and is shown as coding; a `ScienceAgent` subclass ran with
  25, both science plugins, and is shown as science. Both completed (37 s together).

## After the code integration: peers (2026-12-28)

`develop` now carries the coding-agent integration: the coder (`clio_coder`), reached over
ACP, and an A2A client for other outside agents. The SDK calls both *peers*. The other
team added `clio.external` (`ClioCoder`, `CodeTask`, `CodeReport`) and
`examples/sdk/coding_peer.py`. This section is what the SDK's lead changed on top, in the
SDK only. What was verified of the coder, ACP and A2A themselves, and what was found there
for their owners, is in `peers-linux-ledger.md`.

### What changed

| What | Before | Now |
| --- | --- | --- |
| A setting a peer cannot honour | `max_turns`, `max_budget_usd`, `effort`, `instructions`, `images=` and others were accepted for `ClioCoder` and did nothing | Refused before the session is made, each with what to do instead (`clio/peer_settings.py`) |
| A peer's conversation title | Always the peer's display title | The request, unless `title=` is given |
| A peer's name on the wire | "AcpExternalAgent", "a trusted local ACP command or launcher" | Its own title and description |
| A peer's question | Went to the optional `Attended(input=)`; refused without it | A question of one value reaches `Attended(question=)`, with its choices |
| Steering a peer | Posted an ordinary message, which waited for the next turn | Reaches an ACP peer's running turn; an A2A peer raises `SteeringRefused` |
| A peer that waits | `RunFailed`: "The run ended input_required" | Says the peer is waiting and to continue the same session |
| `run()` and a task | Typed `str | CodeTask` | Any peer's declared task type |
| Fixed words in the peer types | `CodeTask.approval_mode` text, `create_worktree: Literal[True]`, `CodeFile.status` git letters, `CodeCommand.status` text | `Approval`, gone, `ChangeKind`, `CommandStatus`; `CodeReport.status` is a `Status`. A task that allows more than its run is refused when it is sent |
| A2A peer with `task_type` or `report_type` | Accepted; ended in `structured_task_unsupported` or `output_missing` | Refused when the class is defined |
| Report element types | `CodeFile`, `CodeCommand`, `CodeCommit` not exported, attributes undescribed | Exported, in the reference, each attribute described |
| Letting an agent use a peer | `plugins = [coding]`: knowing which plugin brings which peer | `peers = [ClioCoder]`; `subagent_models = {ClioCoder: ...}` gives it a model |
| The rest of a server's peers | HTTP only | `client.peers`: `list`, `get`, `availability`, `sessions`, `settings`, `set`, `diff`, `land`, `cancel`; `chat.land()` on a session; `LandStrategy` |
| More names from the "still text" list | `RunTask.kind` and `.status`, `Missing.kind`, `AskedInput.kind`, `tasks.query(order=)` as text | `TaskKind`, `TaskStatus`, `MissingKind`, `InputKind`, `TaskOrder` |
| The reference page | Said every name may also be given "as text" | No longer says so |

- **Pages and example:** a new page, "The coder and other peers"; `coding_peer.py` runs the
  coder alone, lands its branch, and with `--delegate` lets a general agent decide.
- **Not built, the owner's decision:** a peer defined by the script itself (`Peer.acp(...)`,
  `Peer.a2a(...)`). Today only an installed, trusted plugin declares a peer and only the
  server's operator binds an A2A address, on purpose. Offering a CLIO agent over A2A or ACP
  is also absent, on the server.
- **Found in the SDK, not fixed:** a hook that returns `Deny(...)` lets the call through:
  hooks need `hook.deny(...)`, and `Deny` is for `Attended`. `quickstart.py` runs its agent
  when imported.

### Also on this branch, outside the SDK

With the owner's approval ("go and fix it"), so that `develop`'s own checks pass: twelve
type errors, the stale environment reference, and nine contract tests that had fallen
behind deliberate product changes or used a fixture that recorded less than a real turn
does. No product behaviour changed. The marketplace pin moved to the marketplace's
`develop`, which already has the fix for the one failing marketplace test. One product gap
turned up and was left: `is_descendant_active_for_parent`
(`gact/session_export_active.py`) can keep a subagent of a rewound turn in an export when
the parent's trace no longer holds that turn.

### What was run

- **Static:** `ruff check`, `ruff format --check` and `mypy src/` (2,356 files) are clean;
  every generated-file check passes, with the reference page and the markdown export
  regenerated.
- **Contract suite, whole, with CI's flags:** 1,293 passed, 9 skipped, none failed. On
  untouched `develop` the marketplace step failed first and hid nine more failures.
- **Journeys:** the two new ones (`e2e/test_script_peers.py`: an agent with
  `peers = [ClioCoder]` delegates, the script reads the diff and lands the branch, and a
  script reads and changes a peer's settings; `e2e/test_script_peer_answers.py`: a peer's
  question reaches the script's `question` function and steering reaches its running turn)
  pass, as do `test_external_agent.py` (2), `test_acp_peer.py` (1 passed, 1 skipped as on
  `develop`), and the SDK's own journeys run again (20 cases). `test_coder_package.py`:
  3 passed, 2 failed, the same two as on untouched `develop`, for the two reasons in
  `peers-linux-ledger.md` (commit signing in this container, and rewind under the fence).
  All of these use the scripted model: mechanism.
- **Live, plain requests, Claude as the agent and the coder on the scripted model:**
  `peers = [ClioCoder]` with `subagent_models = {ClioCoder: ...}`: the agent handed the
  work to the coder and reported the branch (21 to 27 s); `client.peers` listed the peers,
  read the diff and landed a clean branch as one commit, after which the project's tests
  pass on `main`; a text strategy is refused with the name to write. `coding_peer.py` ran
  all three ways: alone with `--land` (15 s), `--delegate` with a model for the coder
  (27 s), and `--delegate` without one, where the coder's task failed for its model and
  the agent said so and did the work itself (43 s).
- **Live, a real model behind the coder too** (Claude Sonnet 5.6 through Anthropic's
  OpenAI-compatible endpoint): `coding_peer.py` alone made a correct change (19 tests pass,
  81 s); with `--delegate`, the agent handed the work to the coder and checked its branch
  (44 tests pass, 77 s). The example first exited 1 because the coder's first run of the
  check failed before it fixed the cause; it now judges a requested check by its last run.
  Details in `peers-linux-ledger.md`.
- **Not run:** steering against the real coder (run against the fake ACP peer); an A2A peer
  that is not a test double.

## Peers in Python, serving, and the release (2026-12-29)

After the other teams finished on `develop` (4ebc19377, merged into this branch), the
owner reviewed how a peer is declared and used and decided the following. Each is built.

| The owner's decision | What was built |
| --- | --- |
| A class built on a shipped agent must read as an agent | The shipped agents keep their class names: `StandardAgent`, `ScienceAgent`, `BareboneAgent`. `class Desk(StandardAgent)` |
| Everything about a peer is said in Python: no plugin, no YAML. An A2A agent somewhere else needs its card's address, maybe a token and the skills it must offer, and "plugin semantics" make no sense for it | A script's own peer is a class with `card`, `auth` (a `Secret`) and `required_skills`, or `command`, `args` and `workspace_mode`. Its declaration travels with the agent as data, its token with the run. The YAML binding stays as one way for a plugin's peer |
| Fixed words on a peer are names | `PeerWorkspace`, `PeerProtocol`; the shipped coder declaration writes `PeerWorkspace.worktree`. `subagent` stays text: it defines a name, as `id` does, and a script's peer need not write it |
| The SDK offers an agent to others, as it runs one in a process, a server or over SSH | `Agent.serve(A2A(port=..., token=...))` and `Agent.serve(ACP())` (`clio/serve/`): an address with an agent card for any A2A client, or a program on stdin and stdout for an editor |
| A person can add and configure peers in the app | `POST`, `PATCH`, `DELETE /v1/external-agents`, kept in the user's configuration with tokens in the vault; `client.peers.add/change/remove`; a Peers page in the app's Settings |
| Run `ctx.gather` with peers | It works as it stood: two coders at once in their own checkouts, a coder beside an A2A agent, `limit=1`, and a failing call with and without `return_exceptions` (`e2e/test_flow_peers.py`) |
| The section is "the CLIO SDK" | The website category, the start page, the README and the examples index say so |

- **Safety of a script's peer:** its program starts inside the OS fence like every peer
  and inherits none of CLIO's own credentials. Its token is sent only over `https` or to
  the machine CLIO runs on, and the definition only says that a token exists: the server
  derives the variable itself. An operator forbids script-defined peers with
  `external_agents.allow_script_defined: false` (`script_peers_not_allowed`).
- **A trust change to know about:** an attended run of a script's agent that brings a peer
  was refused, because only unattended runs trusted what the script brings. A session
  field `from_script`, sent with `attended=`, now trusts what that script's own agent
  brings (its peers, MCP servers and subagents) and no installed plugin.
- **Serving, decisions:** the token guards the card too; loopback without a token checks
  the `Host` header; an A2A caller's questions come back as `input-required`, its
  permissions are granted as in an unattended run; memory is off for A2A callers unless
  asked for, because recall would show one caller what another said; a peer class itself
  cannot be served. CLIO cannot call, over ACP, an agent served on that same CLIO: the
  sandbox keeps a program CLIO started from reaching it. A2A is the way from CLIO.
- **Cancelling over ACP:** a client's `session/cancel` is acted on before the next line
  is read, and stopping to serve waits for a cancel that is being sent, so a client that
  cancels and leaves at once still has the run stopped at the server. A journey in which
  the test is the client proves it. When CLIO itself is the client it kills the program
  with the cancel, and the served agent's run goes on until it ends: finding 15 of
  `peers-linux-ledger.md`. The first Windows run of the journeys showed this; the Linux
  journey had passed only because the scripted model's delay ran out in time.
- **Limits:** A2A carries text only. A script cannot give its ACP program an environment
  variable or a secret. Settings on a peer class apply when it runs directly, not when an
  agent delegates to it. A peer class is not a workflow step.

### Found on `develop` and fixed here

- **A saved secret could be lost.** Reading the settings reloaded the managed policy, which
  reopened the vault: one kept in memory lost every secret, an unlocked one locked again.
  A plugin's server then started without its secret about one run in three, which failed
  `e2e/test_script_outside_world.py` here and in `develop`'s CI. The vault is now kept
  when the policy has not changed (`policy/loader.py`).
- **Part of a message removed by a rewind could still be read and exported.** A message
  sent while background work was running had its first line stored as the wake reason of
  an assignment that survived the rewind: task reads and every export form showed it.
  Rewind, undo and delete now clear it, and exports drop it (`gact/assignment_wakes.py`,
  with `e2e/test_rewind_removes_content.py`). Conversations rewound before the fix keep
  the line in live task reads until that assignment next wakes.
- **Three contract tests about rewind and export failed**, hidden in CI because the job
  stopped earlier: one more product defect (the export judged a science-log entry only by
  time), one lost-content defect (a kept writer's log was refused with a 404), and one
  test that had fallen behind a deliberate change.
- **Eleven type errors and the marketplace pin**, again.

### What was run

- **Static:** `ruff check`, `ruff format --check` and `mypy src/` (2,377 files) are clean,
  and every generated-file check passes.
- **Contract suite, whole, with CI's flags:** 1,303 passed, 9 skipped, 3 failed. The three
  also fail on untouched `develop`: a test stub that lacked a keyword boot now passes, and
  a test of a late reconnect during shutdown, which the product now refuses at once. Both
  tests were brought up to date and pass.
- **Every journey, one file at a time** (39 files, the coder's with its real engine): all
  pass except two, plus three that skip. Two cases failed on the lead's own rename (a
  display name inside a test's expected text, and the run's first lines naming the base
  class) and pass after the fixes. The two that still fail are
  `test_installed_coder` and `test_installed_coder_repo_path`, on this machine's commit
  signing alone (`peers-linux-ledger.md`, finding 2); `develop` fixed the rewind defect.
  Scripted model: mechanism.
- **The app:** the Peers page was driven in a browser against the real server at 1440 by
  900 and 390 by 844 with touch: the list, adding an agent at an address and a program, a
  taken id refused at its field, changing an address, removing a peer. Typecheck and the
  build pass and no translation is missing. `pnpm lint` and `pnpm test` fail on
  `develop`'s own files (a Greek placeholder check on flow-step strings; two
  export-snapshot tests in the shared package), not on this page.
- **Live, a real model:** `serve_agent.py` served an agent over A2A with a token: the card
  was refused without it, and one `message/send` over HTTP returned a completed task with
  a correct diagnosis (14 s). `own_peers.py` then defined that served agent as a peer in
  Python alone and ran it directly (11 s). With `--delegate`, from a folder that did not
  hold the code, a Claude agent that listed the peer handed the bug report to it, read the
  triager's answer and checked it (40 s; plain request: evidence of the agent's choice).
  The token was in no output and in no file under CLIO's folders.
- **CI on `develop` after the merge (ef61957fd):** `static`, `contract` and
  `e2e (ubuntu-latest)` pass; the first two failed on `develop` before it. The Linux
  desktop build failed because the app's voice feature needs the ALSA development
  library, which the bundle workflows did not install: `libasound2-dev` is added to
  `clio-bundles.yml` (the release build) and `desktop-bundle-smoke.yml`. The Windows
  "Desktop install steps" job failed on its 60 s launch budget (83.6 s measured); it
  failed in four of the seven runs before this one and is not touched here.
- **Not run:** a third-party A2A client or a real editor against a served agent; a
  script's ACP peer with a real program other than the test double; macOS and Windows.

## One implementation of each protocol (2026-12-29, later the same day)

The owner's ruling: A2A and ACP "are concrete protocols with concrete implementations",
CLIO builds on those and not on "our own implementation or interpretation", and "I am not
releasing until we are supporting a proper ACP layer". What was found: every place that
spoke either protocol did so with JSON-RPC that CLIO wrote, A2A in the 0.3 form while the
protocol's own SDK is at 1.x, and an agent card's description and skills were never read.

| What | Now |
| --- | --- |
| CLIO calls an A2A agent | Through `a2a-sdk`'s client: protocol 1.x over JSON-RPC and HTTP+JSON, and 0.3 through the SDK's own compatibility layer. gRPC is not spoken (it needs `grpcio`) and says so with a typed reason |
| An agent served over A2A | On `a2a-sdk`'s server, answering 1.0 and 0.3 at one address. CLIO's serving wire is deleted |
| CLIO runs an ACP program | Through `agent-client-protocol`'s connection and `Client`. `jsonrpc.py` is gone; `peer_process.py` keeps the fence, the process tree and exit reasons and holds no protocol |
| The coder | `Agent` toward CLIO, `Client` toward its engine; its sign-in relay runs inside it. One 80-line transport (`clio_coder/engine_wire.py`) translates the forms fx 0.0.21 uses that ACP lacks, as extensions and `_meta` |
| An agent served over ACP | On the SDK's `run_agent` and `Agent`. One byte bridge for stdio remains, because the SDK's own would let a script's prints into the protocol on Windows |
| What describes an A2A peer | Its agent card: name, description, skills, provider, what it needs to be called. `POST /v1/external-agents/card`, `client.peers.check`, a snapshot kept with a person's peer and changed only when the person takes the new card. The app's form is address, Check, the card, Add |
| A cancelled turn of an ACP program | `session/cancel`, up to 5 s for the answer (a program that answers is kept), then its input is closed, 2 s, then it is terminated. Finding 15 of `peers-linux-ledger.md` |

Both SDKs load when the first peer or served agent needs them, never at server start.
Tests have the protocol's own SDK as the other end, in both directions, and what CLIO
writes is checked strictly against the SDK's models.

### A peer in a conversation

A peer reaches the model as every subagent does: one line, `- id: what it does`, in the
description of the `agent` parameter of `spawn_agent_task`, in a fixed order. A survey of
nine other systems (Claude Code, Codex CLI, the OpenAI Agents SDK, Gemini CLI, OpenCode,
deepagents, Google ADK and others) found the same pattern everywhere but one: a list the
model always has, and one delegation tool; Codex CLI uses this very place. Closed in this
round: a person's edit or removal of a peer follows into the conversations that have it;
a peer can be @-named; the agent can offer a person's peer; an agent whose definition
names a peer that left resolves without it; naming something the conversation cannot
start is refused with a reason; note mode keeps the cached prompt and tools unchanged.

### Found on the way and fixed

- **Requests refused just after a restart.** Recovery holds a conversation's transcript
  lock; routes that read the transcript on the event loop were refused, not made to wait
  (`503 transcript_not_ready`): A2UI actions, undo, rewind, fork, retry and a dozen reads.
  Reproduced on a real restarted server. They now wait, and undo, rewind, delete and
  `/clear` change the conversation under the lock recovery writes under.
- **The install check failed 18 of 23 runs on one identical binary.** It measured the
  published release's first launch against 60 s on shared runners. A slow launch is now a
  warning with the number; the job fails when the app never becomes ready.
- **The coder's standalone wheel could not start**: two files were missing from it. CI's
  coder job only runs when started by hand, so nothing showed it.
- **Every journey's server downloaded a browser**, 200 MB into a fresh home, and one
  stopped midway left it in the temporary folder. Off for journeys now.
- **The app's CI** had been red on `develop`: a Greek copy check, eleven lint warnings,
  two export tests with a stale fake server, and a desktop test that neither compiled nor
  could pass. All four gates pass.

### Not verified, and where it matters

Windows and WSL: the coder's guest handshake, probe, provisioning and launch plan, the
process wrapper and the coder's own stdio were changed by reading. Existing WSL guests
must be provisioned again. macOS, a real editor over ACP and a third-party A2A agent were
not run either: the other end was always the protocol's SDK or CLIO itself.

## Notes from the lead for the work after this

- **`core` is one plugin and should be several.** An agent without `core` that still has
  tools is told nothing when a long tool result is cut, because that note is one of
  core's injections. The lead's reading: a bare agent should have no tools, and `core`
  should be split (tools, MCP, and so on), each part carrying its own injections. Not
  done here.
- **"The agent says so" (plan 16.2, item 6) is not a sound check.** An agent that is not
  offered a tool has no reason to mention it and does not try to call it. The live run
  showed exactly that; the scripted journey is what shows the tool is absent from the
  model's request.
- **A deny list can be got around by an agent that extends itself** in an unattended run
  (it writes a plugin and offers it to itself, or offers back a plugin the script
  dropped). An allow-list closes it today. The lead accepts the behaviour and gave the
  direction: loading plugins during a conversation should itself be a plugin, off by
  default. Today the tool that adds a plugin (`offer_plugin`) is in `core` and the one
  that writes one (`make_plugin`) is in `builder`, which every agent carries by default.
  Not done here: it changes what the shipped agents can do in the app, and belongs with
  splitting `core`.
- **A failed join of a plugin's MCP server** is still reported to the agent as "The person
  added the plugin" (`connector_join_listing_failed`). Not fixed.
- **Plan mode does not protect a workspace under the temporary folder**, because temporary
  folders are always writable. The page says so.

