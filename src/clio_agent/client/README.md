# `clio_agent.client`

The client library behind `import clio`: it finds or starts a CLIO server, sends it an agent,
follows the run and reads back the result. `clio` re-exports it.

To use it, read **[CLIO from Python](https://clio.iowarp.ai/docs/python/)** (source:
`site/src/content/docs/docs/python/`) and run the [examples](../../../examples/sdk/README.md).
This file holds what a maintainer of the package needs and the website does not say. Each
module's docstring says what it owns.

## Holding a server

`connection.py` attaches to a server or starts one, and lets go of it.

- **Last one out stops it.** Every client registers with the server's attached-client count
  (`/v1/server/clients`). A server a client started stops when its last client leaves, whoever
  that is. A server that was only attached to is never stopped.
- **A client on another machine** holds a lease, which `lease.py` renews: the server cannot
  watch that process.
- **Instances on one server share a connection** (`deploy.py::shared_client`), which closes when
  the script exits. Artifacts, changes and tasks are read over it, so they can be read until then.
- **A key is never sent over the API.** A server the client starts gets the provider's key in its
  environment. One it attaches to must reach the provider by itself, which `model_check.py`
  checks before the run.

## What is sent

- **An agent is data**, never code: `Agent.wire()`, sent with `PUT /v1/agents/script` and kept as
  `script/<id>`. Sending the same id again replaces it. A reference that does not resolve raises
  `AgentNotAvailable` with every problem, and nothing is stored.
- **A script's tools and hooks stay in the script.** The server calls them over the session's
  connection, and `script_host.py` answers.
- **Provider classes are generated** into `providers.py` from the provider catalog by
  `scripts/generate_client_providers.py`; a test fails when they disagree.
- **A new setting is a module** in `src/clio/run_settings/`. Its package docstring is the contract.

## `ClioOptions`

`ClioClient(options=ClioOptions(...))` is the earlier spelling of an agent's settings. Its
fields are documented on the class. It is still the way to run a flow or a workflow as a
session's own work:

```python
from clio import ClioClient, ClioOptions

with ClioClient(options=ClioOptions(workspace=".", agent="deep-researcher")) as c:
    result = c.run_flow("deep-research", "What limits burst buffers?", options={"max_rounds": 3})
```

- `run_flow` creates the session with `flow: {id, options}` (`POST /v1/sessions`). An unknown
  flow or option comes back as a failed result (`flow_not_resolved`, `flow_options_invalid`).
  The first message is the flow's input, and each later message starts a new run.
- `run_workflow(Workflow(steps=[...]), task)` runs the server's `workflow` flow, with the steps
  as its option. A step may target an `Agent` class, which the client sends first.
  `stream_workflow` also yields each step's `TaskStarted` and `TaskSettled`. `Workflow` refuses
  a cycle or an unknown step when it is built. `examples/sdk/chain.py` is a whole one.
- This is the API as it stands. Orchestration from a script waits for its own plan
  (`docs/design/sdk/script-sdk-plan.md`, section 14).

## An unattended run

The website says that nobody is asked. In detail:

- The session runs under `bypass`. A folder outside the workspace is granted and listed in
  `RunResult.approved`; a person's deny rules still apply.
- A connection from a fenced program to a private, link-local or loopback host always needs a
  person, so it waits on a `network_egress` permission unless a network rule allows it.
- A tool's own input request takes the default the tool declares, and is listed in `approved`.
  One without a default is declined.
- An offer to add a connector is refused (`unattended_no_person`) and listed in
  `RunResult.refused`.

## Retries

Nothing retries silently. `retries=` (connection failures of a GET) and `reconnect_attempts=`
(a dropped event stream) are off unless given, bounded, and logged on `clio_agent.client`.
Server errors are typed after the API's error taxonomy, all of them `ClioAPIError`
(`errors.py`).
