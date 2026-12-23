---
title: "Models and keys"
description: "Choose the model an agent runs on, how hard it thinks, the models of its helpers, and where the keys come from."
source: https://clio.iowarp.ai/docs/python/models-and-keys/
---

# Models and keys

Choose the model an agent runs on, how hard it thinks, the models of its helpers, and where the keys come from.

An agent runs on any model CLIO supports, from a hosted one to one on your own machine. This page shows how to choose it for an agent or for one run, and how its key gets there.

Needs CLIO newer than 0.9.7.8 ([check your version](docs/versions.md)).

## A complete script

This one asks several models the same question at the same time:

```python
class Reader(Standard):
    """A reader who answers a question in two sentences."""

    model = ClaudeCode("claude-haiku-5-5")  # the Claude Code CLI signed in on this machine
    effort = Effort.low
    max_turns = 10

QUESTION = "Why does a hash table need a good hash function?"

async def ask_all(
    models: list[Provider | None], question: str, effort: str | None
) -> list[RunResult]:
    settings = {"effort": effort} if effort else {}  # else the class's
    return await asyncio.gather(
        *(Reader.arun(question, model=model, **settings) for model in models)
    )
```

It is [`compare_models.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/compare_models.py), which prints each answer with its time, tokens and cost:

```bash
python compare_models.py claude_code/claude-sonnet-5-5 ollama/qwen3 --effort high
```

## Name a model

There is one class for each provider, and it takes the provider's own name of the model:

```py
from clio import Anthropic, ClaudeCode, Ollama, OpenAI
from clio.marketplace.default import Standard

class Triage(Standard):
    """Reproduces a bug report and fixes it."""

    model = ClaudeCode("claude-sonnet-5-5")          # every run of this agent

local = Triage(model=Ollama("qwen3"))                # the runs of this instance
local.run("...")
Triage.run("...", model=Anthropic("claude-sonnet-5-5"))      # this run
```

The nearest wins. When nobody names a model, the run uses the one that CLIO uses for new conversations. If there is none either, it stops with `MissingModel` before anything starts.

The classes, with the variable each key comes from, are in the [reference](docs/python/reference.md#provider_classes). [Choose a model](docs/connect-a-model.md) says how to get access to each.

For a command line, `Provider.parse` reads `<provider>/<model>` and works as an `argparse` type. An option that was left out is `None`, which leaves the class's model in place:

```python
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
```

CLIO accepts a model that the provider lists. Any other id is refused before the run starts, with `ModelNotReachable`. To see what CLIO has:

```py
import clio

with clio.connect() as client:
    for account in client.models.list():
        print(account.provider, [model.id for model in account.models])
```

A server of your own takes its address: `VLLM("qwen3-32b", api_base="http://gpu1:8000/v1")`.

## Keys

Providers get access in one of three ways:

| Provider | Access |
|---|---|
| `Anthropic`, `OpenAI`, `Gemini`, `OpenRouter` and others with a key | `api_key=`, else the key saved in CLIO, else the provider's usual variable, such as `ANTHROPIC_API_KEY` |
| `ClaudeCode`, `Codex`, `GitHubCopilot` and the ALCF gateways | a person signs in once, on the machine CLIO runs on |
| `Ollama`, `LMStudio`, `LlamaCpp`, `VLLM` | none: the address of the server, if it is not the usual one |

Give a key as a `Secret`, which is never printed:

```py
from clio import Anthropic, Secret

Anthropic("claude-sonnet-5-5", api_key=Secret.env("TEAM_KEY"))
```

The key goes with the run to whichever CLIO does the work, and is used for that conversation alone. It is kept in memory and never saved. [Set-up, secrets and CI](docs/python/setup-and-secrets.md) has the other places a `Secret` can come from.

When a key or a sign-in is missing, the run stops before it starts with `SetupRequired`, and `clio-agent setup <script>` asks for it.

## Effort and sampling

`effort` is how hard the model thinks: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` or `ultra`, as text or as `Effort.high`. A model offers some of these levels, and one it does not offer is refused. In a conversation it can change for one message: `chat.run("...", effort="max")`.

`sampling` is how the model picks its words, for the agent and its subagents:

```py
from clio import Sampling

Sampling(temperature=0.2, seed=7, max_tokens=8000)
```

A provider takes some of these values. One it does not take is left out of the request, and the server's log says so. No setting makes a run repeat exactly.

## Models for the other work

An agent's own model does not do everything. Two settings name the others, here from [`settings.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/settings.py):

```python
    model = ClaudeCode("claude-sonnet-5-5")
    fast_model = ClaudeCode("claude-haiku-5-5")  # titles and other helper work
    subagent_models = {delegation.subagents.explore: Main}  # the model above, not the fast one
```

- **`fast_model`** does CLIO's helper work, such as titles and judging a goal. Without it, CLIO uses the fast model you chose in its settings, else the small model of the same account, else the agent's own.
- **`subagent_models`** gives a subagent its model when the agent starts it without naming one. `Main` is the agent's own model, so it follows a run that changes `model`. A run's dict adds to the class's, key by key.
- **A subagent you define** says what it would like where you define it: `Subagent(..., prefers=Prefers(effort="high"))`.

Both settings take a model that CLIO can reach by itself, or one of the agent's own provider. They take no `api_key=`: set the provider's variable, or save the key in CLIO.

If a subagent's model is unavailable when it starts, or lacks something the subagent needs, the subagent runs on its usual model.

## Errors

| Error | What to do |
|---|---|
| `MissingModel` | Set `model` on the class or the run, or choose a model in CLIO |
| `SetupRequired` | A key or a sign-in is missing. Run `clio-agent setup <script>` |
| `ModelNotReachable` | The message says why: CLIO does not know a model of that name at the provider (check it against `client.models.list()`), or `api_base` is another than the one CLIO uses for the provider |
| `ProviderNotAllowed` | Your organization does not allow the provider. Use one of those the message names |
| `ProviderParseError` | The text is not `<provider>/<model>`; the message lists the providers |
| `TypeError` on `model` | It takes a provider class, not text. Use `Provider.parse(...)` for text |
