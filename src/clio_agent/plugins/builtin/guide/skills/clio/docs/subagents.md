---
title: "Subagents"
description: "The subagents CLIO can hand work to, a copy of the agent and the read-only explore, planner and review roles, and the forks an agent makes to try another direction."
source: https://clio.iowarp.ai/docs/subagents/
---

# Subagents

The subagents CLIO can hand work to, a copy of the agent and the read-only explore, planner and review roles, and the forks an agent makes to try another direction.

A subagent works on part of a task in its own conversation and reports back to the
agent that started it. The `delegation` plugin, which the default agent carries, gives
an agent three kinds: a copy of itself, the read-only `explore`, `planner` and `review`
roles, and forks of its own work.

The agent hands a child work that stands apart from what it is doing, or that would fill its context with material it needs only a report of. The agent decides when to delegate. You can also ask for it in your own words.

![CLIO 50% split view showing active and completed parallel subagent runs in the Runs panel](plugin-asset://guide/captures/subagents-activity-50.webp)
*Parallel subagents appear as linked child runs in the Runs panel.*

## A copy of the agent

When the agent delegates without naming another agent, the child is a copy of the delegating agent: the same plugins and the same model, unless the agent picks another model for it. A child of a domain agent keeps that domain's tools and skills.

## The explore, planner and review roles

The `delegation` plugin also brings three roles. Each runs with the delegating agent's plugins, read-only: any tool that would change something is refused, with the reason "This session is read-only".

| Role | What it does | What it returns |
|---|---|---|
| `explore` | Surveys files, data, task records, logs and sources. | Findings, each with where it came from, such as a path and line, a task, a log entry or a URL, and where it looked and found nothing. No proposals. |
| `planner` | Reads what it needs and designs a [workflow](docs/flows.md#workflows) for the assignment. | A workflow the delegating agent can start unchanged, and a few sentences on why these steps. |
| `review` | Checks work or a claim it did not do against the material it rests on. | A verdict: it holds, it holds with the caveats named, or it does not hold, with what was checked for each point. |

A read-only role cannot start subagents or workflows, and it does not ask you questions; it reports open choices in its result. The agent can also delegate to subagents its plugins define, or to any installed agent.

## What a child starts with

A child starts with only the task the agent writes for it. It does not see the parent conversation: not your messages, and not the agent's earlier work. The delegating agent writes a self-contained task with the goal, inputs, constraints, and the report it wants back. Open any **Subagent** link in the conversation to inspect the exact assignment, tool calls, and output.

A child is told that no person reads its conversation, to stay inside its assignment, and to end with a report the delegating agent can act on: what it found or did, the evidence, and what remains open. It does not receive the guidance for presenting results to you.

A child that is not read-only can still ask you a question. The question appears in the conversation that started the work, named after the child, and your answer goes back to the child.

## Inspect, pause, or cancel subagents

- **Inspect the assignment:** Open any subagent link in the transcript (or in **Activity**) to view the exact prompt, model, tool calls, and returned summary.
- **Pause or cancel:** Stopping the parent's current turn does not automatically kill accepted background subagents. Use **Pause** to hold a subagent's model calls while its accepted tools finish, or **Cancel task** to stop the subagent cleanly.
- **Concurrency and fork limits:** Under **Settings → Execution and history → Subagents**, set **Max concurrent subagents** and **Forks per task** (`0` means unlimited).

## Forks

A fork is a copy of an agent's work so far, sent in another direction with a note
that says what to do differently, such as testing a competing explanation. The agent
decides when to fork. A fork runs on the same model as its source.

| Where | What the fork is | Read more |
|---|---|---|
| A conversation | A new conversation with a copy of the history, listed under its source in the left panel as **Forked by the agent**. The note is its first message. | [Branch, rewind, and fork](docs/sessions.md#branch-rewind-and-fork) |
| A subagent | A copy of the child beside it under the same parent, named after it with `~1` added. The parent's wait covers both. | Above |
| A workflow step | A copy of the step drawn beside it, `b~1` for step `b`. The steps that waited on the step read both answers. Workflow approval and growth limits apply. | [Fork a step](docs/flows.md#fork-a-step) |

## See them work

Two recorded conversations started from a plain request that named no tool or role;
the agent chose to delegate:

- [A reading guide](https://clio.iowarp.ai/conversations/delegation/reading-guide/): ten `explore` children read a folder of 93 design documents, and the agent wrote the guide from their reports.
- [A skill review](https://clio.iowarp.ai/conversations/delegation/skill-review/): six `review` children checked every plugin's skills, and the agent merged their verdicts.

[A branched study](docs/examples/branched-study.md) shows copies of the agent playing a
study's games in parallel.
walks through the recordings, including an agent fork.

![CLIO 100% full-width view of the Runs panel detailing each subagent's scope and output](plugin-asset://guide/captures/flows-100.webp)
*Open the Runs panel at 100% to inspect each subagent's transcript and deliverables.*
