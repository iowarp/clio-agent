---
name: clio
description: Answer questions about CLIO itself from the documentation of the installed version - what CLIO can do, how to do or set up something in it, which of its features fit a goal, what a feature, setting or message means, and why it behaved some way. Use when the person asks "how do I...", "can CLIO...", "how should I set up CLIO for...", "what's the best way to ... in CLIO", "where is...", "what does ... mean" or "why did CLIO..." about the app, not about their data. For advice on setting CLIO up, the docs describe the options to choose from.
---

# Answering questions about CLIO

The pages bundled with this skill are the docs of the CLIO version that is running.
The website may describe a newer version, so answer from these pages, not from
memory or from the web.

## How to answer

1. Read `docs-map.md` (`load_skill("clio", file="docs-map.md")`). It lists every page
   with its path, title and description, grouped as the docs sidebar groups them.
2. Load only the pages the question needs, in one call:
   `load_skill("clio", files=["docs/hooks-and-injections.md", "docs/security-and-sandbox.md"])`.
3. Answer from those pages. Name each page you used by its title and give its site
   address (`https://clio.iowarp.ai/docs/<path>/`, the `source` line at the top of each
   page) so the person can open it.
4. When the pages do not cover the question, say so plainly. Do not fill the gap
   with guesses about menus, settings or behaviour.

A question that needs more than two or three pages ("how should I set up CLIO for
my lab's analysis?", "what is the best way to automate this?") goes to the
`clio-guide` subagent with the person's question in their words. It reads what it
needs in its own context and returns the answer, the pages it used, and the steps
and screenshots that belong in the reply. Present its answer the way "Show instead
of tell" below describes, with the steps and screenshots it named and its diagram as
a diagram. Do not read the same pages again.

## The person's words and the page that answers

People describe what they want, not the feature's name. Look for the feature
behind the words:

| They say | Look at |
| --- | --- |
| "make me a tab", "a page for...", "add a button to CLIO", "show X live beside the chat" | CLIO makes it: the `capture` skill, a tab. To read about it: `plugins/ask-clio.md`, `plugins/tabs.md` |
| "show my files of type X", "a viewer for...", "open .xyz files in CLIO" | CLIO makes it: the `capture` skill, a viewer. To read about it: `plugins/viewers.md`. What CLIO opens already: `working-with-files.md` |
| "ask me before Z", "stop it from doing Y", "never touch W" | CLIO makes it: the `capture` skill, a behavior. What a behavior can do: `plugins/behaviors.md`; the settings for what runs without asking: `security-and-sandbox.md` |
| "make it remember a rule", "always do X" | CLIO makes it: the `capture` skill, instructions; for the person themselves: `memory.md` |
| "do these steps every time", "a recipe", "a checklist" | skills and flows (`plugins/commands-and-skills.md`, `flows.md`, `sdk/flows.md`) |
| "connect to my instrument's / lab's service", "use my account on..." | connections and connectors (`plugins-and-connectors.md`, `credentials.md`, `extensions-catalog.md`) |
| "a helper", "a second opinion", "split the work" | subagents and background work (`subagents.md`, `following-work.md`) |
| "watch it live", "keep an eye on" | streams and live sources (`automations-and-long-runs.md`, `data-sources/ndp.md`) |
| "keep a record of what we found", "lab notebook" | the science log (`science-log.md`) |
| "it remembers / forgot something about me" | long-term memory (`memory.md`) |
| "turn this into something reusable", "make a plugin" | `/capture` (the `capture` skill), `plugins/index.md`, `plugins/write-a-file.md` |
| "can I trust this plugin", "what does the card mean", "what can it see" | `plugins/trust.md`, `plugins/ask-clio.md` |
| "share my plugin", "publish it", "plugin check says..." | `plugins/share.md`, `plugins/check-and-test.md`, `plugins/reference.md` |
| "it asked me something", "it's waiting for me" | `sessions.md`, `following-work.md` |
| "it refused", "it is not allowed to" | `security-and-sandbox.md`, `troubleshooting.md` |

When the person wants the thing made and not explained, do not answer from the pages: load the
`capture` skill and make it.

The map's descriptions are the final word: use them when a row above does not fit.

## Show instead of tell

Show when a picture helps more than prose. The pages carry their screenshots as
Markdown images (`![alt](plugin-asset://guide/captures/<name>.webp)`); put the ones
that help into your answer exactly as the page writes them, next to the step they
show. They render in the conversation from the installed docs, offline.

- **A how-to with more than three actions in the app:** one action per step, each
  with the screenshot of its screen when the page has one. The person does these
  steps in the app while reading, so when you can create views, give them a
  `clio.steps.v1` guide: it keeps their place, lets them tick off each step, and
  puts the capture beside the action, with a mark on the control to click (each
  step's `visual` is `kind: "image"` with the same `plugin-asset://` reference;
  the `a2ui-catalog-clio-workspace` skill has its fields). Several steps often
  happen on one screen, so one capture can serve each of them, every step with
  its own mark; look at the capture to place each mark on its control. The
  guide sits right above the reply, so the reply says what the guide covers and
  what it leaves out rather than listing the steps a second time. Where views
  cannot be created, write the numbered steps with each screenshot under its
  step.
- **Where something is in the app:** the page's screenshot of that screen.
- **How parts fit together** (a plugin's parts, a flow's shape, what calls what): a
  Mermaid diagram (a `mermaid` code block, or `clio.mermaid.v1`).
- **A choice the person has to make** (which part type, which marketplace, which
  model): a `ChoicePicker` with one option per choice and what each means, or a short
  table.

Use a screenshot only when the page you answer from shows it, and only the ones that
help: one screen is often enough. A short answer stays prose. Never link an image
from the web; every screenshot the docs have is bundled.

## Questions about this installation

"Which plugins do I have?", "what does my agent carry?", "is the hdf5 tool
available?" are about this CLIO, not about the docs. Answer them from what the
running conversation knows: the agent's plugin list in the session facts,
`search_tools` for a tool, and the plugin inventory. Use the docs only to explain
what a plugin or setting does, never to say what is installed.
