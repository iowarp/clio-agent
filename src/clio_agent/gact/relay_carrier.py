"""clio-relay carrier for delegating token-vault credentials to remote sites.

Implements :class:`clio_agent.vault.delegate.Carrier`:

1. Local sites (``site_id == "local"`` or ``sites.yaml`` entries with
   ``adapter == "local"``) open the local site vault directory
   (``<user_config_dir>/site-vault``) directly in-process without invoking relay.
2. Remote sites invoke ``clio-relay``'s single ``vault`` MCP tool through
   :class:`RelayMcpCaller` (which starts relay's server when it is not running),
   passing bundles via an ephemeral ``0600`` handoff file under
   ``<plugin_store_root>/handoff/clio-relay/`` that is deleted after delivery.
3. When ``app`` is ``None`` or the plugin page is unavailable (for example in
   standalone CLI runs), calls fall back to the ``clio-relay`` CLI subprocess
   (``clio-relay vault where|receive|release|list --site <site>``).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import platformdirs
import yaml
from clio_schemas.vault import (
    Bundle,
    CredentialInfo,
    ReceiveReport,
    SiteProblemCode,
    SiteTargetStatus,
)

from clio_agent import paths as clio_paths
from clio_agent.vault import Vault
from clio_agent.vault.store.windows_acl import restrict_to_current_user

RELAY_PLUGIN_ID = "clio-relay"
_DEFAULT_TIMEOUT_S = 60.0
_WINDOWS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class CarrierError(RuntimeError):
    """Typed failure from a vault carrier preserving relay's refusal ``reason``."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.code = reason
        self.message = message
        self.detail = detail or {}


def handoff_root() -> Path:
    """Private directory holding ephemeral ``0600`` vault-bundle handoff files for clio-relay."""
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415

    return plugin_store_root() / "handoff" / RELAY_PLUGIN_ID


def _ensure_private_handoff_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for folder in (root.parent, root):
        if os.name != "nt":
            try:
                folder.chmod(0o700)
            except OSError:
                pass
        restrict_to_current_user(folder)
    return root


def _write_handoff_file(bundle_json: str) -> Path:
    """Atomically write ``bundle_json`` to a ``0600`` file in :func:`handoff_root`."""
    root = _ensure_private_handoff_dir(handoff_root())
    target = root / f".bundle-{uuid.uuid4().hex}.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".bundle-stage-", suffix=".tmp", dir=root)
    tmp_path = Path(tmp_name)
    try:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(bundle_json)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            try:
                tmp_path.chmod(0o600)
            except OSError:
                pass
        restrict_to_current_user(tmp_path)
        os.replace(tmp_path, target)
        restrict_to_current_user(target)
        return target
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise


def _structured_from_tool_result(raw: Any) -> dict[str, Any]:
    """Extract structured JSON content from a FastMCP ``ToolResult`` or dict."""
    if isinstance(raw, Mapping):
        sc = raw.get("structuredContent") or raw.get("structured_content")
        if isinstance(sc, Mapping):
            inner = sc.get("result")
            if isinstance(inner, Mapping):
                return dict(inner)
            if isinstance(inner, list):
                return {"entries": inner}
            return dict(sc)
        return dict(raw)
    sc = getattr(raw, "structured_content", None)
    if isinstance(sc, Mapping):
        inner = sc.get("result")
        if isinstance(inner, Mapping):
            return dict(inner)
        if isinstance(inner, list):
            return {"entries": inner}
        return dict(sc)
    content = getattr(raw, "content", None)
    if isinstance(content, list):
        for item in content:
            text = getattr(item, "text", None)
            if isinstance(text, str):
                stripped = text.strip()
                if stripped.startswith(("{", "[")):
                    try:
                        parsed = json.loads(stripped)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        return parsed
                    if isinstance(parsed, list):
                        return {"entries": parsed}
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


class RelayMcpCaller:
    """Calls ``clio-relay`` MCP tools through the active CLIO plugin page context.

    Starts ``clio-relay``'s MCP server on demand via :func:`_prepare_server`, so
    background upkeep and headless delegation work with nobody at the keyboard.
    """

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
            raise CarrierError(
                "relay_plugin_unavailable",
                f"The 'clio-relay' plugin is unavailable ({reason}).",
                detail={"status": status},
            )
        pages = await run_off_loop(declared_pages, self._app)
        row = next((page for page in pages if page.get("plugin") == RELAY_PLUGIN_ID), None)
        if row is None or not row.get("server"):
            raise CarrierError(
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
        if _is_tool_error(raw) or bool(structured.get("refusal")) or structured.get("ok") is False:
            reason = str(
                structured.get("reason")
                or structured.get("error")
                or structured.get("code")
                or "relay_tool_failed"
            ).strip()
            msg = str(structured.get("message") or _text_from_tool_result(raw))
            raise CarrierError(
                reason,
                f"clio-relay {tool_name} failed: {msg}",
                detail={"tool": tool_name, "response": structured},
            )
        return structured


_RelayMcpCaller = RelayMcpCaller


def _relay_plugin_data_dir() -> Path | None:
    try:
        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

        return plugin_data_dir(RELAY_PLUGIN_ID)
    except Exception:  # noqa: BLE001
        return None


def _candidate_sites_files() -> list[Path]:
    """Return candidate ``sites.yaml`` paths in priority order."""
    candidates: list[Path] = []
    env_sites = os.environ.get("CLIO_RELAY_SITES", "").strip()
    if env_sites:
        candidates.append(Path(env_sites).expanduser())

    env_cfg = os.environ.get("CLIO_RELAY_CONFIG_DIR", "").strip()
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser() / "sites.yaml")

    pdata = _relay_plugin_data_dir()
    if pdata is not None:
        candidates.append(pdata / "config" / "sites.yaml")
        candidates.append(pdata / "sites.yaml")

    try:
        candidates.append(Path(platformdirs.user_config_dir(RELAY_PLUGIN_ID)) / "sites.yaml")
    except Exception:  # noqa: BLE001
        pass

    candidates.append(Path.home() / ".config" / RELAY_PLUGIN_ID / "sites.yaml")
    return candidates


def list_configured_relay_sites(app: Any = None) -> list[dict[str, Any]]:
    """Return sanitized summaries of sites configured in ``clio-relay``'s ``sites.yaml``.

    Never opens SSH connections or exposes private key paths/secrets.
    """
    del app
    sites_file: Path | None = None
    for candidate in _candidate_sites_files():
        if candidate.is_file():
            sites_file = candidate
            break
    if sites_file is None:
        return []

    try:
        raw = yaml.safe_load(sites_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []

    if isinstance(raw, list):
        entries: Any = raw
    elif isinstance(raw, dict):
        entries = raw.get("sites")
        if entries is None:
            entries = raw
    else:
        return []

    summaries: list[dict[str, Any]] = []
    if isinstance(entries, dict):
        for raw_id, cfg in entries.items():
            site_id = str(raw_id or "").strip()
            if not site_id or not isinstance(cfg, dict):
                continue
            label = str(cfg.get("label") or cfg.get("name") or site_id).strip() or site_id
            sub_cfg = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}
            host = str(
                cfg.get("address")
                or cfg.get("host")
                or cfg.get("hostname")
                or cfg.get("ssh_host")
                or cfg.get("login_host")
                or sub_cfg.get("ssh_profile")
                or sub_cfg.get("host")
                or ""
            ).strip()
            adapter = str(cfg.get("adapter") or cfg.get("kind") or "").strip().lower()
            summaries.append({"id": site_id, "label": label, "host": host, "adapter": adapter})
    elif isinstance(entries, list):
        for cfg in entries:
            if not isinstance(cfg, dict):
                continue
            site_id = str(cfg.get("id") or cfg.get("name") or "").strip()
            if not site_id:
                continue
            label = str(cfg.get("label") or cfg.get("name") or site_id).strip() or site_id
            sub_cfg = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}
            host = str(
                cfg.get("address")
                or cfg.get("host")
                or cfg.get("hostname")
                or cfg.get("ssh_host")
                or cfg.get("login_host")
                or sub_cfg.get("ssh_profile")
                or sub_cfg.get("host")
                or ""
            ).strip()
            adapter = str(cfg.get("adapter") or cfg.get("kind") or "").strip().lower()
            summaries.append({"id": site_id, "label": label, "host": host, "adapter": adapter})

    summaries.sort(key=lambda item: item["id"])
    return summaries


def _site_entry_for(site_id: str, app: Any = None) -> dict[str, Any] | None:
    for entry in list_configured_relay_sites(app):
        if entry["id"] == site_id:
            return entry
    return None


def _site_label_for(site_id: str, app: Any = None) -> str:
    entry = _site_entry_for(site_id, app)
    if entry is not None:
        return str(entry.get("label") or site_id)
    return site_id


def _is_local_site(site_id: str, app: Any = None) -> bool:
    if site_id.strip().lower() == "local":
        return True
    entry = _site_entry_for(site_id, app)
    return bool(entry is not None and str(entry.get("adapter") or "").strip().lower() == "local")


def _map_refusal_to_problem_code(reason: str) -> SiteProblemCode:
    norm = reason.strip().lower()
    if norm in {"verb_not_implemented", "unsupported_adapter", "site_unsupported"}:
        return "site_unsupported"
    if norm in {"needs_sign_in", "auth_required", "sign_in_required"}:
        return "needs_sign_in"
    if norm in {"clio_not_installed", "clio_missing"}:
        return "clio_missing"
    if norm == "clio_outdated":
        return "clio_outdated"
    if norm == "policy_blocked":
        return "policy_blocked"
    return "unreachable"


def resolve_relay_env_and_binary() -> tuple[list[str], dict[str, str]]:
    """Locate the ``clio-relay`` CLI command and its config environment."""
    env = dict(os.environ)

    pdata = _relay_plugin_data_dir()
    if pdata is not None:
        cfg_dir = pdata / "config"
        sites_yaml = cfg_dir / "sites.yaml"
        if sites_yaml.is_file():
            env.setdefault("CLIO_RELAY_CONFIG_DIR", str(cfg_dir))
            env.setdefault("CLIO_RELAY_SITES", str(sites_yaml))
        elif (pdata / "sites.yaml").is_file():
            env.setdefault("CLIO_RELAY_CONFIG_DIR", str(pdata))
            env.setdefault("CLIO_RELAY_SITES", str(pdata / "sites.yaml"))
        state_dir = pdata / "state"
        if state_dir.is_dir():
            env.setdefault("CLIO_RELAY_STATE_DIR", str(state_dir))
        env.setdefault("CLIO_RELAY_HOME", str(pdata))

    env_bin = env.get("CLIO_RELAY_BIN", "").strip()
    if env_bin:
        return [env_bin], env

    exe_name = "clio-relay.exe" if sys.platform == "win32" else "clio-relay"
    search_roots = [
        clio_paths.user_data_dir() / "plugins",
        clio_paths.user_cache_dir() / "plugins",
    ]
    for root in search_roots:
        if not root.is_dir():
            continue
        for candidate in root.rglob(exe_name):
            if candidate.is_file():
                return [str(candidate)], env

    found = shutil.which("clio-relay")
    if found:
        return [found], env

    if importlib.util.find_spec("clio_relay") is not None:
        return [sys.executable, "-m", "clio_relay.cli"], env

    raise CarrierError(
        "relay_not_installed",
        "clio-relay CLI is not installed or not on PATH; install or enable the "
        "clio-relay plugin to share credentials with remote sites.",
    )


def _parse_json_stdout(stdout: str, *, context: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        raise CarrierError("invalid_response", f"clio-relay returned empty output for {context}")
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped[0] not in "{[":
            continue
        try:
            return json.loads(stripped)
        except ValueError:
            continue
    raise CarrierError("invalid_response", f"clio-relay returned non-JSON output for {context}")


def _extract_cli_refusal(stdout: str, stderr: str) -> tuple[str, str]:
    for stream in (stdout, stderr):
        text = (stream or "").strip()
        if not text:
            continue
        for candidate in (text, *reversed(text.splitlines())):
            stripped = candidate.strip()
            if not stripped.startswith("{"):
                continue
            try:
                parsed = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                reason = str(
                    parsed.get("reason") or parsed.get("error") or parsed.get("code") or ""
                ).strip()
                msg = str(parsed.get("message") or parsed.get("problem") or "").strip()
                if reason:
                    return reason, msg
    detail = (stderr or stdout or "").strip()
    if len(detail) > 400:
        detail = detail[:400] + "..."
    return "unreachable", detail


class RelayCarrier:
    """Vault ``Carrier`` for local site vaults and remote ``clio-relay`` sites."""

    def __init__(self, app: Any = None, *, timeout_s: float = _DEFAULT_TIMEOUT_S) -> None:
        self._app = app
        self._timeout_s = timeout_s

    def _open_local_site_vault(self) -> Vault:
        return Vault.open(clio_paths.site_vault_dir(), role="site")

    def _try_mcp_vault(self, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Invoke ``clio-relay``'s single ``vault`` tool via :class:`RelayMcpCaller`.

        Returns ``(False, {})`` only when ``app`` or the plugin page is unavailable so
        the caller may fall back to the ``clio-relay`` CLI. Relay tool refusals raise
        :class:`CarrierError` directly with relay's ``reason`` preserved.
        """
        if self._app is None:
            return False, {}
        state = getattr(self._app, "state", None)
        loop = getattr(state, "mcp_app_loop", None)
        if loop is None or not getattr(loop, "is_running", lambda: False)():
            return False, {}

        try:
            running = asyncio.get_running_loop()
            if running is loop:
                # Never deadlock the server event loop thread; fall through to CLI.
                return False, {}
        except RuntimeError:
            pass

        caller = RelayMcpCaller(self._app)
        future = asyncio.run_coroutine_threadsafe(caller.call("vault", arguments), loop)
        try:
            result = future.result(timeout=self._timeout_s)
            return True, result
        except TimeoutError as exc:
            future.cancel()
            raise CarrierError(
                "timeout",
                f"clio-relay vault {arguments.get('op', '')} timed out after {self._timeout_s:.0f}s",
            ) from exc
        except CarrierError as exc:
            if exc.reason == "relay_plugin_unavailable":
                return False, {}
            raise

    def _run_cli(
        self,
        args: list[str],
        *,
        context: str,
    ) -> Any:
        cmd_prefix, env = resolve_relay_env_and_binary()
        cmd = [*cmd_prefix, *args]
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "timeout": self._timeout_s,
            "env": env,
            "check": False,
        }
        if _WINDOWS_NO_WINDOW:
            kwargs["creationflags"] = _WINDOWS_NO_WINDOW

        try:
            proc = subprocess.run(cmd, **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise CarrierError(
                "timeout",
                f"clio-relay timed out after {self._timeout_s:.0f}s during {context}",
            ) from exc
        except OSError as exc:
            raise CarrierError(
                "unreachable",
                f"Unable to start clio-relay for {context}: {exc}",
            ) from exc

        if proc.returncode != 0:
            reason, msg = _extract_cli_refusal(proc.stdout, proc.stderr)
            raise CarrierError(
                reason,
                msg or f"clio-relay {context} failed (exit {proc.returncode})",
                detail={"returncode": proc.returncode},
            )
        parsed = _parse_json_stdout(proc.stdout, context=context)
        if isinstance(parsed, dict) and (parsed.get("refusal") or parsed.get("ok") is False):
            reason = str(
                parsed.get("reason") or parsed.get("error") or parsed.get("code") or "unreachable"
            ).strip()
            msg = str(
                parsed.get("message") or parsed.get("problem") or f"clio-relay {context} failed"
            )
            raise CarrierError(reason, msg, detail={"response": parsed})
        return parsed

    def where(self, site_id: str) -> SiteTargetStatus:
        """Probe the site vault directory and backend readiness."""
        label = _site_label_for(site_id, self._app)
        if _is_local_site(site_id, self._app):
            v = self._open_local_site_vault()
            posture = v.posture()
            store_kind: Literal["owner_file", "os_keyring"] = (
                "os_keyring" if posture.active_backend == "os_keyring" else "owner_file"
            )
            if posture.active_backend == "policy_blocked":
                return SiteTargetStatus(
                    site_id=site_id,
                    site_label=label,
                    supported=False,
                    vault_dir=str(v.directory),
                    store_kind=store_kind,
                    problem_code="policy_blocked",
                    problem=posture.host_reason or "Local site vault is blocked by policy.",
                )
            return SiteTargetStatus(
                site_id=site_id,
                site_label=label,
                supported=True,
                vault_dir=str(v.directory),
                store_kind=store_kind,
            )

        try:
            used_mcp, payload = self._try_mcp_vault({"site": site_id, "op": "where"})
            if not used_mcp:
                raw_cli = self._run_cli(
                    ["vault", "where", "--site", site_id],
                    context=f"vault where ({site_id})",
                )
                payload = raw_cli if isinstance(raw_cli, dict) else {}
        except CarrierError as exc:
            return SiteTargetStatus(
                site_id=site_id,
                site_label=label,
                supported=False,
                problem_code=_map_refusal_to_problem_code(exc.reason),
                problem=exc.message,
            )

        if not isinstance(payload, dict) or not payload:
            raise CarrierError(
                "invalid_response",
                f"clio-relay vault where ({site_id}) returned invalid payload",
            )
        raw_store = str(payload.get("store_kind") or payload.get("active_backend") or "owner_file")
        store_kind_out: Literal["owner_file", "os_keyring"] = (
            "os_keyring" if raw_store == "os_keyring" else "owner_file"
        )
        raw_problem_code = payload.get("problem_code") or payload.get("reason")
        problem_code: SiteProblemCode | None = (
            _map_refusal_to_problem_code(str(raw_problem_code)) if raw_problem_code else None
        )
        supported = bool(payload.get("supported", problem_code is None))
        return SiteTargetStatus(
            site_id=str(payload.get("site_id") or site_id),
            site_label=str(payload.get("site_label") or payload.get("label") or label),
            supported=supported,
            vault_dir=str(payload.get("vault_dir") or ""),
            store_kind=store_kind_out,
            problem_code=None if supported else (problem_code or "unreachable"),
            problem=str(
                payload.get("problem") or payload.get("host_reason") or payload.get("message") or ""
            ),
        )

    def send(self, site_id: str, bundle: Bundle) -> ReceiveReport:
        """Deliver a credential ``Bundle`` to ``site_id`` via local vault or ``0600`` handoff file."""
        if _is_local_site(site_id, self._app):
            return self._open_local_site_vault().receive(bundle)

        bundle_json = bundle.model_dump_json(by_alias=True)
        handoff_file = _write_handoff_file(bundle_json)
        try:
            used_mcp, payload = self._try_mcp_vault(
                {
                    "site": site_id,
                    "op": "receive",
                    "handoff_path": str(handoff_file),
                }
            )
            if not used_mcp:
                payload = self._run_cli(
                    [
                        "vault",
                        "receive",
                        "--site",
                        site_id,
                        "--handoff-file",
                        str(handoff_file),
                    ],
                    context=f"vault receive ({site_id})",
                )
        finally:
            handoff_file.unlink(missing_ok=True)
        return ReceiveReport.model_validate(payload)

    def remove(self, site_id: str, delegation_id: str) -> int:
        """Release all site vault entries belonging to ``delegation_id``."""
        if _is_local_site(site_id, self._app):
            return self._open_local_site_vault().release(delegation_id)

        used_mcp, payload = self._try_mcp_vault(
            {
                "site": site_id,
                "op": "release",
                "delegation_id": delegation_id,
            }
        )
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "release", "--site", site_id, "--delegation", delegation_id],
                context=f"vault release ({site_id}, {delegation_id})",
            )
        if isinstance(payload, int) and not isinstance(payload, bool):
            return payload
        if isinstance(payload, dict):
            count = payload.get("entries_released", payload.get("removed", 0))
            return int(count) if count is not None else 0
        raise CarrierError(
            "invalid_response",
            f"clio-relay vault release ({site_id}) returned invalid count",
        )

    def list_remote(self, site_id: str) -> list[CredentialInfo]:
        """List non-secret credential metadata currently stored in the site vault."""
        if _is_local_site(site_id, self._app):
            return self._open_local_site_vault().list(include_external=False)

        used_mcp, payload = self._try_mcp_vault({"site": site_id, "op": "list"})
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "list", "--site", site_id],
                context=f"vault list ({site_id})",
            )
        rows = payload.get("entries", []) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise CarrierError(
                "invalid_response",
                f"clio-relay vault list ({site_id}) returned invalid list",
            )
        return [CredentialInfo.model_validate(item) for item in rows]


def get_relay_carrier(app: Any = None) -> RelayCarrier:
    """Return a :class:`RelayCarrier` bound to ``app`` when provided."""
    return RelayCarrier(app=app)


__all__ = [
    "CarrierError",
    "RELAY_PLUGIN_ID",
    "RelayCarrier",
    "RelayMcpCaller",
    "get_relay_carrier",
    "handoff_root",
    "list_configured_relay_sites",
    "resolve_relay_env_and_binary",
]
