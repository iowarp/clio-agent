<p align="center">
  <img src="branding/clio/wordmark.svg" alt="CLIO — an AI workspace for scientific data" width="320">
</p>

<p align="center">
  <a href="https://clio.iowarp.ai"><strong>Website & downloads</strong></a> ·
  <a href="https://clio.iowarp.ai/docs/">User guide</a> ·
  <a href="https://github.com/iowarp/clio-agent/releases/latest">Latest release</a>
</p>

CLIO is an **AI workspace for scientific data**, part of [IOWarp](https://iowarp.org).
Work with files, analysis, visualizations and documents in **Desktop or your browser**.
Connect a local model, a provider account, or a model service from your lab.

| Use the app | Use the CLIO SDK |
| --- | --- |
| Work with an agent in Desktop or your browser: its files, plots, documents and permission questions are in front of you. | Define an agent in a script, run it, and get back its answer, its files and typed data. |
| [Get the app](#get-the-app) | [The CLIO SDK](#the-clio-sdk-run-an-agent-from-python) |

Both run the same agents, on the same marketplace of plugins, tools and flows. They inspect
HDF5, Parquet and CSV data, remember across conversations, and work where your data lives:
on this computer or on a remote one.

## Get the app

Download the installer for Windows, Apple Silicon macOS or Linux from
**[clio.iowarp.ai](https://clio.iowarp.ai/#download)**. Choose a **bundled** one: it includes
the CLIO service and its runtimes. Then open **CLIO Desktop** and choose a model. Or install
it from a terminal:

```sh
curl -fsSL https://clio.iowarp.ai/desktop.sh | bash      # Linux and macOS
```

```powershell
irm https://clio.iowarp.ai/desktop.ps1 | iex             # Windows
```

The **[installation guide](https://clio.iowarp.ai/docs/install/)** has the supported systems,
other releases, remote deployment and the first launch. An assistant such as Claude Code can
follow the **[instructions for AI assistants](https://clio.iowarp.ai/install.md)**. For a
browser or a server, see [other ways to install](#other-ways-to-install).

## The CLIO SDK: run an agent from Python

```sh
pip install "clio-agent[claude-code]"
```

You need Python 3.12 or later. The package is `clio-agent` and the module is `clio`; the PyPI
package named `clio` is unrelated. The `claude-code` extra is for the model used below, the
Claude Code CLI signed in on your machine. Leave it out for another provider.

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

Save it as `quickstart.py` and run `python quickstart.py`. The agent decides for itself to
call `gauge_levels`, which runs in your script. What the script gets without asking:

- **A workspace and a fence.** The agent works in the folder you run the script from, or in
  `workspace="~/src/app"`, with a shell, the web and its other tools. Where the system can
  enforce it, a write fence keeps its commands to that folder and temporary ones.
  [Change what it may write and reach](https://clio.iowarp.ai/docs/python/sandbox-and-network/).
- **Any provider.** `model` is one class per provider: `Anthropic`, `OpenAI`, `Gemini`,
  `Ollama`, `VLLM` and more. One that takes a key reads it from its usual variable, such as
  `ANTHROPIC_API_KEY`.
- **Typed results.** `result.output` has the type you gave, and the agent corrects a value that
  does not fit. The answer in prose, the
  [changed files and the cost](https://clio.iowarp.ai/docs/python/results/) are there too.
- **Its own tools.** A Python function with `@tool` is a tool, and one with `@hook`
  [checks what the agent does](https://clio.iowarp.ai/docs/python/tools-and-hooks/).
- **Other agents.** `peers = [ClioCoder]` lets your agent hand coding to CLIO's coder, and an
  agent at an address is a peer in a few lines. `Hydrologist.serve(A2A(port=9100))`
  [offers your agent to others](https://clio.iowarp.ai/docs/python/serve/) over A2A, or to
  an editor over ACP. [The coder and other peers](https://clio.iowarp.ai/docs/python/peers/).
- **A server you do not manage.** The script uses the CLIO you have open, or starts one and
  stops it at the end. [It can also run elsewhere](https://clio.iowarp.ai/docs/python/where-clio-runs/),
  on a machine you reach over SSH for example.

A script's run asks nobody. Permissions are granted, for folders outside the workspace too,
except what your own rules deny. A script can
[answer the agent itself](https://clio.iowarp.ai/docs/python/answer-the-agent/) instead.

Go on with the **[CLIO SDK guide](https://clio.iowarp.ai/docs/python/)**, the
**[example scripts](examples/sdk/README.md)**, or
[what differs from LangChain, Flue and pi](https://clio.iowarp.ai/docs/python/coming-from/).

## Other ways to install

### Web and servers

For a browser deployment, use the published Web image. From a clone of this repository:

```sh
docker compose up clio-web
# Open http://localhost:8080
```

The UI is published on this computer only. To open it from other machines, set
`CLIO_WEB_BIND=0.0.0.0` and `CLIO_GACT_BEARER_TOKEN=<secret>`, then connect by
address with that token.

For a local service with Web, run the install script **without** `--desktop`
(`-Desktop` on Windows), then run `clio` or `clio web`. Use `clio start` for a
headless service, and `clio status`, `clio stop` and `clio logs` to manage it.
The script provisions Python and uv; a release install needs no Git or Go.

**The legacy TUI is frozen and unsupported as of 0.9.5.1.** Do not use it to install, run or
verify current CLIO. New releases do not ship its binaries or Docker image. Its
[source and integration notes](docs/tui/README.md) remain for a future upgrade.

### Contributors and backend-only installations

`--source` installs `main`; `--dev --source` installs `develop`; add `--ref <ref>`
to select a branch, tag or commit. On Windows use `-Source`, `-Dev` and `-Ref`.
Source mode needs Git and installs the service without building a frontend. See
[contributor setup](docs/CONTRIBUTOR_QUICKSTART.md) for Web/Desktop development.

CLIO 0.9.7.8 uses standard Python 3.14 with the GIL enabled. For a persistent
backend-only installation with the verified SDK roots:

```sh
uv tool install --python 3.14 --with dspy==3.4.0 --with fastmcp==4.2.4 --with fastmcp-tasks==4.2.4 --with mcp==2.3.0 clio-agent==0.9.7.8
clio-agent serve
```

Reserve `uvx` / `uv tool run` for disposable checks. The [installer reference](install/README.md)
covers paths, version selection, lifecycle commands and uninstalling.

## Documentation and contributing

The **[website](https://clio.iowarp.ai/docs/)** documents installation, models, workspaces,
plugins, Python and examples. In this repository:

- [Architecture](docs/CLIO_AGENT_ARCHITECTURE.md) and [repository documentation index](docs/README.md)
- [Contributor quick start](docs/CONTRIBUTOR_QUICKSTART.md) and [AGENTS.md](AGENTS.md)
- [Adding tools](docs/MCP_TOOL_INTEGRATION.md) and [plugins, agents and flows](docs/PLUGINS_AND_FLOWS.md)
- [Roadmap](docs/design/roadmap.md)

## License and citation

BSD-3-Clause.

```bibtex
@software{clioagent2026,
  title  = {CLIO Agent: Autonomous Agent for Scientific Data Management},
  author = {IOWarp Team},
  year   = {2026},
  url    = {https://github.com/iowarp/clio-agent},
}
```
