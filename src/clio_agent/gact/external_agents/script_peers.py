"""The peers a script brings with its agent, as a session has them.

A script's own peer (:func:`clio.external.defined_by_script`) travels in the script's plugin
and stands whole in the session's resolution, so nothing on the server has to be installed
or configured for it. It is the script's alone: each session bound to one has an adapter of
its own (:attr:`~.types.ExternalAgentDeclaration.key`), with the address or program of its
declaration and, for an A2A peer, the token the script gave that run.

The token is read from the session's inputs (:mod:`clio_agent.run_secrets`), which hold it in
memory. A workflow's step has no inputs, so its token may be in the environment of a server
the script started, under the name both sides work out (:func:`clio.external.token_variable`);
a definition cannot name any other variable.

``external_agents.allow_script_defined`` turns all of it off
(:mod:`clio_agent.policy.script_peers`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from clio.external import token_variable
from clio_agent import run_secrets
from clio_agent.gact.external_agents import address
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
)
from clio_agent.plugins import person_peers
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.policy import script_peers as policy
from clio_agent.runtime import trace

logger = logging.getLogger(__name__)

#: What a session's binding says of a script's own peer.
ORIGIN = "script"
#: What it says of the peer of a project's plugin.
PROJECT_ORIGIN = "project"
#: Typed: the peer takes a token, and it is known only while a run of its script has it.
TOKEN_WITH_RUN = "token_given_with_run"
#: Typed: a peer whose class says nothing, and whose card could not be read either.
UNDESCRIBED = "peer_card_unread"
#: How many card texts are kept, over all runs; an older one is read again when needed.
_KEPT_TEXTS = 256


def is_script_binding(binding: Mapping[str, Any] | None) -> bool:
    """Whether a session is bound to a peer its script defined."""

    return (binding or {}).get("origin") == ORIGIN


def binding_key(session_id: str, binding: Mapping[str, Any]) -> str:
    """What the manager knows the peer of a session by
    (:attr:`~.types.ExternalAgentDeclaration.key`)."""

    peer_id = str(binding.get("id") or "").strip()
    if is_script_binding(binding):
        return f"{peer_id}@{session_id}"
    if binding.get("origin") == PROJECT_ORIGIN:
        return f"{peer_id}@{binding['marketplace']}"
    return peer_id


def find(resolution: Any, peer_id: str) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    """The plugin row and the declaration of ``peer_id`` among the script's own peers."""

    return next(
        (
            (plugin, peer)
            for plugin in resolution.plugins
            if plugin.get("marketplace") == SCRIPT_MARKETPLACE
            for peer in plugin.get("peers", ())
            if peer["id"] == peer_id
        ),
        None,
    )


def require_allowed(at: str) -> None:
    """Refuse a script's peer where the operator does not allow them.

    Raises:
        ExternalAgentError: ``script_peers_not_allowed``.
    """

    if refused := policy.refusal(at=at):
        raise ExternalAgentError(str(refused), reason=refused.code, **refused.details())


def declaration(
    plugin_id: str, peer: Mapping[str, Any], *, session_id: str = "", run: str = ""
) -> ExternalAgentDeclaration:
    """``peer`` as the manager uses it, for the one session ``session_id``."""

    at = address.Address()
    if peer["protocol"] == "a2a":
        at = address.Address(peer["card"])
        if peer["auth"]:
            at = address.with_token(
                peer["card"],
                run_secrets.script_value(run, token_variable(plugin_id, peer["id"])),
                missing="Its token comes from the script that defines it, and this server does "
                "not have it now. Continue this conversation from the script",
            )
    alias = dict(peer["subagent"])
    return ExternalAgentDeclaration(
        id=peer["id"],
        plugin_id=plugin_id,
        marketplace=SCRIPT_MARKETPLACE,
        protocol=peer["protocol"],
        title=peer["title"] or peer["id"],
        description=peer["description"],
        command=peer.get("command", ""),
        args=tuple(peer.get("args", ())),
        env=tuple(peer.get("env", ())),
        url=at.url,
        headers=dict(at.headers),
        binding_error=at.problem,
        skills=tuple(peer.get("skills", ())),
        profile=peer["profile"],
        model_proxy=peer["model_proxy"],
        mcp_bridge=peer["mcp_bridge"],
        workspace_mode=peer["workspace_mode"],
        surfaces=tuple(peer["surfaces"]),
        client_capabilities=dict(peer["client_capabilities"]),
        subagent=alias,
        subagent_id=alias["id"],
        subagent_description=alias["description"],
        trusted=True,
        session_id=session_id,
        run=run,
    )


def _run(app: Any, session_id: str) -> str:
    """The token of what the script gave ``session_id``'s run; empty for nothing."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415 - import cycle

    root = run_root(app, session_id)
    held = run_secrets.held(str(root.id)) if root is not None else None
    return held.token if held is not None else ""


def _run_key(app: Any, session_id: str, plugin_id: str, peer_id: str) -> str:
    """What the card text of a script's peer is kept under, for the run of ``session_id``."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415 - import cycle

    root = run_root(app, session_id)
    return "/".join((str(root.id) if root is not None else session_id, plugin_id, peer_id))


def texts_read(app: Any, session_id: str, resolution: Any) -> dict[str, str]:
    """By subagent name, the card text the run of ``session_id`` read of its script's peers.

    Nothing is read here: a card the run has not read yet has no text
    (:func:`described` reads it when an agent that may delegate to the peer first runs).
    """

    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    kept = per_app_dict("script_peer_cards", app=app)
    found = {
        peer["subagent"]["id"]: kept.get(_run_key(app, session_id, plugin["id"], peer["id"]))
        for plugin in resolution.plugins
        if plugin.get("marketplace") == SCRIPT_MARKETPLACE
        for peer in plugin.get("peers", ())
    }
    return {name: text for name, text in found.items() if text}


def described(app: Any, session_id: str, targets: Iterable[Mapping[str, Any]]) -> list[Any]:
    """``targets``, with the text of its card for each script's peer whose class says nothing.

    The card is read when an agent that may delegate to the peer first runs, and its text is
    kept for that run's sessions, so it does not change under them. After a restart of the
    server it is read again. It takes a thread that runs no event loop.

    Args:
        app: The server.
        session_id: The conversation the text is for.
        targets: The peers the agent may delegate to
            (:func:`clio_agent.plugins.resolve.peer_targets`).
    """

    from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415 - cycle
    from clio_agent.gact.external_agents.a2a_card import read_now  # noqa: PLC0415 - heavy
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    rows: list[Any] = []
    for target in targets:
        rows.append(target)
        if target.get("description") or app is None or not session_id or not policy.allowed():
            continue
        found = find(session_resolution(app, session_id), str(target["peer_id"]))
        if found is None or found[1]["protocol"] != "a2a":
            continue
        plugin, peer = found
        kept = per_app_dict("script_peer_cards", app=app)
        key = _run_key(app, session_id, plugin["id"], peer["id"])
        if key not in kept:
            run = _run(app, session_id)
            decl = declaration(plugin["id"], peer, session_id=session_id, run=run)
            try:
                if decl.binding_error:
                    raise ExternalAgentError(decl.binding_error, reason="a2a_auth_unavailable")
                kept[key] = person_peers.card_text(read_now(decl.url, decl.headers).snapshot())
            except ExternalAgentError as exc:
                trace.event("AGENT", "%s peer=%s reason=%s", UNDESCRIBED, peer["id"], exc.reason)
                logger.warning(
                    "%s session=%s peer=%s reason=%s: %s",
                    UNDESCRIBED,
                    session_id,
                    peer["id"],
                    exc.reason,
                    exc,
                )
                continue
            while len(kept) > _KEPT_TEXTS:
                kept.pop(next(iter(kept)))
        rows[-1] = {**target, "description": kept[key]}
    return rows


class ScriptPeers:
    """The declarations of the script-defined peers that sessions of this server use."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._declared: dict[str, ExternalAgentDeclaration] = {}

    def declared(self) -> dict[str, ExternalAgentDeclaration]:
        """Every one in use by its key; none once the operator stops allowing them."""

        return dict(self._declared) if self._declared and policy.allowed() else {}

    def read(self, session_id: str, binding: Mapping[str, Any], *, again: bool = False) -> str:
        """Know the session's peer, with the token it has now, and return its key.

        Args:
            session_id: The session.
            binding: Its binding.
            again: Read it anew: a continued run may have brought another token.

        Raises:
            ExternalAgentError: The operator refuses such peers, or the session no longer has
                this one.
        """

        key = binding_key(session_id, binding)
        if not is_script_binding(binding):
            return key
        require_allowed("session")
        if key in self._declared and not again:
            return key
        from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

        peer_id = str(binding["id"])
        found = find(session_resolution(self._app, session_id), peer_id)
        if found is None:
            raise ExternalAgentError(
                f"This conversation no longer has the peer {peer_id!r} its script defined",
                reason="external_agent_not_found",
                agent_id=peer_id,
            )
        plugin, peer = found
        run = _run(self._app, session_id)
        self._declared[key] = declaration(plugin["id"], peer, session_id=session_id, run=run)
        return key

    def forget(self, key: str) -> bool:
        """Drop a declaration; whether there was one."""

        return self._declared.pop(key, None) is not None


def static_availability(peer: Mapping[str, Any]) -> ExternalAgentAvailability:
    """Whether a run can use ``peer``, from what is known without its token or its network."""

    from clio_agent.gact.external_agents.acp_launch import (  # noqa: PLC0415 - import cycle
        check_command_availability,
        service_refusal,
    )

    if refused := policy.refusal():
        return ExternalAgentAvailability(
            available=False, reason=refused.code, message=str(refused), route="unavailable"
        )
    if peer["protocol"] == "acp":
        found = declaration("", peer)
        return service_refusal(found) or check_command_availability(found.command)
    details: dict[str, Any] = {"url": peer["card"], "checked": False}
    if peer["auth"]:
        return ExternalAgentAvailability(
            available=True,
            reason=TOKEN_WITH_RUN,
            message="Not checked: its script gives the token with each run",
            route="remote",
            details=details,
        )
    return ExternalAgentAvailability(available=True, route="remote", details=details)


def binding(app: Any, found: tuple[Mapping[str, Any], Mapping[str, Any]]) -> dict[str, Any]:
    """The binding of a session to the script's peer ``found``, before its folder is known.

    Raises:
        ExternalAgentError: The operator refuses such peers, or it cannot run here.
    """

    plugin, peer = found
    require_allowed("session")
    available = static_availability(peer)
    if not available.available:
        raise ExternalAgentError(available.message, reason=available.reason)
    return {
        "id": peer["id"],
        "origin": ORIGIN,
        "plugin_id": plugin["id"],
        "protocol": peer["protocol"],
        "title": peer["title"] or peer["id"],
        "workspace_mode": peer["workspace_mode"],
    }


__all__ = [
    "ORIGIN",
    "PROJECT_ORIGIN",
    "ScriptPeers",
    "TOKEN_WITH_RUN",
    "UNDESCRIBED",
    "binding",
    "binding_key",
    "declaration",
    "described",
    "find",
    "is_script_binding",
    "require_allowed",
    "static_availability",
    "texts_read",
]
