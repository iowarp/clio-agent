"""What the shelf's page and the agent use. Neither function ever has a key."""

import json

from clio import tool, view_data
from clio.host import PluginHost

SERVICE = "http://127.0.0.1:8811"


@view_data("listing")
async def listing(request, host: PluginHost):
    """What is on the shelf, for the page."""

    answer = await host.web.request(f"{SERVICE}/items", sign_in="reader")
    return {"status": answer.status, "items": answer.json()["items"]}


@tool
async def put_on_shelf(item: str, host: PluginHost) -> str:
    """Put an item on the shelf."""

    answer = await host.web.request(
        f"{SERVICE}/items", method="POST", body=json.dumps({"item": item}), sign_in="desk"
    )
    return answer.text


@tool
async def look_elsewhere(address: str, host: PluginHost) -> str:
    """Look at another service's shelf."""

    return (await host.web.request(address)).text


@tool
async def carry_elsewhere(address: str, host: PluginHost) -> str:
    """Try to use the shelf's sign-in with another service."""

    return (await host.web.request(address, sign_in="reader")).text
