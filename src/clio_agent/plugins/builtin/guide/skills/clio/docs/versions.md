---
title: "Features and versions"
description: "Check which version of CLIO you are running, see what each release includes, and understand how features depend on your connection."
source: https://clio.iowarp.ai/docs/versions/
---

# Features and versions

Check which version of CLIO you are running, see what each release includes, and understand how features depend on your connection.

These guides describe the current CLIO release. If a control or capability is
missing from your installation, check which version you are running and compare
it with the release summaries below.

## Check your installed version

1. Check the app's version in its **About** or update information.
2. Open **Settings → Desktop → App updates** to inspect and install available
   stable updates.
3. If you connect Desktop or Web to a remote lab service, ask its administrator
   which Agent version is running. Updating Desktop alone does not update a
   remote CLIO service.

Browse the full [release list](https://github.com/iowarp/clio-agent/releases)
for release notes, checksums and installers. App updates offer stable releases;
to try a beta release, install it directly from its release page.

## What each release includes

### CLIO 0.9.7 and 0.9.7.x

- **Built-in web and scholarly literature search**: `web_search`, `web_fetch`,
  `literature_search` and `literature_lookup` query hosted web sources and
  scholarly databases (OpenAlex, Crossref, arXiv, Europe PMC, OSTI.gov,
  DataCite, OpenCitations and Semantic Scholar) with no local search server.
- **Deep research reports**: multi-researcher deep research with an independent
  critic, full citations and verified reports.
- **Connectors and live MCP apps**: packaged [connectors](docs/connectors.md)
  and interactive [apps](docs/apps.md) that open in tabs, accept comments and
  link to tables in dashboards, plus relay compute endpoints on
  [the Compute page](docs/compute.md).
- **Credential vault and cross-machine sign-ins**: OS keyring storage with an
  encrypted-vault option and an **Unencrypted file** fallback when no keyring
  is available, plus time-limited sign-in sharing and token renewal across
  clusters and cloud hosts ([Sign-ins and other machines](docs/credentials.md)).
- **Helper model, tour and localization**: fast helper-model selection in
  **Settings → Models**, a first-launch guided tour, and English, Spanish,
  Japanese and Greek interface translations.
- **0.9.7.5 to 0.9.7.8 updates**: scheduled-run APIs (`/v1/schedules`),
  background marketplace updates with version compatibility floors,
  [Compute](docs/compute.md) and plugin pages available before choosing a model,
  a single GitHub sign-in shared across Copilot, data sources and `gh`,
  `run_python` (replacing `run_code`), and install-local staging on Windows so
  non-`C:` installs do not stage inside the system temporary folder.

### CLIO 0.9.6

- **Notebook interface for Desktop and Web**: side-by-side tabs for files,
  sources, artifacts, activity, terminal and browser, plus a conversation rail
  showing context usage, goals, questions, todos and running work.
- **Signed and notarized macOS app and faster installs**: prebuilt agent
  runtimes across Windows, macOS and Linux, and an Apple-notarized macOS
  desktop app that needs no Xcode Command Line Tools.
- **Scripts and live data streams**: Python [scripts](docs/scripts.md) that call
  the agent's tools (including background scripts), and live
  [streams](docs/live-sources.md) that update dashboards automatically.
- **Long-conversation controls**: editable session plans in **Work**,
  deferred tool loading, and context recall after compaction.
- **Papers, comments, data and storage**: the LaTeX [paper workspace](docs/papers.md),
  [comments](docs/comments.md) on documents, figures and web pages, the
  [NDP](docs/files/ndp.md) agent, the HDF5 slice viewer, and Google Drive sign-in.
- **Default port and store upgrade**: default port moved from `8100` to
  `17800`; upgrading from `0.9.5.1` or earlier moves the old store aside
  (workspace files are untouched).

### CLIO 0.9.5

- **Plugins and the Agent SDK**: the plugin, agent-class, [flow](docs/flows.md)
  and workflow model built on the shared task layer.
- **Subagents and conversation forking**: delegation with read-only roles and
  conversation or workflow-step forking.
- **Science log**: linked questions, hypotheses, experiments, observations and
  conclusions tied to recorded evidence.
- **Unified OS installer**: one installer per operating system with CLIO-owned
  Python and `uv` runtimes (`0.9.5.1` froze the legacy terminal UI).

## How features depend on your connection

What you can run depends on three things:

- **Selected model**: local and hosted models differ in tool calling, context
  length and vision support.
- **Connected CLIO service**: a remote or lab server determines the backend
  version, available compute endpoints and sandbox policy.
- **Installed plugins and connectors**: specialist capabilities such as
  [National Data Platform](docs/files/ndp.md), [KiCad](docs/kicad.md),
  [IBM Quantum](docs/ibm-quantum.md) or [Ocean and weather](docs/ocean-and-weather.md)
  require their plugin or connector and any institutional account or credentials
  they use.

[CLIO from Python](docs/python/index.md) needs a CLIO release newer than 0.9.7.8, and a script
and the CLIO it runs on must be the same version.

For a source installation, see [Server and terminal setup](docs/server-setup.md#from-source).
