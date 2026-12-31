"""A plugin whose tab is an A2UI surface from its own data function. A test fixture.

``views/dives.js`` draws what ``dives`` gives with CLIO's own renderer; the surface's button runs
``check_dive``. gact-tui's ``journey-plugin-view.spec.ts`` drives it.
"""

from clio import Capability, Plugin, PluginHost, Tab, tool, view_data

CATALOG = "https://iowarp.ai/a2ui/catalogs/clio-workspace/v1"
DIVES = [
    {"dive": f"D-{number:02d}", "site": site, "depth_m": depth, "minutes": minutes}
    for number, (site, depth, minutes) in enumerate(
        [("Reef", 12, 48), ("Wall", 31, 27), ("Reef", 9, 55), ("Wreck", 26, 33), ("Wall", 38, 21)],
        start=1,
    )
]


@tool(title="Mark a dive checked", defer=False)
def check_dive(dive: str) -> str:
    """Records that the person checked a dive's numbers."""
    if dive not in {row["dive"] for row in DIVES}:
        raise ValueError(f"There is no dive {dive}.")
    return f"{dive} is checked."


def _component(kind: str, name: str, **properties: object) -> dict[str, object]:
    return {"id": name, "component": kind, **properties}


@view_data("dives")
async def dives(request: dict, host: PluginHost):
    """The dives as an A2UI surface, with those checked in this conversation."""
    calls = await host.calls.query(tool="check_dive")
    asked = {call.arguments["dive"] for call in calls}
    rows = [{**row, "checked": row["dive"] in asked} for row in DIVES]
    checked = sum(row["checked"] for row in rows)
    picked = {"selection": {"path": "/selection/dives"}, "selectionField": "dive"}
    surface = {"surfaceId": "dives", "catalogId": CATALOG}
    components = [
        _component("Column", "root", children=["heading", "chart", "table", "form"]),
        _component("Text", "heading", text=f"{len(DIVES)} dives, {checked} checked"),
        _component(
            "clio.chart.v1",
            "chart",
            title="Depth and time",
            preset="scatter",
            data=rows,
            xField="depth_m",
            yField="minutes",
            entityField="dive",
            colorField="site",
            height=260,
            **picked,
        ),
        _component(
            "clio.data-table.v1",
            "table",
            columns=["dive", "site", "depth_m", "minutes", "checked"],
            rows=rows,
            **picked,
        ),
        _component("Row", "form", children=["which", "check"], align="end"),
        _component("TextField", "which", label="Dive", value={"path": "/dive"}),
        _component(
            "Button",
            "check",
            child="check-label",
            action={"event": {"name": "check_dive", "context": {"dive": {"path": "/dive"}}}},
        ),
        _component("Text", "check-label", text="Mark checked"),
    ]
    return [
        {"version": "v0.9", "createSurface": surface},
        {"version": "v0.9", "updateComponents": {"surfaceId": "dives", "components": components}},
        {
            "version": "v0.9",
            "updateDataModel": {"surfaceId": "dives", "path": "/dive", "value": ""},
        },
    ]


class DiveLog(Plugin):
    """The dives of a season, drawn from data, and a way to check them off."""

    id = "dive-log"
    title = "Dive log"
    version = "1.0.0"
    tabs = [Tab("dives", title="Dives", icon="list", page="views/dives.html")]
    data = [dives]
    tools = [check_dive]
    capabilities = [Capability.calls]
