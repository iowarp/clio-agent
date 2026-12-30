---
title: "What a plugin is"
description: "A plugin adds something to CLIO, such as a tab, a tool, a rule or a viewer for a file type. What it can add, where each part shows up in the app, and the two forms a plugin has."
source: https://clio.iowarp.ai/docs/plugins/
---

# What a plugin is

A plugin adds something to CLIO, such as a tab, a tool, a rule or a viewer for a file type. What it can add, where each part shows up in the app, and the two forms a plugin has.

A plugin adds something to CLIO that was not there: a tab that lists your notes, a tool that measures a beam profile, a rule that asks you before anything is deleted, a viewer for your instrument's files.

You can ask CLIO to make one, or write it yourself in Python. Either way CLIO shows you what the plugin can do and asks you before any of it runs.

## Two forms

- A **plugin file** is what you or CLIO write: one Python file, or a small folder with a `plugin.py` in it. You save it on your computer and use it in the next message.
- A **plugin package** is what is shared and installed: a folder in the [Agent Plugins](https://agent-plugins.org/specification) format, which marketplaces hold and other programs can read. `clio-agent plugin export` makes one from a plugin file.

You need the second form only when you give the plugin to others.

## What it can add

| Part | What it does | Where you find it |
|---|---|---|
| Tool | A Python function the agent can call | In the conversation, as a row for each call |
| Behavior | Code that runs at a moment of the agent's work. It can refuse, ask you, change or add something | A question before a call goes on, or a note under the answer |
| Command | Something you start by typing its name | In the message box, after `/` |
| Skill | A procedure the agent reads when a task calls for it | Nothing to see: the agent follows it |
| Instructions | A fact the agent has in every request, such as the units of your files | Nothing to see |
| Reminder | A text the agent gets at a moment, such as the start of each turn | Nothing to see |
| Subagent | A specialist with its own prompt that the agent hands work to | In the conversation, as background work |
| Flow | A fixed procedure in Python: parallel work, checks, questions | In the conversation, as background work |
| Tab | A page of the plugin's own beside the conversation | Among the tabs of the panel on the right |
| Left-bar page | The same, for something that is not about one conversation | In the left bar, below CLIO's own pages |
| Viewer | A page that shows a type of file | When you open such a file, and under **Open with** |
| Setting | A value you can change | On the plugin's page in **Settings** |
| Role | A model the plugin's code asks, which you choose | In **Settings**, with the other models |
| Sign-in | A key, or a connection you saved in CLIO, that CLIO adds to the plugin's requests | On the plugin's card, where you enter the key |
| MCP server | A program or a service with tools of its own | Its tools are called like any other |

A plugin can have one of these or many. Its class lists them, and what is not in the class is not there.

## What a plugin is not for

- One chart or table of the answer in front of you. Ask for it, and CLIO draws it.
- A fact about you, such as how you like your plots. Tell CLIO to remember it ([Memory](docs/memory.md)).
- A service that already has a connector. [Turn the connector on](docs/plugins-and-connectors.md).

## Next

- [Ask CLIO for a plugin](docs/plugins/ask-clio.md): What to type, what the card says, and how to change or undo it.
- [Write a plugin file](docs/plugins/write-a-file.md): From the smallest file to a folder with pages, one part at a time.
- [Trust and safety](docs/plugins/trust.md): What the card promises, and what keeps a plugin to it.
- [Plugin marketplaces](docs/extensions-catalog.md): Install plugins that others made.
