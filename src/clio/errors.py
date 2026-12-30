"""The errors that defining an agent or a plugin raises, and the base of the SDK's own.

What a server or a run raises builds on :class:`ClioSDKError` in
:mod:`clio_agent.client.errors`.
"""

from __future__ import annotations

from enum import StrEnum


class ClioSDKError(Exception):
    """Base class for every error the SDK raises on purpose."""


class AgentDefinitionError(ValueError):
    """An agent class does not satisfy the SDK contract."""


class PluginProblem(StrEnum):
    """What is wrong with a plugin's class, by the code every surface of CLIO shows.

    The server's own list (``clio_agent.plugins.findings.FindingCode``) has these and the ones
    only it can find.
    """

    #: The class has an attribute no part uses.
    plugin_attribute_unknown = "plugin_attribute_unknown"
    #: A decorated function is in no list.
    plugin_part_not_listed = "plugin_part_not_listed"
    #: A list holds another kind of part, such as a hook in ``tools``.
    plugin_part_wrong_kind = "plugin_part_wrong_kind"
    #: What the class names is not there, such as a skill's folder.
    plugin_part_missing = "plugin_part_missing"
    #: A path leaves the plugin's folder.
    plugin_path_outside = "plugin_path_outside"
    #: A script listed a part that cannot run in a script.
    part_needs_installing = "part_needs_installing"


class PluginDefinitionError(ValueError):
    """A plugin class does not satisfy the SDK contract.

    Attributes:
        problem: The kind of mistake, when it is one that has a name.
        fix: What to do about it. It ends the exception's text too.
    """

    def __init__(
        self, message: str, *, problem: PluginProblem | None = None, fix: str = ""
    ) -> None:
        super().__init__(f"{message} {fix}" if fix else message)
        self.message = message
        self.problem = problem
        self.fix = fix


__all__ = ["AgentDefinitionError", "ClioSDKError", "PluginDefinitionError", "PluginProblem"]
