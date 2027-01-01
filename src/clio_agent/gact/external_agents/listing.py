"""Where each listed peer comes from, and what of it a person may change."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio.external import PeerProtocol
from clio_agent.gact.external_agents import script_peers
from clio_agent.gact.external_agents.types import ExternalAgentDeclaration
from clio_agent.plugins import person_peers, script_content

#: ``source`` of a listed peer.
PLUGIN, PERSON, SCRIPT = "plugin", "person", "script"


#: What two readings of an agent's card are compared by.
_COMPARED = ("name", "description", "version", "skills")


def source_fields(
    decl: ExternalAgentDeclaration, live: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """What the list says of an installed peer, or one a person added, beside its declaration.

    Args:
        decl: The peer.
        live: What its agent's card says now, for an A2A peer that answers.
    """

    own = decl.marketplace == person_peers.PEER_MARKETPLACE
    if own:
        editable = person_peers.FIELDS[decl.protocol]
    else:
        editable = person_peers.PLUGIN_FIELDS if decl.protocol == PeerProtocol.a2a else ()
    said = person_peers.shown(decl.setting)
    return {
        "source": PERSON if own else PLUGIN,
        "agent": None,
        "editable": list(editable),
        "removable": own,
        "token_set": bool(said["token_set"]),
        **_how(decl, card=said["card"] or decl.url, command=own),
        **(_card_fields(said, live, own=own) if decl.protocol == PeerProtocol.a2a else {}),
    }


def _card_fields(
    said: Mapping[str, Any], live: Mapping[str, Any] | None, *, own: bool
) -> dict[str, Any]:
    """What a person's A2A peer keeps of its card, and whether the card is another by now. A
    plugin's peer keeps nothing, so its row has the card as it is now."""

    kept = said["agent_card"]
    return {
        "agent_card": kept if own else live,
        "title_source": said["title_source"] if own else None,
        "description_source": said["description_source"] if own else None,
        "card_changed": bool(
            own and kept and live and any(kept.get(key) != live.get(key) for key in _COMPARED)
        ),
    }


def _how(decl: ExternalAgentDeclaration, *, card: str, command: bool) -> dict[str, Any]:
    if decl.protocol == PeerProtocol.a2a:
        return {"card": card or None, "required_skills": list(decl.skills)}
    program = {"command": decl.command, "args": list(decl.args), "env": list(decl.env)}
    return program if command else {}


def script_defined(app: Any) -> list[tuple[str, str, dict[str, Any]]]:
    """Every peer the scripts of this server's agents define, with the ids of the agent and of
    the plugin that bring it. One that is an agent itself, run directly, comes before the ones
    listed by other agents."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415 - cycle

    root = plugin_service(app).store.root
    found = [
        (agent_id, record.id, peer)
        for agent_id, record in script_content.every(root)
        for peer in record.peers
    ]
    return sorted(found, key=lambda row: (row[0] != row[2]["id"], row[0], row[2]["id"]))


def script_rows(app: Any) -> list[dict[str, Any]]:
    """The peers that the scripts this server has agents of define, by agent and id.

    An address is not asked: a script may be long gone, and its token is not here.
    """

    rows: list[dict[str, Any]] = []
    for agent_id, plugin_id, peer in script_defined(app):
        decl = script_peers.declaration(plugin_id, peer)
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
                **(
                    {
                        "agent_card": None,
                        "title_source": None,
                        "description_source": None,
                        "card_changed": False,
                    }
                    if decl.protocol == PeerProtocol.a2a
                    else {}
                ),
            }
        )
    return rows


def row(decl: ExternalAgentDeclaration, avail: Any) -> dict[str, Any]:
    """What the list says of any peer."""

    return {
        "id": decl.id,
        "key": decl.key,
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
