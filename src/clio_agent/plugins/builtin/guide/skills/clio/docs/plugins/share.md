---
title: "Share a plugin"
description: "Export a plugin file as a plugin package, see what other programs can use of it, and publish it in a marketplace of your own or in CLIO's."
source: https://clio.iowarp.ai/docs/plugins/share/
---

# Share a plugin

Export a plugin file as a plugin package, see what other programs can use of it, and publish it in a marketplace of your own or in CLIO's.

A plugin file can be sent as it is. Someone saves it in their **My plugins** folder and gets its card. To have others install a plugin and receive updates, export it as a plugin package and put it in a marketplace.

## Export

```console
$ clio-agent plugin export lab-checks --out dist \
    --version 1.0.0 --author "Beamline 7" --license MIT
```

A shared plugin needs a version, an author and a license. Give them here, or write `version`, `author` and `license` in the class. If one is missing, the command says which, and writes nothing.

It prints what it wrote:

```text
Wrote lab-checks 1.0.0 to dist/lab-checks
Any host runs:
  A skill: check-a-run
  A skill: name-a-run
Only CLIO runs:
  A command: check-run
  A reminder: raw-data
  A setting: frames
  A subagent: units-reviewer
  Text for the agent's instructions
Left out:
  .env: it looks like a credential, and those are never shared
  .git/: it belongs to a tool of yours, such as Git or an editor
  todo.txt: neither the class nor another file of the plugin names it
```

## What is in a package

```text
lab-checks/
  plugin.json made from the class
  skills/
    check-a-run/
      SKILL.md
    name-a-run/
      SKILL.md written from `Skill.text`
  ai.iowarp.clio/
    source/ your files, as you wrote them
      plugin.py
      skills/
```

`plugin.json`, `skills/` and `mcp.json` are the [Agent Plugins](https://agent-plugins.org/specification) standard. A program that supports it, such as Claude Code, runs **the skills and the MCP servers** of your package. **Tools, behaviors, commands, reminders, tabs, viewers, flows and settings** run in CLIO only. The export tells you which is which.

Do not edit what the export wrote. Change your file and export again. The check reports a package whose manifest no longer matches its class (`manifest_out_of_date`).

### What is left out

A package has `plugin.py` and the files that the class, or a file that ships, names. A folder that is named ships whole. The rest is left out and listed, so look at the list:

- a file whose name your code puts together while it runs is not found. Name its folder in the code, such as `Path(__file__).parent / "data"`;
- anything that looks like a credential never ships. If the plugin uses such a file, nothing is exported (`plugin_names_credential`).

## A marketplace of your own

A marketplace is a folder or a Git repository with one file that names it, and the packages:

```text
lab-marketplace/
  ai.iowarp.clio/
    marketplace.json
  plugins/
    lab-checks/
      plugin.json
```

```json title="ai.iowarp.clio/marketplace.json"
{
  "name": "beamline-7",
  "description": "Plugins of beamline 7.",
  "min_clio_version": "0.9.7.9"
}
```

`clio-agent plugin export lab-checks --out lab-marketplace/plugins` puts a package where it belongs. Then:

1. Check everything in it, as an install does:

   ```console
   $ clio-agent plugin check lab-marketplace
   ```

2. Push it to a Git host. Others install it with its address, in **Settings** or on the command line:

   ```console
   $ clio-agent plugin install https://github.com/beamline-7/lab-marketplace
   $ clio-agent plugin trust beamline-7
   ```

   The second command lets its code run, after they have read what each plugin can do.

The class travels in the package, so the marketplace can be where you work on the plugin. Change `ai.iowarp.clio/source/plugin.py` there, and have the generated files written again:

```console
$ clio-agent plugin export lab-marketplace/plugins
```

It writes in place, for every package with a class. With `--check` it writes nothing and fails where a file is not what its class makes: run that in the repository's CI. Keep in `plugin.json` only [what no attribute of the class says](docs/plugins/package.md#pluginjson); it stays as you wrote it.

A marketplace can also hold [agents](docs/sdk/agents.md), and list a plugin from another repository by its commit.

## CLIO's marketplace

[CLIO's own marketplace](https://github.com/iowarp/clio-agent-marketplace) is open to everyone. Put your package in `plugins/<name>/` on a branch of a fork, and open a pull request to `develop`. Its [contributing guide](https://github.com/iowarp/clio-agent-marketplace/blob/develop/CONTRIBUTING.md) has the rules. Two of them the export tells you about already:

- a server that runs as a program needs a `tools.json` that lists its tools;
- a server needs a description, which the agent reads while its tools are not loaded.

## Versions

- Raise `version` with every change you publish. People who installed the plugin get the new version when they update the marketplace.
- An update that changes code, or anything on the card, waits until the person accepts it. The version they trusted runs until then. An update of text alone applies at once.
- `min_clio_version` in `marketplace.json` is the oldest CLIO that can use this revision. A CLIO that is older keeps the last revision it can use. Raise it when you use something new, because an older CLIO refuses a plugin with a part it does not know.
- Do not change a plugin's `id` or the names of its tools without need. Conversations and other plugins refer to them.
