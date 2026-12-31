# CLIO documentation map

One line per page of the CLIO docs that ship with this version: its path, title and
description, grouped as the docs sidebar groups them. Load a page with
`load_skill("clio", files=["docs/<path>.md"])`. The site address of a page is
https://clio.iowarp.ai/docs/<path>/ (an `index` page is its folder).

## Get started

- `docs/index.md`: **Start here**. A practical introduction to CLIO for researchers, from a first question to a result you can inspect and share.
- `docs/install.md`: **Install CLIO**. Install CLIO on Windows, macOS or Linux, as the desktop app, from a terminal, on a remote computer, or with your AI assistant.
- `docs/connect-a-model.md`: **Choose a model**. Choose where CLIO gets its language model, from a local server to a cloud API or a subscription.

## Everyday workspace

- `docs/sessions.md`: **Start and steer a conversation**. Ask a question, set the scope, review decisions and keep work in one conversation.
- `docs/workspace-panels.md`: **Your workspace: conversation, data and results**. Find your files, open a result beside the conversation and keep track of work that needs you.
- `docs/working-with-files.md`: **Working with files**. Attach, inspect, edit, and export datasets, figures, PDFs, Office documents, and remote object-store files in your CLIO workspace.
- `docs/knowledge-bases.md`: **Knowledge bases**. Index project papers, protocols, lab notes, and manuals into a searchable workspace knowledge base for grounded answers with citations.
- `docs/commands.md`: **Commands and @ mentions**. Run a command with /, bring in a subagent, workflow, flow or tool server with @, and write your own commands.
- `docs/comments.md`: **Comment on results**. Mark the part of a document, figure, web page or answer you mean, and say what to change.
- `docs/search.md`: **Search your work**. Find matching conversation passages and files, or ask the read-only CLIO Search assistant.
- `docs/memory.md`: **Memory across sessions**. What CLIO remembers about you and your workspaces, how to search past sessions, and how to inspect the sources behind any answer.
- `docs/science-log.md`: **Science log**. Ask CLIO to answer a question by experiment, then follow its ideas, runs, checks, findings and report in the Science log.
- `docs/following-work.md`: **Follow work in progress**. See what is running, what is waiting for you and which results are ready to inspect.

## Research, notebooks & apps

- `docs/literature-and-web-search.md`: **Literature and web search**. Search scholarly databases for papers, preprints, citations, and datasets, or search the web and read pages directly from CLIO.
- `docs/deep-research.md`: **Run deep research**. Ask a question in Deep research mode to get a sourced report whose claims an independent critic checked against the pages they quote.
- `docs/notebooks-and-browser.md`: **Marimo notebooks and browser**. Build and interact with reactive Marimo Python notebooks, share live web pages with CLIO, sign in to sites yourself, and control which sites the agent may load.
- `docs/dashboards.md`: **Explore charts and dashboards**. Read a finding alongside linked plots, maps and the underlying table.
- `docs/interactive-apps.md`: **Interactive apps and desktop control**. Launch rich interactive applications inside CLIO's side panel or let CLIO drive local desktop software when no CLI or API exists.
- `docs/papers.md`: **Write a paper**. Ask for a LaTeX paper, read its source beside the built PDF, comment on either and follow its versions.

## Scientific domains & data

- `docs/data-sources/ndp.md`: **National Data Platform**. Search National Data Platform catalogs, connect institutional Endpoints, sample live streams, and publish datasets back from CLIO.
- `docs/simulation-and-chemistry.md`: **Simulation, CAD, and chemistry**. Run parametric CAD (CadQuery), CFD and finite-element solvers, ParaView 3D visualization, and Quantum ESPRESSO / DFT chemistry calculations with CLIO.
- `docs/kicad.md`: **Design a circuit board with KiCad**. Turn on the KiCad connector, let the agent design a board from a brief, and watch and steer it in the board, schematic, BOM, checks, stackup and parts views.
- `docs/ibm-quantum.md`: **Quantum programs with IBM Quantum**. Turn on the IBM Quantum connector, let the agent write and simulate Qiskit programs on this machine, see circuits, layouts, results and devices in views, and run on IBM quantum computers within your time.
- `docs/lean.md`: **Prove mathematics with Lean**. State and prove mathematical claims in Lean 4 with Mathlib on your computer, check finished theorems with the Lean kernel, and record verdicts in a study.
- `docs/ocean-and-weather.md`: **Ocean and weather science**. Ask ocean, weather and climate questions in plain words. CLIO fetches the data, runs the analysis with a record of where every number came from, and shows the result in views you can check and steer.

## Agents, workflows & compute

- `docs/subagents.md`: **Subagents**. The subagents CLIO can hand work to, a copy of the agent and the read-only explore, planner and review roles, and the forks an agent makes to try another direction.
- `docs/flows.md`: **Flows and workflows**. Run several agents on one question as a council, an arena, or a workflow of steps; follow the run, steer it, and decide which flows may run.
- `docs/automations-and-long-runs.md`: **Automations and long runs**. Run multi-step background goals, scheduled check-ins, and unattended scripts, and monitor active work from the Activity view.
- `docs/compute/overview.md`: **Connecting remote machines**. Add clusters, supercomputers, cloud accounts, and lab workstations on the Compute page, install the relay plugin, and run remote studies from CLIO.
- `docs/compute/hpc-and-cloud.md`: **Clusters, HPC facilities, and cloud**. Configure SSH, Worker, DOE IRI, Tapis, Globus Compute, SkyPilot, and local compute endpoints in CLIO.
- `docs/compute/approvals-and-limits.md`: **Job approvals and resource guardrails**. Control what the agent can run on remote endpoints, set node-hour spending limits, review JARVIS packages, and troubleshoot relay connections.
- `docs/credentials.md`: **Sign-ins and other machines**. How CLIO stores your API keys and account sign-ins in its vault, shares scoped copies with a cluster or cloud host, renews rotating tokens from this computer, and takes access back.

## Worked examples

- `docs/examples/index.md`: **Worked examples**. Choose a complete investigation with a starting point, a request to try and checks for the result.
- `docs/examples/wing-airflow.md`: **From a CAD sketch to live airflow on Ares**. A recorded conversation. A NACA 0012 wing modelled in CadQuery, then an Xcompact3d simulation of the air flowing past it on Ares, streamed live in CLIO by ParaView while it ran.
- `docs/examples/copper-co2.md`: **Why copper turns CO₂ into fuel**. A Quantum ESPRESSO DFT and CI-NEB study on Cu(100) with CO₂ and its first intermediates, planned in CLIO, run across Ares compute nodes over relay, and inspected live in Burette.
- `docs/examples/porosity-ti64.md`: **How porous is this titanium part? CLIO on a real CT scan**. A real titanium CT scan study run by CLIO on a compute cluster, from initial estimate to final report.
- `docs/examples/chemistry.md`: **Computational chemistry with Alembic**. Recorded sessions with the Alembic agent. An imaginary mode played in the 3D view, a conformer edited by hand and re-optimized, a reaction energy across three methods, and Fe K-edge XANES of magnetite.
- `docs/examples/hdf5-paraview.md`: **Explore a hurricane in HDF5 data**. Use public ERA5 reanalysis of Hurricane Helene to inspect HDF5 files, track the storm, see its clouds in ParaView and share a time-linked dashboard.
- `docs/examples/hybrid-qml.md`: **A hybrid quantum classifier**. Train a hybrid quantum-classical classifier beside a classical baseline, then see what a noisy quantum device does to its predictions, image by image.
- `docs/examples/paper-twin.md`: **Build a paper twin**. Turn a scientific paper into an interactive reproducibility companion with declared checks, live simulations and a shareable Science log.
- `docs/examples/deep-research.md`: **Research a question in depth: lossy compression for HDF5**. Run one deep research question from start to finish, watch the researchers and their checks, and read the report knowing what each part was checked against.
- `docs/examples/branched-study.md`: **A branched study**. Ask a question that needs experiments, then follow the study in the Science log as parallel branches test competing answers.
- `docs/examples/gray-scott-study.md`: **A Gray-Scott reaction-diffusion study**. Ask which feed and kill rates produce self-replicating spots in the Gray-Scott model, then inspect how pre-declared evidence checks test solver invariants, published benchmarks, resolution, and an independent spectral solver.

## Plugins

- `docs/plugins/index.md`: **What a plugin is**. A plugin adds something to CLIO, such as a tab, a tool, a rule or a viewer for a file type. What it can add, where each part shows up in the app, and the two forms a plugin has.
- `docs/plugins/ask-clio.md`: **Ask CLIO for a plugin**. Describe what is missing in your own words. CLIO writes the plugin, tries it, and shows you a card of what it can do. How to read the card, where the plugin applies, and how to change or undo it.
- `docs/plugins/trust.md`: **Trust and safety**. For the person who decides whether to accept a plugin. What the card promises, what holds a plugin to it on your computer, what happens when nobody is there, and how to take a permission back.
- `docs/plugins/a-voice-for-clio.md`: **A voice for CLIO**. The Talking face plugin reads the agent's answers aloud with a face, and lets you talk back. The key it needs, what its card says, and where it works.
- `docs/plugins/write-a-file.md`: **Write a plugin file**. The smallest plugin, where to save it, what CLIO reads from it, when it needs a folder, and what happens when you change it.
- `docs/plugins/tools.md`: **Add a tool**. Turn a Python function into a tool the agent can call. What the agent sees of it, when it asks, and how it returns results and errors.
- `docs/plugins/behaviors.md`: **Add a behavior**. Code that CLIO runs at a moment of the agent's work. Ask before something happens, refuse it, change it or add to it, with the powers listed on the card, and what happens when nobody is there.
- `docs/plugins/tabs.md`: **Add a tab**. A page of your own beside the conversation, or in the left bar. The HTML page, the function that gives it data, and the view kit that connects it to CLIO.
- `docs/plugins/viewers.md`: **Add a viewer**. Open a type of file in a page of your own. Which files it opens, how the page reads them, how a change is saved, what the agent sees, and when CLIO opens your viewer by itself.
- `docs/plugins/commands-and-skills.md`: **Add commands, skills and reminders**. A command starts work when you type its name. A skill, instructions and reminders are text the agent reads. Which one to use, and a plugin that has them all.
- `docs/plugins/mentions.md`: **Add to what @ can name**. Type @ in the message box to point the agent at one of your samples, or a place inside a file. How a plugin adds a group to that menu.
- `docs/plugins/settings-and-secrets.md`: **Add settings, models and secrets**. Values the person chooses, a model your code can ask, keys and saved connections that CLIO adds to your requests, and secrets for an MCP server.
- `docs/plugins/packages-and-programs.md`: **Use Python packages and programs**. Name the Python packages your plugin needs, and CLIO installs them for this plugin alone. What is refused, how versions stay fixed, and the programs CLIO can bring.
- `docs/plugins/going-online.md`: **Go online**. Name the hosts a plugin's page and code may reach. What happens when they try another one, what this computer and your network count as, and what stays closed.
- `docs/plugins/check-and-test.md`: **Check and test a plugin**. Read what clio-agent plugin check says, test a plugin's functions without a server, and try the plugin in a conversation.
- `docs/plugins/share.md`: **Share a plugin**. Export a plugin file as a plugin package, see what other programs can use of it, and publish it in a marketplace of your own or in CLIO's.
- `docs/plugins/package.md`: **The plugin package, file by file**. Every file a plugin package may contain, the fields of its manifest, and the rules CLIO checks when it installs one. For packages written by hand, and for what a plugin class has no attribute for.
- `docs/plugins/reference.md`: **Plugin reference**. Every attribute of a plugin class, every decorator and value, the moments and powers of behaviors, what a plugin's code can call, the lines of its card and the findings of plugin check.
- `docs/plugins/for-models.md`: **Write a plugin: the whole contract on one page**. For a language model that has to write a CLIO plugin and has nothing else. The rules, every attribute, the calls of the view kit, three complete plugins, and the mistakes the checker reports with their fixes.

## CLIO SDK

- `docs/python/index.md`: **CLIO SDK: start here**. Install CLIO, define an agent in a Python script, run it, and read what it did.
- `docs/python/define-an-agent.md`: **Define an agent**. What an agent class says, how a subclass adds and drops plugins, the agents CLIO ships, and an agent with nothing added at all.
- `docs/python/plugins-and-marketplaces.md`: **Plugins and marketplaces**. Give a Python agent CLIO's plugins, plugins from a marketplace of your own, and the addresses and keys they need.
- `docs/python/bring-your-own.md`: **Bring your own**. Give an agent instructions, skills, MCP servers and subagents of its own from a Python script.
- `docs/python/tools-and-hooks.md`: **Tools and hooks**. Let the agent call functions of your script, and let your script check what the agent does.
- `docs/python/models-and-keys.md`: **Models and keys**. Choose the model an agent runs on, how hard it thinks, the models of its helpers, and where the keys come from.
- `docs/python/run.md`: **Run**. Run an agent once or in a conversation, give it files and images, follow and steer it, limit it, and take a step back.
- `docs/python/answer-the-agent.md`: **Answer the agent yourself**. Let a script decide what its agent may do and answer its questions, through functions you write.
- `docs/python/peers.md`: **The coder and other peers**. Run CLIO's coder or another outside agent from a script, let your agent hand work to it, answer it, and land its branch.
- `docs/python/serve.md`: **Serve an agent to others**. Offer an agent you wrote to any A2A client at an address, or to an editor over ACP, from the script that defines it.
- `docs/python/results.md`: **Results**. Get a run's result as a Python object of your own type, and read the files, changes, cost and trace of a run.
- `docs/python/settings.md`: **Settings**. Every setting of a run, where to give it, which tools an agent may call, its memory, and how settings change during a conversation.
- `docs/python/sandbox-and-network.md`: **Sandbox and network**. Choose the folders an agent's commands may write, the environment variables they see and the hosts they reach.
- `docs/python/data-and-compute.md`: **Data and compute**. Attach folders, buckets, repositories and accounts to a run from a Python script, and read the compute sites and jobs of the CLIO it runs on.
- `docs/python/where-clio-runs.md`: **Where CLIO runs**. Run your script's agents on the CLIO you have open, on a server of their own, inside your script, or on another machine.
- `docs/python/remote-ssh.md`: **Another machine over SSH**. Have a Python script use the CLIO on a Linux machine you reach with ssh, and start one there when there is none.
- `docs/python/setup-and-secrets.md`: **Set-up, secrets and CI**. Give a Python agent its keys without writing them down, set a machine up once with clio-agent setup, and run where nobody is there, such as in CI.
- `docs/python/manage-a-server.md`: **Manage a server**. Install plugins, list models, schedule work, set rules and reach every other part of a CLIO server from a script.
- `docs/python/errors.md`: **Errors**. Every error a Python script can get from CLIO, what it means and what to do, before a run, during one and when reading its result.
- `docs/python/coming-from.md`: **Coming from LangChain, Flue or pi**. The same small agent written with CLIO, LangChain, Flue and pi, and what differs between them.
- `docs/python/reference.md`: **Reference**. Every public name of the Python module clio, with its arguments, grouped as the pages of this category are.

## Extend & build

- `docs/plugins-and-connectors.md`: **Plugins, agents, and MCP connectors**. Extend CLIO with domain plugins, specialist agents, Model Context Protocol (MCP) tool servers, and external connectors.
- `docs/extensions-catalog.md`: **Plugin marketplaces**. Browse, install, update, and manage scientific plugins and third-party marketplaces in CLIO.
- `docs/hooks-and-injections.md`: **Hooks and context injections**. Run deterministic scripts on lifecycle events and dynamically inject workspace context into agent turns.
- `docs/widgets.md`: **Widget gallery**. Explore scientific data through CLIO's interactive views.
- `docs/widgets/components.md`: **Component catalog**. Every CLIO widget and its agent-facing inputs.
- `docs/widgets/interaction.md`: **Human-agent interaction**. Carry a selection or a visual region into the next question.
- `docs/widgets/linked-data.md`: **Linked data**. Select once and find the same observation across views.
- `docs/widgets/action-card.md`: **Action card**. A short pitch with up to six labeled actions.
- `docs/widgets/approval.md`: **Approval**. A gated decision with one to four actions.
- `docs/widgets/artifact.md`: **Artifact**. A reference card for one registered artifact.
- `docs/widgets/button.md`: **Button**. A clickable control wrapping one child (use Icon with accessibility.label or tooltip for an icon-only square button), firing an action.
- `docs/widgets/callout.md`: **Callout**. A short flagged note distinct from plain text (info/warning/error severity).
- `docs/widgets/carousel.md`: **Carousel**. Browse child views one at a time, such as images, captioned instructions, or video.
- `docs/widgets/chart.md`: **Chart**. Any chart over tabular rows: a preset or an Altair/Vega-Lite spec.
- `docs/widgets/check-box.md`: **Check Box**. A single labeled boolean toggle.
- `docs/widgets/choice-picker.md`: **Choice Picker**. A single- or multiple-selection picker; bind value to the path an action reads.
- `docs/widgets/code.md`: **Code**. Syntax-highlighted source, inline or from a referenced file.
- `docs/widgets/column.md`: **Column**. A vertical layout container for child components.
- `docs/widgets/data-table.md`: **Data table**. Tabular rows, inline or from a referenced dataset.
- `docs/widgets/date-time-input.md`: **Date Time Input**. A date, time, or date-time input with an ISO 8601 value; enable the needed parts.
- `docs/widgets/diff.md`: **Diff**. A unified diff for one path, inline or from a referenced file.
- `docs/widgets/divider.md`: **Divider**. A horizontal or vertical rule separating layout regions.
- `docs/widgets/frame.md`: **Frame**. A titled container around one child component.
- `docs/widgets/grid.md`: **Grid**. A fixed-column grid layout container for child components.
- `docs/widgets/icon.md`: **Icon**. A named or SVG icon glyph.
- `docs/widgets/image.md`: **Image**. A raster or vector image by URL, sized to a preset variant.
- `docs/widgets/list.md`: **List**. A vertical or horizontal list of child components, optionally templated from bound data.
- `docs/widgets/map.md`: **Map**. Interactive points, ordered trajectories, or GeoJSON geometry on a flat (2D) map. Interactive 3D globes come from a plugin (such as Geo), which offer_plugin's search finds.
- `docs/widgets/mcp-app.md`: **App view**. An MCP App view opened by a tool call, with its state linked to the surface's data model.
- `docs/widgets/mermaid.md`: **Diagram**. Mermaid diagrams: workflows, protocols, ER/class models, states, git histories, grammars, trees and 33 supported families. Load this component for syntax and examples.
- `docs/widgets/mesh-viewport.md`: **3D viewport**. An orbitable 3D view of a registered standard mesh or a CLIO FEA mesh with optional result fields.
- `docs/widgets/message-draft.md`: **Message draft**. Editable alternatives for an email, chat message, or text, with copy and open actions.
- `docs/widgets/metric.md`: **Metric**. One labeled number, optionally with a unit and trend.
- `docs/widgets/modal.md`: **Modal**. A dialog opened by a trigger component, showing one content component.
- `docs/widgets/numeric-slider.md`: **Numeric slider**. A fractional-step numeric control, or a two-value range, with typed value boxes.
- `docs/widgets/progress.md`: **Progress**. A bounded or indeterminate operation's progress.
- `docs/widgets/raster-viewport.md`: **Raster viewport**. An interactive viewport for a registered grid (one 2-D field, or one frame of a time series), with sampled values, colour scale, and region reference.
- `docs/widgets/row.md`: **Row**. A horizontal layout container for child components.
- `docs/widgets/slider.md`: **Slider**. A whole-number range control (see clio.slider.v1 for fractional steps).
- `docs/widgets/status.md`: **Status**. A single labeled state, e.g. a running step.
- `docs/widgets/steps.md`: **Steps**. An interactive visual step-by-step guide (a 3D model of what is being made, or marked screenshots) with checkable steps, person/agent ownership, timers, and optional scaled ingredients.
- `docs/widgets/tabs.md`: **Tabs**. A tabbed switcher between named child components.
- `docs/widgets/text.md`: **Text**. A run of text, plain or headed (h1-h5, caption, body).
- `docs/widgets/text-field.md`: **Text Field**. A single- or multi-line text input.
- `docs/widgets/video.md`: **Video**. A video from a registered file, with playback and full-screen controls.
- `docs/widgets/weather.md`: **Weather**. Current weather and hourly or daily forecasts for a field site or location.
- `docs/widgets/workflow.md`: **Workflow**. A step/edge graph showing a multi-step plan's progress.
- `docs/sdk/index.md`: **Build agents, plugins and flows**. How CLIO agents are made from plugins, what each piece of a plugin does, and how a session turns them into a working agent.
- `docs/sdk/agents.md`: **Agent reference**. Define an agent as a Python class, refer to plugins by id and version range, choose its flow and model requirements, and read how CLIO resolves it.
- `docs/sdk/flows.md`: **Write a flow**. Write a procedure in Python that calls tools, subagents and agents, in parallel or in sequence, asks the person, and continues after a restart.
- `docs/sdk/workflows.md`: **Workflows as data**. Write a procedure as a list of steps and what each waits on, let editors extend it while it runs, and start it from a flow or let the agent start it.
- `docs/sdk/connectors.md`: **Write a connector entry and a following plugin**. The connector entry format, the plugin field that ties a plugin to a connector, and the CLIO-specific parts of an MCP App.
- `docs/sdk/available.md`: **What's available**. The plugins built into CLIO and in the clio marketplace, the flows you can run or call, which plugin brings each tool, and the agents you can build on.
- `docs/sdk/reference.md`: **SDK reference**. Every class and function in clio, the flow runtime's ctx, call results and the typed errors a flow can see.

## Security, admin & reference

- `docs/security-and-sandbox.md`: **Security, permissions, and the OS sandbox**. Control what CLIO may read, write, execute, and reach on the network, backed by OS-level write confinement on Windows, Linux, and macOS.
- `docs/configuration.md`: **Configuration**. Where CLIO keeps its files, how config.yaml and environment variables combine, and the settings that matter most.
- `docs/cli.md`: **Command line**. Start, stop, and inspect the CLIO backend with the clio command, and what differs on Windows.
- `docs/server-setup.md`: **Server and terminal setup**. Technical installation options for lab administrators and people running CLIO from a terminal or server.
- `docs/managed-infrastructure.md`: **Managed infrastructure**. Which model servers and services CLIO can install on Linux, Windows and macOS, with or without a GPU, and what each computer needs.
- `docs/troubleshooting.md`: **Troubleshooting**. Check your install, read the logs, and fix the problems people hit most often.
- `docs/contributing.md`: **Contributing**. Set up a development environment, run the checks, and send a change to CLIO.

## Other pages

- `docs/widgets/choice-table.md`: **Choice table**. Rows of items that each pick one option per column, with icons and descriptions on the options, an optional defaults row, a row menu and Add. Picks and menu entries are actions; the owner applies them and re-sends the surface.
- `docs/widgets/compare.md`: **Image compare**. Interactive before/after image comparison with a draggable split divider and keyboard slider.
- `docs/widgets/connect-card.md`: **Connect card**. Card listing remote MCP servers, storage sources or model providers with app icons, Connected status, and Connect or Use buttons.
- `docs/widgets/dialog.md`: **Dialog**. A trigger drawn in the page that opens a modal dialog with optional tabs, a step rail, a status line and a footer of Test, Cancel and confirm.
- `docs/widgets/fact-groups.md`: **Fact groups**. Grouped plain-language facts with secondary technical terms, provenance badges, and explicit unmeasured gaps.
- `docs/widgets/layered-map.md`: **Layered map**. Gridded fields, points, tracks and shapes on one flat map with a shared time axis; the person scrubs time, selects features, draws a box, path or point, and moves points.
- `docs/widgets/markdown.md`: **Markdown**. A read-only Markdown document, inline or from a referenced artifact.
- `docs/widgets/picker.md`: **Picker**. A searchable list, a compact select, or a sortable table of items with a title, subtitle and chips. A pick writes the value binding and fires onPick.
- `docs/widgets/profile-stack.md`: **Profile stack**. Many vertical profiles from a table against depth, pressure or height; the person toggles and excludes profiles, switches variable and compares an overlay column.
- `docs/widgets/section.md`: **Section**. A field along a path against depth, pressure or height, with contours and the stations along it.
- `docs/widgets/step-list.md`: **Step list**. Ordered numbered steps for a live check or connection run, with optional inline verification prompts and a header Stop control.
