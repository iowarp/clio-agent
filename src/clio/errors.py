"""The errors that defining an agent or a plugin raises, and the base of the SDK's own.

What a server or a run raises builds on :class:`ClioSDKError` in
:mod:`clio_agent.client.errors`.
"""

from __future__ import annotations


class ClioSDKError(Exception):
    """Base class for every error the SDK raises on purpose."""


class AgentDefinitionError(ValueError):
    """An agent class does not satisfy the SDK contract."""


class PluginDefinitionError(ValueError):
    """A plugin class does not satisfy the SDK contract."""


__all__ = ["AgentDefinitionError", "ClioSDKError", "PluginDefinitionError"]
