# Named connection

An external service the session reached through an MCP connection the person saved (an
instrument's control service, a lab database, a home server). The plugin names the connection;
the credentials stay with CLIO. Load `examples/beamline-control/plugin.py` and
`examples/beamline-control/plugin.json`.

Connections are the one thing here the class has no list for. They go in a `plugin.json` beside
`plugin.py`, with the plugin's id as `name` and nothing the class already says:

```text
"extensions": {"ai.iowarp.clio": {"connections": {"<tool namespace>": "<saved connection>"}}}
```

- The namespace is the prefix its tools get (`beamline_`). Use the one the session's calls had.
- The connection is the name under **Extensions > MCP connections**. Without it there, the
  plugin loads and its tools are missing.
- Pair it with a skill that says how to use the service.
- Never write an MCP server for a service that has a saved connection. For a service with a web
  API and a key, use a sign-in in a tool or a data function (`references/access.md`).
