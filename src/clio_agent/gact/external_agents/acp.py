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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent.gact.external_agents.jsonrpc import JsonRpcClient
from clio_agent.gact.external_agents.settings import (
    replace_settings_state,
    validate_setting_value,
)
from clio_agent.gact.external_agents.tool_presentation import present_external_tool_call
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
)

logger = logging.getLogger(__name__)

_INIT_TIMEOUT_S = 30.0
_SESSION_TIMEOUT_S = 30.0
_CONFIG_TIMEOUT_S = 20.0
_PROMPT_TIMEOUT_S = 3600.0
_CLIO_VERSION = "0.9.5"


def _current_platform_name() -> str:
    sys_name = std_platform.system().strip().lower()
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows" or sys.platform == "win32":
        return "windows"
    return "linux"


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
        mod = importlib.import_module(declaration.launcher_module)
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
    text_chunks: list[str] = field(default_factory=list)
    thought_chunks: list[str] = field(default_factory=list)
    tool_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_order: list[str] = field(default_factory=list)
    usage: dict[str, Any] | None = None
    cancelled: bool = False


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
    route: str = "local"
    launch_metadata: dict[str, Any] = field(default_factory=dict)
    on_settings: SettingsCallback | None = None
    active_turn: _ActiveTurn | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class AcpExternalAgent(ExternalAgent):
    """External agent speaking ACP v1 over stdio JSON-RPC."""

    protocol = "acp"

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        super().__init__(declaration)
        self._sessions: dict[str, _AcpSession] = {}
        self._launcher: ExternalAgentLauncher | None = None
        self._launcher_loaded = False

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
                    return coerce_availability(await asyncio.to_thread(launcher.check_availability))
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
        cmd = self.declaration.command.strip()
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
        return ExternalAgentAvailability(
            available=True, route="local", details={"binary": resolved}
        )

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
                "configOptions": {
                    "boolean": {},
                }
            }
        }
        if self.declaration.client_capabilities:
            client_caps = _deep_merge_dict(client_caps, self.declaration.client_capabilities)
        return {
            "protocolVersion": 1,
            "clientCapabilities": client_caps,
            "clientInfo": {
                "name": "clio",
                "version": _CLIO_VERSION,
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
        env = {**os.environ, **self.declaration.env}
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
        if existing is not None and existing.client.alive:
            if on_settings is not None:
                existing.on_settings = on_settings
            return existing.settings
        if existing is not None:
            # Keep fx-home intact so a restarted worker can resume via session/load.
            await self.stop_worker(session_id)

        plan = await asyncio.to_thread(
            self._build_launch_plan,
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

        async def _on_notification(method: str, params: dict[str, Any]) -> None:
            if method == "session/update":
                self._handle_session_update(session_id, params)

        async def _on_request(method: str, params: dict[str, Any]) -> Any:
            if method == "session/request_permission":
                return await self._handle_permission_request(session_id, params)
            raise ExternalAgentError(
                f"ACP client method not supported: {method}",
                reason="method_not_supported",
                method=method,
            )

        write_roots = [p for p in (plan.cwd or cwd, instance_home, *plan.extra_write_roots) if p]
        client: JsonRpcClient | None = None
        try:
            client = await JsonRpcClient.spawn(
                plan.argv,
                cwd=plan.cwd or cwd,
                env=plan.env,
                write_roots=write_roots,
                confine=not plan.confined_by_launcher,
                confinement_mechanism=plan.confinement_mechanism,
                on_notification=_on_notification,
                on_request=_on_request,
                label=f"acp:{self.declaration.id}:{session_id[:8]}",
            )
            init_res = as_mapping(
                await client.request(
                    "initialize", self._initialize_params(), timeout=_INIT_TIMEOUT_S
                )
            )
            agent_caps = dict(as_mapping(init_res.get("agentCapabilities")))
            mcp_caps = as_mapping(agent_caps.get("mcpCapabilities"))
            http_mcp_supported = bool(mcp_caps.get("http"))
            sse_mcp_supported = bool(mcp_caps.get("sse"))
            filtered_mcp: list[dict[str, Any]] = []
            for server in plan.mcp_servers:
                server_type = str(server.get("type") or "stdio").strip().lower()
                server_name = str(server.get("name") or "")
                if server_type == "http":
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
                    session_res = as_mapping(
                        await client.request(
                            "session/load",
                            load_params,
                            timeout=_SESSION_TIMEOUT_S,
                        )
                    )
                except ExternalAgentError as exc:
                    raise ExternalAgentError(
                        f"Failed to resume ACP session {resume_remote_id!r}: {exc}",
                        reason="acp_session_resume_failed",
                        agent_id=self.declaration.id,
                        remote_session_id=resume_remote_id,
                        cause_reason=exc.reason,
                    ) from exc
                remote_id = str(session_res.get("sessionId") or resume_remote_id)
            else:
                new_params: dict[str, Any] = {
                    "cwd": plan.agent_cwd,
                    "mcpServers": filtered_mcp,
                    **session_meta,
                }
                session_res = as_mapping(
                    await client.request(
                        "session/new",
                        new_params,
                        timeout=_SESSION_TIMEOUT_S,
                    )
                )
                remote_id = str(session_res.get("sessionId") or "").strip()
                if not remote_id:
                    raise ExternalAgentError(
                        "ACP session/new returned no sessionId",
                        reason="acp_missing_session_id",
                    )

            settings_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=session_res.get("configOptions"),
                editable=True,
            )
        except Exception as exc:
            if client is not None:
                await client.aclose()
            if not resume_remote_id:
                launcher = self._get_launcher()
                if launcher is not None:
                    cleanup_distro = str(
                        plan.metadata.get("wsl_distro") or plan.metadata.get("distro") or ""
                    ).strip()

                    def _cleanup_failed_start() -> None:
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
                        await asyncio.to_thread(_cleanup_failed_start)
                    except Exception as cleanup_exc:  # noqa: BLE001
                        logger.warning(
                            "acp_failed_start_home_cleanup_error session=%s error=%s",
                            session_id,
                            cleanup_exc,
                        )
                        if isinstance(exc, ExternalAgentError):
                            exc.details["cleanup_error"] = str(cleanup_exc)
            raise

        record = _AcpSession(
            session_id=session_id,
            remote_session_id=remote_id,
            client=client,
            cwd=cwd,
            agent_cwd=plan.agent_cwd,
            instance_home=instance_home,
            agent_capabilities=agent_caps,
            settings=settings_state,
            route=plan.route,
            launch_metadata=dict(plan.metadata),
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

    def _handle_session_update(self, session_id: str, params: dict[str, Any]) -> None:
        rec = self._sessions.get(session_id)
        if rec is None:
            return
        update = as_mapping(params.get("update"))
        if not update:
            update = params
        kind = str(update.get("sessionUpdate") or "").strip()

        if kind == "config_option_update":
            new_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=update.get("configOptions"),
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

        if kind == "agent_message_chunk":
            content = as_mapping(update.get("content"))
            text = str(content.get("text") or "")
            if text:
                turn.text_chunks.append(text)
                if turn.on_event is not None:
                    turn.on_event(
                        {
                            "type": "text_delta",
                            "turn_id": turn.turn_id,
                            "text": text,
                        }
                    )
        elif kind == "agent_thought_chunk":
            content = as_mapping(update.get("content"))
            text = str(content.get("text") or "")
            if text:
                turn.thought_chunks.append(text)
                if turn.on_event is not None:
                    turn.on_event(
                        {
                            "type": "thought_delta",
                            "turn_id": turn.turn_id,
                            "text": text,
                        }
                    )
        elif kind in ("tool_call", "tool_call_update"):
            call_id = str(update.get("toolCallId") or "").strip()
            if not call_id:
                return
            existing: dict[str, Any] = dict(turn.tool_calls.get(call_id) or {"toolCallId": call_id})
            already_declined = existing.get("status") == "denied" and bool(
                existing.get("declined_reason")
            )
            for field_name in ("title", "kind", "status"):
                if field_name in update and update[field_name] is not None:
                    if field_name == "status" and already_declined:
                        existing["peer_status"] = update[field_name]
                        continue
                    existing[field_name] = update[field_name]
            distro = str(
                rec.launch_metadata.get("wsl_distro") or rec.launch_metadata.get("distro") or ""
            ).strip()
            unmapped_error = ""
            for structured_field in ("rawInput", "rawOutput", "content"):
                if structured_field in update and update[structured_field] is not None:
                    try:
                        existing[structured_field] = self._map_payload_paths_from_agent(
                            update[structured_field], route=rec.route, distro=distro
                        )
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
            if call_id not in turn.tool_calls:
                turn.tool_order.append(call_id)
            presentation = present_external_tool_call(existing)
            existing["presentation"] = presentation
            turn.tool_calls[call_id] = existing
            if turn.on_event is not None:
                turn.on_event(
                    {
                        "type": "tool_call",
                        "turn_id": turn.turn_id,
                        "tool_call": existing,
                        "presentation": presentation,
                    }
                )
        elif kind == "usage_update":
            turn.usage = dict(update)
            if turn.on_event is not None:
                turn.on_event({"type": "usage", "turn_id": turn.turn_id, "usage": dict(update)})
        elif kind in ("plan", "current_mode_update", "available_commands_update"):
            if turn.on_event is not None:
                turn.on_event({"type": kind, "turn_id": turn.turn_id, "update": dict(update)})

    async def _handle_permission_request(
        self, session_id: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        from clio_agent.gact.external_agents.permission_relay import (  # noqa: PLC0415
            select_permission_outcome,
        )

        rec = self._sessions.get(session_id)
        turn = rec.active_turn if rec is not None else None
        if rec is None or turn is None or turn.on_permission is None:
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
        if call_id and not merged_tc.get("toolCallId"):
            merged_tc["toolCallId"] = call_id
        for scalar_field in ("toolCallId", "title", "kind", "status"):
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

        def _record_declined(reason_code: str, notice_text: str) -> None:
            if not call_id:
                return
            entry: dict[str, Any] = dict(
                turn.tool_calls.get(call_id) or merged_tc or {"toolCallId": call_id}
            )
            entry["toolCallId"] = call_id
            entry["status"] = "denied"
            entry["error"] = notice_text
            entry["declined_reason"] = reason_code
            entry["presentation"] = present_external_tool_call(entry)
            if call_id not in turn.tool_calls:
                turn.tool_order.append(call_id)
            turn.tool_calls[call_id] = entry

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
            mapped["toolCall"] = merged_tc
        raw_outcome = await turn.on_permission(session_id, mapped)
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
            try:
                result = as_mapping(
                    await rec.client.request(
                        "session/prompt",
                        {
                            "sessionId": rec.remote_session_id,
                            "prompt": [{"type": "text", "text": prompt}],
                        },
                        timeout=_PROMPT_TIMEOUT_S,
                    )
                )
            except asyncio.CancelledError:
                turn.cancelled = True
                with contextlib.suppress(Exception):
                    await rec.client.notify("session/cancel", {"sessionId": rec.remote_session_id})
                return self._build_outcome(turn, status="cancelled", stop_reason="cancelled")
            except ExternalAgentError as exc:
                return self._build_outcome(
                    turn,
                    status="cancelled" if turn.cancelled else "failed",
                    stop_reason="cancelled" if turn.cancelled else exc.reason,
                    error=None if turn.cancelled else exc.to_error_dict(),
                )
            finally:
                rec.active_turn = None

            stop_reason = str(result.get("stopReason") or "").strip()
            if turn.cancelled or stop_reason == "cancelled":
                status: ExternalAgentTurnStatus = "cancelled"
                stop_reason = stop_reason or "cancelled"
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

    def _build_outcome(
        self,
        turn: _ActiveTurn,
        *,
        status: ExternalAgentTurnStatus,
        stop_reason: str,
        error: dict[str, Any] | None = None,
        raw: dict[str, Any] | None = None,
    ) -> ExternalAgentTurnOutcome:
        reply = "".join(turn.text_chunks)
        thought = "".join(turn.thought_chunks)
        parts: list[dict[str, Any]] = []
        if thought:
            parts.append({"type": "reasoning", "text": thought})
        ordered_tools = [turn.tool_calls[cid] for cid in turn.tool_order if cid in turn.tool_calls]
        for tc in ordered_tools:
            parts.append(
                {
                    "type": "tool",
                    "tool_call_id": tc.get("toolCallId", ""),
                    "tool_name": tc.get("title") or tc.get("kind") or "tool",
                    "status": tc.get("status") or "completed",
                    "presentation": tc.get("presentation"),
                    **({"error": str(tc["error"])} if tc.get("error") else {}),
                    **(
                        {"declined_reason": str(tc["declined_reason"])}
                        if tc.get("declined_reason")
                        else {}
                    ),
                }
            )
        if reply:
            parts.append({"type": "text", "text": reply})
        return ExternalAgentTurnOutcome(
            status=status,
            stop_reason=stop_reason,
            reply_text=reply,
            parts=tuple(parts),
            tool_calls=tuple(ordered_tools),
            error=error,
            usage=turn.usage,
            raw=raw,
        )

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        rec = self._require_session(session_id)
        if rec.active_turn is None:
            return {"accepted": False, "reason": "no_active_turn"}
        try:
            res = await rec.client.request(
                "session/steer",
                {
                    "sessionId": rec.remote_session_id,
                    "prompt": [{"type": "text", "text": text}],
                },
                timeout=_CONFIG_TIMEOUT_S,
            )
            return {"accepted": True, "result": res}
        except ExternalAgentError as exc:
            return {"accepted": False, "reason": exc.reason, "message": str(exc)}

    async def cancel(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None or not rec.client.alive:
            return {"cancelled": False, "reason": "session_not_running"}
        if rec.active_turn is not None:
            rec.active_turn.cancelled = True
        with contextlib.suppress(ExternalAgentError):
            await rec.client.notify("session/cancel", {"sessionId": rec.remote_session_id})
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

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        rec = self._require_session(session_id)
        setting, clean_value = validate_setting_value(rec.settings, config_id, value)
        params: dict[str, Any] = {
            "sessionId": rec.remote_session_id,
            "configId": config_id,
            "value": clean_value,
        }
        if setting.type == "boolean":
            params["type"] = "boolean"
        result = as_mapping(
            await rec.client.request("session/set_config_option", params, timeout=_CONFIG_TIMEOUT_S)
        )
        raw_options = result.get("configOptions")
        if raw_options is not None:
            new_state = replace_settings_state(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                raw_options=raw_options,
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
        rec.settings = new_state
        cb = (rec.active_turn.on_settings if rec.active_turn else None) or rec.on_settings
        if cb is not None:
            cb(new_state)
        return new_state

    async def stop_worker(self, session_id: str) -> None:
        """Stop the live ACP worker process while preserving resumable session state."""
        rec = self._sessions.pop(session_id, None)
        if rec is None:
            return
        await rec.client.aclose()

    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        rec = self._sessions.pop(session_id, None)
        if rec is not None:
            await rec.client.aclose()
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
            await asyncio.to_thread(_cleanup)

    async def aclose(self) -> None:
        """Stop all live ACP workers on routine service shutdown without deleting homes.

        Preserving ``fx-home`` keeps persisted ``remote_session_id`` values resumable via
        ``session/load`` after a restart. Explicit session deletion calls
        :meth:`close_session` with ``cleanup_home=True``.
        """
        for sid in list(self._sessions):
            await self.stop_worker(sid)
