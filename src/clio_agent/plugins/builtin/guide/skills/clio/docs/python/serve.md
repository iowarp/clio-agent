---
title: "Serve an agent to others"
description: "Offer an agent you wrote to any A2A client at an address, or to an editor over ACP, from the script that defines it."
source: https://clio.iowarp.ai/docs/python/serve/
---

# Serve an agent to others

Offer an agent you wrote to any A2A client at an address, or to an editor over ACP, from the script that defines it.

`run` is for your own script. `serve` offers the agent to programs that are not CLIO: over A2A, at an address with an agent card, or over ACP, as a program that an editor starts. The script is the server, and behind it the agent runs as it does for `run`: on the CLIO that `on=` names, with the settings you give.

Needs CLIO newer than 0.9.7.8.

## A complete script

[`serve_agent.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/serve_agent.py) serves one agent both ways:

```python
from clio import ClaudeCode, Provider, Secret
from clio.marketplace.default import StandardAgent
from clio.serve import A2A, ACP, A2ASkill

class Triage(StandardAgent):
    """A bug triager that reproduces a report and says what is wrong."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    max_turns = 200  # the model steps of one caller's whole conversation

def over_a2a(port: int, model: Provider | None) -> None:
    """Serve at an address, to callers that have the token."""

    Triage.serve(
        A2A(
            port=port,
            token=Secret.env("TRIAGE_TOKEN"),
            skills=[
                A2ASkill(
                    "triage",
                    "Reproduces a bug report and names its root cause.",
                    tags=("bugs", "python"),
                )
            ],
        ),
        model=model,
    )

def over_acp(model: Provider | None) -> None:
    """Serve on this program's stdin and stdout, to the editor that started it."""

    Triage.serve(ACP(), model=model)
```

```sh
export TRIAGE_TOKEN=$(openssl rand -hex 32)
python serve_agent.py --port 9100
```

`serve` works on the class and on an instance, and takes the settings `run` takes (`on`, `workspace`, `model` and the rest). They are the same for every caller. It returns when it is stopped: with Ctrl-C, with SIGTERM or, over ACP, when the client closes the program. What still runs is cancelled then.

From code of your own, `serve(..., block=False)` returns at once. `url` on what it returns is the address, and `stop()` or leaving its `with` block ends it. `await Triage.aserve(...)` is the async form, which stops when it is cancelled.

## Over A2A

Any A2A client can call the agent. Its card is at `/.well-known/agent-card.json`, and says where requests go. With the [protocol's Python SDK](https://github.com/a2aproject/a2a-python):

```py
import asyncio, os
import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers import get_artifact_text, new_text_message
from a2a.types import Role, SendMessageRequest

async def main() -> None:
    headers = {"Authorization": f"Bearer {os.environ['TRIAGE_TOKEN']}"}
    async with httpx.AsyncClient(headers=headers, timeout=None) as http:
        card = await A2ACardResolver(http, "http://127.0.0.1:9100").get_agent_card()
        client = ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)
        message = new_text_message('parse_duration("90") returns 0', role=Role.ROLE_USER)
        async for reply in client.send_message(SendMessageRequest(message=message)):
            print(get_artifact_text(reply.task.artifacts[0]))

asyncio.run(main())
```

Or as plain HTTP:

```sh
curl -s http://127.0.0.1:9100/ \
  -H "Authorization: Bearer $TRIAGE_TOKEN" -H "Content-Type: application/json" \
  -H "A2A-Version: 1.0" \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
       "role": "ROLE_USER", "messageId": "1",
       "parts": [{"text": "parse_duration(\"90\") returns 0"}]}}}'
```

The reply is a task, whose artifact holds the answer as text. With an [`output_schema`](docs/python/results.md), the typed value is there too, as a data part. The protocol keeps every number as a floating-point one: `3` arrives as `3.0`, and a whole number beyond 2^53 loses digits.

The server is the one of the protocol's SDK. It speaks A2A 1.0 and, at the same address, 0.3, which is what a request without the `A2A-Version` header is in. Both are on the card.

| `A2A(...)` | What it is |
|---|---|
| `port` | Where to listen. `0` takes a free port |
| `host` | The address to listen on. Default: `127.0.0.1`, this machine only |
| `token` | The bearer token every request must carry, also the one for the card |
| `open` | `True` answers anyone who reaches the address |
| `name`, `description` | What the card says. Default: the agent's name and docstring |
| `skills` | What the card says it can do: `A2ASkill(id, description, name=, tags=, examples=)`. A skill without tags has its id as one. Default: one skill, the agent itself |
| `public_url` | The address callers use, when a proxy stands in front |

An address that others can reach needs a `token`. Without one, `A2A` raises a `ValueError` unless you say `open=True`, because whoever reaches the agent can have it run commands. On `127.0.0.1` a token is not required, but any program on this machine can then call the agent. The server speaks HTTP: put a proxy with TLS in front when the network is not yours alone, and give its address as `public_url`.

### Conversations and tasks

- **A context is a conversation.** A message without a `contextId` starts one, and the reply names it. Send that `contextId` with the next message to go on, also after your script was started again. Whoever knows the id is in the conversation, so let the agent choose it, or choose one that cannot be guessed.
- **Callers are separate.** Each context is a conversation of its own. All callers carry the same token, so the agent cannot tell them apart: whoever knows the id of a task or a context can use it, and `ListTasks` lists the tasks of the `contextId` it names and is refused without one. The agent's [memory](docs/python/settings.md) is off, since it would recall what another caller said; `memory=True` turns it on.
- **The folder is shared.** Every caller's work happens in the `workspace` you give. `workspace=Scratch()` gives each conversation a new folder, removed when serving stops. Its conversations go with it.
- **One task at a time.** While a context works on a task, another message to it is refused. Work that can go on side by side belongs in contexts of its own.
- **Streaming.** `SendStreamingMessage` sends the text as the agent writes it. The last artifact update, with `lastChunk`, replaces it with the whole answer, without what else the agent said on the way.
- **Later.** `SendMessage` waits for the answer unless its `configuration` has `"returnImmediately": true`. Ask for the task with `GetTask`, follow it with `SubscribeToTask`, stop it with `CancelTask`. The server keeps the last 1000 tasks, and none when your script is started again; the conversations stay.

The agent takes text only: a file or data part is refused. It sends no push notifications.

### When the agent asks

A question ends the request with the task's state `TASK_STATE_INPUT_REQUIRED` and the question as its message. Send the answer as a message with that `taskId`. A caller has a day to answer; then the agent goes on without.

**An A2A caller cannot approve a tool call.** It is a program, so the agent is allowed what it asks for, within [its sandbox](docs/python/sandbox-and-network.md) and your deny rules, as in any run that nobody watches. To decide yourself, give `attended=` the [functions that answer](docs/python/answer-the-agent.md). `ask_caller` in the place of one leaves its requests to the caller:

```py
from clio import Attended
from clio.serve import A2A, ask_caller

Triage.serve(A2A(port=9100), attended=Attended(question=ask_caller, permission=my_rules))
```

`Attended(timeout=...)`, 60 seconds unless you change it, is then also how long the caller has.

### Call it from CLIO

An agent in another CLIO calls it as a peer, with the address of the card and the token: see [The coder and other peers](docs/python/peers.md).

## Over ACP

An ACP client, such as an editor, starts the script and talks to it on stdin and stdout, in version 1 of the protocol. The agent's side of it is the one of the [protocol's Python SDK](https://github.com/agentclientprotocol/python-sdk). In the client's settings, give the command and its arguments: `python` and `/path/to/serve_agent.py --acp`.

- The client names the folder, and the agent works there. `workspace=` is refused.
- Each ACP session is a conversation. Its id is the CLIO session's, so the client can load it again later. The client then gets the whole conversation: what was said, and each tool call with its result.
- A prompt is text, links to files, and files sent inside it. Images and sound are refused, as the agent says when it introduces itself.
- The person in the editor answers the agent: permission for each call that can change something, and its questions. A client that shows no questions (it does not say it supports elicitation) has the agent told so, and the agent goes on. `attended=` puts your functions in the person's place, and `approval=` says what is asked, as for [any run you answer](docs/python/answer-the-agent.md).
- Tool calls are sent with their input, status and result.
- The client's `session/cancel` stops the run at CLIO, and the prompt is answered `cancelled`. `$/cancel_request` for the prompt stops the run too, and the prompt is answered with the protocol's error for it, `-32800`. When the client leaves (it closes stdin), what still runs is cancelled and the script ends. A client that kills the script without either leaves the run going at CLIO until it ends by itself.
- The agent has the MCP servers its class defines (`mcp = [McpServer(...)]`). Servers a client offers are not used: ACP gives an agent no way to decline them, so the session opens, the first answer starts with a note that names them, and a line on stderr says the same.

While it serves, what your script prints goes to stderr, because stdout belongs to the protocol. Print nothing to stdout before you call `serve`.

If CLIO is not running, the script starts it. That can take longer than a client waits, so start CLIO once before you point an editor at the script.

To call the agent from CLIO itself, serve it over A2A. A program that CLIO starts over ACP runs inside CLIO's sandbox, which keeps it from reaching the CLIO that started it: the script would need another CLIO to run on, whose address the sandbox lets through. When a turn is cancelled there, CLIO tells the program and gives it 5 seconds to stop its own run.

## Errors

| What you see | What it means |
|---|---|
| `ValueError` from `A2A(...)` | Others can reach the address, and there is neither `token` nor `open=True` |
| `ValueError` that names `ask_caller` | An A2A caller cannot give a permission or fill in a form |
| `OSError` that names the port | Something else listens there |
| `SecretUnavailable` | The variable, file or saved secret of `token` is not there |
| `TypeError` that names an external agent | `serve` offers agents that CLIO runs, not a peer |
| [`ServerSetupError`](docs/python/errors.md) | The agent cannot run on this machine. Over A2A, `serve` raises it at the start. Over ACP, the client is told when it opens a session |

What a caller sees:

| What it gets | What it means |
|---|---|
| HTTP 401 | The bearer token is missing or wrong |
| HTTP 403 | There is no token, and the request was not sent to this machine's own address |
| HTTP 415 | The request is not `application/json` |
| A task in state `TASK_STATE_FAILED` | The run failed. The message has the [error's code](docs/python/errors.md) and text |
| `agent_unavailable` in that message | The agent could not run at all. The caller is told no more; your script's stderr has the reason |
| Error `-32001`, `-32002` | There is no such task, or it has ended and cannot be cancelled |
| Error `-32004` | The context still works on another task, the task asks nothing, or `ListTasks` names no context |
| Error `-32005` | The message holds something other than text |
| Error `-32009` | The method is not one of the version that the `A2A-Version` header names; without the header that is 0.3 |
| Over ACP, an error for `session/prompt` | The run failed. The message says why, and `data.error` has the code |
