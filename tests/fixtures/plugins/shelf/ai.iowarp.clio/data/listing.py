"""What the shelf's page reads. The function never has a key."""

from clio import view_data
from clio.host import PluginHost

SERVICE = "http://127.0.0.1:8811"


@view_data("listing")
async def listing(request, host: PluginHost):
    """What is on the shelf, for the page."""

    answer = await host.web.request(f"{SERVICE}/items", sign_in="reader")
    return {"status": answer.status, "items": answer.json()["items"]}
