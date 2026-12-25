"""Hosted Windows combined proof for backend + Web draft model invalidation.

Starts real ``clio-agent serve`` processes on Windows (serving the built Web dist
natively via ``CLIO_WEB_DIR``), loopback synthetic OpenAI-compatible servers, and
Playwright Chromium, exercising:

Part 1 — Hosted API + GET /v1/events (v0.3 SSE) contract suite:
  - Active workspace with ZERO sessions.
  - POST /v1/providers/servers -> provider_catalog.invalidated (reason="server_added"),
    no false lm.provider.changed, no sensitive payload fields, immediate catalog models.
  - PATCH /v1/session-defaults -> session_defaults.updated (changed_fields),
    no false lm.provider.changed, still zero sessions.
  - No-op PATCH /v1/session-defaults (same values, {}, effort=null) and no-op
    PATCH /v1/providers/servers/{id} -> ZERO SSE events.
  - Failed/rejected PATCH /v1/session-defaults (422) and failed POST/PATCH/DELETE
    /v1/providers/servers (422/404) -> ZERO SSE events.
  - Real PATCH /v1/providers/servers/{id} (unbound) -> server_updated only.
  - PUT /v1/providers/lm -> lm.provider.changed on /v1/events, no duplicate
    session_defaults.updated.
  - follow_binding on bound server move -> lm.provider.changed only, no duplicate
    provider_catalog.invalidated.
  - DELETE /v1/providers/servers/{id} -> server_removed + immediate catalog removal.

Part 2 — Paired Hosted Windows Playwright Web UI suite (gact-tui built dist):
  - UI-1: No-provider mounted draft ("Choose a model", no fake ready model, Send not
    blanket-disabled, plain-text Send refuses cleanly preserving draft text + focus;
    model-free slash command /help runs on mounted draft without any provider).
  - UI-2: Native 51681712160 repro: already-mounted draft with draft text & focus
    preserved -> external POST /v1/providers/servers + PATCH /v1/session-defaults ->
    picker updates promptly (<2s, zero reload/polling) + no-op/failed updates cause
    zero spurious UI refetches.
  - UI-3: External PATCH /v1/session-defaults A->B, PUT /v1/providers/lm, and
    DELETE /v1/providers/servers update the already-mounted draft promptly.
  - UI-4: Explicit user model pick on mounted draft survives external
    PATCH /v1/session-defaults to another model, and sends with the user's explicit model.
  - UI-5: Immediate Send right after external PATCH /v1/session-defaults (no sleep)
    creates a session and receives the scripted reply.
  - UI-6: Wide locale (?locale=el) at 1280x800 and 390x844 (overflow check + screenshots).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import psutil
import yaml

V3_HEADERS = {"X-GACT-Version": "0.3"}
READY_TIMEOUT_S = float(os.environ.get("CLIO_E2E_READY_TIMEOUT", "180"))
SENSITIVE_MARKERS = (
    "api_key",
    "credential_ref",
    "secret",
    "password",
    "authorization",
    "bearer",
    "refresh_token",
    "access_token",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _free_core_port_block() -> int:
    # Probe deterministic-length blocks in 20000..47990 so Windows's ephemeral
    # port range (49152..65535) and Hyper-V excluded ranges never exhaust retries.
    for _ in range(256):
        base = 20000 + secrets.randbelow(28000)
        sockets: list[socket.socket] = []
        try:
            for offset in range(6):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.bind(("127.0.0.1", base + offset))
                sockets.append(sock)
            return base
        except OSError:
            continue
        finally:
            for sock in sockets:
                sock.close()
    raise RuntimeError("Could not reserve a 6-port block for clio-core")


class FakeOpenAIServer:
    """Loopback synthetic OpenAI-compatible server supporting /v1/models and streaming/non-streaming chat."""

    def __init__(
        self,
        name: str,
        model_id: str,
        *,
        extra_models: list[str] | None = None,
    ) -> None:
        self.name = name
        self.model_id = model_id
        self.model_ids = [model_id, *(extra_models or [])]
        self.port = _free_port()
        self.model_requests = 0
        self.chat_requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path.rstrip("/")
                if path in {"/v1/models", "/models", "/api/v0/models"}:
                    with owner._lock:
                        owner.model_requests += 1
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": mid,
                                    "object": "model",
                                    "owned_by": owner.name,
                                    "max_context_length": 131072,
                                    "context_length": 131072,
                                    "state": "loaded",
                                    "type": "llm",
                                }
                                for mid in owner.model_ids
                            ],
                        },
                    )
                    return
                if path == "/health":
                    self._send_json(200, {"status": "ok", "provider": owner.name})
                    return
                self._send_json(404, {"error": {"message": f"unknown path: {path}"}})

            def do_POST(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8"))
                except ValueError:
                    req = {}
                if not path.endswith("/chat/completions"):
                    self._send_json(404, {"error": {"message": f"unknown path: {path}"}})
                    return
                messages = req.get("messages") if isinstance(req.get("messages"), list) else []
                user_texts: list[str] = []
                for msg in messages:
                    if not isinstance(msg, dict) or msg.get("role") != "user":
                        continue
                    content = msg.get("content")
                    if isinstance(content, list):
                        text = "".join(
                            str(p.get("text", ""))
                            for p in content
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                    else:
                        text = str(content or "")
                    user_texts.append(text)
                with owner._lock:
                    owner.chat_requests.append(
                        {
                            "ts": time.time(),
                            "model": req.get("model"),
                            "stream": bool(req.get("stream", False)),
                            "user_texts": user_texts,
                        }
                    )
                    call_num = len(owner.chat_requests)

                latest_user = user_texts[-1].strip() if user_texts else "(empty)"
                req_model = str(req.get("model") or owner.model_id)
                short_model = req_model.split("/", 1)[-1]
                reply_text = (
                    f"SCRIPTED_REPLY[{owner.name}/{short_model}#{call_num}]: {latest_user[:80]}"
                )
                completion_id = f"chatcmpl-{uuid.uuid4().hex[:10]}"
                created = int(time.time())

                if req.get("stream"):
                    chunks = [
                        {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": reply_text},
                                    "finish_reason": None,
                                }
                            ],
                        },
                        {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req_model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {
                                "prompt_tokens": 24,
                                "completion_tokens": 12,
                                "total_tokens": 36,
                            },
                        },
                    ]
                    payload = (
                        "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                self._send_json(
                    200,
                    {
                        "id": completion_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": req_model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": reply_text},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 24,
                            "completion_tokens": 12,
                            "total_tokens": 36,
                        },
                    },
                )

        self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class ClioServer:
    """Isolated real `clio-agent serve` process (optionally serving built Web dist via CLIO_WEB_DIR)."""

    def __init__(
        self,
        root: Path,
        *,
        name: str,
        web_dist: Path | None = None,
        extra_env: dict[str, str] | None = None,
        extra_args: list[str] | None = None,
        home_dir: Path | None = None,
    ) -> None:
        self.root = root / name
        self.home = home_dir if home_dir is not None else (self.root / "home")
        self.runtime = self.root / "runtime"
        self.vault = self.root / "vault"
        self.workspace = self.root / "workspace"
        for folder in (self.home, self.runtime, self.vault, self.workspace):
            folder.mkdir(parents=True, exist_ok=True)
        self.web_dist = web_dist
        self.extra_env = dict(extra_env or {})
        self.extra_args = list(extra_args or [])
        self.port = _free_port()
        self.core_port = _free_core_port_block()
        self.token = secrets.token_urlsafe(24)
        self.process: subprocess.Popen[bytes] | None = None
        self.log_path = self.root / "server.log"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def headers(self, *, v3: bool = True) -> dict[str, str]:
        hdrs = {"Authorization": f"Bearer {self.token}"}
        if v3:
            hdrs.update(V3_HEADERS)
        return hdrs

    def env(self) -> dict[str, str]:
        env = {
            **os.environ,
            "CLIO_AGENT_HOME": str(self.home),
            "CLIO_RUNTIME_STATE_DIR": str(self.runtime),
            "CLIO_HOME_VAULT_DIR": str(self.vault),
            "CLIO_CORE_PORT": str(self.core_port),
            "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
            "CLIO_DEFAULT_WORKSPACE": str(self.workspace),
            "CLIO_AUTH_TOKEN": self.token,
            "CLIO_SERVE_MANAGED": "1",
            "PYTHONUNBUFFERED": "1",
            **self.extra_env,
        }
        if self.web_dist is not None:
            env["CLIO_WEB_DIR"] = str(self.web_dist.resolve())
        return env

    def log_tail(self, chars: int = 6000) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = [line for line in text.splitlines() if "/v1/health" not in line]
        return "\n".join(lines)[-chars:]

    def start(self) -> None:
        assert self.process is None
        argv = (
            [
                sys.executable,
                "-B",
                "-m",
                "clio_agent.gact",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                *self.extra_args,
            ]
            if "--no-agent" in self.extra_args
            else [
                sys.executable,
                "-B",
                "-m",
                "clio_agent.ui.cli",
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                *self.extra_args,
            ]
        )
        with self.log_path.open("wb") as log:
            self.process = subprocess.Popen(  # noqa: S603 - fixed argv
                argv,
                cwd=self.workspace,
                env=self.env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=os.name != "nt",
            )
        deadline = time.monotonic() + READY_TIMEOUT_S
        last_error = ""
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(
                    f"CLIO exited ({self.process.returncode}) before ready:\n{self.log_tail()}"
                )
            try:
                resp = httpx.get(
                    f"{self.url}/v1/health",
                    headers=self.headers(v3=False),
                    timeout=5.0,
                )
                body = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = repr(exc)
                time.sleep(0.4)
                continue
            if isinstance(body, dict):
                if body.get("readiness") == "failed":
                    raise RuntimeError(f"CLIO readiness failed: {body}\n{self.log_tail()}")
                if body.get("readiness") == "ready":
                    return
                last_error = f"readiness={body.get('readiness')!r}"
            time.sleep(0.4)
        raise RuntimeError(
            f"CLIO not ready within {READY_TIMEOUT_S}s ({last_error}):\n{self.log_tail()}"
        )

    def stop(self) -> None:
        proc = self.process
        self.process = None
        if proc is not None:
            with contextlib.suppress(psutil.Error):
                parent = psutil.Process(proc.pid)
                children = parent.children(recursive=True)
                for child in children:
                    with contextlib.suppress(psutil.Error):
                        child.terminate()
                parent.terminate()
                _, alive = psutil.wait_procs([parent, *children], timeout=5.0)
                for p in alive:
                    with contextlib.suppress(psutil.Error):
                        p.kill()
        # Each isolated ClioServer spawns its own detached clio-core daemon recorded in
        # self.runtime/clio-runtime.pid. Reap it deterministically on teardown so sequential
        # servers never accumulate live daemons on the Windows runner.
        try:
            from clio_agent.arc.clio_core_effective_runtime import read_daemon_pid

            daemon_pid, alive = read_daemon_pid(self.runtime)
        except Exception:
            daemon_pid, alive = None, None
        if daemon_pid is not None and alive:
            with contextlib.suppress(psutil.Error):
                dproc = psutil.Process(daemon_pid)
                dchildren = dproc.children(recursive=True)
                for child in dchildren:
                    with contextlib.suppress(psutil.Error):
                        child.terminate()
                dproc.terminate()
                _, remaining = psutil.wait_procs([dproc, *dchildren], timeout=5.0)
                for p in remaining:
                    with contextlib.suppress(psutil.Error):
                        p.kill()


class GlobalSseReader:
    """Background SSE consumer for GET /v1/events (X-GACT-Version: 0.3)."""

    def __init__(self, server: ClioServer) -> None:
        self.server = server
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._client: httpx.Client | None = None

    def start(self, timeout: float = 10.0) -> None:
        self._thread.start()
        if not self._connected.wait(timeout=timeout):
            raise RuntimeError(f"GET /v1/events did not connect in {timeout}s (err={self._error})")

    def stop(self) -> None:
        self._stop.set()
        client = self._client
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()
        self._thread.join(timeout=3.0)

    def _run(self) -> None:
        headers = {
            **self.server.headers(v3=True),
            "Accept": "text/event-stream",
        }
        try:
            self._client = httpx.Client(
                timeout=httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
            )
            with self._client.stream(
                "GET", f"{self.server.url}/v1/events", headers=headers
            ) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"GET /v1/events HTTP {resp.status_code}")
                event_name = ""
                event_id = ""
                data_lines: list[str] = []
                for line in resp.iter_lines():
                    if self._stop.is_set():
                        return
                    if line == "":
                        if data_lines:
                            raw = "\n".join(data_lines)
                            try:
                                parsed: Any = json.loads(raw)
                            except ValueError:
                                parsed = {"_raw": raw}
                            frame = {
                                "sse_event": event_name,
                                "sse_id": event_id,
                                "data": parsed,
                                "received_at": time.monotonic(),
                            }
                            if event_name == "stream.live" or (
                                isinstance(parsed, dict) and parsed.get("type") == "stream.live"
                            ):
                                self._connected.set()
                            self._queue.put(frame)
                        event_name = ""
                        event_id = ""
                        data_lines = []
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("id:"):
                        event_id = line[3:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except BaseException as exc:  # noqa: BLE001
            if not self._stop.is_set():
                self._error = exc

    def drain(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items

    def collect_for(self, seconds: float) -> list[dict[str, Any]]:
        deadline = time.monotonic() + seconds
        items: list[dict[str, Any]] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return items
            try:
                items.append(self._queue.get(timeout=min(0.1, remaining)))
            except queue.Empty:
                continue

    def wait_for_type(
        self,
        event_type: str,
        *,
        timeout: float = 4.0,
        quiet_after: float = 0.5,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        deadline = time.monotonic() + timeout
        received: list[dict[str, Any]] = []
        matched: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                frame = self._queue.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
            received.append(frame)
            if _frame_type(frame) == event_type:
                matched = frame
                break
        if matched is None:
            raise AssertionError(
                f"Did not receive {event_type!r} within {timeout}s; "
                f"received={[(_frame_type(f), f['data']) for f in received]}"
            )
        if quiet_after > 0:
            received.extend(self.collect_for(quiet_after))
        return matched, received


def _frame_type(frame: dict[str, Any]) -> str:
    data = frame.get("data")
    if isinstance(data, dict) and isinstance(data.get("type"), str):
        return data["type"]
    return str(frame.get("sse_event") or "")


def _frame_payload(frame: dict[str, Any]) -> dict[str, Any]:
    data = frame.get("data")
    if isinstance(data, dict) and isinstance(data.get("payload"), dict):
        return data["payload"]
    return {}


def _assert_no_sensitive_content(frames: list[dict[str, Any]], token: str) -> None:
    for frame in frames:
        blob = json.dumps(frame.get("data"), sort_keys=True).lower()
        assert token.lower() not in blob, f"Server auth token leaked in SSE frame: {frame}"
        for marker in SENSITIVE_MARKERS:
            assert marker not in blob, f"Sensitive marker {marker!r} in SSE frame: {frame}"


def _filter_sig(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [f for f in frames if _frame_type(f) not in {"server.heartbeat", "stream.live"}]


def run_api_contract_suite(root: Path) -> dict[str, Any]:
    """Run all hosted API + GET /v1/events SSE contract assertions."""
    fake_a = FakeOpenAIServer("fake-a", "proof-model-a")
    fake_b = FakeOpenAIServer("fake-b", "proof-model-b")
    server = ClioServer(root, name="api-contract")
    fake_a.start()
    fake_b.start()
    reader: GlobalSseReader | None = None
    try:
        server.start()
        client = httpx.Client(base_url=server.url, headers=server.headers(v3=True), timeout=20.0)
        try:
            ws_resp = client.get("/v1/workspaces")
            assert ws_resp.status_code == 200, ws_resp.text
            workspaces = ws_resp.json().get("workspaces") or []
            assert len(workspaces) >= 1, f"Expected an active workspace, got {ws_resp.text}"
            active_workspace_id = workspaces[0]["id"]

            sess_resp = client.get("/v1/sessions")
            assert sess_resp.status_code == 200, sess_resp.text
            assert (sess_resp.json().get("sessions") or []) == []

            reader = GlobalSseReader(server)
            reader.start()
            preamble = reader.drain()
            assert any(_frame_type(f) == "stream.live" for f in preamble), preamble

            # 1. External POST /v1/providers/servers while mounted with zero sessions.
            t0 = time.monotonic()
            add_resp = client.post(
                "/v1/providers/servers",
                json={"address": fake_a.base_url, "label": "Proof Local A"},
            )
            assert add_resp.status_code == 200, add_resp.text
            server_a_id = add_resp.json()["id"]
            assert server_a_id == "server-proof-local-a", add_resp.json()

            inv_frame, batch_add = reader.wait_for_type("provider_catalog.invalidated", timeout=3.0)
            add_latency_ms = round((inv_frame["received_at"] - t0) * 1000.0, 1)
            batch_add_sig = _filter_sig(batch_add)
            _assert_no_sensitive_content(batch_add_sig, server.token)
            inv_types = [_frame_type(f) for f in batch_add_sig]
            assert inv_types.count("provider_catalog.invalidated") == 1, batch_add_sig
            assert "lm.provider.changed" not in inv_types, batch_add_sig
            assert _frame_payload(inv_frame) == {
                "reason": "server_added",
                "provider_id": server_a_id,
            }, inv_frame
            assert inv_frame["data"].get("entity_id") == server_a_id, inv_frame

            # Immediate GET /v1/provider-catalog returns newly probed models directly.
            cat_resp = client.get("/v1/provider-catalog")
            assert cat_resp.status_code == 200, cat_resp.text
            cat_providers = cat_resp.json().get("providers") or []
            entry_a = next((p for p in cat_providers if p.get("id") == server_a_id), None)
            assert entry_a is not None, f"Missing {server_a_id} in catalog"
            assert entry_a.get("checking") is not True, entry_a
            assert "proof-model-a" in [
                m.get("model_id") or m.get("id") for m in (entry_a.get("models") or [])
            ], entry_a
            reader.collect_for(0.4)

            # 2. PATCH /v1/session-defaults selecting new provider/model (still zero sessions).
            t1 = time.monotonic()
            patch_resp = client.patch(
                "/v1/session-defaults",
                json={"provider_id": server_a_id, "model_id": "proof-model-a"},
            )
            assert patch_resp.status_code == 200, patch_resp.text
            def_frame, batch_patch = reader.wait_for_type("session_defaults.updated", timeout=3.0)
            defaults_latency_ms = round((def_frame["received_at"] - t1) * 1000.0, 1)
            batch_patch_sig = _filter_sig(batch_patch)
            _assert_no_sensitive_content(batch_patch_sig, server.token)
            assert [_frame_type(f) for f in batch_patch_sig] == ["session_defaults.updated"], (
                batch_patch_sig
            )
            assert _frame_payload(def_frame) == {"changed_fields": ["model_id", "provider_id"]}, (
                def_frame
            )
            assert (client.get("/v1/sessions").json().get("sessions") or []) == []

            # 3. No-op updates emit ZERO events.
            assert (
                client.patch(
                    "/v1/session-defaults",
                    json={"provider_id": server_a_id, "model_id": "proof-model-a"},
                ).status_code
                == 200
            )
            assert client.patch("/v1/session-defaults", json={}).status_code == 200
            assert client.patch("/v1/session-defaults", json={"effort": None}).status_code == 200
            assert (
                client.patch(
                    f"/v1/providers/servers/{server_a_id}",
                    json={"address": fake_a.base_url, "label": "Proof Local A"},
                ).status_code
                == 200
            )
            noop_events = _filter_sig(reader.collect_for(1.2))
            assert noop_events == [], f"No-op updates emitted SSE events: {noop_events}"

            # 4. Failed / rejected updates emit ZERO events.
            assert (
                client.patch("/v1/session-defaults", json={"provider_id": server_a_id}).status_code
                == 422
            )
            assert (
                client.post(
                    "/v1/providers/servers",
                    json={"address": "ftp://bad.invalid", "label": "Bad"},
                ).status_code
                == 422
            )
            assert (
                client.patch(
                    "/v1/providers/servers/nonexistent-server-id", json={"label": "Nope"}
                ).status_code
                == 404
            )
            assert client.delete("/v1/providers/servers/nonexistent-server-id").status_code == 404
            failed_events = _filter_sig(reader.collect_for(1.2))
            assert failed_events == [], f"Failed updates emitted SSE events: {failed_events}"

            # 5a. Real PATCH /v1/providers/servers/{id} -> server_updated, no lm.provider.changed.
            assert (
                client.patch(
                    f"/v1/providers/servers/{server_a_id}",
                    json={"label": "Proof Local A Renamed"},
                ).status_code
                == 200
            )
            upd_frame, batch_upd = reader.wait_for_type("provider_catalog.invalidated", timeout=3.0)
            batch_upd_sig = _filter_sig(batch_upd)
            _assert_no_sensitive_content(batch_upd_sig, server.token)
            assert [_frame_type(f) for f in batch_upd_sig] == ["provider_catalog.invalidated"], (
                batch_upd_sig
            )
            assert _frame_payload(upd_frame) == {
                "reason": "server_updated",
                "provider_id": server_a_id,
            }, upd_frame

            # 5b. PUT /v1/providers/lm -> lm.provider.changed on /v1/events, no duplicate session_defaults.updated.
            bind_resp = client.put(
                "/v1/providers/lm",
                json={
                    "provider": "openai",
                    "provider_id": server_a_id,
                    "model": "proof-model-a",
                    "api_base": fake_a.base_url,
                },
            )
            assert bind_resp.status_code == 200, bind_resp.text
            lm_frame, batch_lm = reader.wait_for_type("lm.provider.changed", timeout=3.0)
            batch_lm_sig = _filter_sig(batch_lm)
            _assert_no_sensitive_content(batch_lm_sig, server.token)
            assert "session_defaults.updated" not in [_frame_type(f) for f in batch_lm_sig], (
                batch_lm_sig
            )

            # 5c. follow_binding on bound server move -> lm.provider.changed only, no duplicate catalog invalidation.
            move_resp = client.patch(
                f"/v1/providers/servers/{server_a_id}",
                json={"address": fake_b.base_url},
            )
            assert move_resp.status_code == 200, move_resp.text
            assert (move_resp.json().get("binding") or {}).get("followed") is True, move_resp.json()
            _, batch_move = reader.wait_for_type("lm.provider.changed", timeout=3.0)
            batch_move_sig = _filter_sig(batch_move)
            _assert_no_sensitive_content(batch_move_sig, server.token)
            assert "provider_catalog.invalidated" not in [_frame_type(f) for f in batch_move_sig], (
                batch_move_sig
            )

            # 5d. Unbound custom server add + DELETE -> server_removed, dropped from catalog immediately.
            add_b = client.post(
                "/v1/providers/servers",
                json={"address": fake_b.base_url, "label": "Proof Local B"},
            )
            assert add_b.status_code == 200, add_b.text
            server_b_id = add_b.json()["id"]
            reader.wait_for_type("provider_catalog.invalidated", timeout=3.0)

            del_b = client.delete(f"/v1/providers/servers/{server_b_id}")
            assert del_b.status_code == 200, del_b.text
            del_frame, batch_del = reader.wait_for_type("provider_catalog.invalidated", timeout=3.0)
            batch_del_sig = _filter_sig(batch_del)
            _assert_no_sensitive_content(batch_del_sig, server.token)
            assert [_frame_type(f) for f in batch_del_sig] == ["provider_catalog.invalidated"], (
                batch_del_sig
            )
            assert _frame_payload(del_frame) == {
                "reason": "server_removed",
                "provider_id": server_b_id,
            }, del_frame

            cat_after_del = client.get("/v1/provider-catalog").json().get("providers") or []
            assert all(p.get("id") != server_b_id for p in cat_after_del)

            return {
                "passed": True,
                "active_workspace_id": active_workspace_id,
                "sessions_before_and_after_defaults": 0,
                "post_server_sse_latency_ms": add_latency_ms,
                "patch_defaults_sse_latency_ms": defaults_latency_ms,
                "post_server_event": inv_frame["data"],
                "patch_defaults_event": def_frame["data"],
                "patch_server_event": upd_frame["data"],
                "delete_server_event": del_frame["data"],
                "lm_provider_changed_seen_on_global_events": _frame_type(lm_frame)
                == "lm.provider.changed",
                "noop_event_count": len(noop_events),
                "failed_event_count": len(failed_events),
                "follow_binding_suppressed_duplicate_catalog_invalidation": True,
                "catalog_immediately_served_new_server_models": True,
                "catalog_immediately_dropped_removed_server": True,
            }
        finally:
            client.close()
    finally:
        if reader is not None:
            reader.stop()
        server.stop()
        fake_a.stop()
        fake_b.stop()


COMPOSER_INPUT_SEL = '[data-slot="clio-composer"] [data-slot="input-group-control"]'
PICKER_TRIGGER_SEL = '[data-slot="clio-composer"] [data-tour="model-picker"]'
SUBMIT_BTN_SEL = '[data-slot="clio-composer"] button[type="submit"]'


def _composer_text(composer: Any) -> str:
    return (composer.inner_text() or "").strip()


def _composer_set_text(page: Any, composer: Any, text: str) -> None:
    composer.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    if text:
        page.keyboard.insert_text(text)


def _composer_is_focused(page: Any) -> bool:
    return bool(
        page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                return Boolean(el && (el === document.activeElement || el.contains(document.activeElement)));
            }""",
            COMPOSER_INPUT_SEL,
        )
    )


def _open_draft_page(page: Any, server: ClioServer, workspace_id: str, query: str = "") -> None:
    target = f"{server.url}/workspaces/{workspace_id}/new{query}"
    page.goto(target, wait_until="domcontentloaded", timeout=30_000)
    endpoint = page.locator("#endpoint")
    composer = page.locator(COMPOSER_INPUT_SEL).first
    endpoint.or_(composer).first.wait_for(timeout=45_000)
    if endpoint.is_visible():
        endpoint.fill(server.url)
        if page.locator("#token").is_visible():
            page.locator("#token").fill(server.token)
        if page.locator("#service-name").is_visible():
            page.locator("#service-name").fill("CLIO")
        page.get_by_role("button", name="Connect", exact=True).click()
        endpoint.wait_for(state="hidden", timeout=20_000)
        page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        composer.wait_for(state="visible", timeout=30_000)
    page.wait_for_timeout(800)


def _wait_picker_contains(page: Any, expected: str, *, timeout_s: float = 4.0) -> float:
    picker = page.locator(PICKER_TRIGGER_SEL).first
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    last_text = ""
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            last_text = (picker.inner_text() or "").strip()
            if expected.lower() in last_text.lower():
                return round((time.monotonic() - t0) * 1000.0, 1)
        page.wait_for_timeout(50)
    raise AssertionError(
        f"Model picker did not contain {expected!r} within {timeout_s}s; last_text={last_text!r}"
    )


def _wait_picker_unavailable_or_cleared(
    page: Any, model_id: str, *, timeout_s: float = 4.0
) -> tuple[float, str]:
    picker = page.locator(PICKER_TRIGGER_SEL).first
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    last_text = ""
    while time.monotonic() < deadline:
        with contextlib.suppress(Exception):
            last_text = (picker.inner_text() or "").strip()
            low = last_text.lower()
            if "unavailable" in low or "choose a model" in low or model_id.lower() not in low:
                return round((time.monotonic() - t0) * 1000.0, 1), last_text
        page.wait_for_timeout(50)
    raise AssertionError(
        f"Model picker still showed ready {model_id!r} after {timeout_s}s; last_text={last_text!r}"
    )


def _wait_draft_settled(
    page: Any,
    resp_log: list[tuple[float, str, int]],
    *,
    since: float,
    timeout_s: float = 25.0,
) -> None:
    required = {
        "/v1/events",
        "/v1/session-defaults",
        "/v1/provider-catalog",
        "/v1/providers/lm",
    }
    deadline = time.monotonic() + timeout_s
    seen: set[str] = set()
    while time.monotonic() < deadline:
        seen = {p for ts, p, st in resp_log if ts >= since and st == 200}
        if required.issubset(seen):
            page.wait_for_timeout(350)
            return
        page.wait_for_timeout(100)
    missing = sorted(required - seen)
    raise AssertionError(
        f"Mounted draft initial queries did not settle within {timeout_s}s; missing={missing}"
    )


def _select_composer_model(page: Any, provider_label: str, target_model_id: str) -> None:
    picker = page.locator(PICKER_TRIGGER_SEL).first
    picker.wait_for(state="visible", timeout=15_000)
    picker.click()
    popover = page.locator('[data-slot="model-picker"]').first
    popover.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(300)
    search_input = popover.locator('[data-slot="cascader-input"]').first
    if search_input.count() > 0 and search_input.is_visible():
        search_input.fill(target_model_id)
        page.wait_for_timeout(300)
    else:
        provider_row = popover.get_by_text(provider_label, exact=False).first
        if provider_row.count() > 0 and provider_row.is_visible():
            provider_row.click()
            page.wait_for_timeout(400)
    option = popover.get_by_text(target_model_id, exact=False).first
    option.wait_for(state="visible", timeout=10_000)
    option.click()
    with contextlib.suppress(Exception):
        popover.wait_for(state="hidden", timeout=10_000)
    page.wait_for_timeout(400)


def _wait_assistant_reply(
    api: httpx.Client,
    *,
    expected_substring: str,
    timeout_s: float = 35.0,
) -> tuple[str, list[dict[str, Any]]]:
    deadline = time.monotonic() + timeout_s
    last_state: Any = None
    while time.monotonic() < deadline:
        sessions = api.get("/v1/sessions").json().get("sessions") or []
        for sess in sessions:
            sid = sess["id"]
            msgs = api.get(f"/v1/sessions/{sid}/messages").json().get("messages") or []
            for msg in msgs:
                if msg.get("role") != "assistant":
                    continue
                blocks = msg.get("blocks") or msg.get("parts") or []
                text = "".join(
                    str(b.get("text", ""))
                    for b in blocks
                    if isinstance(b, dict) and b.get("type") == "text"
                )
                last_state = (sid, sess.get("state"), text[:200])
                if expected_substring in text:
                    return sid, msgs
        time.sleep(0.3)
    raise AssertionError(
        f"Did not observe assistant reply containing {expected_substring!r} within {timeout_s}s; "
        f"last={last_state!r}"
    )


def run_paired_ui_suite(root: Path, web_dist: Path, shots_dir: Path) -> dict[str, Any]:
    """Run all 6 paired hosted Windows Playwright Web UI scenarios."""
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    shots_dir.mkdir(parents=True, exist_ok=True)
    fake_a = FakeOpenAIServer("fake-a", "proof-model-a")
    fake_b = FakeOpenAIServer("fake-b", "proof-model-b")
    fake_c = FakeOpenAIServer("fake-c", "proof-model-c")
    fake_a.start()
    fake_b.start()
    fake_c.start()

    results: dict[str, Any] = {}
    try:
        server1 = ClioServer(root, name="paired-ui-main", web_dist=web_dist)
        try:
            server1.start()
            api1 = httpx.Client(
                base_url=server1.url, headers=server1.headers(v3=True), timeout=20.0
            )
            try:
                ws1 = (api1.get("/v1/workspaces").json().get("workspaces") or [])[0]["id"]
                assert (api1.get("/v1/sessions").json().get("sessions") or []) == []

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 800},
                        locale="en-US",
                        service_workers="block",
                    )
                    page = context.new_page()
                    req_log: list[tuple[float, str, str]] = []
                    resp_log: list[tuple[float, str, int]] = []
                    page_errors: list[str] = []
                    page.on(
                        "request",
                        lambda r: (
                            req_log.append((time.monotonic(), r.method, urlsplit(r.url).path))
                            if urlsplit(r.url).path.startswith("/v1/")
                            else None
                        ),
                    )
                    page.on(
                        "response",
                        lambda r: (
                            resp_log.append((time.monotonic(), urlsplit(r.url).path, r.status))
                            if urlsplit(r.url).path.startswith("/v1/")
                            else None
                        ),
                    )
                    page.on("pageerror", lambda err: page_errors.append(str(err)))

                    try:
                        t_mount = time.monotonic()
                        _open_draft_page(page, server1, ws1)
                        _wait_draft_settled(page, resp_log, since=t_mount)

                        # --- UI-1a: No-provider mounted draft refusal preserves draft text & focus ---
                        picker = page.locator(PICKER_TRIGGER_SEL).first
                        picker.wait_for(state="visible", timeout=15_000)
                        initial_picker_text = (picker.inner_text() or "").strip()
                        assert "choose a model" in initial_picker_text.lower(), (
                            f"Expected 'Choose a model' with no providers, got {initial_picker_text!r}"
                        )

                        composer = page.locator(COMPOSER_INPUT_SEL).first
                        submit_btn = page.locator(SUBMIT_BTN_SEL).first
                        refusal_draft = "plain text send while no provider is configured"
                        _composer_set_text(page, composer, refusal_draft)
                        page.wait_for_timeout(300)
                        assert submit_btn.is_disabled() is False, (
                            "Send button should not be blanket-disabled with no provider"
                        )
                        # Keyboard Enter submit must refuse cleanly while preserving both
                        # draft text and input focus inside the composer.
                        page.keyboard.press("Enter")
                        page.wait_for_timeout(500)
                        assert _composer_text(composer) == refusal_draft, (
                            f"Draft text lost on Enter no-provider refusal: {_composer_text(composer)!r}"
                        )
                        focused_in_composer = _composer_is_focused(page)
                        assert focused_in_composer is True, (
                            "Input focus not preserved on Enter no-provider refusal"
                        )
                        # Clicking the Send button must also refuse cleanly without creating a
                        # session, preserving draft text and keeping focus inside the composer.
                        submit_btn.click()
                        page.wait_for_timeout(500)
                        after_refusal_val = _composer_text(composer)
                        assert after_refusal_val == refusal_draft, (
                            f"Draft text lost on no-provider refusal: {after_refusal_val!r}"
                        )
                        body_after_refusal = (page.locator("body").inner_text() or "").lower()
                        assert "sends when connected" not in body_after_refusal, (
                            "Send was held ('Sends when connected') instead of refused on settled draft"
                        )
                        focused_in_composer_box = bool(
                            page.evaluate(
                                """() => {
                                    const box = document.querySelector('[data-slot="clio-composer"]');
                                    return Boolean(box && box.contains(document.activeElement));
                                }"""
                            )
                        )
                        assert focused_in_composer_box is True, (
                            "Focus escaped composer on Send button no-provider refusal"
                        )
                        assert (
                            api1.get("/v1/sessions?kinds=conversation,branch")
                            .json()
                            .get("sessions")
                            or []
                        ) == [], "No-provider refusal unexpectedly created a session"

                        # --- UI-1b: Model-free slash command (/help) runs on mounted draft without provider ---
                        _composer_set_text(page, composer, "/help")
                        page.wait_for_timeout(400)
                        submit_btn.click()
                        page.wait_for_timeout(2000)
                        help_sessions = (
                            api1.get("/v1/sessions?kinds=conversation,branch")
                            .json()
                            .get("sessions")
                            or []
                        )
                        help_url = page.url
                        body_text_help = (page.locator("body").inner_text() or "").lower()
                        help_ran = (
                            "/sessions/" in help_url
                            or len(help_sessions) > 0
                            or "commands" in body_text_help
                            or (
                                composer.count() > 0
                                and composer.is_visible()
                                and _composer_text(composer) == ""
                            )
                        )
                        assert help_ran, (
                            f"Model-free /help did not run on mounted draft without provider; "
                            f"url={help_url!r} sessions={len(help_sessions)}"
                        )
                        page.keyboard.press("Escape")
                        for s in help_sessions:
                            api1.delete(f"/v1/sessions/{s['id']}")
                        t_reopen = time.monotonic()
                        _open_draft_page(page, server1, ws1)
                        _wait_draft_settled(page, resp_log, since=t_reopen)
                        results["ui_1_no_provider_and_help"] = {
                            "passed": True,
                            "initial_picker_text": initial_picker_text,
                            "send_not_blanket_disabled": True,
                            "refusal_preserved_draft_text": True,
                            "refusal_preserved_focus": focused_in_composer,
                            "help_command_ran_without_provider": help_ran,
                            "help_url": help_url,
                        }

                        # --- UI-2: Core 51681712160 repro — mounted draft updates live (<2s, no reload, text/focus preserved) ---
                        picker = page.locator(PICKER_TRIGGER_SEL).first
                        assert "choose a model" in (picker.inner_text() or "").lower()
                        composer = page.locator(COMPOSER_INPUT_SEL).first
                        preserved_draft = "draft typed before external provider creation"
                        _composer_set_text(page, composer, preserved_draft)
                        page.wait_for_timeout(300)
                        page.screenshot(path=str(shots_dir / "01-draft-before-choose-model.png"))

                        nav_entries_before = page.evaluate(
                            "() => performance.getEntriesByType('navigation').length"
                        )
                        t_ext = time.monotonic()
                        r_add_a = api1.post(
                            "/v1/providers/servers",
                            json={"address": fake_a.base_url, "label": "Proof Local A"},
                        )
                        t_after_post = time.monotonic()
                        assert r_add_a.status_code == 200, r_add_a.text
                        srv_a = r_add_a.json()["id"]
                        r_def_a = api1.patch(
                            "/v1/session-defaults",
                            json={"provider_id": srv_a, "model_id": "proof-model-a"},
                        )
                        t_after_patch = time.monotonic()
                        assert r_def_a.status_code == 200, r_def_a.text
                        post_server_ms = round((t_after_post - t_ext) * 1000.0, 1)
                        patch_defaults_ms = round((t_after_patch - t_after_post) * 1000.0, 1)
                        api_mutation_ms = round((t_after_patch - t_ext) * 1000.0, 1)

                        ui_after_patch_ms = _wait_picker_contains(
                            page, "proof-model-a", timeout_s=3.5
                        )
                        total_e2e_ms = round((time.monotonic() - t_ext) * 1000.0, 1)
                        page.screenshot(path=str(shots_dir / "02-draft-after-live-update.png"))
                        assert ui_after_patch_ms < 2000.0, (
                            f"Draft live update too slow after PATCH: {ui_after_patch_ms}ms "
                            f"(post_server_ms={post_server_ms}ms, "
                            f"patch_defaults_ms={patch_defaults_ms}ms, "
                            f"total_e2e_ms={total_e2e_ms}ms)"
                        )
                        assert total_e2e_ms < 2500.0, (
                            f"End-to-end POST->PATCH->picker latency regressed: "
                            f"total_e2e_ms={total_e2e_ms}ms "
                            f"(post_server_ms={post_server_ms}ms, "
                            f"patch_defaults_ms={patch_defaults_ms}ms, "
                            f"ui_after_patch_ms={ui_after_patch_ms}ms)"
                        )
                        assert _composer_text(composer) == preserved_draft, (
                            "Draft text lost on live update"
                        )
                        assert _composer_is_focused(page) is True, "Focus lost on live update"
                        assert (
                            page.evaluate("() => performance.getEntriesByType('navigation').length")
                            == nav_entries_before
                        )
                        assert (
                            api1.get("/v1/sessions?kinds=conversation,branch")
                            .json()
                            .get("sessions")
                            or []
                        ) == []

                        # No-op + failed updates must trigger ZERO extra refetches on the mounted UI.
                        page.wait_for_timeout(600)
                        marker = time.monotonic()
                        assert (
                            api1.patch(
                                "/v1/session-defaults",
                                json={"provider_id": srv_a, "model_id": "proof-model-a"},
                            ).status_code
                            == 200
                        )
                        assert api1.patch("/v1/session-defaults", json={}).status_code == 200
                        assert (
                            api1.patch(
                                "/v1/session-defaults", json={"provider_id": srv_a}
                            ).status_code
                            == 422
                        )
                        assert (
                            api1.patch(
                                f"/v1/providers/servers/{srv_a}",
                                json={"address": fake_a.base_url, "label": "Proof Local A"},
                            ).status_code
                            == 200
                        )
                        page.wait_for_timeout(1500)
                        spurious = [
                            (m, p)
                            for ts, m, p in req_log
                            if ts >= marker
                            and p
                            in {
                                "/v1/session-defaults",
                                "/v1/provider-catalog",
                                "/v1/providers/servers",
                            }
                        ]
                        assert spurious == [], (
                            f"No-op/failed updates triggered UI refetches: {spurious}"
                        )
                        results["ui_2_live_draft_update_and_noop_silence"] = {
                            "passed": True,
                            "post_server_ms": post_server_ms,
                            "patch_defaults_ms": patch_defaults_ms,
                            "api_mutation_ms": api_mutation_ms,
                            "ui_after_patch_ms": ui_after_patch_ms,
                            "total_e2e_ms": total_e2e_ms,
                            "reload_performed": False,
                            "draft_text_preserved": True,
                            "focus_preserved": True,
                            "spurious_refetches_on_noop_or_failed": spurious,
                        }

                        # --- UI-3: External PATCH defaults A->B, PUT /v1/providers/lm, DELETE server ---
                        t_add_b = time.monotonic()
                        r_add_b = api1.post(
                            "/v1/providers/servers",
                            json={"address": fake_b.base_url, "label": "Proof Local B"},
                        )
                        post_server_b_ms = round((time.monotonic() - t_add_b) * 1000.0, 1)
                        assert r_add_b.status_code == 200, r_add_b.text
                        srv_b = r_add_b.json()["id"]
                        assert (
                            api1.patch(
                                "/v1/session-defaults",
                                json={"provider_id": srv_b, "model_id": "proof-model-b"},
                            ).status_code
                            == 200
                        )
                        a_to_b_ms = _wait_picker_contains(page, "proof-model-b", timeout_s=3.5)

                        assert (
                            api1.put(
                                "/v1/providers/lm",
                                json={
                                    "provider": "openai",
                                    "provider_id": srv_a,
                                    "model": "proof-model-a",
                                    "api_base": fake_a.base_url,
                                },
                            ).status_code
                            == 200
                        )
                        put_lm_ms = _wait_picker_contains(page, "proof-model-a", timeout_s=3.5)

                        assert (
                            api1.patch(
                                "/v1/session-defaults",
                                json={"provider_id": srv_b, "model_id": "proof-model-b"},
                            ).status_code
                            == 200
                        )
                        _wait_picker_contains(page, "proof-model-b", timeout_s=3.5)
                        assert api1.delete(f"/v1/providers/servers/{srv_b}").status_code == 200
                        del_update_ms, del_picker_text = _wait_picker_unavailable_or_cleared(
                            page, "proof-model-b", timeout_s=4.0
                        )
                        results["ui_3_external_mutations_update_draft"] = {
                            "passed": True,
                            "post_server_b_ms": post_server_b_ms,
                            "patch_defaults_a_to_b_ms": a_to_b_ms,
                            "put_lm_to_a_ms": put_lm_ms,
                            "delete_server_b_ms": del_update_ms,
                            "picker_after_delete_server_b": del_picker_text,
                        }

                        # --- UI-4: Explicit user model pick survives external PATCH /v1/session-defaults & sends with explicit model ---
                        r_add_b2 = api1.post(
                            "/v1/providers/servers",
                            json={"address": fake_b.base_url, "label": "Proof Local B"},
                        )
                        assert r_add_b2.status_code == 200, r_add_b2.text
                        r_add_c = api1.post(
                            "/v1/providers/servers",
                            json={"address": fake_c.base_url, "label": "Proof Local C"},
                        )
                        assert r_add_c.status_code == 200, r_add_c.text
                        srv_c = r_add_c.json()["id"]
                        page.wait_for_timeout(600)

                        _select_composer_model(page, "Proof Local B", "proof-model-b")
                        _wait_picker_contains(page, "proof-model-b", timeout_s=3.0)

                        assert (
                            api1.patch(
                                "/v1/session-defaults",
                                json={"provider_id": srv_c, "model_id": "proof-model-c"},
                            ).status_code
                            == 200
                        )
                        page.wait_for_timeout(1500)
                        picker_after_ext = (picker.inner_text() or "").strip()
                        assert "proof-model-b" in picker_after_ext.lower(), (
                            f"Explicit draft pick did not survive external defaults PATCH: {picker_after_ext!r}"
                        )

                        c_calls_before = len(fake_c.chat_requests)
                        b_calls_before = len(fake_b.chat_requests)
                        _composer_set_text(page, composer, "explicit pick routing check")
                        page.locator(SUBMIT_BTN_SEL).first.click()
                        sid_explicit, _ = _wait_assistant_reply(
                            api1, expected_substring="SCRIPTED_REPLY[fake-b/proof-model-b"
                        )
                        assert len(fake_b.chat_requests) > b_calls_before
                        assert len(fake_c.chat_requests) == c_calls_before
                        results["ui_4_explicit_pick_survives_and_sends"] = {
                            "passed": True,
                            "picker_after_external_defaults_change": picker_after_ext,
                            "session_id": sid_explicit,
                            "routed_to_explicit_model": "proof-model-b",
                            "fake_c_calls_delta": len(fake_c.chat_requests) - c_calls_before,
                        }

                        # --- UI-6: Wide locale (?locale=el) at 1280x800 and 390x844 ---
                        locale_checks: dict[str, Any] = {}
                        for label, width, height in (("1280", 1280, 800), ("390", 390, 844)):
                            page.set_viewport_size({"width": width, "height": height})
                            _open_draft_page(page, server1, ws1, query="?locale=el")
                            page.wait_for_timeout(800)
                            overflow = page.evaluate(
                                """() => ({
                                    scrollWidth: document.documentElement.scrollWidth,
                                    clientWidth: document.documentElement.clientWidth,
                                    lang: document.documentElement.lang || '',
                                })"""
                            )
                            shot = shots_dir / f"03-locale-el-{label}.png"
                            page.screenshot(path=str(shot))
                            assert overflow["scrollWidth"] <= overflow["clientWidth"] + 2, (
                                f"Horizontal overflow at ?locale=el {width}x{height}: {overflow}"
                            )
                            locale_checks[label] = {**overflow, "screenshot": str(shot)}
                        results["ui_6_locale_el"] = {"passed": True, "viewports": locale_checks}
                        results["page_errors_server1"] = page_errors
                        assert page_errors == [], f"Uncaught page errors: {page_errors}"
                    except Exception:
                        with contextlib.suppress(Exception):
                            page.screenshot(path=str(shots_dir / "failure-server1.png"))
                        raise
                    finally:
                        browser.close()
            finally:
                api1.close()
        finally:
            server1.stop()

        # ---- Server 2: UI-5 — Immediate Send right after external PATCH /v1/session-defaults (zero sleep!)
        server2 = ClioServer(root, name="paired-ui-immediate-send", web_dist=web_dist)
        try:
            server2.start()
            api2 = httpx.Client(
                base_url=server2.url, headers=server2.headers(v3=True), timeout=20.0
            )
            try:
                ws2 = (api2.get("/v1/workspaces").json().get("workspaces") or [])[0]["id"]
                assert (api2.get("/v1/sessions").json().get("sessions") or []) == []
                a_calls_before = len(fake_a.chat_requests)

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 800},
                        locale="en-US",
                        service_workers="block",
                    )
                    page = context.new_page()
                    resp_log_2: list[tuple[float, str, int]] = []
                    page_errors_2: list[str] = []
                    page.on(
                        "response",
                        lambda r: (
                            resp_log_2.append((time.monotonic(), urlsplit(r.url).path, r.status))
                            if urlsplit(r.url).path.startswith("/v1/")
                            else None
                        ),
                    )
                    page.on("pageerror", lambda err: page_errors_2.append(str(err)))

                    try:
                        t_mount2 = time.monotonic()
                        _open_draft_page(page, server2, ws2)
                        _wait_draft_settled(page, resp_log_2, since=t_mount2)
                        picker2 = page.locator(PICKER_TRIGGER_SEL).first
                        assert "choose a model" in (picker2.inner_text() or "").lower()
                        composer2 = page.locator(COMPOSER_INPUT_SEL).first
                        submit2 = page.locator(SUBMIT_BTN_SEL).first
                        _composer_set_text(
                            page, composer2, "immediate send right after external defaults"
                        )

                        # External POST server + PATCH defaults, then IMMEDIATELY click Send (no wait!).
                        r_add2 = api2.post(
                            "/v1/providers/servers",
                            json={"address": fake_a.base_url, "label": "Proof Local A"},
                        )
                        assert r_add2.status_code == 200, r_add2.text
                        srv_a2 = r_add2.json()["id"]
                        r_def2 = api2.patch(
                            "/v1/session-defaults",
                            json={"provider_id": srv_a2, "model_id": "proof-model-a"},
                        )
                        assert r_def2.status_code == 200, r_def2.text
                        submit2.click()

                        sid_imm, _ = _wait_assistant_reply(
                            api2, expected_substring="SCRIPTED_REPLY[fake-a/proof-model-a"
                        )
                        page.wait_for_timeout(600)
                        page.screenshot(path=str(shots_dir / "04-immediate-send-reply.png"))
                        assert len(fake_a.chat_requests) > a_calls_before
                        assert page_errors_2 == [], f"Uncaught page errors: {page_errors_2}"
                        results["ui_5_immediate_send_after_external_defaults"] = {
                            "passed": True,
                            "session_id": sid_imm,
                            "fake_a_calls_delta": len(fake_a.chat_requests) - a_calls_before,
                        }
                    except Exception:
                        with contextlib.suppress(Exception):
                            page.screenshot(path=str(shots_dir / "failure-server2.png"))
                        raise
                    finally:
                        browser.close()
            finally:
                api2.close()
        finally:
            server2.stop()

        results["passed"] = True
        return results
    finally:
        fake_a.stop()
        fake_b.stop()
        fake_c.stop()


def _write_startup_config(
    home: Path,
    *,
    lm: dict[str, Any] | None = None,
    servers: list[dict[str, Any]] | None = None,
    models: dict[str, Any] | None = None,
) -> Path:
    cfg_path = home / "config" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {}
    if lm is not None:
        doc["lm"] = lm
    if servers is not None:
        doc["providers"] = {"servers": servers}
    if models is not None:
        doc["models"] = models
    cfg_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return cfg_path


def _write_startup_session_defaults(home: Path, payload: dict[str, Any]) -> Path:
    path = home / "state" / "server" / "session-defaults.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _ui_verify_draft_model_and_send(
    server: ClioServer,
    api: httpx.Client,
    *,
    expected_model: str,
    prompt_text: str,
    expected_reply: str,
    shot_path: Path | None = None,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    ws_id = (api.get("/v1/workspaces").json().get("workspaces") or [])[0]["id"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="en-US",
            service_workers="block",
        )
        page = context.new_page()
        resp_log: list[tuple[float, str, int]] = []
        page_errors: list[str] = []
        page.on(
            "response",
            lambda r: (
                resp_log.append((time.monotonic(), urlsplit(r.url).path, r.status))
                if urlsplit(r.url).path.startswith("/v1/")
                else None
            ),
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            t0 = time.monotonic()
            _open_draft_page(page, server, ws_id)
            _wait_draft_settled(page, resp_log, since=t0)
            picker_ms = _wait_picker_contains(page, expected_model, timeout_s=5.0)
            composer = page.locator(COMPOSER_INPUT_SEL).first
            submit = page.locator(SUBMIT_BTN_SEL).first
            _composer_set_text(page, composer, prompt_text)
            submit.click()
            sid, _ = _wait_assistant_reply(api, expected_substring=expected_reply)
            if shot_path is not None:
                page.wait_for_timeout(400)
                page.screenshot(path=str(shot_path))
            assert page_errors == [], f"Uncaught page errors: {page_errors}"
            return {
                "picker_resolved_ms": picker_ms,
                "session_id": sid,
                "expected_model": expected_model,
            }
        finally:
            browser.close()


def run_startup_defaults_suite(
    root: Path, web_dist: Path | None, shots_dir: Path
) -> dict[str, Any]:
    """Verify --no-agent startup model-default persistence, surfacing, clear, and guardrails."""
    shots_dir.mkdir(parents=True, exist_ok=True)
    fake_lm = FakeOpenAIServer(
        "startup-lm",
        "clio-scripted-a",
        extra_models=["clio-scripted-b"],
    )
    fake_lm.start()
    dead_port = _free_port()
    lm_server_entry = [
        {
            "id": "lm_studio",
            "preset_id": "lm_studio",
            "label": "LM Studio",
            "address": fake_lm.base_url,
        }
    ]
    out: dict[str, Any] = {}
    try:
        # 1. persisted_selection: cold boot, PATCH disk write, warm restart, explicit-beats-config,
        #    and explicit CLIO_SESSIONS_PATH isolation.
        home_persisted = root / "startup-persisted-home"
        _write_startup_config(
            home_persisted,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
        )
        defaults_file = _write_startup_session_defaults(
            home_persisted,
            {"provider_id": "lm_studio", "model_id": "clio-scripted-a"},
        )

        srv_cold = ClioServer(
            root,
            name="startup-persisted-cold",
            home_dir=home_persisted,
            extra_args=["--no-agent"],
        )
        try:
            srv_cold.start()
            with httpx.Client(
                base_url=srv_cold.url, headers=srv_cold.headers(v3=True), timeout=20.0
            ) as api:
                d0 = api.get("/v1/session-defaults").json()
                assert d0["provider_id"] == "lm_studio", d0
                assert d0["model_id"] == "clio-scripted-a", d0
                lm0 = api.get("/v1/providers/lm").json()
                assert lm0["configured"] is False, lm0
                assert lm0["state"] == "idle", lm0
                cap0 = api.get("/v1/capabilities").json()
                assert cap0.get("active_model") is None, cap0

                patch_b = api.patch(
                    "/v1/session-defaults",
                    json={"provider_id": "lm_studio", "model_id": "clio-scripted-b"},
                )
                assert patch_b.status_code == 200, patch_b.text
                disk_after_patch = json.loads(defaults_file.read_text(encoding="utf-8"))
                assert disk_after_patch["model_id"] == "clio-scripted-b", disk_after_patch
        finally:
            srv_cold.stop()

        srv_warm = ClioServer(
            root,
            name="startup-persisted-warm",
            web_dist=web_dist,
            home_dir=home_persisted,
            extra_args=["--no-agent"],
        )
        persisted_ui: dict[str, Any] | None = None
        try:
            srv_warm.start()
            with httpx.Client(
                base_url=srv_warm.url, headers=srv_warm.headers(v3=True), timeout=20.0
            ) as api:
                d1 = api.get("/v1/session-defaults").json()
                assert d1["provider_id"] == "lm_studio", d1
                assert d1["model_id"] == "clio-scripted-b", d1
                cap1 = api.get("/v1/capabilities").json()
                assert cap1.get("active_model") is None, cap1
                if web_dist is not None:
                    persisted_ui = _ui_verify_draft_model_and_send(
                        srv_warm,
                        api,
                        expected_model="clio-scripted-b",
                        prompt_text="persisted warm boot send",
                        expected_reply="SCRIPTED_REPLY[startup-lm/clio-scripted-b",
                        shot_path=shots_dir / "05-startup-persisted-warm-reply.png",
                    )
        finally:
            srv_warm.stop()

        # Explicit CLIO_SESSIONS_PATH isolation must not read or overwrite home defaults.
        isolated_dir = root / "startup-isolated-sessions"
        isolated_dir.mkdir(parents=True, exist_ok=True)
        isolated_sessions = isolated_dir / "custom-sessions.json"
        srv_iso = ClioServer(
            root,
            name="startup-persisted-isolated",
            home_dir=home_persisted,
            extra_args=["--no-agent"],
            extra_env={"CLIO_SESSIONS_PATH": str(isolated_sessions)},
        )
        try:
            srv_iso.start()
            with httpx.Client(
                base_url=srv_iso.url, headers=srv_iso.headers(v3=True), timeout=20.0
            ) as api:
                d_iso = api.get("/v1/session-defaults").json()
                assert d_iso["provider_id"] == "", d_iso
                assert d_iso["model_id"] == "", d_iso
                assert (
                    api.patch(
                        "/v1/session-defaults",
                        json={"provider_id": "lm_studio", "model_id": "clio-scripted-a"},
                    ).status_code
                    == 200
                )
                iso_disk = json.loads(
                    (isolated_dir / "session-defaults.json").read_text(encoding="utf-8")
                )
                assert iso_disk["model_id"] == "clio-scripted-a", iso_disk
                home_disk = json.loads(defaults_file.read_text(encoding="utf-8"))
                assert home_disk["model_id"] == "clio-scripted-b", home_disk
        finally:
            srv_iso.stop()
        out["persisted_selection"] = {
            "passed": True,
            "persisted_across_restart": True,
            "explicit_defaults_overrode_config": True,
            "explicit_sessions_path_isolated": True,
            "ui": persisted_ui,
        }

        # 2. configured_provider_only: config.yaml ONLY, no session-defaults.json, no CLIO_LM_*.
        home_cfg = root / "startup-configured-only-home"
        _write_startup_config(
            home_cfg,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
        )
        assert not (home_cfg / "state" / "server" / "session-defaults.json").exists()
        srv_cfg = ClioServer(
            root,
            name="startup-configured-only",
            web_dist=web_dist,
            home_dir=home_cfg,
            extra_args=["--no-agent"],
        )
        cfg_ui: dict[str, Any] | None = None
        try:
            srv_cfg.start()
            with httpx.Client(
                base_url=srv_cfg.url, headers=srv_cfg.headers(v3=True), timeout=20.0
            ) as api:
                d_cfg = api.get("/v1/session-defaults").json()
                assert d_cfg["provider_id"] == "", d_cfg
                assert d_cfg["model_id"] == "", d_cfg
                lm_cfg = api.get("/v1/providers/lm").json()
                assert lm_cfg["configured"] is False, lm_cfg
                assert lm_cfg["state"] == "idle", lm_cfg
                assert lm_cfg["provider_id"] == "lm_studio", lm_cfg
                assert lm_cfg["model"] == "clio-scripted-a", lm_cfg
                cap_cfg = api.get("/v1/capabilities").json()
                assert cap_cfg.get("active_model") is None, cap_cfg
                if web_dist is not None:
                    cfg_ui = _ui_verify_draft_model_and_send(
                        srv_cfg,
                        api,
                        expected_model="clio-scripted-a",
                        prompt_text="configured provider only first click send",
                        expected_reply="SCRIPTED_REPLY[startup-lm/clio-scripted-a",
                        shot_path=shots_dir / "06-startup-configured-only-reply.png",
                    )
        finally:
            srv_cfg.stop()
        out["configured_provider_only"] = {
            "passed": True,
            "configured_false_no_eager_agent": True,
            "capabilities_active_model_omitted": True,
            "session_defaults_stayed_empty": True,
            "ui": cfg_ui,
        }

        # 3. Empty-pair user clear while config supplies selection:
        #    mounted client live drop + disk persistence + cold restart no-revival +
        #    fresh valid config NOT suppressed + rebind clear_model_ref distinguished from user clear.
        home_clear = root / "startup-user-clear-home"
        _write_startup_config(
            home_clear,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
        )
        clear_defaults_file = home_clear / "state" / "server" / "session-defaults.json"
        assert not clear_defaults_file.exists()

        srv_clear_1 = ClioServer(
            root,
            name="startup-clear-live",
            web_dist=web_dist,
            home_dir=home_clear,
            extra_args=["--no-agent"],
        )
        clear_reader: GlobalSseReader | None = None
        mounted_clear_ms: float | None = None
        try:
            srv_clear_1.start()
            with httpx.Client(
                base_url=srv_clear_1.url, headers=srv_clear_1.headers(v3=True), timeout=20.0
            ) as api:
                assert api.get("/v1/session-defaults").json()["provider_id"] == ""
                lm_before = api.get("/v1/providers/lm").json()
                assert lm_before["provider_id"] == "lm_studio", lm_before
                assert lm_before["model"] == "clio-scripted-a", lm_before
                assert lm_before["configured"] is False, lm_before

                clear_reader = GlobalSseReader(srv_clear_1)
                clear_reader.start()
                clear_reader.drain()

                def _trigger_empty_pair_clear() -> None:
                    res = api.patch(
                        "/v1/session-defaults",
                        json={"provider_id": "", "model_id": ""},
                    )
                    assert res.status_code == 200, res.text
                    res_body = res.json()
                    assert "suppressed_config_provider_id" not in res_body, res_body
                    assert "suppressed_config_model_id" not in res_body, res_body

                if web_dist is not None:
                    from playwright.sync_api import sync_playwright  # noqa: PLC0415

                    ws_c = (api.get("/v1/workspaces").json().get("workspaces") or [])[0]["id"]
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(headless=True)
                        ctx = browser.new_context(
                            viewport={"width": 1280, "height": 800},
                            locale="en-US",
                            service_workers="block",
                        )
                        page = ctx.new_page()
                        rlog: list[tuple[float, str, int]] = []
                        perrs: list[str] = []
                        page.on(
                            "response",
                            lambda r: (
                                rlog.append((time.monotonic(), urlsplit(r.url).path, r.status))
                                if urlsplit(r.url).path.startswith("/v1/")
                                else None
                            ),
                        )
                        page.on("pageerror", lambda e: perrs.append(str(e)))
                        try:
                            t0 = time.monotonic()
                            _open_draft_page(page, srv_clear_1, ws_c)
                            _wait_draft_settled(page, rlog, since=t0)
                            _wait_picker_contains(page, "clio-scripted-a", timeout_s=4.0)
                            nav_before = page.evaluate(
                                "() => performance.getEntriesByType('navigation').length"
                            )
                            _trigger_empty_pair_clear()
                            mounted_clear_ms, cleared_picker = _wait_picker_unavailable_or_cleared(
                                page, "clio-scripted-a", timeout_s=4.0
                            )
                            assert "choose a model" in cleared_picker.lower(), cleared_picker
                            assert (
                                page.evaluate(
                                    "() => performance.getEntriesByType('navigation').length"
                                )
                                == nav_before
                            )
                            assert perrs == [], perrs
                        finally:
                            browser.close()
                else:
                    _trigger_empty_pair_clear()

                _, clear_batch = clear_reader.wait_for_type(
                    "provider_catalog.invalidated", timeout=3.0
                )
                clear_sig = _filter_sig(clear_batch)
                clear_types = [_frame_type(f) for f in clear_sig]
                assert "session_defaults.updated" in clear_types, clear_sig
                assert "provider_catalog.invalidated" in clear_types, clear_sig
                assert "lm.provider.changed" not in clear_types, clear_sig
                _assert_no_sensitive_content(clear_sig, srv_clear_1.token)

                lm_after = api.get("/v1/providers/lm").json()
                assert lm_after["provider_id"] == "", lm_after
                assert lm_after["model"] == "", lm_after
                assert lm_after["configured"] is False, lm_after

                assert clear_defaults_file.exists(), "Empty-pair clear did not persist to disk"
                disk_clear = json.loads(clear_defaults_file.read_text(encoding="utf-8"))
                assert disk_clear.get("suppressed_config_provider_id") == "lm_studio", disk_clear
                assert disk_clear.get("suppressed_config_model_id") == "clio-scripted-a", disk_clear

                # Repeating the same clear must be a silent no-op.
                assert (
                    api.patch(
                        "/v1/session-defaults",
                        json={"provider_id": "", "model_id": ""},
                    ).status_code
                    == 200
                )
                repeat_events = _filter_sig(clear_reader.collect_for(1.0))
                assert repeat_events == [], f"Repeated clear emitted SSE events: {repeat_events}"
        finally:
            if clear_reader is not None:
                clear_reader.stop()
            srv_clear_1.stop()

        # Cold restart on the SAME home + SAME config.yaml must NOT revive clio-scripted-a.
        srv_clear_cold = ClioServer(
            root,
            name="startup-clear-cold-restart",
            home_dir=home_clear,
            extra_args=["--no-agent"],
        )
        try:
            srv_clear_cold.start()
            with httpx.Client(
                base_url=srv_clear_cold.url,
                headers=srv_clear_cold.headers(v3=True),
                timeout=20.0,
            ) as api:
                lm_cold = api.get("/v1/providers/lm").json()
                assert lm_cold["provider_id"] == "", lm_cold
                assert lm_cold["model"] == "", lm_cold
                assert lm_cold["configured"] is False, lm_cold
                d_cold = api.get("/v1/session-defaults").json()
                assert d_cold["provider_id"] == "", d_cold
                assert "suppressed_config_provider_id" not in d_cold, d_cold
        finally:
            srv_clear_cold.stop()

        # Fresh valid config (clio-scripted-b) on the SAME home must NOT be suppressed.
        _write_startup_config(
            home_clear,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-b",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
        )
        srv_fresh = ClioServer(
            root,
            name="startup-fresh-config",
            home_dir=home_clear,
            extra_args=["--no-agent"],
        )
        try:
            srv_fresh.start()
            with httpx.Client(
                base_url=srv_fresh.url, headers=srv_fresh.headers(v3=True), timeout=20.0
            ) as api:
                lm_fresh = api.get("/v1/providers/lm").json()
                assert lm_fresh["configured"] is False, lm_fresh
                assert lm_fresh["state"] == "idle", lm_fresh
                assert lm_fresh["provider_id"] == "lm_studio", lm_fresh
                assert lm_fresh["model"] == "clio-scripted-b", lm_fresh

                # Rebind via PUT /v1/providers/lm back to clio-scripted-a (calls clear_model_ref)
                # must NOT set user-clear suppression on subsequent cold restart.
                rebind_resp = api.put(
                    "/v1/providers/lm",
                    json={
                        "provider": "lm_studio",
                        "provider_id": "lm_studio",
                        "model": "clio-scripted-a",
                        "api_base": fake_lm.base_url,
                    },
                )
                assert rebind_resp.status_code == 200, rebind_resp.text
        finally:
            srv_fresh.stop()

        srv_post_rebind = ClioServer(
            root,
            name="startup-post-rebind-cold",
            home_dir=home_clear,
            extra_args=["--no-agent"],
        )
        try:
            srv_post_rebind.start()
            with httpx.Client(
                base_url=srv_post_rebind.url,
                headers=srv_post_rebind.headers(v3=True),
                timeout=20.0,
            ) as api:
                # PUT /v1/providers/lm called clear_model_ref() without rewriting config.yaml
                # (which still specifies clio-scripted-b). Rebind clear must NOT suppress
                # valid config on the subsequent --no-agent cold restart.
                defaults_rebound = api.get("/v1/session-defaults").json()
                assert defaults_rebound["provider_id"] == "", defaults_rebound
                assert defaults_rebound["model_id"] == "", defaults_rebound
                lm_rebound = api.get("/v1/providers/lm").json()
                assert lm_rebound["configured"] is False, lm_rebound
                assert lm_rebound["state"] == "idle", lm_rebound
                assert lm_rebound["provider_id"] == "lm_studio", lm_rebound
                assert lm_rebound["model"] == "clio-scripted-b", lm_rebound
        finally:
            srv_post_rebind.stop()

        out["user_clear_vs_rebind_and_fresh_config"] = {
            "passed": True,
            "empty_pair_clear_persisted_and_broadcast": True,
            "mounted_client_cleared_ms": mounted_clear_ms,
            "cold_restart_did_not_revive_cleared": True,
            "fresh_valid_config_not_suppressed": True,
            "rebind_clear_lifted_suppression": True,
        }

        # 4. Guardrails: unreachable provider, deleted saved server, genuine unconfigured,
        #    and managed policy refusal.
        home_dead = root / "startup-unreachable-home"
        _write_startup_config(
            home_dead,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": f"http://127.0.0.1:{dead_port}/v1",
            },
            servers=[
                {
                    "id": "lm_studio",
                    "preset_id": "lm_studio",
                    "label": "LM Studio",
                    "address": f"http://127.0.0.1:{dead_port}/v1",
                }
            ],
        )
        srv_dead = ClioServer(
            root,
            name="startup-unreachable",
            home_dir=home_dead,
            extra_args=["--no-agent"],
        )
        try:
            srv_dead.start()
            with httpx.Client(
                base_url=srv_dead.url, headers=srv_dead.headers(v3=True), timeout=20.0
            ) as api:
                lm_dead = api.get("/v1/providers/lm").json()
                assert lm_dead["configured"] is False, lm_dead
                assert lm_dead["provider_id"] == "", lm_dead
                assert lm_dead["model"] == "", lm_dead
        finally:
            srv_dead.stop()

        home_del = root / "startup-deleted-server-home"
        _write_startup_config(
            home_del,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
        )
        srv_del = ClioServer(
            root,
            name="startup-deleted-server",
            home_dir=home_del,
            extra_args=["--no-agent"],
        )
        try:
            srv_del.start()
            with httpx.Client(
                base_url=srv_del.url, headers=srv_del.headers(v3=True), timeout=20.0
            ) as api:
                assert api.get("/v1/providers/lm").json()["model"] == "clio-scripted-a"
                assert api.delete("/v1/providers/servers/lm_studio").status_code == 200
                lm_after_del = api.get("/v1/providers/lm").json()
                assert lm_after_del["configured"] is False, lm_after_del
                assert lm_after_del["provider_id"] == "", lm_after_del
                assert lm_after_del["model"] == "", lm_after_del
        finally:
            srv_del.stop()

        srv_unconf = ClioServer(
            root,
            name="startup-unconfigured",
            extra_args=["--no-agent"],
        )
        try:
            srv_unconf.start()
            with httpx.Client(
                base_url=srv_unconf.url, headers=srv_unconf.headers(v3=True), timeout=20.0
            ) as api:
                d_u = api.get("/v1/session-defaults").json()
                assert d_u["provider_id"] == "", d_u
                assert d_u["model_id"] == "", d_u
                lm_u = api.get("/v1/providers/lm").json()
                assert lm_u["configured"] is False, lm_u
                assert lm_u["state"] == "idle", lm_u
                assert lm_u["provider_id"] == "", lm_u
                assert lm_u["model"] == "", lm_u
                assert api.get("/v1/capabilities").json().get("active_model") is None
        finally:
            srv_unconf.stop()

        home_pol = root / "startup-policy-refusal-home"
        _write_startup_config(
            home_pol,
            lm={
                "provider": "lm_studio",
                "model": "clio-scripted-a",
                "api_base": fake_lm.base_url,
            },
            servers=lm_server_entry,
            models={
                "require_approved_providers": True,
                "allowed_providers": ["ollama"],
            },
        )
        srv_pol = ClioServer(
            root,
            name="startup-policy-refusal",
            home_dir=home_pol,
            extra_args=["--no-agent"],
        )
        try:
            srv_pol.start()
            with httpx.Client(
                base_url=srv_pol.url, headers=srv_pol.headers(v3=True), timeout=20.0
            ) as api:
                lm_pol = api.get("/v1/providers/lm").json()
                assert lm_pol["configured"] is False, lm_pol
                assert lm_pol["state"] == "error", lm_pol
                assert lm_pol.get("refused") is not None, lm_pol
        finally:
            srv_pol.stop()

        out["guardrails"] = {
            "passed": True,
            "unreachable_not_revived": True,
            "deleted_server_not_revived": True,
            "genuine_unconfigured_empty": True,
            "managed_policy_refusal_preserved": True,
        }
        out["passed"] = True
        return out
    finally:
        fake_lm.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--evidence-out", type=Path, required=True)
    parser.add_argument("--web-dist", type=Path, default=None)
    args = parser.parse_args()

    args.work_dir.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {
        "api_contract": run_api_contract_suite(args.work_dir),
        "startup_defaults": run_startup_defaults_suite(
            args.work_dir, args.web_dist, args.work_dir / "shots"
        ),
    }
    if args.web_dist is not None:
        evidence["paired_ui"] = run_paired_ui_suite(
            args.work_dir, args.web_dist, args.work_dir / "shots"
        )
    args.evidence_out.parent.mkdir(parents=True, exist_ok=True)
    args.evidence_out.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
