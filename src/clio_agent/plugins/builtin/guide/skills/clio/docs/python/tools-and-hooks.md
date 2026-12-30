---
title: "Tools and hooks"
description: "Let the agent call functions of your script, and let your script check what the agent does."
source: https://clio.iowarp.ai/docs/python/tools-and-hooks/
---

# Tools and hooks

Let the agent call functions of your script, and let your script check what the agent does.

The agent can call functions of your script. They run in your process, so they use what it already has: an open database connection, a client with its credentials, your own packages. Hooks go the other way: CLIO calls a function of yours at a point in the agent's work, and it can refuse a call, change a result or send the agent back to work.

Needs CLIO newer than 0.9.7.8. [Bring your own](docs/python/bring-your-own.md) has the other things a class can bring.

## A complete script

This agent answers a customer's complaint from the customer list, and leaves a note for the team. Here the list is a dictionary; it stands for your database connection:

```python
from clio import ClaudeCode, HookEvent, On, Provider, hook, tool
from clio.marketplace.default import StandardAgent, shell

CUSTOMERS = {
    "Ada Park": {"id": "c-17", "plan": "team", "export_limit_mb": 50},
    "Bo Lind": {"id": "c-23", "plan": "free", "export_limit_mb": 5},
}
NOTES: dict[str, str] = {}

@tool(read_only=True, title="Find customer", timeout=15)
def find_customer(name: str) -> dict:
    """Find a customer by full name in the support database."""
    if name not in CUSTOMERS:
        raise LookupError(f"no customer is named {name!r}; try one of {sorted(CUSTOMERS)}")
    return CUSTOMERS[name]

@tool(title="Add note")
def add_note(customer_id: str, note: str) -> str:
    """Write a note on a customer's record, for the support team."""
    NOTES[customer_id] = note
    return f"The note is on {customer_id}."
```

The hooks check the agent's work, and the class names all four functions:

```python
@hook(On.tool_call, tools=shell.tools, fail_closed=True)  # refuses when this script is gone
def no_force_push(call: HookEvent) -> dict | None:
    if "push --force" in call.args.get("command", ""):
        return hook.deny("Force pushes are not allowed in this job.")
    return None

@hook(On.stop)
def a_note_is_written(_event: HookEvent) -> dict | None:
    return None if NOTES else hook.deny("There is no note yet. Write it before you finish.")

class Support(StandardAgent):
    """A support engineer who answers customers from their record."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    tools = [find_customer, add_note]
    hooks = [no_force_push, a_note_is_written]
```

Run it like any agent:

```python
    result = Support.run(COMPLAINT, model=args.model)
```

The whole script is [`own_tools.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/own_tools.py). It ends by checking the note itself.

## Tools

The agent sees a tool's name, its docstring and its arguments. The arguments come from the function's signature, so give every parameter a type. A parameter may be a Pydantic model, a `Literal` or anything else Pydantic can describe as JSON, and `Annotated[int, Field(description="...")]` explains one argument.

| `@tool(...)` | Meaning |
|---|---|
| `name` | The tool's name, when it is not the function's |
| `title` | What the app shows for a call, such as "Find customer" |
| `description` | What the agent reads, when it is not the docstring |
| `read_only=True` | The tool changes nothing. It then also works in plan mode and for a subagent that may only read. `read_only=False` says that it changes files, and a plugin's card then says so |
| `timeout` | The most seconds one call may take |
| `permission` | `Action.allow`, `Action.ask` or `Action.deny`: the default for this tool |
| `callers` | `Callers.direct`, `Callers.code` or `Callers.both`: whether the agent calls it itself, from code it writes, or both |
| `defer=True` | The agent is told only the name, and looks up the rest when it needs the tool. For an agent with very many tools |

- Return text, numbers, lists and dictionaries, or anything Pydantic can turn into them, such as a model, a dataclass or a date.
- An exception is a failed call. The agent reads its text, so say what to do instead: `no customer is named 'Ada'; try one of ...`.
- The function may be `async`. With `arun`, `astream` and `asession` it runs on your event loop, so it can use connections opened there. Otherwise it runs on a loop CLIO keeps.
- The agent can make several calls at once, each on a thread of its own. Guard what they share.
- When a `timeout` passes or the run is stopped, an `async` function is cancelled. Python cannot stop a plain one, so it runs on and its result is dropped.

A tool runs with your script's rights, outside the sandbox that holds the agent's own commands. `tool_policy` decides whether the agent may call it, as for any tool.

## Hooks

A hook gets one event and returns nothing to let it go on, or one of these:

| Return | Effect |
|---|---|
| `hook.deny("why")` | Refuses it. The agent reads why |
| `hook.allow("context")` | Goes on, and adds the text to what the agent reads |
| `hook.replace(text)` | Gives the agent other text in place of a tool's result or the final answer |

Raising `PermissionError("why")` refuses too.

| Event | When | What a refusal does |
|---|---|---|
| `On.tool_call` | Before a call that can change something | The call is not made |
| `On.tool_result` | After a call of a file, shell, web or MCP tool. `event.result` is what it returned | The reason is added to the result |
| `On.prompt_submit` | When a prompt is sent | The prompt is not sent, and the call raises `PermissionDeniedError` with your reason |
| `On.stop` | When the agent wants to finish | It works on, with your reason as its next instruction |
| `On.answer` | When the final answer is there, in `event.answer` | Nothing: the answer is already written |
| `On.before_model` | Before each request to the model, which is in `event.payload["request"]` | The request is not sent |

Hooks also run on `turn_start`, `step_end`, `turn_settled`, `after_model`, `model_failed`, `subagent_start`, `subagent_stop`, `pre_compact`, `post_compact` and `prompt_expansion`. The [reference](docs/plugins/reference.md#moments-of-a-behavior) says when each runs and what a hook may do there.

- `event.tool` is the tool's full name, such as `shell_bash` or `fs_write_file`, and `event.args` its arguments. `tools=shell.tools` calls the hook for that plugin's tools only, and `tools=[shell.tools.shell_bash]` for the one. A regular expression over tool names works too.
- `tool_call` does not see calls that only read, such as reading a file or running `ls`. CLIO never holds those up for a hook.
- A `stop` hook can send the agent back at most 8 times in a row. Then the run ends as it is.
- A hook can only refuse more. It cannot allow what a rule or `tool_policy` denies.
- An exception inside a hook does not stop the agent, unless the hook is `@hook(..., fail_closed=True)`.
- Every matching event waits for your function. For `before_model` and `after_model`, that is every step of the agent.

There is no `session_start` or `session_end` hook in a script, because the script makes and ends the session itself. Do that work before `run()` or after it.

## Subagents

A subagent you define with `Subagent(...)` has your tools and hooks too, unless its `tools=[...]` names others. So has a subagent that works with the agent's own plugins. One that a plugin brings has only what its plugin gives it, and your hooks do not see its calls.

## When the script is gone

Your functions answer for as long as your script holds the session: until `run()` returns, or until you close a `session()`. The conversation stays, and someone may continue it in the app. Nothing waits for a script that has ended:

| | What happens |
|---|---|
| A tool | The call fails at once with `script_tools_offline`, and the agent goes on without it |
| A hook with `fail_closed=True` on `tool_call`, `prompt_submit`, `prompt_expansion` or `before_model` | It refuses, with `script_hooks_offline`. Give a hook that guards something this, as `no_force_push` has above |
| Any other hook | It is skipped, and the skip is recorded with the same reason |

A skipped hook is recorded with the same reason. If your script crashes, CLIO notices within about five seconds.

To answer for an earlier conversation again, open it with `Support.session(id=...)`. One script answers for a conversation at a time: the last one to open it.

## Errors

| Error | What to do |
|---|---|
| `AgentDefinitionError`: "put @tool above the function" | The list holds a plain function |
| `AgentDefinitionError`: "has no name the agent can use" | Replace `*args` or `**kwargs` with named parameters |
| `AgentDefinitionError`: "cannot be described as JSON" | Take plain data, and look the object up in the function |
| `AgentNotAvailable`: "tool ... is exposed by both" | Another plugin of the agent has a tool of that name. Rename yours with `@tool(name=...)` |
| `script_tool_failed` in a result | Your function raised, or returned something that is not plain data. The message says which |
| `tool_timeout` in a result | The call took longer than its `timeout` |
