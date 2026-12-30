"""A service that needs a key, and a question to a model. Neither key is ever in this file."""

import json

from clio import Capability, Plugin, PluginHost, Role, SignIn, Tab, tool, view_data

SERVICE = "https://tracker.example.org"


async def open_issues(host: PluginHost) -> list[dict]:
    answer = await host.web.request(f"{SERVICE}/api/issues?state=open", sign_in="tracker")
    if not answer.ok:
        raise ValueError(f"The tracker answered {answer.status}.")
    return answer.json()


@view_data("issues")
async def issues(request: dict, host: PluginHost) -> list[dict]:
    """The open issues, for the page."""
    return await open_issues(host)


@tool(read_only=True, title="Summarize the open issues")
async def summarize_issues(host: PluginHost) -> str:
    """Says in a few lines what the team's open issues are about."""
    listed = json.dumps(await open_issues(host))
    return (await host.models.complete("summary", f"What are these about, briefly?\n{listed}")).text


class TrackerTab(Plugin):
    """Shows the open issues of the team's tracker, and summarizes them."""

    title = "Tracker"
    tabs = [Tab("issues", title="Issues", icon="list", page="views/issues.html")]
    data = [issues]
    tools = [summarize_issues]
    roles = {"summary": Role("Summarizes the open issues")}
    sign_ins = [
        SignIn(
            "tracker",
            title="Tracker API key",
            description="From your profile page in the tracker",
            hosts=["tracker.example.org"],
        )
    ]
    capabilities = [Capability.web, Capability.models]
