---
title: "Choose a model"
description: "Choose where CLIO gets its language model, from a local server to a cloud API or a subscription."
source: https://clio.iowarp.ai/docs/connect-a-model/
---

# Choose a model

Choose where CLIO gets its language model, from a local server to a cloud API or a subscription.

The **model** is the AI that interprets your question and plans the work. CLIO
runs the tools and keeps the results. Installing CLIO does not supply a model,
a provider account or model usage.

*An interactive example is shown on the site version of this page.*

Use the connection you already have:

| You have | What to choose |
| --- | --- |
| A lab-provided model | Ask your administrator for its provider, address and model name. |
| A supported subscription | Choose Codex, Claude Code, or GitHub Copilot and follow its sign-in flow. |
| A cloud API account | Choose that provider and supply its API key. Provider charges and limits apply. |
| A model running on your computer | Start its local server, then choose LM Studio, Ollama, llama.cpp or vLLM. |

You can change models later. For a first analysis, choose a model that supports
using tools, rather than one limited to text completion.

## Choose a provider in the app

In Desktop or the web workspace, open **Settings → Models**:

1. Under **Provider and model**, choose the provider.
2. Complete its sign-in or key fields. An **Endpoint / API base** is the address
   of the model service; use your lab's address or the local server's address.
3. Choose a model. **Refresh model catalog** reloads the models the provider reports.
4. Choose **Apply provider and model**. The model control below the message box
   shows the connection used for that conversation.

Use the model settings in Desktop or Web. The legacy terminal UI is frozen and unsupported; do not use its old configuration shortcuts.

CLIO discovers the available models from the provider when it can. You can also type a model id yourself. CLIO has no built-in model list to go stale.

## Providers

The supported connections below have different account and setup requirements.

### On your machine

These providers can run on your own hardware. With a local server address, model
requests go to that local server. Tools can still contact outside services when
your task needs them; see [Where your data goes](https://clio.iowarp.ai/docs/privacy/). Start the model
server before you connect.

| Provider | What it needs | Default address |
|---|---|---|
| LM Studio | The LM Studio local server running, with a model loaded | `http://127.0.0.1:1234/v1` |
| Ollama | Ollama running | `http://127.0.0.1:11434` |
| llama.cpp server | A llama.cpp server running | `http://127.0.0.1:8088/v1` |
| vLLM | A vLLM server running | `http://127.0.0.1:8000/v1` |

Leave the model empty and CLIO uses the model the server reports as loaded. If your server listens on a different port or machine, change the base URL.

### Cloud APIs

| Provider | What it needs |
|---|---|
| OpenAI API | An API key (`OPENAI_API_KEY`) |
| Anthropic API | An API key (`ANTHROPIC_API_KEY`) |
| Azure OpenAI | An API key (`AZURE_API_KEY`), your resource URL, and an API version |
| Google Gemini | An API key (`GOOGLE_API_KEY`) |
| Google Vertex AI | Google Cloud credentials already set up on the machine, a project, and a location |
| AWS Bedrock | AWS credentials already set up on the machine, and a region (a profile name is optional) |
| NVIDIA NIM | An API key (`NVIDIA_NIM_API_KEY`) |
| OpenRouter | An API key (`OPENROUTER_API_KEY`) |
| Inception | An API key (`INCEPTION_API_KEY`) |
| AMSC MAG | An API key (`AMSC_MAG_API_KEY`) |

For Vertex AI and Bedrock, CLIO uses the credentials your machine already has (Google Application Default Credentials and the AWS credential chain). You do not paste a key.

### Subscriptions

| Provider | What it needs |
|---|---|
| Codex | Sign in with your ChatGPT or Codex account. Usage counts against your Codex plan. |
| Claude Code | A Claude Code subscription, signed in once on this machine. CLIO can start the sign-in from the provider settings, or run `claude auth login` in a terminal. |
| GitHub Copilot | Sign in with your GitHub account through the browser device flow in **Settings → Models**. |

### Research computing (ALCF)

| Provider | What it needs |
|---|---|
| ALCF Sophia | A Globus sign-in with your ALCF or Argonne identity |
| ALCF Metis | The same Globus sign-in as Sophia |
| ALCF Minerva | The same Globus sign-in as Sophia |
| ALCF Tara | The same Globus sign-in as Sophia |

## Automatic context and capability discovery

When you connect a model, CLIO performs a lightweight handshake against the provider to discover the model's real context window, maximum output tokens, tool-calling support, and vision support. Budgets for context compilation and compaction automatically adapt to the discovered limits rather than falling back to hardcoded defaults.

## Notes for specific providers

### LM Studio and Ollama

Start the local server first. In LM Studio, load a model and start its server. In Ollama, make sure the Ollama service is running and you have pulled a model.

### Claude Code

Check that `claude --version` works in a terminal, then sign in once: CLIO offers this in the provider settings, or run `claude auth login` in a terminal. CLIO uses your subscription through Claude Code, so no API key is needed.

### Codex

Choose Codex and sign in with your account when prompted. CLIO calls Codex directly. You do not need the Codex command-line tool.

### ALCF Sophia and Metis

CLIO signs in through Globus. Authenticate once per machine. The install script includes the support this needs. From a terminal, run the following using the Python in CLIO's environment:

```sh
# macOS
~/Library/Application\ Support/clio-agent/data/app/clio-agent/.venv/bin/python -m clio_agent.providers.argonne_auth authenticate
# Linux
~/.local/share/clio-agent/app/clio-agent/.venv/bin/python -m clio_agent.providers.argonne_auth authenticate
```

On Windows, use `%LOCALAPPDATA%\clio\clio-agent\.venv\Scripts\python.exe` in place of that path. Tokens refresh automatically afterward.

## For administrators: environment variables

For a headless server or a Docker container, set the provider before the backend starts.

| Variable | Meaning |
|---|---|
| `CLIO_LM_PROVIDER` | Provider id, such as `lm_studio` or `openai` (see the ids below) |
| `CLIO_LM_API_BASE` | Override the provider's base URL |
| `CLIO_LM_MODEL` | The model id to use |
| `CLIO_LM_API_KEY` | A fallback API key |

Provider ids: `lm_studio`, `ollama`, `llama_cpp`, `vllm`, `openai`, `anthropic`, `azure_openai`, `gemini`, `vertex_ai`, `bedrock`, `nvidia_nim`, `openrouter`, `codex`, `claude_code`, `argonne_sophia`, `argonne_metis`.

```sh
CLIO_LM_PROVIDER=openai OPENAI_API_KEY=sk-... clio start
```

## For administrators: configuration files

You can also set the provider in `config.yaml` with the keys `lm.provider`, `lm.api_base`, and `lm.model`. A value in the file wins over the environment variable. API keys are never read from config files. See [Configuration](docs/configuration.md).

## How API keys and sign-ins are stored

When you save an API key or finish a provider sign-in in the app, CLIO stores it in its
credential vault — your operating system's credential store (**macOS Keychain**,
**Windows Credential Manager**, or **Secret Service** on Linux) when available. When no
system credential store is available (for example, on a headless server), CLIO falls
back to a file (`0600` permissions, readable only by your user account) in your user
configuration folder, flags **Unencrypted file** as less secure in **Settings → Security**,
and offers **Use an encrypted vault** so you can protect saved sign-ins with a passphrase
instead. **Settings → Security** also offers **Migrate saved credentials** to move keys
from older files such as `provider_api_keys.json` or `~/.codex/auth.json` into the vault.

For each provider, CLIO looks for credentials in this order:

1. The key or sign-in stored in CLIO's vault.
2. The provider's own environment variable, such as `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`.
3. `CLIO_LM_API_KEY`.

![Settings, Providers showing Anthropic API, GitHub Copilot, and ALCF Sophia through Tara stored in Windows Credential Manager alongside On other machines status and sharing switches](plugin-asset://guide/captures/providers.webp)
*Settings → Providers reports where each key or sign-in is stored and whether it can be shared with another machine.*

When your work runs on a cluster or cloud host configured on [the Compute page](docs/compute/overview.md),
you can share chosen provider keys and sign-ins with that machine for a bounded time from
**Settings → Providers** or **Settings → Security**. See [Sign-ins and other machines](docs/credentials.md).

## Usage, delegated models, and spending controls

Open **Settings → Usage** to see what each connected account has used and has left:

| Account type | What you see |
| --- | --- |
| Subscriptions (Claude, ChatGPT) | Each rolling window (for example five-hour and weekly) with usage and reset time, updated from account replies. |
| Credit accounts (OpenRouter) | Remaining balance and key limit. |
| Metered API keys | Spend tracked for the workspace. |
| Local or site models | `unmetered`, with total tokens served. |

Every connected provider's models form CLIO's fleet. You pick the model for the main conversation; CLIO can pick a different model for delegated work (subagents, flows, or workflow steps). Under **Settings → Usage**, **CLIO may use this account for delegated work** starts on for subscriptions and free accounts and off for metered and credit accounts. If a usage window runs out on a delegated model, CLIO moves the work to another eligible model; if it runs out on the model you chose, the turn lists eligible alternatives and waits for you to switch.

## Next steps

- [Sign-ins and other machines](docs/credentials.md): See how CLIO stores credentials and shares them with a cluster or cloud host.
- [Working with files](docs/working-with-files.md): Bring datasets and documents into your workspace.
- [Troubleshooting](docs/troubleshooting.md): Fix a provider that will not connect.
