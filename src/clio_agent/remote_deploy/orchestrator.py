"""Site-agnostic orchestrator that deploys an ephemeral CLIO agent via ``clio-relay`` + JARVIS.

Lifecycle:
1. Inspect the target site via ``clio-relay`` (resource-graph defaults, hostname,
   workspace, and remote ``clio-agent`` Python interpreter) — never hardcoding any
   site name or path.
2. Validate placement for all requested providers (inference + data) via
   :func:`clio_agent.grants.plan_placement` (fails closed on policy denial).
3. Obtain ONE unified user grant approval via :class:`IssuerStreamHub` (or reuse
   an explicit pre-approved ``grant_id`` from ``POST /v1/auth/grants/approve``).
4. Open the bidirectional ``clio.issuer.v1`` relay stream (``clio-relay stream``)
   bound to the local GACT WebSocket ``/v1/auth/grants/issuer/stream``.
5. Stage the bundled ``clio_remote`` JARVIS repository onto the site and register
   ``clio_remote.clio_agent`` via ``clio-relay`` ``packages(op="add")``.
6. Register a single-use RAM bootstrap bundle (grant + ephemeral leaf key +
   per-deployment GACT bearer token) on :class:`IssuerStreamHub` — zero secret
   files are staged to ``$HOME`` or login-node disk.
7. Launch ``clio_remote.clio_agent`` via ``clio-relay`` ``serve`` (pilot-sized
   1-node service), verify ``/v1/health`` through the forwarded loopback port,
   and expose ``run_remote_turn`` + ``stop_deployment``.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import posixpath
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent.grants import (
    GrantError,
    PlacementRequest,
    RevokeGrantRequest,
    default_provider_catalog,
    get_issuer_stream_hub,
    get_local_issuer,
    plan_issuer_placement,
)

logger = logging.getLogger(__name__)

JARVIS_REPO_ROOT = Path(__file__).resolve().parent / "jarvis_repo" / "clio_remote"
JARVIS_PACKAGE_NAME = "clio_remote.clio_agent"
RELAY_PLUGIN_ID = "clio-relay"
DEFAULT_WALLTIME_S = 1200
DEFAULT_APPROVAL_WAIT_S = 180.0
DEFAULT_TURN_TIMEOUT_S = 180.0


class RemoteDeployError(RuntimeError):
    """Structured error raised during remote CLIO deployment or turn execution."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass
class RemoteClioDeployment:
    """Live handle for one deployed remote CLIO GACT instance."""

    deployment_id: str
    site: str
    grant_id: str
    providers: list[str]
    placement: dict[str, str]
    remote_url: str
    gact_bearer_token: str
    service_operation_id: str
    remote_socket_path: str
    issuer_host: str
    workspace_dir: str
    clio_python: str
    created_at: float = field(default_factory=time.time)
    remote_session_id: str | None = None
    stream_proc: subprocess.Popen[bytes] | None = None
    status: str = "ready"
    turn_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def public_summary(self) -> dict[str, Any]:
        return {
            "deployment_id": self.deployment_id,
            "site": self.site,
            "grant_id": self.grant_id,
            "providers": list(self.providers),
            "placement": dict(self.placement),
            "remote_url": self.remote_url,
            "service_operation_id": self.service_operation_id,
            "remote_socket_path": self.remote_socket_path,
            "issuer_host": self.issuer_host,
            "workspace_dir": self.workspace_dir,
            "clio_python": self.clio_python,
            "remote_session_id": self.remote_session_id,
            "stream_pid": self.stream_proc.pid if self.stream_proc is not None else None,
            "status": self.status,
            "created_at": self.created_at,
        }


def _structured_from_tool_result(raw: Any) -> dict[str, Any]:
    """Extract structured JSON content from a FastMCP ``ToolResult`` or dict."""
    if isinstance(raw, Mapping):
        sc = raw.get("structuredContent") or raw.get("structured_content")
        if isinstance(sc, Mapping):
            inner = sc.get("result")
            return dict(inner) if isinstance(inner, Mapping) else dict(sc)
        return dict(raw)
    sc = getattr(raw, "structured_content", None)
    if isinstance(sc, Mapping):
        inner = sc.get("result")
        return dict(inner) if isinstance(inner, Mapping) else dict(sc)
    content = getattr(raw, "content", None)
    if isinstance(content, list):
        for item in content:
            text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip().startswith("{"):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    pass
    return {}


def _text_from_tool_result(raw: Any) -> str:
    if isinstance(raw, Mapping):
        return str(raw.get("text") or raw.get("message") or raw)
    content = getattr(raw, "content", None)
    if isinstance(content, list):
        parts = [
            str(getattr(item, "text", ""))
            for item in content
            if isinstance(getattr(item, "text", None), str)
        ]
        if parts:
            return "\n".join(parts)
    return str(raw)


def _is_tool_error(raw: Any) -> bool:
    if isinstance(raw, Mapping):
        return bool(raw.get("isError") or raw.get("is_error") or raw.get("refusal"))
    return bool(getattr(raw, "is_error", False) or getattr(raw, "isError", False))


def _resolve_local_gact_connection() -> tuple[str, str | None]:
    """Return ``(ws_issuer_stream_url, bearer_token)`` for this running GACT server."""
    from clio_agent.gact.auth import configured_bearer_token  # noqa: PLC0415
    from clio_agent.gact.server_credentials import (  # noqa: PLC0415
        RECORD_DIR_NAME,
        _records_root,
    )
    from clio_agent.server_port import claimed_port, configured_port  # noqa: PLC0415

    explicit = os.environ.get("CLIO_GACT_LOCAL_URL", "").strip().rstrip("/")
    bearer = configured_bearer_token()
    if explicit:
        ws_base = explicit.replace("https://", "wss://").replace("http://", "ws://")
        return f"{ws_base}/v1/auth/grants/issuer/stream", bearer

    my_pid = os.getpid()
    records_dir = _records_root() / RECORD_DIR_NAME
    if records_dir.is_dir():
        for rec_file in sorted(records_dir.glob("*.json")):
            try:
                loaded = json.loads(rec_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(loaded, dict) and int(loaded.get("pid") or -1) == my_pid:
                port = int(loaded.get("port") or 0)
                rec_token = loaded.get("bearer_token")
                if port > 0:
                    tok = str(rec_token).strip() if isinstance(rec_token, str) else bearer
                    return f"ws://127.0.0.1:{port}/v1/auth/grants/issuer/stream", tok or None

    port = claimed_port() or configured_port()
    return f"ws://127.0.0.1:{port}/v1/auth/grants/issuer/stream", bearer


def _resolve_relay_env_and_binary() -> tuple[list[str], dict[str, str]]:
    """Locate the ``clio-relay`` CLI binary and matching config environment."""
    env = dict(os.environ)
    try:
        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

        pdata = plugin_data_dir(RELAY_PLUGIN_ID)
        if pdata.is_dir():
            cfg_dir = pdata / "config" if (pdata / "config").is_dir() else pdata
            if not env.get("CLIO_RELAY_CONFIG_DIR"):
                env["CLIO_RELAY_CONFIG_DIR"] = str(cfg_dir)
            sites_yaml = cfg_dir / "sites.yaml"
            if sites_yaml.is_file() and not env.get("CLIO_RELAY_SITES"):
                env["CLIO_RELAY_SITES"] = str(sites_yaml)
            if not env.get("CLIO_RELAY_STATE_DIR"):
                env["CLIO_RELAY_STATE_DIR"] = str(pdata / "state")
            if not env.get("CLIO_RELAY_HOME"):
                env["CLIO_RELAY_HOME"] = str(pdata)
    except Exception:  # noqa: BLE001
        pass

    explicit = os.environ.get("CLIO_RELAY_BIN", "").strip()
    if explicit:
        return [explicit], env

    # Check the installed clio-relay plugin venv first so we match the trusted plugin version.
    try:
        from clio_agent import paths  # noqa: PLC0415

        plugin_roots = [
            paths.user_data_dir() / "plugins",
            paths.user_cache_dir() / "plugins",
        ]
        exe_names = ("clio-relay.exe", "clio-relay") if os.name == "nt" else ("clio-relay",)
        for root in plugin_roots:
            if not root.is_dir():
                continue
            for exe_name in exe_names:
                for match in root.rglob(exe_name):
                    if RELAY_PLUGIN_ID in str(match) and match.is_file():
                        return [str(match)], env
    except Exception:  # noqa: BLE001
        pass

    found = shutil.which("clio-relay")
    if found:
        return [found], env

    raise RemoteDeployError(
        "relay_cli_missing",
        "Could not locate the 'clio-relay' CLI binary (set CLIO_RELAY_BIN or install the "
        "clio-relay plugin).",
    )


class _RelayMcpCaller:
    """Calls ``clio-relay`` MCP tools through the active CLIO plugin page context."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._page_row: dict[str, Any] | None = None

    async def _find_page_row(self) -> dict[str, Any]:
        if self._page_row is not None:
            return self._page_row
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
        from clio_agent.gact.plugin_pages import declared_pages  # noqa: PLC0415
        from clio_agent.gact.relay_quit import relay_status  # noqa: PLC0415

        status = await run_off_loop(relay_status, self._app)
        if not status.get("available"):
            reason = "not_installed" if not status.get("installed") else "no_endpoints"
            raise RemoteDeployError(
                "relay_plugin_unavailable",
                f"The 'clio-relay' plugin is unavailable ({reason}).",
                detail={"status": status},
            )
        pages = await run_off_loop(declared_pages, self._app)
        row = next((page for page in pages if page.get("plugin") == RELAY_PLUGIN_ID), None)
        if row is None or not row.get("server"):
            raise RemoteDeployError(
                "relay_plugin_unavailable",
                "The 'clio-relay' plugin has no MCP server page configured.",
            )
        self._page_row = dict(row)
        return self._page_row

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        quiet: bool = True,
    ) -> dict[str, Any]:
        row = await self._find_page_row()
        namespace = str(row["server"])
        from clio_agent.gact import context as gact_context  # noqa: PLC0415
        from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
        from clio_agent.gact.plugin_pages import plugin_pages  # noqa: PLC0415
        from clio_agent.gact.plugin_tabs import _prepare_server  # noqa: PLC0415
        from clio_agent.gact.runtime.tool_permission_layers import (  # noqa: PLC0415
            person_answered,
        )
        from clio_agent.tools.tool_observation import quiet_harness_call  # noqa: PLC0415

        active_sid = gact_context.active_session_id()
        if not quiet and active_sid:
            bound_sid = active_sid
        else:
            bound_sid = await plugin_pages(self._app).context(
                str(row["plugin"]),
                str(row["page"]),
                create=True,
            )

        def _invoke(executor: Any) -> Any:
            _prepare_server(executor, namespace)
            full = f"{namespace}_{tool_name}"
            if quiet:
                with person_answered(full), quiet_harness_call():
                    return executor.call_tool_result(full, arguments)
            with person_answered(full):
                return executor.call_tool_result(full, arguments)

        raw = await _run_bound(self._app, bound_sid, _invoke)
        structured = _structured_from_tool_result(raw)
        if _is_tool_error(raw):
            reason = str(
                structured.get("reason")
                or structured.get("error")
                or structured.get("code")
                or "relay_tool_failed"
            )
            msg = str(structured.get("message") or _text_from_tool_result(raw))
            raise RemoteDeployError(
                reason,
                f"clio-relay {tool_name} failed: {msg}",
                detail={"tool": tool_name, "response": structured},
            )
        return structured


def _collect_port_candidates(ports: Any, out: list[str]) -> None:
    entries: list[Any] = []
    if isinstance(ports, list):
        entries = ports
    elif isinstance(ports, Mapping):
        entries = list(ports.values())
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        for key in ("url", "address", "local_address"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                out.append(val.strip())
        host = entry.get("host")
        port = entry.get("port") or entry.get("local_port")
        if isinstance(host, str) and host.strip() and isinstance(port, int) and port > 0:
            h = f"[{host.strip()}]" if ":" in host.strip() else host.strip()
            out.append(f"http://{h}:{port}")


def _extract_remote_url(serve_result: Mapping[str, Any]) -> tuple[str, str]:
    """Extract ``(service_operation_id, http_base_url)`` from a ``clio-relay serve`` result."""
    op_id = str(
        serve_result.get("operation_id")
        or serve_result.get("service_id")
        or serve_result.get("id")
        or ""
    ).strip()

    # Check structured endpoint/ports fields across clio-relay versions (top-level or under result).
    candidates: list[str] = []
    scopes: list[Mapping[str, Any]] = [serve_result]
    inner = serve_result.get("result")
    if isinstance(inner, Mapping):
        scopes.append(inner)
    for scope in scopes:
        endpoint = scope.get("endpoint")
        if isinstance(endpoint, Mapping):
            for key in ("url", "address"):
                val = endpoint.get(key)
                if isinstance(val, str) and val.strip():
                    candidates.append(val.strip())
            _collect_port_candidates(endpoint.get("ports"), candidates)
        _collect_port_candidates(scope.get("ports"), candidates)
        for key in ("url", "local_url", "address"):
            val = scope.get(key)
            if isinstance(val, str) and val.strip():
                candidates.append(val.strip())

    for cand in candidates:
        if cand.startswith(("http://", "https://")):
            return op_id, cand.rstrip("/")
        if ":" in cand:
            return op_id, f"http://{cand}".rstrip("/")

    raise RemoteDeployError(
        "remote_endpoint_missing",
        "clio-relay serve completed without returning a reachable forwarded HTTP address.",
        detail={"serve_result": dict(serve_result)},
    )


def _http_json(
    url: str,
    *,
    method: str = "GET",
    bearer_token: str | None = None,
    body: dict[str, Any] | None = None,
    timeout_s: float = 30.0,
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if bearer_token:
        req.add_header("Authorization", f"Bearer {bearer_token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return int(resp.status), json.loads(raw) if raw.strip() else {}
            except ValueError:
                return int(resp.status), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return int(exc.code), json.loads(raw) if raw.strip() else {}
        except ValueError:
            return int(exc.code), raw


def _extract_assistant_reply(
    messages_payload: Any, *, after_user_msg_id: str | None
) -> dict[str, Any]:
    """Extract the newest assistant reply produced for ``after_user_msg_id``."""
    messages = (
        messages_payload.get("messages")
        if isinstance(messages_payload, dict)
        else (messages_payload if isinstance(messages_payload, list) else [])
    )
    if not isinstance(messages, list):
        return {
            "ok": False,
            "text": "",
            "tool_calls": [],
            "error": {"message": "invalid messages payload"},
        }

    # GACT GET /v1/sessions/{id}/messages returns newest-first.
    candidate: dict[str, Any] | None = None
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if after_user_msg_id and msg.get("id") == after_user_msg_id:
            break
        if msg.get("role") == "assistant":
            candidate = msg
            break
    if candidate is None:
        return {
            "ok": False,
            "text": "",
            "tool_calls": [],
            "error": {"message": "remote turn produced no assistant message"},
        }

    parts = candidate.get("parts") or []
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "")
        if ptype == "text":
            txt = part.get("text")
            if isinstance(txt, str) and txt:
                texts.append(txt)
        elif "tool" in ptype:
            tool_calls.append(
                {
                    "type": ptype,
                    "name": part.get("tool") or part.get("name") or part.get("tool_name"),
                    "status": part.get("status") or part.get("state"),
                }
            )
    err_info = candidate.get("error_info")
    stop_reason = candidate.get("stop_reason")
    return {
        "ok": err_info is None and stop_reason != "error",
        "message_id": candidate.get("id"),
        "stop_reason": stop_reason,
        "text": "\n".join(texts).strip(),
        "tool_calls": tool_calls,
        "error": err_info,
    }


def _ensure_remote_active_lm(
    base_url: str,
    *,
    bearer_token: str | None,
    provider_id: str,
    model_id: str | None,
    timeout_s: float,
) -> tuple[bool, str, str, int, Any]:
    """Ensure the remote GACT instance's active LM matches ``provider_id``/``model_id``.

    GACT rejects per-message model overrides that differ from the active global LM
    with HTTP 501, so multi-provider remote turns switch the active LM via
    ``PUT /v1/providers/lm`` first.
    """
    pid = provider_id.strip()
    raw_mid = (model_id or "").strip()
    mid = "" if raw_mid.lower() == "auto" else raw_mid

    lm_timeout = min(90.0, max(30.0, float(timeout_s)))
    gcode, gbody = _http_json(
        f"{base_url}/v1/providers/lm",
        method="GET",
        bearer_token=bearer_token,
        timeout_s=lm_timeout,
    )
    active_pid = ""
    active_mid = ""
    preset_id = pid
    preset_provider = pid
    preset_api_base = ""
    preset_model = ""
    if 200 <= gcode < 300 and isinstance(gbody, dict):
        active_pid = str(gbody.get("provider_id") or gbody.get("provider") or "").strip()
        active_mid = str(gbody.get("model") or "").strip()
        presets = [p for p in (gbody.get("presets") or []) if isinstance(p, dict)]
        matched = next((p for p in presets if str(p.get("id") or "").strip() == pid), None)
        if matched is None:
            matched = next(
                (p for p in presets if str(p.get("provider") or "").strip() == pid),
                None,
            )
        if matched is not None:
            preset_id = str(matched.get("id") or pid).strip()
            preset_provider = str(matched.get("provider") or pid).strip()
            preset_api_base = str(matched.get("api_base") or "").strip()
            preset_model = str(matched.get("suggested_model") or "").strip()

    if active_pid in {pid, preset_id} and (not mid or active_mid == mid) and active_mid:
        return True, active_pid, active_mid, gcode, gbody

    target_model = mid or preset_model
    pcode, pbody = _http_json(
        f"{base_url}/v1/providers/lm",
        method="PUT",
        bearer_token=bearer_token,
        body={
            "provider": preset_provider,
            "provider_id": preset_id,
            "api_base": preset_api_base,
            "model": target_model,
            "api_key": "x",
        },
        timeout_s=lm_timeout,
    )
    if pcode < 200 or pcode >= 300:
        return False, pid, target_model, pcode, pbody

    resolved_pid = pid
    resolved_mid = target_model
    if isinstance(pbody, dict):
        resolved_pid = str(pbody.get("provider_id") or pbody.get("provider") or pid).strip()
        resolved_mid = str(pbody.get("model") or target_model).strip()
    return True, resolved_pid, resolved_mid, pcode, pbody


def _run_gact_turn(
    base_url: str,
    session_id: str,
    *,
    bearer_token: str | None,
    prompt: str,
    provider_id: str | None,
    model_id: str | None,
    timeout_s: float,
) -> dict[str, Any]:
    """Post a turn to a remote GACT server and wait until the turn settles."""
    resolved_provider = (provider_id or "").strip() or None
    resolved_model = (model_id or "").strip() or None
    if resolved_provider:
        swapped, r_pid, r_mid, scode, sbody = _ensure_remote_active_lm(
            base_url,
            bearer_token=bearer_token,
            provider_id=resolved_provider,
            model_id=resolved_model,
            timeout_s=timeout_s,
        )
        if not swapped:
            return {
                "ok": False,
                "status_code": scode,
                "turn_id": None,
                "text": "",
                "tool_calls": [],
                "error": sbody if isinstance(sbody, dict) else {"message": str(sbody)},
            }
        resolved_provider = r_pid or resolved_provider
        resolved_model = r_mid or resolved_model

    if resolved_provider and resolved_model:
        pcode, pbody = _http_json(
            f"{base_url}/v1/sessions/{session_id}",
            method="PATCH",
            bearer_token=bearer_token,
            body={
                "model": {
                    "provider_id": resolved_provider,
                    "model_id": resolved_model,
                }
            },
            timeout_s=60.0,
        )
        if pcode < 200 or pcode >= 300:
            return {
                "ok": False,
                "status_code": pcode,
                "turn_id": None,
                "text": "",
                "tool_calls": [],
                "error": pbody if isinstance(pbody, dict) else {"message": str(pbody)},
            }

    msg_body: dict[str, Any] = {"parts": [{"type": "text", "text": prompt}]}
    if resolved_provider and resolved_model:
        msg_body["model"] = {
            "provider_id": resolved_provider,
            "model_id": resolved_model,
        }

    code = 0
    accepted: Any = {}
    post_timeout = min(120.0, max(30.0, float(timeout_s)))
    post_deadline = time.monotonic() + post_timeout
    while True:
        code, accepted = _http_json(
            f"{base_url}/v1/sessions/{session_id}/messages",
            method="POST",
            bearer_token=bearer_token,
            body=msg_body,
            timeout_s=post_timeout,
        )
        if code == 503 and isinstance(accepted, dict):
            inner = accepted.get("error")
            err_code = inner.get("error") if isinstance(inner, dict) else inner
            if err_code == "agent_bootstrap_syncing" and time.monotonic() < post_deadline:
                time.sleep(2.0)
                continue
        break
    if code < 200 or code >= 300:
        return {
            "ok": False,
            "status_code": code,
            "turn_id": None,
            "text": "",
            "tool_calls": [],
            "error": accepted if isinstance(accepted, dict) else {"message": str(accepted)},
        }

    user_msg_id = (
        str(accepted.get("message_id") or "") if isinstance(accepted, dict) else ""
    ) or None
    deadline = time.monotonic() + max(10.0, float(timeout_s))
    last_status = "running"
    while time.monotonic() < deadline:
        time.sleep(1.5)
        scode, sbody = _http_json(
            f"{base_url}/v1/sessions/{session_id}",
            method="GET",
            bearer_token=bearer_token,
            timeout_s=15.0,
        )
        if scode == 200 and isinstance(sbody, dict):
            last_status = str(sbody.get("status") or "")
            if last_status in {"idle", "error"}:
                mcode, mbody = _http_json(
                    f"{base_url}/v1/sessions/{session_id}/messages",
                    method="GET",
                    bearer_token=bearer_token,
                    timeout_s=20.0,
                )
                if mcode == 200:
                    extracted = _extract_assistant_reply(mbody, after_user_msg_id=user_msg_id)
                    if extracted.get("message_id") or last_status == "error":
                        return {
                            "status_code": code,
                            "turn_id": user_msg_id,
                            "session_status": last_status,
                            **extracted,
                        }

    return {
        "ok": False,
        "status_code": 504,
        "turn_id": user_msg_id,
        "session_status": last_status,
        "text": "",
        "tool_calls": [],
        "error": {
            "code": "remote_turn_timeout",
            "message": f"Remote turn timed out after {timeout_s}s",
        },
    }


def _terminate_proc(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
            proc.wait(timeout=3.0)
        except (OSError, subprocess.SubprocessError):
            pass


class RemoteDeployManager:
    """Manages active remote CLIO deployments owned by this workstation GACT process."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._deployments: dict[str, RemoteClioDeployment] = {}

    def list_deployments(self) -> list[dict[str, Any]]:
        with self._lock:
            return [d.public_summary() for d in self._deployments.values()]

    def get(self, deployment_id: str) -> RemoteClioDeployment | None:
        with self._lock:
            return self._deployments.get(deployment_id)

    def _start_relay_stream(
        self,
        *,
        site: str,
        timeout_s: float = 60.0,
    ) -> tuple[subprocess.Popen[bytes], str, str]:
        """Launch ``clio-relay stream <site>`` and return ``(proc, remote_socket_path, host)``."""
        ws_url, bearer = _resolve_local_gact_connection()
        relay_cmd, base_env = _resolve_relay_env_and_binary()
        cmd = [
            *relay_cmd,
            "stream",
            site,
            "--upstream",
            ws_url,
            "--timeout-s",
            str(int(max(10, timeout_s))),
        ]
        if bearer:
            base_env["CLIO_ISSUER_STREAM_TOKEN"] = bearer
            cmd += ["--token-env", "CLIO_ISSUER_STREAM_TOKEN"]

        proc = subprocess.Popen(
            cmd,
            env=base_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None
        ready_line = ""
        deadline = time.monotonic() + max(15.0, timeout_s)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", errors="replace")
                raise RemoteDeployError(
                    "relay_stream_failed",
                    f"clio-relay stream {site} exited with code {proc.returncode}: {err.strip()}",
                )
            line_bytes = proc.stdout.readline()
            if line_bytes:
                candidate = line_bytes.decode("utf-8", errors="replace").strip()
                if candidate.startswith("{"):
                    ready_line = candidate
                    break
            else:
                time.sleep(0.1)

        if not ready_line:
            _terminate_proc(proc)
            raise RemoteDeployError(
                "relay_stream_timeout",
                f"clio-relay stream {site} did not emit its ready JSON line within {timeout_s}s.",
            )

        try:
            ready = json.loads(ready_line)
        except ValueError as exc:
            _terminate_proc(proc)
            raise RemoteDeployError(
                "relay_stream_malformed",
                f"clio-relay stream {site} returned non-JSON ready line: {exc}",
            ) from exc

        remote_sock = str(ready.get("remote_socket_path") or "").strip()
        issuer_host = str(ready.get("host") or ready.get("remote_host") or "").strip()
        if not remote_sock:
            _terminate_proc(proc)
            raise RemoteDeployError(
                "relay_stream_no_socket",
                f"clio-relay stream {site} did not report remote_socket_path.",
                detail={"ready": ready},
            )

        hub = get_issuer_stream_hub()
        ws_deadline = time.monotonic() + 15.0
        while time.monotonic() < ws_deadline:
            if site in hub.connected_sites():
                break
            if proc.poll() is not None:
                err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", errors="replace")
                raise RemoteDeployError(
                    "relay_stream_disconnected",
                    f"clio-relay stream {site} disconnected before WS handshake: {err.strip()}",
                )
            time.sleep(0.1)
        if site not in hub.connected_sites():
            _terminate_proc(proc)
            raise RemoteDeployError(
                "relay_stream_ws_timeout",
                f"Workstation Issuer stream hub did not see site '{site}' connect.",
            )

        def _drain(stream: Any, label: str) -> None:
            if stream is None:
                return
            try:
                for raw_line in iter(stream.readline, b""):
                    if not raw_line:
                        break
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if text and label == "stderr":
                        logger.debug("relay_stream_stderr site=%s line=%s", site, text[:240])
            except OSError:
                pass

        for pipe, label in ((proc.stdout, "stdout"), (proc.stderr, "stderr")):
            if pipe is not None:
                threading.Thread(
                    target=_drain,
                    args=(pipe, label),
                    name=f"clio-relay-stream-{site}-{label}",
                    daemon=True,
                ).start()
        return proc, remote_sock, issuer_host

    async def _discover_site_facts(
        self,
        relay: _RelayMcpCaller,
        *,
        site: str,
        clio_python: str | None,
        workspace_dir: str | None,
        queue: str | None,
    ) -> dict[str, Any]:
        """Query ``clio-relay`` resource graph for site defaults, hostname, and Python."""
        described = await relay.call("describe", {"site": site})
        site_info = (
            described.get("site") if isinstance(described.get("site"), Mapping) else described
        )
        info_section = described.get("info") if isinstance(described.get("info"), Mapping) else {}
        raw_facts = info_section.get("facts") if isinstance(info_section, Mapping) else None
        facts_map: Mapping[str, Any] = raw_facts if isinstance(raw_facts, Mapping) else {}
        raw_defaults = site_info.get("defaults") if isinstance(site_info, Mapping) else None
        defaults: Mapping[str, Any] = raw_defaults if isinstance(raw_defaults, Mapping) else {}
        resolved_queue = (queue or "").strip() or str(defaults.get("queue") or "").strip() or None
        resolved_account = str(defaults.get("account") or "").strip() or None
        resolved_workspace = (workspace_dir or "").strip() or str(
            defaults.get("workspace") or defaults.get("workdir") or ""
        ).strip()
        issuer_host = str(facts_map.get("host") or "").strip()
        remote_home = str(facts_map.get("home") or "").strip()
        resolved_python = (clio_python or os.environ.get("CLIO_REMOTE_PYTHON") or "").strip()

        if not issuer_host:
            host_res = await relay.call(
                "exec_read",
                {"site": site, "command": ["hostname"], "timeout_s": 10.0},
            )
            issuer_host = (
                str(host_res.get("stdout") or "").strip().splitlines()[0].strip()
                if str(host_res.get("stdout") or "").strip()
                else ""
            )

        if not remote_home:
            pwd_res = await relay.call(
                "exec_read",
                {"site": site, "command": ["pwd"], "timeout_s": 10.0},
            )
            remote_home = (
                str(pwd_res.get("stdout") or "").strip().splitlines()[0].strip()
                if str(pwd_res.get("stdout") or "").strip()
                else ""
            )

        if not resolved_python and remote_home:
            candidates = [
                posixpath.join(remote_home, "clio-agent", ".venv", "bin", "python"),
                posixpath.join(remote_home, ".local", "share", "clio", "venv", "bin", "python"),
                posixpath.join(remote_home, ".local", "bin", "clio-agent"),
            ]
            for cand in candidates:
                try:
                    st = await relay.call(
                        "exec_read",
                        {"site": site, "command": ["stat", "-c", "%n", cand], "timeout_s": 10.0},
                    )
                    if int(st.get("exit_code", 1)) == 0 and str(st.get("stdout") or "").strip():
                        if posixpath.basename(cand) == "clio-agent":
                            resolved_python = posixpath.join(posixpath.dirname(cand), "python")
                        else:
                            resolved_python = cand
                        break
                except RemoteDeployError:
                    continue
        if not resolved_python:
            raise RemoteDeployError(
                "remote_clio_python_not_found",
                f"Could not discover a Python interpreter with clio-agent installed on site "
                f"'{site}'. Pass clio_python explicitly or install clio-agent on the site.",
                detail={"site": site},
            )

        stage_base = posixpath.join(
            resolved_workspace or remote_home or "/tmp",
            ".clio-remote-jarvis",
        )
        return {
            "queue": resolved_queue,
            "account": resolved_account,
            "workspace_dir": resolved_workspace or remote_home,
            "issuer_host": issuer_host,
            "clio_python": resolved_python,
            "stage_base": stage_base,
            "describe": described,
        }

    async def _stage_jarvis_package(
        self,
        relay: _RelayMcpCaller,
        *,
        site: str,
        stage_base: str,
    ) -> str:
        """Upload the bundled ``clio_remote`` JARVIS repo to ``site`` and register it."""
        if not JARVIS_REPO_ROOT.is_dir():
            raise RemoteDeployError(
                "jarvis_repo_missing",
                f"Bundled JARVIS repo directory is missing: {JARVIS_REPO_ROOT}",
            )
        remote_repo_dir = posixpath.join(stage_base, "clio_remote")
        for local_file in sorted(JARVIS_REPO_ROOT.rglob("*")):
            if not local_file.is_file() or "__pycache__" in local_file.parts:
                continue
            rel_posix = local_file.relative_to(JARVIS_REPO_ROOT).as_posix()
            remote_path = posixpath.join(remote_repo_dir, rel_posix)
            text = local_file.read_text(encoding="utf-8")
            await relay.call(
                "files",
                {
                    "site": site,
                    "op": "write",
                    "path": remote_path,
                    "content": text,
                    "overwrite": True,
                },
            )
        await relay.call(
            "packages",
            {
                "op": "add",
                "site": site,
                "path": remote_repo_dir,
                "force": True,
            },
        )
        return remote_repo_dir

    async def _await_serve_endpoint(
        self,
        relay: _RelayMcpCaller,
        *,
        app: Any,
        initial_result: Mapping[str, Any],
        wait_s: float,
    ) -> tuple[str, str]:
        """Wait for a ``clio-relay serve`` call (inline or adopted MCP task) to expose an endpoint."""
        try:
            return _extract_remote_url(initial_result)
        except RemoteDeployError:
            pass

        op_id = str(
            initial_result.get("operation_id")
            or initial_result.get("service_id")
            or initial_result.get("id")
            or ""
        ).strip()
        handle = str(initial_result.get("handle") or "").strip()
        if not op_id and handle:
            external = getattr(getattr(app, "state", None), "external_tasks", None)
            history = getattr(external, "history", None)
            if history is not None:
                snap = history.task_snapshot(handle)
                backend = getattr(snap, "backend", None)
                op_id = str(getattr(backend, "task_id", "") or "").strip()

        if not op_id:
            raise RemoteDeployError(
                "remote_endpoint_missing",
                "clio-relay serve did not return an operation_id or reachable endpoint.",
                detail={"serve_result": dict(initial_result)},
            )

        deadline = time.monotonic() + max(30.0, float(wait_s))
        last_obs: dict[str, Any] = dict(initial_result)
        while time.monotonic() < deadline:
            remaining = max(1.0, min(10.0, deadline - time.monotonic()))
            obs = await relay.call(
                "serve",
                {"service": op_id, "wait_s": remaining},
                quiet=True,
            )
            last_obs = dict(obs)
            try:
                found_id, remote_url = _extract_remote_url(obs)
                return found_id or op_id, remote_url
            except RemoteDeployError:
                pass
            state = str(obs.get("state") or obs.get("status") or "").strip().lower()
            if state in {"failed", "cancelled", "canceled", "completed", "error"}:
                note = str(
                    obs.get("message")
                    or obs.get("note")
                    or obs.get("error")
                    or f"service entered terminal state '{state}'"
                )
                raise RemoteDeployError(
                    "remote_serve_failed",
                    f"clio-relay serve {op_id} ended with state '{state}': {note}",
                    detail={"operation_id": op_id, "serve_result": last_obs},
                )
            await asyncio.sleep(1.5)

        raise RemoteDeployError(
            "remote_serve_timeout",
            f"clio-relay serve {op_id} did not expose a forwarded endpoint within {int(wait_s)}s.",
            detail={"operation_id": op_id, "serve_result": last_obs},
        )

    async def deploy(
        self,
        app: Any,
        *,
        site: str,
        providers: Sequence[str],
        ttl_s: int = 3600,
        reason: str = "",
        grant_id: str | None = None,
        wait_for_approval_s: float = DEFAULT_APPROVAL_WAIT_S,
        clio_python: str | None = None,
        workspace_dir: str | None = None,
        queue: str | None = None,
        walltime_s: int = DEFAULT_WALLTIME_S,
        serve_wait_s: float = 120.0,
    ) -> dict[str, Any]:
        """Deploy an ephemeral grant-backed CLIO agent on ``site`` via ``clio-relay`` + JARVIS."""
        norm_site = site.strip()
        catalog = default_provider_catalog()
        norm_providers = sorted({catalog.canonical_id(str(p)) for p in providers if str(p).strip()})
        if not norm_site:
            raise RemoteDeployError("invalid_site", "Target site name is required.")
        if not norm_providers:
            raise RemoteDeployError(
                "providers_required",
                "Specify at least one provider (inference and/or data) for the remote CLIO grant.",
            )

        # Step 1: Fail-closed placement planning BEFORE touching the site or asking the user.
        issuer = get_local_issuer()
        try:
            plan = plan_issuer_placement(
                PlacementRequest(
                    providers=tuple(norm_providers),
                    is_local=False,
                    num_holders=1,
                    calendar_ttl_s=max(60, int(ttl_s)),
                    policy=issuer.store.policy,
                    target_site=norm_site,
                )
            )
        except GrantError as exc:
            raise RemoteDeployError(exc.code, exc.message, detail=exc.detail) from exc
        placement_map = {
            spec.provider_id: f"{plan.issuer_location}:{spec.mode}" for spec in plan.provider_specs
        }

        # Step 2: Obtain ONE unified user grant approval (UI sheet or pre-approved grant_id).
        hub = get_issuer_stream_hub()
        resolved_grant_id = (grant_id or "").strip()
        bundle: dict[str, Any] | None = None
        if resolved_grant_id:
            bundle = hub.pop_approved_bundle(resolved_grant_id)
            if bundle is None:
                raise RemoteDeployError(
                    "grant_bundle_unavailable",
                    f"Approved grant '{resolved_grant_id}' is not present in workstation RAM "
                    "(already consumed or not approved through /v1/auth/grants/approve).",
                    detail={"grant_id": resolved_grant_id},
                )
        else:
            pending = hub.create_pending_approval(
                target_site=norm_site,
                providers=norm_providers,
                ttl_s=ttl_s,
                reason=reason or f"Deploy remote CLIO agent on {norm_site}",
            )
            req_id = str(pending["request_id"])
            if wait_for_approval_s <= 0:
                return {
                    "status": "awaiting_approval",
                    "request_id": req_id,
                    "site": norm_site,
                    "providers": norm_providers,
                    "placement": placement_map,
                    "ttl_s": int(ttl_s),
                    "message": (
                        f"Waiting for user approval of unified grant for {norm_site} "
                        f"({', '.join(norm_providers)})."
                    ),
                }
            settled = await asyncio.to_thread(
                hub.wait_for_pending_approval,
                req_id,
                timeout_s=float(wait_for_approval_s),
            )
            if settled is None or settled.get("status") == "pending":
                return {
                    "status": "awaiting_approval",
                    "request_id": req_id,
                    "site": norm_site,
                    "providers": norm_providers,
                    "placement": placement_map,
                    "ttl_s": int(ttl_s),
                    "message": (
                        f"Grant approval request '{req_id}' for {norm_site} is still pending "
                        "in the CLIO UI. Approve it and re-run with grant_id."
                    ),
                }
            if settled.get("status") == "expired":
                raise RemoteDeployError(
                    "approval_timed_out",
                    f"Grant approval request '{req_id}' for site '{norm_site}' timed out "
                    "waiting for user approval in the CLIO UI.",
                    detail={"request_id": req_id, "site": norm_site},
                )
            if settled.get("status") == "denied":
                raise RemoteDeployError(
                    "approval_denied",
                    f"User denied the grant approval request for site '{norm_site}'.",
                    detail={"request_id": req_id, "site": norm_site},
                )
            resolved_grant_id = str(settled.get("grant_id") or "").strip()
            bundle = hub.pop_approved_bundle(resolved_grant_id)
            if bundle is None:
                raise RemoteDeployError(
                    "grant_bundle_unavailable",
                    f"Grant '{resolved_grant_id}' was approved but its RAM bundle was unavailable.",
                )

        # Step 3: Discover site resource-graph facts and stage JARVIS repo.
        relay = _RelayMcpCaller(app)
        stream_proc: subprocess.Popen[bytes] | None = None
        bootstrap_token: str | None = None
        try:
            facts = await self._discover_site_facts(
                relay,
                site=norm_site,
                clio_python=clio_python,
                workspace_dir=workspace_dir,
                queue=queue,
            )
            await self._stage_jarvis_package(
                relay,
                site=norm_site,
                stage_base=str(facts["stage_base"]),
            )

            # Step 4: Open clio-relay stream for clio.issuer.v1.
            stream_proc, remote_sock, stream_host = await asyncio.to_thread(
                self._start_relay_stream,
                site=norm_site,
            )
            issuer_host = stream_host or str(facts["issuer_host"] or "")

            # Step 5: Register single-use RAM bootstrap bundle (zero secret files on site!).
            gact_bearer_token = secrets.token_urlsafe(32)
            full_bundle = dict(bundle)
            full_bundle["gact_bearer_token"] = gact_bearer_token
            bootstrap_token = hub.register_bootstrap_bundle(
                target_site=norm_site,
                bundle=full_bundle,
                ttl_s=max(300.0, float(serve_wait_s) + 120.0),
            )

            # Step 6: Launch pilot-sized 1-node JARVIS service via clio-relay serve.
            deployment_id = f"rdep_{secrets.token_hex(6)}"
            bounded_walltime = max(120, int(walltime_s))
            pkg_params: dict[str, Any] = {
                "port": 0,
                "clio_python": str(facts["clio_python"]),
                "bootstrap_token": bootstrap_token,
                "issuer_socket": remote_sock,
                "issuer_host": issuer_host,
                "workspace_dir": str(facts["workspace_dir"]),
                "start_timeout": 300,
                "walltime": bounded_walltime,
                "max_lifetime": bounded_walltime,
            }
            if facts.get("queue"):
                pkg_params["queue"] = str(facts["queue"])

            attrs: dict[str, Any] = {"duration": bounded_walltime}
            if facts.get("queue"):
                attrs["queue_name"] = str(facts["queue"])
            if facts.get("account"):
                attrs["account"] = str(facts["account"])

            service_spec: dict[str, Any] = {
                "job": {
                    "name": f"clio-remote-{deployment_id[-6:]}",
                    "package": {
                        "name": JARVIS_PACKAGE_NAME,
                        "parameters": pkg_params,
                    },
                    "resources": {
                        "node_count": 1,
                        "process_count": 1,
                        "processes_per_node": 1,
                    },
                    "attributes": attrs,
                },
                "ports": [
                    {
                        "name": "gact",
                        "protocol": "http",
                        "health_path": "/v1/health",
                        "protection": "loopback-only with per-deployment CLIO_GACT_BEARER_TOKEN",
                    }
                ],
            }
            wait_budget_s = min(420.0, max(300.0, float(serve_wait_s)))
            serve_result = await relay.call(
                "serve",
                {
                    "site": norm_site,
                    "spec": service_spec,
                    "wait_s": wait_budget_s,
                },
                quiet=False,
            )
            op_id, remote_url = await self._await_serve_endpoint(
                relay,
                app=app,
                initial_result=serve_result,
                wait_s=wait_budget_s,
            )

            # Step 7: Verify remote /v1/health through the forwarded loopback port
            # and wait until background boot (task_runtime / agent_construct) is ready.
            healthy = False
            health_deadline = time.monotonic() + 90.0
            consecutive_conn_errors = 0
            while time.monotonic() < health_deadline:
                try:
                    code, body = await asyncio.to_thread(
                        _http_json,
                        f"{remote_url}/v1/health",
                        bearer_token=gact_bearer_token,
                        timeout_s=5.0,
                    )
                    consecutive_conn_errors = 0
                    if code == 200:
                        readiness = (
                            str(body.get("readiness") or "").strip().lower()
                            if isinstance(body, Mapping)
                            else ""
                        )
                        if readiness in ("", "ready") or (
                            isinstance(body, Mapping) and body.get("healthy") is True
                        ):
                            healthy = True
                            break
                except (OSError, urllib.error.URLError):
                    consecutive_conn_errors += 1
                    # On Windows MXC / Linux netns fences, fence_loopback may publish
                    # the host port a moment after the first serve poll; re-querying
                    # serve picks up the rewritten host loopback URL.
                    if op_id and consecutive_conn_errors % 3 == 0:
                        try:
                            obs = await relay.call(
                                "serve",
                                {"service": op_id, "wait_s": 5.0},
                                quiet=True,
                            )
                            _, refreshed = _extract_remote_url(obs)
                            if refreshed and refreshed != remote_url:
                                logger.info(
                                    "remote_deploy_health_endpoint_refreshed op=%s old=%s new=%s",
                                    op_id,
                                    remote_url,
                                    refreshed,
                                )
                                remote_url = refreshed
                        except Exception:  # noqa: BLE001
                            pass
                await asyncio.sleep(1.0)
            if not healthy:
                raise RemoteDeployError(
                    "remote_health_failed",
                    f"Remote CLIO GACT server on '{norm_site}' did not pass /v1/health at "
                    f"{remote_url}.",
                    detail={"remote_url": remote_url, "service_operation_id": op_id},
                )

            deployment = RemoteClioDeployment(
                deployment_id=deployment_id,
                site=norm_site,
                grant_id=resolved_grant_id,
                providers=norm_providers,
                placement=placement_map,
                remote_url=remote_url,
                gact_bearer_token=gact_bearer_token,
                service_operation_id=op_id,
                remote_socket_path=remote_sock,
                issuer_host=issuer_host,
                workspace_dir=str(facts["workspace_dir"]),
                clio_python=str(facts["clio_python"]),
                stream_proc=stream_proc,
                status="ready",
            )
            with self._lock:
                self._deployments[deployment_id] = deployment
            return {
                "status": "ready",
                **deployment.public_summary(),
            }
        except Exception:
            if bootstrap_token:
                hub.discard_bootstrap_bundle(bootstrap_token)
            _terminate_proc(stream_proc)
            raise

    async def _ensure_remote_endpoint(self, app: Any, dep: RemoteClioDeployment) -> None:
        """Verify ``dep.remote_url`` is reachable, re-attaching ``relay_serve`` if needed."""
        try:
            code, _ = await asyncio.to_thread(
                _http_json,
                f"{dep.remote_url}/v1/health",
                bearer_token=dep.gact_bearer_token,
                timeout_s=5.0,
            )
            # Any HTTP status (including 503 when an LM grant was revoked) proves the
            # remote GACT server and tunnel are alive; only re-attach on transport loss.
            if 200 <= code < 600:
                return
        except (OSError, urllib.error.URLError):
            pass

        if app is None or not dep.service_operation_id:
            return
        try:
            relay = _RelayMcpCaller(app)
            obs = await relay.call(
                "serve",
                {"service": dep.service_operation_id, "wait_s": 15.0},
                quiet=True,
            )
            _, refreshed_url = _extract_remote_url(obs)
            if refreshed_url and refreshed_url != dep.remote_url:
                logger.info(
                    "remote_deploy_endpoint_refreshed deployment=%s old=%s new=%s",
                    dep.deployment_id,
                    dep.remote_url,
                    refreshed_url,
                )
                dep.remote_url = refreshed_url
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "remote_deploy_endpoint_refresh_failed deployment=%s err=%s",
                dep.deployment_id,
                exc,
            )

    async def run_remote_turn(
        self,
        *,
        deployment_id: str,
        prompt: str,
        provider_id: str | None = None,
        model_id: str | None = None,
        new_session: bool = False,
        timeout_s: float = DEFAULT_TURN_TIMEOUT_S,
        app: Any = None,
    ) -> dict[str, Any]:
        """Run one live turn on a deployed remote CLIO instance and return its output."""
        dep = self.get(deployment_id)
        if dep is None:
            raise RemoteDeployError(
                "deployment_not_found",
                f"No active remote CLIO deployment with id '{deployment_id}'.",
            )
        if not prompt.strip():
            raise RemoteDeployError("empty_prompt", "Prompt must not be empty.")

        # Serialize turns on a single remote deployment because PUT /v1/providers/lm
        # swaps the remote server's active LM and returns 409 on concurrent binds.
        # Parallel tool calls execute across distinct worker event loops, so use a
        # thread-safe lock acquired off-loop rather than an asyncio.Lock.
        await asyncio.to_thread(dep.turn_lock.acquire)
        try:
            await self._ensure_remote_endpoint(app, dep)

            session_id = None if new_session else dep.remote_session_id
            try:
                if not session_id:
                    create_payload: dict[str, Any] = {
                        "title": f"Remote CLIO ({dep.site})",
                        "workspace_root": dep.workspace_dir,
                        "unattended": True,
                    }
                    code, created = await asyncio.to_thread(
                        _http_json,
                        f"{dep.remote_url}/v1/sessions",
                        method="POST",
                        bearer_token=dep.gact_bearer_token,
                        body=create_payload,
                        timeout_s=60.0,
                    )
                    if code < 200 or code >= 300 or not isinstance(created, dict):
                        raise RemoteDeployError(
                            "remote_session_create_failed",
                            f"Failed to create session on remote CLIO ({code}): {created}",
                        )
                    session_id = str(created.get("session_id") or created.get("id") or "").strip()
                    if not session_id:
                        raise RemoteDeployError(
                            "remote_session_id_missing",
                            f"Remote /v1/sessions returned no session_id: {created}",
                        )
                    dep.remote_session_id = session_id

                turn_res = await asyncio.to_thread(
                    _run_gact_turn,
                    dep.remote_url,
                    session_id,
                    bearer_token=dep.gact_bearer_token,
                    prompt=prompt,
                    provider_id=provider_id,
                    model_id=model_id,
                    timeout_s=float(timeout_s),
                )
            except (OSError, urllib.error.URLError) as exc:
                raise RemoteDeployError(
                    "remote_turn_transport_error",
                    f"Transport error talking to remote CLIO at {dep.remote_url}: {exc}",
                    detail={"deployment_id": dep.deployment_id, "remote_url": dep.remote_url},
                ) from exc
            return {
                "deployment_id": dep.deployment_id,
                "site": dep.site,
                "grant_id": dep.grant_id,
                "session_id": session_id,
                "provider_id": provider_id,
                "model_id": model_id,
                **turn_res,
            }
        finally:
            dep.turn_lock.release()

    async def stop_deployment(
        self,
        app: Any,
        *,
        deployment_id: str,
        revoke_grant: bool = True,
        reason: str = "Remote CLIO deployment stopped",
    ) -> dict[str, Any]:
        """Stop the remote JARVIS service, optionally revoke its grant, and close the stream."""
        with self._lock:
            dep = self._deployments.pop(deployment_id, None)
        if dep is None:
            raise RemoteDeployError(
                "deployment_not_found",
                f"No active remote CLIO deployment with id '{deployment_id}'.",
            )

        revoked = False
        if revoke_grant and dep.grant_id:
            try:
                get_local_issuer().revoke(RevokeGrantRequest(grant_id=dep.grant_id, reason=reason))
                revoked = True
                # Brief pause so the live grant_revoked push reaches the remote before closing.
                await asyncio.sleep(0.25)
            except Exception as exc:  # noqa: BLE001
                logger.warning("remote_deploy_revoke_failed grant_id=%s err=%s", dep.grant_id, exc)

        stop_error: str | None = None
        if dep.service_operation_id:
            try:
                relay = _RelayMcpCaller(app)
                await relay.call("serve", {"stop": dep.service_operation_id})
            except Exception as exc:  # noqa: BLE001
                stop_error = str(exc)

        _terminate_proc(dep.stream_proc)
        dep.status = "stopped"
        return {
            "deployment_id": dep.deployment_id,
            "site": dep.site,
            "grant_id": dep.grant_id,
            "grant_revoked": revoked,
            "service_operation_id": dep.service_operation_id,
            "status": "stopped",
            **({"stop_warning": stop_error} if stop_error else {}),
        }

    def close_all_streams(self) -> None:
        """Terminate all owned ``clio-relay stream`` subprocesses at process exit."""
        with self._lock:
            deps = list(self._deployments.values())
        for dep in deps:
            _terminate_proc(dep.stream_proc)


_MANAGER_LOCK = threading.Lock()
_DEFAULT_MANAGER: RemoteDeployManager | None = None


def get_remote_deploy_manager() -> RemoteDeployManager:
    global _DEFAULT_MANAGER
    with _MANAGER_LOCK:
        if _DEFAULT_MANAGER is None:
            _DEFAULT_MANAGER = RemoteDeployManager()
            atexit.register(_DEFAULT_MANAGER.close_all_streams)
        return _DEFAULT_MANAGER
