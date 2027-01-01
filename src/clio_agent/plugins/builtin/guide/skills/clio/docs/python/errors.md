---
title: "Errors"
description: "Every error a Python script can get from CLIO, what it means and what to do, before a run, during one and when reading its result."
source: https://clio.iowarp.ai/docs/python/errors/
---

# Errors

Every error a Python script can get from CLIO, what it means and what to do, before a run, during one and when reading its result.

There are two kinds of trouble. What is wrong before the agent starts is raised as an exception, and nothing was spent. What goes wrong in a run is in its result, so that you keep what the agent did until then.

Needs CLIO newer than 0.9.7.8.

## A script that handles both

```python
    try:
        result = Nightly.run(
            "Report on the last day's commits.",
            workspace=args.folder,
            model=args.model,
            max_turns=args.turns,
            max_budget_usd=args.budget,
            timeout=1800,
        )
    except SetupRequired as missing:  # a key, a sign-in or an input is not there
        print(missing, file=sys.stderr)
        return 2
    except ClioSDKError as error:  # everything else CLIO raises
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 3

    if result.error is not None:
        print(f"{result.status} ({result.error.code}): {result.error.message}", file=sys.stderr)
    for refusal in result.refused:
        print(f"refused {refusal['what']}: {refusal['why']}", file=sys.stderr)
    print(result.text)
    return 0 if result.completed else 1
```

The code is from [`nightly_job.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/nightly_job.py). When you would rather have an exception for a failed run too, call `result.raise_for_status()`, which raises `RunFailed`.

**Catch `ClioSDKError` to catch them all.** It is the base of every exception on this page that has to do with the machine, the server or the run. `SetupRequired` is one too, and comes first in the script only for its own exit code. What is left are mistakes in the script: `TypeError`, `ValueError` and `ImportError`, and errors of Python's own such as `FileNotFoundError`. The exceptions are in `clio`, and every message says what is wrong and what to do.

Ctrl-C is not an error of CLIO: `run` stops the run and raises `KeyboardInterrupt`.

## When the script loads

| Error | What it means | What to do |
|---|---|---|
| `ImportError` | There is no plugin, agent or skill of that name | Check the spelling; [What's available](docs/sdk/available.md) lists the plugins |
| `AgentDefinitionError` | A class is wrong: a plugin dropped that it does not have, a skill without a description, a plain function in `tools` | The message names the class and the attribute |
| `TypeError` | An argument that does not exist or is of the wrong kind, such as `plugins=` on an instance, or `Attended` without one of its two functions | Follow the message; another set of plugins takes a new class |
| `WorkflowError` | A [workflow](docs/sdk/workflows.md) cannot run as written | Follow the message |
| `ProviderParseError` | The text given to `Provider.parse` is not `<provider>/<model>` | The message lists the providers |

`AgentDefinitionError`, `WorkflowError` and `ProviderParseError` are a `ValueError`.

## Before a run

Nothing ran and nothing was spent. All of these are a `ServerSetupError`, except `SecretUnavailable`, which is a `ClioSDKError` only.

| Error | What it means | What to do |
|---|---|---|
| `SetupRequired` | Keys, sign-ins or secrets are missing; `.missing` lists them all | `clio-agent setup <script>` |
| `MissingSetting` | Only inputs of plugins are missing. It is a `SetupRequired` too | [Give them](docs/python/plugins-and-marketplaces.md#give-a-plugin-its-inputs), or run `clio-agent setup` |
| `SecretUnavailable` | A `Secret` was read, and what it names is not there. For a secret the agent needs, you get `SetupRequired` instead | Set the variable, save the secret, or write the file |
| `MissingModel` | Neither the script nor CLIO names a model. `ProviderNotConfigured` is another name of it | [Name one](docs/python/models-and-keys.md#name-a-model) |
| `ModelNotReachable` | CLIO cannot use the model: the key or address the script names does not fit, or the server has no model of that name for the provider | The message says why. For a name, check its spelling against `client.models.of(provider)` |
| `ProviderNotAllowed` | Your organization's policy does not allow the model's provider; `allowed` lists those it does. It is a `ModelNotReachable` too | Name a model of an allowed provider, or ask whoever manages the machine CLIO runs on. See [Allowed model providers](docs/configuration.md#allowed-model-providers) |
| `AgentNotAvailable` | CLIO cannot run the agent: a plugin that does not exist, two plugins with one name, a tool that two plugins bring | The message lists each problem |
| `MarketplaceNotInstalled` | A marketplace could not be installed, or lacks the plugin you named | Check its address, `ref` and the plugin's name. A folder must be on CLIO's machine |
| `DataSourceUnavailable` | A data source could not be attached or read | The message says which and why |
| `SessionAttended` | The conversation was started in the app, where a person answers | Go on with it in the app, start a new one, or [answer it yourself](docs/python/answer-the-agent.md) |
| `SettingRefused` | A [launch setting](docs/python/where-clio-runs.md#launch-settings) was asked of a CLIO the script did not start, or the organization fixed it | Leave `on=` out, or give `on=Local()` |
| `ServerUnavailable` | No CLIO answers there, it refused your token, or it is stopping | Check the address and the token |
| `ServerStartFailed` | A CLIO could not be started | The message names its log |
| `PolicyNotLoaded` | CLIO did not start, because the managed policy of its computer cannot be used. It is a `ServerStartFailed` too | The message names the policy and what is wrong. Ask whoever manages the computer |
| `VersionMismatch` | The script and the server are different CLIO versions | Install the server's version of `clio-agent`, or update the server |
| `SshUnavailable` | The machine cannot be reached with `ssh`. It is a `ServerUnavailable` too | `reason` says why: see [Another machine over SSH](docs/python/remote-ssh.md#errors) |
| `ServerClaimFailed` | The port on that machine is taken by something else | Choose another `port` |
| `SecretNotDelivered` | An agent that is a step of a workflow needs a secret, and the server was started without it | Run the agent by itself, or give the workflow `Local(isolated=True)` |

## Asking CLIO for something

A request that CLIO refuses raises a `ClioAPIError`. A run can get one as it starts, and so can `chat.change(...)` and [the client](docs/python/manage-a-server.md). `error.error` is a short code to test for, and `error.details` has more.

| Error | What it means |
|---|---|
| `InvalidRequestError` | CLIO cannot use a value |
| `ConflictError` | Something is busy, or changed meanwhile |
| `NotFoundError` | There is no such conversation, rule, plugin and so on |
| `PermissionDeniedError` | A rule, or the server's sign-in, refuses it |
| `UnsupportedError` | CLIO cannot do this on this server. A model the server does not have for its provider is `ModelNotReachable`, above |
| `ModelCannotSeeImages` | Images were given to a model that takes none. It is an `UnsupportedError` too |
| `ServiceUnavailableError` | A part of CLIO, or a service it uses, is not there now. Try again |
| `InternalServerError` | CLIO failed. Its log says more |

`ClioConnectionError` is raised when the server does not answer at all, or the connection broke for good. The run may still be going there.

Codes for settings, in an `InvalidRequestError` or a `ConflictError` where the table names no other:

| Code | What to do |
|---|---|
| `session_setting_invalid` | The message says which value CLIO cannot use |
| `session_setting_tool_unknown` | `tool_policy` names a tool the agent does not have. Use one of the names in the message, or add the plugin |
| `session_setting_locked` | Your organization fixed this setting. Leave it out |
| `provider_not_allowed` | Your organization does not allow the provider of a model you gave, for example as `fast_model`. This one is a `PermissionDeniedError`. `error.details["allowed_providers"]` lists the allowed ones |
| `session_setting_turn_running` | The setting is read when a turn starts. Change it after the run |

## A conversation in use

| Error | What it means | What to do |
|---|---|---|
| `RunInFlight` | The conversation is still working on its last message | Wait for the result, `steer` it or `cancel` it |
| `NothingRunning` | `steer` was called and nothing is going on | Use `run` |
| `SteeringRefused` | `steer` was called on a peer that takes no message while it works; `.reason` says why | Wait for the result and use `run`, or `cancel` it |
| `RetryRefused` | CLIO did not run the message again | `reason` says why |
| `UploadFailed` | A file could not be given to the agent | `path` and `state` say which and how |
| `FileNotFoundError`, `IsADirectoryError` | A path in `files` does not exist, or is a folder | List files. For a folder, use `workspace` or a data source |
| `TimeoutError` | `run.result(timeout=...)` waited so long. The run goes on | Wait again, or `cancel` it |

## In the result

A peer can finish a turn without finishing its task. For `Status.input_required` or `Status.auth_required`, `result.completed` is false but `result.error` is `None`. Read `result.text` and continue the same session with the requested input or after signing in. A parent that explains the question can complete its own turn while the child task is still waiting.

For `Status.failed` or `Status.cancelled`, `result.error` has a `code`, a `message` and `details`, which is always a dict. With the code `cancelled` the status is `cancelled`; with every other code it is `failed`, `output_missing` and `output_invalid` included. The common codes:

| Code | What it means | What to do |
|---|---|---|
| `run_limit_reached` | `max_turns` or `max_budget_usd` was reached; `details["limit"]` says which | Raise it, and start a new conversation |
| `cancelled` | The run was stopped; `details["reason"]` is `cancel`, `timeout`, `interrupt` (Ctrl-C, for a run begun with `start`) or `closed` (the `with` block was left) | |
| `output_schema_unmet` | The agent gave no [typed result](docs/python/results.md#when-the-output-does-not-match) that fits, in all its tries | Simplify the type, or describe its fields |
| `output_invalid` | The result fits the JSON Schema, and your type refuses it | Check it yourself, or say the rule in a field's description |
| `output_missing` | The agent finished and no typed result came back | Run again |
| `required_mcp_server_failed` | An MCP server of the agent did not start; `details["servers"]` says why | Fix it, raise `start_timeout`, or make it `optional` |
| `provider_error` | The model's provider refused or failed. `details["reason"]` names the known cases, such as `provider_auth_required` or `claude_code_plan_limit` | Sign in again, wait for the limit to pass, or use another model |
| `provider_not_allowed` | The organization's policy changed, and does not allow the model's provider any more. A turn that already runs is finished; the next one is refused | Use a model of a provider in `details["allowed_providers"]` |
| `provider_timeout` | Nothing happened for as long as `turn_timeout` allows | Try again, or raise it |
| `context_window_exceeded` | The conversation does not fit the model any more | Start a new one, or `chat.compact()` earlier |
| `agent_unavailable` | A plugin of the agent can no longer be used | `details["errors"]` lists each problem |
| `stream_ended` | The connection was lost before the run ended | Open the conversation to see how it ended |

Other codes exist. Print the message for one you do not know.

Reading a result can raise two errors of its own, both a `ClioSDKError`. `OutputUnavailable` means that the run has no `output`, and why. `ResultUnavailable` means that `artifacts`, `changes`, `tasks` or the trace were read after the connection was closed, or a task's result before it ended.

## What the agent reads

Some refusals do not stop a run. The agent reads them in place of a tool's result and goes on, so you find them in what it says and in the conversation:

| Code | What it means | What to do |
|---|---|---|
| `script_tool_failed` | Your function raised, or returned something that is not plain data | The message says which |
| `tool_timeout` | A call took longer than the tool's `timeout` | Raise it, or make the call faster |
| `script_tools_offline` | A tool of your script was called after the script ended | Continue the conversation from the script |
| `script_hooks_offline` | The same for a hook that has to answer | Continue it from the script, or make the hook `fail_closed=False` |
| `egress_not_allowed` | The host is not one the run may reach | Add it to [the sandbox's `network`](docs/python/sandbox-and-network.md#hosts-to-reach) |
| `unattended_trust_refused` | A person would have had to trust something, and the run refuses that with nobody there. It is in `result.unattended_answers` | Run with `unattended_trust=UnattendedTrust.accept`, or allow it in CLIO beforehand |
| `unattended_no_person` | Something needed a person, and nobody is there. It is in `result.refused` too | Set it up beforehand, or [answer the agent yourself](docs/python/answer-the-agent.md) |
