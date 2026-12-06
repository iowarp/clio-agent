"""clio_agent.client — run CLIO agents and flows from Python (also exported as ``clio``).

Opening a :class:`ClioClient` attaches to the CLIO server on this machine (or at
``ClioOptions.url``) or starts one; ``run`` and ``run_flow`` put an agent or a flow to
work without asking anyone anything and return a :class:`RunResult`. The typed GACT
v1 API (sessions, messages, SSE streaming with ``Last-Event-ID`` resume, workspaces,
permissions) is on the same client. Importing this package never loads the server.

Example:
    >>> from clio import ClioClient, ClioOptions
    >>> with ClioClient(options=ClioOptions(workspace=".", agent="factorio")) as c:
    ...     result = c.run("Reduce the mass of the bracket in bracket.inp by 30%")
    ...     print(result.text)
"""

from clio_agent.client.aio import AsyncClioClient, AsyncRunSession
from clio_agent.client.client import (
    ClioClient,
    DocumentsAPI,
    MessagesAPI,
    PermissionsAPI,
    SessionsAPI,
    WorkspacesAPI,
)
from clio_agent.client.connection import (
    ProviderNotConfigured,
    ServerSetupError,
    ServerStartFailed,
    ServerUnavailable,
)
from clio_agent.client.errors import (
    ClioAPIError,
    ClioConnectionError,
    ClioSDKError,
    ConflictError,
    InternalServerError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    UnsupportedError,
)
from clio_agent.client.events import (
    EventStream,
    MessageCompleted,
    MessageCreated,
    MessageDeleted,
    MessagePartAdded,
    MessagePartCompleted,
    MessagePartDelta,
    PermissionRequested,
    PermissionResolved,
    ServerConnected,
    ServerHeartbeat,
    SessionSnapshot,
    SessionStatusChanged,
    SessionUpdated,
    StreamEvent,
    ToolCallCompleted,
    ToolCallStarted,
)
from clio_agent.client.options import ClioOptions
from clio_agent.client.provider import Provider, ProviderParseError
from clio_agent.client.providers import *  # noqa: F403 - generated from the provider catalog
from clio_agent.client.providers import __all__ as _provider_classes
from clio_agent.client.run import Artifact, RunResult, TaskSettled, TaskStarted
from clio_agent.client.run_api import AgentNotAvailable, RunSession
from clio_agent.client.types import (
    Agent,  # noqa: F401 - AgentInfo's name through 0.9.7.1, importable but not exported
    AgentInfo,
    ArtifactReview,
    Capabilities,
    DocumentAnchor,
    DocumentManifest,
    DocumentWorkingCopy,
    ErrorInfo,
    Health,
    Integration,
    LMProvider,
    LMProviderPreset,
    Message,
    Metrics,
    MetricsCost,
    MetricsLatencyStat,
    MetricsMessages,
    MetricsSessions,
    MetricsTokens,
    Part,
    PermissionList,
    PermissionRequest,
    PostMessageAck,
    Session,
    Tokens,
    Tool,
    UserQuestion,
    UserQuestionOption,
    Workspace,
)

# ``Agent`` (``AgentInfo``'s name through 0.9.7.1) still imports from here, but is not
# exported: in ``clio`` that name is the SDK's agent class.
__all__ = [
    "AgentInfo",
    "AgentNotAvailable",
    "Artifact",
    "AsyncClioClient",
    "AsyncRunSession",
    "ClioOptions",
    "Provider",
    "ProviderParseError",
    "ProviderNotConfigured",
    "RunResult",
    "RunSession",
    "ServerSetupError",
    "ServerStartFailed",
    "ServerUnavailable",
    "TaskSettled",
    "TaskStarted",
    "ArtifactReview",
    "Capabilities",
    "ClioAPIError",
    "ClioClient",
    "ClioConnectionError",
    "ClioSDKError",
    "ConflictError",
    "DocumentAnchor",
    "DocumentManifest",
    "DocumentWorkingCopy",
    "DocumentsAPI",
    "ErrorInfo",
    "EventStream",
    "Health",
    "Integration",
    "InternalServerError",
    "InvalidRequestError",
    "LMProvider",
    "LMProviderPreset",
    "Message",
    "MessageCompleted",
    "MessageCreated",
    "MessageDeleted",
    "MessagePartAdded",
    "MessagePartCompleted",
    "MessagePartDelta",
    "MessagesAPI",
    "Metrics",
    "MetricsCost",
    "MetricsLatencyStat",
    "MetricsMessages",
    "MetricsSessions",
    "MetricsTokens",
    "NotFoundError",
    "Part",
    "PermissionDeniedError",
    "PermissionList",
    "PermissionRequest",
    "PermissionRequested",
    "PermissionResolved",
    "PermissionsAPI",
    "PostMessageAck",
    "ServerConnected",
    "ServerHeartbeat",
    "ServiceUnavailableError",
    "Session",
    "SessionSnapshot",
    "SessionStatusChanged",
    "SessionUpdated",
    "SessionsAPI",
    "StreamEvent",
    "Tokens",
    "Tool",
    "ToolCallCompleted",
    "ToolCallStarted",
    "UnsupportedError",
    "UserQuestion",
    "UserQuestionOption",
    "Workspace",
    "WorkspacesAPI",
]
__all__ += _provider_classes
