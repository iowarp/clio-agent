---
title: "Plugins, agents, and MCP connectors"
description: "Extend CLIO with domain plugins, specialist agents, Model Context Protocol (MCP) tool servers, and external connectors."
source: https://clio.iowarp.ai/docs/plugins-and-connectors/
---

# Plugins, agents, and MCP connectors

Extend CLIO with domain plugins, specialist agents, Model Context Protocol (MCP) tool servers, and external connectors.

CLIO's standard agent ships with files, shell, literature/web search, documents, dashboards, and subagents. To add domain tools, scientific workflows, or external services, install **plugins** or connect **MCP tool servers**.

## Plugins and specialist agents

A **plugin** bundles any combination of:

- **Skills** — Domain procedures loaded automatically when relevant (or invoked with `/<plugin>:<skill>`).
- **Commands** — Reusable `/<plugin>:<name>` slash commands.
- **MCP tool servers** — Local or remote tools exposed to the agent.
- **Subagents and flows** — Specialist child roles or multi-agent patterns (`council`, `arena`, custom workflows).
- **Hooks and context injections** — Guardrails and dynamic workspace context.

### Pick an agent for a conversation

Open **New session** and pick either the default agent or any installed specialist agent. Each session remembers its own agent and plugin set.

### Add or remove plugins

Open **Settings → Plugins & marketplaces** to enable plugins for new sessions, or add/remove a plugin inside an active conversation. CLIO also imports Claude Code-compatible plugins directly (see [Commands and @ mentions](docs/commands.md#plugins-written-for-claude-code)).

## Connect an MCP tool server

CLIO speaks the standard Model Context Protocol (**stdio**, **Streamable HTTP**, and **SSE**).

1. Open **Settings → Tool servers (MCP)** (or edit `~/.config/clio-agent/mcp.yaml` for user-wide servers, or `.clio/mcp.yaml` for a single workspace).
2. Add the server's command (for local stdio servers) or URL (for hosted HTTP/SSE servers) and any required credentials.
3. Reload or start a turn — CLIO discovers the server's tools and prompts automatically. Inline API keys written in user `mcp.yaml` are moved into CLIO's protected secret store (`${secret.<key>}`) automatically.

```yaml title="~/.config/clio-agent/mcp.yaml"
servers:
  hdf5:
    command: uvx
    args: ["clio-kit-hdf5"]
  lab-wiki:
    url: https://wiki.example.edu/mcp
    headers:
      Authorization: "Bearer ${secret.lab_wiki_token}"
```

A server does not inherit CLIO's environment. It gets the search path, your folders, language, temp and proxy settings, and the variables its `env` names. For one of your machine's, such as an SSH agent, write `env: {SSH_AUTH_SOCK: "${SSH_AUTH_SOCK}"}`.

On Windows without its newer sandbox, a server you write here runs beside the agent's commands, and they can read the values of its `env` while it runs. CLIO asks you about that once, with your next message, and names the variables.

Point any message at a specific server's tools by typing `@<server>` in the composer.

## Connectors and OAuth services

Hosted connectors that use OAuth (such as GitHub, Globus, or external data catalogs) store their tokens in CLIO's secret vault and prompt you to sign in through the browser when first used. You can revoke or re-authenticate any connector under **Settings → Connections**.

## Turn a conversation into a plugin (`/capture` and `/optimize`)

After a conversation in which you worked out how something is done, such as reading an instrument's files or running a check, type `/capture`. You can add what to keep, or name other conversations with `@`. CLIO shows you the steps it found, asks which values change from run to run, and writes a plugin. You accept it on its [card](docs/plugins/ask-clio.md#read-the-card), and CLIO offers to try it beside a run without it. Later, `/optimize <plugin>` improves a plugin from the conversations that used it.

To have CLIO make something new, such as a tab or a rule, [ask for it](docs/plugins/ask-clio.md).

## Next steps

- [Browse the plugin marketplace](docs/extensions-catalog.md): Install curated scientific plugins and manage marketplaces.
- [Make a plugin of your own](docs/plugins/index.md): Ask CLIO for one, or write it in Python: tabs, tools, behaviors, viewers and more.
