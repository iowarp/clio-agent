---
title: "The coder and other peers"
description: "Run CLIO's coder or another outside agent from a script, let your agent hand work to it, answer it, and land its branch."
source: https://clio.iowarp.ai/docs/python/peers/
---

# The coder and other peers

Run CLIO's coder or another outside agent from a script, let your agent hand work to it, answer it, and land its branch.

A peer is an agent outside CLIO's own loop that CLIO talks to. The coder (`ClioCoder`) is one: a program on the machine CLIO runs on, which changes a Git repository in a checkout of its own and reports what it did. A script can run a peer by itself, or let one of its agents hand work to it.

Needs CLIO newer than 0.9.7.8. A script uses a peer that CLIO ships, such as the coder, or [defines its own](#a-peer-of-your-own) in a few lines: an agent at an address, or a program. To offer one of your agents to others the same way, see [Serve an agent to others](docs/python/serve.md).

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

## A peer of your own

A peer is a class in your script. This one is an agent at an address, reached with the Agent2Agent protocol (A2A). It is from [`own_peers.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/own_peers.py):

```python
class Triager(A2aExternalAgent):
    """Reproduces a bug report and says what is wrong."""

    card = os.environ.get("TRIAGE_CARD", "http://127.0.0.1:9100")
    auth = Secret.env("TRIAGE_TOKEN")  # sent as a bearer token; never stored or logged
    required_skills = ("triage",)

class Desk(StandardAgent):
    """A support desk that hands bug reports to the triager and answers the rest itself."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    peers = [Triager]
```

```python
    if args.delegate:
        result = Desk.run(args.report, model=args.model)
    else:
        result = Triager.run(args.report)
```

That is all of it: no plugin, no folder of declarations and no configuration file.

| On an A2A class | What it says |
|---|---|
| `card` | Where the agent's card is: its address, or the address of the server that has one at `/.well-known/agent-card.json`. Text, so it can come from a variable of the environment or an argument |
| `auth` | A `Secret` sent as a bearer token, when the agent wants one. It travels with each run and is never in the agent's definition, a session record or a log. It is sent only over `https`, or to the machine CLIO runs on |
| `required_skills` | Skills the card must list. A peer that lacks one is not used |

A program on the machine CLIO runs on is a peer too, when it speaks the Agent Client Protocol (ACP) on its standard input and output:

```py
from clio import AcpExternalAgent, PeerWorkspace

class Notebook(AcpExternalAgent):
    """Publishes a notebook from the workspace."""

    command = "notebook-agent"
    args = ("acp",)
    workspace_mode = PeerWorkspace.cwd       # or PeerWorkspace.worktree: a checkout of its own
```

- The class's name gives the peer's id, and the docstring is what an agent decides by when it hands work over. Write the docstring for that reader.
- An A2A class needs no docstring. Without one, the agent is told what the peer's own card says: its description and its skills. CLIO reads the card when the run starts, and the text stays the same for that run.
- A peer of yours runs directly (`Triager.run(...)`, `.session()`, `.stream()`), goes in `peers = [...]`, and takes `attended`, `timeout` and the rest of [what a peer takes](#what-a-peer-takes).
- A program you name starts inside CLIO's sandbox, like every peer. It inherits nothing of CLIO's environment beyond what any program needs: the search path, your folders, language, temp and proxy. It signs in with what it keeps in your home folder, or with variables the class names: `env = ("NOTEBOOK_KEY",)`. Their values come from the script's environment and travel with each run, like an A2A peer's token.
- The operator of a server can forbid peers defined by scripts (`external_agents.allow_script_defined: false`). The run is then refused with `script_peers_not_allowed` before anything starts.

A person adds a peer for every conversation in the app, under **Settings, Peers**, and a script can do the same on a server it manages:

```py
token = Secret.env("STATION_TOKEN")
card = client.peers.check("https://weather.example.org", token=token)   # reads it, adds nothing
print(card.name, card.description, [skill.name for skill in card.skills])
if not card.usable:
    raise SystemExit([problem.message for problem in card.problems])
client.peers.add("station", card="https://weather.example.org", token=token)
client.peers.change("station", description="Ask it about the weather in Norway.")
client.peers.remove("station")
```

A peer added that way is kept in the person's configuration, its token in CLIO's vault, and any agent can list it by its id. See [what a peer's card says](#what-a-peers-card-says) for the name and description it gets.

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
| `check(address, token=...)`, `check(peer)` | The agent card, read now ([above](#what-a-peers-card-says)) |
| `availability(peer)` | Whether one can start now; if not, the reason and the fix |
| `sessions(peer)` | Its conversations, newest first |
| `settings(session_id)`, `set(session_id, setting, value)` | The settings the peer itself offers for a conversation |
| `diff(session_id)` | The checkout's change since it started |
| `land(session_id, ...)`, `cancel(session_id)` | As above, for any session |

## From a flow

A [flow](docs/sdk/flows.md) is a procedure in Python that calls peers as its steps, with no model deciding whether to. It lives in a trusted plugin, in `ai.iowarp.clio/flows/`:

```py title="ai.iowarp.clio/flows/peer_round.py"
from clio import A2aExternalAgent, CodeTask, Flow
from clio.marketplace.default import ClioCoder

class Weather(A2aExternalAgent):
    id = "weather"
    subagent = "weather"
    plugins = ["station-forecast"]

class PeerRound(Flow):
    id = "peer-round"
    description = "Ask several peers at once"

    async def forward(self, task, ctx):
        # Two coders on one repository, each in a checkout and on a branch of its own.
        parser, export = await ctx.gather(
            [
                ctx.call(ClioCoder, CodeTask(task="Write the parser note.")),
                ctx.call(ClioCoder, CodeTask(task="Write the export note.")),
            ]
        )
        # A coder and an A2A agent. A peer that fails does not lose the other's result.
        coder, station = await ctx.gather(
            [
                ctx.call(ClioCoder, CodeTask(task="Write the weather note.")),
                ctx.call(Weather, "Oslo forecast"),
            ],
            return_exceptions=True,
        )
        forecast = f"failed: {station}" if isinstance(station, Exception) else station.reply
        branches = [parser.report.branch, export.report.branch]
        return {"answer": f"Review {branches}. Weather: {forecast}"}
```

An agent runs it when its class names the flow and carries the plugins of the flow and of each peer it calls:

```py
from clio.marketplace.default import StandardAgent, coding

class Desk(StandardAgent):
    plugins = [coding, "station-forecast", "peer-round"]
    flow = "peer-round"

result = Desk.run("Ask the peers.", workspace="path/to/repository")
```

| In `forward` | What you get |
|---|---|
| `await ctx.call(ClioCoder, CodeTask(...))` | The result, once the peer has ended. `.report` is a `CodeReport`, `.reply` its text, `.handle` its task. An A2A peer takes text and has `.reply` only |
| `await ctx.start(ClioCoder, CodeTask(...))` | The task's handle, as soon as it is accepted. The peer works on after the flow has returned |
| `await ctx.gather([ctx.call(...), ...])` | Every result, in the order of the calls, which run at the same time. `limit=1` runs them one after the other |

- When a call fails, the others finish their work first. Then `ctx.gather` raises `GatherFailed`, whose `results` holds each result or error. With `return_exceptions=True` the error stands in the failed call's place instead.
- `ctx.call(..., model="ollama/qwen3")` gives one coder a model of its own. A model no account serves refuses that call (`CallRefused`).
- Cancelling the run stops the peers it is waiting for.
- Coders that change the same lines conflict when you land the second branch.

## What a peer's card says

An A2A agent describes itself in its agent card, and that is what CLIO reads a peer from: its name, what it does, its skills, who provides it, where it answers and what it needs to be called.

- `client.peers.check(...)` reads the card of an address, of a peer the server has (`"station"`, or its class) or of a class in your script, and returns a `PeerCard`. It is true when CLIO can call the agent. If not, `problems` says why and what to do: the agent wants a token, or speaks nothing CLIO speaks.
- A peer added without a `title` or a `description` takes them from its card. The description is followed by the peer's skills, and is what an agent decides by when it hands work over.
- CLIO keeps the card as it was when the peer was added, so the text your agents read does not change by itself. When the live card says something else, the peer's `card_changed` is true, and `client.peers.change("station", refresh_card=True)` takes the new one.
- An address whose card cannot be read is refused, with the reason in `.error`. Give a `title` to add the peer all the same.

## What A2A carries

CLIO calls an agent through the client of the protocol's own SDK (`a2a-sdk`), so any agent that follows the protocol works, whoever wrote it:

| | CLIO speaks |
|---|---|
| Protocol versions | 1.x, and 0.3 |
| Bindings | JSON-RPC and HTTP+JSON. An agent that offers only gRPC is refused with `a2a_binding_unsupported` |
| Sign-in | A bearer token, or none. The access token of an OAuth or OpenID sign-in can be given as the token; CLIO does not do that sign-in itself |

- The card is found at the address you give, or below it at `/.well-known/agent-card.json` or `/.well-known/agent.json`.
- The agent must answer on the server its card came from (`a2a_invalid_endpoint` if not), because that is where the token goes.
- An A2A peer is sent text and returns text. It takes no `CodeTask` and returns no typed report. Structured data it sends is shown as JSON, a linked file as its address, and a file sent whole is only named.
- Files of the workspace named in `files=` are sent as text.
- CLIO does not check the signatures of a card, and does not use push notifications or the extended card.
- An operator can also bind the address of a peer that a plugin declares, under `peers:` in `config.yaml`, by the peer's id. A peer of your own needs none of that.
- Two plugins may have a peer with the same id. Each is a peer of its own, with its own address and token. One that shares its id is named with its plugin: `weather@lab` for `spawn_agent_task` and `@`, and its `key` (`weather@lab@lab-market`) for `client.peers` and `config.yaml`. The id alone is refused then (`peer_ambiguous`), and in `config.yaml` it means the peer of the plugin that was installed first.

## When something goes wrong

| What you see | Why |
|---|---|
| `AgentNotAvailable`, with `.reason` | The peer cannot start: its plugin is missing or not trusted, its program is not installed (`fx_binary_missing`: run `clio-coder-fx`), or the sandbox is off |
| `result.error.code` is `provider_has_no_http_wire` or `coder_provider_unsupported` | The model is one the coder cannot use |
| `result.error.code` is `not_a_git_repo` or `invalid_base_ref` | The workspace is no Git repository, or has no commit yet |
| `TypeError` or `ValueError` before the session is made | A setting the peer does not take, or a task that allows more than the run |
| A run that ends only at its `timeout` | The coder could not reach its model from inside the sandbox |
| `result.error.code` is `a2a_token_refused` | The agent wants a token, or refused yours |
| `Status.input_required`, `Status.auth_required` | An A2A peer is waiting: continue the same session |
