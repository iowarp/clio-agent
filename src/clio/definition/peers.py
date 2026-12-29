"""``peers``: the external agents the agent can delegate to, such as ``ClioCoder``.

Each entry is a peer class (:class:`clio.external.ExternalAgent`): one that a plugin on the
server declares, or the script's own, with its address or program in the class. Listing a
plugin's adds the plugin to the class's ``plugins``, so a script need not know which that is;
``without`` drops the plugin in a subclass, and the peer with it. The script's own travels
with the agent, as its subagents do::

    class Desk(StandardAgent):
        peers = [ClioCoder, Weather]
        subagent_models = {ClioCoder: OpenAI("gpt-5.5")}

The agent starts a peer with the delegation tools it already has.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from clio.definition import declared

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"peers": "external agents it can delegate to, such as ClioCoder"}

#: What an agent delegates with: the plugin with the tools, and the one that lets it wait
#: for, read and stop what it started.
_DELEGATES_WITH = ("core", "delegation")


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is a peer the class can delegate to; the plugin of each joins ``plugins``."""

    # Imported here: clio.external defines agents, so it is loading when this module is.
    from clio.agent import AgentDefinitionError  # noqa: PLC0415
    from clio.external import ExternalAgent, defined_by_script  # noqa: PLC0415
    from clio.peer import is_peer, plugin_id, plugins_of  # noqa: PLC0415

    agent = cast("type[Agent]", cls)
    where = f"{cls.__name__}.{name}"
    if issubclass(cls, ExternalAgent):
        raise AgentDefinitionError(f"{where}: a peer cannot be given peers of its own")
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(
            f"{where} must be a list of peer classes, such as [ClioCoder]; got {value!r}"
        )
    subagents = {entry.id for _klass, entries in declared(cls, "subagents") for entry in entries}
    plugins = list(cls.__dict__.get("plugins") or ())
    present = {row.ref.id for row in agent.spec().plugins}
    dropped = {plugin_id(entry) for entry in cls.__dict__.get("without") or ()}
    seen: set[str] = set()
    ids: set[str] = set()
    for peer in value:
        if not is_peer(peer):
            raise AgentDefinitionError(
                f"{where} holds {peer!r}, which is not a peer class. Import one, such as "
                "ClioCoder, from clio.marketplace.default, or define one with "
                "A2aExternalAgent and its card, or AcpExternalAgent and its command"
            )
        shown = peer.__name__
        parent = peer.__base__
        if is_peer(parent) and parent.id == peer.id:
            raise AgentDefinitionError(
                f"{where} holds {shown}, which is {parent.__name__} with settings of its own; "
                f"they apply only when {shown} runs by itself. Write {parent.__name__}, and "
                f"give its model as subagent_models = {{{parent.__name__}: ...}}"
            )
        if not peer.subagent:
            raise AgentDefinitionError(
                f"{where} holds {shown}, which has no subagent name to delegate to. Run it by "
                f"itself with {shown}.run(...)"
            )
        if peer.subagent in seen:
            raise AgentDefinitionError(f"{where} has two peers called {peer.subagent!r}")
        if peer.subagent in subagents:
            raise AgentDefinitionError(
                f"{where} holds {shown}, which the agent would start as {peer.subagent!r}, the "
                "id of one of its subagents. Give that subagent another id"
            )
        if peer.id in ids:
            raise AgentDefinitionError(f"{where} has two peers with the id {peer.id!r}")
        seen.add(peer.subagent)
        ids.add(str(peer.id))
        if defined_by_script(peer):
            peer.script_declaration()  # what cannot be sent is said here
            continue
        brings = plugins_of(peer)
        if len(brings) != 1:
            named = ", ".join(brings) or "none"
            raise AgentDefinitionError(
                f"{where} holds {shown}, and which plugin declares it is not known: its own "
                f"plugins must name that one plugin, and name {named}"
            )
        ((brought, plugin),) = brings.items()
        if brought in dropped:
            raise AgentDefinitionError(
                f"{where} holds {shown}, and {cls.__name__}.without drops {brought!r}, the "
                "plugin that brings it. Keep one of the two"
            )
        if brought not in present:
            plugins.append(plugin)
            present.add(brought)
    if value and (problem := _cannot_delegate(agent)):
        raise AgentDefinitionError(problem)
    if len(plugins) > len(cls.__dict__.get("plugins") or ()):
        agent.plugins = plugins


def content(cls: type, plugin: ScriptPlugin) -> None:
    """Each peer the script defines, as data. It says that a token is needed, never which."""

    from clio.peer import own_peers  # noqa: PLC0415 - as in check

    for peer in own_peers(cls):
        plugin.add(
            f"ai.iowarp.clio/peers/{peer.id}.json",
            json.dumps(peer.script_declaration(), indent=2, sort_keys=True),
        )


def record(cls: type) -> dict[str, Any]:
    """Nothing more: a plugin's peer is in the record by its plugin, the script's own as a file.

    Raises:
        AgentDefinitionError: A subclass kept a peer and dropped what delegates to it.
    """

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - as in check
    from clio.peer import peers_of  # noqa: PLC0415 - as in check

    if any(peers_of(cls)) and (problem := _cannot_delegate(cast("type[Agent]", cls))):
        raise AgentDefinitionError(problem)
    return {}


def _cannot_delegate(cls: type[Agent]) -> str:
    present = {row.ref.id for row in cls.spec().plugins}
    lacks = [plugin for plugin in _DELEGATES_WITH if plugin not in present]
    if not lacks:
        return ""
    return (
        f"{cls.__name__} has peers and cannot delegate to them: its plugins do not have "
        f"{' or '.join(repr(plugin) for plugin in lacks)}. Write plugins = {lacks} with what "
        "the class lists, or build it on clio.marketplace.default.StandardAgent"
    )
