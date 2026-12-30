"""The variables a program that is a peer names (``AcpExternalAgent.env``), with their values.

A peer inherits nothing of CLIO's environment. What it names comes from whoever may give it: a
plugin's from the person, as a secret of that plugin; a script's from the script's run; a
person's own from the environment of CLIO, because the person wrote that configuration.
"""

from __future__ import annotations

import os

from clio_agent import run_secrets
from clio_agent.gact.external_agents.types import ExternalAgentDeclaration, ExternalAgentError
from clio_agent.plugins.person_peers import PEER_MARKETPLACE
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.tools.start_failure import NEEDS_SECRET_CODE


def variables(declaration: ExternalAgentDeclaration) -> dict[str, str]:
    """The value of each name in ``declaration.env``.

    Raises:
        ExternalAgentError: ``needs_secret``: nobody gave one of them.
    """

    given = {name: _value(declaration, name) for name in declaration.env}
    if lacking := [name for name, value in given.items() if not value]:
        raise ExternalAgentError(
            f"{declaration.title} needs {' and '.join(lacking)}. {_how(declaration)}",
            reason=NEEDS_SECRET_CODE,
            agent_id=declaration.id,
            names=lacking,
        )
    return given


def _value(declaration: ExternalAgentDeclaration, name: str) -> str:
    if declaration.marketplace == PEER_MARKETPLACE:
        return os.environ.get(name, "")
    if declaration.marketplace == SCRIPT_MARKETPLACE:
        return run_secrets.script_value(declaration.run, name)
    from clio_agent.plugins.plugin_secrets import plugin_secret  # noqa: PLC0415 - the vault

    return plugin_secret(declaration.marketplace, declaration.plugin_id, name)


def _how(declaration: ExternalAgentDeclaration) -> str:
    if declaration.marketplace == PEER_MARKETPLACE:
        return "Set it in the environment CLIO starts with, or take it out of the peer's env"
    if declaration.marketplace == SCRIPT_MARKETPLACE:
        return "Set it in the environment of the script that defines the peer"
    return "The person gives it where CLIO shows the plugin"


__all__ = ["variables"]
