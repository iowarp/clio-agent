"""Core abstraction for external agents (ACP, A2A, and future protocols).

CLIO core talks to external agents solely through :class:`ExternalAgent` and the
plain-data records in this module. Plugins declare external-agent connections in
``plugin.json`` under ``extensions["ai.iowarp.clio"]["external_agent"]``; core
never imports a concrete agent package such as ``clio_coder``.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

ExternalAgentProtocol = Literal["acp", "a2a"]
ExternalAgentTurnStatus = Literal["completed", "waiting", "failed", "cancelled"]
ExternalAgentSettingType = Literal["select", "boolean"]

#: A2A extension URI for agent-owned runtime settings.
A2A_SETTINGS_EXTENSION_URI = "urn:iowarp:clio:agent-settings:v1"

_SAFE_METHOD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_./-]{0,63}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")


def safe_diagnostic_identifier(value: Any, *, allow_slash: bool = False) -> str:
    """Return ``value`` only if it is a bounded safe identifier token, else ``""``."""
    if not isinstance(value, str):
        return ""
    pattern = _SAFE_METHOD_RE if allow_slash else _SAFE_IDENT_RE
    return value if pattern.fullmatch(value) else ""


def is_exact_int(value: Any) -> bool:
    """Return True for plain ``int`` values (including ``0``), excluding ``bool``."""
    return type(value) is int


def sanitize_error_diagnostics(details: Any) -> dict[str, Any]:
    """Extract only bounded typed diagnostic metadata from an error's details mapping.

    Never copies raw upstream ``data`` payloads, free-form messages, ``stderr``,
    or nested mappings/lists into persisted message metadata or host logs.
    """
    if not isinstance(details, Mapping):
        return {}
    out: dict[str, Any] = {}
    if method := safe_diagnostic_identifier(details.get("method"), allow_slash=True):
        out["method"] = method
    for int_key in ("code", "returncode"):
        val = details.get(int_key)
        if is_exact_int(val):
            out[int_key] = val
    if cause := safe_diagnostic_identifier(details.get("cause_reason")):
        out["cause_reason"] = cause
    data = details.get("data")
    if isinstance(data, Mapping):
        for key, target, allow_int in (
            ("reason", "data_reason", False),
            ("code", "data_code", True),
            ("type", "data_type", False),
            ("status", "data_status", True),
            ("error", "data_error", False),
        ):
            val = data.get(key)
            if allow_int and is_exact_int(val):
                out[target] = val
            elif ident := safe_diagnostic_identifier(val):
                out[target] = ident
    for target, allow_int in (
        ("data_reason", False),
        ("data_code", True),
        ("data_type", False),
        ("data_status", True),
        ("data_error", False),
    ):
        if target in out:
            continue
        val = details.get(target)
        if allow_int and is_exact_int(val):
            out[target] = val
        elif ident := safe_diagnostic_identifier(val):
            out[target] = ident
    return out


def as_mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` if it is a mapping, otherwise an empty dict."""
    return value if isinstance(value, Mapping) else {}


class ExternalAgentError(RuntimeError):
    """Typed failure at the external-agent boundary."""

    def __init__(
        self, message: str, *, reason: str = "external_agent_error", **details: Any
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details: dict[str, Any] = dict(details)

    def to_error_dict(self) -> dict[str, Any]:
        return {
            "error": self.reason,
            "message": str(self),
            "details": dict(self.details),
            "recoverable": self.reason
            not in {"protocol_unsupported", "platform_unsupported", "checksum_mismatch"},
        }


@dataclass(frozen=True)
class ExternalAgentAvailability:
    """Platform and runtime availability of a declared external agent."""

    available: bool
    reason: str = ""
    message: str = ""
    fix: str = ""
    route: str = "local"
    details: dict[str, Any] = field(default_factory=dict)

    def to_unavailable_dict(self) -> dict[str, Any] | None:
        """Return the ``unavailable`` object for plugin/agent rows, or ``None`` when ready."""
        if self.available:
            return None
        out: dict[str, Any] = {
            "reason": self.reason or "external_agent_unavailable",
            "message": self.message or self.reason or "Unavailable on this computer",
        }
        if self.fix:
            out["fix"] = self.fix
        if self.details:
            out["details"] = dict(self.details)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "message": self.message,
            "fix": self.fix,
            "route": self.route,
            "details": dict(self.details),
            "unavailable": self.to_unavailable_dict(),
        }


@dataclass(frozen=True)
class ExternalAgentSettingOption:
    """One selectable option in a ``select`` setting."""

    value: str
    name: str
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {"value": self.value, "name": self.name}
        if self.description:
            row["description"] = self.description
        return row


@dataclass(frozen=True)
class ExternalAgentSettingGroup:
    """One option group in a grouped ``select`` setting."""

    group: str
    name: str
    options: tuple[ExternalAgentSettingOption, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "name": self.name,
            "options": [opt.to_dict() for opt in self.options],
        }


@dataclass(frozen=True)
class ExternalAgentSetting:
    """One agent-owned setting exposed by ACP ``configOptions`` or A2A settings."""

    id: str
    name: str
    type: ExternalAgentSettingType
    current_value: str | bool
    description: str = ""
    category: str = ""
    options: tuple[ExternalAgentSettingOption, ...] = ()
    groups: tuple[ExternalAgentSettingGroup, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "current_value": self.current_value,
            "currentValue": self.current_value,
        }
        if self.description:
            row["description"] = self.description
        if self.category:
            row["category"] = self.category
        if self.type == "select":
            if self.groups:
                groups_list = [grp.to_dict() for grp in self.groups]
                row["options"] = groups_list
                row["groups"] = groups_list
                row["grouped"] = True
            else:
                row["options"] = [opt.to_dict() for opt in self.options]
                row["grouped"] = False
        return row


@dataclass(frozen=True)
class ExternalAgentSettingsState:
    """Snapshot of a connected external agent's settings and optional A2A Agent Card."""

    protocol: ExternalAgentProtocol
    agent_id: str
    session_id: str
    settings: tuple[ExternalAgentSetting, ...] = ()
    agent_card: dict[str, Any] | None = None
    editable: bool = False
    extension_uri: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "settings": [item.to_dict() for item in self.settings],
            "agent_card": dict(self.agent_card) if self.agent_card is not None else None,
            "editable": self.editable,
            "active": self.editable,
            "extension_uri": self.extension_uri,
            "settings_extension": self.extension_uri or None,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ExternalAgentTurnOutcome:
    """Truthful terminal result of one external-agent turn (no default success)."""

    status: ExternalAgentTurnStatus
    stop_reason: str
    reply_text: str = ""
    parts: tuple[dict[str, Any], ...] = ()
    tool_calls: tuple[dict[str, Any], ...] = ()
    error: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.error is None


@dataclass(frozen=True)
class ExternalAgentLaunchPlan:
    """Concrete process launch instructions returned by an agent's optional launcher."""

    argv: tuple[str, ...]
    cwd: str
    agent_cwd: str
    env: dict[str, str] = field(default_factory=dict)
    route: str = "local"
    confined_by_launcher: bool = False
    confinement_mechanism: str = ""
    extra_write_roots: tuple[str, ...] = ()
    mcp_servers: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


def coerce_availability(raw: Any) -> ExternalAgentAvailability:
    """Accept either an :class:`ExternalAgentAvailability` or a plain dict from a standalone launcher."""
    if isinstance(raw, ExternalAgentAvailability):
        return raw
    if isinstance(raw, Mapping):
        details = raw.get("details")
        return ExternalAgentAvailability(
            available=bool(raw.get("available", False)),
            reason=str(raw.get("reason") or ""),
            message=str(raw.get("message") or ""),
            fix=str(raw.get("fix") or ""),
            route=str(raw.get("route") or ("local" if raw.get("available") else "unavailable")),
            details=dict(details) if isinstance(details, Mapping) else {},
        )
    raise ExternalAgentError(
        f"Launcher check_availability() returned unsupported type {type(raw).__name__}",
        reason="launcher_invalid_response",
    )


def coerce_launch_plan(raw: Any) -> ExternalAgentLaunchPlan:
    """Accept either an :class:`ExternalAgentLaunchPlan` or a plain dict from a standalone launcher."""
    if isinstance(raw, ExternalAgentLaunchPlan):
        return raw
    if isinstance(raw, Mapping):
        argv_raw = raw.get("argv")
        if argv_raw is None and raw.get("command"):
            argv_raw = [raw["command"], *(raw.get("args") or ())]
        argv = tuple(str(item) for item in (argv_raw or ()))
        if not argv:
            raise ExternalAgentError(
                "Launcher prepare_launch() returned an empty argv",
                reason="launcher_invalid_response",
            )
        env_raw = raw.get("env")
        mcp_raw = raw.get("mcp_servers")
        meta_raw = raw.get("metadata")
        extra_roots_raw = raw.get("extra_write_roots")
        return ExternalAgentLaunchPlan(
            argv=argv,
            cwd=str(raw.get("cwd") or ""),
            agent_cwd=str(raw.get("agent_cwd") or raw.get("cwd") or ""),
            env={str(k): str(v) for k, v in env_raw.items()}
            if isinstance(env_raw, Mapping)
            else {},
            route=str(raw.get("route") or "local"),
            confined_by_launcher=bool(raw.get("confined_by_launcher", False)),
            confinement_mechanism=str(raw.get("confinement_mechanism") or ""),
            extra_write_roots=tuple(
                str(item) for item in (extra_roots_raw or ()) if str(item).strip()
            ),
            mcp_servers=tuple(dict(item) for item in (mcp_raw or ()) if isinstance(item, Mapping)),
            metadata=dict(meta_raw) if isinstance(meta_raw, Mapping) else {},
        )
    raise ExternalAgentError(
        f"Launcher prepare_launch() returned unsupported type {type(raw).__name__}",
        reason="launcher_invalid_response",
    )


@runtime_checkable
class ExternalAgentLauncher(Protocol):
    """Optional plugin-supplied launcher (for example, native or WSL2 on Windows)."""

    def check_availability(self) -> ExternalAgentAvailability:
        """Report whether the agent can run on this host right now."""
        ...

    def prepare_launch(
        self,
        *,
        session_id: str,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "CLIO_MODEL_PROXY_TOKEN",
        model_id: str = "",
        protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        extra_env: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> ExternalAgentLaunchPlan:
        """Build the launch command, environment, and mapped paths for one session."""
        ...

    def map_path_to_agent(self, host_path: str, *, route: str = "", distro: str = "") -> str:
        """Map a host path into the agent's path namespace."""
        ...

    def map_path_from_agent(self, agent_path: str, *, route: str = "", distro: str = "") -> str:
        """Map an agent path back into the host's path namespace."""
        ...

    def cleanup_session(
        self,
        session_id: str,
        *,
        instance_home: str,
        route: str = "",
        distro: str = "",
    ) -> None:
        """Clean up disposable per-session launcher state."""
        ...


@dataclass(frozen=True)
class ExternalAgentDeclaration:
    """Normalized ``extensions["ai.iowarp.clio"]["external_agent"]`` plugin declaration."""

    id: str
    plugin_id: str
    protocol: ExternalAgentProtocol
    title: str
    marketplace: str = ""
    description: str = ""
    command: str = ""
    args: tuple[str, ...] = ()
    #: The names of the variables it is given (:mod:`.peer_variables`), never values.
    env: tuple[str, ...] = ()
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    skills: tuple[str, ...] = ()
    binding_error: str = ""
    profile: str = ""
    model_proxy: bool = False
    mcp_bridge: bool = False
    workspace_mode: str = "workspace"
    surfaces: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    subagent_id: str = ""
    subagent_description: str = ""
    subagent: dict[str, Any] | None = None
    launcher_module: str = ""
    launcher_attr: str = ""
    client_capabilities: dict[str, Any] = field(default_factory=dict)
    plugin_root: str = ""
    trusted: bool = False
    #: The one session it is for, when that session's script defined the peer.
    session_id: str = ""
    #: The :mod:`~clio_agent.run_secrets` token of that session's run.
    run: str = field(default="", repr=False)

    @property
    def key(self) -> str:
        """What the manager knows the peer by: its id, or its id in the session it is for."""

        return f"{self.id}@{self.session_id}" if self.session_id else self.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "plugin_id": self.plugin_id,
            "protocol": self.protocol,
            "title": self.title,
            "description": self.description,
            "profile": self.profile,
            "model_proxy": self.model_proxy,
            "mcp_bridge": self.mcp_bridge,
            "workspace_mode": self.workspace_mode,
            "surfaces": list(self.surfaces),
            "client_capabilities": dict(self.client_capabilities),
            "platforms": list(self.platforms),
            "subagent_id": self.subagent_id,
            "subagent_description": self.subagent_description,
            "trusted": self.trusted,
        }


EventCallback = Callable[[dict[str, Any]], None]
SettingsCallback = Callable[[ExternalAgentSettingsState], None]
PermissionCallback = Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]]


class ExternalAgent(ABC):
    """Protocol-neutral interface for an external agent connected to CLIO."""

    protocol: ExternalAgentProtocol

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        self.declaration = declaration

    @property
    def id(self) -> str:
        return self.declaration.id

    @property
    def key(self) -> str:
        """What the manager knows it by (:attr:`ExternalAgentDeclaration.key`)."""

        return self.declaration.key

    def has_live_session(self, session_id: str) -> bool:
        """Whether ``session_id`` currently has a live underlying connection/worker."""
        return False

    def remote_session_id(self, session_id: str) -> str:
        """The remote protocol session/context id for ``session_id``, if any."""
        return ""

    def session_metadata(self, session_id: str) -> dict[str, Any]:
        """Extra protocol/launcher metadata to persist on the session binding."""
        return {}

    @abstractmethod
    async def check_availability(self) -> ExternalAgentAvailability:
        """Check whether this external agent is runnable on the current host."""

    @abstractmethod
    async def start_session(
        self,
        session_id: str,
        *,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "CLIO_MODEL_PROXY_TOKEN",
        model_id: str = "",
        model_protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        resume_remote_id: str = "",
        metadata: Mapping[str, Any] | None = None,
        on_settings: SettingsCallback | None = None,
    ) -> ExternalAgentSettingsState:
        """Start or resume the external agent session and return its initial settings."""

    @abstractmethod
    async def run_turn(
        self,
        session_id: str,
        prompt: str,
        *,
        turn_id: str,
        on_event: EventCallback | None = None,
        on_settings: SettingsCallback | None = None,
        on_permission: PermissionCallback | None = None,
    ) -> ExternalAgentTurnOutcome:
        """Execute one prompt turn and return a truthful terminal outcome."""

    @abstractmethod
    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        """Deliver a live steering message to an active turn if supported."""

    @abstractmethod
    async def cancel(self, session_id: str) -> dict[str, Any]:
        """Cancel the active turn for ``session_id``."""

    @abstractmethod
    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        """Return the current settings snapshot for ``session_id``."""

    @abstractmethod
    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        """Update one setting and return the full replaced settings snapshot."""

    async def stop_worker(self, session_id: str) -> None:
        """Stop a live worker/connection without deleting resumable session state."""
        del session_id

    @abstractmethod
    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """Terminate and release resources for one session."""

    @abstractmethod
    async def aclose(self) -> None:
        """Terminate and release all live sessions owned by this agent instance."""
