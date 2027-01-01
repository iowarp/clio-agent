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

Importing ``clio`` loads nothing but this file: a name's module is imported when the name is
first used (:data:`_HOMES`). What a plugin's file is written with (:class:`Plugin`,
:func:`tool`, :func:`hook`, :class:`Skill`, the names of :mod:`clio.marketplace.default`, ...)
imports only the standard library and pydantic, because a plugin's code runs in a process
that has nothing else. What runs an agent needs ``clio_agent``.

Example:
    >>> from clio import ClaudeCode
    >>> from clio.marketplace.default import StandardAgent
    >>> class Triage(StandardAgent):
    ...     "A bug triager that reproduces a report and fixes it."
    ...     model = ClaudeCode("claude-sonnet-5-5")
    >>> print(Triage.run("parse_duration('1h30m') returns 1800").text)
"""

# ruff: noqa: F401 - the imports below are the module's names; __all__ is made from the table
import importlib
import importlib.util
from typing import TYPE_CHECKING

from clio import _skill_imports
from clio._provider_names import PROVIDER_NAMES

if TYPE_CHECKING:
    # What an editor and a type checker see: the names of ``_HOMES``.
    from clio import data as data
    from clio.agent import Agent, AgentSpec
    from clio.commands import command
    from clio.data import DataSource, DataSourceUnavailable
    from clio.errors import AgentDefinitionError, ClioSDKError, PluginDefinitionError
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
    from clio.flow import Flow
    from clio.hooks import (
        HOOK_EVENTS,
        HookEvent,
        ModelView,
        On,
        Power,
        Purpose,
        Shows,
        Unattended,
        hook,
    )
    from clio.host import Capability, PluginHost
    from clio.marketplace.sources import Marketplace, MarketplaceNotInstalled
    from clio.mcp_server import McpServer, PluginData, PluginRoot, Transport
    from clio.mentions import Mention
    from clio.model import Prefers, Requires
    from clio.names import (
        Access,
        Action,
        ChangeKind,
        InputKind,
        Status,
        TaskKind,
        TaskOrder,
        TaskStatus,
    )
    from clio.plugin import Pack, Plugin
    from clio.policy import All, Main, Sampling, ToolPolicy
    from clio.reminder import Reminder
    from clio.role import Role, RoleKind
    from clio.running import AgentSession, SessionAttended
    from clio.runtime import Platform, Runtime
    from clio.sandbox import Host, Network, Sandbox
    from clio.script_secrets import SecretNotDelivered
    from clio.secret import Secret, SecretUnavailable
    from clio.setting import Setting
    from clio.settings import Approval, Effort, Mode, SettingValue, UnattendedTrust
    from clio.setup_check import (
        Missing,
        MissingKind,
        MissingSetting,
        Question,
        SetupRequired,
        check,
        setup,
    )
    from clio.sign_in import Connection, SignIn
    from clio.skill import Skill
    from clio.subagent import Derive, Effects, PromptFile, Subagent
    from clio.tools import Callers, host_call, native_tool, tool
    from clio.url import Url
    from clio.versions import PluginRef
    from clio.views import Tab, ViewBytes, Viewer, view_data
    from clio.workflow import Step, Workflow, WorkflowError
    from clio.workspaces import Scratch
    from clio_agent.client import *  # noqa: F403 - the run surface and provider classes

#: Every public name, by the module it is imported from when it is first used. To export one
#: more, add it here and to the imports above.
_HOMES: dict[str, str] = {
    "clio.agent": "Agent AgentSpec",
    "clio.commands": "command",
    "clio.data": "DataSource DataSourceUnavailable",
    "clio.errors": "AgentDefinitionError ClioSDKError PluginDefinitionError",
    "clio.external": (
        "A2aExternalAgent AcpExternalAgent CodeCommand CodeCommit CodeFile CodeReport CodeTask "
        "CommandStatus ExternalAgent PeerProtocol PeerWorkspace"
    ),
    "clio.flow": "Flow",
    "clio.hooks": "HOOK_EVENTS HookEvent ModelView On Power Purpose Shows Unattended hook",
    "clio.host": "Capability PluginHost",
    "clio.marketplace.sources": "Marketplace MarketplaceNotInstalled",
    "clio.mcp_server": "McpServer PluginData PluginRoot Transport",
    "clio.mentions": "Mention",
    "clio.model": "Prefers Requires",
    "clio.names": "Access Action ChangeKind InputKind Status TaskKind TaskOrder TaskStatus",
    "clio.plugin": "Pack Plugin",
    "clio.policy": "All Main Sampling ToolPolicy",
    "clio.reminder": "Reminder",
    "clio.role": "Role RoleKind",
    "clio.running": "AgentSession SessionAttended",
    "clio.runtime": "Platform Runtime",
    "clio.sandbox": "Host Network Sandbox",
    "clio.script_secrets": "SecretNotDelivered",
    "clio.secret": "Secret SecretUnavailable",
    "clio.setting": "Setting",
    "clio.settings": "Approval Effort Mode SettingValue UnattendedTrust",
    "clio.setup_check": "Missing MissingKind MissingSetting Question SetupRequired check setup",
    "clio.sign_in": "Connection SignIn",
    "clio.skill": "Skill",
    "clio.subagent": "Derive Effects PromptFile Subagent",
    "clio.tools": "Callers host_call native_tool tool",
    "clio.url": "Url",
    "clio.versions": "PluginRef",
    "clio.views": "Tab ViewBytes Viewer view_data",
    "clio.workflow": "Step Workflow WorkflowError",
    "clio.workspaces": "Scratch",
    "clio_agent.client": (
        "AgentInfo AgentNotAvailable Allow Artifact ArtifactReview AskedInput AskedPermission "
        "AskedQuestion AsyncClioClient AsyncRunHandle AsyncRunSession AsyncRunStream Attended "
        "Capabilities Change ClioAPIError ClioClient ClioConnectionError ClioOptions "
        "ConflictError Context Deny DocumentAnchor DocumentManifest DocumentWorkingCopy "
        "DocumentsAPI ErrorInfo EventStream FileDiffApplied FileDiffReverted Health Integration "
        "InternalServerError InvalidRequestError LMProvider LMProviderFailed LMProviderPreset "
        "LandOutcome LandStrategy Landing McpServerError McpServerReconnected Message "
        "MessageCanvas MessageCompleted MessageCreated MessageDeleted MessagePartAdded "
        "MessagePartCompleted MessagePartDelta MessagePartUpdated MessagesAPI Metrics MetricsCost "
        "MetricsLatencyStat MetricsMessages MetricsSessions MetricsTokens MissingModel "
        "ModelCannotSeeImages ModelNotReachable ModelUse NotFoundError NothingRunning "
        "OutputUnavailable Part PeerAuth PeerCard PeerInterface PeerProblem PeerSkill PeerSource "
        "PeerTextSource PermissionDeniedError PermissionList PermissionRequest "
        "PermissionRequested PermissionResolved PermissionsAPI PolicyNotLoaded PostMessageAck Provider "
        "ProviderNotAllowed ProviderNotConfigured ProviderParseError ResourcesAPI "
        "ResultUnavailable RetryRefused RunFailed RunHandle RunInFlight RunResult RunSession "
        "RunStream RunTask ServerClaimFailed ServerConnected ServerHeartbeat ServerSetupError "
        "ServerStartFailed ServerUnavailable ServiceUnavailableError Session SessionCleared "
        "SessionSnapshot SessionStatusChanged SessionUpdated SessionsAPI SettingRefused "
        "SshUnavailable SteeringRefused StoredPeerCard StreamEvent TaskSettled TaskStarted "
        "TaskUpdated Telemetry Tokens Tool ToolCallCompleted ToolCallProgress ToolCallStarted "
        "ToolInputDelta TraceEvent TurnRetryRequested UnsupportedError UploadFailed Usage UserQuestion "
        "UserQuestionAnswered UserQuestionCancelled UserQuestionCreated UserQuestionExpired "
        "UserQuestionOption UserQuestionUpdated VersionMismatch Workspace WorkspacesAPI connect "
        "use"
    ),
    "clio_agent.client.providers": " ".join(PROVIDER_NAMES),
}
_HOME_OF = {name: module for module, names in _HOMES.items() for name in names.split()}

__all__ = ["data", *_HOME_OF]

# ``import triage_skill``: a folder with a SKILL.md imports as a skill from here on.
_skill_imports.install()


def _load(name: str) -> object:
    """The public name ``name``, or the module ``clio.<name>``, imported now and kept."""

    home = _HOME_OF.get(name)
    if home is not None:
        value: object = getattr(importlib.import_module(home), name)
        globals()[name] = value
        return value
    if not name.startswith("_") and importlib.util.find_spec(f"{__name__}.{name}") is not None:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


if not TYPE_CHECKING:  # or a type checker would accept any name of this module
    __getattr__ = _load
