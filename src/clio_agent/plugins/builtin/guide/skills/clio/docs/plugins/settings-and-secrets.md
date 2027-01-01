---
title: "Add settings, models and secrets"
description: "Values the person chooses, a model your code can ask, keys and saved connections that CLIO adds to your requests, and secrets for an MCP server."
source: https://clio.iowarp.ai/docs/plugins/settings-and-secrets/
---

# Add settings, models and secrets

Values the person chooses, a model your code can ask, keys and saved connections that CLIO adds to your requests, and secrets for an MCP server.

Your file never holds a key, an address that differs per person, or the name of a model. The class says what it needs, and the person gives it once.

| Your code needs | List |
|---|---|
| A value the person may change | `settings` |
| A model to answer a question | `roles` |
| A key for a web service, or a sign-in the person has in CLIO | `sign_ins` |
| A key for an MCP server | `Secret.env(...)` in the server's `env` or `headers` |

## Settings

```python title="lab-checks/plugin.py"
    settings = [Setting("frames", "Frames in a run", 1800)]
```

`Setting(name, title, default)` appears on the plugin's page in **Settings**. The default says which kind of value it takes: text, a number, or true or false. Read it with `await host.settings.get("frames")`, and list `Capability.settings`.

## Ask a model

A role is a model your code asks, by what it is for. The person chooses which one:

```python title="tracker-tab/plugin.py"
@tool(read_only=True, title="Summarize the open issues")
async def summarize_issues(host: PluginHost) -> str:
    """Says in a few lines what the team's open issues are about."""
    listed = json.dumps(await open_issues(host))
    return (await host.models.complete("summary", f"What are these about, briefly?\n{listed}")).text
```

```python title="tracker-tab/plugin.py"
    roles = {"summary": Role("Summarizes the open issues")}
```

The plugin's page in **Settings** has the role under **Its models**, with your description. Until the person chooses, the request goes to the model you suggest with `prefers=Prefers(...)`, else to the conversation's. Your code never needs the key of a model provider.

A script chooses for the person, and sets a setting, with the plugin's ref. That is `<marketplace>/<id>`, and `private-local/<id>` for a file in **My plugins**:

```py
from clio_agent.client import ClioClient

with ClioClient() as client:
    client.plugins.set("private-local/lab-checks", "frames", 900)
    client.plugins.set_role("private-local/tracker-tab", "summary", "openai_codex/gpt-5-mini")
```

`None` in the place of the value or the model goes back to what the plugin says.

## Sign in to a service

A `SignIn` has CLIO add a key to your requests on their way out. Your code gives the name of the sign-in and never sees the key:

```python title="tracker-tab/plugin.py"
SERVICE = "https://tracker.example.org"

async def open_issues(host: PluginHost) -> list[dict]:
    answer = await host.web.request(f"{SERVICE}/api/issues?state=open", sign_in="tracker")
    if not answer.ok:
        raise ValueError(f"The tracker answered {answer.status}.")
    return answer.json()
```

```python title="tracker-tab/plugin.py"
    sign_ins = [
        SignIn(
            "tracker",
            title="Tracker API key",
            description="From your profile page in the tracker",
            hosts=["tracker.example.org"],
        )
    ]
    capabilities = [Capability.web, Capability.models]
```

- The card has a field for the key, which the person may leave empty. `description` tells them where to find it.
- When a request first needs a key that is not there, CLIO asks for it above the view or in the conversation, and the request waits. If they choose **Not now**, or nobody is there, it fails with `sign_in_missing` and the message "no key was given": show that message on your page.
- CLIO sends it to the hosts in `hosts` and to no other.
- It goes in the header `Authorization: Bearer ...`. For another, write `header="X-Api-Key", scheme=""`.

If the person already has a connection to the service in CLIO, use that instead of asking for a key:

```py
from clio import Connection, SignIn

mine = SignIn("repos", connection=Connection.github, hosts=["api.github.com"])
```

A connection goes only to its own service. An address of the National Data Platform is the person's own, so for `Connection.ndp` you name the host of your endpoint.

A function a page reads can use a sign-in too. It may only read (`GET`), and the card then says that the plugin's views read from there with your sign-in.

## A key for an MCP server

An MCP server is another program or service, so it must be given the key:

```python title="lab_servers.py"
    settings = [
        Setting("CLUSTER", "Cluster address", "login.example.org", description="For its jobs"),
    ]
    mcp = [
        McpServer.http(
            "wiki",
            "https://wiki.example.org/mcp",
            headers={"Authorization": Secret.env("WIKI_AUTHORIZATION")},
        ),
        McpServer.stdio(
            "cluster",
            "uvx",
            ["lab-cluster-mcp", "--host", "${CLUSTER}"],
            env={"SSH_AUTH_SOCK": "${CLIO_SSH_AGENT:-}"},
        ),
    ]
```

- `Secret.env("WIKI_AUTHORIZATION")` is a name, not a value. The person gives the value on the card, and CLIO passes it to this server alone. A header's secret is its whole value, with `Bearer` in front if the server wants that.
- `"${CLUSTER}"` is filled with the setting of that name. A setting may be in a server's arguments and address. A secret may not: other programs can read them.
- `"${CLIO_SSH_AGENT:-}"` lets the server sign in to other machines with the person's SSH keys: those their SSH agent holds, and the files in `~/.ssh`, which are closed to every other plugin. The card says "can sign in to other machines as you". For a Kerberos ticket, write `"KRB5CCNAME": "${CLIO_KERBEROS_TICKET:-}"`.
- CLIO's own environment is never read for a plugin. A name that is neither a secret nor a setting is reported as [`plugin_variable_undeclared`](docs/plugins/reference.md#findings).

> **Caution**
>
> A server that receives a secret can read it. Prefer a `SignIn` where a web request is enough.
