"""Strict hosted Windows native CLIO Desktop candidate-bundle proof harness (no rebuild).

Reuses a single builder-produced `clio-windows-candidate-bundle` artifact containing
`artifact-manifest.json`, `nsis_installer`, `runtime_archive`, and pack metadata,
stages the runtime archive into `CLIO_INSTALL_DOWNLOADS`, validates exact identity,
and drives the installed native `clio-desktop.exe` through:

  1. Exact candidate-bundle identity & local `CLIO_INSTALL_DOWNLOADS` unpack verification.
  2. `other_lease_quit_external_peer` — surviving real external `clio_agent` client
     (copied from the verified runtime outside `<install>`), strict `<3.0s` graceful Quit,
     zero forced cleanup/escalation/reconnects, surviving peer CTE activity + logging,
     final clean `release_runtime_client()`, `clio-runtime.log` growth, zero final survivors.
  3. `other_lease_quit_bundled_peer` — same full lifecycle with a real bundled-runtime peer.
  4. `last_client_quit` — cold native launch, Win32/WebView2 startup timing & composer focus,
     controlled local OpenAI-compatible provider, first ACTUAL typed Send through WebView2
     composer & rendered assistant reply in `[role="log"][aria-label="Conversation"]`, live
     `clio-relay` MCP verification, strict `<3.0s` graceful Quit, zero forced cleanup/survivors.
  5. `reopen_recovery` — warm relaunch on the exact same home after `last_client_quit`,
     startup focus/timing, durable session + message recovery, strict second `<3.0s` Quit,
     zero forced cleanup/survivors.

Proof-only harness — kept strictly separate from product code.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import uuid
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psutil
from websockets.sync.client import connect as ws_connect


HARD_QUIT_BUDGET_SECONDS = 3.0
USABILITY_FIRST_TEXT_TARGET_SECONDS = 2.0
MODEL_ID = "clio-scripted"
PROVIDER_ID = "lm_studio"
PRESET_ID = "lm_studio"
MCP_PROBE_PROMPT_TAG = "MCP_WORKSPACE_READ_PROBE"
MCP_PROBE_FILENAME = "mcp_liveness_probe.txt"
WEBVIEW2_POLICY_SUBKEY = (
    r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
)
_SAFE_ASSET_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


# ---------------------------------------------------------------------------
# Basic helpers & self-contained controlled OpenAI-compatible model server
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    """Reserve a contiguous block of `span` free loopback TCP ports for clio-core."""
    for base in range(19100, 58000, span + 2):
        sockets: list[socket.socket] = []
        try:
            for offset in range(span):
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.bind(("127.0.0.1", base + offset))
                sockets.append(s)
            return base
        except OSError:
            continue
        finally:
            for s in sockets:
                s.close()
    raise RuntimeError(f"Unable to reserve {span} contiguous loopback ports")


def _call_json(
    url: str,
    token: str | None = None,
    method: str = "GET",
    body: Any = None,
    timeout: float = 20.0,
) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(url, data=data, headers=headers, method=method), timeout=timeout) as reply:
        raw = reply.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


def _call_when_up(
    url: str,
    token: str,
    method: str,
    body: Any,
    deadline: float,
) -> Any:
    while True:
        try:
            return _call_json(url, token, method=method, body=body)
        except HTTPError as err:
            if err.code != 503 or time.monotonic() >= deadline:
                detail = err.read().decode("utf-8", errors="replace")[:2000]
                raise RuntimeError(f"{method} {url} -> {err.code}: {detail}") from err
        except (URLError, ConnectionError, TimeoutError):
            if time.monotonic() >= deadline:
                raise
        time.sleep(0.5)


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("text")
        )
    return ""


class ControlledModelServer:
    """Self-contained stdlib OpenAI-compatible local model server (streaming + non-streaming)."""

    def __init__(self, expected_token: str, model_id: str = MODEL_ID) -> None:
        self.expected_token = expected_token
        self.model_id = model_id
        self.lock = threading.Lock()
        self.start_monotonic = time.perf_counter()
        self.discovery_journal: list[dict[str, Any]] = []
        self.journal: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                norm = self.path.split("?", 1)[0].rstrip("/")
                mono_s = round(time.perf_counter() - parent.start_monotonic, 3)
                if norm == "/api/v1/models":
                    with parent.lock:
                        parent.discovery_journal.append({"path": self.path, "schema": "lm_studio_v1", "monotonic_s": mono_s})
                    self._send_json(
                        200,
                        {
                            "models": [
                                {
                                    "id": parent.model_id,
                                    "key": parent.model_id,
                                    "type": "llm",
                                    "max_context_length": 131072,
                                    "loaded_context_length": 131072,
                                    "trained_for_tool_use": True,
                                    "capabilities": {"vision": False},
                                    "loaded_instances": [
                                        {"id": parent.model_id, "config": {"context_length": 131072}}
                                    ],
                                }
                            ]
                        },
                    )
                    return
                if norm == "/api/v0/models":
                    with parent.lock:
                        parent.discovery_journal.append({"path": self.path, "schema": "lm_studio_v0", "monotonic_s": mono_s})
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": parent.model_id,
                                    "object": "model",
                                    "type": "llm",
                                    "state": "loaded",
                                    "max_context_length": 131072,
                                    "loaded_context_length": 131072,
                                    "capabilities": ["tool_use"],
                                }
                            ],
                        },
                    )
                    return
                if norm in ("/v1/models", "/models"):
                    with parent.lock:
                        parent.discovery_journal.append({"path": self.path, "schema": "openai", "monotonic_s": mono_s})
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": parent.model_id,
                                    "object": "model",
                                    "owned_by": "clio-proof",
                                    "context_length": 131072,
                                    "max_context_length": 131072,
                                }
                            ],
                        },
                    )
                    return
                self._send_json(404, {"error": f"unknown path {self.path}"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                req = json.loads(raw.decode("utf-8", errors="replace"))
                messages = req.get("messages") or []
                user_msgs = [
                    _message_text(m.get("content"))
                    for m in messages
                    if isinstance(m, dict) and m.get("role") == "user"
                ]
                tool_msgs = [
                    _message_text(m.get("content"))
                    for m in messages
                    if isinstance(m, dict) and m.get("role") == "tool"
                ]
                latest_user = user_msgs[-1] if user_msgs else ""
                tools = req.get("tools") or []
                offered = [
                    str((t.get("function") or {}).get("name") or t.get("name") or "")
                    for t in tools
                    if isinstance(t, dict)
                ]
                stream = bool(req.get("stream"))
                tool_calls: list[dict[str, Any]] = []

                if MCP_PROBE_PROMPT_TAG in latest_user:
                    if not tool_msgs:
                        read_tool = next(
                            (name for name in offered if name.endswith("read_file")),
                            "read_file",
                        )
                        reply_text = "Reading workspace probe file."
                        tool_calls = [
                            {
                                "id": f"call_{uuid.uuid4().hex[:12]}",
                                "type": "function",
                                "function": {
                                    "name": read_tool,
                                    "arguments": json.dumps({"path": MCP_PROBE_FILENAME}),
                                },
                            }
                        ]
                    else:
                        reply_text = f"Workspace read complete: {tool_msgs[-1][:400]}"
                elif parent.expected_token in latest_user:
                    reply_text = f"Controlled native reply confirmed: {parent.expected_token}."
                else:
                    reply_text = f"Controlled summary reply ({parent.expected_token})."

                finish_reason = "tool_calls" if tool_calls else "stop"

                with parent.lock:
                    parent.journal.append(
                        {
                            "path": self.path,
                            "monotonic_s": round(time.perf_counter() - parent.start_monotonic, 3),
                            "model": req.get("model"),
                            "stream": stream,
                            "latest_user": latest_user[:300],
                            "offered_tools_count": len(offered),
                            "tool_calls": [c["function"]["name"] for c in tool_calls],
                            "finish_reason": finish_reason,
                            "reply_text": reply_text,
                        }
                    )

                comp_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
                now = int(time.time())
                if stream:
                    chunks: list[dict[str, Any]] = [
                        {
                            "id": comp_id,
                            "object": "chat.completion.chunk",
                            "created": now,
                            "model": parent.model_id,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": ""},
                                    "finish_reason": None,
                                }
                            ],
                        },
                    ]
                    if reply_text:
                        chunks.append(
                            {
                                "id": comp_id,
                                "object": "chat.completion.chunk",
                                "created": now,
                                "model": parent.model_id,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": reply_text},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                        )
                    for idx, call in enumerate(tool_calls):
                        chunks.append(
                            {
                                "id": comp_id,
                                "object": "chat.completion.chunk",
                                "created": now,
                                "model": parent.model_id,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"tool_calls": [{"index": idx, **call}]},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                        )
                    chunks.append(
                        {
                            "id": comp_id,
                            "object": "chat.completion.chunk",
                            "created": now,
                            "model": parent.model_id,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": finish_reason,
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 16,
                                "completion_tokens": 12,
                                "total_tokens": 28,
                            },
                        }
                    )
                    body = b"".join(
                        f"data: {json.dumps(c)}\n\n".encode("utf-8") for c in chunks
                    ) + b"data: [DONE]\n\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    msg_payload: dict[str, Any] = {
                        "role": "assistant",
                        "content": reply_text or None,
                    }
                    if tool_calls:
                        msg_payload["tool_calls"] = tool_calls
                    self._send_json(
                        200,
                        {
                            "id": comp_id,
                            "object": "chat.completion",
                            "created": now,
                            "model": parent.model_id,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": msg_payload,
                                    "finish_reason": finish_reason,
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 16,
                                "completion_tokens": 12,
                                "total_tokens": 28,
                            },
                        },
                    )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def snapshot_journal(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.journal)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------
# Schema 1 candidate bundle identity validation & pre-NSIS CLIO_INSTALL_DOWNLOADS
# ---------------------------------------------------------------------------


def _resolve_bundle_relpath(bundle_root: Path, rel: Any, field_name: str) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise RuntimeError(f"artifact-manifest.json missing non-empty string at {field_name}")
    root_resolved = bundle_root.resolve()
    candidate = (root_resolved / rel.strip()).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise RuntimeError(
            f"artifact-manifest.json {field_name}={rel!r} escapes bundle root {root_resolved}"
        ) from exc
    if not candidate.is_file():
        raise RuntimeError(f"artifact-manifest.json {field_name}={rel!r} not found at {candidate}")
    return candidate


def _require_hex_sha(value: Any, pattern: re.Pattern[str], field_name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value.strip().lower()):
        raise RuntimeError(f"Invalid digest/commit at {field_name}: {value!r}")
    return value.strip().lower()


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RuntimeError(f"Invalid positive integer at {field_name}: {value!r}")
    return int(value)


def _validate_pack_content(
    pack: Any, *, archive_sha: str, archive_bytes: int, source_label: str
) -> tuple[dict[str, Any], str]:
    """Validate `install/pack-gact-runtime.ps1` schema: archive, asset, archive_bytes, sha256."""
    if not isinstance(pack, dict):
        raise RuntimeError(f"{source_label} must be a JSON object")
    archive = pack.get("archive")
    if archive != "gact-runtime.tar.zst":
        raise RuntimeError(
            f"{source_label} archive={archive!r} (expected 'gact-runtime.tar.zst')"
        )
    asset = pack.get("asset")
    if not isinstance(asset, str) or not _SAFE_ASSET_RE.fullmatch(asset.strip()):
        raise RuntimeError(
            f"{source_label} missing valid safe asset filename required for CLIO_INSTALL_DOWNLOADS: {asset!r}"
        )
    asset_name = asset.strip()
    pack_bytes = _require_positive_int(pack.get("archive_bytes"), f"{source_label}.archive_bytes")
    if pack_bytes != archive_bytes:
        raise RuntimeError(
            f"{source_label} archive_bytes ({pack_bytes}) != runtime_archive size_bytes ({archive_bytes})"
        )
    pack_sha = _require_hex_sha(pack.get("sha256"), _HEX64_RE, f"{source_label}.sha256")
    if pack_sha != archive_sha:
        raise RuntimeError(
            f"{source_label} sha256 ({pack_sha}) != runtime_archive sha256 ({archive_sha})"
        )
    return pack, asset_name


def validate_candidate_bundle(
    bundle_dir: Path,
    *,
    expected_desktop_sha: str,
    expected_agent_sha: str,
) -> dict[str, Any]:
    """Strictly validate Schema 1 `artifact-manifest.json`, both exact pins, file digests/sizes, and pack identity."""
    exp_desktop = _require_hex_sha(expected_desktop_sha, _HEX40_RE, "--expected-desktop-sha")
    exp_agent = _require_hex_sha(expected_agent_sha, _HEX40_RE, "--expected-agent-sha")

    manifest_candidates = [p for p in bundle_dir.rglob("artifact-manifest.json") if p.is_file()]
    if len(manifest_candidates) != 1:
        raise RuntimeError(
            f"Expected exactly 1 artifact-manifest.json in {bundle_dir}, found {[str(p) for p in manifest_candidates]}"
        )
    manifest_path = manifest_candidates[0].resolve()
    bundle_root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RuntimeError(f"{manifest_path} is not a JSON object")

    schema_ver = manifest.get("schema_version", manifest.get("schema"))
    if isinstance(schema_ver, bool) or schema_ver != 1:
        raise RuntimeError(
            f"Unsupported artifact-manifest.json schema version: {schema_ver!r} (expected Schema 1)"
        )

    pins = manifest.get("pins")
    if not isinstance(pins, dict):
        raise RuntimeError("artifact-manifest.json missing required 'pins' object")
    clio_agent_pin = pins.get("clio_agent")
    gact_tui_pin = pins.get("gact_tui")
    if not isinstance(clio_agent_pin, dict) or not isinstance(gact_tui_pin, dict):
        raise RuntimeError("artifact-manifest.json pins must contain 'clio_agent' and 'gact_tui' objects")

    manifest_agent_sha = _require_hex_sha(
        clio_agent_pin.get("commit"), _HEX40_RE, "pins.clio_agent.commit"
    )
    manifest_desktop_sha = _require_hex_sha(
        gact_tui_pin.get("commit"), _HEX40_RE, "pins.gact_tui.commit"
    )
    if manifest_agent_sha != exp_agent:
        raise RuntimeError(
            f"Exact clio_agent pin mismatch: manifest pins.clio_agent.commit={manifest_agent_sha} expected={exp_agent}"
        )
    if manifest_desktop_sha != exp_desktop:
        raise RuntimeError(
            f"Exact gact_tui pin mismatch: manifest pins.gact_tui.commit={manifest_desktop_sha} expected={exp_desktop}"
        )

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        raise RuntimeError("artifact-manifest.json missing required 'artifacts' object")

    # 1. artifacts.nsis_installer.{file, sha256, size_bytes}
    nsis_entry = artifacts.get("nsis_installer")
    if not isinstance(nsis_entry, dict):
        raise RuntimeError("artifact-manifest.json missing artifacts.nsis_installer")
    installer_path = _resolve_bundle_relpath(
        bundle_root, nsis_entry.get("file"), "artifacts.nsis_installer.file"
    )
    exp_inst_sha = _require_hex_sha(
        nsis_entry.get("sha256"), _HEX64_RE, "artifacts.nsis_installer.sha256"
    )
    exp_inst_bytes = _require_positive_int(
        nsis_entry.get("size_bytes"), "artifacts.nsis_installer.size_bytes"
    )
    installer_sha = _file_sha256(installer_path)
    installer_bytes = installer_path.stat().st_size
    if installer_sha != exp_inst_sha:
        raise RuntimeError(
            f"nsis_installer SHA-256 mismatch: actual={installer_sha} manifest={exp_inst_sha}"
        )
    if installer_bytes != exp_inst_bytes:
        raise RuntimeError(
            f"nsis_installer size_bytes mismatch: actual={installer_bytes} manifest={exp_inst_bytes}"
        )

    # 2. artifacts.runtime_archive.{file, sha256, size_bytes}
    arch_entry = artifacts.get("runtime_archive")
    if not isinstance(arch_entry, dict):
        raise RuntimeError("artifact-manifest.json missing artifacts.runtime_archive")
    archive_path = _resolve_bundle_relpath(
        bundle_root, arch_entry.get("file"), "artifacts.runtime_archive.file"
    )
    exp_arch_sha = _require_hex_sha(
        arch_entry.get("sha256"), _HEX64_RE, "artifacts.runtime_archive.sha256"
    )
    exp_arch_bytes = _require_positive_int(
        arch_entry.get("size_bytes"), "artifacts.runtime_archive.size_bytes"
    )
    archive_sha = _file_sha256(archive_path)
    archive_bytes = archive_path.stat().st_size
    if archive_sha != exp_arch_sha:
        raise RuntimeError(
            f"runtime_archive SHA-256 mismatch: actual={archive_sha} manifest={exp_arch_sha}"
        )
    if archive_bytes != exp_arch_bytes:
        raise RuntimeError(
            f"runtime_archive size_bytes mismatch: actual={archive_bytes} manifest={exp_arch_bytes}"
        )

    # 3. artifacts.pack_manifest.{file, sha256, content}
    pack_entry = artifacts.get("pack_manifest")
    if not isinstance(pack_entry, dict):
        raise RuntimeError("artifact-manifest.json missing artifacts.pack_manifest")
    pack_file_path = _resolve_bundle_relpath(
        bundle_root, pack_entry.get("file"), "artifacts.pack_manifest.file"
    )
    exp_pack_sha = _require_hex_sha(
        pack_entry.get("sha256"), _HEX64_RE, "artifacts.pack_manifest.sha256"
    )
    actual_pack_sha = _file_sha256(pack_file_path)
    if actual_pack_sha != exp_pack_sha:
        raise RuntimeError(
            f"pack_manifest SHA-256 mismatch: actual={actual_pack_sha} manifest={exp_pack_sha}"
        )
    pack_file_json = json.loads(pack_file_path.read_text(encoding="utf-8"))
    pack_content, pack_asset = _validate_pack_content(
        pack_entry.get("content"),
        archive_sha=archive_sha,
        archive_bytes=archive_bytes,
        source_label="artifacts.pack_manifest.content",
    )
    if pack_file_json != pack_content:
        raise RuntimeError(
            f"pack_manifest file JSON differs from artifacts.pack_manifest.content: "
            f"file={pack_file_json!r} content={pack_content!r}"
        )

    return {
        "schema_version": schema_ver,
        "manifest_path": str(manifest_path),
        "manifest": manifest,
        "installer_path": installer_path,
        "installer_sha256": installer_sha,
        "installer_bytes": installer_bytes,
        "archive_path": archive_path,
        "archive_sha256": archive_sha,
        "archive_bytes": archive_bytes,
        "pack_manifest_path": pack_file_path,
        "pack_manifest_sha256": actual_pack_sha,
        "pack_manifest_content": pack_content,
        "pack_asset": pack_asset,
        "manifest_desktop_sha": manifest_desktop_sha,
        "manifest_agent_sha": manifest_agent_sha,
    }


def stage_downloads_before_install(
    bundle_info: dict[str, Any], downloads_dir: Path
) -> dict[str, Any]:
    """Stage the verified runtime archive as `<downloads_dir>/<pack.asset>` BEFORE running silent NSIS."""
    downloads_dir.mkdir(parents=True, exist_ok=True)
    staged_path = downloads_dir / bundle_info["pack_asset"]
    shutil.copy2(bundle_info["archive_path"], staged_path)
    if _file_sha256(staged_path) != bundle_info["archive_sha256"]:
        raise RuntimeError("Staged CLIO_INSTALL_DOWNLOADS archive failed SHA-256 verification")
    if staged_path.stat().st_size != bundle_info["archive_bytes"]:
        raise RuntimeError("Staged CLIO_INSTALL_DOWNLOADS archive failed byte-size verification")
    return {
        "staged_download_dir": str(downloads_dir.resolve()),
        "staged_archive_path": str(staged_path.resolve()),
    }


def validate_installed_pack(
    install_dir: Path, bundle_info: dict[str, Any]
) -> dict[str, Any]:
    """Verify installed `gact-runtime.pack.json` matches bundle `artifacts.pack_manifest` file & content."""
    candidates = [
        install_dir / "gact-runtime.pack.json",
        install_dir / "resources" / "gact-runtime.pack.json",
    ]
    pack_path = next((p for p in candidates if p.is_file()), None)
    if pack_path is None:
        raise RuntimeError(
            f"Installed gact-runtime.pack.json not found in {[str(p) for p in candidates]}"
        )
    installed_sha = _file_sha256(pack_path)
    installed_json = json.loads(pack_path.read_text(encoding="utf-8"))
    _validate_pack_content(
        installed_json,
        archive_sha=bundle_info["archive_sha256"],
        archive_bytes=bundle_info["archive_bytes"],
        source_label=str(pack_path),
    )
    if installed_sha != bundle_info["pack_manifest_sha256"]:
        raise RuntimeError(
            f"Installed gact-runtime.pack.json SHA-256 ({installed_sha}) != "
            f"bundle pack_manifest SHA-256 ({bundle_info['pack_manifest_sha256']})"
        )
    if installed_json != bundle_info["pack_manifest_content"]:
        raise RuntimeError(
            f"Installed gact-runtime.pack.json content differs from bundle pack_manifest.content: "
            f"installed={installed_json!r} bundle={bundle_info['pack_manifest_content']!r}"
        )
    return {
        "installed_pack_path": str(pack_path),
        "installed_pack_sha256": installed_sha,
        "pack": installed_json,
    }


# ---------------------------------------------------------------------------
# Win32 window visibility/focus & WebView2 CDP helpers
# ---------------------------------------------------------------------------


_user32 = ctypes.windll.user32


def _pid_and_descendants(root_pid: int) -> set[int]:
    pids = {root_pid}
    try:
        proc = psutil.Process(root_pid)
        for child in proc.children(recursive=True):
            pids.add(child.pid)
    except psutil.Error:
        pass
    return pids


def _find_visible_windows_for_pid(target_pid: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            # Exclude Tauri single-instance helper windows (e.g. "ai.iowarp.clio.desktop-siw")
            # and zero-area hidden helper windows so window_visible_s tracks the real app window.
            if title.lower().endswith("-siw"):
                return True
            rect = wintypes.RECT()
            if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                if (rect.right - rect.left) <= 0 or (rect.bottom - rect.top) <= 0:
                    return True
            found.append({"hwnd": int(hwnd), "pid": int(pid.value), "title": title})
        return True

    _user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found


def _foreground_window_info() -> dict[str, Any]:
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "title": ""}
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, buf, 256)
    return {"hwnd": int(hwnd), "pid": int(pid.value), "title": buf.value}


def _set_webview2_cdp_policy(args_value: str) -> tuple[bool, str | None]:
    existed = False
    prev: str | None = None
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE,
            WEBVIEW2_POLICY_SUBKEY,
            0,
            winreg.KEY_READ | winreg.KEY_WRITE,
        ) as key:
            try:
                prev, _ = winreg.QueryValueEx(key, "*")
                existed = True
            except FileNotFoundError:
                existed = False
            winreg.SetValueEx(key, "*", 0, winreg.REG_SZ, args_value)
    except OSError as exc:
        print(f"[proof] warning: could not set HKLM WebView2 policy: {exc}", flush=True)
    return existed, prev


def _restore_webview2_cdp_policy(existed: bool, prev: str | None) -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            WEBVIEW2_POLICY_SUBKEY,
            0,
            winreg.KEY_WRITE,
        ) as key:
            if existed and prev is not None:
                winreg.SetValueEx(key, "*", 0, winreg.REG_SZ, prev)
            else:
                try:
                    winreg.DeleteValue(key, "*")
                except FileNotFoundError:
                    pass
    except OSError:
        pass


class CdpSession:
    """Minimal synchronous WebView2 CDP client supporting eval + real keyboard/mouse input."""

    def __init__(self, ws_url: str) -> None:
        self.ws_url = ws_url
        self._next_id = 1
        self._ws = ws_connect(ws_url, open_timeout=5, close_timeout=2)

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self) -> CdpSession:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                return msg
        raise TimeoutError(f"CDP {method} timed out after {timeout}s")

    def eval_value(self, expression: str, timeout: float = 10.0) -> Any:
        reply = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in reply.get("result", {}):
            raise RuntimeError(f"CDP eval exception: {reply['result']['exceptionDetails']}")
        return reply.get("result", {}).get("result", {}).get("value")

    def click_at(self, x: float, y: float, timeout: float = 5.0) -> None:
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": x, "y": y, "button": "none", "clickCount": 0},
            timeout=timeout,
        )
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=timeout,
        )
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=timeout,
        )


def _probe_cdp_tauri_target(cdp_port: int) -> tuple[str, str] | None:
    try:
        targets = _call_json(f"http://127.0.0.1:{cdp_port}/json", timeout=2.0)
    except Exception:
        return None
    if not isinstance(targets, list):
        return None
    for target in targets:
        if not isinstance(target, dict) or target.get("type") != "page":
            continue
        ws_url = target.get("webSocketDebuggerUrl")
        page_url = str(target.get("url") or "")
        if not ws_url or not page_url or page_url == "about:blank":
            continue
        try:
            with CdpSession(str(ws_url)) as cdp:
                ready = cdp.eval_value(
                    "Boolean(window.__TAURI_INTERNALS__ && typeof window.__TAURI_INTERNALS__.invoke === 'function')",
                    timeout=3.0,
                )
                if ready is True:
                    return str(ws_url), page_url
        except Exception:
            continue
    return None


_UI_PROBE_JS = r"""
(() => {
  const composer = document.querySelector('[contenteditable="true"][role="combobox"]');
  const sendBtn = document.querySelector('button[aria-label="Send"]');
  const active = document.activeElement;
  const log = document.querySelector('[role="log"][aria-label="Conversation"]');
  const picker = document.querySelector('[data-tour="model-picker"]');
  const providerSlot = document.querySelector('[data-slot="model-choice-provider"]');
  const modelSlot = document.querySelector('[data-slot="model-choice-model"]');
  const authSlot = document.querySelector('[data-slot="model-choice-auth-state"]');
  const rect = composer ? composer.getBoundingClientRect() : null;
  const sendRect = sendBtn ? sendBtn.getBoundingClientRect() : null;
  const errNodes = Array.from(
    document.querySelectorAll('[role="alert"], [data-sonner-toast], [data-slot="alert"], .text-destructive')
  );
  const visibleErrors = [];
  for (const node of errNodes) {
    const txt = (node.innerText || node.textContent || '').replace(/\s+/g, ' ').trim();
    if (txt && !visibleErrors.includes(txt)) {
      visibleErrors.push(txt.slice(0, 400));
    }
  }
  const composerForm = composer ? composer.closest('form') : null;
  const statusNodes = Array.from(
    (composerForm || document).querySelectorAll('[data-slot="composer-toolbar"] [role="status"], form [role="status"]')
  );
  const composerStatusItems = [];
  for (const node of statusNodes) {
    const visibleText = (node.innerText || '').replace(/\s+/g, ' ').trim();
    const text = (node.textContent || '').replace(/\s+/g, ' ').trim();
    const hint = node.getAttribute('data-hint') || null;
    if (visibleText || text || hint) {
      composerStatusItems.push({ visibleText, text, hint });
    }
  }
  const cancelScope = composerForm || document.querySelector('[data-slot="composer-toolbar"]');
  const composerCancelButtons = [];
  if (cancelScope) {
    for (const btn of Array.from(cancelScope.querySelectorAll('button'))) {
      const label = (btn.getAttribute('aria-label') || '').trim();
      const title = (btn.getAttribute('title') || '').trim();
      const btxt = (btn.innerText || btn.textContent || '').replace(/\s+/g, ' ').trim();
      if (/cancel/i.test(label) || /cancel/i.test(title) || /cancel/i.test(btxt)) {
        const brect = btn.getBoundingClientRect();
        composerCancelButtons.push({
          text: btxt,
          ariaLabel: label || null,
          title: title || null,
          disabled: Boolean(btn.disabled),
          visible: Boolean(brect && brect.width > 0 && brect.height > 0),
          rect: brect && brect.width > 0 && brect.height > 0
            ? { x: brect.left + brect.width / 2, y: brect.top + brect.height / 2 }
            : null,
        });
      }
    }
  }
  return {
    pathname: window.location.pathname,
    href: window.location.href,
    hasFocus: document.hasFocus(),
    composerPresent: Boolean(composer),
    composerVisible: Boolean(rect && rect.width > 0 && rect.height > 0),
    composerEditable: Boolean(composer && composer.getAttribute('aria-disabled') !== 'true'),
    composerFocused: Boolean(composer && active && (active === composer || composer.contains(active))),
    composerText: composer ? (composer.innerText || composer.textContent || '') : '',
    activeTag: active ? active.tagName : null,
    activeRole: active ? active.getAttribute('role') : null,
    activeAriaLabel: active ? active.getAttribute('aria-label') : null,
    modelPickerPresent: Boolean(picker),
    modelPickerText: picker ? (picker.innerText || picker.textContent || '').replace(/\s+/g, ' ').trim() : null,
    modelPickerAriaDescription: picker ? (picker.getAttribute('aria-description') || null) : null,
    modelChoiceProvider: providerSlot ? (providerSlot.textContent || '').trim() : null,
    modelChoiceModel: modelSlot ? (modelSlot.textContent || '').trim() : null,
    modelChoiceAuthState: authSlot ? (authSlot.textContent || '').replace(/\s+/g, ' ').trim() : null,
    sendPresent: Boolean(sendBtn),
    sendDisabled: sendBtn ? Boolean(sendBtn.disabled) : null,
    sendAriaLabel: sendBtn ? (sendBtn.getAttribute('aria-label') || null) : null,
    sendRect: sendRect ? { x: sendRect.left + sendRect.width / 2, y: sendRect.top + sendRect.height / 2 } : null,
    composerRect: rect ? { x: rect.left + Math.min(24, rect.width / 2), y: rect.top + rect.height / 2 } : null,
    composerStatusItems,
    composerCancelButtons,
    logPresent: Boolean(log),
    logText: log ? (log.innerText || log.textContent || '') : '',
    visibleErrors,
    bodyTextSample: (document.body?.innerText || '').slice(0, 1200),
    pageErrors: Array.isArray(window.__CLIO_PROOF_ERRORS__) ? window.__CLIO_PROOF_ERRORS__ : [],
  };
})()
"""


_INSTALL_ERROR_HOOK_JS = r"""
(() => {
  if (!window.__CLIO_PROOF_ERRORS__) {
    window.__CLIO_PROOF_ERRORS__ = [];
    window.addEventListener('error', (e) => {
      window.__CLIO_PROOF_ERRORS__.push(String(e.message || e.error || 'error'));
    });
    window.addEventListener('unhandledrejection', (e) => {
      window.__CLIO_PROOF_ERRORS__.push(String(e.reason || 'unhandledrejection'));
    });
    const origConsoleError = console.error;
    console.error = (...args) => {
      try {
        window.__CLIO_PROOF_ERRORS__.push(
          'console.error: ' + args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a))).join(' ').slice(0, 400)
        );
      } catch (_) {}
      return origConsoleError.apply(console, args);
    };
  }
  return true;
})()
"""


# ---------------------------------------------------------------------------
# Backend discovery, health, process snapshotting, and log parsing
# ---------------------------------------------------------------------------


def _healthy_arc(health: dict[str, Any]) -> bool:
    rows = {row["name"]: row for row in health.get("integrations", []) if isinstance(row, dict)}
    for name in ("clio_core_attach", "arc"):
        row = rows.get(name)
        if row is None:
            return False
        if row.get("required") and row.get("status") != "ready":
            raise RuntimeError(
                f"Packaged {name} failed: {row.get('reason')}: {row.get('detail')}"
            )
        if row.get("status") != "ready":
            return False
    return True


def _backend_connection(process: psutil.Process) -> tuple[str, str] | None:
    try:
        args = process.cmdline()
        if "clio_agent.gact" not in args or "--port" not in args:
            return None
        port = int(args[args.index("--port") + 1])
        token = process.environ().get("CLIO_AUTH_TOKEN", "")
    except (psutil.Error, ValueError, IndexError):
        return None
    if not token or not (0 < port < 65536):
        return None
    return f"http://127.0.0.1:{port}", token


def _describe_proc(proc: psutil.Process) -> dict[str, Any]:
    try:
        cmdline = proc.cmdline()
    except psutil.Error:
        cmdline = []
    try:
        exe = proc.exe()
    except psutil.Error:
        exe = ""
    try:
        name = proc.name()
    except psutil.Error:
        name = "?"
    try:
        ppid = proc.ppid()
    except psutil.Error:
        ppid = None
    try:
        ctime = round(proc.create_time(), 3)
    except psutil.Error:
        ctime = None
    return {
        "pid": proc.pid,
        "ppid": ppid,
        "name": name,
        "exe": exe,
        "cmdline": cmdline,
        "create_time": ctime,
    }


def _classify_proc(
    info: dict[str, Any], desktop_pid: int, independent_pids: set[int]
) -> str:
    pid = info["pid"]
    name = (info.get("name") or "").lower()
    cmd = " ".join(info.get("cmdline") or []).lower()
    if pid in independent_pids:
        return "independent_client"
    if pid == desktop_pid or name == "clio-desktop.exe":
        return "desktop"
    if name == "clio-agent.exe":
        return "launcher"
    if "msedgewebview2" in name:
        return "webview2"
    if "clio-run" in name or "clio_run" in name or "chimaera" in name:
        return "daemon"
    if "runtime_log_pump.py" in cmd:
        return "log_pump"
    if "clio_agent.gact" in cmd:
        return "agent"
    if "clio_relay" in cmd or "clio-relay" in cmd:
        return "mcp"
    if "playwright" in cmd or "chromium" in cmd or "browser_install" in cmd or "clio-node" in cmd:
        return "browser_prep"
    if "document_install" in cmd or "soffice" in name or "soffice" in cmd:
        return "document_worker"
    if name == "conhost.exe":
        return "conhost"
    return "other"


def _snapshot_related_processes(
    desktop: psutil.Process,
    install_dir: Path,
    case_dir: Path,
    state_dir: Path,
    since: float,
    independent_pids: set[int] | None = None,
    extra_watch_pids: set[int] | None = None,
) -> list[dict[str, Any]]:
    indep_set = set(independent_pids or ())
    watch_set = set(extra_watch_pids or ())
    install_key = str(install_dir.resolve()).lower()
    case_key = str(case_dir.resolve()).lower()
    state_key = str(state_dir.resolve()).lower()

    pids: dict[int, psutil.Process] = {}
    try:
        if desktop.is_running():
            pids[desktop.pid] = desktop
            for child in desktop.children(recursive=True):
                pids[child.pid] = child
    except psutil.Error:
        pass

    pidfile = state_dir / "clio-runtime.pid"
    if pidfile.is_file():
        try:
            dpid = int(pidfile.read_text(encoding="utf-8").split()[0])
            proc = psutil.Process(dpid)
            if proc.is_running():
                pids[dpid] = proc
        except (OSError, ValueError, IndexError, psutil.Error):
            pass

    for wpid in list(watch_set):
        try:
            proc = psutil.Process(wpid)
            if proc.is_running():
                pids[wpid] = proc
                for child in proc.children(recursive=True):
                    pids[child.pid] = child
        except psutil.Error:
            pass

    for ipid in list(indep_set):
        try:
            proc = psutil.Process(ipid)
            if proc.is_running():
                pids[ipid] = proc
                for child in proc.children(recursive=True):
                    indep_set.add(child.pid)
                    pids[child.pid] = child
        except psutil.Error:
            pass

    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline", "create_time"]):
        try:
            if proc.pid in pids:
                continue
            ctime = proc.info.get("create_time") or 0.0
            if ctime < since - 2.0:
                continue
            exe = (proc.info.get("exe") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if (
                install_key in exe
                or install_key in cmd
                or case_key in exe
                or case_key in cmd
                or state_key in cmd
            ):
                pids[proc.pid] = proc
                for child in proc.children(recursive=True):
                    pids[child.pid] = child
        except psutil.Error:
            continue

    rows = []
    for proc in pids.values():
        try:
            if not proc.is_running():
                continue
            info = _describe_proc(proc)
            info["role"] = _classify_proc(info, desktop.pid, indep_set)
            rows.append(info)
        except psutil.Error:
            continue
    role_by_pid = {r["pid"]: r["role"] for r in rows}
    for r in rows:
        r["parent_role"] = role_by_pid.get(r["ppid"])
    rows.sort(key=lambda r: (r["role"], r["pid"]))
    return rows


def _still_alive_from_snapshot(snapshot: list[dict[str, Any]]) -> list[dict[str, Any]]:
    alive = []
    for item in snapshot:
        try:
            proc = psutil.Process(item["pid"])
            if not proc.is_running():
                continue
            ctime = item.get("create_time")
            if ctime is not None and abs(proc.create_time() - ctime) > 2.0:
                continue
            alive.append(item)
        except psutil.Error:
            continue
    return alive


def _parse_logs(boot_log_text: str, stderr_log_text: str) -> dict[str, Any]:
    boot_lines = boot_log_text.splitlines()
    stderr_lines = stderr_log_text.splitlines()
    all_lines = [*boot_lines, *stderr_lines]

    def _find_shutdown_idx(lines: list[str]) -> int | None:
        for i, line in enumerate(lines):
            if "/v1/desktop/shutdown" in line or "requesting graceful shutdown via" in line:
                return i
        return None

    boot_sd_idx = _find_shutdown_idx(boot_lines)
    stderr_sd_idx = _find_shutdown_idx(stderr_lines)

    post_shutdown_http: list[str] = []
    if boot_sd_idx is not None:
        for line in boot_lines[boot_sd_idx + 1 :]:
            if '"GET ' in line or '"POST ' in line or "HTTP/1.1" in line:
                if "/v1/desktop/shutdown" not in line:
                    post_shutdown_http.append(line.strip())

    post_shutdown_sse: list[str] = []
    if stderr_sd_idx is not None:
        for line in stderr_lines[stderr_sd_idx + 1 :]:
            if "[gact_sse]" in line and (
                "open" in line.lower() or "connect" in line.lower() or "id=" in line
            ):
                post_shutdown_sse.append(line.strip())
    if boot_sd_idx is not None:
        for line in boot_lines[boot_sd_idx + 1 :]:
            if "/v1/events" in line or "gact_sse" in line:
                post_shutdown_sse.append(line.strip())

    supervisor_lines = [
        line.strip()
        for line in all_lines
        if "[supervisor_shutdown]" in line
        or "supervisor_shutdown:" in line
        or "desktop quit teardown complete" in line
        or "[installer_runtime_stop]" in line
        or "[desktop-quit]" in line
        or "clio-core daemon (" in line
    ]

    stalled_3s = any("graceful shutdown stalled" in line for line in supervisor_lines)
    force_reaped_stragglers = any(
        "force-reaping stragglers" in line for line in supervisor_lines
    )
    escalation_complete = any("escalation complete" in line for line in supervisor_lines)
    forced_counts = [
        int(m.group(1))
        for line in supervisor_lines
        for m in [re.search(r"\bforced=(\d+)\b", line)]
        if m is not None
    ]
    nonzero_forced = any(c > 0 for c in forced_counts)
    desktop_quit_sweep_stopped = [
        line for line in supervisor_lines if "[desktop-quit] stopped " in line
    ]
    core_hard_kill = any(
        tok in line
        for line in all_lines
        for tok in ("hard_kill", "hard-killed", "StoppedByForce", "required a hard kill")
    )
    clean_graceful = any(
        "supervisor_shutdown: completed cleanly" in line and "forced=0" in line
        for line in supervisor_lines
    )
    spared_daemon_helpers_lines = [
        line
        for line in supervisor_lines
        if "spared_daemon_helpers=[" in line or "sparing live daemon log pump" in line
    ]
    used_remote_pack_fallback = any(
        "trying the release download instead" in line or "download the CLIO runtime from" in line
        for line in all_lines
    )
    own_downloads_ended_lines = [
        line.strip()
        for line in all_lines
        if "background download ended pid=" in line and "reason=server_stopping" in line
    ]
    own_downloads_ended_pids = sorted(
        {
            int(m.group(1))
            for line in own_downloads_ended_lines
            for m in [re.search(r"background download ended pid=(\d+)\b", line)]
            if m
        }
    )
    browser_stopping_lines = [
        line.strip()
        for line in all_lines
        if "reason=server_stopping" in line and "chromium background download" in line.lower()
    ]
    managed_packages_stopping_lines = [
        line.strip()
        for line in all_lines
        if "reason=server_stopping" in line
        and ("managed-package" in line.lower() or "managed_packages" in line.lower())
    ]
    prep_server_stopping_lines = [
        line.strip()
        for line in all_lines
        if "reason=server_stopping" in line
    ]
    any_forced_cleanup = (
        stalled_3s
        or force_reaped_stragglers
        or escalation_complete
        or nonzero_forced
        or bool(desktop_quit_sweep_stopped)
        or core_hard_kill
    )

    startup_window_checkpoint: dict[str, Any] | None = None
    for line in stderr_lines:
        m_chk = re.search(
            r"Startup window checkpoint:\s*setup=([0-9.]+)s?\s+webview_created=([0-9.]+)s?\s+revealed=([0-9.]+)s?\s+source=(\S+)",
            line,
        )
        if m_chk:
            startup_window_checkpoint = {
                "raw": line.strip(),
                "setup_s": float(m_chk.group(1)),
                "webview_created_s": float(m_chk.group(2)),
                "revealed_s": float(m_chk.group(3)),
                "source": m_chk.group(4),
            }

    return {
        "has_desktop_shutdown_http": boot_sd_idx is not None,
        "has_managed_shutdown_requested": "managed.shutdown_requested" in boot_log_text,
        "has_managed_shutdown_complete": "managed.shutdown_complete" in boot_log_text,
        "has_release_after_drain": "release_after_drain" in boot_log_text,
        "has_core_clean_stop": "path=clean_stop" in boot_log_text,
        "has_core_hard_kill": core_hard_kill,
        "supervisor_stalled_3s": stalled_3s,
        "supervisor_force_reaped_stragglers": force_reaped_stragglers,
        "supervisor_escalation_complete": escalation_complete,
        "supervisor_forced_counts": forced_counts,
        "desktop_quit_sweep_stopped": desktop_quit_sweep_stopped,
        "any_forced_cleanup": any_forced_cleanup,
        "supervisor_clean_graceful": clean_graceful,
        "spared_daemon_helpers_lines": spared_daemon_helpers_lines,
        "used_remote_pack_fallback": used_remote_pack_fallback,
        "startup_window_checkpoint": startup_window_checkpoint,
        "own_downloads_ended_lines": own_downloads_ended_lines,
        "own_downloads_ended_pids": own_downloads_ended_pids,
        "browser_stopping_lines": browser_stopping_lines,
        "managed_packages_stopping_lines": managed_packages_stopping_lines,
        "prep_server_stopping_lines": prep_server_stopping_lines,
        "supervisor_lines": supervisor_lines,
        "post_shutdown_http_requests": post_shutdown_http,
        "post_shutdown_sse_events": post_shutdown_sse,
    }


def _read_prep_record(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"path": str(path), "state": "unreadable"}
    if not isinstance(data, dict):
        return {"path": str(path), "state": "unreadable"}
    pid_raw = data.get("pid")
    pid = int(pid_raw) if isinstance(pid_raw, int) and pid_raw > 0 else None
    recorded_start = data.get("process_started")
    pid_alive = False
    if pid is not None:
        try:
            proc = psutil.Process(pid)
            if proc.is_running():
                if recorded_start is None or abs(proc.create_time() - float(recorded_start)) <= 2.0:
                    pid_alive = True
        except (psutil.Error, ValueError, TypeError):
            pid_alive = False
    return {
        "path": str(path),
        "state": data.get("state"),
        "reason": data.get("reason"),
        "pid": pid,
        "pid_alive": pid_alive,
        "phase": data.get("phase"),
        "completed_count": data.get("completed_count"),
        "total_count": data.get("total_count"),
    }


def _probe_cold_preparation_state(
    *,
    backend_url: str | None,
    backend_token: str | None,
    agent_home: Path,
    desktop_proc: psutil.Process,
    install_dir: Path,
    case_dir: Path,
    state_dir: Path,
    since: float,
) -> dict[str, Any]:
    """Observe real cold-preparation workers and state without injecting delays or synthetic tasks.

    Keeps survivor-watch PIDs strictly independent from proof of active work:
    - Only records with `state == "preparing"` (never `ready`/`failed`/`interrupted`)
      contribute to `survivor_watch_pids` or active-record evidence.
    - `active_worker_procs` includes ONLY OS processes classified as `document_worker`
      or `browser_prep` — never the backend server (`agent`) or arbitrary watched PIDs.
    """
    health_boot_marks: dict[str, Any] = {}
    health_boot_running: list[dict[str, Any]] = []
    health_boot_steps: list[dict[str, Any]] = []
    managed_packages_row: dict[str, Any] | None = None
    bundled_extracting: list[str] = []
    bundled_extraction_root: str | None = None
    survivor_watch_pids: set[int] = set()

    if backend_url and backend_token:
        try:
            health = _call_json(f"{backend_url}/v1/health", backend_token, timeout=5.0)
            boot = health.get("boot") or {}
            if isinstance(boot, dict):
                health_boot_marks = dict(boot.get("marks") or {})
                health_boot_running = [
                    r for r in (boot.get("running") or []) if isinstance(r, dict)
                ]
                health_boot_steps = [
                    s for s in (boot.get("steps") or []) if isinstance(s, dict)
                ]
            for row in health.get("integrations") or []:
                if isinstance(row, dict) and row.get("name") == "managed_packages":
                    managed_packages_row = row
                    details = row.get("details") or {}
                    if isinstance(details, dict):
                        mp_pid = details.get("pid")
                        if details.get("state") == "preparing" and isinstance(mp_pid, int) and mp_pid > 0:
                            survivor_watch_pids.add(mp_pid)
                        archives = details.get("bundled_archives") or {}
                        if isinstance(archives, dict):
                            if isinstance(archives.get("extraction_root"), str):
                                bundled_extraction_root = archives["extraction_root"]
                            bundles = archives.get("bundles")
                            if isinstance(bundles, dict):
                                for bname, binfo in bundles.items():
                                    if isinstance(binfo, dict) and binfo.get("status") == "extracting":
                                        bundled_extracting.append(str(bname))
                    break
        except Exception:
            pass

    dr_record = _read_prep_record(agent_home / "cache" / "dr" / "preparation.json")
    active_dr_record = (
        dr_record
        if (dr_record and dr_record.get("state") == "preparing" and dr_record.get("pid_alive"))
        else None
    )
    if active_dr_record and active_dr_record.get("pid"):
        survivor_watch_pids.add(int(active_dr_record["pid"]))

    browser_records: list[dict[str, Any]] = []
    active_browser_records: list[dict[str, Any]] = []
    browser_cache_root = agent_home / "cache" / "browser"
    if browser_cache_root.is_dir():
        for rec_path in sorted(browser_cache_root.glob("**/preparation.json")):
            rec = _read_prep_record(rec_path)
            if rec is not None:
                browser_records.append(rec)
                if rec.get("state") == "preparing" and rec.get("pid_alive"):
                    active_browser_records.append(rec)
                    if rec.get("pid"):
                        survivor_watch_pids.add(int(rec["pid"]))

    procs = _snapshot_related_processes(
        desktop_proc,
        install_dir,
        case_dir,
        state_dir,
        since,
        extra_watch_pids=survivor_watch_pids,
    )
    server_pids = {p["pid"] for p in procs if p["role"] == "agent"}
    # Proof of active worker processes MUST NOT use survivor_watch_pids; a preparing
    # browser record may hold the backend server's own PID (os.getpid()).
    active_worker_procs = [
        p for p in procs if p["role"] in ("document_worker", "browser_prep")
    ]
    non_server_prep_watch_pids = sorted(
        (survivor_watch_pids | {p["pid"] for p in active_worker_procs}) - server_pids
    )
    running_prep_step_names = [
        str(r.get("name") or "")
        for r in health_boot_running
        if str(r.get("name") or "") in ("browser_runtime", "managed_packages")
    ]
    mp_details = (managed_packages_row or {}).get("details") or {}
    health_mp_preparing = bool(
        isinstance(mp_details, dict) and mp_details.get("state") == "preparing"
    )
    prep_log = agent_home / "state" / "managed-packages-prepare.log"

    active_signals: list[str] = []
    if active_worker_procs:
        active_signals.append(
            "os_workers:" + ",".join(f"{p['role']}:{p['name']}:{p['pid']}" for p in active_worker_procs)
        )
    if active_dr_record:
        active_signals.append(f"dr_prep_json:pid={active_dr_record['pid']}")
    if active_browser_records:
        active_signals.append(
            "browser_prep_json:"
            + ",".join(f"{Path(r['path']).parent.name}:pid={r['pid']}" for r in active_browser_records)
        )
    if running_prep_step_names:
        active_signals.append("boot_running:" + ",".join(running_prep_step_names))
    if health_mp_preparing:
        active_signals.append(f"health_managed_packages:preparing:pid={mp_details.get('pid')}")
    if bundled_extracting:
        active_signals.append("bundled_archives_extracting:" + ",".join(bundled_extracting))

    has_concrete_active_work = bool(
        active_worker_procs or active_dr_record or active_browser_records or bundled_extracting
    )

    return {
        "overlap_active": bool(active_signals),
        "has_concrete_active_work": has_concrete_active_work,
        "active_signals": active_signals,
        "survivor_watch_pids": non_server_prep_watch_pids,
        "server_pids": sorted(server_pids),
        "active_worker_procs": active_worker_procs,
        "dr_record": dr_record,
        "active_dr_record": active_dr_record,
        "browser_records": browser_records,
        "active_browser_records": active_browser_records,
        "health_boot_marks": health_boot_marks,
        "health_boot_running": health_boot_running,
        "running_prep_step_names": running_prep_step_names,
        "health_boot_steps": [
            s for s in health_boot_steps if s.get("name") in ("browser_runtime", "managed_packages")
        ],
        "health_managed_packages_state": mp_details.get("state") if isinstance(mp_details, dict) else None,
        "health_managed_packages_pid": mp_details.get("pid") if isinstance(mp_details, dict) else None,
        "bundled_archives_extracting": bundled_extracting,
        "bundled_extraction_root": bundled_extraction_root,
        "prep_log_exists": prep_log.is_file(),
        "prep_log_bytes": prep_log.stat().st_size if prep_log.is_file() else 0,
        "all_related_procs": procs,
    }


def _evaluate_cold_prep_overlap(
    *,
    prep_before: dict[str, Any],
    after_dr_record: dict[str, Any] | None,
    after_browser_records: list[dict[str, Any]],
    all_survivors: list[dict[str, Any]],
    parsed_logs: dict[str, Any],
    install_dir: Path,
) -> dict[str, Any]:
    """Match each active cold-prep item observed just before Quit to its OWN after-state
    and cancellation evidence. Never lets unrelated `server_stopping` lines mask a finished
    (`state == "ready"`) operation, and yields an explicit `inconclusive_missed_overlap`
    verdict when overlap was missed.
    """
    survivor_pids = {p["pid"] for p in all_survivors}
    ended_pids = set(parsed_logs.get("own_downloads_ended_pids") or [])
    browser_stopping_lines = list(parsed_logs.get("browser_stopping_lines") or [])
    mp_stopping_lines = list(parsed_logs.get("managed_packages_stopping_lines") or [])
    after_browser_by_path = {
        str(r.get("path")): r for r in after_browser_records if isinstance(r, dict) and r.get("path")
    }
    extraction_root = (
        Path(prep_before["bundled_extraction_root"])
        if prep_before.get("bundled_extraction_root")
        else (install_dir / "data" / "bundled-runtime")
    )

    items: list[dict[str, Any]] = []
    covered_subsystems: set[str] = set()

    # 1. Active OS prep workers (strictly document_worker / browser_prep).
    for proc in prep_before.get("active_worker_procs") or []:
        pid = int(proc["pid"])
        role = str(proc.get("role") or "")
        survived = pid in survivor_pids
        pid_ended = pid in ended_pids
        if role == "document_worker":
            covered_subsystems.add("managed_packages")
            own_record_ready = bool(after_dr_record and after_dr_record.get("state") == "ready")
            own_after_state = after_dr_record.get("state") if after_dr_record else None
        else:
            covered_subsystems.add("browser_runtime")
            active_browser_paths = [
                str(r["path"]) for r in (prep_before.get("active_browser_records") or []) if r.get("path")
            ]
            if active_browser_paths:
                matched_after = [after_browser_by_path.get(p) for p in active_browser_paths]
                own_record_ready = all(
                    isinstance(r, dict) and r.get("state") == "ready" for r in matched_after
                )
                own_after_state = [r.get("state") if isinstance(r, dict) else None for r in matched_after]
            elif after_browser_records:
                own_record_ready = all(r.get("state") == "ready" for r in after_browser_records)
                own_after_state = [r.get("state") for r in after_browser_records]
            else:
                own_record_ready = False
                own_after_state = None

        if survived:
            outcome = "survived"
        elif own_record_ready and not pid_ended:
            outcome = "finished_before_cancel"
        elif pid_ended:
            outcome = "cancelled_pid_matched"
        else:
            outcome = "cancelled_not_ready"

        items.append(
            {
                "kind": "os_worker",
                "id": f"{role}:{pid}",
                "pid": pid,
                "role": role,
                "name": proc.get("name"),
                "survived": survived,
                "pid_ended_by_own_downloads": pid_ended,
                "own_after_state": own_after_state,
                "outcome": outcome,
                "cancellation_confirmed": outcome in ("cancelled_pid_matched", "cancelled_not_ready"),
                "finished_before_cancel": outcome == "finished_before_cancel",
                "failed": outcome == "survived",
            }
        )

    # 2. Active managed-packages preparation.json record (strictly state == "preparing" & pid_alive).
    active_dr = prep_before.get("active_dr_record")
    if isinstance(active_dr, dict):
        covered_subsystems.add("managed_packages")
        before_pid = active_dr.get("pid")
        after_state = after_dr_record.get("state") if isinstance(after_dr_record, dict) else None
        after_pid_alive = bool(isinstance(after_dr_record, dict) and after_dr_record.get("pid_alive"))
        pid_ended = bool(isinstance(before_pid, int) and before_pid in ended_pids)
        if after_pid_alive:
            outcome = "live_pid_after_quit"
        elif after_state == "ready":
            # Never pass a finished record as a cancellation even if unrelated logs say server_stopping.
            outcome = "finished_before_cancel"
        elif pid_ended:
            outcome = "cancelled_pid_matched"
        else:
            outcome = "cancelled_interrupted"
        items.append(
            {
                "kind": "dr_prep_record",
                "id": str(active_dr.get("path") or "cache/dr/preparation.json"),
                "before_pid": before_pid,
                "after_state": after_state,
                "after_pid_alive": after_pid_alive,
                "pid_ended_by_own_downloads": pid_ended,
                "outcome": outcome,
                "cancellation_confirmed": outcome in ("cancelled_pid_matched", "cancelled_interrupted"),
                "finished_before_cancel": outcome == "finished_before_cancel",
                "failed": outcome == "live_pid_after_quit",
            }
        )

    # 3. Each active browser preparation.json record, matched individually by exact path.
    for rec in prep_before.get("active_browser_records") or []:
        covered_subsystems.add("browser_runtime")
        rec_path = str(rec.get("path") or "")
        after_rec = after_browser_by_path.get(rec_path)
        after_state = after_rec.get("state") if isinstance(after_rec, dict) else None
        after_pid_alive = bool(isinstance(after_rec, dict) and after_rec.get("pid_alive"))
        if after_pid_alive:
            outcome = "live_pid_after_quit"
        elif after_state == "ready":
            # Never pass a finished browser record as a cancellation even with unrelated logs.
            outcome = "finished_before_cancel"
        else:
            outcome = "cancelled_interrupted"
        items.append(
            {
                "kind": "browser_prep_record",
                "id": rec_path,
                "before_pid": rec.get("pid"),
                "after_state": after_state,
                "after_pid_alive": after_pid_alive,
                "browser_stopping_log_count": len(browser_stopping_lines),
                "outcome": outcome,
                "cancellation_confirmed": outcome == "cancelled_interrupted",
                "finished_before_cancel": outcome == "finished_before_cancel",
                "failed": outcome == "live_pid_after_quit",
            }
        )

    # 4. Active bundled-archive extractions observed via /v1/health.
    for bname in prep_before.get("bundled_archives_extracting") or []:
        stamp = extraction_root / bname / ".clio-bundle-extracted"
        finished = stamp.is_file()
        outcome = "finished_before_cancel" if finished else "cancelled_not_ready"
        items.append(
            {
                "kind": "bundled_archive",
                "id": f"bundled_archive:{bname}",
                "stamp_path": str(stamp),
                "stamp_present_after_quit": finished,
                "outcome": outcome,
                "cancellation_confirmed": outcome == "cancelled_not_ready",
                "finished_before_cancel": outcome == "finished_before_cancel",
                "failed": False,
            }
        )

    # 5. Boot-running prep steps that had no concrete OS worker or active preparation.json yet.
    for step_name in prep_before.get("running_prep_step_names") or []:
        if step_name in covered_subsystems:
            continue
        if step_name == "managed_packages":
            after_state = after_dr_record.get("state") if isinstance(after_dr_record, dict) else None
            after_pid_alive = bool(isinstance(after_dr_record, dict) and after_dr_record.get("pid_alive"))
            if after_pid_alive:
                outcome = "live_pid_after_quit"
            elif after_state == "ready":
                outcome = "finished_before_cancel"
            elif after_dr_record is not None or mp_stopping_lines:
                outcome = "cancelled_interrupted"
            else:
                outcome = "uncorroborated_boot_step"
            items.append(
                {
                    "kind": "boot_step",
                    "id": f"boot_step:{step_name}",
                    "after_state": after_state,
                    "after_pid_alive": after_pid_alive,
                    "subsystem_stopping_log_count": len(mp_stopping_lines),
                    "outcome": outcome,
                    "cancellation_confirmed": outcome == "cancelled_interrupted",
                    "finished_before_cancel": outcome == "finished_before_cancel",
                    "failed": outcome == "live_pid_after_quit",
                }
            )
        elif step_name == "browser_runtime":
            any_live = any(r.get("pid_alive") for r in after_browser_records)
            all_ready = bool(after_browser_records) and all(
                r.get("state") == "ready" for r in after_browser_records
            )
            any_non_ready = any(r.get("state") != "ready" for r in after_browser_records)
            if any_live:
                outcome = "live_pid_after_quit"
            elif all_ready:
                outcome = "finished_before_cancel"
            elif any_non_ready or browser_stopping_lines:
                outcome = "cancelled_interrupted"
            else:
                outcome = "uncorroborated_boot_step"
            items.append(
                {
                    "kind": "boot_step",
                    "id": f"boot_step:{step_name}",
                    "after_states": [r.get("state") for r in after_browser_records],
                    "after_any_pid_alive": any_live,
                    "subsystem_stopping_log_count": len(browser_stopping_lines),
                    "outcome": outcome,
                    "cancellation_confirmed": outcome == "cancelled_interrupted",
                    "finished_before_cancel": outcome == "finished_before_cancel",
                    "failed": outcome == "live_pid_after_quit",
                }
            )

    confirmed = [i for i in items if i["cancellation_confirmed"]]
    finished = [i for i in items if i["finished_before_cancel"]]
    failed = [i for i in items if i["failed"]]
    uncorroborated = [i for i in items if i["outcome"] == "uncorroborated_boot_step"]

    if failed:
        verdict = "failed"
    elif confirmed:
        verdict = "confirmed"
    else:
        verdict = "inconclusive_missed_overlap"

    return {
        "verdict": verdict,
        "observed_item_count": len(items),
        "confirmed_cancellation_count": len(confirmed),
        "finished_before_cancel_count": len(finished),
        "failed_item_count": len(failed),
        "uncorroborated_item_count": len(uncorroborated),
        "items": items,
    }


def _launch_desktop_with_startup_probe(
    *,
    desktop_exe: Path,
    downloads_dir: Path,
    case_dir: Path,
    agent_home: Path,
    desktop_home: Path,
    state_dir: Path,
    cte_dir: Path,
    core_port: int,
    cdp_port: int,
    webview_dir: Path | None = None,
    cold_draft_prompt: str | None = None,
    click_first_enabled: bool = False,
    extra_env: dict[str, str] | None = None,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Launch native `clio-desktop.exe` and record cold startup timing + optional unmasked first input.

    When `cold_draft_prompt` is provided, types immediately as soon as the visible editable composer
    accepts keyboard input from process launch (ZERO refocus click, ZERO `.focus()`, ZERO retries),
    measuring `window_visible_s`, `window_foreground_s`, `composer_editable_s`, `composer_focused_s`,
    `first_text_displayed_s`, and `full_draft_displayed_s` BEFORE backend readiness so draft survival
    across startup handoff is genuinely verified.
    """
    for p in (case_dir, agent_home, desktop_home, state_dir, cte_dir):
        p.mkdir(parents=True, exist_ok=True)
    webview_dir = webview_dir if webview_dir is not None else (case_dir / "webview2-data")
    webview_dir.mkdir(parents=True, exist_ok=True)

    local_app_data = Path(os.environ.get("LOCALAPPDATA") or str(desktop_home))
    boot_log = local_app_data / "ai.iowarp.clio.desktop" / "logs" / "backend-boot.log"
    # Desktop truncates backend-boot.log via reset_boot_log on every launch; remove any prior case's
    # log before spawn so byte-offset slicing never truncates this case's log if it grows larger than
    # the previous case.
    try:
        boot_log.unlink(missing_ok=True)
    except OSError:
        pass
    boot_log_offset = 0
    stderr_log = case_dir / "desktop-stderr.log"

    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLIO_", "GACT_"))}
    env.update(
        CLIO_INSTALL_DOWNLOADS=str(downloads_dir.resolve()),
        CLIO_AGENT_HOME=str(agent_home.resolve()),
        CLIO_DESKTOP_HOME=str(desktop_home.resolve()),
        CLIO_RUNTIME_STATE_DIR=str(state_dir.resolve()),
        CLIO_ARC_CTE_DIR=str(cte_dir.resolve()),
        CLIO_CORE_PORT=str(core_port),
        CLIO_ARC_CTE_FILE_CAPACITY="64MB",
        CLIO_ARC_CTE_RAM_CAPACITY="64MB",
        CLIO_ENV_FILE_LOADED="1",
        CLIO_GACT_URL="http://127.0.0.1:9",
        GACT_DEBUG_SSE="1",
        WEBVIEW2_USER_DATA_FOLDER=str(webview_dir.resolve()),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={cdp_port} --remote-allow-origins=*",
    )
    if extra_env:
        env.update(extra_env)

    since = time.time()
    t0 = time.perf_counter()
    stderr_fp = stderr_log.open("wb")
    popen = subprocess.Popen(
        [str(desktop_exe)],
        cwd=str(desktop_exe.parent),
        env=env,
        stdout=stderr_fp,
        stderr=subprocess.STDOUT,
    )
    stderr_fp.close()
    desktop_proc = psutil.Process(popen.pid)

    startup: dict[str, Any] = {
        "window_visible_s": None,
        "window_foreground_s": None,
        "window_foreground_title": None,
        "window_title": None,
        "cdp_tauri_ready_s": None,
        "composer_visible_s": None,
        "composer_editable_s": None,
        "composer_focused_s": None,
        "composer_autofocus_on_launch": False,
        "phase_at_editable": None,
        "document_has_focus_at_editable": None,
        "foreground_is_desktop_at_editable": None,
        "active_element_at_editable": None,
        "initial_ui_probe": None,
        "backend_healthy_arc_s": None,
        "cold_input": None,
        "immediate_click": None,
    }

    ws_url: str | None = None
    page_url: str | None = None
    cdp_session: CdpSession | None = None
    backend_url: str | None = None
    backend_token: str | None = None
    last_health_err = "backend not discovered yet"
    editable_monotonic: float | None = None
    cold_typing_attempted = False
    immediate_click_attempted = False
    deadline = time.monotonic() + timeout

    try:
        while time.monotonic() < deadline:
            now_mono = time.perf_counter()
            elapsed = round(now_mono - t0, 3)
            if popen.poll() is not None:
                raise RuntimeError(
                    f"clio-desktop.exe exited early (rc={popen.returncode}). stderr tail:\n"
                    f"{stderr_log.read_text(encoding='utf-8', errors='replace')[-2000:]}"
                )

            if startup["window_visible_s"] is None:
                wins = _find_visible_windows_for_pid(popen.pid)
                if wins:
                    startup["window_visible_s"] = elapsed
                    startup["window_title"] = wins[0]["title"]

            if startup["window_foreground_s"] is None:
                fg = _foreground_window_info()
                fg_title = str(fg.get("title") or "").strip()
                if (
                    fg["pid"]
                    and fg["pid"] in _pid_and_descendants(popen.pid)
                    and fg_title
                    and not fg_title.lower().endswith("-siw")
                ):
                    startup["window_foreground_s"] = elapsed
                    startup["window_foreground_title"] = fg_title

            if ws_url is None:
                found_cdp = _probe_cdp_tauri_target(cdp_port)
                if found_cdp is not None:
                    ws_url, page_url = found_cdp
                    startup["cdp_tauri_ready_s"] = round(time.perf_counter() - t0, 3)
                    try:
                        cdp_session = CdpSession(ws_url)
                        cdp_session.eval_value(_INSTALL_ERROR_HOOK_JS, timeout=3.0)
                    except Exception:
                        if cdp_session is not None:
                            cdp_session.close()
                            cdp_session = None

            if cdp_session is not None and (
                startup["composer_editable_s"] is None
                or (cold_draft_prompt is not None and not cold_typing_attempted)
                or (click_first_enabled and cold_typing_attempted and not immediate_click_attempted)
            ):
                try:
                    probe = cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0)
                except Exception:
                    probe = None
                if isinstance(probe, dict):
                    probe_elapsed = round(time.perf_counter() - t0, 3)
                    if startup["composer_visible_s"] is None and probe.get("composerVisible"):
                        startup["composer_visible_s"] = probe_elapsed
                        startup["initial_ui_probe"] = probe

                    if (
                        startup["composer_editable_s"] is None
                        and probe.get("composerVisible")
                        and probe.get("composerEditable")
                    ):
                        startup["composer_editable_s"] = probe_elapsed
                        editable_monotonic = time.perf_counter()
                        pathname = str(probe.get("pathname") or "")
                        startup["phase_at_editable"] = (
                            "live_composer" if "/workspaces/" in pathname else "starting_shell"
                        )
                        startup["document_has_focus_at_editable"] = bool(probe.get("hasFocus"))
                        fg_now = _foreground_window_info()
                        fg_now_title = str(fg_now.get("title") or "").strip()
                        startup["foreground_is_desktop_at_editable"] = bool(
                            fg_now["pid"]
                            and fg_now["pid"] in _pid_and_descendants(popen.pid)
                            and fg_now_title
                            and not fg_now_title.lower().endswith("-siw")
                        )
                        startup["active_element_at_editable"] = {
                            "tag": probe.get("activeTag"),
                            "role": probe.get("activeRole"),
                            "ariaLabel": probe.get("activeAriaLabel"),
                        }

                    if (
                        startup["composer_editable_s"] is not None
                        and startup["composer_focused_s"] is None
                        and probe.get("composerFocused")
                    ):
                        startup["composer_focused_s"] = probe_elapsed
                        startup["composer_autofocus_on_launch"] = True

                    # Unmasked cold native typing: zero refocus clicks, zero `.focus()`, zero retries.
                    # Fire immediately once natural focus is present; if natural autofocus never arrives
                    # within a 1.0s passive settle window after editable, dispatch once anyway so a focus
                    # bug is exposed honestly rather than masked.
                    if (
                        cold_draft_prompt is not None
                        and not cold_typing_attempted
                        and startup["composer_editable_s"] is not None
                    ):
                        natural_focused = bool(probe.get("composerFocused"))
                        passive_settle_expired = (
                            editable_monotonic is not None
                            and (time.perf_counter() - editable_monotonic) >= 1.0
                        )
                        if natural_focused or passive_settle_expired:
                            cold_typing_attempted = True
                            pathname_before = str(probe.get("pathname") or "")
                            phase_at_first_char = (
                                "live_composer" if "/workspaces/" in pathname_before else "starting_shell"
                            )
                            typed_before_backend_ready = startup["backend_healthy_arc_s"] is None
                            typing_started_s = round(time.perf_counter() - t0, 3)

                            # Dispatch first character ONCE and observe DOM paint (up to 0.25s, zero retry).
                            first_ch = cold_draft_prompt[0]
                            cdp_session.send(
                                "Input.dispatchKeyEvent",
                                {"type": "keyDown", "text": first_ch, "unmodifiedText": first_ch},
                            )
                            cdp_session.send(
                                "Input.dispatchKeyEvent",
                                {"type": "keyUp", "text": first_ch, "unmodifiedText": first_ch},
                            )
                            first_text_seen = ""
                            first_char_displayed = False
                            first_text_displayed_s: float | None = None
                            first_poll_deadline = time.perf_counter() + 0.25
                            while time.perf_counter() < first_poll_deadline:
                                after_first = cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0) or {}
                                first_text_seen = (
                                    str(after_first.get("composerText") or "")
                                    .replace("\u200b", "")
                                    .replace("\ufeff", "")
                                )
                                if first_ch in first_text_seen:
                                    first_char_displayed = True
                                    first_text_displayed_s = round(time.perf_counter() - t0, 3)
                                    break
                                time.sleep(0.015)

                            # Dispatch remaining characters ONCE (no retries, no refocus).
                            for ch in cold_draft_prompt[1:]:
                                cdp_session.send(
                                    "Input.dispatchKeyEvent",
                                    {"type": "keyDown", "text": ch, "unmodifiedText": ch},
                                )
                                cdp_session.send(
                                    "Input.dispatchKeyEvent",
                                    {"type": "keyUp", "text": ch, "unmodifiedText": ch},
                                )
                            after_full: dict[str, Any] = {}
                            full_text_seen = ""
                            full_draft_displayed = False
                            full_draft_displayed_s: float | None = None
                            full_poll_deadline = time.perf_counter() + 0.35
                            while time.perf_counter() < full_poll_deadline:
                                after_full = cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0) or {}
                                full_text_seen = (
                                    str(after_full.get("composerText") or "")
                                    .replace("\u200b", "")
                                    .replace("\ufeff", "")
                                )
                                if full_text_seen.strip() == cold_draft_prompt:
                                    full_draft_displayed = True
                                    full_draft_displayed_s = round(time.perf_counter() - t0, 3)
                                    break
                                time.sleep(0.015)
                            pathname_after = str(after_full.get("pathname") or "")
                            phase_at_full_draft = (
                                "live_composer" if "/workspaces/" in pathname_after else "starting_shell"
                            )
                            startup["cold_input"] = {
                                "prompt": cold_draft_prompt,
                                "typing_started_s": typing_started_s,
                                "composer_focused_before_typing": natural_focused,
                                "passive_settle_expired_without_focus": (not natural_focused and passive_settle_expired),
                                "phase_at_first_char": phase_at_first_char,
                                "phase_at_full_draft": phase_at_full_draft,
                                "draft_typed_before_backend_ready": typed_before_backend_ready,
                                "first_char_displayed": first_char_displayed,
                                "first_text_displayed_s": first_text_displayed_s,
                                "full_draft_displayed_in_startup": full_draft_displayed,
                                "full_draft_displayed_s": full_draft_displayed_s,
                                "startup_composer_text_after_typing": full_text_seen,
                                "active_element_before_typing": {
                                    "tag": probe.get("activeTag"),
                                    "role": probe.get("activeRole"),
                                    "ariaLabel": probe.get("activeAriaLabel"),
                                    "hasFocus": probe.get("hasFocus"),
                                },
                                "foreground_window_before_typing": _foreground_window_info(),
                            }
                            # Re-probe immediately after typing so Send enable/click is measured
                            # without waiting through a 2s backend-health timeout loop iteration.
                            probe = after_full or (cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0) or probe)
                            if probe.get("sendDisabled") is not False:
                                probe = cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0) or probe

                    # Immediate single click at the VERY FIRST enabled state (zero waiting for
                    # provider readiness or backend health, zero retries, zero refocus).
                    if (
                        click_first_enabled
                        and cold_typing_attempted
                        and not immediate_click_attempted
                        and probe.get("sendPresent")
                        and probe.get("sendDisabled") is False
                        and isinstance(probe.get("sendRect"), dict)
                    ):
                        immediate_click_attempted = True
                        first_enabled_s = round(time.perf_counter() - t0, 3)
                        click_pathname = str(probe.get("pathname") or "")
                        click_phase = (
                            "live_composer" if "/workspaces/" in click_pathname else "starting_shell"
                        )
                        click_draft_text = (
                            str(probe.get("composerText") or "")
                            .replace("\u200b", "")
                            .replace("\ufeff", "")
                            .strip()
                        )
                        # Check non-blocking backend discoverability/health AT THE EXACT MOMENT OF CLICK
                        # without delaying the click itself.
                        backend_url_at_click = backend_url
                        backend_healthy_at_click = startup["backend_healthy_arc_s"] is not None
                        backend_health_snapshot_at_click: dict[str, Any] | None = None
                        if backend_url_at_click is not None and backend_token is not None:
                            try:
                                backend_health_snapshot_at_click = _call_json(
                                    f"{backend_url_at_click}/v1/health",
                                    backend_token,
                                    timeout=0.5,
                                )
                            except Exception as exc:
                                backend_health_snapshot_at_click = {"error": str(exc)}
                        sx = float(probe["sendRect"]["x"])
                        sy = float(probe["sendRect"]["y"])
                        cdp_session.send(
                            "Input.dispatchMouseEvent",
                            {"type": "mouseMoved", "x": sx, "y": sy},
                        )
                        cdp_session.send(
                            "Input.dispatchMouseEvent",
                            {
                                "type": "mousePressed",
                                "x": sx,
                                "y": sy,
                                "button": "left",
                                "clickCount": 1,
                            },
                        )
                        cdp_session.send(
                            "Input.dispatchMouseEvent",
                            {
                                "type": "mouseReleased",
                                "x": sx,
                                "y": sy,
                                "button": "left",
                                "clickCount": 1,
                            },
                        )
                        click_s = round(time.perf_counter() - t0, 3)
                        time.sleep(0.15)
                        post_click_probe = cdp_session.eval_value(_UI_PROBE_JS, timeout=3.0) or {}
                        post_body = str(post_click_probe.get("bodyTextSample") or "")
                        startup["immediate_click"] = {
                            "send_button_first_enabled_s": first_enabled_s,
                            "click_s": click_s,
                            "phase_at_click": click_phase,
                            "pathname_at_click": click_pathname,
                            "draft_text_at_click": click_draft_text,
                            "send_aria_label_at_click": probe.get("sendAriaLabel"),
                            "ui_model_selection_at_click": _extract_ui_model_selection(probe),
                            "backend_url_known_at_click": backend_url_at_click is not None,
                            "backend_healthy_arc_at_click": backend_healthy_at_click,
                            "backend_health_snapshot_at_click": backend_health_snapshot_at_click,
                            "real_startup_overlap": (not backend_healthy_at_click) or (click_phase == "starting_shell"),
                            "post_click_150ms_pathname": post_click_probe.get("pathname"),
                            "post_click_150ms_draft_text": (
                                str(post_click_probe.get("composerText") or "")
                                .replace("\u200b", "")
                                .replace("\ufeff", "")
                                .strip()
                            ),
                            "held_send_indicator_seen_150ms": (
                                "Sends when connected" in post_body
                                or "Sending" in post_body
                            ),
                            "post_click_150ms_body_sample": post_body[:500],
                            "post_click_150ms_visible_errors": post_click_probe.get("visibleErrors") or [],
                        }

            if backend_url is None:
                try:
                    for child in desktop_proc.children(recursive=True):
                        conn = _backend_connection(child)
                        if conn is not None:
                            backend_url, backend_token = conn
                            break
                except psutil.Error:
                    pass

            if backend_url is not None and backend_token is not None and startup["backend_healthy_arc_s"] is None:
                try:
                    health = _call_json(f"{backend_url}/v1/health", backend_token, timeout=5.0)
                    if _healthy_arc(health):
                        startup["backend_healthy_arc_s"] = round(time.perf_counter() - t0, 3)
                except Exception as exc:
                    last_health_err = str(exc)

            typing_gate_satisfied = cold_draft_prompt is None or cold_typing_attempted
            click_gate_satisfied = (not click_first_enabled) or immediate_click_attempted
            if (
                startup["backend_healthy_arc_s"] is not None
                and ws_url is not None
                and typing_gate_satisfied
                and click_gate_satisfied
            ):
                return {
                    "popen": popen,
                    "desktop_proc": desktop_proc,
                    "backend_url": backend_url,
                    "backend_token": backend_token,
                    "ws_url": ws_url,
                    "page_url": page_url,
                    "boot_log": boot_log,
                    "boot_log_offset": boot_log_offset,
                    "stderr_log": stderr_log,
                    "since": since,
                    "t0": t0,
                    "startup": startup,
                }
            fast_poll = (
                (cold_draft_prompt is not None and not cold_typing_attempted)
                or (click_first_enabled and cold_typing_attempted and not immediate_click_attempted)
            )
            time.sleep(0.015 if fast_poll else 0.1)
    finally:
        if cdp_session is not None:
            cdp_session.close()

    raise RuntimeError(
        f"Timed out waiting for Desktop ready (healthy={startup['backend_healthy_arc_s']}, "
        f"cdp={startup['cdp_tauri_ready_s']}, cold_typing_attempted={cold_typing_attempted}, "
        f"err={last_health_err})"
    )


def _configure_controlled_provider(
    backend_url: str, backend_token: str, model: ControlledModelServer, timeout: float = 60.0
) -> None:
    deadline = time.monotonic() + timeout
    _call_when_up(
        f"{backend_url}/v1/providers/servers",
        backend_token,
        "POST",
        {"preset_id": PRESET_ID, "address": model.address},
        deadline,
    )
    _call_when_up(
        f"{backend_url}/v1/session-defaults",
        backend_token,
        "PATCH",
        {"provider_id": PRESET_ID, "model_id": model.model_id},
        deadline,
    )


def _extract_part_texts(parts: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and part.get("text"):
            found.append(str(part["text"]))
        found.extend(_extract_part_texts(part.get("content") or []))
    return found


def _extract_tool_names(messages: list[dict[str, Any]]) -> list[str]:
    stack = [
        part
        for msg in messages
        if isinstance(msg, dict)
        for part in (msg.get("parts") or [])
        if isinstance(part, dict)
    ]
    names: list[str] = []
    while stack:
        part = stack.pop()
        if part.get("tool_name"):
            names.append(str(part["tool_name"]))
        for child in part.get("content") or []:
            if isinstance(child, dict):
                stack.append(child)
    return sorted(set(names))


def _run_benign_workspace_read_for_mcp(
    backend_url: str,
    backend_token: str,
    model: ControlledModelServer,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Run a separate benign workspace file read after typed first Send to establish actual MCP liveness."""
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    probe_token = f"mcp-probe-{secrets.token_hex(4)}"

    workspace = _call_when_up(
        f"{backend_url}/v1/workspaces/ws_default", backend_token, "GET", None, deadline
    )
    ws_root = Path(str(workspace["root_path"]))
    probe_file = ws_root / MCP_PROBE_FILENAME
    probe_file.write_text(f"Benign MCP liveness token: {probe_token}\n", encoding="utf-8")

    session = _call_when_up(
        f"{backend_url}/v1/sessions",
        backend_token,
        "POST",
        {
            "workspace_id": "ws_default",
            "title": "MCP liveness workspace read",
            "unattended": True,
        },
        deadline,
    )
    probe_sid = str(session["id"])
    _call_when_up(
        f"{backend_url}/v1/sessions/{probe_sid}/messages",
        backend_token,
        "POST",
        {
            "parts": [
                {
                    "type": "text",
                    "text": f"{MCP_PROBE_PROMPT_TAG}: read {MCP_PROBE_FILENAME}",
                }
            ],
            "model": {"provider_id": PRESET_ID, "model_id": model.model_id},
        },
        deadline,
    )

    answer = ""
    tools: list[str] = []
    while time.monotonic() < deadline:
        time.sleep(0.5)
        status = _call_json(f"{backend_url}/v1/sessions/{probe_sid}", backend_token).get("status")
        if status in {"running", "stopping"}:
            continue
        messages = _call_json(
            f"{backend_url}/v1/sessions/{probe_sid}/messages", backend_token
        ).get("messages", [])
        finished = [
            m
            for m in messages
            if isinstance(m, dict) and m.get("role") == "assistant" and m.get("stop_reason")
        ]
        if not finished:
            continue
        finished.sort(key=lambda m: str(m.get("created_at", "")))
        last = finished[-1]
        if last.get("stop_reason") != "end_turn" or last.get("error_info"):
            raise RuntimeError(
                f"Benign workspace read ended {last.get('stop_reason')}: {last.get('error_info')}"
            )
        answer = "\n".join(_extract_part_texts(last.get("parts") or []))
        tools = _extract_tool_names(messages)
        break
    else:
        raise TimeoutError(
            f"Benign workspace read did not finish within {timeout}s; journal={model.snapshot_journal()}"
        )

    if probe_token not in answer:
        raise RuntimeError(
            f"Benign workspace read did not return token {probe_token!r}: answer={answer!r}"
        )
    if not any(name.endswith("read_file") for name in tools):
        raise RuntimeError(f"Benign workspace read made no read_file tool call (tools={tools})")

    return {
        "session_id": probe_sid,
        "seconds": round(time.perf_counter() - started, 3),
        "tools": tools,
        "token_verified": True,
    }


def _extract_ui_model_selection(probe: dict[str, Any]) -> dict[str, Any]:
    return {
        "picker_present": bool(probe.get("modelPickerPresent")),
        "picker_text": probe.get("modelPickerText"),
        "picker_aria_description": probe.get("modelPickerAriaDescription"),
        "provider_slot": probe.get("modelChoiceProvider"),
        "model_slot": probe.get("modelChoiceModel"),
        "auth_state": probe.get("modelChoiceAuthState"),
    }


def _probe_shows_controlled_model(probe: dict[str, Any], body_text: str, model_id: str) -> bool:
    if probe.get("modelChoiceAuthState"):
        return False
    haystacks = [
        str(probe.get("modelPickerAriaDescription") or ""),
        str(probe.get("modelPickerText") or ""),
        str(probe.get("modelChoiceModel") or ""),
        body_text,
    ]
    return any(model_id in h for h in haystacks)


def _snapshot_backend_provider_state(backend_url: str, backend_token: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, ep in (
        ("session_defaults", "/v1/session-defaults"),
        ("provider_servers", "/v1/providers/servers"),
    ):
        try:
            out[key] = _call_json(f"{backend_url}{ep}", backend_token, timeout=5.0)
        except Exception as exc:
            out[key] = {"error": str(exc)}
    try:
        providers_resp = _call_json(f"{backend_url}/v1/providers", backend_token, timeout=5.0)
        if isinstance(providers_resp, dict):
            raw_list = providers_resp.get("providers") or providers_resp.get("presets") or []
            matched = []
            for p in raw_list:
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("id") or p.get("provider_id") or "")
                if pid == PRESET_ID or p.get("available") or p.get("models"):
                    matched.append(
                        {
                            "id": pid,
                            "name": p.get("name"),
                            "available": p.get("available"),
                            "availability": p.get("availability"),
                            "availability_detail": p.get("availability_detail"),
                            "api_base": p.get("api_base"),
                            "model_ids": [
                                str(m.get("id") or m) if isinstance(m, dict) else str(m)
                                for m in (p.get("models") or [])[:15]
                            ],
                        }
                    )
            out["providers_summary"] = {
                "active_model": providers_resp.get("active_model"),
                "default_model": providers_resp.get("default_model"),
                "total_providers": len(raw_list),
                "notable_providers": matched,
            }
        else:
            out["providers_summary"] = {"raw_type": type(providers_resp).__name__}
    except Exception as exc:
        out["providers_summary"] = {"error": str(exc)}
    return out


def _snapshot_backend_sessions_and_messages(
    backend_url: str,
    backend_token: str,
    extra_session_ids: list[str] | None = None,
    retry_503_timeout: float = 0.0,
) -> list[dict[str, Any]]:
    sessions_map: dict[str, dict[str, Any]] = {}
    try:
        resp = _call_json(f"{backend_url}/v1/sessions", backend_token, timeout=5.0)
        items = resp.get("sessions", []) if isinstance(resp, dict) else (resp if isinstance(resp, list) else [])
        for item in items:
            if isinstance(item, dict):
                sid = str(item.get("id") or item.get("session_id") or "")
                if sid:
                    sessions_map[sid] = item
    except Exception as exc:
        return [{"error": f"GET /v1/sessions failed: {exc}"}]

    for sid in extra_session_ids or []:
        if sid and sid not in sessions_map:
            try:
                item = _call_json(f"{backend_url}/v1/sessions/{sid}", backend_token, timeout=5.0)
                if isinstance(item, dict):
                    sessions_map[sid] = item
            except Exception as exc:
                sessions_map[sid] = {"id": sid, "fetch_error": str(exc)}

    records: list[dict[str, Any]] = []
    for sid, meta in sorted(sessions_map.items()):
        rec: dict[str, Any] = {
            "id": sid,
            "workspace_id": meta.get("workspace_id"),
            "status": meta.get("status"),
            "title": meta.get("title"),
            "provider_id": meta.get("provider_id")
            or ((meta.get("model") or {}).get("provider_id") if isinstance(meta.get("model"), dict) else None),
            "model_id": meta.get("model_id")
            or ((meta.get("model") or {}).get("model_id") if isinstance(meta.get("model"), dict) else None),
            "created_at": meta.get("created_at"),
            "metadata_model": (meta.get("metadata") or {}).get("model")
            if isinstance(meta.get("metadata"), dict)
            else None,
            "messages": [],
            "user_message_count": 0,
            "assistant_message_count": 0,
        }
        try:
            retry_start = time.monotonic()
            retry_deadline = retry_start + max(0.0, retry_503_timeout)
            retries_503 = 0
            while True:
                try:
                    msgs_resp = _call_json(f"{backend_url}/v1/sessions/{sid}/messages", backend_token, timeout=5.0)
                    break
                except urllib.error.HTTPError as http_exc:
                    if http_exc.code == 503 and time.monotonic() < retry_deadline:
                        retries_503 += 1
                        time.sleep(0.25)
                        continue
                    raise
            if retries_503 > 0:
                rec["messages_503_retries"] = retries_503
                rec["messages_ready_wait_s"] = round(time.monotonic() - retry_start, 3)
            msgs = (
                msgs_resp.get("messages", [])
                if isinstance(msgs_resp, dict)
                else (msgs_resp if isinstance(msgs_resp, list) else [])
            )
            summarized: list[dict[str, Any]] = []
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = m.get("role")
                if role == "user":
                    rec["user_message_count"] += 1
                elif role == "assistant":
                    rec["assistant_message_count"] += 1
                text = "\n".join(_extract_part_texts(m.get("parts") or []))
                summarized.append(
                    {
                        "id": m.get("id"),
                        "role": role,
                        "status": m.get("status"),
                        "stop_reason": m.get("stop_reason"),
                        "error_info": m.get("error_info"),
                        "provider_id": m.get("provider_id")
                        or ((m.get("model") or {}).get("provider_id") if isinstance(m.get("model"), dict) else None),
                        "model_id": m.get("model_id")
                        or ((m.get("model") or {}).get("model_id") if isinstance(m.get("model"), dict) else None),
                        "text_excerpt": text[:400],
                    }
                )
            rec["messages"] = summarized
            rec["message_count"] = len(summarized)
        except Exception as exc:
            rec["messages_error"] = str(exc)
        records.append(rec)
    return records


def _verify_handoff_send_once_and_reply(
    *,
    ws_url: str,
    backend_url: str,
    backend_token: str,
    desktop_pid: int,
    t0: float,
    startup: dict[str, Any],
    provider_configured_s: float,
    prompt_text: str,
    prompt_nonce: str,
    expected_reply_token: str,
    model: ControlledModelServer,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Verify startup draft survives handoff into live composer without retyping, sends once, gets one reply.

    Never refocuses the composer, never retypes, and never retries Send.
    Distinguishes window, editable, first text, Send enabled, provider readiness, navigation, send,
    and reply times; captures selected provider/model, navigation, visible errors, and stored
    sessions/messages independently even on failure.
    """
    deadline = time.monotonic() + timeout
    cold_input = startup.get("cold_input") or {}
    live_composer_ready_s: float | None = None
    send_button_enabled_s: float | None = None
    provider_ready_s: float | None = None
    navigation_s: float | None = None
    send_dispatched_s: float | None = None
    first_reply_visible_s: float | None = None
    send_to_reply_s: float | None = None
    first_visible_error_after_send_s: float | None = None
    first_visible_error_after_send: list[str] = []

    live_composer_text_after_handoff = ""
    draft_survived_handoff = False
    composer_focused_after_handoff = False
    live_composer_text_before_send = ""
    draft_intact_before_send = False
    pre_send_model_calls = len(model.snapshot_journal())
    send_button_enabled = False
    send_clicked = False
    navigated_pathname: str | None = None
    navigated_sid: str | None = None
    reply_rendered_in_log = False
    rendered_reply_count = 0
    typed_send_model_calls = 0
    user_message_count = 0
    assistant_message_count = 0
    assistant_message_has_token = False
    page_errors: list[str] = []
    fg_after_handoff = _foreground_window_info()
    fg_is_desktop_after_handoff = False

    handoff_ui_model: dict[str, Any] = {}
    pre_send_ui_state: dict[str, Any] = {}
    post_send_ui_state: dict[str, Any] = {}
    backend_provider_state_pre_send: dict[str, Any] = {}
    backend_provider_state_post_send: dict[str, Any] = {}

    with CdpSession(ws_url) as cdp:
        cdp.eval_value(_INSTALL_ERROR_HOOK_JS, timeout=5.0)
        # Wait for handoff from DesktopStartingShell into live /workspaces/<ws>/new composer.
        while time.monotonic() < deadline:
            probe = cdp.eval_value(_UI_PROBE_JS, timeout=5.0)
            if (
                isinstance(probe, dict)
                and "/workspaces/" in str(probe.get("pathname") or "")
                and probe.get("composerVisible")
                and probe.get("composerEditable")
            ):
                live_composer_ready_s = round(time.perf_counter() - t0, 3)
                break
            time.sleep(0.05)

        if live_composer_ready_s is not None:
            # Allow 2 animation frames for WorkspaceDraft arrival useEffect to commit startup.text;
            # NEVER refocus and NEVER retype.
            cdp.eval_value(
                "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))",
                timeout=5.0,
            )
            handoff_probe = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or {}
            handoff_ui_model = _extract_ui_model_selection(handoff_probe)
            fg_after_handoff = _foreground_window_info()
            desktop_tree = _pid_and_descendants(desktop_pid)
            fg_is_desktop_after_handoff = bool(
                fg_after_handoff["pid"] and fg_after_handoff["pid"] in desktop_tree
            )
            live_composer_text_after_handoff = (
                str(handoff_probe.get("composerText") or "")
                .replace("\u200b", "")
                .replace("\ufeff", "")
                .strip()
            )
            draft_survived_handoff = live_composer_text_after_handoff == prompt_text
            composer_focused_after_handoff = bool(handoff_probe.get("composerFocused"))
            page_errors = list(handoff_probe.get("pageErrors") or [])

            # Distinguish enabled Send button from controlled provider/model readiness without retyping or refocusing.
            ready_probe: dict[str, Any] = handoff_probe
            readiness_deadline = min(deadline, time.monotonic() + 25.0)
            while time.monotonic() < readiness_deadline:
                p = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or {}
                body_text = str(cdp.eval_value("document.body?.innerText || ''", timeout=5.0) or "")
                ready_probe = p
                is_send_enabled = bool(p.get("sendPresent")) and p.get("sendDisabled") is False
                if is_send_enabled and send_button_enabled_s is None:
                    send_button_enabled_s = round(time.perf_counter() - t0, 3)
                if _probe_shows_controlled_model(p, body_text, model.model_id) and is_send_enabled:
                    provider_ready_s = round(time.perf_counter() - t0, 3)
                    break
                time.sleep(0.1)

            live_composer_text_before_send = (
                str(ready_probe.get("composerText") or "")
                .replace("\u200b", "")
                .replace("\ufeff", "")
                .strip()
            )
            draft_intact_before_send = live_composer_text_before_send == prompt_text
            pre_send_model_calls = len(model.snapshot_journal())
            send_button_enabled = (
                bool(ready_probe.get("sendPresent")) and ready_probe.get("sendDisabled") is False
            )
            page_errors = list(ready_probe.get("pageErrors") or [])
            pre_send_pathname = str(ready_probe.get("pathname") or "")
            backend_provider_state_pre_send = _snapshot_backend_provider_state(
                backend_url, backend_token
            )
            pre_send_ui_state = {
                "pathname": pre_send_pathname,
                "href": ready_probe.get("href"),
                "ui_model_selection": _extract_ui_model_selection(ready_probe),
                "send_present": bool(ready_probe.get("sendPresent")),
                "send_disabled": ready_probe.get("sendDisabled"),
                "send_aria_label": ready_probe.get("sendAriaLabel"),
                "visible_errors": list(ready_probe.get("visibleErrors") or []),
                "page_errors": list(page_errors),
                "body_text_sample": ready_probe.get("bodyTextSample"),
            }

            # Click Send ONCE (zero retries, zero retyping, zero refocus).
            if (
                draft_survived_handoff
                and draft_intact_before_send
                and send_button_enabled
                and ready_probe.get("sendRect")
                and pre_send_model_calls == 0
            ):
                send_t0 = time.perf_counter()
                send_dispatched_s = round(send_t0 - t0, 3)
                send_rect = ready_probe["sendRect"]
                cdp.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mousePressed",
                        "x": send_rect["x"],
                        "y": send_rect["y"],
                        "button": "left",
                        "clickCount": 1,
                    },
                )
                cdp.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseReleased",
                        "x": send_rect["x"],
                        "y": send_rect["y"],
                        "button": "left",
                        "clickCount": 1,
                    },
                )
                send_clicked = True

                post_send_deadline = min(deadline, time.monotonic() + 45.0)
                last_probe: dict[str, Any] = ready_probe
                while time.monotonic() < post_send_deadline:
                    p = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or {}
                    last_probe = p
                    cur_path = str(p.get("pathname") or "")
                    if navigated_pathname is None and (
                        "/sessions/" in cur_path or (cur_path and cur_path != pre_send_pathname)
                    ):
                        navigation_s = round(time.perf_counter() - t0, 3)
                        navigated_pathname = cur_path
                        m = re.search(r"/sessions/([^/?#]+)", cur_path)
                        navigated_sid = m.group(1) if m else None
                    elif "/sessions/" in cur_path and navigated_sid is None:
                        navigated_pathname = cur_path
                        m = re.search(r"/sessions/([^/?#]+)", cur_path)
                        navigated_sid = m.group(1) if m else None

                    vis_errs = list(p.get("visibleErrors") or [])
                    if vis_errs and first_visible_error_after_send_s is None:
                        first_visible_error_after_send_s = round(time.perf_counter() - t0, 3)
                        first_visible_error_after_send = vis_errs

                    if (
                        "/sessions/" in cur_path
                        and expected_reply_token in str(p.get("logText") or "")
                    ):
                        first_reply_visible_s = round(time.perf_counter() - t0, 3)
                        send_to_reply_s = round(time.perf_counter() - send_t0, 3)
                        navigated_pathname = cur_path
                        m = re.search(r"/sessions/([^/?#]+)", cur_path)
                        navigated_sid = m.group(1) if m else navigated_sid
                        reply_rendered_in_log = True
                        break
                    time.sleep(0.1)

                # Brief settle to capture final post-send UI state, rendered count, and any late errors/toasts.
                time.sleep(0.5)
                settled_probe = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or last_probe
                cur_settled_path = str(settled_probe.get("pathname") or "")
                if navigated_pathname is None and "/sessions/" in cur_settled_path:
                    navigated_pathname = cur_settled_path
                    m = re.search(r"/sessions/([^/?#]+)", cur_settled_path)
                    navigated_sid = m.group(1) if m else navigated_sid
                rendered_reply_count = str(settled_probe.get("logText") or "").count(
                    expected_reply_token
                )
                page_errors = list(settled_probe.get("pageErrors") or [])
                post_send_ui_state = {
                    "pathname": cur_settled_path,
                    "href": settled_probe.get("href"),
                    "ui_model_selection": _extract_ui_model_selection(settled_probe),
                    "composer_text": (
                        str(settled_probe.get("composerText") or "")
                        .replace("\u200b", "")
                        .replace("\ufeff", "")
                        .strip()
                    ),
                    "send_present": bool(settled_probe.get("sendPresent")),
                    "send_disabled": settled_probe.get("sendDisabled"),
                    "log_present": bool(settled_probe.get("logPresent")),
                    "log_text_excerpt": str(settled_probe.get("logText") or "")[:1200],
                    "visible_errors": list(settled_probe.get("visibleErrors") or []),
                    "first_visible_error_after_send_s": first_visible_error_after_send_s,
                    "first_visible_error_after_send": first_visible_error_after_send,
                    "page_errors": list(page_errors),
                    "body_text_sample": settled_probe.get("bodyTextSample"),
                }

    backend_provider_state_post_send = _snapshot_backend_provider_state(backend_url, backend_token)
    backend_sessions_after_send = _snapshot_backend_sessions_and_messages(
        backend_url,
        backend_token,
        extra_session_ids=[navigated_sid] if navigated_sid else [],
    )
    stored_session_ids_after_send = [
        str(s["id"]) for s in backend_sessions_after_send if isinstance(s, dict) and s.get("id")
    ]

    typed_send_journal = model.snapshot_journal()
    typed_send_model_calls = sum(
        1 for entry in typed_send_journal if prompt_nonce in str(entry.get("latest_user") or "")
    )

    # Evaluate stored messages independently even when navigation or expected reply failed.
    target_session_record: dict[str, Any] | None = None
    if navigated_sid:
        target_session_record = next(
            (s for s in backend_sessions_after_send if s.get("id") == navigated_sid), None
        )
    elif len(stored_session_ids_after_send) == 1:
        target_session_record = backend_sessions_after_send[0]

    if target_session_record is not None:
        user_message_count = int(target_session_record.get("user_message_count") or 0)
        assistant_message_count = int(target_session_record.get("assistant_message_count") or 0)
        assistant_message_has_token = any(
            m.get("role") == "assistant"
            and expected_reply_token in str(m.get("text_excerpt") or "")
            for m in (target_session_record.get("messages") or [])
        )

    sent_once_with_one_reply = (
        send_clicked
        and reply_rendered_in_log
        and typed_send_model_calls == 1
        and user_message_count == 1
        and assistant_message_count == 1
        and assistant_message_has_token
        and rendered_reply_count == 1
    )

    readiness_s = provider_ready_s
    send_enabled_before_provider_ready = bool(
        send_button_enabled_s is not None
        and (provider_ready_s is None or send_button_enabled_s < provider_ready_s)
    )

    first_text_s = cold_input.get("first_text_displayed_s")
    timings = {
        "window_visible_s": startup.get("window_visible_s"),
        "window_foreground_s": startup.get("window_foreground_s"),
        "cdp_tauri_ready_s": startup.get("cdp_tauri_ready_s"),
        "composer_editable_s": startup.get("composer_editable_s"),
        "composer_focused_s": startup.get("composer_focused_s"),
        "first_text_displayed_s": first_text_s,
        "full_draft_displayed_s": cold_input.get("full_draft_displayed_s"),
        "backend_healthy_arc_s": startup.get("backend_healthy_arc_s"),
        "provider_configured_s": provider_configured_s,
        "live_composer_ready_s": live_composer_ready_s,
        "send_button_enabled_s": send_button_enabled_s,
        "provider_ready_s": provider_ready_s,
        "readiness_s": readiness_s,
        "send_dispatched_s": send_dispatched_s,
        "navigation_s": navigation_s,
        "first_visible_error_after_send_s": first_visible_error_after_send_s,
        "first_reply_visible_s": first_reply_visible_s,
        "send_to_reply_s": send_to_reply_s,
    }

    target_met = first_text_s is not None and float(first_text_s) <= USABILITY_FIRST_TEXT_TARGET_SECONDS
    usability_finding = (
        None
        if target_met
        else (
            f"Cold first-input usability target (~{USABILITY_FIRST_TEXT_TARGET_SECONDS}s) missed: "
            f"first_text_displayed_s={first_text_s}s "
            f"(window={timings['window_visible_s']}s, editable={timings['composer_editable_s']}s, "
            f"focused={timings['composer_focused_s']}s, send_enabled={timings['send_button_enabled_s']}s, "
            f"provider_ready={timings['provider_ready_s']}s, send={timings['send_dispatched_s']}s, "
            f"reply={timings['first_reply_visible_s']}s)"
        )
    )

    return {
        "timings": timings,
        "usability_target": {
            "target_seconds": USABILITY_FIRST_TEXT_TARGET_SECONDS,
            "first_text_displayed_s": first_text_s,
            "met": target_met,
            "finding": usability_finding,
        },
        "cold_input": cold_input,
        "typed_prompt": prompt_text,
        "live_composer_text_after_handoff": live_composer_text_after_handoff,
        "draft_survived_handoff": draft_survived_handoff,
        "composer_focused_after_handoff": composer_focused_after_handoff,
        "handoff_ui_model_selection": handoff_ui_model,
        "foreground_window_after_handoff": fg_after_handoff,
        "foreground_is_desktop_after_handoff": fg_is_desktop_after_handoff,
        "live_composer_text_before_send": live_composer_text_before_send,
        "draft_intact_before_send": draft_intact_before_send,
        "pre_send_model_calls": pre_send_model_calls,
        "send_button_enabled": send_button_enabled,
        "provider_ready_at_send": provider_ready_s is not None,
        "send_enabled_before_provider_ready": send_enabled_before_provider_ready,
        "send_clicked": send_clicked,
        "navigated_pathname": navigated_pathname,
        "navigated_session_id": navigated_sid,
        "stored_session_ids_after_send": stored_session_ids_after_send,
        "reply_rendered_in_log": reply_rendered_in_log,
        "rendered_reply_count": rendered_reply_count,
        "typed_send_model_calls": typed_send_model_calls,
        "user_message_count": user_message_count,
        "assistant_message_count": assistant_message_count,
        "assistant_message_has_token": assistant_message_has_token,
        "sent_once_with_one_reply": sent_once_with_one_reply,
        "pre_send_ui_state": pre_send_ui_state,
        "post_send_ui_state": post_send_ui_state,
        "backend_provider_state_pre_send": backend_provider_state_pre_send,
        "backend_provider_state_post_send": backend_provider_state_post_send,
        "backend_sessions_after_send": backend_sessions_after_send,
        "page_errors": page_errors,
        "model_journal": typed_send_journal,
    }


def _trigger_quit_clio_via_cdp(
    ws_url: str,
    page_url: str,
    popen: subprocess.Popen[bytes],
    timeout: float = 20.0,
    tracked_procs: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], int | None, float]:
    eval_reply: Any = None
    eval_error: str | None = None
    tracked: dict[int, dict[str, Any]] = {}
    for item in tracked_procs or []:
        pid = int(item["pid"])
        tracked[pid] = {
            "pid": pid,
            "ppid": item.get("ppid"),
            "name": item.get("name"),
            "role": item.get("role"),
            "create_time": item.get("create_time"),
            "gone_ms": None,
        }
    if popen.pid not in tracked:
        tracked[popen.pid] = {
            "pid": popen.pid,
            "ppid": None,
            "name": "clio-desktop.exe",
            "role": "desktop",
            "create_time": None,
            "gone_ms": None,
        }

    with ws_connect(ws_url, open_timeout=5, close_timeout=2) as ws:
        t0 = time.perf_counter()
        ws.send(
            json.dumps(
                {
                    "id": 2,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": "window.__TAURI_INTERNALS__.invoke('quit_clio', { closeRelays: true })",
                        "awaitPromise": False,
                        "returnByValue": False,
                    },
                }
            )
        )
        try:
            eval_reply = json.loads(ws.recv(timeout=2.0))
        except Exception as exc:
            eval_error = str(exc)

    exit_code: int | None = None
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        now_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        for pid, rec in tracked.items():
            if rec["gone_ms"] is not None:
                continue
            try:
                p = psutil.Process(pid)
                alive = p.is_running()
                if alive and rec["create_time"] is not None:
                    if abs(p.create_time() - float(rec["create_time"])) > 2.0:
                        alive = False
            except psutil.Error:
                alive = False
            if not alive:
                rec["gone_ms"] = now_ms
        rc = popen.poll()
        if rc is not None:
            exit_code = rc
            if tracked[popen.pid]["gone_ms"] is None:
                tracked[popen.pid]["gone_ms"] = now_ms
            break
        time.sleep(0.05)

    quit_seconds = round(time.perf_counter() - t0, 3)
    exit_timeline = sorted(
        [
            {
                "pid": r["pid"],
                "ppid": r["ppid"],
                "name": r["name"],
                "role": r["role"],
                "gone_ms": r["gone_ms"],
            }
            for r in tracked.values()
        ],
        key=lambda r: (r["gone_ms"] is None, r["gone_ms"] if r["gone_ms"] is not None else 999999, r["role"] or "", r["pid"]),
    )
    return (
        {
            "trigger": "tauri_ipc:quit_clio",
            "cdp_page_url": page_url,
            "cdp_eval_reply": eval_reply,
            "cdp_eval_error": eval_error,
            "exit_timeline_ms": exit_timeline,
        },
        exit_code,
        quit_seconds,
    )


# ---------------------------------------------------------------------------
# Real independent clio_agent peer client (reused from 51637242287)
# ---------------------------------------------------------------------------


_REAL_PEER_SCRIPT = r"""
import json
import logging
import os
import pathlib
import sys
import time

case_dir = pathlib.Path(sys.argv[1])
state_dir = pathlib.Path(sys.argv[2])
ready_file = case_dir / "peer-ready.json"
cmd_file = case_dir / "peer-cmd.txt"
activity_file = case_dir / "peer-activity.json"
shutdown_file = case_dir / "peer-shutdown.json"
peer_log = case_dir / "peer.log"

logging.basicConfig(
    filename=str(peer_log),
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("clio.proof.peer")
pid = os.getpid()
log.info("peer starting pid=%s exe=%s", pid, sys.executable)

from clio_agent.arc.storage import ClioCoreStore, make_arc_store, release_runtime_client

store = make_arc_store()
pre_key = f"peer-pre-{pid}"
pre_payload = f"pre-quit-peer-{pid}".encode("utf-8")
store.put("sessions", pre_key, pre_payload)
got_pre = store.get("sessions", pre_key)
if got_pre != pre_payload:
    raise RuntimeError(f"pre-quit roundtrip mismatch: {got_pre!r} != {pre_payload!r}")
store.delete("sessions", pre_key)

lease_path = state_dir / "clio-runtime.clients" / str(pid)
if not lease_path.is_file():
    raise RuntimeError(f"real clio_agent peer did not register lease at {lease_path}")

log.info("peer attached and verified pre-quit CTE roundtrip; lease=%s", lease_path)
ready_file.write_text(
    json.dumps({"pid": pid, "exe": sys.executable, "lease": str(lease_path), "pre_quit_roundtrip_ok": True}),
    encoding="utf-8",
)

activity_done = False
while True:
    if cmd_file.is_file():
        cmd = cmd_file.read_text(encoding="utf-8").strip()
        if cmd == "ACTIVITY" and not activity_done:
            activity_done = True
            verified = 0
            for idx in range(3):
                key = f"peer-post-{pid}-{idx}"
                payload = f"post-quit-live-daemon-{pid}-{idx}".encode("utf-8")
                store.put("sessions", key, payload)
                got = store.get("sessions", key)
                if got != payload:
                    raise RuntimeError(f"post-quit roundtrip {idx} mismatch: {got!r}")
                names = list(store.query_names("sessions", name_re=f"peer-post-{pid}-{idx}"))
                if key not in names:
                    raise RuntimeError(f"post-quit query_names missing {key!r}: {names!r}")
                store.delete("sessions", key)
                verified += 1
                log.info("post-quit CTE roundtrip %d/3 verified via surviving daemon", verified)
            rt_log = state_dir / "clio-runtime.log"
            activity_file.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "verified_roundtrips": verified,
                        "daemon_pidfile_present": (state_dir / "clio-runtime.pid").is_file(),
                        "runtime_log_exists": rt_log.is_file(),
                        "runtime_log_bytes": rt_log.stat().st_size if rt_log.is_file() else 0,
                    }
                ),
                encoding="utf-8",
            )
        elif cmd == "SHUTDOWN":
            log.info("peer starting final clean shutdown (drop_native_handles + release_runtime_client)")
            t0 = time.perf_counter()
            ClioCoreStore.drop_native_handles()
            release_runtime_client()
            elapsed = round(time.perf_counter() - t0, 3)
            log.info("peer final clean shutdown complete in %.3fs", elapsed)
            shutdown_file.write_text(json.dumps({"ok": True, "release_seconds": elapsed}), encoding="utf-8")
            break
    time.sleep(0.1)
"""


def _spawn_real_peer_client(
    python_exe: Path,
    case_dir: Path,
    state_dir: Path,
    cte_dir: Path,
    core_port: int,
) -> tuple[subprocess.Popen[bytes], Path, int, Path]:
    if not python_exe.is_file():
        raise RuntimeError(f"Real peer Python not found at {python_exe}")
    peer_home = case_dir / "peer-agent-home"
    peer_home.mkdir(parents=True, exist_ok=True)
    peer_stderr = case_dir / "peer-stderr.log"
    ready_file = case_dir / "peer-ready.json"

    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLIO_", "GACT_"))}
    env.update(
        CLIO_AGENT_HOME=str(peer_home.resolve()),
        CLIO_RUNTIME_STATE_DIR=str(state_dir.resolve()),
        CLIO_ARC_CTE_DIR=str(cte_dir.resolve()),
        CLIO_CORE_PORT=str(core_port),
        CLIO_ARC_CTE_FILE_CAPACITY="64MB",
        CLIO_ARC_CTE_RAM_CAPACITY="64MB",
        CLIO_ENV_FILE_LOADED="1",
        CTP_LOG_LEVEL="info",
    )

    err_fp = peer_stderr.open("wb")
    proc = subprocess.Popen(
        [str(python_exe), "-I", "-B", "-c", _REAL_PEER_SCRIPT, str(case_dir), str(state_dir)],
        cwd=str(case_dir),
        env=env,
        stdout=err_fp,
        stderr=subprocess.STDOUT,
    )
    err_fp.close()

    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if ready_file.is_file():
            info = json.loads(ready_file.read_text(encoding="utf-8"))
            return proc, Path(info["lease"]), int(info["pid"]), peer_stderr
        if proc.poll() is not None:
            err_tail = peer_stderr.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"Real peer exited early (rc={proc.returncode}):\n{err_tail}")
        time.sleep(0.1)
    proc.kill()
    err_tail = peer_stderr.read_text(encoding="utf-8", errors="replace")[-2000:]
    raise RuntimeError(f"Timed out waiting for real peer ready:\n{err_tail}")


def _wait_json_file(
    path: Path, proc: subprocess.Popen[bytes], stderr_path: Path, timeout: float = 20.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        if proc.poll() is not None and not path.is_file():
            err_tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"Peer exited (rc={proc.returncode}) before writing {path.name}:\n{err_tail}")
        time.sleep(0.1)
    err_tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-2000:]
    raise RuntimeError(f"Timed out waiting for {path.name}:\n{err_tail}")


def _remaining_leases(state_dir: Path) -> list[str]:
    clients_dir = state_dir / "clio-runtime.clients"
    if not clients_dir.is_dir():
        return []
    return sorted(p.name for p in clients_dir.iterdir() if p.is_file())


def _cleanup_processes(procs: list[dict[str, Any]]) -> None:
    for item in procs:
        try:
            proc = psutil.Process(item["pid"])
            if proc.is_running():
                proc.kill()
        except psutil.Error:
            pass


def _copy_case_artifacts(
    boot_log: Path,
    boot_log_offset: int,
    stderr_log: Path,
    state_dir: Path,
    dest_dir: Path,
    extra_files: list[Path] | None = None,
) -> tuple[str, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    boot_text = ""
    stderr_text = ""
    if boot_log.is_file():
        raw = boot_log.read_bytes()
        sliced = raw[boot_log_offset:] if boot_log_offset <= len(raw) else raw
        boot_text = sliced.decode("utf-8", errors="replace")
        (dest_dir / "backend-boot.log").write_bytes(sliced)
    if stderr_log.is_file():
        stderr_text = stderr_log.read_text(encoding="utf-8", errors="replace")
        shutil.copy2(stderr_log, dest_dir / "desktop-stderr.log")
    rt_log = state_dir / "clio-runtime.log"
    if rt_log.is_file():
        shutil.copy2(rt_log, dest_dir / "clio-runtime.log")
    for extra in extra_files or []:
        if extra.is_file():
            shutil.copy2(extra, dest_dir / extra.name)
    return boot_text, stderr_text


# ---------------------------------------------------------------------------
# Strict case evaluator
# ---------------------------------------------------------------------------


def _evaluate_case(cname: str, data: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    logs = data.get("logs", {})
    rc = data.get("desktop_exit_code")
    q_s = data.get("quit_seconds")

    if rc != 0:
        errs.append(f"{cname}: desktop_exit_code={rc} (expected 0)")
    if not logs.get("has_desktop_shutdown_http") or not logs.get("has_managed_shutdown_requested"):
        errs.append(
            f"{cname}: Quit did not reach Desktop backend "
            f"(http={logs.get('has_desktop_shutdown_http')}, req={logs.get('has_managed_shutdown_requested')})"
        )
    if not logs.get("has_managed_shutdown_complete"):
        errs.append(f"{cname}: missing managed.shutdown_complete")
    if not logs.get("has_release_after_drain"):
        errs.append(f"{cname}: missing runtime.release_after_drain")
    if logs.get("used_remote_pack_fallback"):
        errs.append(f"{cname}: Desktop fell back to remote runtime download instead of CLIO_INSTALL_DOWNLOADS")
    if q_s is None or q_s >= HARD_QUIT_BUDGET_SECONDS:
        errs.append(f"{cname}: quit_seconds={q_s}s >= {HARD_QUIT_BUDGET_SECONDS}s hard gate")

    if not logs.get("supervisor_clean_graceful"):
        errs.append(
            f"{cname}: missing clean graceful supervisor completion with forced=0: {logs.get('supervisor_lines')}"
        )
    if logs.get("any_forced_cleanup"):
        errs.append(
            f"{cname}: forced cleanup detected "
            f"(stalled_3s={logs.get('supervisor_stalled_3s')}, "
            f"force_reaped_stragglers={logs.get('supervisor_force_reaped_stragglers')}, "
            f"escalation_complete={logs.get('supervisor_escalation_complete')}, "
            f"forced_counts={logs.get('supervisor_forced_counts')}, "
            f"sweep_stopped={logs.get('desktop_quit_sweep_stopped')}, "
            f"core_hard_kill={logs.get('has_core_hard_kill')})"
        )
    if logs.get("post_shutdown_http_requests"):
        errs.append(f"{cname}: post-shutdown HTTP requests: {logs.get('post_shutdown_http_requests')[:5]}")
    if logs.get("post_shutdown_sse_events"):
        errs.append(f"{cname}: post-shutdown SSE reconnect events: {logs.get('post_shutdown_sse_events')[:5]}")

    owned_surv = data.get("after_quit_owned_app_survivors", [])
    if owned_surv:
        desc = [f"{p.get('role')}:{p.get('name')}:{p.get('pid')}" for p in owned_surv]
        errs.append(f"{cname}: owned app survivors={desc}")

    startup = data.get("startup", {})
    if startup.get("window_visible_s") is None:
        errs.append(f"{cname}: native window never became visible")

    if cname.startswith("other_lease_quit"):
        if not data.get("independent_client_survived"):
            errs.append(f"{cname}: independent peer ({data.get('peer_kind')}) was killed")
        if not data.get("daemon_survived"):
            errs.append(f"{cname}: shared clio-run.exe daemon did not survive Desktop Quit")
        if not data.get("log_pump_survived"):
            errs.append(f"{cname}: runtime_log_pump.py did not survive Desktop Quit")
        if not logs.get("spared_daemon_helpers_lines"):
            errs.append(f"{cname}: missing spared_daemon_helpers telemetry in boot log")
        if not data.get("post_quit_peer_activity_ok"):
            errs.append(f"{cname}: surviving peer post-quit CTE activity failed")
        if not data.get("post_quit_peer_log_present"):
            errs.append(f"{cname}: surviving peer log missing or empty")
        if data.get("peer_final_exit_code") != 0:
            errs.append(f"{cname}: peer_final_exit_code={data.get('peer_final_exit_code')} (expected 0)")
        final_surv = data.get("after_final_shutdown_survivors", [])
        if final_surv:
            desc = [f"{p.get('role')}:{p.get('name')}:{p.get('pid')}" for p in final_surv]
            errs.append(f"{cname}: survivors after final clean peer shutdown={desc}")
        final_leases = data.get("after_final_shutdown_remaining_leases", [])
        if final_leases:
            errs.append(f"{cname}: remaining leases after final clean peer shutdown={final_leases}")
        if not data.get("runtime_log_grew_after_desktop_quit"):
            errs.append(
                f"{cname}: clio-runtime.log did not grow after Desktop Quit "
                f"(before={data.get('runtime_log_bytes_before_quit')}, "
                f"after_final={data.get('runtime_log_bytes_after_final_shutdown')})"
            )
    else:
        if not logs.get("has_core_clean_stop"):
            errs.append(f"{cname}: missing clio-core path=clean_stop")
        core_surv = data.get("after_quit_core_survivors", [])
        if core_surv:
            desc = [f"{p.get('name')}:{p.get('pid')}" for p in core_surv]
            errs.append(f"{cname}: surviving core daemons={desc}")
        rem_leases = data.get("after_quit_remaining_leases", [])
        if rem_leases:
            errs.append(f"{cname}: remaining leases={rem_leases}")
        if cname == "last_client_quit":
            chat = data.get("cold_first_input") or {}
            cold = chat.get("cold_input") or {}
            timings = chat.get("timings") or {}
            if timings.get("composer_editable_s") is None:
                errs.append(f"{cname}: visible editable composer never appeared on cold launch")
            if not cold.get("first_char_displayed") or timings.get("first_text_displayed_s") is None:
                errs.append(
                    f"{cname}: cold native keyboard input did not display text without refocus "
                    f"(focused_before_typing={cold.get('composer_focused_before_typing')}, "
                    f"active={cold.get('active_element_before_typing')}, "
                    f"fg={cold.get('foreground_window_before_typing')})"
                )
            if not cold.get("full_draft_displayed_in_startup"):
                errs.append(
                    f"{cname}: full startup draft did not display in cold composer "
                    f"(got {cold.get('startup_composer_text_after_typing')!r})"
                )
            if not chat.get("draft_survived_handoff"):
                errs.append(
                    f"{cname}: startup draft did not survive handoff into live composer without retyping "
                    f"(got {chat.get('live_composer_text_after_handoff')!r}, expected {chat.get('typed_prompt')!r})"
                )
            if not chat.get("draft_intact_before_send"):
                errs.append(
                    f"{cname}: surviving draft changed or disappeared before Send "
                    f"(got {chat.get('live_composer_text_before_send')!r})"
                )
            if chat.get("pre_send_model_calls", 0) != 0:
                errs.append(
                    f"{cname}: unexpected model calls before Send ({chat.get('pre_send_model_calls')})"
                )
            if not chat.get("reply_rendered_in_log"):
                errs.append(f"{cname}: single Send of surviving draft did not render controlled reply")
            if not chat.get("sent_once_with_one_reply"):
                errs.append(
                    f"{cname}: did not send once with one reply "
                    f"(model_calls={chat.get('typed_send_model_calls')}, "
                    f"user_msgs={chat.get('user_message_count')}, "
                    f"assistant_msgs={chat.get('assistant_message_count')}, "
                    f"rendered_reply_count={chat.get('rendered_reply_count')})"
                )
            if chat.get("page_errors"):
                errs.append(f"{cname}: page errors during startup/first chat: {chat.get('page_errors')}")
            if not data.get("mcp_live_before_quit"):
                errs.append(f"{cname}: expected live clio-relay MCP before quit")
        if cname == "reopen_recovery":
            if not data.get("session_recovered"):
                errs.append(
                    f"{cname}: prior session {data.get('expected_session_id')!r} not recovered "
                    f"(found {data.get('recovered_session_ids')})"
                )
            if not data.get("reply_persisted_on_reopen"):
                errs.append(f"{cname}: controlled reply text was not persisted on reopen")
        if cname == "cold_preparation_active_quit":
            if data.get("after_quit_prep_worker_survivors"):
                desc = [
                    f"{p.get('role')}:{p.get('name')}:{p.get('pid')}"
                    for p in data["after_quit_prep_worker_survivors"]
                ]
                errs.append(f"{cname}: cold-preparation worker(s) survived Quit: {desc}")
            if data.get("after_quit_prep_records_have_live_pid"):
                errs.append(
                    f"{cname}: preparation.json still points to a live PID after Quit "
                    f"(dr={data.get('after_quit_dr_record')}, browser={data.get('after_quit_browser_records')})"
                )
            graceful_exit_passed = len(errs) == 0
            overlap_ev = data.get("overlap_cancellation_evidence") or {}
            verdict = overlap_ev.get("verdict")
            if verdict == "failed":
                failed_ids = [
                    f"{i.get('id')}({i.get('outcome')})"
                    for i in (overlap_ev.get("items") or [])
                    if i.get("failed")
                ]
                errs.append(
                    f"{cname}: active cold-preparation cancellation failed on {failed_ids}"
                )
            elif verdict != "confirmed":
                finished_ids = [
                    f"{i.get('id')}({i.get('outcome')})"
                    for i in (overlap_ev.get("items") or [])
                    if i.get("finished_before_cancel")
                ]
                uncorroborated_ids = [
                    f"{i.get('id')}({i.get('outcome')})"
                    for i in (overlap_ev.get("items") or [])
                    if i.get("outcome") == "uncorroborated_boot_step"
                ]
                errs.append(
                    f"{cname}: inconclusive (missed overlap) — verdict={verdict!r} "
                    f"observed_items={overlap_ev.get('observed_item_count', 0)} "
                    f"finished_before_cancel={finished_ids} "
                    f"uncorroborated={uncorroborated_ids} "
                    f"(graceful_exit_passed={graceful_exit_passed})"
                )
    return errs


# ---------------------------------------------------------------------------
# Full suite runner
# ---------------------------------------------------------------------------


def run_suite(
    *,
    label: str,
    bundle_dir: Path,
    work_dir: Path,
    out_dir: Path,
    expected_desktop_sha: str,
    expected_agent_sha: str,
) -> dict[str, Any]:
    bundle_info = validate_candidate_bundle(
        bundle_dir,
        expected_desktop_sha=expected_desktop_sha,
        expected_agent_sha=expected_agent_sha,
    )

    # Stage verified runtime_archive as `<downloads_dir>/<pack.asset>` and set
    # `CLIO_INSTALL_DOWNLOADS` BEFORE running silent NSIS.
    downloads_dir = (work_dir / f"downloads-{label}").resolve()
    staged_info = stage_downloads_before_install(bundle_info, downloads_dir)

    install_dir = (work_dir / f"installed-{label}").resolve()
    if install_dir.exists():
        shutil.rmtree(install_dir, ignore_errors=True)

    nsis_env = os.environ.copy()
    nsis_env["CLIO_INSTALL_DOWNLOADS"] = staged_info["staged_download_dir"]

    install_started = time.perf_counter()
    inst = subprocess.run(
        [str(bundle_info["installer_path"]), "/S", f"/D={install_dir}"],
        env=nsis_env,
        check=False,
        timeout=300,
    )
    install_seconds = round(time.perf_counter() - install_started, 3)
    desktop_exe = install_dir / "clio-desktop.exe"
    if inst.returncode != 0 or not desktop_exe.is_file():
        raise RuntimeError(
            f"[{label}] NSIS install failed: rc={inst.returncode}, exe_exists={desktop_exe.is_file()}"
        )

    pack_info = validate_installed_pack(install_dir, bundle_info)

    label_out = out_dir / label
    label_out.mkdir(parents=True, exist_ok=True)
    bundled_runtime_root = install_dir / "data" / "bundled-runtime" / "gact-runtime"
    bundled_python = bundled_runtime_root / "python" / "python.exe"
    external_runtime_root = (work_dir / f"external-gact-runtime-{label}").resolve()
    external_python = external_runtime_root / "python" / "python.exe"

    results: dict[str, Any] = {
        "label": label,
        "bundle_identity": {
            "schema_version": bundle_info["schema_version"],
            "manifest_path": bundle_info["manifest_path"],
            "installer_name": bundle_info["installer_path"].name,
            "installer_sha256": bundle_info["installer_sha256"],
            "installer_bytes": bundle_info["installer_bytes"],
            "archive_name": bundle_info["archive_path"].name,
            "archive_sha256": bundle_info["archive_sha256"],
            "archive_bytes": bundle_info["archive_bytes"],
            "pack_manifest_sha256": bundle_info["pack_manifest_sha256"],
            "manifest_desktop_sha": bundle_info["manifest_desktop_sha"],
            "manifest_agent_sha": bundle_info["manifest_agent_sha"],
            "installed_pack_path": pack_info["installed_pack_path"],
            "installed_pack_sha256": pack_info["installed_pack_sha256"],
            "installed_pack": pack_info["pack"],
            "staged_download_dir": staged_info["staged_download_dir"],
            "staged_archive_path": staged_info["staged_archive_path"],
        },
        "install_seconds": install_seconds,
        "desktop_sha256": _file_sha256(desktop_exe),
        "hard_quit_budget_seconds": HARD_QUIT_BUDGET_SECONDS,
        "cases": {},
    }

    cdp_port = _free_port()
    pol_existed, pol_prev = _set_webview2_cdp_policy(
        f"--remote-debugging-port={cdp_port} --remote-allow-origins=*"
    )
    try:
        # ------------------------------------------------------------------
        # Case 1 & 2: other_lease_quit (external peer & bundled-runtime peer)
        # ------------------------------------------------------------------
        for case_name, peer_kind in [
            ("other_lease_quit_external_peer", "external"),
            ("other_lease_quit_bundled_peer", "bundled"),
        ]:
            case_dir = work_dir / f"{label}-{case_name}"
            c_agent = case_dir / "agent"
            c_desktop = case_dir / "desktop-state"
            c_state = case_dir / "core-supervision"
            c_cte = case_dir / "cte"
            c_port = _free_core_port_block()

            indep_proc: subprocess.Popen[bytes] | None = None
            indep_lease: Path | None = None
            peer_stderr = case_dir / "peer-stderr.log"
            peer_log = case_dir / "peer.log"
            final_survivors: list[dict[str, Any]] = []
            popen_peer: subprocess.Popen[bytes] | None = None
            try:
                launch = _launch_desktop_with_startup_probe(
                    desktop_exe=desktop_exe,
                    downloads_dir=downloads_dir,
                    case_dir=case_dir,
                    agent_home=c_agent,
                    desktop_home=c_desktop,
                    state_dir=c_state,
                    cte_dir=c_cte,
                    core_port=c_port,
                    cdp_port=cdp_port,
                    extra_env={"CTP_LOG_LEVEL": "info"},
                    timeout=900.0,
                )
                popen_peer = launch["popen"]
                dproc = launch["desktop_proc"]
                ws_url = launch["ws_url"]
                page_url = launch["page_url"]

                # Verify local CLIO_INSTALL_DOWNLOADS unpack receipt once bundled runtime exists.
                receipt = install_dir / "data" / "bundled-runtime" / "pack.sha256"
                if not receipt.is_file() or receipt.read_text(encoding="utf-8").strip().lower() != bundle_info["archive_sha256"]:
                    raise RuntimeError(f"Unpacked bundled-runtime pack.sha256 mismatch at {receipt}")

                if peer_kind == "external":
                    if not external_python.is_file():
                        if external_runtime_root.exists():
                            shutil.rmtree(external_runtime_root, ignore_errors=True)
                        shutil.copytree(
                            bundled_runtime_root,
                            external_runtime_root,
                            ignore=shutil.ignore_patterns("*.extracting-*", "documents", "browser"),
                        )
                    peer_python = external_python
                else:
                    peer_python = bundled_python

                time.sleep(1.5)
                indep_proc, indep_lease, reg_peer_pid, peer_stderr = _spawn_real_peer_client(
                    peer_python, case_dir, c_state, c_cte, c_port
                )
                peer_pids = {indep_proc.pid, reg_peer_pid}
                before = _snapshot_related_processes(
                    dproc, install_dir, case_dir, c_state, launch["since"], independent_pids=peer_pids
                )
                daemon_before = [p for p in before if p["role"] == "daemon"]
                log_pump_before = [p for p in before if p["role"] == "log_pump"]
                log_pump_pids_before = {p["pid"] for p in log_pump_before}

                rt_log_path = c_state / "clio-runtime.log"
                rt_bytes_before_quit = rt_log_path.stat().st_size if rt_log_path.is_file() else 0

                quit_trigger, exit_code, quit_seconds = _trigger_quit_clio_via_cdp(
                    ws_url, page_url, popen_peer, tracked_procs=before
                )
                time.sleep(1.0)

                alive_after_quit = _still_alive_from_snapshot(before)
                extra_after_quit = _snapshot_related_processes(
                    dproc, install_dir, case_dir, c_state, launch["since"], independent_pids=peer_pids
                )
                all_alive = list({p["pid"]: p for p in [*alive_after_quit, *extra_after_quit]}.values())

                indep_survived = any(p["pid"] == reg_peer_pid for p in all_alive)
                daemon_pids_after = [p["pid"] for p in all_alive if p["role"] == "daemon"]
                daemon_survived = bool(daemon_before) and any(
                    p["pid"] in {d["pid"] for d in daemon_before} for p in all_alive if p["role"] == "daemon"
                )
                log_pump_pids_after = [p["pid"] for p in all_alive if p["role"] == "log_pump"]
                log_pump_survived = bool(log_pump_before) and any(
                    p["pid"] in log_pump_pids_before for p in all_alive if p["role"] == "log_pump"
                )
                owned_survivors = [
                    p
                    for p in all_alive
                    if p["pid"] not in peer_pids
                    and p["role"] not in ("daemon", "log_pump", "independent_client")
                    and not (
                        p["role"] == "conhost"
                        and p.get("ppid") in [*peer_pids, *daemon_pids_after, *log_pump_pids_after]
                    )
                ]

                post_quit_activity: dict[str, Any] = {"ok": False}
                peer_final_exit_code: int | None = None
                peer_final_release: dict[str, Any] = {}
                rt_bytes_after_activity = rt_log_path.stat().st_size if rt_log_path.is_file() else 0
                rt_bytes_after_final = rt_bytes_after_activity

                if indep_survived and daemon_survived and indep_proc.poll() is None:
                    (case_dir / "peer-cmd.txt").write_text("ACTIVITY", encoding="utf-8")
                    post_quit_activity = _wait_json_file(
                        case_dir / "peer-activity.json", indep_proc, peer_stderr, timeout=20.0
                    )
                    time.sleep(0.3)
                    rt_bytes_after_activity = rt_log_path.stat().st_size if rt_log_path.is_file() else 0

                    (case_dir / "peer-cmd.txt").write_text("SHUTDOWN", encoding="utf-8")
                    peer_final_release = _wait_json_file(
                        case_dir / "peer-shutdown.json", indep_proc, peer_stderr, timeout=20.0
                    )
                    try:
                        peer_final_exit_code = indep_proc.wait(timeout=10.0)
                    except subprocess.TimeoutExpired:
                        peer_final_exit_code = None

                    eof_deadline = time.monotonic() + 5.0
                    while time.monotonic() < eof_deadline:
                        still_snap = _still_alive_from_snapshot(all_alive)
                        still_scan = _snapshot_related_processes(
                            dproc, install_dir, case_dir, c_state, launch["since"], independent_pids=peer_pids
                        )
                        final_survivors = list({p["pid"]: p for p in [*still_snap, *still_scan]}.values())
                        if not final_survivors:
                            break
                        time.sleep(0.15)
                    rt_bytes_after_final = rt_log_path.stat().st_size if rt_log_path.is_file() else 0
                else:
                    final_survivors = all_alive

                peer_log_text = (
                    peer_log.read_text(encoding="utf-8", errors="replace") if peer_log.is_file() else ""
                )
                boot_text, stderr_text = _copy_case_artifacts(
                    launch["boot_log"],
                    launch["boot_log_offset"],
                    launch["stderr_log"],
                    c_state,
                    label_out / case_name,
                    extra_files=[peer_log, peer_stderr],
                )
                parsed = _parse_logs(boot_text, stderr_text)
                results["cases"][case_name] = {
                    "peer_kind": peer_kind,
                    "startup": launch["startup"],
                    "quit_trigger": quit_trigger,
                    "desktop_exit_code": exit_code,
                    "quit_seconds": quit_seconds,
                    "under_3s_hard_gate": (exit_code == 0 and quit_seconds < HARD_QUIT_BUDGET_SECONDS),
                    "independent_client_pid": reg_peer_pid,
                    "independent_client_pids": sorted(peer_pids),
                    "independent_client_exe": str(peer_python),
                    "independent_client_survived": indep_survived,
                    "daemon_before_pids": [p["pid"] for p in daemon_before],
                    "daemon_after_pids": daemon_pids_after,
                    "daemon_survived": daemon_survived,
                    "log_pump_before_pids": [p["pid"] for p in log_pump_before],
                    "log_pump_after_pids": log_pump_pids_after,
                    "log_pump_survived": log_pump_survived,
                    "post_quit_peer_activity": post_quit_activity,
                    "post_quit_peer_activity_ok": bool(post_quit_activity.get("ok")),
                    "post_quit_peer_log_present": "post-quit CTE roundtrip 3/3 verified" in peer_log_text,
                    "peer_final_release": peer_final_release,
                    "peer_final_exit_code": peer_final_exit_code,
                    "runtime_log_bytes_before_quit": rt_bytes_before_quit,
                    "runtime_log_bytes_after_activity": rt_bytes_after_activity,
                    "runtime_log_bytes_after_final_shutdown": rt_bytes_after_final,
                    "runtime_log_grew_after_desktop_quit": rt_bytes_after_final > rt_bytes_before_quit,
                    "daemon_pidfile_removed_after_final_shutdown": not (c_state / "clio-runtime.pid").exists(),
                    "before_quit_roles": sorted({p["role"] for p in before}),
                    "after_quit_owned_app_survivors": owned_survivors,
                    "after_final_shutdown_survivors": final_survivors,
                    "after_final_shutdown_remaining_leases": _remaining_leases(c_state),
                    "logs": parsed,
                }
            finally:
                if indep_lease is not None:
                    indep_lease.unlink(missing_ok=True)
                if indep_proc is not None and indep_proc.poll() is None:
                    indep_proc.kill()
                _cleanup_processes(final_survivors)
                if popen_peer is not None and popen_peer.poll() is None:
                    popen_peer.kill()

        # ------------------------------------------------------------------
        # Case 3: last_client_quit — cold native first-input from launch +
        # draft handoff without retyping + send once / one reply + separate
        # benign workspace read if needed for MCP liveness + strict <3s Quit
        # ------------------------------------------------------------------
        case2_dir = work_dir / f"{label}-last-client"
        c2_agent = case2_dir / "agent"
        c2_desktop = case2_dir / "desktop-state"
        c2_state = case2_dir / "core-supervision"
        c2_cte = case2_dir / "cte"
        c2_port = _free_core_port_block()

        prompt_nonce = f"native-{secrets.token_hex(4)}"
        typed_prompt = f"Cold native draft {prompt_nonce}"
        expected_reply_token = f"Controlled native reply confirmed: {prompt_nonce}."
        created_session_id: str | None = None
        all_survivors2: list[dict[str, Any]] = []
        popen2: subprocess.Popen[bytes] | None = None
        model2 = ControlledModelServer(expected_token=prompt_nonce)
        try:
            launch2 = _launch_desktop_with_startup_probe(
                desktop_exe=desktop_exe,
                downloads_dir=downloads_dir,
                case_dir=case2_dir,
                agent_home=c2_agent,
                desktop_home=c2_desktop,
                state_dir=c2_state,
                cte_dir=c2_cte,
                core_port=c2_port,
                cdp_port=cdp_port,
                cold_draft_prompt=typed_prompt,
                timeout=300.0,
            )
            popen2 = launch2["popen"]
            dproc2 = launch2["desktop_proc"]
            _configure_controlled_provider(launch2["backend_url"], launch2["backend_token"], model2)
            provider_configured_s = round(time.perf_counter() - launch2["t0"], 3)
            cold_first_input = _verify_handoff_send_once_and_reply(
                ws_url=launch2["ws_url"],
                backend_url=launch2["backend_url"],
                backend_token=launch2["backend_token"],
                desktop_pid=popen2.pid,
                t0=launch2["t0"],
                startup=launch2["startup"],
                provider_configured_s=provider_configured_s,
                prompt_text=typed_prompt,
                prompt_nonce=prompt_nonce,
                expected_reply_token=expected_reply_token,
                model=model2,
                timeout=180.0,
            )
            created_session_id = cold_first_input.get("navigated_session_id")
            time.sleep(1.5)

            before2_initial = _snapshot_related_processes(
                dproc2, install_dir, case2_dir, c2_state, launch2["since"]
            )
            mcp_live_after_typed = any(p["role"] == "mcp" for p in before2_initial)
            mcp_probe_receipt: dict[str, Any] | None = None
            if not mcp_live_after_typed:
                mcp_probe_receipt = _run_benign_workspace_read_for_mcp(
                    launch2["backend_url"], launch2["backend_token"], model2, timeout=120.0
                )
                time.sleep(1.0)
                before2 = _snapshot_related_processes(
                    dproc2, install_dir, case2_dir, c2_state, launch2["since"]
                )
            else:
                before2 = before2_initial

            quit_trigger2, exit_code2, quit_seconds2 = _trigger_quit_clio_via_cdp(
                launch2["ws_url"], launch2["page_url"], popen2, tracked_procs=before2
            )
            time.sleep(1.25)

            alive2 = _still_alive_from_snapshot(before2)
            extra_scan2 = _snapshot_related_processes(
                dproc2, install_dir, case2_dir, c2_state, launch2["since"]
            )
            all_survivors2 = list({p["pid"]: p for p in [*alive2, *extra_scan2]}.values())
            owned_survivors2 = [p for p in all_survivors2 if p["role"] != "daemon"]
            core_survivors2 = [p for p in all_survivors2 if p["role"] == "daemon"]

            boot_text2, stderr_text2 = _copy_case_artifacts(
                launch2["boot_log"],
                launch2["boot_log_offset"],
                launch2["stderr_log"],
                c2_state,
                label_out / "last_client_quit",
            )
            parsed2 = _parse_logs(boot_text2, stderr_text2)
            results["cases"]["last_client_quit"] = {
                "startup": launch2["startup"],
                "cold_first_input": cold_first_input,
                "mcp_live_after_typed_first_send": mcp_live_after_typed,
                "mcp_probe_triggered": mcp_probe_receipt is not None,
                "mcp_probe_receipt": mcp_probe_receipt,
                "quit_trigger": quit_trigger2,
                "desktop_exit_code": exit_code2,
                "quit_seconds": quit_seconds2,
                "under_3s_hard_gate": (exit_code2 == 0 and quit_seconds2 < HARD_QUIT_BUDGET_SECONDS),
                "chat_session_id": created_session_id,
                "mcp_live_before_quit": any(p["role"] == "mcp" for p in before2),
                "daemon_live_before_quit": any(p["role"] == "daemon" for p in before2),
                "log_pump_live_before_quit": any(p["role"] == "log_pump" for p in before2),
                "before_quit_roles": sorted({p["role"] for p in before2}),
                "after_quit_owned_app_survivors": owned_survivors2,
                "after_quit_core_survivors": core_survivors2,
                "after_quit_remaining_leases": _remaining_leases(c2_state),
                "logs": parsed2,
            }
        finally:
            model2.close()
            _cleanup_processes(all_survivors2)
            if popen2 is not None and popen2.poll() is None:
                popen2.kill()

        # ------------------------------------------------------------------
        # Case 4: reopen_recovery (exact same home after last_client_quit)
        # ------------------------------------------------------------------
        case3_dir = work_dir / f"{label}-reopen"
        all_survivors3: list[dict[str, Any]] = []
        popen3: subprocess.Popen[bytes] | None = None
        try:
            launch3 = _launch_desktop_with_startup_probe(
                desktop_exe=desktop_exe,
                downloads_dir=downloads_dir,
                case_dir=case3_dir,
                agent_home=c2_agent,
                desktop_home=c2_desktop,
                state_dir=c2_state,
                cte_dir=c2_cte,
                core_port=c2_port,
                cdp_port=cdp_port,
                timeout=300.0,
            )
            popen3 = launch3["popen"]
            dproc3 = launch3["desktop_proc"]
            sessions_resp = _call_json(f"{launch3['backend_url']}/v1/sessions", launch3["backend_token"])
            session_items = (
                sessions_resp.get("sessions", [])
                if isinstance(sessions_resp, dict)
                else sessions_resp
            )
            session_ids = [
                str(item.get("id") or item.get("session_id") or "")
                for item in session_items
                if isinstance(item, dict)
            ]
            session_recovered = bool(created_session_id and created_session_id in session_ids)
            reply_persisted = False
            if session_recovered and created_session_id:
                msgs_resp = _call_json(
                    f"{launch3['backend_url']}/v1/sessions/{created_session_id}/messages",
                    launch3["backend_token"],
                )
                reply_persisted = expected_reply_token in json.dumps(msgs_resp)
            reopen_sessions_snapshot = _snapshot_backend_sessions_and_messages(
                launch3["backend_url"],
                launch3["backend_token"],
                extra_session_ids=[created_session_id] if created_session_id else [],
            )
            time.sleep(1.5)

            before3 = _snapshot_related_processes(
                dproc3, install_dir, case3_dir, c2_state, launch3["since"]
            )
            quit_trigger3, exit_code3, quit_seconds3 = _trigger_quit_clio_via_cdp(
                launch3["ws_url"], launch3["page_url"], popen3, tracked_procs=before3
            )
            time.sleep(1.25)

            alive3 = _still_alive_from_snapshot(before3)
            extra_scan3 = _snapshot_related_processes(
                dproc3, install_dir, case3_dir, c2_state, launch3["since"]
            )
            all_survivors3 = list({p["pid"]: p for p in [*alive3, *extra_scan3]}.values())
            owned_survivors3 = [p for p in all_survivors3 if p["role"] != "daemon"]
            core_survivors3 = [p for p in all_survivors3 if p["role"] == "daemon"]

            boot_text3, stderr_text3 = _copy_case_artifacts(
                launch3["boot_log"],
                launch3["boot_log_offset"],
                launch3["stderr_log"],
                c2_state,
                label_out / "reopen_recovery",
            )
            parsed3 = _parse_logs(boot_text3, stderr_text3)
            results["cases"]["reopen_recovery"] = {
                "startup": launch3["startup"],
                "quit_trigger": quit_trigger3,
                "desktop_exit_code": exit_code3,
                "quit_seconds": quit_seconds3,
                "under_3s_hard_gate": (exit_code3 == 0 and quit_seconds3 < HARD_QUIT_BUDGET_SECONDS),
                "expected_session_id": created_session_id,
                "recovered_session_ids": session_ids,
                "reopen_sessions_snapshot": reopen_sessions_snapshot,
                "session_recovered": session_recovered,
                "reply_persisted_on_reopen": reply_persisted,
                "before_quit_roles": sorted({p["role"] for p in before3}),
                "after_quit_owned_app_survivors": owned_survivors3,
                "after_quit_core_survivors": core_survivors3,
                "after_quit_remaining_leases": _remaining_leases(c2_state),
                "logs": parsed3,
            }
        finally:
            _cleanup_processes(all_survivors3)
            if popen3 is not None and popen3.poll() is None:
                popen3.kill()

        # ------------------------------------------------------------------
        # Case 5: cold_preparation_active_quit — distinct clean-home Quit
        # observed while real cold preparation (managed packages / browser /
        # bundled archives) is genuinely active after first_chat_gate opens.
        # No artificial delays; fails if overlap is missed.
        # ------------------------------------------------------------------
        case5_dir = work_dir / f"{label}-cold-prep-quit"
        c5_agent = case5_dir / "agent"
        c5_desktop = case5_dir / "desktop-state"
        c5_state = case5_dir / "core-supervision"
        c5_cte = case5_dir / "cte"
        c5_port = _free_core_port_block()

        all_survivors5: list[dict[str, Any]] = []
        popen5: subprocess.Popen[bytes] | None = None
        try:
            launch5 = _launch_desktop_with_startup_probe(
                desktop_exe=desktop_exe,
                downloads_dir=downloads_dir,
                case_dir=case5_dir,
                agent_home=c5_agent,
                desktop_home=c5_desktop,
                state_dir=c5_state,
                cte_dir=c5_cte,
                core_port=c5_port,
                cdp_port=cdp_port,
                timeout=300.0,
            )
            popen5 = launch5["popen"]
            dproc5 = launch5["desktop_proc"]

            # Poll natural observable cold-prep signals until first_chat_gate opens
            # (DEFAULT_IDLE_DELAY_S = 12s after readiness) and real cold preparation is active.
            prep_before: dict[str, Any] = _probe_cold_preparation_state(
                backend_url=launch5["backend_url"],
                backend_token=launch5["backend_token"],
                agent_home=c5_agent,
                desktop_proc=dproc5,
                install_dir=install_dir,
                case_dir=case5_dir,
                state_dir=c5_state,
                since=launch5["since"],
            )
            overlap_observed_at_s: float | None = None
            first_boot_running_at: float | None = None
            prep_wait_deadline = time.monotonic() + 60.0
            while time.monotonic() < prep_wait_deadline:
                prep_before = _probe_cold_preparation_state(
                    backend_url=launch5["backend_url"],
                    backend_token=launch5["backend_token"],
                    agent_home=c5_agent,
                    desktop_proc=dproc5,
                    install_dir=install_dir,
                    case_dir=case5_dir,
                    state_dir=c5_state,
                    since=launch5["since"],
                )
                if prep_before["has_concrete_active_work"]:
                    overlap_observed_at_s = round(time.perf_counter() - launch5["t0"], 3)
                    break
                if prep_before["overlap_active"]:
                    if first_boot_running_at is None:
                        first_boot_running_at = time.monotonic()
                    elif time.monotonic() - first_boot_running_at >= 2.5:
                        overlap_observed_at_s = round(time.perf_counter() - launch5["t0"], 3)
                        break
                # Stop early if both browser_runtime and managed_packages already finished before overlap.
                finished_names = {
                    s.get("name") for s in prep_before.get("health_boot_steps") or [] if isinstance(s, dict)
                }
                if {"browser_runtime", "managed_packages"}.issubset(finished_names):
                    break
                time.sleep(0.25)

            survivor_watch_pids5 = set(prep_before.get("survivor_watch_pids") or [])
            worker_pids_before5 = {p["pid"] for p in prep_before.get("active_worker_procs") or []}
            before5 = prep_before.get("all_related_procs") or _snapshot_related_processes(
                dproc5,
                install_dir,
                case5_dir,
                c5_state,
                launch5["since"],
                extra_watch_pids=survivor_watch_pids5,
            )

            # Immediately trigger real native Quit while cold preparation is active.
            quit_trigger5, exit_code5, quit_seconds5 = _trigger_quit_clio_via_cdp(
                launch5["ws_url"], launch5["page_url"], popen5, tracked_procs=before5
            )
            time.sleep(1.25)

            alive5 = _still_alive_from_snapshot(before5)
            extra_scan5 = _snapshot_related_processes(
                dproc5,
                install_dir,
                case5_dir,
                c5_state,
                launch5["since"],
                extra_watch_pids=survivor_watch_pids5,
            )
            all_survivors5 = list({p["pid"]: p for p in [*alive5, *extra_scan5]}.values())
            owned_survivors5 = [p for p in all_survivors5 if p["role"] != "daemon"]
            core_survivors5 = [p for p in all_survivors5 if p["role"] == "daemon"]
            prep_worker_survivors5 = [
                p
                for p in all_survivors5
                if p["role"] in ("document_worker", "browser_prep")
                or p["pid"] in survivor_watch_pids5
                or p["pid"] in worker_pids_before5
            ]

            dr_after5 = _read_prep_record(c5_agent / "cache" / "dr" / "preparation.json")
            browser_after5: list[dict[str, Any]] = []
            broot5 = c5_agent / "cache" / "browser"
            if broot5.is_dir():
                for rec_path in sorted(broot5.glob("**/preparation.json")):
                    rec = _read_prep_record(rec_path)
                    if rec is not None:
                        browser_after5.append(rec)
            prep_records_live_after5 = bool(
                (dr_after5 and dr_after5.get("pid_alive"))
                or any(r.get("pid_alive") for r in browser_after5)
            )

            prep_log5 = c5_agent / "state" / "managed-packages-prepare.log"
            boot_text5, stderr_text5 = _copy_case_artifacts(
                launch5["boot_log"],
                launch5["boot_log_offset"],
                launch5["stderr_log"],
                c5_state,
                label_out / "cold_preparation_active_quit",
                extra_files=[prep_log5],
            )
            parsed5 = _parse_logs(boot_text5, stderr_text5)
            overlap_evidence5 = _evaluate_cold_prep_overlap(
                prep_before=prep_before,
                after_dr_record=dr_after5,
                after_browser_records=browser_after5,
                all_survivors=all_survivors5,
                parsed_logs=parsed5,
                install_dir=install_dir,
            )
            graceful_exit_evidence5 = {
                "desktop_exit_code": exit_code5,
                "quit_seconds": quit_seconds5,
                "under_3s_hard_gate": (exit_code5 == 0 and quit_seconds5 < HARD_QUIT_BUDGET_SECONDS),
                "supervisor_clean_graceful": bool(parsed5.get("supervisor_clean_graceful")),
                "any_forced_cleanup": bool(parsed5.get("any_forced_cleanup")),
                "has_core_clean_stop": bool(parsed5.get("has_core_clean_stop")),
                "owned_app_survivor_count": len(owned_survivors5),
                "core_survivor_count": len(core_survivors5),
                "prep_worker_survivor_count": len(prep_worker_survivors5),
                "prep_records_have_live_pid": prep_records_live_after5,
                "remaining_lease_count": len(_remaining_leases(c5_state)),
                "passed": (
                    exit_code5 == 0
                    and quit_seconds5 < HARD_QUIT_BUDGET_SECONDS
                    and bool(parsed5.get("has_desktop_shutdown_http"))
                    and bool(parsed5.get("has_managed_shutdown_requested"))
                    and bool(parsed5.get("has_managed_shutdown_complete"))
                    and bool(parsed5.get("has_release_after_drain"))
                    and bool(parsed5.get("has_core_clean_stop"))
                    and bool(parsed5.get("supervisor_clean_graceful"))
                    and not bool(parsed5.get("any_forced_cleanup"))
                    and not parsed5.get("post_shutdown_http_requests")
                    and not parsed5.get("post_shutdown_sse_events")
                    and not owned_survivors5
                    and not core_survivors5
                    and not prep_worker_survivors5
                    and not prep_records_live_after5
                    and not _remaining_leases(c5_state)
                ),
            }

            results["cases"]["cold_preparation_active_quit"] = {
                "startup": launch5["startup"],
                "overlap_confirmed_before_quit": bool(prep_before["overlap_active"]),
                "overlap_observed_at_s": overlap_observed_at_s,
                "active_signals_before_quit": prep_before["active_signals"],
                "before_quit_boot_marks": prep_before["health_boot_marks"],
                "before_quit_boot_running": prep_before["health_boot_running"],
                "before_quit_prep_steps": prep_before["health_boot_steps"],
                "before_quit_dr_record": prep_before["dr_record"],
                "before_quit_active_dr_record": prep_before["active_dr_record"],
                "before_quit_browser_records": prep_before["browser_records"],
                "before_quit_active_browser_records": prep_before["active_browser_records"],
                "before_quit_bundled_archives_extracting": prep_before["bundled_archives_extracting"],
                "before_quit_worker_procs": prep_before["active_worker_procs"],
                "survivor_watch_pids": sorted(survivor_watch_pids5),
                "quit_trigger": quit_trigger5,
                "desktop_exit_code": exit_code5,
                "quit_seconds": quit_seconds5,
                "under_3s_hard_gate": (exit_code5 == 0 and quit_seconds5 < HARD_QUIT_BUDGET_SECONDS),
                "before_quit_roles": sorted({p["role"] for p in before5}),
                "after_quit_owned_app_survivors": owned_survivors5,
                "after_quit_core_survivors": core_survivors5,
                "after_quit_prep_worker_survivors": prep_worker_survivors5,
                "after_quit_dr_record": dr_after5,
                "after_quit_browser_records": browser_after5,
                "after_quit_prep_records_have_live_pid": prep_records_live_after5,
                "after_quit_remaining_leases": _remaining_leases(c5_state),
                "graceful_exit_evidence": graceful_exit_evidence5,
                "overlap_cancellation_evidence": overlap_evidence5,
                "logs": parsed5,
            }
        finally:
            _cleanup_processes(all_survivors5)
            if popen5 is not None and popen5.poll() is None:
                popen5.kill()
    finally:
        _restore_webview2_cdp_policy(pol_existed, pol_prev)

    failures: list[str] = []
    inconclusive: list[str] = []
    findings: list[str] = []
    for cname, cdata in results["cases"].items():
        case_errs = _evaluate_case(cname, cdata)
        failures.extend(case_errs)
        for err in case_errs:
            if "inconclusive (missed overlap)" in err:
                inconclusive.append(err)
        cfi = cdata.get("cold_first_input") or {}
        ut = cfi.get("usability_target") or {}
        if ut and not ut.get("met") and ut.get("finding"):
            findings.append(f"{cname}: {ut['finding']}")
    results["passed"] = len(failures) == 0
    results["failures"] = failures
    results["inconclusive"] = inconclusive
    results["findings"] = findings

    (label_out / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def _preconfigure_controlled_provider_home(
    agent_home: Path,
    model: ControlledModelServer | None,
    *,
    setup_mode: str = "persisted_selection",
) -> dict[str, Any]:
    """Pre-configure the clean agent home BEFORE launch according to setup_mode.

    Modes:
    - persisted_selection: config/config.yaml + state/server/session-defaults.json
    - configured_provider_only: config/config.yaml only (no session-defaults.json)
    - unconfigured: truly clean home (neither config.yaml nor session-defaults.json)
    """
    if setup_mode not in {"persisted_selection", "configured_provider_only", "unconfigured"}:
        raise ValueError(f"Unsupported setup_mode: {setup_mode}")

    agent_home.mkdir(parents=True, exist_ok=True)
    config_yaml_path = agent_home / "config" / "config.yaml"
    defaults_path = agent_home / "state" / "server" / "session-defaults.json"

    if setup_mode == "unconfigured":
        return {
            "setup_mode": setup_mode,
            "config_yaml_written": False,
            "session_defaults_written": False,
            "config_yaml_path": None,
            "session_defaults_path": None,
            "provider_id": None,
            "model_id": None,
            "api_base": None,
        }

    if model is None:
        raise ValueError(f"setup_mode={setup_mode} requires a ControlledModelServer")

    config_yaml_path.parent.mkdir(parents=True, exist_ok=True)
    config_yaml = (
        "lm:\n"
        f"  provider: {PROVIDER_ID}\n"
        f"  model: {model.model_id}\n"
        f"  api_base: {model.address}\n"
        "providers:\n"
        "  servers:\n"
        f"    - id: {PROVIDER_ID}\n"
        f"      preset_id: {PROVIDER_ID}\n"
        "      label: LM Studio\n"
        f"      address: {model.address}\n"
    )
    config_yaml_path.write_text(config_yaml, encoding="utf-8")

    session_defaults_written = False
    if setup_mode == "persisted_selection":
        defaults_path.parent.mkdir(parents=True, exist_ok=True)
        defaults_payload = {
            "provider_id": PROVIDER_ID,
            "model_id": model.model_id,
        }
        defaults_path.write_text(json.dumps(defaults_payload, indent=2), encoding="utf-8")
        session_defaults_written = True
    elif defaults_path.exists():
        defaults_path.unlink()

    return {
        "setup_mode": setup_mode,
        "config_yaml_written": True,
        "session_defaults_written": session_defaults_written,
        "config_yaml_path": str(config_yaml_path),
        "session_defaults_path": str(defaults_path) if session_defaults_written else None,
        "provider_id": PROVIDER_ID,
        "model_id": model.model_id,
        "api_base": model.address,
    }


def _snapshot_reopen_ui_session(
    ws_url: str,
    *,
    session_id: str | None,
    expected_prompt: str,
    expected_reply: str,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Check whether the reopened native UI displays the persisted session and messages."""
    cdp = CdpSession(ws_url)
    try:
        initial_probe = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or {}
        initial_pathname = str(initial_probe.get("pathname") or "")
        initial_body = str(initial_probe.get("bodyTextSample") or "")

        # Wait for handoff off DesktopStartingShell ("/") to a live "/workspaces/..." route
        # before clicking the persisted session in the sidebar so navigation is not swallowed
        # by the initial startup handoff redirect to "/workspaces/:id/new".
        deadline = time.monotonic() + timeout
        clicked_sidebar = False
        sidebar_click_attempts = 0
        last_click_at = 0.0
        final_probe = initial_probe
        while time.monotonic() < deadline:
            probe = cdp.eval_value(_UI_PROBE_JS, timeout=5.0) or {}
            final_probe = probe
            cur_path = str(probe.get("pathname") or "")
            body = str(probe.get("bodyTextSample") or "")
            if "/sessions/" in cur_path and expected_prompt in body and expected_reply in body:
                return {
                    "initial_pathname": initial_pathname,
                    "final_pathname": cur_path,
                    "clicked_sidebar_to_open": clicked_sidebar,
                    "sidebar_click_attempts": sidebar_click_attempts,
                    "prompt_rendered_in_ui": True,
                    "reply_rendered_in_ui": True,
                    "visible_errors": probe.get("visibleErrors") or [],
                }
            if (
                session_id
                and cur_path.startswith("/workspaces/")
                and "/sessions/" not in cur_path
                and (time.monotonic() - last_click_at) >= 1.5
            ):
                clicked = cdp.eval_value(
                    f"""(() => {{
                      const sid = {json.dumps(session_id)};
                      const links = Array.from(document.querySelectorAll('a[href], button'));
                      for (const el of links) {{
                        const href = el.getAttribute('href') || '';
                        if (href.includes(sid)) {{
                          el.click();
                          return {{ clicked: true, href }};
                        }}
                      }}
                      return {{ clicked: false }};
                    }})()""",
                    timeout=5.0,
                )
                if isinstance(clicked, dict) and clicked.get("clicked"):
                    clicked_sidebar = True
                    sidebar_click_attempts += 1
                    last_click_at = time.monotonic()
            time.sleep(0.3)

        body = str(final_probe.get("bodyTextSample") or "")
        return {
            "initial_pathname": initial_pathname,
            "final_pathname": str(final_probe.get("pathname") or ""),
            "clicked_sidebar_to_open": clicked_sidebar,
            "sidebar_click_attempts": sidebar_click_attempts,
            "prompt_rendered_in_ui": expected_prompt in body,
            "reply_rendered_in_ui": expected_reply in body,
            "visible_errors": final_probe.get("visibleErrors") or [],
            "body_sample": body[:500],
        }
    finally:
        cdp.close()


def _extract_composer_waiting_state(probe: dict[str, Any]) -> dict[str, Any]:
    """Summarize visible composer pending/waiting status and Cancel controls."""
    items = [
        item for item in (probe.get("composerStatusItems") or []) if isinstance(item, dict)
    ]
    cancel_buttons = [
        btn for btn in (probe.get("composerCancelButtons") or []) if isinstance(btn, dict)
    ]
    status_texts = [
        str(item.get("visibleText") or item.get("text") or "").strip()
        for item in items
        if str(item.get("visibleText") or item.get("text") or "").strip()
    ]
    status_hints = [
        str(item.get("hint") or "").strip()
        for item in items
        if str(item.get("hint") or "").strip()
    ]
    combined = " | ".join(status_texts + status_hints).lower()
    waiting_for_model = any(
        tok in combined
        for tok in ("sends once you choose a model", "choose a model", "select a model", "waiting for a model", "waiting")
    )
    sends_when_connected = ("sends when connected" in combined) or ("connecting" in combined)
    visible_cancel_buttons = [b for b in cancel_buttons if b.get("visible") and not b.get("disabled")]
    dedicated_cancel = next(
        (
            b
            for b in visible_cancel_buttons
            if "cancel pending message" in str(b.get("ariaLabel") or "").lower()
        ),
        None,
    )
    return {
        "status_texts": status_texts,
        "status_hints": status_hints,
        "waiting_for_model": waiting_for_model,
        "sends_when_connected": sends_when_connected,
        "any_pending_status": waiting_for_model or sends_when_connected or bool(visible_cancel_buttons),
        "visible_cancel_buttons": visible_cancel_buttons,
        "dedicated_cancel_button": dedicated_cancel,
    }


def _run_single_immediate_click_case(
    *,
    case_name: str,
    setup_mode: str,
    desktop_exe: Path,
    install_dir: Path,
    downloads_dir: Path,
    case_dir: Path,
    out_dir: Path,
    cdp_port: int,
    launch_timeout: float,
    webview_dir: Path | None = None,
    require_quit_under_3s: bool = True,
) -> dict[str, Any]:
    """Clean first launch with single click at first enabled state under explicit setup_mode.

    setup_mode:
      - persisted_selection: config.yaml + session-defaults.json -> must send once + reopen continuity
      - configured_provider_only: config.yaml only (no session-defaults.json) -> must send once + reopen continuity
      - unconfigured: clean home (no config.yaml, no session-defaults.json) -> must wait visibly & cancel cleanly
    """
    c_agent = case_dir / "agent"
    c_desktop = case_dir / "desktop-state"
    c_state = case_dir / "core-supervision"
    c_cte = case_dir / "cte"
    c_port = _free_core_port_block()

    prompt_nonce = f"imm-{secrets.token_hex(4)}"
    typed_prompt = f"Immediate native send {prompt_nonce}"
    expected_reply_token = f"Controlled native reply confirmed: {prompt_nonce}."
    model: ControlledModelServer | None = (
        None if setup_mode == "unconfigured" else ControlledModelServer(expected_token=prompt_nonce)
    )
    preconfig = _preconfigure_controlled_provider_home(c_agent, model, setup_mode=setup_mode)

    launch1: dict[str, Any] | None = None
    popen1: subprocess.Popen[bytes] | None = None
    all_survivors1: list[dict[str, Any]] = []
    created_session_id: str | None = None
    launch1_record: dict[str, Any] = {}
    reopen_record: dict[str, Any] = {}
    unconfigured_cancel_evidence: dict[str, Any] | None = None

    try:
        launch1 = _launch_desktop_with_startup_probe(
            desktop_exe=desktop_exe,
            downloads_dir=downloads_dir,
            case_dir=case_dir,
            agent_home=c_agent,
            desktop_home=c_desktop,
            state_dir=c_state,
            cte_dir=c_cte,
            core_port=c_port,
            cdp_port=cdp_port,
            webview_dir=webview_dir,
            cold_draft_prompt=typed_prompt,
            click_first_enabled=True,
            timeout=launch_timeout,
        )
        popen1 = launch1["popen"]
        dproc1 = launch1["desktop_proc"]
        t0 = launch1["t0"]
        backend_url = launch1["backend_url"]
        backend_token = launch1["backend_token"]
        startup1 = launch1["startup"]
        cold_input = startup1.get("cold_input") or {}
        imm_click = startup1.get("immediate_click") or {}

        # Passive observation ONLY after the single immediate click — zero additional clicks,
        # zero retyping, zero retries, zero post-launch provider mutations.
        cdp = CdpSession(launch1["ws_url"])
        timeline: list[dict[str, Any]] = []
        last_sig: tuple[Any, ...] | None = None
        first_live_route_s: float | None = None
        first_held_indicator_s: float | None = None
        first_model_discovery_s: float | None = None
        first_model_call_s: float | None = None
        first_session_route_s: float | None = None
        first_reply_visible_s: float | None = None
        navigated_session_id: str | None = None
        agent_ready_s: float | None = None
        live_draft_seen_after_handoff: str | None = None
        final_probe: dict[str, Any] = {}

        try:
            obs_deadline = time.monotonic() + (30.0 if setup_mode == "unconfigured" else 75.0)
            quiet_tail_until: float | None = None
            waiting_state_seen_s: float | None = None
            waiting_state_snapshot: dict[str, Any] | None = None
            while time.monotonic() < obs_deadline:
                now_s = round(time.perf_counter() - t0, 3)
                probe = cdp.eval_value(_UI_PROBE_JS, timeout=4.0) or {}
                final_probe = probe
                pathname = str(probe.get("pathname") or "")
                body = str(probe.get("bodyTextSample") or "")
                comp_text = (
                    str(probe.get("composerText") or "")
                    .replace("\u200b", "")
                    .replace("\ufeff", "")
                    .strip()
                )
                waiting_state = _extract_composer_waiting_state(probe)
                held_seen = (
                    ("Sends when connected" in body)
                    or ("Sending" in body)
                    or waiting_state["any_pending_status"]
                )
                if held_seen and first_held_indicator_s is None:
                    first_held_indicator_s = now_s
                if "/workspaces/" in pathname and first_live_route_s is None:
                    first_live_route_s = now_s
                    live_draft_seen_after_handoff = comp_text
                if (
                    "/workspaces/" in pathname
                    and waiting_state["waiting_for_model"]
                    and waiting_state_seen_s is None
                ):
                    waiting_state_seen_s = now_s
                    waiting_state_snapshot = waiting_state
                    if setup_mode == "unconfigured" and quiet_tail_until is None:
                        quiet_tail_until = time.monotonic() + 3.0
                m_sess = re.search(r"/sessions/([^/?#]+)", pathname)
                if m_sess and first_session_route_s is None:
                    first_session_route_s = now_s
                    navigated_session_id = m_sess.group(1)
                if expected_reply_token in body and first_reply_visible_s is None:
                    first_reply_visible_s = now_s
                    quiet_tail_until = time.monotonic() + 6.0

                if model is not None:
                    with model.lock:
                        disc_n = len(model.discovery_journal)
                        call_n = len(model.journal)
                else:
                    disc_n = 0
                    call_n = 0
                if disc_n > 0 and first_model_discovery_s is None:
                    first_model_discovery_s = now_s
                if call_n > 0 and first_model_call_s is None:
                    first_model_call_s = now_s

                health_snap: dict[str, Any] | None = None
                if agent_ready_s is None:
                    try:
                        health_snap = _call_json(f"{backend_url}/v1/health", backend_token, timeout=1.5)
                        integrations = {
                            str(row.get("name")): row
                            for row in (health_snap.get("integrations") or [])
                            if isinstance(row, dict)
                        }
                        agent_row = integrations.get("agent") or {}
                        if health_snap.get("agent_ready") is True or agent_row.get("status") == "ready":
                            agent_ready_s = now_s
                    except Exception:
                        health_snap = None

                sig = (
                    pathname,
                    held_seen,
                    tuple(waiting_state["status_texts"]),
                    len(waiting_state["visible_cancel_buttons"]),
                    bool(probe.get("sendDisabled")),
                    _extract_ui_model_selection(probe),
                    disc_n,
                    call_n,
                    first_reply_visible_s is not None,
                    agent_ready_s is not None,
                    len(probe.get("visibleErrors") or []),
                )
                if sig != last_sig:
                    last_sig = sig
                    timeline.append(
                        {
                            "t_s": now_s,
                            "pathname": pathname,
                            "held_indicator": held_seen,
                            "waiting_state": waiting_state,
                            "composer_text_len": len(comp_text),
                            "send_disabled": probe.get("sendDisabled"),
                            "ui_model_selection": _extract_ui_model_selection(probe),
                            "model_discovery_calls": disc_n,
                            "model_chat_calls": call_n,
                            "reply_visible": first_reply_visible_s is not None,
                            "agent_ready": agent_ready_s is not None,
                            "visible_errors": (probe.get("visibleErrors") or [])[:5],
                        }
                    )

                if quiet_tail_until is not None and time.monotonic() >= quiet_tail_until:
                    break
                time.sleep(0.15)

            # For genuinely unconfigured homes, verify cancelling the visible pending send via the
            # dedicated Cancel button clears both status and button while keeping the draft intact.
            if setup_mode == "unconfigured":
                before_cancel_probe = cdp.eval_value(_UI_PROBE_JS, timeout=4.0) or {}
                before_cancel_waiting = _extract_composer_waiting_state(before_cancel_probe)
                cancel_method = "none"
                cancel_clicked = False
                target_cancel = before_cancel_waiting.get("dedicated_cancel_button")
                if target_cancel is None:
                    cancel_btns = before_cancel_waiting.get("visible_cancel_buttons") or []
                    target_cancel = cancel_btns[0] if cancel_btns else None
                if isinstance(target_cancel, dict) and isinstance(target_cancel.get("rect"), dict):
                    rect = target_cancel["rect"]
                    cdp.click_at(float(rect["x"]), float(rect["y"]))
                    cancel_method = (
                        "dedicated_cancel_button"
                        if before_cancel_waiting.get("dedicated_cancel_button") is not None
                        else "cancel_button"
                    )
                    cancel_clicked = True
                time.sleep(0.6)
                after_cancel_probe = cdp.eval_value(_UI_PROBE_JS, timeout=4.0) or {}
                final_probe = after_cancel_probe
                after_cancel_waiting = _extract_composer_waiting_state(after_cancel_probe)
                after_cancel_text = (
                    str(after_cancel_probe.get("composerText") or "")
                    .replace("\u200b", "")
                    .replace("\ufeff", "")
                    .strip()
                )
                unconfigured_cancel_evidence = {
                    "waiting_state_seen_s": waiting_state_seen_s,
                    "waiting_state_snapshot": waiting_state_snapshot,
                    "before_cancel_waiting": before_cancel_waiting,
                    "dedicated_cancel_button_present": before_cancel_waiting.get("dedicated_cancel_button") is not None,
                    "cancel_method": cancel_method,
                    "cancel_triggered": cancel_clicked,
                    "after_cancel_waiting": after_cancel_waiting,
                    "after_cancel_draft_text": after_cancel_text,
                    "after_cancel_draft_intact": (after_cancel_text == typed_prompt),
                    "after_cancel_composer_editable": bool(after_cancel_probe.get("composerEditable")),
                    "after_cancel_composer_focused": bool(after_cancel_probe.get("composerFocused")),
                    "waiting_cleared_after_cancel": bool(
                        cancel_clicked
                        and not after_cancel_waiting.get("any_pending_status")
                        and len(after_cancel_waiting.get("visible_cancel_buttons") or []) == 0
                    ),
                }
        finally:
            cdp.close()

        # Independent backend inspection (always captured, pass or fail).
        backend_health = _call_json(f"{backend_url}/v1/health", backend_token, timeout=5.0)
        backend_defaults = _call_json(f"{backend_url}/v1/session-defaults", backend_token, timeout=5.0)
        backend_providers = _call_json(f"{backend_url}/v1/providers", backend_token, timeout=5.0)
        backend_servers = _call_json(f"{backend_url}/v1/providers/servers", backend_token, timeout=5.0)
        try:
            backend_providers_lm = _call_json(f"{backend_url}/v1/providers/lm", backend_token, timeout=5.0)
        except Exception as exc:
            backend_providers_lm = {"error": str(exc)}
        try:
            backend_provider_catalog = _call_json(f"{backend_url}/v1/provider-catalog", backend_token, timeout=8.0)
        except Exception as exc:
            backend_provider_catalog = {"error": str(exc)}
        try:
            backend_capabilities = _call_json(f"{backend_url}/v1/capabilities", backend_token, timeout=5.0)
        except Exception as exc:
            backend_capabilities = {"error": str(exc)}
        sessions_snapshot = _snapshot_backend_sessions_and_messages(
            backend_url,
            backend_token,
            extra_session_ids=[navigated_session_id] if navigated_session_id else [],
        )

        # Distinguish chat sessions from prestarted plugin sessions (e.g. clio-relay/compute).
        matching_chat_sessions: list[dict[str, Any]] = []
        total_user_msgs_with_prompt = 0
        total_assistant_msgs_with_reply = 0
        for s in sessions_snapshot or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            msgs = s.get("messages") or []
            u_hits = sum(
                1 for m in msgs if m.get("role") == "user" and prompt_nonce in str(m.get("text_excerpt") or "")
            )
            a_hits = sum(
                1 for m in msgs if m.get("role") == "assistant" and expected_reply_token in str(m.get("text_excerpt") or "")
            )
            if u_hits > 0 or a_hits > 0 or (navigated_session_id and s.get("id") == navigated_session_id):
                matching_chat_sessions.append(
                    {
                        "id": s.get("id"),
                        "title": s.get("title"),
                        "message_count": len(msgs),
                        "user_message_count": s.get("user_message_count"),
                        "assistant_message_count": s.get("assistant_message_count"),
                        "user_prompt_hits": u_hits,
                        "assistant_reply_hits": a_hits,
                    }
                )
                total_user_msgs_with_prompt += u_hits
                total_assistant_msgs_with_reply += a_hits

        if created_session_id is None:
            if navigated_session_id:
                created_session_id = navigated_session_id
            elif matching_chat_sessions:
                created_session_id = str(matching_chat_sessions[0]["id"])

        if model is not None:
            with model.lock:
                disc_journal = list(model.discovery_journal)
                chat_journal = list(model.journal)
            expected_model_id = model.model_id
        else:
            disc_journal = []
            chat_journal = []
            expected_model_id = None

        health_integrations = {
            str(row.get("name")): row
            for row in ((backend_health.get("integrations") or []) if isinstance(backend_health, dict) else [])
            if isinstance(row, dict)
        }
        lm_health_row = health_integrations.get("lm_provider") or {}
        agent_health_row = health_integrations.get("agent") or {}
        catalog_entries = (
            backend_provider_catalog.get("providers") or []
            if isinstance(backend_provider_catalog, dict)
            else []
        )
        lm_studio_catalog_entry = next(
            (e for e in catalog_entries if isinstance(e, dict) and e.get("id") == PROVIDER_ID),
            None,
        )
        lm_studio_preset_entry = next(
            (
                p
                for p in (
                    (backend_providers_lm.get("presets") or [])
                    if isinstance(backend_providers_lm, dict)
                    else []
                )
                if isinstance(p, dict) and p.get("id") == PROVIDER_ID
            ),
            None,
        )
        backend_providers_lm_summary = (
            {
                "configured": backend_providers_lm.get("configured"),
                "state": backend_providers_lm.get("state"),
                "provider_id": backend_providers_lm.get("provider_id"),
                "provider": backend_providers_lm.get("provider"),
                "api_base": backend_providers_lm.get("api_base"),
                "model": backend_providers_lm.get("model"),
                "status": backend_providers_lm.get("status"),
                "refused": backend_providers_lm.get("refused"),
                "lm_studio_preset": lm_studio_preset_entry,
            }
            if isinstance(backend_providers_lm, dict) and "error" not in backend_providers_lm
            else backend_providers_lm
        )
        provider_setup_signals = {
            "setup_mode": setup_mode,
            "lm_provider_health_ready": lm_health_row.get("status") == "ready",
            "agent_health_ready": agent_health_row.get("status") == "ready",
            # Under --no-agent, GET /v1/providers/lm reports provider_id/model for reachable
            # configured defaults even while configured=false, state="idle" prior to first send.
            "providers_lm_default_exposed": bool(
                expected_model_id is not None
                and isinstance(backend_providers_lm, dict)
                and backend_providers_lm.get("provider_id") == PROVIDER_ID
                and backend_providers_lm.get("model") == expected_model_id
            ),
            "providers_lm_configured_flag": bool(
                isinstance(backend_providers_lm, dict) and backend_providers_lm.get("configured") is True
            ),
            "providers_catalog_lm_studio_ready_with_model": bool(
                expected_model_id is not None
                and isinstance(lm_studio_catalog_entry, dict)
                and lm_studio_catalog_entry.get("health") == "ready"
                and any(
                    isinstance(m, dict)
                    and (m.get("model_id") == expected_model_id or m.get("id") == expected_model_id)
                    and (m.get("availability") in (None, "available"))
                    for m in (lm_studio_catalog_entry.get("models") or [])
                )
            ),
            "session_defaults_loaded": bool(
                expected_model_id is not None
                and isinstance(backend_defaults, dict)
                and backend_defaults.get("provider_id") == PROVIDER_ID
                and backend_defaults.get("model_id") == expected_model_id
            ),
            "discovery_requests_received": len(disc_journal) > 0,
        }
        provider_setup_ok = bool(
            setup_mode != "unconfigured"
            and provider_setup_signals["lm_provider_health_ready"]
            and provider_setup_signals["providers_lm_default_exposed"]
            and provider_setup_signals["providers_catalog_lm_studio_ready_with_model"]
            and provider_setup_signals["discovery_requests_received"]
        )
        if setup_mode == "unconfigured":
            if (
                len(chat_journal) > 0
                or total_user_msgs_with_prompt > 0
                or total_assistant_msgs_with_reply > 0
                or len(matching_chat_sessions) > 0
            ):
                classification = "unconfigured_unexpected_send"
            elif (
                unconfigured_cancel_evidence is not None
                and unconfigured_cancel_evidence.get("waiting_state_seen_s") is not None
                and unconfigured_cancel_evidence.get("cancel_method") in ("dedicated_cancel_button", "cancel_button")
                and unconfigured_cancel_evidence.get("waiting_cleared_after_cancel") is True
                and unconfigured_cancel_evidence.get("after_cancel_draft_intact") is True
                and live_draft_seen_after_handoff == typed_prompt
            ):
                classification = "waiting_and_cancelled"
            else:
                classification = "unconfigured_missing_waiting_or_cancel"
        elif (
            len(chat_journal) == 1
            and total_user_msgs_with_prompt == 1
            and total_assistant_msgs_with_reply == 1
            and first_reply_visible_s is not None
            and len(matching_chat_sessions) == 1
        ):
            classification = "delivered_once"
        elif (
            len(chat_journal) > 1
            or total_user_msgs_with_prompt > 1
            or total_assistant_msgs_with_reply > 1
            or len(matching_chat_sessions) > 1
        ):
            classification = "duplicate_send"
        elif not provider_setup_ok:
            classification = "setup_or_provider_blocker"
        else:
            classification = "dropped_send"

        # Strict graceful Quit #1
        before1 = _snapshot_related_processes(
            dproc1, install_dir, case_dir, c_state, launch1["since"]
        )
        quit_trigger1, exit_code1, quit_seconds1 = _trigger_quit_clio_via_cdp(
            launch1["ws_url"], launch1["page_url"], popen1, tracked_procs=before1
        )
        time.sleep(1.25)
        alive1 = _still_alive_from_snapshot(before1)
        extra1 = _snapshot_related_processes(
            dproc1, install_dir, case_dir, c_state, launch1["since"]
        )
        all_survivors1 = list({p["pid"]: p for p in [*alive1, *extra1]}.values())
        owned_surv1 = [p for p in all_survivors1 if p["role"] != "daemon"]
        core_surv1 = [p for p in all_survivors1 if p["role"] == "daemon"]

        boot_text1, stderr_text1 = _copy_case_artifacts(
            launch1["boot_log"],
            launch1["boot_log_offset"],
            launch1["stderr_log"],
            c_state,
            out_dir / f"{case_name}_launch1",
        )
        parsed1 = _parse_logs(boot_text1, stderr_text1)

        launch1_record = {
            "setup_mode": setup_mode,
            "preconfigured_home": preconfig,
            "typed_prompt": typed_prompt,
            "expected_reply_token": expected_reply_token,
            "startup": startup1,
            "cold_input": cold_input,
            "immediate_click": imm_click,
            "real_overlap_confirmed": bool(imm_click.get("real_startup_overlap")),
            "timings": {
                "window_visible_s": startup1.get("window_visible_s"),
                "window_foreground_s": startup1.get("window_foreground_s"),
                "window_foreground_title": startup1.get("window_foreground_title"),
                "window_title": startup1.get("window_title"),
                "cdp_tauri_ready_s": startup1.get("cdp_tauri_ready_s"),
                "composer_visible_s": startup1.get("composer_visible_s"),
                "composer_editable_s": startup1.get("composer_editable_s"),
                "composer_focused_s": startup1.get("composer_focused_s"),
                "composer_autofocus_on_launch": startup1.get("composer_autofocus_on_launch"),
                "foreground_is_desktop_at_editable": startup1.get("foreground_is_desktop_at_editable"),
                "first_text_displayed_s": cold_input.get("first_text_displayed_s"),
                "full_draft_displayed_s": cold_input.get("full_draft_displayed_s"),
                "startup_window_checkpoint": parsed1.get("startup_window_checkpoint"),
                "send_button_first_enabled_s": imm_click.get("send_button_first_enabled_s"),
                "immediate_click_s": imm_click.get("click_s"),
                "backend_healthy_arc_s": startup1.get("backend_healthy_arc_s"),
                "agent_ready_s": agent_ready_s,
                "first_live_route_s": first_live_route_s,
                "first_held_indicator_s": first_held_indicator_s,
                "waiting_state_seen_s": (
                    unconfigured_cancel_evidence.get("waiting_state_seen_s")
                    if unconfigured_cancel_evidence
                    else None
                ),
                "first_model_discovery_s": first_model_discovery_s,
                "first_model_chat_call_s": first_model_call_s,
                "first_session_route_s": first_session_route_s,
                "first_reply_visible_s": first_reply_visible_s,
            },
            "live_draft_seen_after_handoff": live_draft_seen_after_handoff,
            "unconfigured_cancel_evidence": unconfigured_cancel_evidence,
            "navigated_session_id": navigated_session_id,
            "created_session_id": created_session_id,
            "matching_chat_sessions": matching_chat_sessions,
            "model_discovery_count": len(disc_journal),
            "model_discovery_journal": disc_journal[:20],
            "model_chat_request_count": len(chat_journal),
            "model_chat_journal": chat_journal,
            "stored_user_prompt_count": total_user_msgs_with_prompt,
            "stored_assistant_reply_count": total_assistant_msgs_with_reply,
            "reply_rendered_in_ui": first_reply_visible_s is not None,
            "provider_setup_ok": provider_setup_ok,
            "provider_setup_signals": provider_setup_signals,
            "classification": classification,
            "backend_health": backend_health,
            "backend_session_defaults": backend_defaults,
            "backend_providers_lm": backend_providers_lm_summary,
            "backend_lm_studio_catalog": lm_studio_catalog_entry,
            "backend_catalog_summary": [
                {
                    "id": e.get("id"),
                    "health": e.get("health"),
                    "endpoint": e.get("endpoint"),
                    "model_count": len(e.get("models") or []),
                }
                for e in catalog_entries
                if isinstance(e, dict)
            ],
            "backend_capabilities": {
                "active_model": backend_capabilities.get("active_model")
                if isinstance(backend_capabilities, dict)
                else None,
                "error": backend_capabilities.get("error")
                if isinstance(backend_capabilities, dict)
                else None,
            },
            "backend_servers": backend_servers,
            "backend_providers_summary": [
                {
                    "id": p.get("id"),
                    "status": p.get("status"),
                    "configured": p.get("configured"),
                    "model_count": len(p.get("models") or []),
                }
                for p in (backend_providers.get("providers") or [])
                if isinstance(p, dict)
            ],
            "sessions_snapshot": sessions_snapshot,
            "final_ui_probe": {
                "pathname": final_probe.get("pathname"),
                "composerText": final_probe.get("composerText"),
                "modelPickerText": final_probe.get("modelPickerText"),
                "composerStatusItems": final_probe.get("composerStatusItems") or [],
                "composerCancelButtons": final_probe.get("composerCancelButtons") or [],
                "visibleErrors": final_probe.get("visibleErrors") or [],
                "pageErrors": final_probe.get("pageErrors") or [],
                "bodyTextSample": str(final_probe.get("bodyTextSample") or "")[:600],
            },
            "timeline": timeline,
            "quit_trigger": quit_trigger1,
            "desktop_exit_code": exit_code1,
            "quit_seconds": quit_seconds1,
            "under_3s_hard_gate": (exit_code1 == 0 and quit_seconds1 < HARD_QUIT_BUDGET_SECONDS),
            "before_quit_roles": sorted({p["role"] for p in before1}),
            "after_quit_owned_app_survivors": owned_surv1,
            "after_quit_core_survivors": core_surv1,
            "after_quit_remaining_leases": _remaining_leases(c_state),
            "logs": parsed1,
        }
    finally:
        _cleanup_processes(all_survivors1)
        if popen1 is not None and popen1.poll() is None:
            popen1.kill()

    # ------------------------------------------------------------------
    # Launch 2: Reopen persistence on the exact same home (configured modes only)
    # ------------------------------------------------------------------
    if setup_mode == "unconfigured":
        return {
            "setup_mode": setup_mode,
            "require_quit_under_3s": require_quit_under_3s,
            "launch1": launch1_record,
            "reopen": None,
        }

    assert model is not None
    with model.lock:
        chat_calls_before_reopen = len(model.journal)

    popen2: subprocess.Popen[bytes] | None = None
    all_survivors2: list[dict[str, Any]] = []
    try:
        launch2 = _launch_desktop_with_startup_probe(
            desktop_exe=desktop_exe,
            downloads_dir=downloads_dir,
            case_dir=case_dir,
            agent_home=c_agent,
            desktop_home=c_desktop,
            state_dir=c_state,
            cte_dir=c_cte,
            core_port=c_port,
            cdp_port=cdp_port,
            webview_dir=webview_dir,
            timeout=180.0,
        )
        popen2 = launch2["popen"]
        dproc2 = launch2["desktop_proc"]
        burl2 = launch2["backend_url"]
        btok2 = launch2["backend_token"]

        reopen_snapshot = _snapshot_backend_sessions_and_messages(
            burl2,
            btok2,
            extra_session_ids=[created_session_id] if created_session_id else [],
            retry_503_timeout=20.0,
        )
        reopen_ui = _snapshot_reopen_ui_session(
            launch2["ws_url"],
            session_id=created_session_id,
            expected_prompt=typed_prompt,
            expected_reply=expected_reply_token,
            timeout=30.0,
        )
        time.sleep(2.0)

        with model.lock:
            chat_calls_after_reopen = len(model.journal)

        reopen_user_hits = 0
        reopen_asst_hits = 0
        session_recovered = False
        for s in reopen_snapshot or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            if created_session_id and s.get("id") == created_session_id:
                session_recovered = True
            for m in s.get("messages") or []:
                if m.get("role") == "user" and prompt_nonce in str(m.get("text_excerpt") or ""):
                    reopen_user_hits += 1
                if m.get("role") == "assistant" and expected_reply_token in str(m.get("text_excerpt") or ""):
                    reopen_asst_hits += 1

        before2 = _snapshot_related_processes(
            dproc2, install_dir, case_dir, c_state, launch2["since"]
        )
        quit_trigger2, exit_code2, quit_seconds2 = _trigger_quit_clio_via_cdp(
            launch2["ws_url"], launch2["page_url"], popen2, tracked_procs=before2
        )
        time.sleep(1.25)
        alive2 = _still_alive_from_snapshot(before2)
        extra2 = _snapshot_related_processes(
            dproc2, install_dir, case_dir, c_state, launch2["since"]
        )
        all_survivors2 = list({p["pid"]: p for p in [*alive2, *extra2]}.values())
        owned_surv2 = [p for p in all_survivors2 if p["role"] != "daemon"]
        core_surv2 = [p for p in all_survivors2 if p["role"] == "daemon"]

        boot_text2, stderr_text2 = _copy_case_artifacts(
            launch2["boot_log"],
            launch2["boot_log_offset"],
            launch2["stderr_log"],
            c_state,
            out_dir / f"{case_name}_reopen",
        )
        parsed2 = _parse_logs(boot_text2, stderr_text2)

        reopen_record = {
            "startup": launch2["startup"],
            "timings": {
                "window_visible_s": launch2["startup"].get("window_visible_s"),
                "window_foreground_s": launch2["startup"].get("window_foreground_s"),
                "window_foreground_title": launch2["startup"].get("window_foreground_title"),
                "window_title": launch2["startup"].get("window_title"),
                "cdp_tauri_ready_s": launch2["startup"].get("cdp_tauri_ready_s"),
                "composer_visible_s": launch2["startup"].get("composer_visible_s"),
                "composer_editable_s": launch2["startup"].get("composer_editable_s"),
                "composer_focused_s": launch2["startup"].get("composer_focused_s"),
                "foreground_is_desktop_at_editable": launch2["startup"].get("foreground_is_desktop_at_editable"),
                "backend_healthy_arc_s": launch2["startup"].get("backend_healthy_arc_s"),
                "startup_window_checkpoint": parsed2.get("startup_window_checkpoint"),
            },
            "expected_session_id": created_session_id,
            "session_recovered": session_recovered,
            "stored_user_prompt_count": reopen_user_hits,
            "stored_assistant_reply_count": reopen_asst_hits,
            "new_model_calls_on_reopen": chat_calls_after_reopen - chat_calls_before_reopen,
            "ui_persistence": reopen_ui,
            "reopen_sessions_snapshot": reopen_snapshot,
            "quit_trigger": quit_trigger2,
            "desktop_exit_code": exit_code2,
            "quit_seconds": quit_seconds2,
            "under_3s_hard_gate": (exit_code2 == 0 and quit_seconds2 < HARD_QUIT_BUDGET_SECONDS),
            "before_quit_roles": sorted({p["role"] for p in before2}),
            "after_quit_owned_app_survivors": owned_surv2,
            "after_quit_core_survivors": core_surv2,
            "after_quit_remaining_leases": _remaining_leases(c_state),
            "logs": parsed2,
        }
    finally:
        model.close()
        _cleanup_processes(all_survivors2)
        if popen2 is not None and popen2.poll() is None:
            popen2.kill()

    return {
        "setup_mode": setup_mode,
        "require_quit_under_3s": require_quit_under_3s,
        "launch1": launch1_record,
        "reopen": reopen_record,
    }


def _evaluate_immediate_click_case(case_name: str, case_data: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    setup_mode = str(case_data.get("setup_mode") or "persisted_selection")
    l1 = case_data.get("launch1") or {}
    reopen = case_data.get("reopen")
    imm = l1.get("immediate_click") or {}

    if not l1.get("real_overlap_confirmed"):
        errs.append(f"{case_name}: no real startup overlap observed at first-enabled click")
    if not imm.get("click_s"):
        errs.append(f"{case_name}: Send button never reached enabled state for immediate click")

    if setup_mode == "unconfigured":
        if l1.get("classification") != "waiting_and_cancelled":
            ce = l1.get("unconfigured_cancel_evidence") or {}
            errs.append(
                f"{case_name}: unconfigured classification={l1.get('classification')} "
                f"(waiting_seen_s={ce.get('waiting_state_seen_s')}, "
                f"cancel_method={ce.get('cancel_method')}, "
                f"cleared={ce.get('waiting_cleared_after_cancel')}, "
                f"draft_intact={ce.get('after_cancel_draft_intact')}, "
                f"focused={ce.get('after_cancel_composer_focused')}, "
                f"chat_calls={l1.get('model_chat_request_count')}, "
                f"sessions={len(l1.get('matching_chat_sessions') or [])})"
            )
        if l1.get("live_draft_seen_after_handoff") != l1.get("typed_prompt"):
            errs.append(f"{case_name}: unconfigured draft lost or altered during startup handoff")
    else:
        if setup_mode == "persisted_selection" and not (
            (l1.get("provider_setup_signals") or {}).get("session_defaults_loaded")
        ):
            errs.append(f"{case_name}: persisted session-defaults.json was not loaded by /v1/session-defaults")
        if l1.get("classification") != "delivered_once":
            errs.append(
                f"{case_name}: immediate first-enabled click classification={l1.get('classification')} "
                f"(setup_mode={setup_mode}, "
                f"model_calls={l1.get('model_chat_request_count')}, "
                f"user_msgs={l1.get('stored_user_prompt_count')}, "
                f"assistant_msgs={l1.get('stored_assistant_reply_count')}, "
                f"reply_ui={l1.get('reply_rendered_in_ui')}, "
                f"provider_setup_ok={l1.get('provider_setup_ok')})"
            )
        if not isinstance(reopen, dict):
            errs.append(f"{case_name}: missing reopen verification record")
        else:
            if not reopen.get("session_recovered"):
                errs.append(f"{case_name}: reopen did not recover session {reopen.get('expected_session_id')}")
            if reopen.get("stored_user_prompt_count") != 1 or reopen.get("stored_assistant_reply_count") != 1:
                errs.append(
                    f"{case_name}: reopen stored message counts mismatch "
                    f"(user={reopen.get('stored_user_prompt_count')}, assistant={reopen.get('stored_assistant_reply_count')})"
                )
            if reopen.get("new_model_calls_on_reopen", 0) != 0:
                errs.append(
                    f"{case_name}: unexpected duplicate model calls on reopen ({reopen.get('new_model_calls_on_reopen')})"
                )
            ui_p = reopen.get("ui_persistence") or {}
            if not (ui_p.get("prompt_rendered_in_ui") and ui_p.get("reply_rendered_in_ui")):
                errs.append(
                    f"{case_name}: persisted turn not rendered in reopened UI "
                    f"(prompt={ui_p.get('prompt_rendered_in_ui')}, reply={ui_p.get('reply_rendered_in_ui')})"
                )

    quit_phases: list[tuple[str, dict[str, Any]]] = [(f"{case_name}.launch1", l1)]
    if isinstance(reopen, dict):
        quit_phases.append((f"{case_name}.reopen", reopen))

    require_quit_under_3s = bool(case_data.get("require_quit_under_3s", True))
    for phase_label, rec in quit_phases:
        logs = rec.get("logs") or {}
        if rec.get("desktop_exit_code") != 0:
            errs.append(f"{phase_label}: desktop_exit_code={rec.get('desktop_exit_code')}")
        if require_quit_under_3s:
            if not rec.get("under_3s_hard_gate"):
                errs.append(f"{phase_label}: quit_seconds={rec.get('quit_seconds')} >= {HARD_QUIT_BUDGET_SECONDS}s")
            if logs.get("any_forced_cleanup"):
                errs.append(f"{phase_label}: forced cleanup/escalation detected")
            if not logs.get("supervisor_clean_graceful"):
                errs.append(f"{phase_label}: missing supervisor_shutdown path=graceful forced=0")
            if not logs.get("has_core_clean_stop"):
                errs.append(f"{phase_label}: missing clio-core path=clean_stop")
        if rec.get("after_quit_owned_app_survivors") or rec.get("after_quit_core_survivors"):
            errs.append(
                f"{phase_label}: survivors owned={len(rec.get('after_quit_owned_app_survivors') or [])} "
                f"core={len(rec.get('after_quit_core_survivors') or [])}"
            )
        if rec.get("after_quit_remaining_leases"):
            errs.append(f"{phase_label}: remaining leases={rec.get('after_quit_remaining_leases')}")
    return errs


def _apply_desktop_exe_overlay(
    install_dir: Path,
    overlay_exe: Path,
    *,
    desktop_commit: str | None = None,
) -> dict[str, Any]:
    src = overlay_exe.resolve(strict=True)
    dst = (install_dir / "clio-desktop.exe").resolve(strict=True)
    before_sha = _file_sha256(dst)
    src_sha = _file_sha256(src)
    shutil.copy2(src, dst)
    after_sha = _file_sha256(dst)
    if after_sha != src_sha:
        raise RuntimeError(f"Desktop exe overlay copy mismatch: expected {src_sha}, got {after_sha}")
    if after_sha == before_sha:
        raise RuntimeError(f"Desktop exe overlay did not change clio-desktop.exe SHA-256 ({after_sha})")
    return {
        "desktop_commit": desktop_commit or "",
        "source_path": str(src),
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "size_bytes": dst.stat().st_size,
    }


def _apply_backend_overlay_specs(
    install_dir: Path,
    specs: list[str],
) -> list[dict[str, Any]]:
    site_pkg_root = (
        install_dir
        / "data"
        / "bundled-runtime"
        / "gact-runtime"
        / "python"
        / "Lib"
        / "site-packages"
        / "clio_agent"
    )
    if not site_pkg_root.is_dir():
        raise RuntimeError(
            f"Bundled runtime site-packages/clio_agent not found for backend overlay: {site_pkg_root}"
        )
    receipts: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    for raw_spec in specs:
        parts = raw_spec.split("::")
        if len(parts) != 3:
            raise ValueError(
                f"--overlay-backend-spec must have form '<repo_dir>::<commit>::<comma_paths>', got {raw_spec!r}"
            )
        repo_dir = Path(parts[0]).resolve(strict=True)
        commit_sha = parts[1].strip()
        rel_paths = [p.strip() for p in parts[2].split(",") if p.strip()]
        file_receipts: list[dict[str, Any]] = []
        for raw_rel in rel_paths:
            norm = raw_rel.replace("\\", "/").lstrip("/")
            if not norm.startswith("src/clio_agent/"):
                raise ValueError(f"Backend overlay path must start with 'src/clio_agent/': {raw_rel!r}")
            if norm in seen_targets:
                raise RuntimeError(f"Duplicate/conflicting backend overlay target across specs: {norm}")
            seen_targets.add(norm)
            src = (repo_dir / norm).resolve(strict=True)
            rel_inside_pkg = norm[len("src/clio_agent/") :]
            dst = site_pkg_root / rel_inside_pkg
            before_sha = _file_sha256(dst) if dst.is_file() else None
            src_sha = _file_sha256(src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            after_sha = _file_sha256(dst)
            if after_sha != src_sha:
                raise RuntimeError(f"Backend overlay copy mismatch for {norm}: expected {src_sha}, got {after_sha}")
            # Remove stale bytecode cache for the overlaid module so Python imports the overlaid source.
            pycache_dir = dst.parent / "__pycache__"
            if pycache_dir.is_dir():
                for pyc in pycache_dir.glob(f"{dst.stem}.*.pyc"):
                    try:
                        pyc.unlink()
                    except OSError:
                        pass
            file_receipts.append(
                {
                    "rel_path": norm,
                    "before_sha256": before_sha,
                    "after_sha256": after_sha,
                    "changed": after_sha != before_sha,
                }
            )
        receipts.append(
            {
                "backend_commit": commit_sha,
                "repo_dir": str(repo_dir),
                "file_count": len(file_receipts),
                "files": file_receipts,
            }
        )
    return receipts


def run_immediate_first_click_proof(
    *,
    label: str,
    bundle_dir: Path,
    work_dir: Path,
    out_dir: Path,
    expected_desktop_sha: str,
    expected_agent_sha: str,
    overlay_desktop_exe: Path | None = None,
    overlay_desktop_commit: str | None = None,
    overlay_backend_specs: list[str] | None = None,
) -> dict[str, Any]:
    bundle_info = validate_candidate_bundle(
        bundle_dir,
        expected_desktop_sha=expected_desktop_sha,
        expected_agent_sha=expected_agent_sha,
    )
    downloads_dir = (work_dir / f"downloads-{label}").resolve()
    staged_info = stage_downloads_before_install(bundle_info, downloads_dir)

    install_dir = (work_dir / f"installed-{label}").resolve()
    if install_dir.exists():
        shutil.rmtree(install_dir, ignore_errors=True)

    nsis_env = os.environ.copy()
    nsis_env["CLIO_INSTALL_DOWNLOADS"] = staged_info["staged_download_dir"]

    install_started = time.perf_counter()
    inst = subprocess.run(
        [str(bundle_info["installer_path"]), "/S", f"/D={install_dir}"],
        env=nsis_env,
        check=False,
        timeout=300,
    )
    install_seconds = round(time.perf_counter() - install_started, 3)
    desktop_exe = install_dir / "clio-desktop.exe"
    if inst.returncode != 0 or not desktop_exe.is_file():
        raise RuntimeError(
            f"[{label}] NSIS install failed: rc={inst.returncode}, exe_exists={desktop_exe.is_file()}"
        )
    pack_info = validate_installed_pack(install_dir, bundle_info)

    component_overlays: dict[str, Any] = {
        "desktop_overlay": None,
        "backend_overlays": [],
    }
    if overlay_desktop_exe is not None:
        component_overlays["desktop_overlay"] = _apply_desktop_exe_overlay(
            install_dir,
            overlay_desktop_exe,
            desktop_commit=overlay_desktop_commit,
        )

    label_out = out_dir / label
    label_out.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {
        "label": label,
        "scenario": "immediate_first_click",
        "bundle_identity": {
            "schema_version": bundle_info["schema_version"],
            "installer_name": bundle_info["installer_path"].name,
            "installer_sha256": bundle_info["installer_sha256"],
            "archive_name": bundle_info["archive_path"].name,
            "archive_sha256": bundle_info["archive_sha256"],
            "manifest_desktop_sha": bundle_info["manifest_desktop_sha"],
            "manifest_agent_sha": bundle_info["manifest_agent_sha"],
            "installed_pack_sha256": pack_info["installed_pack_sha256"],
        },
        "component_overlays": component_overlays,
        "install_seconds": install_seconds,
        "desktop_sha256": _file_sha256(desktop_exe),
        "hard_quit_budget_seconds": HARD_QUIT_BUDGET_SECONDS,
        "cases": {},
    }

    cdp_port = _free_port()
    pol_existed, pol_prev = _set_webview2_cdp_policy(
        f"--remote-debugging-port={cdp_port} --remote-allow-origins=*"
    )
    try:
        if overlay_backend_specs:
            # Case 0 (True cold install + 1.9 GB runtime unpack + cold WebView2):
            # Launches immediately after NSIS install + Desktop shell overlay BEFORE any runtime
            # unpack, proving true cold first foreground, editable/focused composer, first text,
            # reveal checkpoints, pending Send, and real Cancel with draft preserved while Desktop
            # runs its real prepare_windows_runtime unpack.
            results["cases"]["cold_install_unpack_unconfigured"] = _run_single_immediate_click_case(
                case_name="cold_install_unpack_unconfigured",
                setup_mode="unconfigured",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-cold-install-unpack",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=600.0,
                require_quit_under_3s=False,
            )
            # Apply backend Python overlays into the freshly unpacked bundled runtime.
            component_overlays["backend_overlays"] = _apply_backend_overlay_specs(
                install_dir,
                list(overlay_backend_specs),
            )
            # Case 1 (Cold WebView2 + unpacked/overlaid runtime + persisted selection):
            # Fresh WebView2 profile, config.yaml + session-defaults.json -> 1 click during startup,
            # 1 send, 1 reply, <3s graceful Quit, plus reopen (repeat WebView2) continuity.
            cold_wv_case_dir = work_dir / f"{label}-cold-webview-persisted"
            results["cases"]["cold_webview_persisted_selection"] = _run_single_immediate_click_case(
                case_name="cold_webview_persisted_selection",
                setup_mode="persisted_selection",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=cold_wv_case_dir,
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
            )
            warm_webview_dir = cold_wv_case_dir / "webview2-data"
            # Case 2 (Repeat/warm WebView2 + unpacked/overlaid runtime + persisted selection):
            # Reuses the warmed WebView2 profile on a fresh agent home to measure repeat foreground,
            # editable/focused composer, first text, reveal checkpoints, and immediate click.
            results["cases"]["repeat_webview_persisted_selection"] = _run_single_immediate_click_case(
                case_name="repeat_webview_persisted_selection",
                setup_mode="persisted_selection",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-repeat-webview-persisted",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
                webview_dir=warm_webview_dir,
            )
            # Case 3 (Configured provider only, warm WebView2):
            # config.yaml ONLY (NO session-defaults.json) -> 1 click during startup, 1 send, 1 reply, reopen.
            results["cases"]["warm_configured_provider_only"] = _run_single_immediate_click_case(
                case_name="warm_configured_provider_only",
                setup_mode="configured_provider_only",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-warm-configured-only",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
                webview_dir=warm_webview_dir,
            )
            # Case 4 (Genuinely unconfigured with overlaid backend, warm WebView2):
            # Clean home -> visible pending/waiting state, real Cancel click, draft preserved, 0 sends, <3s Quit.
            results["cases"]["warm_unconfigured_waiting_and_cancel"] = _run_single_immediate_click_case(
                case_name="warm_unconfigured_waiting_and_cancel",
                setup_mode="unconfigured",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-warm-unconfigured",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
                webview_dir=warm_webview_dir,
            )
        else:
            # Case 1 (Cold persisted selection): First launch right after NSIS install (runtime unpacks + agent starts),
            # with config.yaml + session-defaults.json already on disk -> 1 click during startup, 1 send, 1 reply, reopen continuity.
            results["cases"]["cold_persisted_selection"] = _run_single_immediate_click_case(
                case_name="cold_persisted_selection",
                setup_mode="persisted_selection",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-cold-persisted",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=600.0,
            )
            # Case 2 (Warm persisted selection): Clean home with runtime already unpacked,
            # config.yaml + session-defaults.json -> 1 click during startup, 1 send, 1 reply, reopen continuity.
            results["cases"]["warm_persisted_selection"] = _run_single_immediate_click_case(
                case_name="warm_persisted_selection",
                setup_mode="persisted_selection",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-warm-persisted",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
            )
            # Case 3 (Configured provider only): Clean home with config.yaml ONLY (NO session-defaults.json) ->
            # verifies backend configured default selection sends once without late PATCH or manual retry + reopen continuity.
            results["cases"]["warm_configured_provider_only"] = _run_single_immediate_click_case(
                case_name="warm_configured_provider_only",
                setup_mode="configured_provider_only",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-warm-configured-only",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
            )
            # Case 4 (Genuinely unconfigured): Clean empty home (NO config.yaml, NO session-defaults.json) ->
            # verifies visible pending/waiting state after handoff, draft intact, 0 sends, and clean Cancel + <3s Quit.
            results["cases"]["warm_unconfigured_waiting_and_cancel"] = _run_single_immediate_click_case(
                case_name="warm_unconfigured_waiting_and_cancel",
                setup_mode="unconfigured",
                desktop_exe=desktop_exe,
                install_dir=install_dir,
                downloads_dir=downloads_dir,
                case_dir=work_dir / f"{label}-warm-unconfigured",
                out_dir=label_out,
                cdp_port=cdp_port,
                launch_timeout=300.0,
            )
    finally:
        _restore_webview2_cdp_policy(pol_existed, pol_prev)
        try:
            (label_out / "summary.partial.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        except Exception:
            pass

    failures: list[str] = []
    for cname, cdata in results["cases"].items():
        failures.extend(_evaluate_immediate_click_case(cname, cdata))
    results["passed"] = len(failures) == 0
    results["failures"] = failures

    (label_out / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    parser.add_argument("--bundle-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--expected-desktop-sha", required=True)
    parser.add_argument("--expected-agent-sha", required=True)
    parser.add_argument("--scenario", choices=("five_case", "immediate_first_click"), default="five_case")
    parser.add_argument("--mode", choices=("observe", "enforce"), default="enforce")
    parser.add_argument("--overlay-desktop-exe", type=Path, default=None)
    parser.add_argument("--overlay-desktop-commit", default=None)
    parser.add_argument("--overlay-backend-spec", action="append", default=[])
    args = parser.parse_args()

    if args.scenario == "immediate_first_click":
        res = run_immediate_first_click_proof(
            label=args.label,
            bundle_dir=args.bundle_dir,
            work_dir=args.work_dir,
            out_dir=args.out_dir,
            expected_desktop_sha=args.expected_desktop_sha,
            expected_agent_sha=args.expected_agent_sha,
            overlay_desktop_exe=args.overlay_desktop_exe,
            overlay_desktop_commit=args.overlay_desktop_commit,
            overlay_backend_specs=list(args.overlay_backend_spec or []),
        )
        print(f"=== SUMMARY [{args.label}] scenario=immediate_first_click mode={args.mode} passed={res['passed']} ===")
        for cname, cdata in res["cases"].items():
            l1 = cdata.get("launch1") or {}
            reopen = cdata.get("reopen") or {}
            t = l1.get("timings") or {}
            ce = l1.get("unconfigured_cancel_evidence") or {}
            chk = (l1.get("logs") or {}).get("startup_window_checkpoint") or {}
            chk_str = (
                f"chk=({chk.get('setup_s')}/{chk.get('webview_created_s')}/{chk.get('revealed_s')}s:{chk.get('source')})"
                if chk
                else "chk=none"
            )
            if cdata.get("setup_mode") == "unconfigured":
                print(
                    f"  {cname}: mode=unconfigured class={l1.get('classification')} overlap={l1.get('real_overlap_confirmed')} "
                    f"win={t.get('window_visible_s')}s fg={t.get('window_foreground_s')}s({t.get('window_foreground_title')}) "
                    f"{chk_str} editable={t.get('composer_editable_s')}s focused={t.get('composer_focused_s')}s "
                    f"first_text={t.get('first_text_displayed_s')}s enabled={t.get('send_button_first_enabled_s')}s "
                    f"click={t.get('immediate_click_s')}s healthy={t.get('backend_healthy_arc_s')}s "
                    f"waiting_s={t.get('waiting_state_seen_s')}s "
                    f"cancel={ce.get('cancel_method')}/{ce.get('waiting_cleared_after_cancel')}/intact={ce.get('after_cancel_draft_intact')} "
                    f"calls={l1.get('model_chat_request_count')} quit1={l1.get('quit_seconds')}s"
                )
            else:
                rt = (reopen.get("timings") or {}) if isinstance(reopen, dict) else {}
                rchk = (reopen.get("logs") or {}).get("startup_window_checkpoint") or {} if isinstance(reopen, dict) else {}
                rchk_str = (
                    f"rchk=({rchk.get('setup_s')}/{rchk.get('webview_created_s')}/{rchk.get('revealed_s')}s:{rchk.get('source')})"
                    if rchk
                    else "rchk=none"
                )
                print(
                    f"  {cname}: mode={cdata.get('setup_mode')} class={l1.get('classification')} overlap={l1.get('real_overlap_confirmed')} "
                    f"win={t.get('window_visible_s')}s fg={t.get('window_foreground_s')}s({t.get('window_foreground_title')}) "
                    f"{chk_str} editable={t.get('composer_editable_s')}s focused={t.get('composer_focused_s')}s "
                    f"first_text={t.get('first_text_displayed_s')}s enabled={t.get('send_button_first_enabled_s')}s "
                    f"click={t.get('immediate_click_s')}s healthy={t.get('backend_healthy_arc_s')}s "
                    f"agent_ready={t.get('agent_ready_s')}s model_call={t.get('first_model_chat_call_s')}s "
                    f"reply={t.get('first_reply_visible_s')}s calls={l1.get('model_chat_request_count')} "
                    f"stored=({l1.get('stored_user_prompt_count')},{l1.get('stored_assistant_reply_count')}) "
                    f"quit1={l1.get('quit_seconds')}s reopen_fg={rt.get('window_foreground_s')}s {rchk_str} "
                    f"reopen_ok={reopen.get('session_recovered')} "
                    f"reopen_new_calls={reopen.get('new_model_calls_on_reopen')} quit2={reopen.get('quit_seconds')}s"
                )
        if res["failures"]:
            print(f"FAILURES [{args.label}]:", flush=True)
            for f in res["failures"]:
                print(f"  - {f}", flush=True)
        if args.mode == "enforce" and not res["passed"]:
            return 1
        return 0

    res = run_suite(
        label=args.label,
        bundle_dir=args.bundle_dir,
        work_dir=args.work_dir,
        out_dir=args.out_dir,
        expected_desktop_sha=args.expected_desktop_sha,
        expected_agent_sha=args.expected_agent_sha,
    )
    print(
        f"=== SUMMARY [{args.label}] mode={args.mode} passed={res['passed']} "
        f"inconclusive={len(res.get('inconclusive', []))} findings={len(res.get('findings', []))} ==="
    )
    for cname, data in res["cases"].items():
        logs = data.get("logs", {})
        st = data.get("startup", {})
        cfi = data.get("cold_first_input") or {}
        t = cfi.get("timings") or {}
        ut = cfi.get("usability_target") or {}
        extra = ""
        if cfi:
            extra = (
                f" editable={t.get('composer_editable_s')}s first_text={t.get('first_text_displayed_s')}s"
                f" ready={t.get('readiness_s')}s send={t.get('send_dispatched_s')}s"
                f" reply={t.get('first_reply_visible_s')}s handoff_ok={cfi.get('draft_survived_handoff')}"
                f" send1_reply1={cfi.get('sent_once_with_one_reply')} target_2s_met={ut.get('met')}"
            )
        elif cname == "cold_preparation_active_quit":
            ov = data.get("overlap_cancellation_evidence") or {}
            ge = data.get("graceful_exit_evidence") or {}
            extra = (
                f" graceful_ok={ge.get('passed')}"
                f" overlap_verdict={ov.get('verdict')}"
                f" confirmed={ov.get('confirmed_cancellation_count', 0)}"
                f" finished_before_cancel={ov.get('finished_before_cancel_count', 0)}"
                f" prep_survivors={len(data.get('after_quit_prep_worker_survivors') or [])}"
                f" own_dl_ended_pids={logs.get('own_downloads_ended_pids') or []}"
            )
        print(
            f"  {cname}: win={st.get('window_visible_s')}s healthy={st.get('backend_healthy_arc_s')}s{extra} "
            f"quit={data.get('quit_seconds')}s rc={data.get('desktop_exit_code')} "
            f"clean={logs.get('supervisor_clean_graceful')} forced={logs.get('any_forced_cleanup')} "
            f"session_recovered={data.get('session_recovered')}"
        )
    if res.get("findings"):
        print(f"FINDINGS [{args.label}] (separate from functional pass/fail):", flush=True)
        for item in res["findings"]:
            print(f"  ! {item}", flush=True)
    if res["failures"]:
        print(f"FAILURES [{args.label}]:", flush=True)
        for f in res["failures"]:
            print(f"  - {f}", flush=True)
    if args.mode == "enforce" and not res["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
