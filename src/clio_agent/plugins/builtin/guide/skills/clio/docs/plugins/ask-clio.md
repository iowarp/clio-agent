---
title: "Ask CLIO for a plugin"
description: "Describe what is missing in your own words. CLIO writes the plugin, tries it, and shows you a card of what it can do. How to read the card, where the plugin applies, and how to change or undo it."
source: https://clio.iowarp.ai/docs/plugins/ask-clio/
---

# Ask CLIO for a plugin

Describe what is missing in your own words. CLIO writes the plugin, tries it, and shows you a card of what it can do. How to read the card, where the plugin applies, and how to change or undo it.

Say what you want CLIO to have. You do not need to name a plugin, or know which part it will be.

```text
Give me a tab where the loss is plotted while the run goes on.
```

```text
Ask me before you delete anything.
```

```text
Open my .xyz files as a 3D model.
```

```text
Always check the units before you report a number from raw/.
```

If it is about files of yours, name one, so that CLIO can look at its format first.

1. **CLIO writes the plugin, checks it and tries it.** You see a row for each step in the conversation. A tab or a viewer is shown in CLIO's own browser first, with a file of yours or with example data, and the row **Try plugin page** links the picture. CLIO corrects by itself what is wrong, by changing the lines concerned. The page reaches no site while it is tried, and none of the plugin's Python runs.
2. **You get a card, once.** It is titled "Use the plugin Notes?" and lists what the plugin can do. Nothing of the plugin has been used yet, and the conversation waits for your answer. If CLIO corrects the plugin while the card is open, the same card shows the new version and says that it changed since you opened it.
3. **You accept or decline.** After a yes, the plugin works from your next message. If it brings a tab, the tab opens when CLIO has finished its answer. If CLIO finds a mistake before it has finished, it corrects it under the yes you gave, as long as the card says the same. Where the card would say something else, you are asked again.

## Watch it happen

Both films are one take each with Claude Opus 5.6 through the API, from a plain request that names no tool and no steps. CLIO wrote the plugin in the take. Nothing is cut out; waiting for the model is played faster, and the clock at the bottom shows the real time.

*Recording on the site: A viewer for a file format of your own.* A person asks for a plot of their instrument's files, reads the card and CLIO's review of the code, accepts, and asks for a change. The open view takes the new version by itself. 3 minutes 20 seconds of film from 6 minutes 45 seconds.

*Recording on the site: A tab that several agents write to.* A person asks for a task board kept in the workspace. CLIO writes a plugin with its own records, tools and a tab. The records are kept in CLIO's context engine (clio-core), so three agents in their own conversations claim files and post findings on one board while the tab fills. 2 minutes 47 seconds of film from 6 minutes 12 seconds.

To have CLIO make a plugin of work you have just done together, type [`/capture`](docs/plugins-and-connectors.md#turn-a-conversation-into-a-plugin-capture-and-optimize).

## Read the card

CLIO works the lines out from the plugin's code. The author cannot write them. This is the card of a tab that keeps notes, as `clio-agent plugin check` prints it:

```text title="The card of notes-tab"
Notes
  Runs without asking Take a note (take_note)
  Keeps records of its own in the context engine (clio-core)
  Adds a tab: Notes (notes)
  Adds a tool: Take a note (take_note)
  Adds a function its pages read: notes
  Goes online nowhere
  What the author says it does:
    Keeps the notes of a conversation and shows them in a tab.
```

What the lines mean:

| The card says | It means |
|---|---|
| **Can see** your messages, the tool calls, their results | The plugin's code is given these to read. A page that is refreshed when the conversation changes counts too |
| **Can change** or **Can stop** something | A behavior can do this at its moment of the work. The words after it say which tools it is about, when it is not all of them |
| **Can ask you about** something | A behavior can put a question to you before a call goes on |
| **Runs without asking** a tool | CLIO does not ask you at each call of this tool. The line says whether the tool can only read or can change files, when the author stated it |
| **Connects to** a host | The plugin's code or its page can send and receive data there |
| **Uses** a key or a saved connection | CLIO adds your sign-in to the plugin's requests to the hosts on this line. The plugin's code never has it. A line that names a program is different: that program receives the key |
| **Keeps records** in the context engine (clio-core) | What the plugin records is kept with the conversation that wrote it, in the store where CLIO keeps the conversation itself. It is not a file of your project |
| **Installs**, **Downloads** | Python packages for this plugin alone, or a program such as the browser CLIO drives |
| **Your own access** | Nothing on this computer keeps this code to what the card says. See [Trust and safety](docs/plugins/trust.md) |
| **What its author says it does** | The author's words. CLIO has not checked them |

A line that is not there is a thing the plugin cannot do. If no line names a host, its code reaches none before you were asked.

Two buttons help you decide:

- **See its code** opens every file of the plugin, and what the code does by itself, such as open files or run commands.
- **Have CLIO review it** sends the plugin's files to the model of this conversation, which writes what they do and whether the card matches. It decides nothing: the question stays open until you answer.

## Answer

| Button | What happens |
|---|---|
| **Accept** | This version is used. A later version asks you again |
| **Accept future edits too** | Also accepts later edits to the code of this file without asking. You are still asked when the card would change, such as another host or another power, and whenever CLIO makes the edit |
| **Decline** | Nothing of it runs. Say why, and CLIO corrects it |

**Accept future edits too** is for a file you edit yourself. It is not offered where CLIO cannot keep the plugin's code to its card.

## Where it applies

A plugin CLIO makes for you applies to this conversation, unless you choose more under **Use it in** on the card: this workspace, or all your conversations. When you say where you want it ("in any conversation of this workspace"), the card has that selected and says that CLIO proposes it: what you leave selected as you accept is what counts. You can change it later on the plugin's page in **Settings**, or ask in another conversation: "use my notes tab here".

## Change it or take it back

- **Change it** by asking: "make the labels in the Notes tab larger". CLIO changes the lines concerned, which makes a new version, and the card shows only what is different. The version you accepted before goes on until you answer.
- **Undo** is on the notice "Notes changed. The new version is used from now on." The version from before runs again from your next message. **See what changed** beside it shows the text of the change.
- **Go back later**, turn it off or remove it on the plugin's page in **Settings**. Deleting its file removes it too.

> **Tip**
>
> Not sure yet? Accept it for this conversation, try it, and widen it when it has proved useful.

## If something is wrong

| What you see | What to do |
|---|---|
| The tab is there and empty | Ask CLIO to put something in it. A new tab shows nothing until there is a record or a file to show |
| The tab says what failed | Tell CLIO the message. It reads its own files and corrects them |
| Your file opens in another viewer | Choose **Open with**, the new viewer, and **Always open … files with this** |
| A behavior asks too often | Say when it should not ask. CLIO narrows it, and the card shows the change |
