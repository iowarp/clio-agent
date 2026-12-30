"""The float program's own view of its fleet, served by a small server that talks to it."""

from clio import McpServer, Plugin, PluginRoot, Skill


class FloatFleet(Plugin):
    """The float program's fleet on a map and, on a click, a float's latest profile."""

    mcp = [
        McpServer.stdio(
            "fleet",
            "python3",
            [PluginRoot / "server.py"],
            env={"FLEET_API": "https://floats.example-ocean.org/api/v1"},
            files=["server.py", "view.html"],
        )
    ]
    skills = [
        Skill.text(
            "float-fleet",
            "Show the float program's fleet or a float's profile ('where are our floats?', "
            "'what did float 4903 measure?').",
            "Call `fleet_show_fleet` (with `region` when the person names one). The program's own "
            "view opens in the conversation. Say in one line how many floats are active. When "
            "the person asks about the float they picked, the view has told you which it is.",
        )
    ]
