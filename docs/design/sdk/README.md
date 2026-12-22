# Plugins, Agent SDK and flows

Design documents for replacing blueprints with Python-defined agents and plugins, and for orchestration written as flows on the task layer. Start with [megachange-plan.md](megachange-plan.md), which says what to build, in what order, and what is out of scope.

| Document | Covers |
| --- | --- |
| [megachange-plan.md](megachange-plan.md) | Implementation plan, rules, phases and acceptance |
| [plugins-and-composition.md](plugins-and-composition.md) | Plugin format, packs, agents as plugin sets, composed prompt, trust |
| [agent-sdk.md](agent-sdk.md) | Python classes, ownership, resolution and validation |
| [script-sdk-plan.md](script-sdk-plan.md) | Plan for the script SDK: defining and running an agent from a Python script, with every server capability mapped |
| [script-sdk-ledger.md](script-sdk-ledger.md) | What was built and run for the script SDK plan, phase by phase |
| [orchestration-semantics.md](orchestration-semantics.md) | Flows, `ctx` primitives on the task layer, plans, research survey |
| [model-fleet.md](model-fleet.md) | Accounts and models, usage, model choice at every spawn point |
| [remote-agents-and-protocols.md](remote-agents-and-protocols.md) | A2A, ACP and Academy (context; a later campaign) |
| [long-term-memory-plan.md](long-term-memory-plan.md) | Long-term memory: store, tools, background pass, export and import, UI, usage tracking |
| [memory-ledger.md](memory-ledger.md) | Decisions and acceptance evidence for long-term memory |
| [delegation-fork-science-plan.md](delegation-fork-science-plan.md) | Default delegation, agent forks, the science log, flow export and two published studies |
| [delegation-fork-science-addendum-a.md](delegation-fork-science-addendum-a.md) | Addendum A: sources, data access and isolated workspaces |
| [tool-calling-plan.md](tool-calling-plan.md) | Exploration tools, the fast explorer, progressive tool disclosure, `run_code` and the session plan |
| [tool-calling-ledger.md](tool-calling-ledger.md) | Decisions, baselines and acceptance evidence for the tool-calling plan |
| [meta-clio-ledger.md](meta-clio-ledger.md) | Decisions and acceptance evidence for the guide and builder plugins (Meta CLIO) |

These are exported from the shared design docs as of Oct 20, 2026. Edit them here from now on; the repository copy is the one the implementation follows.
