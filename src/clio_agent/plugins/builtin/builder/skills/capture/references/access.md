# What a plugin reaches, and its card

The person accepts a plugin on its card, which CLIO makes from the class. Each line below puts
something on it. State what the plugin uses and nothing more: each addition is asked about.

| In the class | What it gives | On the card |
| --- | --- | --- |
| `capabilities = [Capability.records]` | `host.records` in its code (`references/plugin-file.md`) | Keeps records of its own. They are the plugin's and no other's: nothing of the conversation is read. `calls`, `context`, `tasks`, `artifacts` and `session` read the conversation, which the card lists under "Can see" |
| `capabilities = [Capability.live_connections]` | For a page: `RTCPeerConnection`, as a service with live video needs. The others for pages are `microphone`, `camera`, `answer`, `thinking` and `send_messages` (`references/view.md`). Sound and video need none | Connects to any computer; hears, sees, reads or sends |
| `network = ["api.example.org"]` | Its pages and code may reach that host: `fetch`, a library, a map. Exact names, no `https://` or `*`; `localhost:8888` for this computer | Goes online |
| `sign_ins = [SignIn(...)]` | `host.web.request(url, sign_in="name")`, for its hosts only | Uses your key, and where |
| `roles = {"summary": Role("Writes the summary")}` | `host.models.complete("summary", text)`, on the model the person picks | Adds a role |
| `requirements = ["pymatgen>=2026.1"]` | Python packages, as wheels, in an environment of its own | Installs |
| `runtimes = [Runtime.tectonic]` | A program CLIO installs: `chromium`, `tectonic`, `documents`, `ripgrep`, `github_cli` | Downloads |
| `@tool(read_only=True)` or `permission=Action.allow` | The tool runs without asking | Runs without asking. It says "can only read" with `read_only=True`, "can change files" with `read_only=False`, and neither when you leave it out |
| `@hook(..., may=[...])` | What the behavior may do | Can see, change, stop or ask |
| `mcp = [McpServer...]` | A server and its tools | Starts a program, or goes online |

A host nobody listed is not lost: the person is asked when the code first tries it. So is a
capability of a page.

## A service with a key

Load `examples/tracker-tab/plugin.py`. The code names a sign-in and never has the key. CLIO adds
it on the way out and asks the person for it on the card. Never ask for a key in the
conversation and never write one in a file.

```text
SignIn("tracker", title="Tracker API key", description="From your profile page",
       hosts=["tracker.example.org"], header="X-Api-Key", scheme="")    # header, scheme: optional
SignIn("ndp", connection=Connection.ndp, hosts=["<the person's NDP endpoint>"])
```

With `connection` it uses what the person saved in CLIO, for the hosts of that service only:
`ndp`, `globus`, `github`, `google_drive`, `dropbox`, `box`, `argonne`. To ask a model, use a
role, never the key of its provider.

A data function reaches the hosts of `sign_ins` with `GET`, and needs `Capability.web` listed.
Without a key, the page can `fetch` a host of `network` itself.

## Afterwards

- A changed version is asked about with what it changes, and the version from before goes on
  until the answer. **Undo** brings it back.
- The person can choose **Accept future edits too** for a plugin whose files they edit
  themselves. What you change with `make_plugin` is always asked about.
- Where this computer cannot confine a plugin's code, the card says that it runs with the
  person's own access, and its tools ask each time.
