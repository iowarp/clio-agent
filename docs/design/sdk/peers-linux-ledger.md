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
the coder. **No run here shows how well the coder writes code with a real model**: that
needs a provider it can use (OpenAI, OpenRouter, Gemini, Copilot, or a local server).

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
| Inside CLIO from the SDK | `class Maintainer(Standard): peers = [ClioCoder]` with Claude as its model and `subagent_models = {ClioCoder: ...}`; the same plain request; `examples/sdk/coding_peer.py ... --delegate` | Completed in 22 to 27 s, about $0.23. The agent handed the work to the coder and reported the branch and commit | Live, plain request: evidence of the agent's choice. The coder's half is scripted |
| The same with the coder left on the agent's model | `--delegate` with no model for the coder | The coder's task failed; the agent said "the coder delegate failed because its model provider has no HTTP API" and made the change itself | Live, plain request |
| ACP in general | `e2e/test_acp_peer.py` with the fake peer: permissions, settings, resume, cancel, an attended script | 1 passed, 1 skipped. The skipped one needs the peer to reach CLIO's HTTP bridge, which the Linux fence's closed network does not allow (`peer_services_isolated`) | Journey: mechanism |
| A2A | `e2e/test_external_agent.py` with a fake A2A agent: card, bearer token, input required, restart, cancel, from the SDK and from a flow | 2 passed | Journey: mechanism |
| The coder's own journeys | `e2e/test_coder_package.py` with the real engine | 3 passed, 2 failed on untouched `develop` (see the first two findings) | Journey: mechanism |

Not run: A2A with a real remote agent; the coder with a real model; the `coding-claude`
peer (Claude Code over ACP), whose adapter is not installed here; macOS and Windows.

## The run that is still owed: the coder on a real model

Not done, because no provider the coder can use was available in the session that did this
work. An Anthropic key can serve: Anthropic's API has an OpenAI-compatible endpoint that
takes the key as a bearer token, so CLIO's `openai` provider pointed there looks to the
coder like any OpenAI-style server. This is untried; the first request will tell. With the
key in a variable (here `CLAUDE_KEY`; it is never printed or written to a file):

```bash
export CLIO_LM_PROVIDER=openai CLIO_LM_API_BASE=https://api.anthropic.com/v1 \
       CLIO_LM_MODEL=claude-sonnet-5-5 OPENAI_API_KEY="$CLAUDE_KEY"
# The coder alone, on a Git repository with tests, landing its branch:
python examples/sdk/coding_peer.py <repository> "<a real bug to fix>" --check "pytest -q" --land
# A general agent that may hand the work to it:
python examples/sdk/coding_peer.py <repository> "<a plain request>" --delegate
```

What to record from it: whether the engine reaches the endpoint from inside the fence (it
goes through the container's proxy; the workspace must allow `api.anthropic.com`), whether
the coder's change is correct, what its commands returned, and the cost. Remember finding
2 below: on a machine whose Git signs commits through an agent or a helper, the coder's
commits fail inside the fence.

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

## What ran clean

Starting and resuming a Code session, permission cards for the coder's edits and
commands, the diff route, landing by squash, object promotion from the coder's private
store to the repository, the typed report from a script, delegation as a child session
with its result returned to the agent, cancel, and the fake A2A agent's whole
conversation including "input required" and a restart.
