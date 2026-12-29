"""Where each listed peer comes from, and what of it a person may change."""

from __future__ import annotations

from typing import Any

from clio.external import PeerProtocol
from clio_agent.gact.external_agents import script_peers
from clio_agent.gact.external_agents.types import ExternalAgentDeclaration
from clio_agent.plugins import person_peers, script_content

#: ``source`` of a listed peer.
PLUGIN, PERSON, SCRIPT = "plugin", "person", "script"


def source_fields(decl: ExternalAgentDeclaration) -> dict[str, Any]:
    """What the list says of an installed peer, or one a person added, beside its declaration."""

    own = decl.marketplace == person_peers.PEER_MARKETPLACE
    if own:
        editable = person_peers.FIELDS[decl.protocol]
    else:
        editable = person_peers.PLUGIN_FIELDS if decl.protocol == PeerProtocol.a2a else ()
    said = person_peers.shown(decl.id)
    return {
        "source": PERSON if own else PLUGIN,
        "agent": None,
        "editable": list(editable),
        "removable": own,
        "token_set": bool(said["token_set"]),
        **_how(decl, card=said["card"], command=own),
    }


def _how(decl: ExternalAgentDeclaration, *, card: str, command: bool) -> dict[str, Any]:
    if decl.protocol == PeerProtocol.a2a:
        return {"card": card or None, "required_skills": list(decl.skills)}
    return {"command": decl.command, "args": list(decl.args)} if command else {}


def script_defined(app: Any) -> list[tuple[str, dict[str, Any]]]:
    """Every peer the scripts of this server's agents define, with the id of the agent that
    brings it. One that is an agent itself, run directly, comes before the ones listed by
    other agents."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415 - cycle

    root = plugin_service(app).store.root
    found = [
        (path.stem, peer)
        for path in script_content.stored_files(root)
        if (record := script_content.current(root, path.stem)) is not None
        for peer in record.peers
    ]
    return sorted(found, key=lambda row: (row[0] != row[1]["id"], row[0], row[1]["id"]))


def script_rows(app: Any) -> list[dict[str, Any]]:
    """The peers that the scripts this server has agents of define, by agent and id.

    An address is not asked: a script may be long gone, and its token is not here.
    """

    rows: list[dict[str, Any]] = []
    for agent_id, peer in script_defined(app):
        decl = script_peers.declaration(agent_id, peer)
        agent = script_content.script_ref(agent_id)
        rows.append(
            {
                **row(decl, script_peers.static_availability(peer)),
                "plugin_ref": agent,
                "source": SCRIPT,
                "agent": agent,
                "editable": [],
                "removable": False,
                "token_set": False,
                **_how(decl, card=decl.url, command=True),
            }
        )
    return rows


def row(decl: ExternalAgentDeclaration, avail: Any) -> dict[str, Any]:
    """What the list says of any peer."""

    return {
        "id": decl.id,
        "plugin_id": decl.plugin_id,
        "plugin_ref": f"{decl.plugin_id}@{decl.marketplace}"
        if decl.marketplace
        else decl.plugin_id,
        "marketplace": decl.marketplace,
        "protocol": decl.protocol,
        "title": decl.title,
        "description": decl.description,
        "platforms": list(decl.platforms),
        "profile": decl.profile,
        "endpoint": decl.url or None,
        "workspace_mode": decl.workspace_mode,
        "surfaces": list(decl.surfaces),
        "model_proxy": decl.model_proxy,
        "mcp_bridge": decl.mcp_bridge,
        "subagent": dict(decl.subagent) if decl.subagent else None,
        "available": avail.available,
        "route": avail.route,
        "unavailable": avail.to_unavailable_dict(),
        "availability": avail.to_dict(),
    }


__all__ = ["PERSON", "PLUGIN", "SCRIPT", "row", "script_defined", "script_rows", "source_fields"]
