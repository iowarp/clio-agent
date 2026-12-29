# The coder, ACP and A2A on Linux, and from the SDK: what was verified (2026-12-28)

`develop` at d6215eec7, the app at d188e3860, the marketplace at 81e4c0d. One Linux
container (Ubuntu 24.04, x86_64, running as root), with the pinned engine installed by
`clio-coder-fx` and the OS write fence active (codex, network isolated). The only model
provider signed in here is Claude Code.

This record is about the code integration as merged: the Code surface of the app, the
`clio_coder` package, and the ACP and A2A layer through which CLIO reaches an outside
agent. What the SDK gained from the same work is in `script-sdk-ledger.md`, section "After
the code integration: peers".

How to read the "Kind" column: a prompt that names the tool or the steps verifies the
mechanism only. Only a plain request with no tool named is evidence of an agent's choice.
A scripted model verifies the mechanism and nothing about a model's judgement.

## The one thing that shapes every run here

The coder's engine (`vercel-labs/fx` 0.0.21) calls its model over HTTP itself. It cannot
use the Claude Code provider (`provider_has_no_http_wire`), a direct Anthropic key, Azure
OpenAI or Codex (`coder_provider_unsupported`). With only Claude Code signed in, the coder
itself ran here on the scripted model (`scripts/scripted_model_server.py`, as LM Studio)
with the real engine. Claude was used as the agent that decides whether to hand work to
the coder. The runs in "What was run" therefore show the mechanism and the agent's choice. "The
coder on a real model" below adds runs in which a real model writes the code.

## What was run

| Path | What was run | Result | Kind |
| --- | --- | --- | --- |
| The coder by itself, through the app | The Code surface in a browser at 1440 by 900: new Code session in a Git workspace, one request, the permission card approved, the diff opened on the Code page | Worked end to end. The request ran, one "Run command" card was asked and approved, the reply arrived, the diff panel showed the new file | Scripted coder, real engine: mechanism |
| The same at phone width | 390 by 844 with touch | Worked. The workbench sheet with the diff covers the whole screen and shows no control to close it | Scripted coder: mechanism |
| The coder with Claude Code as the model, through the app | New Code session on the default stack | Refused with HTTP 503 `provider_has_no_http_wire`. A person sees a toast: "provider 'claude_code' is an agent SDK without an HTTP model API". The entry said "Available" beforehand | Live refusal |
| The coder by itself, from the SDK | `ClioCoder(...).session().run(CodeTask(...))`, then `chat.land()`; `examples/sdk/coding_peer.py ... --land` | Completed in 3 s (15 s with a server of its own). The typed report listed two changed files, one commit, one command with exit 0; the branch landed on `main` as one commit and the project's tests pass there | Scripted coder: mechanism |
| Inside CLIO natively, the agent's choice | In the app, a conversation with the coding plugin added, Claude as the agent, the coder on the scripted model. Request: fix a parser and add a test, "do not touch my working tree: have the change made in an isolated checkout and tell me which branch to review" | Claude handed the work to the coder, waited, then noticed that the coder's reply said the tests pass while its recorded command output showed a collection error. It checked the branch itself (3 passed) and said so | Live, plain request: evidence of the agent's choice. The coder's half is scripted |
| The same, a request that does not need isolation | "Add a 'Running the tests' section to the README, on a separate branch" | Claude did it itself (a branch in the person's own checkout) and did not use the coder | Live, plain request |
| Inside CLIO natively, tool named | The scripted agent calls `spawn_agent_task(agent="coder")` | The task ran as a child session; its result carried the observed report: one file added, and the command's exit code 128 although the coder's reply claimed success | Mechanism verified with a tool-directed prompt; not evidence of agent judgement |
| Inside CLIO from the SDK | `class Maintainer(StandardAgent): peers = [ClioCoder]` with Claude as its model and `subagent_models = {ClioCoder: ...}`; the same plain request; `examples/sdk/coding_peer.py ... --delegate` | Completed in 22 to 27 s, about $0.23. The agent handed the work to the coder and reported the branch and commit | Live, plain request: evidence of the agent's choice. The coder's half is scripted |
| The same with the coder left on the agent's model | `--delegate` with no model for the coder | The coder's task failed; the agent said "the coder delegate failed because its model provider has no HTTP API" and made the change itself | Live, plain request |
| ACP in general | `e2e/test_acp_peer.py` with the fake peer: permissions, settings, resume, cancel, an attended script | 1 passed, 1 skipped. The skipped one needs the peer to reach CLIO's HTTP bridge, which the Linux fence's closed network does not allow (`peer_services_isolated`) | Journey: mechanism |
| A2A | `e2e/test_external_agent.py` with a fake A2A agent: card, bearer token, input required, restart, cancel, from the SDK and from a flow | 2 passed | Journey: mechanism |
| The coder's own journeys | `e2e/test_coder_package.py` with the real engine | 3 passed, 2 failed on untouched `develop` (see the first two findings) | Journey: mechanism |

The table above uses the scripted model for the coder. The next section has the same
paths with a real model.

## The coder on a real model

Done later the same day, once a key was available. The coder cannot use an Anthropic key
through CLIO's `anthropic` provider, but Anthropic's API has an OpenAI-compatible endpoint
that takes the key as a bearer token. So the server was started with CLIO's `openai`
provider pointed at it; to the coder that is an OpenAI-style server:

```bash
export CLIO_LM_PROVIDER=openai CLIO_LM_API_BASE=https://api.anthropic.com/v1 \
       CLIO_LM_MODEL=claude-sonnet-5-6 OPENAI_API_KEY="$CLAUDE_KEY"
```

The key came from a variable of the session and was never written anywhere: after the
runs, no file under CLIO's folders, the stack's logs or the run outputs held it. The demo
project is a small duration parser with two tests; commit signing was turned off in that
repository for these runs (finding 2 below is about this container's signing).

| Path | What was run | Result | Kind |
| --- | --- | --- | --- |
| The coder by itself, from the SDK | `examples/sdk/coding_peer.py <repo> "<make parse() accept compound durations and a plain number, raise ValueError for malformed input, add tests>" --check "python3 -m pytest -q"` | Completed in 81 s, of which 31 s was the server starting. The change is correct: 19 tests pass. The coder found that the check failed at import, traced it to `PYTHONSAFEPATH=1` in its shell (finding 13), and worked round it. It did not commit, which it was not asked to | Live: a real model writes the code |
| The coder by itself, through the app | The Code surface in a browser: new Code session, the same request plus "run the tests, and commit", each of the coder's 8 permission cards approved, then the diff and "Land changes" | Worked end to end. 27 tests pass on the coder's branch; the page showed "Changes squashed onto base branch", `main` moved to the new commit and the project's tests pass there | Live: a real model writes the code |
| Inside CLIO from the SDK, the agent's choice | `coding_peer.py <repo> "<the same need, with: do not touch my working tree, have it made and committed in an isolated checkout, tell me the branch and whether the tests pass>" --delegate`, the agent and the coder both on the real model | Completed in 77 s. The agent handed the work to the coder, which made two commits on its branch; the agent re-ran the tests on an export of that commit (44 pass) and reported the branch, the choices made and the `PYTHONSAFEPATH` oddity | Live, plain request: the agent's choice and the coder's work |
| The same with the agent on Claude Code and the coder on the real model | `--delegate --model claude_code/... --coder-model openai/claude-sonnet-5-6` | The coder's task failed with HTTP 401 (finding 14); the agent said so and did the work itself in a clone | Live, plain request |

Still not run: A2A against a real remote agent; steering against the real coder; the
`coding-claude` peer; macOS and Windows.

## Findings for the owners of the coder and the server

Nothing below was changed in the product. The first three have a proposed patch beside
this file, in `peers-linux-patches/`.

1. **Rewinding a Code session fails under the Linux fence.** `POST /v1/sessions/{sid}/rewind`
   in `paired` mode answers 503 `checkpoint_git_failed`: "Unable to create
   '.../.git/packed-refs.lock': Read-only file system". `_move_snapshot`
   (`src/clio_coder/checkpoints.py`) deletes a ref, Git locks the shared `packed-refs` for
   any ref deletion, and the fence keeps that folder read-only. Anyone using rewind on
   Linux with the fence on hits it. It is why `test_installed_coder` fails here. Patch 1
   points the used ref at an empty blob in the same transaction instead of deleting it.
2. **The coder cannot commit when the person's Git signs commits through something the
   fence cannot reach.** In this container commits are signed through a helper that calls
   a local server: `git commit` exits 128 and the work stays uncommitted, which is why
   both failing journeys fail. Tried on `develop`, one signer at a time: no signing, an
   SSH key file and a GPG key with a running agent all commit; an SSH key held only in
   `ssh-agent` fails ("Couldn't get agent socket": `SSH_AUTH_SOCK` is not passed on), and
   so does any helper that calls a local service. Landing does nothing about signing:
   `squash` and a merge use `git commit-tree`, which ignores `commit.gpgsign`, so the
   landed commit is unsigned and nobody is told. Patch 2 makes the engine commit unsigned
   in its own checkout and has landing sign, refusing with `land_signing_failed` when the
   signer fails. It changes how a person's signing setting is treated: an owner's decision.
3. **A2A version 1.0 task states are misread.** The client speaks the 0.x form;
   `TASK_STATE_COMPLETED` from a 1.0 agent reads as failed
   (`incomplete_task-state-completed`). Patch 3 normalises the state names. It covers
   states only: the client still sends 0.x methods.
4. **A coder that cannot reach its model gives no error.** Without the model's port
   forwarded into the fence, a turn stays running with no reply, no card and nothing in
   the log (still running after 8 minutes). With the port forwarded and no workspace
   approval, a person gets a network permission card; an unattended script gets nothing.
   A script sees only its own timeout. Suggested: refuse at session start with a typed
   reason when the model is on loopback, the network is isolated and the port is not
   forwarded; and fail an unattended run whose network request nobody can answer.
5. **"Available" does not consider the model.** With a model the coder cannot use, the
   Code entry is enabled and `availability` is true; the refusal comes after submitting,
   as raw server text with no way to pick another model. On an installation whose model
   is Claude Code, the Code tab never works and delegation fails by default.
6. **Delegation gives the coder the agent's model.** With a Claude Code agent the coder's
   task fails unless the conversation sets a model for `coder`. The agent is told why and
   recovers by doing the work itself, in the person's checkout or a clone, which is not
   what was asked.
7. **Worktrees and `clio/code-*` branches are never removed.** After a session is deleted
   its checkout, its Git registration and its branch remain. They accumulate in the
   person's repository.
8. **The report is observed, and the app does not show it.** The server builds the report
   from the commands it saw and from Git, which caught a coder claiming a commit that had
   failed. The app's conversation shows only the coder's prose; the structured report
   (files, commits, commands and exit codes) is on the wire and no app code reads it.
9. **Review and landing are hard to find in the app.** The diff and "Land changes" exist
   only on the Code page, after selecting a session row and opening a workbench that is
   closed by default. Nothing in the conversation links there.
10. **Landing refuses on untracked files.** A `__pycache__` folder left by running the
    tests makes the coder's checkout `uncommitted_changes` and the person's own checkout
    `base_checkout_dirty`. The refusals arrive as HTTP 503; 409 would fit.
11. **The engine is installed by no installer.** `clio-coder-fx` must be run by hand; the
    fix shown is a Python command with no button. Its cache follows the CLIO home, so a
    server with a home of its own reports `fx_binary_missing` although the engine is
    installed, unless `CLIO_CODER_CACHE_DIR` is set. The coder's journeys run in CI only
    when started by hand, so none of this is seen on a pull request.
12. **Smaller ones.** Once a run settles, the app folds the delegate rows into one group
    ("Called 1 tool, delegated 1 task, thought once"), so the hand-over to the coder is
    one click further away; the task's link there does open the coder's own conversation,
    which has a way back to the parent. A delegated coder session is listed among the Code page's recent
    sessions under the title "CLIO Coder". In an ordinary conversation the delegate row
    reads "Background task", not the coder's name. A steering message to a peer is handed
    over and not kept in the conversation. In an unattended run a peer's declined question
    is not in the list of what was refused (`gact/external_agents/elicitation.py`: one
    call to `unattended.record_refused` before the decline). A file the coder creates,
    commits and edits again is reported as modified, not created. A2A is client only: CLIO
    offers no agent of its own over A2A or ACP.

13. **The coder's shell has `PYTHONSAFEPATH=1`, which breaks `python -m pytest` in an
    ordinary project.** `src/clio_coder/launcher.py` sets it for the coder's own Python
    (lines 481 and 581), and it reaches the commands the engine runs. Python then leaves
    the current folder off its import path, so a project that is not installed cannot
    import itself: the tests fail at collection. Both real-model runs hit it. One coder
    added `pythonpath = ["."]` to the project's `pyproject.toml` to get round it, a change
    nobody asked for; another prefixed `PYTHONPATH=.`. It is also why the scripted runs
    showed "1 error during collection". Suggested: keep the setting to the coder's own
    interpreter (`python -P`, or drop the variable from the environment the engine gives
    its commands).
14. **A coder model on a provider with its own address works only when that provider is
    the server's default.** `coder_provider.resolve` uses the configured `api_base` only
    when the requested provider is the server's bound one. With the agent on Claude Code
    and the coder set to `openai/claude-sonnet-5-6`, the request went to OpenAI's own
    address with the other service's key: HTTP 401. A person who runs a local or
    self-hosted model for the coder beside a different main model would hit the same.

15. **A cancelled turn gives an ACP program no time to cancel anything itself.**
    `external_agents/acp.py` answers a cancelled turn with `session/cancel` and then
    `_stop_worker_if_current` in the same breath. On Linux and macOS the program's
    stdin is closed and its process group is sent SIGTERM at once; under the fence the
    program sits behind the `pdeathsig` wrapper and dies with it, so it never handles
    the cancel, the end of its input or the signal. (Windows waits up to 7 s after
    closing stdin.) The coder does not care. A program that works for someone else does:
    an agent served with `clio.serve` over ACP is killed before it can stop its run on
    its own server, which then goes on until it ends by itself (found 2026-12-29 with a
    journey that had passed only because the scripted model's 60 s ran out). A way to
    fix it: after `session/cancel`, wait a short, bounded time for the answer to
    `session/prompt` or for the program to end on its closed input, on every platform,
    before terminating it. A client that stays, as an editor does, has its cancel
    honoured: `e2e/test_script_serve.py::test_a_client_that_cancels_stops_the_served_agents_run`.

## What ran clean

Starting and resuming a Code session, permission cards for the coder's edits and
commands, the diff route, landing by squash, object promotion from the coder's private
store to the repository, the typed report from a script, delegation as a child session
with its result returned to the agent, cancel, and the fake A2A agent's whole
conversation including "input required" and a restart.
