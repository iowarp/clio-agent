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

A plugin may list both kinds too: another plugin's peer adds that plugin to what it needs.
Where one of its own is, the person who installs it may say.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from clio.definition import BOTH, Owner, Sink, declared, owner_of, refuse
from clio.definition._lists import a_list, class_at, counted, merged, unique, wrong

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.external import ExternalAgent

ATTRIBUTES = {"peers": "external agents it can delegate to, such as ClioCoder"}
APPLIES_TO = BOTH

#: What an agent delegates with: the plugin with the tools, and the one that lets it wait
#: for, read and stop what it started.
_DELEGATES_WITH = ("core", "delegation")


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a peer the class can delegate to; the plugin of each joins ``plugins``."""

    # Imported here: clio.external defines agents, so it is loading when this module is.
    from clio.external import ExternalAgent, defined_by_script  # noqa: PLC0415
    from clio.peer import is_peer, plugin_id, plugins_of  # noqa: PLC0415

    if owner_of(owner) is Owner.plugin:
        _check_plugin(owner, name, value)
        return
    agent = cast("type[Agent]", owner)
    where = f"{owner.__name__}.{name}"
    if issubclass(owner, ExternalAgent):
        raise refuse(owner, f"{where}: a peer cannot be given peers of its own")
    subagents = {entry.id for _klass, entries in declared(owner, "subagents") for entry in entries}
    plugins = list(owner.__dict__.get("plugins") or ())
    present = {row.ref.id for row in agent.spec().plugins}
    dropped = {plugin_id(entry) for entry in owner.__dict__.get("without") or ()}
    seen: set[str] = set()
    ids: set[str] = set()
    for peer in a_list(owner, name, value, "peer classes, such as [ClioCoder]"):
        if not is_peer(peer):
            raise wrong(
                owner,
                name,
                peer,
                "which is not a peer class. Import one, such as ClioCoder, from "
                "clio.marketplace.default, or define one with A2aExternalAgent and its card, or "
                "AcpExternalAgent and its command",
            )
        shown = peer.__name__
        parent = peer.__base__
        if is_peer(parent) and parent.id == peer.id:
            raise refuse(
                owner,
                f"{where} holds {shown}, which is {parent.__name__} with settings of its own; "
                f"they apply only when {shown} runs by itself. Write {parent.__name__}, and "
                f"give its model as subagent_models = {{{parent.__name__}: ...}}",
            )
        if not peer.subagent:
            raise refuse(
                owner,
                f"{where} holds {shown}, which has no subagent name to delegate to. Run it by "
                f"itself with {shown}.run(...)",
            )
        if peer.subagent in seen:
            raise refuse(owner, f"{where} has two peers called {peer.subagent!r}")
        if peer.subagent in subagents:
            raise refuse(
                owner,
                f"{where} holds {shown}, which the agent would start as {peer.subagent!r}, the "
                "id of one of its subagents. Give that subagent another id",
            )
        if peer.id in ids:
            raise refuse(owner, f"{where} has two peers with the id {peer.id!r}")
        seen.add(peer.subagent)
        ids.add(str(peer.id))
        if defined_by_script(peer):
            peer.script_declaration()  # what cannot be sent is said here
            continue
        brings = plugins_of(peer)
        if len(brings) != 1:
            named = ", ".join(brings) or "none"
            raise refuse(
                owner,
                f"{where} holds {shown}, and which plugin declares it is not known: its own "
                f"plugins must name that one plugin, and name {named}",
            )
        ((brought, plugin),) = brings.items()
        if brought in dropped:
            raise refuse(
                owner,
                f"{where} holds {shown}, and {owner.__name__}.without drops {brought!r}, the "
                "plugin that brings it. Keep one of the two",
            )
        if brought not in present:
            plugins.append(plugin)
            present.add(brought)
    if value and (problem := _cannot_delegate(agent)):
        raise refuse(owner, problem)
    if len(plugins) > len(owner.__dict__.get("plugins") or ()):
        agent.plugins = plugins


def content(owner: type, sink: Sink) -> None:
    """Each peer the script defines, as data. It says that a token is needed, never which."""

    from clio.peer import own_peers  # noqa: PLC0415 - as in check

    for peer in own_peers(owner):
        sink.add(
            f"ai.iowarp.clio/peers/{peer.id}.json",
            json.dumps(peer.script_declaration(), indent=2, sort_keys=True),
        )


def _id(peer: type[ExternalAgent]) -> str:
    return str(peer.id)


def _check_plugin(owner: type, name: str, value: Any) -> None:
    """Each entry is a peer class: the plugin's own, or one of a marketplace."""

    from clio.external import ExternalAgent  # noqa: PLC0415 - as in check

    entries = a_list(owner, name, value, "peer classes")
    for peer in entries:
        base = isinstance(peer, type) and peer.__module__ == ExternalAgent.__module__
        if not isinstance(peer, type) or not issubclass(peer, ExternalAgent) or base:
            advice = "which is not a peer class: define one with A2aExternalAgent or "
            raise wrong(owner, name, peer, f"{advice}AcpExternalAgent")
    unique(owner, name, map(_id, entries), "peers with the id")


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each peer: how CLIO talks to it, and where it is or what is started."""

    from clio.external import A2aExternalAgent, AcpExternalAgent, token_variable  # noqa: PLC0415
    from clio.peer import plugins_of  # noqa: PLC0415

    parts = []
    brought: list[str] = []
    for peer in merged(owner, name, _id):
        if peer.__module__.startswith("clio.marketplace"):  # its plugin brings it
            brought += [str(getattr(ref, "ref", ref)) for ref in plugins_of(peer).values()]
            continue
        part = {
            "kind": "peer",
            "name": _id(peer),
            "title": peer.title,
            "description": peer.description or (peer.__doc__ or "").strip(),
            "protocol": str(peer.protocol),
            **class_at(owner, peer),
        }
        if issubclass(peer, A2aExternalAgent):
            part["address"] = peer.card.strip()
            if peer.auth is not None:
                plugin = str(owner.id)  # type: ignore[attr-defined]
                part["secrets"] = [peer.auth.variable or token_variable(plugin, _id(peer))]
        elif issubclass(peer, AcpExternalAgent):
            part["command"] = [peer.command, *peer.args] if peer.command else []
            launcher = peer.launcher
            part["launcher"] = f"{launcher['module']}:{launcher['attr']}" if launcher else ""
        parts.append(part)
    return {"parts": parts, "requires": brought}


def describe(owner: type) -> str:
    """For the banner: nothing for an agent, whose peers are those of its plugins too."""

    return counted(merged(owner, "peers", _id), "peer") if owner_of(owner) is Owner.plugin else ""


def record(owner: type) -> dict[str, Any]:
    """Nothing more: a plugin's peer is in the record by its plugin, the script's own as a file.

    Raises:
        AgentDefinitionError: A subclass kept a peer and dropped what delegates to it.
    """

    from clio.peer import peers_of  # noqa: PLC0415 - as in check

    if any(peers_of(owner)) and (problem := _cannot_delegate(cast("type[Agent]", owner))):
        raise refuse(owner, problem)
    return {}


def _cannot_delegate(owner: type[Agent]) -> str:
    present = {row.ref.id for row in owner.spec().plugins}
    lacks = [plugin for plugin in _DELEGATES_WITH if plugin not in present]
    if not lacks:
        return ""
    return (
        f"{owner.__name__} has peers and cannot delegate to them: its plugins do not have "
        f"{' or '.join(repr(plugin) for plugin in lacks)}. Write plugins = {lacks} with what "
        "the class lists, or build it on clio.marketplace.default.StandardAgent"
    )
