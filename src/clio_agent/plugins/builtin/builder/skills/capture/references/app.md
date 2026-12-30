# App (MCP App)

A view that belongs to another application or system: one that owns the data and its behaviour,
such as an observing program's data service, an instrument's controller or a lab system with its
own records and actions, and that other hosts than CLIO should show too. The system's MCP server
shows it and answers its requests. For data CLIO holds, for a file, or for a page that only reads
a web service, make a tab or a viewer instead (`references/view.md`).

If the system already has an MCP server or a connector, the plugin uses it through a
named connection (`references/connection.md`) and only adds the skill; it writes a
server only when none exists.

## How an MCP App works

- An MCP server in the class's `mcp` list talks to the system. One of its tools names
  a `ui://` resource in `_meta.ui.resourceUri`; CLIO shows that page in a card in the
  conversation, the person can open it in a tab, and the agent can look at it.
- The resource is one HTML page served with `mimeType: "text/html;profile=mcp-app"`.
  It runs sandboxed and talks to CLIO only through `postMessage` (JSON-RPC 2.0): it
  sends `ui/initialize`, receives `ui/notifications/tool-result` (the opening tool's
  `structuredContent`), reports its height with `ui/notifications/size-changed`, and
  asks the system for more through `tools/call` on its own server's tools.
- A tool only the page calls (more detail when the person clicks) has
  `visibility: ["app"]`; the opening tool has `["model", "app"]`.
- What the person picks is reported with `ui/update-model-context`, so the agent knows
  what they are looking at.
- The system's address goes in the server's `env`; credentials go in a connection, never in
  the plugin. The card says which program it starts.

Load `examples/float-fleet/plugin.py`, `examples/float-fleet/server.py` and
`examples/float-fleet/view.html`: an oceanographic program's floats on a map, and a float's
profile, fetched from the program when the person clicks it. An MCP App's page is not a
plugin's page: it has no kit, and its script is inside it.
