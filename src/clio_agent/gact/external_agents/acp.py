"""ACP (Agent Client Protocol v1) implementation of :class:`ExternalAgent`."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import os
import platform as std_platform
import shutil
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_agent import __version__
from clio_agent.gact.code_task_context import peer_approval_scope
from clio_agent.gact.external_agents import coder_provider
from clio_agent.gact.external_agents.jsonrpc import (
    JsonRpcClient,
    MethodNotFound,
    has_write_fence,
)
from clio_agent.gact.external_agents.lifetime import split_cleanup_exceptions
from clio_agent.gact.external_agents.settings import (
    parse_settings_list,
    replace_settings_state,
    validate_setting_value,
)
from clio_agent.gact.external_agents.tool_presentation import (
    TERMINAL_TOOL_STATUSES,
    present_external_tool_call,
)
from clio_agent.gact.external_agents.types import (
    EventCallback,
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentLauncher,
    ExternalAgentLaunchPlan,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    ExternalAgentTurnStatus,
    PermissionCallback,
    SettingsCallback,
    as_mapping,
    coerce_availability,
    coerce_launch_plan,
    sanitize_error_diagnostics,
)
from clio_agent.gact.off_loop import join_cleanup, join_off_loop
from clio_agent.plugins.person_peers import PEER_MARKETPLACE
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.runtime.command_environment import without_own

logger = logging.getLogger(__name__)

_INIT_TIMEOUT_S = 30.0
_SESSION_TIMEOUT_S = 30.0
_CONFIG_TIMEOUT_S = 20.0
_PROMPT_TIMEOUT_S = 3600.0
#: How long a program told ``session/cancel`` may take to answer the prompt, and after that
#: to end on its closed input, before it is terminated.
_CANCEL_ANSWER_S = 5.0
_CANCEL_EXIT_S = 2.0
_PROTOCOL_VERSION = 1
#: ACP's error code of an agent that must be signed in to first.
_AUTH_REQUIRED = -32000


def _current_platform_name() -> str:
    sys_name = std_platform.system().strip().lower()
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows" or sys.platform == "win32":
        return "windows"
    return "linux"


def service_refusal(declaration: ExternalAgentDeclaration) -> ExternalAgentAvailability | None:
    """Check declared host services against the active fence before provisioning a peer."""
    if not (declaration.model_proxy or declaration.mcp_bridge) or coder_provider.first_party(
        declaration
    ):
        return None
    from clio_agent.runtime import sandbox

    state = sandbox.current_state()
    if state is None or not state.active:
        return None
    isolated = as_mapping(state.details.get("codex_net")).get("isolated") is True
    if not isolated and state.details.get("clio_port_fence") != "kernel":
        return None
    services = []
    if declaration.model_proxy:
        services.append("model proxy")
    if declaration.mcp_bridge:
        services.append("MCP bridge")
    return ExternalAgentAvailability(
        available=False,
        reason="peer_services_isolated",
        message=f"The active sandbox prevents this agent from reaching CLIO's {' and '.join(services)}.",
        fix="Use a supported host where the confined worker can reach these services.",
        route="unavailable",
        details={"mechanism": state.mechanism, "services": services},
    )


def check_command_availability(command: str) -> ExternalAgentAvailability:
    """Check a plain ACP command against the live host fence, not a cached plugin verdict."""
    cmd = command.strip()
    if not cmd:
        return ExternalAgentAvailability(
            available=False,
            reason="command_missing",
            message="ACP agent command is not configured",
            route="unavailable",
        )
    resolved = cmd if Path(cmd).is_file() else shutil.which(cmd)
    if not resolved:
        return ExternalAgentAvailability(
            available=False,
            reason="command_not_found",
            message=f"Needs {cmd} installed on PATH",
            route="unavailable",
        )
    return _require_host_fence(
        ExternalAgentAvailability(available=True, route="local", details={"binary": resolved})
    )


def _require_host_fence(result: ExternalAgentAvailability) -> ExternalAgentAvailability:
    """Apply the live host prerequisite without changing a ready launcher's result."""
    from clio_agent.gact.sandbox_setup import REASON_SETUP_IN_PROGRESS, setup_in_progress
    from clio_agent.runtime import sandbox
    from clio_agent.runtime.sandbox_doctor import probe_sandbox

    # Startup publishes the new fence before releasing the setup lock.
    checking = setup_in_progress()
    state = sandbox.current_state()
    if state is not None and has_write_fence(state):
        return result
    if state is None or checking:
        return ExternalAgentAvailability(
            available=False,
            reason=REASON_SETUP_IN_PROGRESS if checking else sandbox.REASON_NOT_INSTALLED,
            message="Protected execution hasn't been verified yet. Retry when the check finishes.",
            route="unavailable",
        )
    return ExternalAgentAvailability(
        available=False,
        reason=state.reason or "sandbox_inactive",
        message="This local agent requires OS write protection. Check protected execution on this host.",
        fix=probe_sandbox(state=state).next_action,
        route="unavailable",
    )


def check_launcher_availability(
    declaration: ExternalAgentDeclaration, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """Check the launcher's declared prerequisites without preparing a session."""
    result = coerce_availability(launcher.check_availability())
    if not result.available:
        return result
    if result.route == "wsl2" and coder_provider.first_party(declaration):
        from clio_agent.gact.external_agents.coder_windows import check_protected_guest

        return check_protected_guest(result, launcher)
    if result.details.get("requires_host_fence") is True:
        return _require_host_fence(result)
    return result


async def check_launcher_availability_async(
    declaration: ExternalAgentDeclaration, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """Async counterpart to :func:`check_launcher_availability` with cancellable probing."""
    result = coerce_availability(await asyncio.to_thread(launcher.check_availability))
    if not result.available:
        return result
    if result.route == "wsl2" and coder_provider.first_party(declaration):
        from clio_agent.gact.external_agents.coder_windows import check_protected_guest_async

        return await check_protected_guest_async(result, launcher)
    if result.details.get("requires_host_fence") is True:
        return await asyncio.to_thread(_require_host_fence, result)
    return result


def load_launcher(declaration: ExternalAgentDeclaration) -> ExternalAgentLauncher | None:
    """Dynamically load a trusted plugin's declared launcher without core imports."""
    if not declaration.launcher_module:
        return None
    if not declaration.trusted:
        raise ExternalAgentError(
            f"External agent {declaration.id!r} launcher requires a trusted plugin",
            reason="plugin_not_trusted",
            plugin_id=declaration.plugin_id,
        )
    try:
        module = declaration.launcher_module
        if module.endswith(".py"):
            from clio_agent.plugins.loader import import_plugin_module

            parts = module.removesuffix(".py").split("/")
            if not declaration.plugin_root or not all(part.isidentifier() for part in parts):
                raise ValueError("Expected a plugin-relative Python launcher")
            root = Path(declaration.plugin_root)
            namespace = (root / "ai.iowarp.clio").resolve()
            if not (namespace / module).resolve(strict=True).is_relative_to(namespace):
                raise ValueError("Launcher is outside the plugin")
            mod = import_plugin_module(root, module)
        else:
            mod = importlib.import_module(module)
        obj = getattr(mod, declaration.launcher_attr or "launcher")
        if isinstance(obj, type):
            launcher = obj()
        elif callable(obj) and not hasattr(obj, "prepare_launch"):
            launcher = obj()
        else:
            launcher = obj
    except Exception as exc:  # noqa: BLE001
        raise ExternalAgentError(
            f"Failed to load launcher {declaration.launcher_module}: {exc}",
            reason="launcher_load_failed",
            module=declaration.launcher_module,
        ) from exc
    if not isinstance(launcher, ExternalAgentLauncher):
        raise ExternalAgentError(
            f"Launcher {declaration.launcher_module} does not satisfy ExternalAgentLauncher",
            reason="launcher_invalid",
        )
    return launcher


def _settings_result(result: Any, *, nullable_options: bool) -> Mapping[str, Any]:
    """Session responses allow null options; an ack-only edit omits the field."""
    if isinstance(result, Mapping):
        options = result.get("configOptions")
        if "configOptions" not in result or isinstance(options, list):
            return result
        if nullable_options and options is None:
            return result
    raise ExternalAgentError(
        "The connected agent did not return a valid ACP settings response.",
        reason="acp_settings_invalid",
    )


def _public_options(options: Any, metadata: Mapping[str, Any]) -> Any:
    """Never expose a launcher-owned mode as an editable session setting."""
    if not metadata.get("ask_mode") or not isinstance(options, list):
        return options
    return [
        row
        for row in options
        if as_mapping(row).get("id") != "mode" and as_mapping(row).get("category") != "mode"
    ]


async def _require_ask_mode(
    client: JsonRpcClient, sid: str, session: Mapping[str, Any], mode: str
) -> Any:
    """Apply the launcher's permission ceiling on both new and resumed sessions."""
    options = session.get("configOptions")
    controls = [o for o in parse_settings_list(options) if o.category == "mode" or o.id == "mode"]
    if len(controls) == 1:
        control = controls[0]
        choices = [*control.options, *(o for group in control.groups for o in group.options)]
        if any(o.value == mode for o in choices):
            reply = as_mapping(
                await client.request(
                    "session/set_config_option",
                    {"sessionId": sid, "configId": control.id, "value": mode},
                    timeout=_CONFIG_TIMEOUT_S,
                )
            )
            options = reply.get("configOptions")
            if isinstance(options, list) and any(
                as_mapping(row).get("id") == control.id
                and as_mapping(row).get("currentValue") == mode
                for row in options
            ):
                return options
    elif not controls:
        modes = as_mapping(session.get("modes"))
        if any(as_mapping(row).get("id") == mode for row in modes.get("availableModes") or ()):
            reply = await client.request(
                "session/set_mode", {"sessionId": sid, "modeId": mode}, timeout=_CONFIG_TIMEOUT_S
            )
            if isinstance(reply, Mapping) and reply.get("currentModeId", mode) == mode:
                return options
    raise ExternalAgentError(
        "The peer did not confirm the required permission mode", reason="acp_ask_mode_unconfirmed"
    )


def _check_protocol(agent: str, answer: Mapping[str, Any]) -> None:
    """Refuse a program that answered ``initialize`` with a version CLIO does not speak."""
    version = answer.get("protocolVersion")
    if version != _PROTOCOL_VERSION or isinstance(version, bool):
        raise ExternalAgentError(
            f"ACP agent {agent!r} speaks protocol version {version!r}; CLIO speaks version "
            f"{_PROTOCOL_VERSION}",
            reason="acp_protocol_version_unsupported",
            agent_id=agent,
            protocol_version=version,
        )


def _signed_out(
    agent: str, error: ExternalAgentError, answer: Mapping[str, Any]
) -> ExternalAgentError:
    """``error``, or what to do about it when the program wants a sign-in first."""
    if error.details.get("code") != _AUTH_REQUIRED:
        return error
    offered = [as_mapping(row) for row in answer.get("authMethods") or ()]
    methods = [str(row.get("name") or row.get("id") or "") for row in offered]
    listed = f" It offers: {', '.join(filter(None, methods))}." if any(methods) else ""
    return ExternalAgentError(
        f"ACP agent {agent!r} needs you to sign in first. Sign in with the program itself, "
        f"then try again.{listed}",
        reason="acp_authentication_required",
        agent_id=agent,
        auth_methods=methods,
        cause=str(error),
    )


def _content_text(content: Mapping[str, Any]) -> str:
    """What a content block of a message says, for a transcript that holds text."""
    kind = content.get("type")
    if kind == "resource_link":
        uri = str(content.get("uri") or "")
        return f"[{content.get('title') or content.get('name') or uri}]({uri})"
    if kind == "resource":
        resource = as_mapping(content.get("resource"))
        return str(resource.get("text") or f"[Attached: {resource.get('uri')}]")
    if kind in ("image", "audio"):
        return f"[{str(kind).capitalize()} not shown: {content.get('mimeType')}]"
    return str(content.get("text") or "")


def _deep_merge_dict(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, val in overlay.items():
        if isinstance(val, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge_dict(dict(out[key]), val)
        else:
            out[key] = val
    return out


_PATH_VALUE_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "access_path",
        "cwd",
        "dir",
        "directory",
        "target",
        "source",
        "destination",
    }
)
_URI_VALUE_KEYS = frozenset({"uri", "file_uri"})
_PATH_LIST_KEYS = frozenset({"files", "paths", "file_paths", "access_paths", "targets"})


def _is_unmapped_guest_path(value: str, *, route: str) -> bool:
    """Return True when a non-local guest path remained an unmapped POSIX path."""
    if route == "local" or not value:
        return False
    stripped = value.strip()
    if stripped.startswith("/"):
        return True
    if stripped.lower().startswith("file:///"):
        rest = stripped[len("file:///") :]
        # Windows drive file URI looks like file:///D:/...; anything without a drive
        # letter (e.g. file:///mnt/d/... or file:///home/...) is still a guest POSIX URI.
        if not (len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":"):
            return True
    return False


@dataclass
class _ActiveTurn:
    turn_id: str
    on_event: EventCallback | None
    on_settings: SettingsCallback | None
    on_permission: PermissionCallback | None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    started: dict[str, float] = field(default_factory=dict)
    usage: dict[str, Any] | None = None
    cancelled: bool = False
    approvals_closed: threading.Event = field(default_factory=threading.Event)
    #: The permission requests under way, each with what ends its wait.
    approvals: dict[int | str, threading.Event] = field(default_factory=dict)
    next_prompts: list[str] = field(default_factory=list)
    steer_result: Mapping[str, Any] | None = None

    def cancel(self) -> None:
        """Wake approval workers without cancelling the runner recording this outcome."""
        self.cancelled = True
        self.close_approvals()

    def close_approvals(self) -> None:
        """End every wait for a person's permission: nothing of this turn is asked any more."""
        self.approvals_closed.set()
        for stopped in list(self.approvals.values()):
            stopped.set()

    def append_text(self, kind: str, text: str, message_id: str) -> None:
        """Keep token boundaries verbatim; separate distinct peer messages."""
        previous = self.timeline[-1] if self.timeline else {}
        new_part = previous.get("type") != kind or bool(
            message_id and previous.get("message_id") and previous["message_id"] != message_id
        )
        if new_part:
            self.timeline.append({"type": kind, "message_id": message_id, "chunks": []})
        elif message_id:
            previous["message_id"] = message_id
        self.timeline[-1]["chunks"].append(text)
        if self.on_event:
            self.on_event(
                {
                    "type": "text_delta" if kind == "text" else "thought_delta",
                    "turn_id": self.turn_id,
                    "new_part": new_part,
                    "text": text,
                }
            )

    def record_tool(self, call: dict[str, Any]) -> None:
        """Track elapsed time from the first observation to the first terminal update."""
        call_id = call["toolCallId"]
        terminal = call.get("status") in TERMINAL_TOOL_STATUSES
        if call_id not in self.tool_calls:
            self.timeline.append({"type": "tool", "tool_call_id": call_id})
            if not terminal:
                self.started[call_id] = time.monotonic()
                call["started_at"] = datetime.now(timezone.utc).isoformat()
        if terminal and "completed_at" not in call:
            call["completed_at"] = datetime.now(timezone.utc).isoformat()
            if call_id in self.started:
                call["duration_ms"] = (time.monotonic() - self.started.pop(call_id)) * 1000
        call["presentation"] = present_external_tool_call(call)
        self.tool_calls[call_id] = call
        if self.on_event:
            self.on_event(
                {
                    "type": "tool_call",
                    "turn_id": self.turn_id,
                    "tool_call": call,
                    "presentation": call["presentation"],
                }
            )


@dataclass
class _AcpSession:
    session_id: str
    remote_session_id: str
    client: JsonRpcClient
    cwd: str
    agent_cwd: str
    instance_home: str
    agent_capabilities: dict[str, Any]
    settings: ExternalAgentSettingsState
    steering: bool = False
    direct_route: Mapping[str, Any] | None = None
    route: str = "local"
    launch_metadata: dict[str, Any] = field(default_factory=dict)
    on_settings: SettingsCallback | None = None
    active_turn: _ActiveTurn | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    steer_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    settings_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    questions: dict[int | str, asyncio.Event] = field(default_factory=dict)

    def retire_questions(self) -> None:
        for stopped in self.questions.values():
            stopped.set()

    def withdraw(self, key: int | str) -> None:
        """The program no longer wants the answer to its request ``key``."""
        if asked := self.questions.get(key):
            asked.set()
        if self.active_turn and (waiting := self.active_turn.approvals.get(key)):
            waiting.set()


class AcpExternalAgent(ExternalAgent):
    """External agent speaking ACP v1 over stdio JSON-RPC."""

    protocol = "acp"

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        super().__init__(declaration)
        self._sessions: dict[str, _AcpSession] = {}
        self._closing_sessions: dict[int, tuple[_AcpSession, int]] = {}
        self._launcher: ExternalAgentLauncher | None = None
        self._launcher_loaded = False
        self._launch_plan_locks: dict[str, tuple[threading.Lock, int]] = {}
        self._launch_plan_locks_guard = threading.Lock()
        self.on_authorize: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None = (
            None
        )
        self.on_mcp: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None = None
        self.on_elicitation: (
            Callable[[str, Mapping[str, Any], asyncio.Event], Awaitable[dict[str, Any]]] | None
        ) = None

    @contextlib.contextmanager
    def _session_fs_lock(self, session_id: str) -> Iterator[None]:
        """Serialize off-loop launch-plan prep and session-home cleanup per session."""
        with self._launch_plan_locks_guard:
            lock, waiters = self._launch_plan_locks.get(session_id, (threading.Lock(), 0))
            self._launch_plan_locks[session_id] = (lock, waiters + 1)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._launch_plan_locks_guard:
                current = self._launch_plan_locks.get(session_id)
                if current is not None and current[0] is lock:
                    if current[1] <= 1:
                        self._launch_plan_locks.pop(session_id, None)
                    else:
                        self._launch_plan_locks[session_id] = (lock, current[1] - 1)

    def _get_launcher(self) -> ExternalAgentLauncher | None:
        if not self._launcher_loaded:
            self._launcher = load_launcher(self.declaration)
            self._launcher_loaded = True
        return self._launcher

    async def check_availability(self) -> ExternalAgentAvailability:
        current = _current_platform_name()
        if self.declaration.platforms and current not in self.declaration.platforms:
            labels = {"linux": "Linux", "darwin": "macOS", "windows": "Windows"}
            supported = ", ".join(labels.get(p, p) for p in self.declaration.platforms)
            return ExternalAgentAvailability(
                available=False,
                reason="platform_unsupported",
                message=f"Only available on {supported}",
                route="unavailable",
            )
        if refusal := service_refusal(self.declaration):
            return refusal
        if self.declaration.launcher_module:
            if not self.declaration.trusted:
                return ExternalAgentAvailability(
                    available=False,
                    reason="plugin_not_trusted",
                    message="Trust this plugin to use its external agent",
                    route="unavailable",
                )
            try:
                launcher = self._get_launcher()
            except ExternalAgentError as exc:
                return ExternalAgentAvailability(
                    available=False,
                    reason=exc.reason,
                    message=str(exc),
                    route="unavailable",
                )
            if launcher is not None:
                try:
                    return await check_launcher_availability_async(self.declaration, launcher)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "acp_availability_probe_failed agent=%s error=%s",
                        self.declaration.id,
                        exc,
                    )
                    return ExternalAgentAvailability(
                        available=False,
                        reason=str(getattr(exc, "reason", "") or "availability_probe_failed"),
                        message=str(exc) or "External agent availability probe failed",
                        fix=str(getattr(exc, "fix", "") or ""),
                        route="unavailable",
                        details={"error_type": type(exc).__name__},
                    )
        return await asyncio.to_thread(check_command_availability, self.declaration.command)

    def map_path_to_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_path:
            return raw_path
        launcher = self._get_launcher()
        if launcher is None:
            raise ExternalAgentError(
                f"Cannot map host path {raw_path!r} on route {route!r}: no launcher configured",
                reason="unmapped_host_path",
                path=raw_path,
                route=route,
            )
        try:
            return launcher.map_path_to_agent(raw_path, route=route, distro=distro)
        except TypeError:
            try:
                return launcher.map_path_to_agent(raw_path)
            except Exception as exc:  # noqa: BLE001
                raise ExternalAgentError(
                    f"Failed to map host path {raw_path!r} for route {route!r}: {exc}",
                    reason="unmapped_host_path",
                    path=raw_path,
                    route=route,
                ) from exc
        except Exception as exc:  # noqa: BLE001
            raise ExternalAgentError(
                f"Failed to map host path {raw_path!r} for route {route!r}: {exc}",
                reason="unmapped_host_path",
                path=raw_path,
                route=route,
            ) from exc

    def map_path_from_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_path:
            return raw_path
        launcher = self._get_launcher()
        if launcher is None:
            raise ExternalAgentError(
                f"Cannot map guest path {raw_path!r} on route {route!r}: no launcher configured",
                reason="unmapped_guest_path",
                path=raw_path,
                route=route,
            )
        try:
            mapped = launcher.map_path_from_agent(raw_path, route=route, distro=distro)
        except TypeError:
            try:
                mapped = launcher.map_path_from_agent(raw_path)
            except Exception as exc:  # noqa: BLE001
                raise ExternalAgentError(
                    f"Failed to map guest path {raw_path!r} on route {route!r}: {exc}",
                    reason="unmapped_guest_path",
                    path=raw_path,
                    route=route,
                ) from exc
        except Exception as exc:  # noqa: BLE001
            raise ExternalAgentError(
                f"Failed to map guest path {raw_path!r} on route {route!r}: {exc}",
                reason="unmapped_guest_path",
                path=raw_path,
                route=route,
            ) from exc
        if _is_unmapped_guest_path(mapped, route=route):
            raise ExternalAgentError(
                f"Guest path {raw_path!r} could not be translated to a host path on route {route!r}",
                reason="unmapped_guest_path",
                path=raw_path,
                mapped=mapped,
                route=route,
            )
        return mapped

    def _map_path_from_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        return self.map_path_from_agent(raw_path, route=route, distro=distro)

    def _map_uri_from_agent(self, raw_uri: str, *, route: str = "local", distro: str = "") -> str:
        if route == "local" or not raw_uri or not raw_uri.startswith("file://"):
            return raw_uri
        # Pass the full file:// URI directly first: URI-aware launchers (like clio-coder's
        # WSL mapper) decode percent-encoding, normalize drive letters, and re-encode cleanly.
        direct = self._map_path_from_agent(raw_uri, route=route, distro=distro)
        if direct != raw_uri and not _is_unmapped_guest_path(direct, route=route):
            return direct
        from urllib.parse import quote, unquote, urlparse  # noqa: PLC0415

        parsed = urlparse(raw_uri)
        decoded_path = unquote(parsed.path or "")
        if not decoded_path:
            raise ExternalAgentError(
                f"Guest file URI {raw_uri!r} has an empty path",
                reason="unmapped_guest_path",
                path=raw_uri,
                route=route,
            )
        mapped = self._map_path_from_agent(decoded_path, route=route, distro=distro)
        norm = mapped.replace("\\", "/")
        encoded = quote(norm, safe="/:")
        result = f"file:///{encoded}" if not encoded.startswith("/") else f"file://{encoded}"
        if _is_unmapped_guest_path(result, route=route):
            raise ExternalAgentError(
                f"Guest file URI {raw_uri!r} could not be translated to a host URI",
                reason="unmapped_guest_path",
                path=raw_uri,
                route=route,
            )
        return result

    def _map_tool_locations(
        self, locations: Any, *, route: str = "local", distro: str = ""
    ) -> list[Any]:
        if not isinstance(locations, list):
            return []
        mapped: list[Any] = []
        for loc in locations:
            if isinstance(loc, Mapping) and isinstance(loc.get("path"), str):
                mapped.append(
                    {
                        **loc,
                        "path": self._map_path_from_agent(loc["path"], route=route, distro=distro),
                    }
                )
            elif isinstance(loc, str):
                mapped.append(self._map_path_from_agent(loc, route=route, distro=distro))
            else:
                mapped.append(loc)
        return mapped

    def _map_payload_paths_from_agent(
        self, value: Any, *, route: str = "local", distro: str = ""
    ) -> Any:
        """Recursively map agent paths and file:// URIs in structured tool payloads."""
        if route == "local":
            return value
        if isinstance(value, list):
            return [
                self._map_payload_paths_from_agent(item, route=route, distro=distro)
                for item in value
            ]
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for key, item in value.items():
                key_l = str(key).lower()
                if key_l in _PATH_VALUE_KEYS and isinstance(item, str):
                    out[key] = self._map_path_from_agent(item, route=route, distro=distro)
                elif key_l in _URI_VALUE_KEYS and isinstance(item, str):
                    out[key] = self._map_uri_from_agent(item, route=route, distro=distro)
                elif key_l in _PATH_LIST_KEYS and isinstance(item, list):
                    out[key] = [
                        self._map_path_from_agent(p, route=route, distro=distro)
                        if isinstance(p, str)
                        else self._map_payload_paths_from_agent(p, route=route, distro=distro)
                        for p in item
                    ]
                elif isinstance(item, (Mapping, list)):
                    out[key] = self._map_payload_paths_from_agent(item, route=route, distro=distro)
                else:
                    out[key] = item
            return out
        return value

    def _initialize_params(self) -> dict[str, Any]:
        client_caps: dict[str, Any] = {
            "session": {
                "notices": {},
                "configOptions": {
                    "boolean": {},
                },
            }
        }
        if self.on_elicitation:
            client_caps["elicitation"] = {"form": {}, "url": {}}
        if self.declaration.client_capabilities:
            client_caps = _deep_merge_dict(client_caps, self.declaration.client_capabilities)
        return {
            "protocolVersion": _PROTOCOL_VERSION,
            "clientCapabilities": client_caps,
            "clientInfo": {
                "name": "clio",
                "version": __version__,
            },
        }

    def _build_launch_plan(
        self,
        *,
        session_id: str,
        cwd: str,
        instance_home: str,
        proxy_url: str | None,
        proxy_token: str | None,
        proxy_token_env: str,
        model_id: str,
        model_protocol: str,
        model_metadata: Mapping[str, Any] | None,
        mcp_servers: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any] | None,
    ) -> ExternalAgentLaunchPlan:
        launcher = self._get_launcher()
        if launcher is not None:
            try:
                raw_plan = launcher.prepare_launch(
                    session_id=session_id,
                    cwd=cwd,
                    instance_home=instance_home,
                    proxy_url=proxy_url,
                    proxy_token=proxy_token,
                    proxy_token_env=proxy_token_env,
                    model_id=model_id,
                    protocol=model_protocol,
                    model_metadata=model_metadata,
                    mcp_servers=mcp_servers,
                    extra_env=self.declaration.env,
                    metadata=metadata,
                )
            except ExternalAgentError:
                raise
            except Exception as exc:  # noqa: BLE001
                err_details: dict[str, Any] = {}
                raw_details = getattr(exc, "details", None)
                if isinstance(raw_details, Mapping):
                    err_details.update(dict(raw_details))
                fix = str(getattr(exc, "fix", "") or "").strip()
                if fix and "fix" not in err_details:
                    err_details["fix"] = fix
                raise ExternalAgentError(
                    str(exc),
                    reason=str(getattr(exc, "reason", "launcher_prepare_failed")),
                    agent_id=self.declaration.id,
                    **err_details,
                ) from exc
            return coerce_launch_plan(raw_plan)
        argv = (self.declaration.command, *self.declaration.args)
        # A program a script or a person named never passed a plugin's trust step, so it is
        # not given CLIO's own credentials, other scripts' tokens among them.
        named_by_plugin = self.declaration.marketplace not in {SCRIPT_MARKETPLACE, PEER_MARKETPLACE}
        env = {**os.environ, **self.declaration.env}
        if not named_by_plugin:
            env = without_own(env)
        if proxy_token:
            env[proxy_token_env] = proxy_token
        if proxy_url:
            env.setdefault("CLIO_MODEL_PROXY_URL", proxy_url)
        return ExternalAgentLaunchPlan(
            argv=argv,
            cwd=cwd,
            agent_cwd=cwd,
            env=env,
            route="local",
            mcp_servers=tuple(dict(row) for row in mcp_servers),
            metadata={} if named_by_plugin else {"inherit_env": False},
        )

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
        existing = self._sessions.get(session_id)
        direct = model_metadata if self.on_authorize else None
        if existing is not None and existing.client.alive and existing.direct_route == direct:
            if on_settings is not None:
                existing.on_settings = on_settings
            return existing.settings
        if existing is not None:
            # Keep the agent's state intact for session/load.
            await self.stop_worker(session_id)

        def _build_plan_locked() -> ExternalAgentLaunchPlan:
            with self._session_fs_lock(session_id):
                return self._build_launch_plan(
                    session_id=session_id,
                    cwd=cwd,
                    instance_home=instance_home,
                    proxy_url=proxy_url,
                    proxy_token=proxy_token,
                    proxy_token_env=proxy_token_env,
                    model_id=model_id,
                    model_protocol=model_protocol,
                    model_metadata=model_metadata,
                    mcp_servers=mcp_servers,
                    metadata=metadata,
                )

        plan = await asyncio.to_thread(_build_plan_locked)

        def _on_notification(method: str, params: dict[str, Any]) -> None:
            # A retiring worker can still drain stdout after both session IDs are reused.
            rec = self._sessions.get(session_id)
            if rec is None or rec.client is not client:
                return
            if method == "session/update":
                self._handle_session_update(rec, params)
            # The second is what the coder's program says: it is MCP's name for the same.
            elif method in ("$/cancel_request", "notifications/cancelled"):
                key = params.get("requestId")
                if isinstance(key, (int, str)):
                    # The request handler itself may still be queued from the same read.
                    asyncio.get_running_loop().call_soon(_withdraw, key)
            elif method == "_session/hook":
                if params.get("sessionId") == rec.remote_session_id and rec.active_turn:
                    if callback := rec.active_turn.on_event:
                        callback({"type": "hook", "update": params})

        def _withdraw(key: int | str) -> None:
            rec = self._sessions.get(session_id)
            if rec and rec.client is client:
                rec.withdraw(key)

        async def _on_request(key: int | str, method: str, params: dict[str, Any]) -> Any:
            if method == "mcp/message" and self.on_mcp and direct:
                if params.get("method") not in {"initialize", "tools/list", "ping"}:
                    rec = self._require_session(session_id)
                    turn = rec.active_turn
                    if rec.client is not client or not turn or turn.cancelled:
                        raise ExternalAgentError(
                            "No active coding turn", reason="coder_turn_inactive"
                        )
                return await self.on_mcp(session_id, params)
            if method == "_clio/authorize" and self.on_authorize and direct:
                rec = self._require_session(session_id)
                turn = rec.active_turn
                if rec.client is not client or not turn or turn.cancelled:
                    raise ExternalAgentError("No active coding turn", reason="coder_turn_inactive")
                grant = await self.on_authorize(session_id, direct)
                if (
                    self._sessions.get(session_id) is not rec
                    or rec.active_turn is not turn
                    or turn.cancelled
                ):
                    raise ExternalAgentError("Coding turn ended", reason="coder_turn_inactive")
                return grant
            if method == "session/request_permission":
                return await self._handle_permission_request(session_id, key, params)
            if method == "elicitation/create" and self.on_elicitation:
                asked = self._sessions.get(session_id)
                if (
                    not asked
                    or not asked.active_turn
                    or asked.active_turn.cancelled
                    or params.get("sessionId", asked.remote_session_id) != asked.remote_session_id
                ):
                    return {"action": "cancel"}
                if key in asked.questions:
                    raise ExternalAgentError(
                        "Duplicate elicitation", reason="duplicate_elicitation"
                    )
                stopped = asked.questions[key] = asyncio.Event()
                try:
                    return await self.on_elicitation(
                        session_id, {**params, "requestId": key}, stopped
                    )
                finally:
                    asked.questions.pop(key, None)
            raise MethodNotFound(method)

        write_roots = [p for p in (plan.cwd or cwd, instance_home, *plan.extra_write_roots) if p]
        client: JsonRpcClient | None = None
        try:
            client = await JsonRpcClient.spawn(
                plan.argv,
                cwd=plan.cwd or cwd,
                env=plan.env,
                inherit_env=plan.metadata.get("inherit_env") is not False,
                write_roots=write_roots,
                egress_root=metadata.get("egress_root") if direct and metadata else None,
                confine=not plan.confined_by_launcher,
                confinement_mechanism=plan.confinement_mechanism,
                on_notification=_on_notification,
                on_request=_on_request,
                label=f"acp:{self.declaration.id}:{session_id[:8]}",
            )
            if plan.route == "wsl2" and coder_provider.first_party(self.declaration):
                from clio_agent.gact.external_agents.coder_windows import connect_guest

                await connect_guest(
                    client,
                    self._get_launcher(),
                    plan.metadata["distro"],
                    plan.metadata.pop("guest_config"),
                )
            init_res = as_mapping(
                await client.request(
                    "initialize", self._initialize_params(), timeout=_INIT_TIMEOUT_S
                )
            )
            _check_protocol(self.declaration.id, init_res)
            expected = plan.metadata.get("expected_agent_name")
            if expected and as_mapping(init_res.get("agentInfo")).get("name") != expected:
                raise ExternalAgentError(
                    f"Expected {expected} to answer the ACP handshake",
                    reason="acp_identity_mismatch",
                )
            agent_caps = dict(as_mapping(init_res.get("agentCapabilities")))
            mcp_caps = as_mapping(agent_caps.get("mcpCapabilities"))
            http_mcp_supported = bool(mcp_caps.get("http"))
            sse_mcp_supported = bool(mcp_caps.get("sse"))
            filtered_mcp: list[dict[str, Any]] = []
            for server in plan.mcp_servers:
                server_type = str(server.get("type") or "stdio").strip().lower()
                server_name = str(server.get("name") or "")
                if server_type == "acp" and self.on_mcp and direct:
                    if mcp_caps.get("acp") is not True:
                        raise ExternalAgentError(
                            "The installed coding engine does not support MCP over ACP.",
                            reason="acp_mcp_carrier_unsupported",
                        )
                elif server_type == "http":
                    if not http_mcp_supported:
                        raise ExternalAgentError(
                            f"ACP agent {self.declaration.id!r} does not advertise HTTP MCP support "
                            f"required for bridged server {server_name!r}",
                            reason="acp_mcp_http_unsupported",
                            agent_id=self.declaration.id,
                            server=server_name,
                        )
                elif server_type == "sse":
                    if not sse_mcp_supported:
                        raise ExternalAgentError(
                            f"ACP agent {self.declaration.id!r} does not advertise SSE MCP support "
                            f"required for server {server_name!r}",
                            reason="acp_mcp_sse_unsupported",
                            agent_id=self.declaration.id,
                            server=server_name,
                        )
                elif server_type == "stdio":
                    if plan.route == "wsl2":
                        raise ExternalAgentError(
                            f"Host stdio MCP server {server_name!r} cannot be passed into WSL2; "
                            "use CLIO's loopback HTTP MCP bridge instead",
                            reason="acp_mcp_stdio_unsupported_on_wsl",
                            agent_id=self.declaration.id,
                            server=server_name,
                        )
                else:
                    raise ExternalAgentError(
                        f"Unsupported ACP MCP server transport {server_type!r} for {server_name!r}",
                        reason="acp_mcp_transport_unsupported",
                        agent_id=self.declaration.id,
                        server=server_name,
                        transport=server_type,
                    )
                filtered_mcp.append(dict(server))

            session_meta = as_mapping(plan.metadata.get("session_meta"))
            load_supported = bool(agent_caps.get("loadSession"))
            session_res: Mapping[str, Any]
            remote_id = ""
            if resume_remote_id:
                if not load_supported:
                    raise ExternalAgentError(
                        f"ACP agent {self.declaration.id!r} cannot resume session "
                        f"{resume_remote_id!r} (loadSession capability not advertised)",
                        reason="acp_session_resume_unsupported",
                        agent_id=self.declaration.id,
                        remote_session_id=resume_remote_id,
                    )
                load_params: dict[str, Any] = {
                    "sessionId": resume_remote_id,
                    "cwd": plan.agent_cwd,
                    "mcpServers": filtered_mcp,
                    **session_meta,
                }
                try:
                    load_result = await client.request(
                        "session/load",
                        load_params,
                        timeout=_SESSION_TIMEOUT_S,
                    )
                except ExternalAgentError as exc:
                    cause_extra = sanitize_error_diagnostics(exc.details)
                    cause_extra.pop("cause_reason", None)
                    raise ExternalAgentError(
                        f"Failed to resume ACP session {resume_remote_id!r}: {exc}",
                        reason="acp_session_resume_failed",
                        agent_id=self.declaration.id,
                        remote_session_id=resume_remote_id,
                        cause_reason=exc.reason,
                        **cause_extra,
                    ) from exc
                session_res = _settings_result(load_result, nullable_options=True)
                remote_id = str(session_res.get("sessionId") or resume_remote_id)
                if remote_id != resume_remote_id:
                    raise ExternalAgentError(
                        "ACP session/load returned a different session",
                        reason="acp_session_identity_mismatch",
                    )
            else:
                new_params: dict[str, Any] = {
                    "cwd": plan.agent_cwd,
                    "mcpServers": filtered_mcp,
                    **session_meta,
                }
                try:
                    new_result = await client.request(
                        "session/new", new_params, timeout=_SESSION_TIMEOUT_S
                    )
                except ExternalAgentError as exc:
                    raise _signed_out(self.declaration.id, exc, init_res) from exc
                session_res = _settings_result(new_result, nullable_options=True)
                remote_id = str(session_res.get("sessionId") or "").strip()
                if not remote_id:
                    raise ExternalAgentError(
                        "ACP session/new returned no sessionId",
                        reason="acp_missing_session_id",
                    )

            options = session_res.get("configOptions")
            if ask_mode := plan.metadata.get("ask_mode"):
                options = await _require_ask_mode(client, remote_id, session_res, ask_mode)
            settings_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=_public_options(options, plan.metadata),
                editable=True,
            )
        except (Exception, asyncio.CancelledError) as exc:
            if client is not None:
                await client.aclose(fast=isinstance(exc, asyncio.CancelledError))
            if not resume_remote_id and not (metadata or {}).get("remote_session_id"):
                launcher = self._get_launcher()
                if launcher is not None:
                    cleanup_distro = str(
                        plan.metadata.get("wsl_distro") or plan.metadata.get("distro") or ""
                    ).strip()

                    def _cleanup_failed_start() -> None:
                        with self._session_fs_lock(session_id):
                            try:
                                launcher.cleanup_session(
                                    session_id,
                                    instance_home=instance_home,
                                    route=plan.route,
                                    distro=cleanup_distro,
                                )
                            except TypeError:
                                launcher.cleanup_session(session_id, instance_home=instance_home)

                    try:
                        await join_off_loop(_cleanup_failed_start)
                    except Exception as cleanup_exc:  # noqa: BLE001
                        logger.warning(
                            "acp_failed_start_home_cleanup_error session=%s error=%s",
                            session_id,
                            cleanup_exc,
                        )
                        if isinstance(exc, ExternalAgentError):
                            exc.details["cleanup_error"] = str(cleanup_exc)
            raise

        peer_meta = as_mapping(init_res.get("_meta"))
        steering = as_mapping(peer_meta.get("steering"))
        checkpoints = as_mapping(peer_meta.get("checkpoints"))
        record = _AcpSession(
            session_id=session_id,
            remote_session_id=remote_id,
            client=client,
            cwd=cwd,
            agent_cwd=plan.agent_cwd,
            instance_home=instance_home,
            agent_capabilities=agent_caps,
            steering=steering.get("supported") is True,
            direct_route=direct,
            settings=settings_state,
            route=plan.route,
            launch_metadata={
                **plan.metadata,
                "executable": plan.argv[0],
                "hooks": as_mapping(session_res.get("_meta")).get("hooks"),
                "checkpoints": checkpoints.get("supported") is True,
                "idempotent_recovery": checkpoints.get("idempotentRecovery") is True,
            },
            on_settings=on_settings,
        )
        self._sessions[session_id] = record
        if on_settings is not None:
            on_settings(settings_state)
        return settings_state

    def has_live_session(self, session_id: str) -> bool:
        rec = self._sessions.get(session_id)
        return rec is not None and rec.client.alive

    def remote_session_id(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.remote_session_id if rec is not None else ""

    def session_metadata(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {}
        out: dict[str, Any] = {"route": rec.route}
        if expected := rec.launch_metadata.get("expected_agent_name"):
            out["agent_name"] = expected
            out["executable"] = rec.launch_metadata["executable"]
            if rec.launch_metadata.get("hooks"):
                out["hooks"] = rec.launch_metadata["hooks"]
            if rec.launch_metadata.get("guest_confinement"):
                out["guest_confinement"] = rec.launch_metadata["guest_confinement"]
        if rec.launch_metadata.get("checkpoints"):
            out["checkpoints"] = True
        distro = str(rec.launch_metadata.get("distro") or "").strip()
        if distro:
            out["wsl_distro"] = distro
        return out

    def route(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.route if rec is not None else "local"

    def _require_session(self, session_id: str) -> _AcpSession:
        rec = self._sessions.get(session_id)
        if rec is None or not rec.client.alive:
            raise ExternalAgentError(
                f"ACP session {session_id!r} is not running",
                reason="session_not_running",
                session_id=session_id,
            )
        return rec

    def _handle_session_update(self, rec: _AcpSession, params: dict[str, Any]) -> None:
        if params.get("sessionId", rec.remote_session_id) != rec.remote_session_id:
            return
        session_id = rec.session_id
        update = as_mapping(params.get("update"))
        if not update:
            update = params
        kind = str(update.get("sessionUpdate") or "").strip()

        if kind == "config_option_update":
            options = update.get("configOptions")
            if not isinstance(options, list):
                logger.warning(
                    "acp_settings_update_ignored agent=%s session=%s reason=acp_settings_invalid",
                    self.declaration.id,
                    session_id,
                )
                return
            new_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=_public_options(options, rec.launch_metadata),
                editable=True,
            )
            rec.settings = new_state
            cb = (rec.active_turn.on_settings if rec.active_turn else None) or rec.on_settings
            if cb is not None:
                cb(new_state)
            return

        turn = rec.active_turn
        if turn is None:
            return

        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            text = _content_text(as_mapping(update.get("content")))
            if text:
                turn.append_text(
                    "text" if kind == "agent_message_chunk" else "reasoning",
                    text,
                    str(update.get("messageId") or ""),
                )
        elif kind == "notice":
            if turn.on_event:
                turn.on_event({"type": "notice", "turn_id": turn.turn_id, "update": dict(update)})
        elif kind in ("tool_call", "tool_call_update"):
            call_id = str(update.get("toolCallId") or "").strip()
            if not call_id:
                return
            existing: dict[str, Any] = dict(turn.tool_calls.get(call_id) or {"toolCallId": call_id})
            for field_name in ("name", "title", "kind", "status"):
                value = update.get(field_name)
                if isinstance(value, str) and value.strip():
                    if field_name == "status" and existing.get("status") in TERMINAL_TOOL_STATUSES:
                        existing["peer_status"] = update[field_name]
                        continue
                    existing[field_name] = value
            distro = str(
                rec.launch_metadata.get("wsl_distro") or rec.launch_metadata.get("distro") or ""
            ).strip()
            unmapped_error = ""
            for structured_field in ("rawInput", "rawOutput", "content"):
                if structured_field in update and update[structured_field] is not None:
                    try:
                        mapped = self._map_payload_paths_from_agent(
                            update[structured_field], route=rec.route, distro=distro
                        )
                        # ACP: an update replaces a field. The coder's engine sends what is new.
                        adds = coder_provider.first_party(self.declaration)
                        if adds and structured_field == "rawInput" and isinstance(mapped, Mapping):
                            mapped = _deep_merge_dict(
                                dict(as_mapping(existing.get("rawInput"))), mapped
                            )
                        if adds and structured_field == "content" and isinstance(mapped, list):
                            prior = existing.get("content")
                            if (
                                isinstance(prior, list)
                                and existing.get("status") not in TERMINAL_TOOL_STATUSES
                            ):
                                mapped = [*prior, *mapped]
                        existing[structured_field] = mapped
                    except ExternalAgentError as exc:
                        unmapped_error = str(exc)
                        logger.warning(
                            "acp_unmapped_guest_path session=%s call_id=%s field=%s error=%s",
                            session_id,
                            call_id,
                            structured_field,
                            exc,
                        )
            if "locations" in update and update["locations"] is not None:
                try:
                    existing["locations"] = self._map_tool_locations(
                        update["locations"], route=rec.route, distro=distro
                    )
                except ExternalAgentError as exc:
                    unmapped_error = str(exc)
                    logger.warning(
                        "acp_unmapped_guest_path session=%s call_id=%s field=locations error=%s",
                        session_id,
                        call_id,
                        exc,
                    )
            if unmapped_error:
                existing["_unmapped_guest_path_error"] = unmapped_error
            turn.record_tool(existing)
        elif kind == "usage_update":
            # In Code this notification is context occupancy, not provider consumption.
            if not rec.direct_route:
                turn.usage = dict(update)
            if turn.on_event is not None:
                turn.on_event({"type": "usage", "turn_id": turn.turn_id, "usage": dict(update)})
        elif kind in ("plan", "current_mode_update", "available_commands_update"):
            if turn.on_event is not None:
                turn.on_event({"type": kind, "turn_id": turn.turn_id, "update": dict(update)})

    async def _handle_permission_request(
        self, session_id: str, key: int | str, params: dict[str, Any]
    ) -> dict[str, Any]:
        from clio_agent.gact.external_agents.permission_relay import (  # noqa: PLC0415
            select_permission_outcome,
        )

        rec = self._sessions.get(session_id)
        turn = rec.active_turn if rec is not None else None
        if (
            rec is None
            or turn is None
            or turn.cancelled
            or turn.on_permission is None
            or params.get("sessionId", rec.remote_session_id) != rec.remote_session_id
        ):
            return {"outcome": {"outcome": "cancelled"}}
        distro = str(
            rec.launch_metadata.get("wsl_distro") or rec.launch_metadata.get("distro") or ""
        ).strip()
        mapped = dict(params)
        tc = as_mapping(params.get("toolCall"))
        call_id = str(tc.get("toolCallId") or params.get("toolCallId") or "").strip()
        stored = turn.tool_calls.get(call_id) if call_id else None

        # Merge incoming request fields over the previously reported (and already host-mapped)
        # tool call so ID-only permission requests retain their kind, title, locations, and rawInput
        # without ever double-mapping guest paths.
        merged_tc: dict[str, Any] = (
            {k: v for k, v in stored.items() if k != "presentation"} if stored else {}
        )
        if call_id:
            merged_tc["toolCallId"] = call_id
        for scalar_field in ("name", "title", "kind", "status"):
            val = tc.get(scalar_field)
            if val is not None and (not isinstance(val, str) or val.strip()):
                merged_tc[scalar_field] = val

        unmapped_err = str(merged_tc.pop("_unmapped_guest_path_error", "") or "")
        if not unmapped_err and tc:
            try:
                if "locations" in tc and tc["locations"] is not None:
                    merged_tc["locations"] = self._map_tool_locations(
                        tc.get("locations"), route=rec.route, distro=distro
                    )
                for structured_field in ("rawInput", "rawOutput", "content"):
                    if structured_field in tc and tc[structured_field] is not None:
                        mapped_val = self._map_payload_paths_from_agent(
                            tc[structured_field], route=rec.route, distro=distro
                        )
                        if isinstance(mapped_val, Mapping) and isinstance(
                            merged_tc.get(structured_field), Mapping
                        ):
                            merged_tc[structured_field] = _deep_merge_dict(
                                dict(merged_tc[structured_field]), mapped_val
                            )
                        else:
                            merged_tc[structured_field] = mapped_val
            except ExternalAgentError as exc:
                unmapped_err = str(exc)

        # A permission can name the requested access rather than the operation.
        # Keep its raw title for the gate, not as a rename of the same tool call.
        operation = dict(merged_tc)
        if (
            stored
            and stored.get("title")
            and all(stored.get(key) == merged_tc.get(key) for key in ("name", "kind"))
        ):
            operation["title"] = stored["title"]

        def _record_declined(reason_code: str, notice_text: str) -> None:
            if not call_id:
                return
            entry = {**turn.tool_calls.get(call_id, {}), **operation}
            entry["toolCallId"] = call_id
            entry["status"] = "denied"
            entry["error"] = notice_text
            entry["declined_reason"] = reason_code
            turn.record_tool(entry)

        if unmapped_err:
            logger.warning(
                "acp_permission_declined_unmapped_guest_path session=%s call_id=%s error=%s",
                session_id,
                call_id,
                unmapped_err,
            )
            notice = (
                "Declined external tool call because a guest path could not be translated "
                f"to a host path: {unmapped_err}"
            )
            _record_declined("unmapped_guest_path", notice)
            if turn.on_event is not None:
                kind_name = str(merged_tc.get("kind") or "other").strip().lower() or "other"
                turn.on_event(
                    {
                        "type": "permission_declined",
                        "turn_id": turn.turn_id,
                        "tool_call_id": call_id,
                        "tool_name": f"external_{kind_name}",
                        "title": str(merged_tc.get("title") or kind_name),
                        "reason": "unmapped_guest_path",
                        "message": notice,
                    }
                )
            return select_permission_outcome(params, action="deny")

        if merged_tc:
            mapped["toolCall"] = {**merged_tc, "tool_title": operation.get("title")}
            if call_id:
                turn.record_tool(operation)
        withdrawn = turn.approvals[key] = threading.Event()
        try:
            with peer_approval_scope(withdrawn):
                raw_outcome = await turn.on_permission(session_id, mapped)
        finally:
            turn.approvals.pop(key, None)
        if rec.active_turn is not turn or turn.cancelled or withdrawn.is_set():
            return {"outcome": {"outcome": "cancelled"}}
        if isinstance(raw_outcome, Mapping):
            outcome_out = dict(raw_outcome)
            declined = outcome_out.pop("_clio_declined", None)
            if isinstance(declined, Mapping):
                _record_declined(
                    str(declined.get("reason") or "permission_declined"),
                    str(declined.get("message") or "Permission declined"),
                )
            return outcome_out
        return raw_outcome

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
        rec = self._require_session(session_id)
        async with rec.turn_lock:
            turn = _ActiveTurn(
                turn_id=turn_id,
                on_event=on_event,
                on_settings=on_settings,
                on_permission=on_permission,
            )
            rec.active_turn = turn
            asked: asyncio.Task[Any] | None = None
            try:
                hooks = as_mapping(rec.launch_metadata.get("hooks"))
                if on_event and hooks.get("reason"):
                    on_event({"type": "hook", "update": {"reason": hooks["reason"]}})
                turn.next_prompts.append(prompt)
                while True:
                    # A task of its own: cancelling this turn must not forget the request,
                    # whose answer says that the program stopped.
                    asked = asyncio.create_task(
                        rec.client.request(
                            "session/prompt",
                            {
                                "sessionId": rec.remote_session_id,
                                "prompt": [{"type": "text", "text": turn.next_prompts.pop(0)}],
                            },
                            timeout=_PROMPT_TIMEOUT_S,
                        )
                    )
                    result = as_mapping(await asyncio.shield(asked))
                    # Only replay explicitly dropped, committed mail. An ambiguous
                    # transport failure must never submit the same edit twice.
                    async with rec.steer_lock:
                        if turn.steer_result is not None and result.get("stopReason") == "end_turn":
                            result, turn.steer_result = turn.steer_result, None
                        if rec.direct_route and (usage := as_mapping(result.get("usage"))):
                            turn.usage = {
                                **(turn.usage or {}),
                                "billing": rec.direct_route["billing"],
                                "model_id": rec.direct_route["model_id"],
                                "provider_id": rec.direct_route["provider_id"],
                            }
                            for name, value in usage.items():
                                if type(value) is int and value >= 0:
                                    turn.usage[name] = turn.usage.get(name, 0) + value
                        if (
                            turn.cancelled
                            or result.get("stopReason") != "end_turn"
                            or not turn.next_prompts
                        ):
                            rec.active_turn = None
                            break
            except asyncio.CancelledError:
                turn.cancel()
                rec.retire_questions()
                stopped = await self._cancel_prompt(rec, asked)
                if stopped is None:
                    return self._build_outcome(turn, status="cancelled", stop_reason="cancelled")
                result = stopped
            except ExternalAgentError as exc:
                if exc.reason == "rpc_timeout":
                    await self._stop_worker_if_current(rec)
                return self._build_outcome(
                    turn,
                    status="cancelled" if turn.cancelled else "failed",
                    stop_reason="cancelled" if turn.cancelled else exc.reason,
                    error=None if turn.cancelled else exc.to_error_dict(),
                )
            finally:
                turn.close_approvals()
                rec.retire_questions()
                rec.active_turn = None

            stop_reason = str(result.get("stopReason") or "").strip()
            if turn.cancelled or stop_reason == "cancelled":
                status: ExternalAgentTurnStatus = "cancelled"
                stop_reason = "cancelled"
                err = None
            elif not stop_reason:
                status = "failed"
                stop_reason = "missing_stop_reason"
                err = {
                    "error": "acp_missing_stop_reason",
                    "message": "ACP session/prompt returned no stopReason",
                    "recoverable": True,
                }
            elif stop_reason == "end_turn":
                status = "completed"
                err = None
            elif stop_reason == "refusal":
                status = "failed"
                err = {
                    "error": "agent_refusal",
                    "message": "External agent refused the request",
                    "recoverable": True,
                }
            elif stop_reason in ("max_tokens", "max_turn_requests"):
                status = "failed"
                err = {
                    "error": f"acp_{stop_reason}",
                    "message": f"External agent stopped before completing the turn ({stop_reason})",
                    "recoverable": True,
                }
            else:
                status = "failed"
                err = {
                    "error": f"acp_{stop_reason}",
                    "message": f"External agent ended with non-terminal stopReason {stop_reason!r}",
                    "recoverable": True,
                }
            return self._build_outcome(
                turn,
                status=status,
                stop_reason=stop_reason,
                error=err,
                raw=dict(result),
            )

    async def _cancel_prompt(
        self, rec: _AcpSession, asked: asyncio.Task[Any] | None
    ) -> Mapping[str, Any] | None:
        """Have the program stop its work on a prompt, and give it the time to do so.

        A program that works for someone else has work to stop elsewhere, and only it can. One
        that answers stays for the next prompt, as the protocol means it to; one that does
        not answer in time has its input closed, and is terminated if it does not end on that.

        Returns:
            The program's answer to the prompt, or ``None`` when it was stopped without one.
        """
        answered = False
        try:
            if asked is None:
                answered = True
                return None
            if not asked.done():
                with contextlib.suppress(ExternalAgentError):
                    await rec.client.notify("session/cancel", {"sessionId": rec.remote_session_id})
                await asyncio.wait({asked}, timeout=_CANCEL_ANSWER_S)
            if asked.done() and not asked.cancelled() and asked.exception() is None:
                answered = True
                return as_mapping(asked.result())
            if not asked.done():
                logger.warning(
                    "acp_cancel_unanswered agent=%s session=%s waited_s=%s",
                    self.declaration.id,
                    rec.session_id,
                    _CANCEL_ANSWER_S,
                )
                await rec.client.end_input(_CANCEL_EXIT_S)
            return None
        finally:
            if not answered:
                await self._stop_worker_if_current(rec)
                if asked is not None:
                    asked.cancel()
                    await asyncio.wait({asked})

    def _build_outcome(
        self,
        turn: _ActiveTurn,
        *,
        status: ExternalAgentTurnStatus,
        stop_reason: str,
        error: dict[str, Any] | None = None,
        raw: dict[str, Any] | None = None,
    ) -> ExternalAgentTurnOutcome:
        parts: list[dict[str, Any]] = []
        for call in list(turn.tool_calls.values()):
            if call.get("status") not in TERMINAL_TOOL_STATUSES:
                turn.record_tool(
                    {
                        **call,
                        "status": "cancelled" if status == "cancelled" else "interrupted",
                        "error": f"Agent stopped without a tool result ({stop_reason})",
                    }
                )
        for item in turn.timeline:
            if item["type"] == "tool":
                call = turn.tool_calls[item["tool_call_id"]]
                parts.append(
                    {
                        **item,
                        "tool_name": call.get("name")
                        or call.get("title")
                        or call.get("kind")
                        or "tool",
                        "status": call.get("status") or "pending",
                        "presentation": call["presentation"],
                        **{
                            k: call[k]
                            for k in ("error", "declined_reason", "duration_ms")
                            if k in call
                        },
                    }
                )
            else:
                parts.append({"type": item["type"], "text": "".join(item["chunks"])})
        reply = "\n\n".join(part["text"] for part in parts if part["type"] == "text")
        return ExternalAgentTurnOutcome(
            status=status,
            stop_reason=stop_reason,
            reply_text=reply,
            parts=tuple(parts),
            tool_calls=tuple(turn.tool_calls.values()),
            error=error,
            usage=turn.usage,
            raw=raw,
        )

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        rec = self._require_session(session_id)
        turn = rec.active_turn
        async with rec.steer_lock:
            if turn is None or turn is not rec.active_turn or turn.cancelled:
                return {"accepted": False, "reason": "no_active_turn"}
            if not rec.steering:
                return {"accepted": False, "reason": "steering_unsupported"}
            return await self._send_steer(rec, text, uuid4().hex)

    def require_file_rewind(self, session_id: str) -> _AcpSession:
        """Check the live peer, not the capabilities saved by a previous connection."""
        rec = self._require_session(session_id)
        if coder_provider.first_party(self.declaration) and not (
            rec.launch_metadata.get("checkpoints")
            and rec.launch_metadata.get("idempotent_recovery")
        ):
            guidance = (
                "Keep the original WSL2 guest, worktree and pending recovery. Save newer edits "
                "separately and ask your administrator to update Code in that guest before retrying."
                if rec.route == "wsl2"
                else "Update clio-coder and reconnect to this session before retrying."
            )
            raise ExternalAgentError(
                f"This Code runtime cannot safely retry file recovery. {guidance}",
                reason="checkpoint_peer_incompatible",
            )
        return rec

    async def prepare_rewind(self, session_id: str) -> dict[str, Any]:
        """Obtain the peer's rollback checkpoint before the host records an intent."""
        rec = self.require_file_rewind(session_id)
        if not rec.launch_metadata.get("checkpoints") or rec.turn_lock.locked():
            raise ExternalAgentError("Cannot capture a checkpoint", reason="checkpoint_busy")
        async with rec.turn_lock:
            point = as_mapping(
                await rec.client.request(
                    "_session/prepare_rewind",
                    {"sessionId": rec.remote_session_id},
                    timeout=_SESSION_TIMEOUT_S,
                )
            )
            if not point.get("id") or point.get("files") is not True:
                raise ExternalAgentError("No recovery checkpoint", reason="checkpoint_missing")
            return dict(point)

    async def rewind(
        self,
        session_id: str,
        point: Mapping[str, Any],
        mode: str,
        *,
        before: str = "",
        recovering: bool = False,
    ) -> dict[str, Any]:
        """Ask the connected peer to restore a checkpoint it previously returned."""
        rec = (
            self.require_file_rewind(session_id)
            if mode in ("files", "paired")
            else self._require_session(session_id)
        )
        if not rec.launch_metadata.get("checkpoints"):
            raise ExternalAgentError("Peer has no checkpoints", reason="rewind_unsupported")
        if rec.turn_lock.locked():
            raise ExternalAgentError("A turn is active", reason="checkpoint_busy")
        async with rec.turn_lock:
            try:
                result = as_mapping(
                    await rec.client.request(
                        "_session/rewind",
                        {
                            "sessionId": rec.remote_session_id,
                            "mode": mode,
                            "before": before,
                            "checkpoint": dict(point),
                            **({"recovering": True} if recovering else {}),
                        },
                        timeout=_SESSION_TIMEOUT_S,
                    )
                )
                remote = str(result.get("sessionId") or "")
                if not remote or (mode == "files") != (remote == rec.remote_session_id):
                    raise ExternalAgentError(
                        "Invalid rewind identity", reason="rewind_identity_mismatch"
                    )
                if mode != "files":
                    _settings_result(result, nullable_options=True)
                    rec.settings = replace_settings_state(
                        protocol="acp",
                        agent_id=self.declaration.id,
                        session_id=session_id,
                        raw_options=_public_options(
                            result.get("configOptions"), rec.launch_metadata
                        ),
                        editable=True,
                    )
                rec.remote_session_id = remote
                return {"remote_session_id": remote, "archive": result.get("archive")}
            except (ExternalAgentError, asyncio.CancelledError):
                # A failed load can leave the engine on the candidate instead of the old session.
                await self._stop_worker_if_current(rec)
                raise

    async def steer_mail(
        self, session_id: str, turn_id: str, text: str, input_id: str, commit: Callable[[], str]
    ) -> dict[str, Any] | None:
        """Leave mail queued unless the exact turn can take it at the Core boundary."""
        rec = self._sessions.get(session_id)
        if not rec or not rec.steering:
            return None
        async with rec.steer_lock:
            turn = rec.active_turn
            if not turn or turn.turn_id != turn_id or turn.cancelled or not rec.client.alive:
                return None
            if await asyncio.to_thread(commit) != "committed":
                return None
            if rec.active_turn is not turn or turn.cancelled:
                return {"accepted": False, "reason": "turn_ended"}
            receipt = await self._send_steer(rec, text, input_id)
            if receipt.get("reason") == "turn_ended" and not turn.cancelled:
                turn.next_prompts.append(text)
                return {"accepted": True, "delivery": "next_prompt"}
            return receipt

    async def _send_steer(self, rec: _AcpSession, text: str, input_id: str) -> dict[str, Any]:
        try:
            res = await rec.client.request(
                "_session/steering",
                {
                    "sessionId": rec.remote_session_id,
                    "prompt": [{"type": "text", "text": text}],
                    "_meta": {"steering": {"idleBehavior": "promptRequired", "inputId": input_id}},
                },
                timeout=_PROMPT_TIMEOUT_S,
            )
            result = as_mapping(res)
            delivery = {
                "injected": "absorbed",
                "promptRequired": "turn_ended",
                "startedNewTurn": "next_turn",
            }.get(str(result.get("outcome")))
            if delivery in ("absorbed", "next_turn", "own_turn"):
                if delivery == "next_turn" and rec.active_turn and result.get("stopReason"):
                    rec.active_turn.steer_result = result
                return {"accepted": True, "delivery": delivery, "result": res}
            return {"accepted": False, "reason": delivery or "steering_unconfirmed", "result": res}
        except ExternalAgentError as exc:
            return {"accepted": False, "reason": exc.reason, "message": str(exc)}

    async def cancel(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None or not rec.client.alive:
            return {"cancelled": False, "reason": "session_not_running"}
        if rec.active_turn is None:
            return {"cancelled": False, "reason": "no_active_turn"}
        rec.active_turn.cancel()
        rec.retire_questions()
        try:
            await rec.client.notify("session/cancel", {"sessionId": rec.remote_session_id})
            if rec.route == "wsl2" and coder_provider.first_party(self.declaration):
                await self._stop_worker_if_current(rec)
        except ExternalAgentError as exc:
            await self._stop_worker_if_current(rec)
            return {"cancelled": False, "reason": exc.reason, "message": str(exc)}
        return {"cancelled": True, "session_id": session_id}

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        rec = self._sessions.get(session_id)
        if rec is None:
            return ExternalAgentSettingsState(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                settings=(),
                editable=False,
            )
        return rec.settings

    def _check_settings_session(self, rec: _AcpSession, remote_id: str) -> None:
        if self._sessions.get(rec.session_id) is not rec or rec.remote_session_id != remote_id:
            raise ExternalAgentError(
                "The ACP session changed while applying the setting.",
                reason="external_agent_session_changed",
                session_id=rec.session_id,
            )

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        rec = self._require_session(session_id)
        remote_id = rec.remote_session_id
        # Replies replace the entire list, even when edits target different options.
        async with rec.settings_lock:
            self._check_settings_session(rec, remote_id)
            return await self._set_setting(rec, config_id, value)

    async def _set_setting(
        self, rec: _AcpSession, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        session_id = rec.session_id
        before = rec.settings
        setting, clean_value = validate_setting_value(before, config_id, value)
        params: dict[str, Any] = {
            "sessionId": rec.remote_session_id,
            "configId": config_id,
            "value": clean_value,
        }
        if setting.type == "boolean":
            params["type"] = "boolean"
        reply = await rec.client.request(
            "session/set_config_option", params, timeout=_CONFIG_TIMEOUT_S
        )
        self._check_settings_session(rec, params["sessionId"])
        result = _settings_result(reply, nullable_options=False)
        if "configOptions" in result:
            new_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=_public_options(result["configOptions"], rec.launch_metadata),
                editable=True,
            )
        else:
            # Agent accepted the change without returning the full list; reflect it locally.
            updated = [
                {**item.to_dict(), "currentValue": clean_value}
                if item.id == config_id
                else item.to_dict()
                for item in rec.settings.settings
            ]
            new_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=updated,
                editable=True,
            )
        # Some peers send the same snapshot as a config_option_update before replying.
        if rec.settings is not before and rec.settings.settings == new_state.settings:
            return rec.settings
        rec.settings = new_state
        cb = (rec.active_turn.on_settings if rec.active_turn else None) or rec.on_settings
        if cb is not None:
            cb(new_state)
        return new_state

    async def _stop_worker_if_current(self, rec: _AcpSession) -> None:
        """A reconnect during peer I/O can reuse both session IDs with a new worker."""
        if self._sessions.get(rec.session_id) is rec:
            await self.stop_worker(rec.session_id)

    async def _close_record_client(self, rec: _AcpSession, *, fast: bool) -> None:
        key = id(rec)
        _, count = self._closing_sessions.get(key, (rec, 0))
        self._closing_sessions[key] = (rec, count + 1)
        try:
            await rec.client.aclose(fast=fast)
        finally:
            current = self._closing_sessions.get(key)
            if current is not None:
                if current[1] <= 1:
                    self._closing_sessions.pop(key, None)
                else:
                    self._closing_sessions[key] = (current[0], current[1] - 1)

    async def stop_worker(self, session_id: str, *, fast: bool = False) -> None:
        """Stop the live ACP worker process while preserving resumable session state."""
        rec = self._sessions.pop(session_id, None)
        if rec is None:
            return
        await self._close_record_client(rec, fast=fast)

    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
        fast: bool = False,
    ) -> None:
        rec = self._sessions.pop(session_id, None)
        if rec is not None:
            await self._close_record_client(rec, fast=fast)
        if not cleanup_home:
            return
        launcher = self._get_launcher()
        if launcher is None:
            return
        resolved_home = (rec.instance_home if rec is not None else "") or instance_home
        meta_map = metadata if isinstance(metadata, Mapping) else {}
        route = (rec.route if rec is not None else "") or str(meta_map.get("route") or "")
        distro = str(
            (rec.launch_metadata.get("wsl_distro") or rec.launch_metadata.get("distro") or "")
            if rec is not None
            else (meta_map.get("wsl_distro") or meta_map.get("distro") or "")
        ).strip()

        def _cleanup() -> None:
            with self._session_fs_lock(session_id):
                try:
                    launcher.cleanup_session(
                        session_id,
                        instance_home=resolved_home,
                        route=route,
                        distro=distro,
                    )
                except TypeError:
                    launcher.cleanup_session(session_id, instance_home=resolved_home)

        with contextlib.suppress(Exception):
            await join_off_loop(_cleanup)

    async def aclose(self, *, fast: bool = False) -> None:
        """Stop all live ACP workers without deleting resumable session homes.

        Preserving the agent home keeps persisted ``remote_session_id`` values resumable via
        ``session/load`` after a restart. Explicit session deletion calls
        :meth:`close_session` with ``cleanup_home=True``.
        """
        await join_cleanup(self._aclose_workers(fast=fast))

    async def _aclose_workers(self, *, fast: bool) -> None:
        records_by_id: dict[int, _AcpSession] = {}
        for sid in list(self._sessions):
            rec = self._sessions.pop(sid, None)
            if rec is not None:
                records_by_id[id(rec)] = rec
        for key, (rec, _) in list(self._closing_sessions.items()):
            records_by_id.setdefault(key, rec)
        records = list(records_by_id.values())
        if not records:
            return
        results = await asyncio.gather(
            *(self._close_record_client(rec, fast=fast) for rec in records),
            return_exceptions=True,
        )
        errors: list[BaseException] = []
        cancelled: asyncio.CancelledError | None = None
        for rec, result in zip(records, results, strict=True):
            if isinstance(result, BaseException):
                real, cancel_exc = split_cleanup_exceptions(result)
                for err in real:
                    logger.exception(
                        "acp_worker_close_failed agent_id=%s session_id=%s",
                        self.id,
                        rec.session_id,
                        exc_info=(type(err), err, err.__traceback__),
                    )
                    errors.append(err)
                if cancelled is None and cancel_exc is not None:
                    cancelled = cancel_exc
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                f"ACP agent {self.id} failed to close {len(errors)} worker(s)",
                errors,
            )
        if cancelled is not None:
            raise cancelled
