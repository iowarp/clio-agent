"""clio-relay carrier for delegating token-vault credentials to remote sites.

Implements :class:`clio_agent.vault.delegate.Carrier` over ``clio-relay``:

1. If an attached FastAPI ``app`` exposes ``clio-relay`` vault tools through its
   mounted MCP gateway (``vault_where``, ``vault_send``, ``vault_remove``,
   ``vault_list``), those tools are invoked.
2. Otherwise, the ``clio-relay`` CLI subprocess is invoked directly
   (``clio-relay vault where|send|remove|list --site <site>``), streaming
   ``Bundle`` payloads exclusively over **stdin** — never ``argv`` or
   ``os.environ``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import platformdirs
import yaml
from clio_schemas.vault import (
    Bundle,
    CredentialInfo,
    ReceiveReport,
    SiteTargetStatus,
)

from clio_agent import paths as clio_paths

_DEFAULT_TIMEOUT_S = 60.0
_WINDOWS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _relay_plugin_data_dir() -> Path | None:
    try:
        from clio_agent.plugins.paths import plugin_data_dir  # noqa: PLC0415

        return plugin_data_dir("clio-relay")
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
        candidates.append(Path(platformdirs.user_config_dir("clio-relay")) / "sites.yaml")
    except Exception:  # noqa: BLE001
        pass

    candidates.append(Path.home() / ".config" / "clio-relay" / "sites.yaml")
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

    if not isinstance(raw, dict):
        return []

    entries = raw.get("sites")
    if entries is None:
        entries = raw

    summaries: list[dict[str, Any]] = []
    if isinstance(entries, dict):
        for raw_id, cfg in entries.items():
            site_id = str(raw_id or "").strip()
            if not site_id or not isinstance(cfg, dict):
                continue
            label = str(cfg.get("label") or cfg.get("name") or site_id).strip() or site_id
            host = str(
                cfg.get("host")
                or cfg.get("hostname")
                or cfg.get("ssh_host")
                or cfg.get("login_host")
                or ""
            ).strip()
            summaries.append({"id": site_id, "label": label, "host": host})
    elif isinstance(entries, list):
        for cfg in entries:
            if not isinstance(cfg, dict):
                continue
            site_id = str(cfg.get("id") or cfg.get("name") or "").strip()
            if not site_id:
                continue
            label = str(cfg.get("label") or cfg.get("name") or site_id).strip() or site_id
            host = str(
                cfg.get("host")
                or cfg.get("hostname")
                or cfg.get("ssh_host")
                or cfg.get("login_host")
                or ""
            ).strip()
            summaries.append({"id": site_id, "label": label, "host": host})

    summaries.sort(key=lambda item: item["id"])
    return summaries


def _site_label_for(site_id: str, app: Any = None) -> str:
    for entry in list_configured_relay_sites(app):
        if entry["id"] == site_id:
            return str(entry.get("label") or site_id)
    return site_id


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

    raise RuntimeError(
        "clio-relay CLI is not installed or not on PATH; install or enable the "
        "clio-relay plugin to share credentials with remote sites."
    )


def _parse_json_stdout(stdout: str, *, context: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        raise RuntimeError(f"clio-relay returned empty output for {context}")
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Fall back to the final JSON line if leading log lines were printed.
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped[0] not in "{[":
            continue
        try:
            return json.loads(stripped)
        except ValueError:
            continue
    raise RuntimeError(f"clio-relay returned non-JSON output for {context}")


def _extract_mcp_result(raw: Any) -> Any:
    """Unwrap common FastMCP / gateway tool response shapes into plain JSON data."""
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        return _parse_json_stdout(raw, context="mcp vault call")
    for attr in ("structured_content", "data"):
        val = getattr(raw, attr, None)
        if isinstance(val, (dict, list)):
            return val
    content = getattr(raw, "content", None)
    if isinstance(content, list):
        for block in content:
            text = getattr(block, "text", None)
            if isinstance(text, str) and text.strip():
                return _parse_json_stdout(text, context="mcp vault call")
    raise RuntimeError("clio-relay MCP tool returned an unreadable vault response")


class RelayCarrier:
    """Vault ``Carrier`` backed by ``clio-relay`` MCP tools or CLI subprocesses."""

    def __init__(self, app: Any = None, *, timeout_s: float = _DEFAULT_TIMEOUT_S) -> None:
        self._app = app
        self._timeout_s = timeout_s

    def _try_mcp_call(self, action: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        """Attempt an MCP vault call when ``app`` has ``clio-relay`` vault tools mounted."""
        if self._app is None:
            return False, None
        state = getattr(self._app, "state", None)
        agent = getattr(state, "agent", None)
        executor = getattr(agent, "_tool_executor", None)
        loop = getattr(state, "mcp_app_loop", None)
        if executor is None or loop is None or not getattr(loop, "is_running", lambda: False)():
            return False, None

        try:
            running = asyncio.get_running_loop()
            if running is loop:
                # Never deadlock the event loop thread; fall through to CLI.
                return False, None
        except RuntimeError:
            pass

        tool_names: list[str] = []
        list_fn = getattr(executor, "list_tool_names", None)
        if callable(list_fn):
            try:
                tool_names = [str(n) for n in list_fn()]
            except Exception:  # noqa: BLE001
                tool_names = []
        if not tool_names:
            raw_tools = getattr(executor, "_tools", None)
            if isinstance(raw_tools, dict):
                tool_names = [str(n) for n in raw_tools]

        suffix = f"vault_{action}"
        matched: str | None = None
        for name in tool_names:
            lower = name.lower()
            if ("relay" in lower) and (
                lower.endswith(f"_{suffix}") or lower.endswith(f".{suffix}") or lower == suffix
            ):
                matched = name
                break
        if matched is None:
            return False, None

        call_fn = getattr(executor, "call", None)
        if not callable(call_fn):
            return False, None

        future = asyncio.run_coroutine_threadsafe(call_fn(matched, arguments), loop)
        raw = future.result(timeout=self._timeout_s)
        return True, _extract_mcp_result(raw)

    def _run_cli(
        self,
        args: list[str],
        *,
        stdin_text: str | None = None,
        context: str,
    ) -> Any:
        cmd_prefix, env = resolve_relay_env_and_binary()
        cmd = [*cmd_prefix, *args]
        kwargs: dict[str, Any] = {
            "input": stdin_text,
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
            raise RuntimeError(
                f"clio-relay timed out after {self._timeout_s:.0f}s during {context}"
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"Unable to start clio-relay for {context}: {exc}") from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            if len(detail) > 400:
                detail = detail[:400] + "..."
            raise RuntimeError(
                f"clio-relay {context} failed (exit {proc.returncode})"
                + (f": {detail}" if detail else "")
            )
        return _parse_json_stdout(proc.stdout, context=context)

    def where(self, site_id: str) -> SiteTargetStatus:
        """Probe the remote site vault directory and backend readiness."""
        used_mcp, payload = self._try_mcp_call("where", {"site": site_id})
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "where", "--site", site_id],
                context=f"vault where ({site_id})",
            )
        if not isinstance(payload, dict):
            raise RuntimeError(f"clio-relay vault where ({site_id}) returned invalid payload")
        if "site_id" in payload:
            return SiteTargetStatus.model_validate(payload)
        raw_store = str(payload.get("store_kind") or payload.get("active_backend") or "owner_file")
        store_kind: Literal["owner_file", "os_keyring"] = (
            "os_keyring" if raw_store == "os_keyring" else "owner_file"
        )
        return SiteTargetStatus(
            site_id=site_id,
            site_label=str(payload.get("label") or _site_label_for(site_id, self._app) or site_id),
            supported=bool(payload.get("supported", True)),
            vault_dir=str(payload.get("vault_dir") or ""),
            store_kind=store_kind,
            problem_code=payload.get("problem_code"),
            problem=str(payload.get("problem") or payload.get("host_reason") or ""),
        )

    def send(self, site_id: str, bundle: Bundle) -> ReceiveReport:
        """Deliver a credential ``Bundle`` to ``site_id`` via stdin (never argv/env)."""
        bundle_json = bundle.model_dump_json(by_alias=True)
        used_mcp, payload = self._try_mcp_call(
            "send",
            {"site": site_id, "bundle": json.loads(bundle_json)},
        )
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "send", "--site", site_id],
                stdin_text=bundle_json,
                context=f"vault send ({site_id})",
            )
        return ReceiveReport.model_validate(payload)

    def remove(self, site_id: str, delegation_id: str) -> int:
        """Release all site vault entries belonging to ``delegation_id``."""
        used_mcp, payload = self._try_mcp_call(
            "remove",
            {"site": site_id, "delegation_id": delegation_id},
        )
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "remove", "--site", site_id, "--delegation", delegation_id],
                context=f"vault remove ({site_id}, {delegation_id})",
            )
        if isinstance(payload, int) and not isinstance(payload, bool):
            return payload
        if isinstance(payload, dict):
            count = payload.get("entries_released", payload.get("removed", 0))
            return int(count) if count is not None else 0
        raise RuntimeError(f"clio-relay vault remove ({site_id}) returned invalid count")

    def list_remote(self, site_id: str) -> list[CredentialInfo]:
        """List non-secret credential metadata currently stored in the site vault."""
        used_mcp, payload = self._try_mcp_call("list", {"site": site_id})
        if not used_mcp:
            payload = self._run_cli(
                ["vault", "list", "--site", site_id],
                context=f"vault list ({site_id})",
            )
        rows = payload.get("entries", []) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise RuntimeError(f"clio-relay vault list ({site_id}) returned invalid list")
        return [CredentialInfo.model_validate(item) for item in rows]


def get_relay_carrier(app: Any = None) -> RelayCarrier:
    """Return a :class:`RelayCarrier` bound to ``app`` when provided."""
    return RelayCarrier(app=app)


__all__ = [
    "RelayCarrier",
    "get_relay_carrier",
    "list_configured_relay_sites",
    "resolve_relay_env_and_binary",
]
