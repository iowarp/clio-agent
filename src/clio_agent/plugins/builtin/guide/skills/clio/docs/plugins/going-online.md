---
title: "Go online"
description: "Name the hosts a plugin's page and code may reach. What happens when they try another one, what this computer and your network count as, and what stays closed."
source: https://clio.iowarp.ai/docs/plugins/going-online/
---

# Go online

Name the hosts a plugin's page and code may reach. What happens when they try another one, what this computer and your network count as, and what stays closed.

A plugin reaches the hosts its class names. Everything else is blocked until the person says yes.

## From a page

The page of this plugin asks a public service for the day's earthquakes:

```python title="quake-list/plugin.py"
class QuakeList(Plugin):
    """Lists the earthquakes of the last day, from the USGS."""

    tabs = [Tab("quakes", title="Earthquakes", icon="map", page="views/quakes.html")]
    network = ["earthquake.usgs.gov"]
```

```js title="quake-list/views/quakes.js"
async function load() {
  try {
    const answer = await fetch(FEED);
    if (!answer.ok) throw new Error(`The USGS answered ${answer.status}.`);
    const { features } = await answer.json();
    rows.replaceChildren(...features.map(row));
    status.textContent = features.length ? '' : 'No earthquake of 4.5 or more in the last day.';
  } catch (error) {
    status.textContent = `The list could not be read. ${error.message}`;
  }
  view.ready();
}
```

The service must allow requests from other sites (CORS), as public data services usually do. If it does not, read it from Python.

A script or a font from another host is the same: name the host in `network`, or put the file beside the page.

## From Python

List `Capability.web` and use `host.web`:

```py
from clio import Capability, Plugin, PluginHost, tool

@tool(read_only=True, title="Find a structure")
async def find_structure(name: str, host: PluginHost) -> str:
    """The entry of a protein in the Protein Data Bank, as text."""
    answer = await host.web.request(f"https://files.rcsb.org/header/{name}.pdb")
    if not answer.ok:
        raise ValueError(f"The Protein Data Bank has no entry {name} (it answered {answer.status}).")
    return answer.text

class ProteinBank(Plugin):
    """Finds structures in the Protein Data Bank."""

    tools = [find_structure]
    network = ["files.rcsb.org"]
    capabilities = [Capability.web]
```

A read-only tool sends `GET` and `HEAD` by itself; CLIO asks the person about any other method. A package in `requirements` that opens its own connections is held to the same hosts.

A function a page reads has less: it reaches the hosts of the class's [`sign_ins`](docs/plugins/settings-and-secrets.md#sign-in-to-a-service). For a host in `network`, let the page fetch it.

## Write a host

| Where it is | Write |
|---|---|
| The internet | The exact name: `api.example.org`. No `https://`, no path and no `*`. It is reached over HTTPS only |
| This computer | `localhost:8888` |
| Your network | `10.0.0.5`, or `printer.local`, with `:port` when it is not a usual one |

One list holds for the pages and the Python code, and the card shows each host with where it is.

A page runs where you look at CLIO, and Python runs where the agent runs. With an agent on another machine, `localhost` is a different computer for each of them.

## Another host

When a page or your code tries a host that is not in the list, the request is blocked and CLIO asks the person: "Let Quake List connect to tiles.example.org?". The question stands above the view that tried, and in a conversation it is a card there too. One answer is enough.

- After **Allow**, the page loads again, and a request from Python goes on. The host is kept with the plugin, and the plugin's card lists it under **You allowed it**, with **Take back** beside it.
- After **Don't allow**, the plugin is not asked about that host again in this conversation. A page's `fetch` fails, and Python gets a `HostError` with the reason `host_not_allowed`, or `method_not_allowed` for something it wanted to send. Its message says so in words the person understands, and a page can show it.

So add the hosts you know to `network`. The person then reads them once, on the card, and is not interrupted later.

One address stays closed without a question: CLIO's own service. A page that wants something of CLIO uses the [view kit](docs/plugins/tabs.md#what-the-view-kit-can-do), and Python uses `PluginHost`.
