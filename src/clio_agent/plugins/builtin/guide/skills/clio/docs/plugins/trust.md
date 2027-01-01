---
title: "Trust and safety"
description: "For the person who decides whether to accept a plugin. What the card promises, what holds a plugin to it on your computer, what happens when nobody is there, and how to take a permission back."
source: https://clio.iowarp.ai/docs/plugins/trust/
---

# Trust and safety

For the person who decides whether to accept a plugin. What the card promises, what holds a plugin to it on your computer, what happens when nobody is there, and how to take a permission back.

Before a plugin runs for the first time, CLIO asks you. This page says what your answer covers.

## What the card promises

CLIO reads the card from the plugin's code, without running it. The author's own words are at the end, under **What its author says it does**. Everything above them is CLIO's.

While the plugin runs, CLIO holds it to the card:

- A behavior that tries something its line does not name is refused.
- A host that is not on the card is blocked, and you are asked.
- Code that uses a part of CLIO the card does not name gets an error.
- A new version that would change the card asks you first. The version you accepted runs until you answer.

The card says what a plugin *can* do. It cannot say whether the plugin does it well, or for a good reason. A plugin that can see your messages and connects to a host can send your messages to that host. Read those two lines together.

## What holds it there

A plugin's Python code runs in a process of its own, inside a sandbox of your operating system. In it, the code:

- can write the folders the conversation may write, and a folder of its own;
- reaches only the hosts you agreed to;
- cannot read your saved sign-ins, your SSH keys, your browser's profile, or CLIO's own files. It can read your other files.

A plugin's pages run in a closed frame of the app. A page cannot read the rest of CLIO or other sites you are signed in to. Of your files, a viewer sees the one you open in it.

How well this works depends on your computer, and the card says it where it matters:

| The card says | It means |
|---|---|
| Nothing about it | The sandbox holds the plugin to its card |
| **Your own access**, for the whole plugin | This computer has no sandbox that can hold it. With a yes, its code can read, change and send anything you can. Each use of its tools asks you |
| **Your own access**, for one part | That part, a flow for example, runs in CLIO's own process. The other parts are held to the card |
| **Your own access**, for a program on Windows | Where Windows lacks its newer sandbox, each program of a plugin runs in a container of its own. A program such as Git or a `.cmd` file does not work in one. It runs beside the agent's commands and can read what they can. While it runs, they can read what it signs in with and what the plugin keeps in its data folder: the card says so, and your yes allows it |
| A sentence under **Its page** | How closely your browser holds a page. In some, a page could still open bare connections to other hosts, and send small amounts of data out slowly |

`clio-agent doctor` says which sandbox your computer has. [Security and the sandbox](docs/security-and-sandbox.md) explains it.

## Before you say yes

1. Read the lines that connect, use a key, or run without asking. Does the plugin need each of them for what it says it does?
2. Choose **See its code** if you read Python. CLIO also lists what the code does by itself, such as open files or run commands.
3. Choose **Have CLIO review it** for a description in words. A model reads the files, and it can be wrong. It helps you look in the right place, and does not decide.
4. For a plugin you want to try, use it in one conversation first.

A plugin in a project's folder came with the project, perhaps from someone you do not know. The card says so under **Comes with**.

## When nobody is there

Nobody can answer in a script, or in the approval mode that approves everything. Then one setting decides, for every question about trusting a plugin:

| `trust.unattended` | What happens |
|---|---|
| `accept`, the default | It goes on, and the yes is recorded with the run |
| `refuse` | It does not go on. The agent is told why, and that is recorded too |
| `ask` | The work waits until somebody answers in CLIO |

In a script, write `unattended_trust=UnattendedTrust.refuse` on the agent or the run, and read `result.unattended_answers` for what was accepted or refused. For a server, set `trust.unattended` in the user `config.yaml`. An organization can lock it.

An author can make a question stricter than this setting, and not looser.

A script's agent has the plugins the script names. The plugins in your folders do not join it.

## Two things are always closed

No card, answer or setting opens these:

- **Your saved sign-ins.** A plugin's code cannot read them. CLIO can add one to a request, for the hosts on the card, and the code does not see it.
- **CLIO's own service.** A page or a plugin cannot call it as if it were you.

## Take it back

| To | Do this |
|---|---|
| Take back a host you allowed | On the plugin's page, under **You allowed it**, choose **Take back** |
| Remove a key you gave | On the plugin's page, choose **Remove** beside it |
| Go back to the version before | **Undo** on the notice in the conversation, or **Go back to the version before** on the plugin's page |
| Stop every behavior for now | Start CLIO with `CLIO_HOOKS=off` in its environment |
| Remove the plugin | Remove it on its page, or delete its file. What you allowed it and the keys you gave it go with it |

What a plugin already sent or wrote is not undone by removing it.
