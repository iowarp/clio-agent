# Running CLIO agents and flows from Python

`pip install clio-agent` ships the `clio` module (the PyPI package named `clio` is
unrelated; always install `clio-agent`). `clio` is the one namespace for scripts and
plugin authors: the client, the provider classes and the agent SDK (`Agent`, `Plugin`,
`tool`, `hook`, `Flow`, ...). A script runs an agent or a flow and gets
the result back, on a laptop with CLIO open or on a CI runner where nothing runs:

```python
from clio import ClioClient, ClioOptions

options = ClioOptions(workspace=".", agent="factorio")
with ClioClient(options=options) as c:
    result = c.run("Reduce the mass of the bracket in bracket.inp by 30% under the same load case")
    print(result.text)
    for artifact in result.artifacts:
        print(artifact.path)

options = ClioOptions(workspace=".", agent="deep-researcher")
with ClioClient(options=options) as c:
    result = c.run_flow(
        "deep-research",
        "What limits the write bandwidth of node-local NVMe burst buffers at scale?",
        options={"max_rounds": 3},
    )
    print(result.artifacts[0].path)
```

Run it with `python my_script.py`. Nothing asks anyone anything.

## How the client holds a server

- **Attach or start.** Opening the client looks for a CLIO server at `options.url`
  (default: the configured local port, `gact.port` / `CLIO_PORT` / 17800). If one
  answers, the client attaches to it, with everything it has installed and signed in.
  If none answers and `launch` is true (the default), it starts `clio-agent serve` on
  that port, using your CLIO home and the machine's clio-core daemon. With
  `launch=False`, or with a remote URL, no server is an error naming the URL.
- **Last one out stops it.** Every client registers with the server's attached-client
  count. Closing the block stops a server this client started only when no other
  client is attached; otherwise the server keeps running and stops with its last
  client. A server the client attached to is never stopped by it.
- **The banner.** Opening prints one line pair to stderr: attached (and where) or
  started (and on which port), the model provider, and that nothing will be asked. Each
  plugin trusted during a run is printed as it is trusted.
- **The model.** Name it in the script with `provider=` (below), or leave it to the
  server: the model chosen in CLIO, else `CLIO_LM_PROVIDER` / `CLIO_LM_MODEL` and the
  provider's key variable in the environment (CI secrets, not files).

## An agent defined in the script

```python
from clio import Agent, ClioClient, ClioOptions

class Triage(Agent):
    id = "triage"
    role = "a bug triager that reproduces a report, finds its root cause and fixes it"
    plugins = Agent.plugins + ["workspace", "shell", "web", "delegation"]

with ClioClient(options=ClioOptions(agent=Triage)) as c:
    print(c.run("Triage: parse_duration('1h30m') returns 1800").text)
```

The client sends `Triage.spec()`, which is data, never code (`PUT /v1/agents/script`).
Its plugins and flow are ids resolved against what the server has installed, as a
marketplace agent's are; one that does not resolve raises `AgentNotAvailable` listing
each problem, and nothing is stored. The server keeps it as `script/<id>` (listed by
`GET /v1/agents` with `kind: "script"`); sending the same id again replaces it, and
`DELETE /v1/agents/script/<id>` removes it. New tools, skills and hooks are written as
plugins: the class only selects them.

## Choosing the model

```python
from clio import Anthropic, ClaudeCode, ClioOptions

options = ClioOptions(agent="standard", provider=ClaudeCode(model="claude-sonnet-5-5"))
options = ClioOptions(agent="standard", provider=Anthropic(model="claude-sonnet-5-5"))
```

`clio` has one class per provider in CLIO's provider catalog (`ClaudeCode`, `Anthropic`,
`OpenAI`, `OpenRouter`, `Gemini`, `LMStudio`, `Ollama`, `VLLM`, ...), generated from it
(`scripts/generate_client_providers.py`; a test fails when they disagree), and
`PROVIDER_CLASSES` maps each catalog id to its class. Each takes only what its provider
needs: a provider signed in on the machine (`ClaudeCode`, `Codex`, the ALCF gateways)
takes the model alone; a keyed one also takes `api_key`, which defaults to its own
variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...) and is never printed; a local
server also takes `api_base`. All are `Provider`.

A script that takes the model on its command line parses `provider/model` into the
same class: `Provider.parse("claude_code/claude-sonnet-5-5")` is
`ClaudeCode(model="claude-sonnet-5-5")`, and an unknown id or a key the provider does not
take is a `ValueError` naming the choices, so `argparse` can use it as a `type=`:

```python
parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
options = ClioOptions(provider=parser.parse_args().model or ClaudeCode(model="claude-sonnet-5-5"))
```

- **Every session the script creates runs on it**, on a server the client started or
  one it attached to. `model=` (an `account/model` id), when set, wins.
- **A server the client starts** also gets it, with its key, in that server's
  environment only. On a fresh machine or a CI runner that makes it the server's
  default. Nothing is written to CLIO's settings.
- **A server the client attaches to** (the desktop app) keeps its own default for its
  own sessions. It must already be able to reach the provider (signed in, or its key in
  that server's environment): a key is never sent over the API.

## Options

| Option | Meaning | Default |
| --- | --- | --- |
| `url` | Where to look for a CLIO server | The configured local port |
| `token` | Bearer token | The server's credential record, then `CLIO_GACT_BEARER_TOKEN` |
| `launch` | Start a local server when none answers | `True` |
| `workspace` | Folder the runs work in (on the server's machine for a remote URL) | `.` |
| `agent` | Agent id (`factorio`), `marketplace/id`, or an `Agent` class in the script (below) | The server's default agent |
| `model` | `account/model`, as `list_models` gives it | The session default |
| `provider` | A provider class such as `ClaudeCode(model=...)`: the model the script's runs use (see above) | The server's model |
| `max_turns` | Most model turns (steps) over the run's session tree | No limit |
| `max_budget_usd` | Most the run may spend over its session tree | No limit |

`run`, `run_flow`, `stream_flow`, `run_workflow`, `stream_workflow` and `session`
override `agent`, `model`, `max_turns` and `max_budget_usd` per call.

## Nothing is asked

A script's sessions are *unattended*:

- Every permission is granted: the run's sessions run under `bypass`, and a folder
  outside the workspace is granted for it (printed and listed in `RunResult.approved`).
  A person's explicit deny rules still apply. A connection from a fenced program to a
  private, link-local or loopback host (an SSH login node, say) is the exception: it
  always needs the person's consent, so it waits on a `network_egress` permission
  (`client.permissions.respond`) unless a network rule in Settings already allows it.
- A question (`ask_user`, a flow's `ctx.ask`) is answered at once: the user is not
  available, go ahead on your best judgment. A choice-only question is declined with
  that reply (`ctx.ask(..., schema=bool)` returns `False`).
- Plugins the run needs are trusted, including flows and agents from marketplaces
  other than the default (name such an agent `marketplace/id`). Each is listed in
  `RunResult.trusted`.
- A tool's own input request (search asking to use a source) takes the default the
  tool declares. It is printed to stderr and listed in
  `RunResult.approved`. A request with no default (a key, an account) is declined:
  supply that value through the environment or CLIO's settings before the run.
- An offer to add a connector that is not enabled needs a person, so it is refused at
  once (`unattended_no_person`) and no card is shown. It is printed to stderr and listed
  in `RunResult.refused` (`what`, `why`, `reason`, `session_id`, `refused_at`). The agent
  gets the same typed result and says what a person has to do first. A connector a
  person already added is used as it is.

## Results

`run` and `run_flow` return a `RunResult`: `status` (`completed`, `failed`,
`cancelled`), `text`, `artifacts` (path, artifact id, version), `session_id`,
`error` (the server's typed error when failed), `trusted`, `approved`, `refused`, and `usage` (model turns,
tokens and cost over the session tree, from `GET /v1/sessions/{sid}/usage`). A failed
run returns `status="failed"`; it does not raise. A run that reaches `max_turns` or
`max_budget_usd` fails with `error.error == "run_limit_reached"` and
`error.details["limit"]` naming the limit. Mistakes in using the library raise
(`ServerUnavailable`, `ServerStartFailed`, `ProviderNotConfigured`,
`AgentNotAvailable`), each naming the problem and the fix.

## Sessions and streams

```python
with ClioClient(options=options) as c:
    s = c.session()                     # several runs in one conversation
    first = s.run("Summarize bracket.inp")
    for event in s.stream("Now lighten it"):
        print(type(event).__name__)     # MessagePartDelta, ToolCallStarted, ... then RunResult
    again = c.session(id=first.session_id)   # continue one made earlier, here or in the UI

    for event in c.stream_flow("deep-research", "...", options={"max_rounds": 1}):
        if isinstance(event, TaskStarted):
            print("researcher started:", event.label)
```

`AsyncClioClient` takes the same options for `async with`; its methods are
coroutines and its streams async iterators.

## A flow as a session's own work

`run_flow` creates the session with `flow: {id, options}` (`POST /v1/sessions`). The
server checks it with the same function `run_flow` uses in a turn, so an unknown flow
or options the flow does not declare are refused with the same typed reason
(`flow_not_resolved`, `flow_options_invalid`), returned as a failed result. The first
message is the flow's input; each later message starts a new run. A session's
`agent_flow` cannot be set through `metadata` (`metadata_reserved`).

## A workflow from the script

`run_workflow(workflow, task)` runs a `Workflow` (`from clio import Step, Workflow`) as
the session's own work: the server's `workflow` flow starts each step as a task once the
steps it waits on finish, and `$task` in a step's input is `task`. A step may target an
`Agent` class the script defines; the client sends it first, as `run` does.
`stream_workflow` also yields each step's `TaskStarted` and `TaskSettled`:

```python
chain = Workflow(steps=[
    Step("survey", Surveyor, input="$task"),
    Step("draft", Writer, input="Draft release notes from:\n\n$survey", after=["survey"]),
])
result = c.run_workflow(chain, "Release notes for the changes since v1.0.")
```

A `Workflow` is checked when it is built (unknown dependencies or a cycle raise
`WorkflowError`). The steps travel as the flow's `workflow` option, and an option that
is not an object is refused as `flow_options_invalid`. `examples/sdk/chain.py` is a
whole chain.

## The typed API

The same client exposes the GACT v1 API: `sessions`, `messages`, `workspaces`,
`permissions`, `documents`, `health()`, `capabilities()`, with errors mirroring the
§14 taxonomy (`NotFoundError`, `InvalidRequestError`, ... all `ClioAPIError`).
Nothing retries silently: `retries=` (GET transport failures) and
`reconnect_attempts=` (SSE drops) are opt-in, bounded and logged on
`logging.getLogger("clio_agent.client")`.
