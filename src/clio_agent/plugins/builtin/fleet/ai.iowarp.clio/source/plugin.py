"""The fleet tools: which models work can run on, and what each account has left."""

from clio import Plugin, native_tool


class Fleet(Plugin):
    """The models this agent can run work on: list_models, usage (each account's windows,
    balance and spend) and refresh_provider_models."""

    title = "Models and Usage"
    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["models", "usage", "providers"]
    tools = [
        native_tool("list_models"),
        native_tool("usage"),
        # Provider model catalogs (the update-models skill).
        native_tool("refresh_provider_models"),
    ]
