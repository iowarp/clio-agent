from clio import Action, Capability, Mention, Plugin, PluginHost, tool, view_data
from clio.host import RecordScope


@tool(title="Log a sample", permission=Action.allow)
async def log_sample(name: str, about: str, host: PluginHost) -> str:
    """Keeps a sample of the lab. Use it when the person says what they made or measured."""
    await host.records.append("sample", {"name": name, "about": about}, key=name)
    return f"{name} is in the log."


@view_data("find-samples")
async def find_samples(request: dict, host: PluginHost) -> list[dict]:
    """The samples whose name has the typed text in it."""
    page = await host.records.query("sample", scope=RecordScope.workspace)
    typed = request["text"].lower()
    return [
        {"id": record.id, "title": record.body["name"], "detail": record.body["about"]}
        for record in page.records
        if typed in record.body["name"].lower()
    ]


@view_data("describe-sample")
async def describe_sample(request: dict, host: PluginHost) -> dict:
    """What the agent reads about the picked sample."""
    record = await host.records.get(request["id"])
    name, about = record.body["name"], record.body["about"]
    return {"title": name, "text": f"The sample {name}: {about}"}


class SampleLog(Plugin):
    """Keeps the lab's samples, and names one in a message with @."""

    tools = [log_sample]
    mentions = [Mention("sample", title="Samples", find=find_samples, describe=describe_sample)]
    data = [find_samples, describe_sample]
    capabilities = [Capability.records]
