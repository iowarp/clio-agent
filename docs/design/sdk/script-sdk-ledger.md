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

1. A Stop during a turn's preparation leaves the session `running` with no
   `message.completed` (`gact/turn_finalize.py::settle_failed_finalize`).
2. After such a Stop, the cancelled message appears to be delivered again with the
   session's next message.

### Release steps still owed (plan 3.2, section 18 item 1)

The marketplace branch raises neither `min_clio_version` nor does this branch raise
`DEFAULT_MARKETPLACE_COMMIT`. Both need the release number, which is not known. With this
code and the marketplace commit before the change, `spotter-ai` and `barebone` would gain
`memory`, `guide` and `builder`.
