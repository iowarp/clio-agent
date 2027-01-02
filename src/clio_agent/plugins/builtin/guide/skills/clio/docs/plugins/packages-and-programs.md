---
title: "Use packages and programs"
description: "Name the Python and npm packages your plugin needs, and CLIO installs them for this plugin alone. What is refused, how versions stay fixed, and the programs CLIO can bring."
source: https://clio.iowarp.ai/docs/plugins/packages-and-programs/
---

# Use packages and programs

Name the Python and npm packages your plugin needs, and CLIO installs them for this plugin alone. What is refused, how versions stay fixed, and the programs CLIO can bring.

## Python packages

List what your code imports in `requirements`:

```python title="molar_mass.py"
@tool(read_only=True, title="Work out a molar mass")
def molar_mass(formula: str) -> dict:
    """The molar mass of a compound in g/mol, and its share of each element by mass.

    Write the formula as text, such as "CuSO4(H2O)5".
    """
    import periodictable

    compound = periodictable.formula(formula)
    shares = {str(element): share for element, share in compound.mass_fraction.items()}
    return {"formula": formula, "g_per_mol": compound.mass, "mass_fraction": shares}

class MolarMass(Plugin):
    """Works out molar masses from a table of the elements."""

    tools = [molar_mass]
    requirements = ["periodictable>=2.0"]
```

The card says **Installs** for each. When the person accepts, CLIO looks the packages up, fixes their versions, and installs them in an environment of this plugin. Your packages do not meet those of CLIO or of another plugin, so two plugins can need different versions of one.

- **Versions stay.** What was accepted is what runs, on every start. **Update packages** on the plugin's page looks for newer ones, and asks before it uses them.
- **Only wheels.** A package that must be built from source is refused, because building runs its code. So is a web address or a path in place of a name.
- **A package that cannot be found** is reported when you accept (`requirements_failed`), with its name and the reason. Nothing is accepted then.

CLIO runs Python 3.14. If a package has no wheel for it on your system, the message says so.

A [flow](docs/sdk/flows.md) runs in CLIO's own process and cannot use these packages. Let the flow call a tool of your plugin that does.

## npm packages

List what your pages and your Node.js programs import in `npm_requirements`, each with one exact version. This plugin has one package of each kind: its tab sets a formula with KaTeX, and its tool and tab work out the mass with `periodictable`.

```python title="formula-sheet/plugin.py"
class FormulaSheet(Plugin):
    """Sets a chemical formula as a textbook does, and works out its molar mass."""

    title = "Formula sheet"
    tabs = [Tab("sheet", title="Formula sheet", icon="calculator", page="views/sheet.html")]
    tools = [molar_mass]
    data = [mass]
    requirements = ["periodictable>=2.0"]
    npm_requirements = ["katex@0.16.11"]
```

In the page's script, import the package by its name. What it needs comes along, each in the version it asks for:

```js title="formula-sheet/views/sheet.js"

```

Its other files, such as a style sheet, are under `@packages/`, counted from the page:

```html title="formula-sheet/views/sheet.html"
    <link rel="stylesheet" href="@packages/katex/dist/katex.min.css" />
```

The whole plugin is in [`examples/plugins/formula-sheet`](https://github.com/iowarp/clio-agent/tree/develop/examples/plugins/formula-sheet). Copy the folder to your plugins folder, and it works in the next message. `clio-agent plugin new NAME --npm` starts a smaller one of your own.

- **The card lists them.** It has the packages you name, and how many they bring along, from which registry, and about how large they are. Nothing is fetched before the person accepts.
- **You need no Node.js and no build step.** CLIO fetches each file itself, compares it with the SHA-512 the registry states, and unpacks it. It runs no script of a package, so one that compiles something when it is installed does not work.
- **The page waits.** The first time, the tab says how many packages are there, and opens by itself.
- **Your registry is used.** CLIO reads `registry`, the registries of scopes and their sign-ins from `.npmrc`, and `npm_config_registry`. A company's mirror works for plugins as it does for npm.

### Which packages work in a page

A page has no bundler, so a package needs a module a browser can run: `"type": "module"`, or `module` or `import` in its `package.json`. KaTeX, CodeMirror, three.js and D3 have one. React and lodash have only CommonJS (`require`), and a package for Node.js needs what no browser has. The browser then says `Failed to resolve module specifier`.

For such a package, or to load one file in place of hundreds, build the page yourself, with esbuild or Vite, and put the output beside the page. It is a file of your plugin like any other.

### In a Node.js program

An MCP server of your plugin that is a Node.js program, a command of its `hooks/hooks.json`, and a program your code starts import the same packages by name. They run in the sandbox, and need no network to find the packages. Node.js itself must be on the computer, or come with `Runtime.documents`. It must be version 20.6 or newer. Only what imports one of them waits for the packages on the first use: your Python tools do not.

### In a package

`clio-agent plugin export` writes `npm-lock.json` beside `plugin.json`: every package with its version, address and SHA-512, in npm's own format. Who installs your plugin gets exactly those. Commit the file. Behind a company's mirror it has the mirror's addresses: export with the public registry (`npm_config_registry=https://registry.npmjs.org/`) what others are to install. `clio-agent plugin check` says when it is missing or is for other packages.

### What a package can do

A package runs as your plugin does, with what your card says and no more. In a page it reads what the page shows and the data the page asks for, and it reaches the hosts you list. In a Node.js program it has the sandbox of your plugin's other programs, which can read most files of the person's. CLIO compares files with what was accepted. **Have CLIO review it** reads your plugin's files, names the packages, and says that it did not read them. Choose packages you trust.

## Programs

CLIO can bring five programs: a Chromium browser, Tectonic for LaTeX, the documents helper, ripgrep and the GitHub CLI. CLIO's own plugins have the tools that run them. To use one, require the plugin and call its tool:

```py
from clio import Capability, Plugin, PluginHost, tool
from clio.marketplace.default import latex

@tool(title="Build the lab report")
async def build_report(entry: str, host: PluginHost) -> object:
    """Builds the lab's report, a .tex file, as a PDF."""
    return (await host.tools.call("latex_build", {"entry": entry})).result

class LabReport(Plugin):
    """Builds the lab's report the same way every time."""

    tools = [build_report]
    requires = [latex]
    capabilities = [Capability.tools]
```

A plugin you require brings its programs along. CLIO downloads them in the background when a conversation with the plugin opens. A tool that needs one waits for the download and then runs.

`runtimes = [Runtime.tectonic]` on your class has CLIO prepare the program without requiring a plugin, and puts a **Downloads** line on your card.

Any other program must already be on the computer. Your code starts it with `await host.processes.run(["h5dump", path])`, in the sandbox of the conversation, and lists `Capability.processes`.
