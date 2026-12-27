"""External-agent integration layer (ACP, A2A, and shared settings)."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

# Route mounting and task startup can each hold a different child module lock
# while waiting for this package. Never import a child during package initialization.
if TYPE_CHECKING:
    from clio_agent.gact.external_agents.a2a import A2aExternalAgent
    from clio_agent.gact.external_agents.acp import AcpExternalAgent
    from clio_agent.gact.external_agents.manager import (
        EXTERNAL_AGENT_METADATA_KEY,
        ExternalAgentManager,
        register_external_agent_protocol,
    )
    from clio_agent.gact.external_agents.types import (
        A2A_SETTINGS_EXTENSION_URI,
        ExternalAgent,
        ExternalAgentAvailability,
        ExternalAgentDeclaration,
        ExternalAgentError,
        ExternalAgentLauncher,
        ExternalAgentLaunchPlan,
        ExternalAgentProtocol,
        ExternalAgentSetting,
        ExternalAgentSettingGroup,
        ExternalAgentSettingOption,
        ExternalAgentSettingsState,
        ExternalAgentTurnOutcome,
        ExternalAgentTurnStatus,
    )

__all__ = [
    "A2A_SETTINGS_EXTENSION_URI",
    "EXTERNAL_AGENT_METADATA_KEY",
    "A2aExternalAgent",
    "AcpExternalAgent",
    "ExternalAgent",
    "ExternalAgentAvailability",
    "ExternalAgentDeclaration",
    "ExternalAgentError",
    "ExternalAgentLaunchPlan",
    "ExternalAgentLauncher",
    "ExternalAgentManager",
    "ExternalAgentProtocol",
    "ExternalAgentSetting",
    "ExternalAgentSettingGroup",
    "ExternalAgentSettingOption",
    "ExternalAgentSettingsState",
    "ExternalAgentTurnOutcome",
    "ExternalAgentTurnStatus",
    "register_external_agent_protocol",
]

_IMPLEMENTATIONS = {
    "A2aExternalAgent": "a2a",
    "AcpExternalAgent": "acp",
    "EXTERNAL_AGENT_METADATA_KEY": "manager",
    "ExternalAgentManager": "manager",
    "register_external_agent_protocol": "manager",
}


def __getattr__(name: str) -> Any:
    """Resolve the public adapters, manager and shared types on first use."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = _IMPLEMENTATIONS.get(name, "types")
    value = getattr(import_module(f"{__name__}.{module}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
