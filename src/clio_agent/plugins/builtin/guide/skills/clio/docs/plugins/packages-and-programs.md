---
title: "Use Python packages and programs"
description: "Name the Python packages your plugin needs, and CLIO installs them for this plugin alone. What is refused, how versions stay fixed, and the programs CLIO can bring."
source: https://clio.iowarp.ai/docs/plugins/packages-and-programs/
---

# Use Python packages and programs

Name the Python packages your plugin needs, and CLIO installs them for this plugin alone. What is refused, how versions stay fixed, and the programs CLIO can bring.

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
