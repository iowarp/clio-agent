---
title: "The coder and other peers"
description: "Run CLIO's coder or another outside agent from a script, let your agent hand work to it, answer it, and land its branch."
source: https://clio.iowarp.ai/docs/python/peers/
---

# The coder and other peers

Run CLIO's coder or another outside agent from a script, let your agent hand work to it, answer it, and land its branch.

A peer is an agent outside CLIO's own loop that CLIO talks to. The coder (`ClioCoder`) is one: a program on the machine CLIO runs on, which changes a Git repository in a checkout of its own and reports what it did. A script can run a peer by itself, or let one of its agents hand work to it.

Needs CLIO newer than 0.9.7.8. A peer is declared by an installed plugin, so a script picks one and does not define one. [Define an agent](docs/python/define-an-agent.md#declare-a-peer) has what a plugin's author writes.

## A complete script

This is [`coding_peer.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/coding_peer.py). It runs the coder on a repository and prints the report:

```python
def alone(args: argparse.Namespace) -> int:
    """Run the coder directly, without an agent that plans the work."""

    task = CodeTask(task=args.task, acceptance=args.check)
    with ClioCoder(workspace=args.repository, model=args.model).session() as chat:
        result = chat.run(task)
        if result.status in (Status.input_required, Status.auth_required):
            print(f"The coder is waiting ({result.status}): {result.text}", file=sys.stderr)
            return 1
        if not result.completed:
            print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
            return 1
        if not show(result.output):
            return 1
        if args.land:
            landing = chat.land(strategy=LandStrategy.squash, message=args.task)
            print(f"\nlanded on {landing.target_branch}: {landing.landed} ({landing.outcome})")
            return 0 if landing.landed else 1
    return 0
```

```sh
python coding_peer.py ~/src/app "Fix the failing duration parser" --check "pytest -q" --model ollama/qwen3
```

- `workspace` is a Git repository with at least one commit. The coder works on a new branch in a checkout of its own, so your working tree is not touched. Edits you have not committed are not in that checkout.
- `CodeTask` says what to do. `acceptance` lists the checks you ask for; `files`, `context` and `constraints` say more. A plain text prompt works too.
- The run is unattended unless you give `attended=`, so the coder edits and runs commands without asking. Use a repository you trust.
- `result.output` is a `CodeReport`. CLIO builds it from the commands it saw the coder run and from Git, not from what the coder says it did.

## The model the coder uses

The coder calls its model over HTTP itself, with CLIO's sign-in for that provider. It uses the run's `model`, or the server's default.

| Works | Does not work |
|---|---|
| `OpenAI`, `OpenRouter`, `Gemini`, `GitHubCopilot`, and local servers (`LMStudio`, `Ollama`, `LlamaCpp`, `VLLM`) | `ClaudeCode` and `Codex`, which are not HTTP model APIs; `Anthropic` and `AzureOpenAI`, whose key goes in a header of its own |

A model it cannot use fails the run with `provider_has_no_http_wire` or `coder_provider_unsupported` in `result.error.code`. CLIO does not switch to another provider.

On Linux the coder runs inside CLIO's sandbox, whose network is closed by default. A model on the same machine (`LMStudio`, `Ollama`) is reached only if the server forwards its port (`sandbox.forward_tcp` in `config.yaml`) and the workspace allows that address.

## Let your agent hand work to it

List the peer on the class. The agent then decides, request by request, whether the coder does the work:

```python
class Maintainer(StandardAgent):
    """A maintainer who reviews every change and may hand the coding to the coder."""

    peers = [ClioCoder]
```

```python
def delegated(args: argparse.Namespace) -> int:
    """Give the request to a general agent, which decides whether the coder does it."""

    settings = {"subagent_models": {ClioCoder: args.coder_model}} if args.coder_model else {}
    result = Maintainer.run(args.task, workspace=args.repository, model=args.model, **settings)
    print(result.text)
    for task in result.tasks:
        print(f"  {task.kind}: {task.label} ({task.status})")
    if not result.completed:
        print(f"{result.status}: {result.error.code}: {result.error.message}", file=sys.stderr)
    return 0 if result.completed else 1
```

- `peers` takes peer classes from `clio.marketplace.default`. Listing one adds the plugin that brings it.
- The agent needs to be able to delegate: `StandardAgent` and its subclasses can. A class without `core` or the `delegation` plugin is refused when it is defined.
- A peer started this way uses the agent's own model. When that is one the coder cannot use, such as `ClaudeCode`, give the coder another with `subagent_models = {ClioCoder: OpenAI("...")}`. Without it the coder's task fails and the agent is told why.
- `result.tasks` lists what the agent started. The coder's own conversation is a session of its own; `client.peers.sessions(ClioCoder)` finds it.

## What a peer takes

A peer has its own loop, prompt and tools. A setting it cannot honour is refused before the session is made, with a message that says what to do instead.

| | Settings and attributes |
|---|---|
| Every peer takes | `workspace`, `timeout`, `title`, `metadata`, `memory`, `fast_model`, `attended` |
| The coder and other ACP peers also take | `model`, `approval`, `mode`, hooks on `On.tool_call`, and `sandbox=True` |
| No peer takes | `max_turns`, `max_budget_usd`, `turn_timeout`, `effort`, `sampling`, `context`, `subagent_models`, `data`, `images=`, `instructions`, `skills`, `tools`, `subagents`, other hooks |
| An A2A peer does not take | `model`, `approval`, `mode`, `tool_policy`, `sandbox`, hooks |

Limit a peer's run with `timeout`: CLIO cannot count a peer's steps or stop it at an amount of money.

## Answer a peer

With [`attended=Attended(...)`](docs/python/answer-the-agent.md) your functions answer the peer as they answer an agent:

| The peer | Your function |
|---|---|
| wants to edit a file or run a command | `permission`: `Allow()`, `Allow(for_session=True)` or `Deny("why")` |
| asks one thing: free text, or one of several choices | `question`, with the choices in `options` |
| sends a form of several fields, or a link to open | `input` |

In an unattended run a peer's permission requests are granted, within your deny rules, and its questions are declined.

An A2A peer does not ask through CLIO. When it needs something, the run ends with `Status.input_required` or `Status.auth_required`, `result.text` holds what it asked, and the next `chat.run(...)` in the same session is the answer.

## Steer and cancel

- `chat.steer("...")` reaches an ACP peer in the turn it is working on. An A2A peer takes no message while it works: `SteeringRefused`, with the reason in `.reason`.
- `chat.cancel()`, `run.cancel()` and a `timeout` stop a peer as they stop an agent. The coder's branch and checkout stay.

## The report

`result.output` of a coder run is a `CodeReport`:

| Attribute | What it holds |
|---|---|
| `reply` | What the coder said at the end |
| `branch`, `base_branch`, `worktree_path` | Where the work is |
| `files` | Each changed file: `path`, `status` (a `ChangeKind`), `additions`, `deletions` |
| `commits` | Each commit since the start: `sha`, `subject` |
| `commands` | Each command the coder ran: `command`, `status` (a `CommandStatus`), `exit_code`, `output` |
| `diff`, `diff_truncated` | The change as a patch, shortened when it is long |
| `changes_unavailable` | Why the change could not be read from Git, when it could not |
| `acceptance` | The checks you asked for, as you wrote them |

- A command whose `exit_code` is `None` did not report one. That is not a pass.
- `acceptance` repeats your request. Whether a check ran and passed is in `commands`.
- `result.changes` is empty for a peer: its edits are in a checkout of its own. Read the report.
- A report that is missing or malformed fails the run with `OutputUnavailable`; CLIO does not ask a model to make one up.

## Land the branch

`chat.land()` puts the coder's committed work on the branch it started from:

```py
from clio import LandStrategy

landing = chat.land(strategy=LandStrategy.squash, message="Fix the duration parser")
print(landing.landed, landing.outcome, landing.target_branch)
```

| `LandStrategy` | What lands |
|---|---|
| `squash` (default) | One commit with the whole change |
| `ff_only` | The coder's own commits, when the branch can move forward without a merge |
| `auto` | A fast-forward when possible, else a merge. A conflict lands nothing: `landed` is false and the paths are listed |

Landing is refused, with the code in the error, when the coder left changes it did not commit (`uncommitted_changes`), when your own checkout has changes or has moved (`base_checkout_dirty`), or while the peer is still working (`session_busy`).

## Peers of a server

`client.peers` is the rest of what a server knows about its peers:

```py
from clio.deploy import Local, shared_client
from clio.marketplace.default import ClioCoder

client = shared_client(Local())
for peer in client.peers.list():
    print(peer.id, peer.protocol, peer.available)
print(client.peers.availability(ClioCoder).message)   # why not, and how to fix it
for session in client.peers.sessions(ClioCoder):
    print(session.id, client.peers.diff(session.id).files)
```

| Method | What it does |
|---|---|
| `list()`, `get(peer)` | The peers the server offers |
| `availability(peer)` | Whether one can start now; if not, the reason and the fix |
| `sessions(peer)` | Its conversations, newest first |
| `settings(session_id)`, `set(session_id, setting, value)` | The settings the peer itself offers for a conversation |
| `diff(session_id)` | The checkout's change since it started |
| `land(session_id, ...)`, `cancel(session_id)` | As above, for any session |

## A2A peers

An A2A peer is an agent at an address, reached with the Agent2Agent protocol. The server's operator gives the address and token in `config.yaml`; a script cannot.

- It is sent text and returns text. It takes no `CodeTask` and returns no typed report.
- Files of the workspace named in `files=` are sent as text.
- CLIO speaks the protocol's 0.x form.
- CLIO calls A2A agents. It does not offer its own agents over A2A or ACP.

## When something goes wrong

| What you see | Why |
|---|---|
| `AgentNotAvailable`, with `.reason` | The peer cannot start: its plugin is missing or not trusted, its program is not installed (`fx_binary_missing`: run `clio-coder-fx`), or the sandbox is off |
| `result.error.code` is `provider_has_no_http_wire` or `coder_provider_unsupported` | The model is one the coder cannot use |
| `result.error.code` is `not_a_git_repo` or `invalid_base_ref` | The workspace is no Git repository, or has no commit yet |
| `TypeError` or `ValueError` before the session is made | A setting the peer does not take, or a task that allows more than the run |
| A run that ends only at its `timeout` | The coder could not reach its model from inside the sandbox |
| `Status.input_required`, `Status.auth_required` | An A2A peer is waiting: continue the same session |
