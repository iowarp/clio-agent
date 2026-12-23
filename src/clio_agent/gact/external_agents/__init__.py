"""External-agent integration layer (ACP, A2A, and shared settings)."""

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
