"""NDP viewer: a tab with the datasets of your National Data Platform endpoint.

NOT RUN by CLIO's tests or by whoever wrote it: it needs an NDP account and an endpoint of the
platform. ``tests/fixtures/plugins/shelf`` is the same plugin for a service that the tests start,
and ``e2e/test_plugin_sign_ins.py`` runs it.

Before you use it:

1. Write the name of your endpoint's computer in ``ENDPOINT``, and its path in ``BASE``.
2. Sign in to the National Data Platform in CLIO, once.
3. Read the plugin's card and trust it. It says "Uses your saved connection: National Data
   Platform" with that one host.

CLIO adds the sign-in to each request on its way out. Neither this file nor the page ever has
it, and it is sent to no other host.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from clio import Capability, Connection, Plugin, PluginHost, SignIn, Tab, tool, view_data
from clio.host import WebResponse

#: The computer of your endpoint. CHANGE THIS, or CLIO finds no such host.
ENDPOINT = "your-endpoint.example.org"
#: What comes after it in the endpoint's address; empty for nothing.
BASE = "/api"


async def _ask(host: PluginHost, path: str, **query: str) -> Any:
    address = f"https://{ENDPOINT}{BASE}{path}"
    if query:
        address += "?" + urlencode(query)
    answer: WebResponse = await host.web.request(address, sign_in="ndp", timeout=30)
    if answer.status in (401, 403):
        raise ValueError("The endpoint did not accept your sign-in. Sign in to NDP again in CLIO.")
    if not answer.ok:
        raise ValueError(f"The endpoint answered {answer.status}.")
    return answer.json()


@view_data("datasets")
async def datasets(request: dict[str, Any], host: PluginHost) -> dict[str, Any]:
    """The datasets that match what the person typed, for the page."""

    rows = await _ask(host, "/search", terms=str(request.get("text") or ""), server="local")
    return {
        "datasets": [
            {
                "title": row.get("title") or row.get("name") or "",
                "about": row.get("notes") or "",
                "files": len(row.get("resources") or []),
            }
            for row in rows
        ]
    }


@tool(read_only=True)
async def ndp_search(text: str, host: PluginHost) -> list[dict[str, Any]]:
    """Search the datasets of the person's National Data Platform endpoint."""

    rows: list[dict[str, Any]] = await _ask(host, "/search", terms=text, server="local")
    return rows[:20]


class NdpViewer(Plugin):
    """Shows the datasets of your National Data Platform endpoint."""

    title = "NDP viewer"
    version = "0.1.0"
    tabs = [Tab("datasets", title="NDP", icon="database", page="views/datasets.html")]
    data = [datasets]
    tools = [ndp_search]
    sign_ins = [SignIn("ndp", connection=Connection.ndp, hosts=[ENDPOINT])]
    capabilities = [Capability.web]
