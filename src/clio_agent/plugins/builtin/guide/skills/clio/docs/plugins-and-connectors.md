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

Point any message at a specific server's tools by typing `@<server>` in the composer.

## Connectors and OAuth services

Hosted connectors that use OAuth (such as GitHub, Globus, or external data catalogs) store their tokens in CLIO's secret vault and prompt you to sign in through the browser when first used. You can revoke or re-authenticate any connector under **Settings → Connections**.

## Turn a conversation into a plugin (`/capture` and `/optimize`)

Once you have worked out a reusable procedure in a conversation — reading instrument files, running checks, or producing standard figures — run `/capture` (optionally with what to keep, or `@` references to other sessions). CLIO extracts the general steps, turns concrete paths and thresholds into inputs, builds a plugin in your **Private local marketplace**, runs a reviewer check, and offers a side-by-side trial before adding it. Run `/optimize <plugin>` later to refine a plugin from conversations that used it.

## Next steps

- [Browse the plugin marketplace](docs/extensions-catalog.md): Install curated scientific plugins and manage marketplaces.
- [Build your own plugin (SDK)](docs/sdk/plugins.md): Package custom skills, tools, flows, and hooks.
