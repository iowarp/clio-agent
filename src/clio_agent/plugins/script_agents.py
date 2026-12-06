"""Agents defined in a script: the frozen spec of an ``Agent`` class a client sent.

A script defines its agent where it runs it::

    class Triage(Agent):
        id = "triage"
        role = "reproduce a reported bug, find the root cause, and fix it"
        plugins = Agent.plugins + ["workspace", "shell"]

and the client sends ``Triage.spec()``: data, never code. :meth:`Agent.spec` imports
nothing, so the spec names its plugins by id; they resolve against the plugins this
server has installed, exactly as a marketplace agent's do. A flow is named by id.

Stored as ``<store>/script-agents/<id>.json`` (the spec with its checksum) and
addressed as ``script/<id>``. Sending the same id again replaces it: the script is the
source of truth, and a session pins the resolution it started with.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.sdk.agent import AgentDefinitionError, AgentSpec
from clio_agent.sdk.versions import valid_plugin_id

if TYPE_CHECKING:
    from clio_agent.plugins.service import AgentEntry, PluginService

#: The marketplace name script agents are listed and addressed under.
SCRIPT_MARKETPLACE = "script"
_DIRECTORY = "script-agents"


def _directory(store_root: Path) -> Path:
    return store_root / _DIRECTORY


def read_script_agents(store_root: Path) -> dict[str, AgentSpec]:
    """Every stored script agent, keyed ``script/<id>``; an unreadable file is skipped."""

    base = _directory(store_root)
    out: dict[str, AgentSpec] = {}
    for path in sorted(base.glob("*.json")) if base.is_dir() else []:
        try:
            spec = AgentSpec.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        out[f"{SCRIPT_MARKETPLACE}/{spec.id}"] = spec
    return out


def parse_script_agent(body: dict[str, Any]) -> AgentSpec:
    """The spec a client sent, checked: a valid id, a matching checksum, plugin refs."""

    if not isinstance(body, dict):
        raise AgentDefinitionError("send the agent's spec: Agent.spec().to_dict()")
    agent_id = str(body.get("id") or "")
    if not valid_plugin_id(agent_id):
        raise AgentDefinitionError(
            f"agent id {agent_id!r} must be lowercase letters, numbers, dots or hyphens"
        )
    if not body.get("checksum"):
        raise AgentDefinitionError("the spec has no checksum: send Agent.spec().to_dict()")
    try:
        return AgentSpec.from_dict(body)
    except (KeyError, TypeError, ValueError) as exc:
        raise AgentDefinitionError(f"agent spec {agent_id!r} is not valid: {exc}") from exc


def save_script_agent(service: PluginService, body: dict[str, Any]) -> AgentEntry:
    """Store a script's agent once it resolves; a spec that does not resolve is not kept.

    Raises:
        AgentDefinitionError: The spec is malformed.
        ResolutionError: Its plugins or flow do not resolve on this server (the previous
            definition under the same id, if any, stays).
    """

    spec = parse_script_agent(body)
    service.ready()
    with service.store.lock:
        target = _directory(service.store.root) / f"{spec.id}.json"
        previous = target.read_text(encoding="utf-8") if target.is_file() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(spec.to_dict(), indent=2), encoding="utf-8")
        ref = f"{SCRIPT_MARKETPLACE}/{spec.id}"
        try:
            service.resolve(ref, pin=False)
        except BaseException:
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                target.write_text(previous, encoding="utf-8")
            raise
        return service.lookup(ref)


def delete_script_agent(store: Any, agent_id: str) -> bool:
    """Remove ``script/<agent_id>``; ``False`` when there is none."""

    if not valid_plugin_id(agent_id):
        return False
    with store.lock:
        target = _directory(store.root) / f"{agent_id}.json"
        if not target.is_file():
            return False
        target.unlink()
        return True


__all__ = [
    "delete_script_agent",
    "SCRIPT_MARKETPLACE",
    "parse_script_agent",
    "read_script_agents",
    "save_script_agent",
]
