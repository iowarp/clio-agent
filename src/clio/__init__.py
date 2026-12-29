"""``clio``: define CLIO agents and run them from Python, in one namespace.

Installed by ``pip install clio-agent`` (the PyPI name ``clio`` is an unrelated
package). Everything a script or a plugin author uses is here:

- **Running**: ``Triage.run(...)`` on an :class:`Agent` class or instance, which returns
  a :class:`RunResult` (:mod:`clio.running`), its settings (:mod:`clio.settings`), and
  where CLIO runs (:mod:`clio.deploy`, :func:`use`, :func:`connect`).
- **The client**: :class:`ClioClient`, the typed API of a server and its errors
  (:mod:`clio_agent.client`).
- **Models**: one class per provider in CLIO's catalog (:class:`ClaudeCode`,
  :class:`Anthropic`, :class:`OpenAI`, ...), all :class:`Provider`.
- **Authoring**: :class:`Agent`, :class:`Plugin`, :func:`tool`, :func:`hook`,
  :class:`Flow`, ... (``clio.agent``, ``clio.plugin``, ...). Plugins hold all content;
  agents hold only their flow, identity, plugin selection and model requirements
  (``docs/design/sdk/agent-sdk.md``). ``clio.Agent`` is the class an agent subclasses;
  a row of ``ClioClient.agents()`` is :class:`AgentInfo`. ``clio_agent.sdk`` is this
  SDK's earlier name, kept for marketplaces written against it.

Importing ``clio`` loads no server code and no model engine (``Flow`` loads its
engine on first use).

Example:
    >>> from clio import ClaudeCode
    >>> from clio.marketplace.default import StandardAgent
    >>> class Triage(StandardAgent):
    ...     "A bug triager that reproduces a report and fixes it."
    ...     model = ClaudeCode("claude-sonnet-5-5")
    >>> print(Triage.run("parse_duration('1h30m') returns 1800").text)
"""

from typing import TYPE_CHECKING

from clio import data
from clio.agent import Agent, AgentDefinitionError, AgentSpec
from clio.data import DataSource, DataSourceUnavailable
from clio.external import (
    A2aExternalAgent,
    AcpExternalAgent,
    CodeCommand,
    CodeCommit,
    CodeFile,
    CodeReport,
    CodeTask,
    CommandStatus,
    ExternalAgent,
    PeerProtocol,
    PeerWorkspace,
)
from clio.hooks import HOOK_EVENTS, HookEvent, On, hook
from clio.marketplace import Marketplace, MarketplaceNotInstalled
from clio.mcp_server import McpServer, PluginData, PluginRoot, Transport
from clio.model import Prefers, Requires
from clio.plugin import Pack, Plugin
from clio.policy import All, Main, Sampling, ToolPolicy
from clio.sandbox import Host, Network, Sandbox
from clio.script_plugin import SecretNotDelivered
from clio.settings import Approval, Effort, Mode, SettingValue
from clio.setup_check import (
    Missing,
    MissingKind,
    MissingSetting,
    Question,
    SetupRequired,
    check,
    setup,
)
from clio.skill import Skill
from clio.subagent import Derive, Effects, PromptFile, Subagent
from clio.tools import Callers, host_call, native_tool, tool
from clio.url import Url
from clio.versions import PluginRef
from clio.workflow import Step, Workflow, WorkflowError
from clio.workspaces import Scratch
from clio_agent.client import *  # noqa: F403 - the run surface and provider classes
from clio_agent.client import __all__ as _client_names

if TYPE_CHECKING:
    from clio.flow import Flow as Flow
    from clio.running import AgentSession as AgentSession
    from clio.running import SessionAttended as SessionAttended

__all__ = [
    "A2aExternalAgent",
    "AcpExternalAgent",
    "Approval",
    "Callers",
    "CodeCommand",
    "CodeCommit",
    "CodeFile",
    "CodeReport",
    "CodeTask",
    "CommandStatus",
    "Derive",
    "Effects",
    "ExternalAgent",
    "On",
    "PeerProtocol",
    "PeerWorkspace",
    "Transport",
    "HOOK_EVENTS",
    "Agent",
    "AgentDefinitionError",
    "AgentSession",
    "All",
    "DataSource",
    "DataSourceUnavailable",
    "Host",
    "Main",
    "Marketplace",
    "Missing",
    "MissingKind",
    "MissingSetting",
    "MarketplaceNotInstalled",
    "McpServer",
    "PluginData",
    "PluginRoot",
    "Network",
    "Question",
    "Sandbox",
    "SecretNotDelivered",
    "SetupRequired",
    "Url",
    "check",
    "data",
    "setup",
    "Skill",
    "Sampling",
    "SessionAttended",
    "ToolPolicy",
    "AgentSpec",
    "Effort",
    "Flow",
    "HookEvent",
    "Mode",
    "Pack",
    "Plugin",
    "PluginRef",
    "Prefers",
    "PromptFile",
    "Requires",
    "Scratch",
    "SettingValue",
    "Step",
    "Subagent",
    "Workflow",
    "WorkflowError",
    "hook",
    "host_call",
    "native_tool",
    "tool",
]
__all__ += _client_names


def __getattr__(name: str) -> object:
    # ``Flow`` is a dspy.Module: loaded on first use so ``import clio`` stays light.
    if name == "Flow":
        from clio.flow import Flow  # noqa: PLC0415

        return Flow
    if name in {"AgentSession", "SessionAttended"}:  # loaded with the first run
        from clio import running  # noqa: PLC0415

        return getattr(running, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
