"""A plot that grows while the agent works."""

from clio import Action, Capability, Plugin, PluginHost, Tab, tool, view_data


@tool(title="Plot a point", permission=Action.allow)
async def plot_point(series: str, x: float, y: float, host: PluginHost) -> str:
    """Adds a point to the Live plot tab, where each series has a chart of its own.

    Name the series with its unit, such as "loss" or "temperature (K)".
    """
    await host.records.append("point", {"series": series, "x": x, "y": y})
    return f"Added to {series}."


@view_data("points")
async def points(request: dict, host: PluginHost) -> dict[str, list[list[float]]]:
    """The points of each series, by x."""
    series: dict[str, list[list[float]]] = {}
    for record in await host.records.query("point"):
        series.setdefault(record.body["series"], []).append([record.body["x"], record.body["y"]])
    return {name: sorted(row) for name, row in series.items()}


class LivePlot(Plugin):
    """Plots the numbers of a conversation as they come in."""

    instructions = "Numbers that arrive over time can be shown live with plot_point."
    tabs = [Tab("plot", title="Live plot", icon="chart-line", page="views/plot.html")]
    tools = [plot_point]
    data = [points]
    capabilities = [Capability.records]
