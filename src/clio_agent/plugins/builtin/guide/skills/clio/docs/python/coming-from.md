---
title: "Coming from LangChain, Flue or pi"
description: "The same small agent written with CLIO, LangChain, Flue and pi, and what differs between them."
source: https://clio.iowarp.ai/docs/python/coming-from/
---

# Coming from LangChain, Flue or pi

The same small agent written with CLIO, LangChain, Flue and pi, and what differs between them.

You can write the same small agent with each of these. This page shows it four times, then says what each one gives you that the others leave to you.

It compares CLIO with LangChain 1.7 for Python, Flue 2.3 and `pi-agent-core` 1.5, from their published source and documentation.

## The same program in each

The agent has one tool, a function that returns river levels, and one question to answer with it.

**CLIO**

```python
from clio import ClaudeCode, tool
from clio.marketplace.default import StandardAgent

LEVELS = {"boise": [2.1, 2.2, 2.4, 2.9], "payette": [1.8, 1.9, 1.7, 1.6]}

@tool(read_only=True)
def gauge_levels(river: str) -> list[float]:
    """Daily water levels, in metres, of one river: boise or payette."""
    return LEVELS[river]

class Hydrologist(StandardAgent):
    """A hydrologist who reads river gauges."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    tools = [gauge_levels]
    output_schema = dict[str, float]

result = Hydrologist.run("How far did each river rise or fall, first day to last?")
print(result.text)
print(result.output)  # for example {'boise': 0.8, 'payette': -0.2}
```

This is [`quickstart.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/quickstart.py). Run it with `python quickstart.py`.
**LangChain**

```python title="levels.py"
from langchain.agents import create_agent
from pydantic import BaseModel

LEVELS = {"boise": [2.1, 2.2, 2.4, 2.9], "payette": [1.8, 1.9, 1.7, 1.6]}

class Change(BaseModel):
    boise: float
    payette: float

def gauge_levels(river: str) -> list[float]:
    """Daily water levels, in metres, of one river: boise or payette."""
    return LEVELS[river]

agent = create_agent(
    "anthropic:claude-sonnet-5-5",
    tools=[gauge_levels],
    system_prompt="You are a hydrologist who reads river gauges.",
    response_format=Change,
)
question = "How far did each river rise or fall, first day to last?"
result = agent.invoke({"messages": [{"role": "user", "content": question}]})
print(result["structured_response"])
```
**Flue**

```ts title="levels.ts"

const LEVELS: Record<string, number[]> = {
  boise: [2.1, 2.2, 2.4, 2.9],
  payette: [1.8, 1.9, 1.7, 1.6],
};

function Hydrologist() {
  useModel('anthropic/claude-sonnet-4-6');
  useTool({
    name: 'gauge_levels',
    description: 'Daily water levels, in metres, of one river: boise or payette.',
    input: v.object({ river: v.string() }),
    run: ({ data }) => ({ output: LEVELS[data.river] }),
  });
  return 'You are a hydrologist who reads river gauges.';
}

await using flue = await start({ agents: [Hydrologist] });
const agent = init(Hydrologist, { id: 'levels' });
const receipt = await agent.dispatch('How far did each river rise or fall, first day to last?');
const reply = await agent.read(receipt);
console.log(reply.text);
```
**pi**

```ts title="levels.ts"

const LEVELS: Record<string, number[]> = {
  boise: [2.1, 2.2, 2.4, 2.9],
  payette: [1.8, 1.9, 1.7, 1.6],
};

const parameters = obj({ river: str() });
const gaugeLevels: AgentTool<typeof parameters> = {
  name: 'gauge_levels',
  label: 'Gauge levels',
  description: 'Daily water levels, in metres, of one river: boise or payette.',
  parameters,
  execute: async (_id, { river }) => ({
    content: [{ type: 'text', text: JSON.stringify(LEVELS[river]) }],
    details: {},
  }),
};

const models = createModels();
models.setProvider(anthropicProvider());
const model = models.getModel('anthropic', 'claude-sonnet-4-6');
if (!model) throw new Error('Model not found');

const agent = new Agent({
  initialState: {
    systemPrompt: 'You are a hydrologist who reads river gauges.',
    model,
    tools: [gaugeLevels],
  },
  streamFn: models.streamSimple.bind(models),
});
agent.subscribe((event) => {
  if (event.type === 'message_update' && event.assistantMessageEvent.type === 'text_delta') {
    process.stdout.write(event.assistantMessageEvent.delta);
  }
});
await agent.prompt('How far did each river rise or fall, first day to last?');
```

The CLIO and LangChain versions return typed data. The Flue and pi versions return the answer as text.

## What differs

| | CLIO | LangChain | Flue | pi |
|---|---|---|---|---|
| What it is | An agent application you can also drive from Python | A library of agent and model building blocks | A framework for building agents and deploying them | A small library: the agent loop, its events and its state |
| Language | Python | Python; LangChain.js is separate | TypeScript | TypeScript |
| Where the agent runs | In a CLIO server, which the script finds or starts | In your process | In your process (`start()`, `flue run`), or in the server you build and deploy | In your process |
| Tools you start with | Files, shell, web, browser, documents, plots, literature, subagents | None; you add tools or middleware | Subagent delegation; file and shell tools once you attach a sandbox | None |
| What holds a shell command | A write fence of the operating system, on by default where the system can enforce it | You add the shell tool and choose its policy: the host (the default), the Codex sandbox or Docker | The sandbox you attach: emulated in memory, the host without isolation, or a remote provider | Nothing is built in, because there is no shell tool |
| Typed result | `output_schema` on the agent or the run | `response_format` on the agent | `result` on a prompt made inside a tool | You write it, for example as a tool |
| Following the work | The CLIO app shows the script's conversations | You bring your own interface or tracing | You bring your own interface, with a client SDK and React hooks to build it | You bring your own interface, from its events |

## What each does well

**LangChain** suits a program that wants an agent as one component inside it. There is no server, it has integrations for many model providers, and middleware lets you change each step of the loop. Its agents are LangGraph graphs, so you can combine them with fixed steps, branches and loops, and save their state with a checkpointer.

**Flue** suits an agent that is part of a product. The same agent function runs from the command line, in a script, or deployed on Node.js or Cloudflare Workers, with adapters for chat services such as Slack and Teams. Its hooks run again as the agent works, so tools can appear when your saved state allows them. Its [durability guide](https://flueframework.com/docs/guide/durability/) states what happens to accepted work after a crash.

**pi** suits someone who wants to build the harness. You get the loop, streamed events, hooks before and after each tool call, and messages that steer a running agent, and you decide the rest. Flue is built on it.

**CLIO** suits work on files and data, where you want a capable agent now and to see what it did. The agent arrives with its tools, a fence and a [marketplace of plugins](docs/python/define-an-agent.md), and a run gives back its [files, changes and cost](docs/python/results.md). You can open the same conversation in the app.

## What CLIO does not do

- **Orchestrate agents from a script.** Chains and graphs are not part of this SDK yet. You can call one agent after another in plain Python, or write a [flow in a plugin](docs/sdk/flows.md), which the server runs. If the graph is the point of your program, LangGraph is made for it.
- **Run without a server.** A script starts one when none is running, which takes a few seconds. `Local(in_process=True)` puts it inside your script instead, but [a process can start it only once](docs/python/where-clio-runs.md#inside-your-script).
- **Rent a sandbox.** The agent works in a folder of the machine CLIO runs on. That can be [another machine](docs/python/remote-ssh.md), but CLIO has no adapter for remote sandbox providers as Flue has.
- **Keep your functions after the script ends.** Tools and hooks written in a script answer only while it runs. [Put them in a plugin](docs/plugins/write-a-file.md) to have them always.
- **Offer a library for other languages.** The script SDK is Python only.

## Where to find what you know

| You know | In CLIO |
|---|---|
| LangChain `create_agent(model, tools, system_prompt=...)` | A class below `StandardAgent`, with `model`, `tools` and [`instructions`](docs/python/bring-your-own.md) |
| LangChain `agent.invoke(...)`, `agent.stream(...)` | `Hydrologist.run(...)`, `Hydrologist.stream(...)` |
| LangChain `response_format`, `result["structured_response"]` | [`output_schema`](docs/python/results.md), `result.output` |
| LangChain middleware around a tool call | [`@hook(On.tool_call)` and `@hook(On.tool_result)`](docs/python/tools-and-hooks.md#hooks) |
| LangChain `HumanInTheLoopMiddleware` | [`Attended(question=..., permission=...)`](docs/python/answer-the-agent.md) |
| LangChain checkpointer and thread | `Hydrologist.session()`, and `session(id=...)` to continue one |
| Flue `useModel`, `useTool`, `useSkill` | `model`, `tools`, `skills` on the class |
| Flue `useSandbox(local())` | `workspace=` and [`Sandbox(...)`](docs/python/sandbox-and-network.md) |
| Flue `init(Agent, { id })`, then `dispatch` and `read` | `Hydrologist.session()`, then `run(...)` on it. CLIO makes the id |
| Flue's returned string, pi's `systemPrompt` | The class's docstring for its role, and `instructions` for the rest |
| pi `beforeToolCall`, `afterToolCall` | `@hook(On.tool_call)`, `@hook(On.tool_result)` |
| pi `agent.subscribe(...)` | `Hydrologist.stream(...)`, which yields the run's events |

To start without CLIO's tools and instructions, as LangChain and pi do, subclass [`BareboneAgent`](docs/python/define-an-agent.md) instead of `StandardAgent`.
