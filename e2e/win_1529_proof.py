"""Hosted Windows synthetic proof for iowarp/clio-agent #1529 against the common bundled runtime.

Exercises rate-limit / quota failures and switching to a functioning provider in the
SAME conversation across:
  1. Composer model switch -> follow-up Turn 2 (+ Turn 3 model persistence + page reload)
  2. Composer model switch -> Web UI "Retry" button on the failed Turn 1
  3. Direct cross-model retry API (the exact payload TurnModelExhausted sends)
  4. Global provider switch (PUT /v1/providers/lm) -> Retry + follow-up Turn 2
  5. Negative contract check: retry with a genuinely unknown/unevidenced model refuses cleanly
     without mutating session selection or calling either provider

Runs the CLIO server EXCLUSIVELY from the unpacked common bundled Windows Python runtime
(``gact-runtime-windows-x64.tar.zst``, invoked via ``python\\python.exe -I -B``) and the
common Web bundle (``CLIO_WEB_DIR``), with zero rebuilds, zero source imports, no credentials,
and loopback-only traffic.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import psutil
from playwright.sync_api import Page, sync_playwright

ROOT = Path(os.environ["RUNNER_TEMP"]) / "proof-1529"
SHOTS = ROOT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
EVIDENCE_PATH = ROOT / "1529-evidence.json"

V3_HEADERS = {"X-GACT-Version": "0.3"}
READY_TIMEOUT_S = float(os.environ.get("CLIO_E2E_READY_TIMEOUT", "300"))
MARKETPLACE_ROW = "default_marketplace"

PROVIDER_A_MODEL = "rate-limited-a"
PROVIDER_B_MODEL = "healthy-b"
PROVIDER_A_QUOTA_TEXT = (
    "Provider A five-hour usage limit reached; quota resets at 2026-07-01T18:00:00Z."
)


def wait_for(predicate: Callable[[], Any], timeout: float, what: str, step: float = 0.5) -> Any:
    """Poll ``predicate`` until it returns a truthy value; raise TimeoutError naming ``what``."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(step)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    """Five adjacent free ports below the ephemeral range for a private clio-core."""
    floor, ceiling = 20_000, 32_000
    for _ in range(400):
        base = floor + secrets.randbelow(ceiling - floor - span)
        with ExitStack() as probes:
            try:
                for offset in range(span):
                    probes.enter_context(socket.socket()).bind(("0.0.0.0", base + offset))  # noqa: S104
            except OSError:
                continue
            return base
    raise RuntimeError("no free five-port block for the private clio-core")


def _probe_bundled_runtime(runtime_python: Path, runtime_root: Path) -> dict[str, Any]:
    """Verify ``python\\python.exe -I -B`` resolves ``clio_agent`` inside ``runtime_root``."""
    probe_code = (
        "import clio_agent, json, pathlib, sys; "
        "print(json.dumps({"
        "'clio_agent_file': str(pathlib.Path(clio_agent.__file__).resolve()), "
        "'clio_agent_version': str(getattr(clio_agent, '__version__', '')), "
        "'sys_executable': str(pathlib.Path(sys.executable).resolve()), "
        "'sys_prefix': str(pathlib.Path(sys.prefix).resolve())"
        "}))"
    )
    clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [str(runtime_python), "-I", "-B", "-c", probe_code],
        cwd=str(runtime_root),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    info = json.loads(proc.stdout.strip())
    resolved_root = runtime_root.resolve()
    resolved_agent = Path(info["clio_agent_file"]).resolve()
    resolved_exe = Path(info["sys_executable"]).resolve()
    if not resolved_agent.is_relative_to(resolved_root):
        raise RuntimeError(
            f"Expected bundled clio_agent under {resolved_root}, got {resolved_agent}"
        )
    if resolved_exe != runtime_python.resolve():
        raise RuntimeError(
            f"Expected bundled python {runtime_python.resolve()}, got {resolved_exe}"
        )
    return info


class BundledClioServer:
    """One CLIO server launched exclusively from the unpacked bundled Python runtime."""

    def __init__(
        self,
        root: Path,
        *,
        runtime_python: Path,
        workspace: Path,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.root = root
        self.runtime_python = runtime_python
        self.workspace = workspace
        self.extra_env = dict(extra_env or {})
        self.home = root / "home"
        self.runtime = root / "runtime"
        for folder in (self.home, self.runtime, self.workspace):
            folder.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.token = secrets.token_urlsafe(24)
        self.core_port = _free_core_port_block()
        self.process: subprocess.Popen[bytes] | None = None
        self.starts = 0
        self._known: dict[int, float] = {}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def env(self) -> dict[str, str]:
        base = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        return {
            **base,
            "CLIO_AGENT_HOME": str(self.home),
            "CLIO_RUNTIME_STATE_DIR": str(self.runtime),
            "CLIO_CORE_PORT": str(self.core_port),
            "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
            "CLIO_DEFAULT_WORKSPACE": str(self.workspace),
            "CLIO_AUTH_TOKEN": self.token,
            "CLIO_SERVE_MANAGED": "1",
            "PYTHONUNBUFFERED": "1",
            **self.extra_env,
        }

    def log_path(self) -> Path:
        return self.root / f"server-{self.starts:02d}.log"

    def log_tail(self, chars: int = 6000) -> str:
        try:
            text = self.log_path().read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        rows = [row for row in text.splitlines() if "/v1/health" not in row]
        return "\n".join(rows)[-chars:]

    def start(self) -> None:
        assert self.process is None, "already running"
        self.starts += 1
        with self.log_path().open("wb") as log:
            process = subprocess.Popen(  # noqa: S603 - fixed argv
                [
                    str(self.runtime_python),
                    "-I",
                    "-B",
                    "-m",
                    "clio_agent.ui.cli",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.port),
                ],
                cwd=self.workspace,
                env=self.env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                start_new_session=os.name != "nt",
            )
        self.process = process
        self._remember(process.pid)
        deadline = time.monotonic() + READY_TIMEOUT_S
        boot: Any = None
        setup: Any = None
        last_error = ""
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"CLIO exited with {process.returncode} before it was ready:\n"
                    + self.log_tail()
                )
            try:
                response = httpx.get(self.url + "/v1/health", headers=self._headers(), timeout=5.0)
                body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = repr(exc)
                time.sleep(0.5)
                continue
            if not isinstance(body, dict):
                last_error = f"HTTP {response.status_code}: {str(body)[:300]}"
                time.sleep(0.5)
                continue
            if body.get("readiness") == "failed":
                failure = body.get("failure") or body.get("startup_failure")
                raise RuntimeError(
                    f"CLIO startup failed: {json.dumps(failure, default=str)}\n" + self.log_tail()
                )
            boot = body.get("boot") or {}
            setup = next(
                (r for r in body.get("integrations") or [] if r.get("name") == MARKETPLACE_ROW),
                None,
            )
            syncing = setup is not None and setup.get("reason") == "default_marketplace_syncing"
            if "task_runtime_ready" in (boot.get("marks") or {}) and not syncing:
                if setup is not None and setup.get("status") != "ready":
                    raise RuntimeError(
                        "CLIO skills/tools setup failed: "
                        f"{setup.get('summary')} (reason {setup.get('reason')})\n"
                        f"{setup.get('detail')}\n{self.log_tail()}"
                    )
                self._remember_tree()
                return
            time.sleep(0.5)
        raise TimeoutError(
            f"CLIO was not ready within {READY_TIMEOUT_S:.0f}s\n"
            f"last_error={last_error}\nsetup={json.dumps(setup, default=str)}\n"
            f"boot={json.dumps(boot, default=str)[-2000:]}\n{self.log_tail()}"
        )

    def stop(self) -> None:
        if self.process is None:
            return
        self._remember_tree()
        with contextlib.suppress(httpx.HTTPError):
            httpx.post(self.url + "/v1/server/shutdown", headers=self._headers(), timeout=10.0)
        try:
            self.process.wait(timeout=90)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None
        self._end_leftovers(grace_s=30.0)

    def close(self) -> None:
        if self.process is not None:
            self.stop()
        self._end_leftovers(grace_s=0.0)

    def core_pid(self) -> int | None:
        try:
            return int((self.runtime / "clio-runtime.pid").read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def _remember(self, pid: int) -> None:
        with contextlib.suppress(psutil.Error):
            self._known[pid] = psutil.Process(pid).create_time()

    def _remember_tree(self) -> None:
        server = self.process.pid if self.process is not None else None
        for pid in (server, self.core_pid()):
            if not pid:
                continue
            self._remember(pid)
            with contextlib.suppress(psutil.Error):
                for child in psutil.Process(pid).children(recursive=True):
                    self._remember(child.pid)

    def _end_leftovers(self, grace_s: float) -> None:
        alive: list[psutil.Process] = []
        for pid, created in list(self._known.items()):
            with contextlib.suppress(psutil.Error):
                process = psutil.Process(pid)
                if abs(process.create_time() - created) < 0.01 and process.is_running():
                    alive.append(process)
        if grace_s and alive:
            _, alive = psutil.wait_procs(alive, timeout=grace_s)
        for process in alive:
            with contextlib.suppress(psutil.Error):
                process.kill()
        psutil.wait_procs(alive, timeout=15)
        self._known = {}


class SyntheticOpenAIServer:
    """Loopback OpenAI-compatible model server supporting 429 errors and SSE replies."""

    def __init__(
        self,
        *,
        name: str,
        model_id: str,
        mode: str = "ok",
        error_status: int = 429,
        error_message: str = PROVIDER_A_QUOTA_TEXT,
    ) -> None:
        self.name = name
        self.model_id = model_id
        self.mode = mode
        self.error_status = error_status
        self.error_message = error_message
        self.lock = threading.Lock()
        self.chat_requests: list[dict[str, Any]] = []
        self.model_probes: int = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(
                self,
                status: int,
                payload: dict[str, Any],
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path in {"/v1/models", "/models", "/api/v0/models"}:
                    with owner.lock:
                        owner.model_probes += 1
                    item = {
                        "id": owner.model_id,
                        "object": "model",
                        "owned_by": owner.name,
                        "max_context_length": 131072,
                        "context_length": 131072,
                        "state": "loaded",
                        "type": "llm",
                    }
                    self._send_json(200, {"object": "list", "data": [item]})
                    return
                if path == "/health":
                    self._send_json(200, {"status": "ok", "provider": owner.name})
                    return
                self._send_json(404, {"error": {"message": f"unknown path: {path}"}})

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8"))
                except ValueError:
                    req = {}
                if not path.endswith("/chat/completions"):
                    self._send_json(404, {"error": {"message": f"unknown path: {path}"}})
                    return

                messages = req.get("messages") if isinstance(req.get("messages"), list) else []
                user_texts: list[str] = []
                assistant_texts: list[str] = []
                for msg in messages:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    content = msg.get("content")
                    if isinstance(content, list):
                        text = "".join(
                            str(p.get("text", ""))
                            for p in content
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                    else:
                        text = str(content or "")
                    if role == "user":
                        user_texts.append(text)
                    elif role == "assistant":
                        assistant_texts.append(text)

                entry = {
                    "ts": time.time(),
                    "path": path,
                    "model": req.get("model"),
                    "stream": bool(req.get("stream", False)),
                    "user_count": len(user_texts),
                    "user_texts": user_texts,
                    "assistant_count": len(assistant_texts),
                    "assistant_texts": assistant_texts,
                }
                with owner.lock:
                    owner.chat_requests.append(entry)
                    mode = owner.mode
                    err_status = owner.error_status
                    err_message = owner.error_message
                    call_num = len(owner.chat_requests)

                if mode == "error":
                    self._send_json(
                        err_status,
                        {
                            "error": {
                                "message": err_message,
                                "type": "rate_limit_error",
                                "code": "rate_limit_exceeded",
                            }
                        },
                        extra_headers={"Retry-After": "0"},
                    )
                    return

                latest_user = user_texts[-1].strip() if user_texts else "(empty)"
                reply_text = (
                    f"Healthy reply from {owner.name}/{owner.model_id} "
                    f"(call #{call_num}, prior_users={len(user_texts)}): "
                    f"acknowledged '{latest_user[:80]}'."
                )
                req_model = str(req.get("model") or owner.model_id)
                completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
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
                                "prompt_tokens": 32,
                                "completion_tokens": 16,
                                "total_tokens": 48,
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
                else:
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
                                "prompt_tokens": 32,
                                "completion_tokens": 16,
                                "total_tokens": 48,
                            },
                        },
                    )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def chat_count(self) -> int:
        with self.lock:
            return len(self.chat_requests)

    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.chat_requests)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _api(clio: BundledClioServer, method: str, path: str, **kwargs: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {clio.token}", **V3_HEADERS}
    extra = kwargs.pop("headers", None)
    if extra:
        headers.update(extra)
    return httpx.request(method, f"{clio.url}{path}", headers=headers, timeout=30.0, **kwargs)


def _create_session(clio: BundledClioServer, workspace_id: str, title: str) -> str:
    resp = _api(
        clio,
        "POST",
        "/v1/sessions",
        json={"workspace_id": workspace_id, "title": title},
    )
    resp.raise_for_status()
    return str(resp.json()["id"])


def _get_session(clio: BundledClioServer, sid: str) -> dict[str, Any]:
    resp = _api(clio, "GET", f"/v1/sessions/{sid}")
    resp.raise_for_status()
    return resp.json()


def _get_messages(clio: BundledClioServer, sid: str) -> list[dict[str, Any]]:
    resp = _api(clio, "GET", f"/v1/sessions/{sid}/messages")
    resp.raise_for_status()
    data = resp.json()
    return data.get("messages", []) if isinstance(data, dict) else list(data)


def _session_summary(sess: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": sess.get("state"),
        "provider_id": sess.get("provider_id"),
        "model_id": sess.get("model_id"),
    }


def _wait_assistant_count(
    clio: BundledClioServer, sid: str, expected_assistants: int, timeout: float = 45.0
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    def _ready() -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        sess = _get_session(clio, sid)
        msgs = _get_messages(clio, sid)
        assistants = [m for m in msgs if m.get("role") == "assistant"]
        if len(assistants) >= expected_assistants and sess.get("state") not in {
            "running",
            "stopping",
        }:
            return sess, msgs
        return None

    return wait_for(_ready, timeout=timeout, what=f"{expected_assistants} assistant(s) on {sid}")


def _msg_summary(msg: dict[str, Any]) -> dict[str, Any]:
    blocks = msg.get("blocks") or msg.get("parts") or []
    text = "".join(
        str(p.get("text", "")) for p in blocks if isinstance(p, dict) and p.get("type") == "text"
    )
    meta = msg.get("metadata") or {}
    return {
        "id": msg.get("id"),
        "role": msg.get("role"),
        "stop_reason": msg.get("stop_reason"),
        "text": text[:300],
        "model": msg.get("model"),
        "error_info": msg.get("error_info"),
        "effective_model": meta.get("effective_model"),
        "model_selection_source": meta.get("model_selection_source"),
        "retry_attempt_id": meta.get("retry_attempt_id"),
    }


def _open_web_session(page: Page, clio: BundledClioServer, workspace_id: str, sid: str) -> None:
    target = f"{clio.url}/workspaces/{workspace_id}/sessions/{sid}"
    page.goto(target, wait_until="domcontentloaded", timeout=30_000)
    endpoint = page.locator("#endpoint")
    transcript = page.locator('[data-slot="session-transcript"]')
    endpoint.or_(transcript).first.wait_for(timeout=45_000)
    if endpoint.is_visible():
        endpoint.fill(clio.url)
        if page.locator("#service-name").is_visible():
            page.locator("#service-name").fill("CLIO")
        page.get_by_role("button", name="Connect", exact=True).click()
        endpoint.wait_for(state="hidden", timeout=20_000)
        page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        transcript.wait_for(timeout=30_000)
    page.wait_for_timeout(1200)


def _select_composer_model(page: Page, provider_label: str, target_model_id: str) -> bool:
    picker = page.locator('[data-tour="model-picker"]').first
    picker.wait_for(state="visible", timeout=15_000)
    picker.click()
    page.wait_for_timeout(600)
    provider_row = page.get_by_text(provider_label, exact=False).first
    if provider_row.count() > 0:
        provider_row.wait_for(state="visible", timeout=10_000)
        provider_row.click()
        page.wait_for_timeout(500)
    option = page.get_by_text(target_model_id, exact=False).first
    if option.count() == 0:
        page.keyboard.press("Escape")
        return False
    option.wait_for(state="visible", timeout=10_000)
    option.click()
    shield = page.locator('[data-slot="modal-shield"]')
    if shield.count() > 0:
        shield.first.wait_for(state="hidden", timeout=10_000)
    page.wait_for_timeout(500)
    return True


def _collect_ui_alerts(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const alerts = Array.from(document.querySelectorAll('[role="alert"]')).map(el => ({
            slot: el.getAttribute('data-slot') || '',
            inTranscript: Boolean(el.closest('[data-slot="session-transcript"]')),
            text: (el.innerText || '').trim(),
          }));
          const replyErrors = alerts
            .filter(a => a.inTranscript)
            .map(a => a.text);
          const composerModel = (document.querySelector('[data-tour="model-picker"]')?.innerText || '').trim();
          const bodyText = (document.body.innerText || '');
          return { alerts, replyErrors, composerModel, hasTraceback: bodyText.includes('Traceback') || bodyText.includes('ExceptionGroup') };
        }"""
    )


def main() -> int:
    runtime_python = Path(os.environ["CLIO_RUNTIME_PYTHON"]).resolve()
    runtime_root = Path(os.environ["CLIO_RUNTIME_ROOT"]).resolve()
    runtime_probe = _probe_bundled_runtime(runtime_python, runtime_root)
    pack_manifest_path = os.environ.get("CLIO_RUNTIME_PACK_JSON", "")
    pack_manifest: dict[str, Any] | None = None
    if pack_manifest_path and Path(pack_manifest_path).is_file():
        pack_manifest = json.loads(Path(pack_manifest_path).read_text(encoding="utf-8"))

    evidence: dict[str, Any] = {
        "runtime_probe": runtime_probe,
        "runtime_pack_manifest": pack_manifest,
        "expected_agent_sha": os.environ.get("EXPECTED_AGENT_SHA", ""),
        "expected_web_sha": os.environ.get("EXPECTED_WEB_SHA", ""),
        "runtime_artifact": os.environ.get("RUNTIME_ARTIFACT_REF", ""),
        "web_artifact": os.environ.get("WEB_ARTIFACT_REF", ""),
        "scenarios": {},
        "defects_found": [],
    }
    provider_a = SyntheticOpenAIServer(
        name="synthetic-provider-a",
        model_id=PROVIDER_A_MODEL,
        mode="error",
        error_status=429,
        error_message=PROVIDER_A_QUOTA_TEXT,
    )
    provider_b = SyntheticOpenAIServer(
        name="synthetic-provider-b",
        model_id=PROVIDER_B_MODEL,
        mode="ok",
    )
    clio = BundledClioServer(
        ROOT / "server",
        runtime_python=runtime_python,
        workspace=ROOT / "workspace",
        extra_env={
            "CLIO_LM_PROVIDER": "lm_studio",
            "CLIO_LM_API_BASE": provider_a.base_url,
            "CLIO_LM_MODEL": PROVIDER_A_MODEL,
            "CLIO_LM_TRANSIENT_RETRIES": "0",
        },
    )

    try:
        clio.start()

        # Register Provider B (llama_cpp) via POST /v1/providers/servers so it has live discovery evidence.
        reg = _api(
            clio,
            "POST",
            "/v1/providers/servers",
            json={
                "preset_id": "llama_cpp",
                "address": provider_b.base_url,
                "label": "Synthetic Healthy Provider B",
            },
        )
        evidence["provider_b_registration"] = {
            "status_code": reg.status_code,
            "body": reg.json()
            if reg.headers.get("content-type", "").startswith("application/json")
            else reg.text[:500],
        }
        reg.raise_for_status()

        # Refresh provider catalog so both lm_studio/rate-limited-a and llama_cpp/healthy-b appear in Web picker.
        refresh = _api(clio, "POST", "/v1/providers/models/refresh")
        evidence["catalog_refresh_status"] = refresh.status_code
        lm_info = _api(clio, "GET", "/v1/providers/lm").json()
        evidence["initial_active_lm"] = {
            "provider_id": lm_info.get("provider_id"),
            "model": lm_info.get("model"),
            "presets_with_models": [
                {"id": p.get("id"), "models": p.get("models")}
                for p in (lm_info.get("presets") or [])
                if p.get("id") in {"lm_studio", "llama_cpp"}
            ],
        }

        ws_resp = _api(clio, "GET", "/v1/workspaces")
        ws_resp.raise_for_status()
        ws_data = ws_resp.json()
        workspaces = ws_data.get("workspaces", ws_data) if isinstance(ws_data, dict) else ws_data
        workspace_id = str(workspaces[0]["id"])
        evidence["workspace_id"] = workspace_id

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel="chrome",
                chromium_sandbox=True,
                args=[
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
                ],
            )
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                service_workers="block",
            )
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if urlsplit(route.request.url).hostname in {"127.0.0.1", "localhost"}
                    else route.abort()
                ),
            )
            page = context.new_page()
            console_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            # ================================================================
            # SCENARIO 1: Turn 1 HTTP 429 on Provider A -> switch composer to
            # Provider B -> send Turn 2 (+ Turn 3 persistence + reload)
            # ================================================================
            s1_id = _create_session(clio, workspace_id, "Issue 1529 Composer Switch")
            a_before_s1 = provider_a.chat_count()
            post_t1 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s1_id}/messages",
                json={"text": "Scenario 1 Turn 1: trigger provider A rate limit"},
            )
            post_t1.raise_for_status()
            s1_after_t1, msgs_t1 = _wait_assistant_count(clio, s1_id, 1)
            a_after_t1 = provider_a.chat_count()

            _open_web_session(page, clio, workspace_id, s1_id)
            ui_t1 = _collect_ui_alerts(page)
            page.screenshot(path=str(SHOTS / "s1-01-after-rate-limit.png"), full_page=True)
            tech_toggle = (
                page.locator('[data-slot="session-transcript"]')
                .get_by_text("Technical details", exact=False)
                .first
            )
            ui_t1_technical_text = ""
            if tech_toggle.count() > 0:
                tech_toggle.click()
                page.wait_for_timeout(400)
                ui_t1_technical_text = (
                    page.locator('[data-slot="session-transcript"]').inner_text() or ""
                )
                page.screenshot(path=str(SHOTS / "s1-01b-technical-details.png"), full_page=True)
                tech_toggle.click()
                page.wait_for_timeout(300)

            picked_s1 = _select_composer_model(page, "llama.cpp server", PROVIDER_B_MODEL)
            page.screenshot(path=str(SHOTS / "s1-02-picked-provider-b.png"), full_page=True)

            # Send Turn 2 from Web UI composer after picking Provider B
            editor = page.locator('[contenteditable="true"], textarea').first
            editor.click()
            editor.fill("Scenario 1 Turn 2: continue on healthy Provider B")
            editor.press("Enter")
            s1_after_t2, msgs_t2 = _wait_assistant_count(clio, s1_id, 2)
            page.wait_for_timeout(1200)
            ui_t2 = _collect_ui_alerts(page)
            page.screenshot(path=str(SHOTS / "s1-03-after-turn2-provider-b.png"), full_page=True)
            a_after_t2 = provider_a.chat_count()

            # Reload page to verify no stale error banner/popup returns
            page.reload(wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_selector('[data-slot="session-transcript"]', timeout=25_000)
            page.wait_for_timeout(1200)
            ui_t2_reload = _collect_ui_alerts(page)
            page.screenshot(path=str(SHOTS / "s1-04-after-reload.png"), full_page=True)

            # Send Turn 3 WITHOUT changing model to confirm session.model stayed on Provider B
            post_t3 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s1_id}/messages",
                json={"text": "Scenario 1 Turn 3: verify session stays on Provider B"},
            )
            post_t3.raise_for_status()
            s1_after_t3, msgs_t3 = _wait_assistant_count(clio, s1_id, 3)
            a_after_t3 = provider_a.chat_count()

            t1_asst = [m for m in msgs_t1 if m.get("role") == "assistant"][0]
            t2_asst = [m for m in msgs_t2 if m.get("role") == "assistant"][1]
            t3_asst = [m for m in msgs_t3 if m.get("role") == "assistant"][2]
            b_reqs_s1 = provider_b.snapshot_requests()

            s1_ok = (
                t1_asst.get("stop_reason") == "error"
                and PROVIDER_A_QUOTA_TEXT
                in str((t1_asst.get("error_info") or {}).get("message", ""))
                and picked_s1
                and a_after_t2 == a_after_t1
                and a_after_t3 == a_after_t1
                and t2_asst.get("stop_reason") == "end_turn"
                and t2_asst.get("error_info") is None
                and s1_after_t2.get("state") == "completed"
                and s1_after_t2.get("provider_id") == "llama_cpp"
                and s1_after_t2.get("model_id") == PROVIDER_B_MODEL
                and t3_asst.get("stop_reason") == "end_turn"
                and t3_asst.get("error_info") is None
                and s1_after_t3.get("state") == "completed"
                and len(ui_t2["replyErrors"]) == 1
                and len(ui_t2_reload["replyErrors"]) == 1
                and not ui_t2["hasTraceback"]
                and not ui_t2_reload["hasTraceback"]
                and not any(
                    PROVIDER_A_QUOTA_TEXT in a["text"] and not a["inTranscript"]
                    for a in ui_t2["alerts"]
                )
            )
            evidence["scenarios"]["s1_composer_switch_followup"] = {
                "passed": s1_ok,
                "provider_a_calls": {
                    "before": a_before_s1,
                    "after_t1": a_after_t1,
                    "after_t2": a_after_t2,
                    "after_t3": a_after_t3,
                },
                "picked_provider_b_in_ui": picked_s1,
                "ui_t1_inline_has_quota_text": PROVIDER_A_QUOTA_TEXT
                in " ".join(ui_t1.get("replyErrors") or []),
                "ui_t1_technical_has_quota_text": PROVIDER_A_QUOTA_TEXT in ui_t1_technical_text,
                "session_after_t1": _session_summary(s1_after_t1),
                "session_after_t2": _session_summary(s1_after_t2),
                "session_after_t3": _session_summary(s1_after_t3),
                "messages": [_msg_summary(m) for m in msgs_t3],
                "ui_after_t1": ui_t1,
                "ui_after_t2": ui_t2,
                "ui_after_reload": ui_t2_reload,
                "provider_b_first_request": b_reqs_s1[0] if b_reqs_s1 else None,
            }
            if not s1_ok:
                evidence["defects_found"].append("s1_composer_switch_followup_failed")

            # ================================================================
            # SCENARIO 2: Turn 1 HTTP 429 on Provider A -> switch composer to
            # Provider B -> click Web UI "Retry" button on failed Turn 1
            # ================================================================
            s2_id = _create_session(clio, workspace_id, "Issue 1529 Composer Switch + UI Retry")
            post_s2 = _api(
                clio,
                "POST",
                f"/v1/sessions/{s2_id}/messages",
                json={"text": "Scenario 2 Turn 1: retry me after switching to Provider B"},
            )
            post_s2.raise_for_status()
            s2_after_t1, s2_msgs_t1 = _wait_assistant_count(clio, s2_id, 1)
            a_before_s2_retry = provider_a.chat_count()
            b_before_s2_retry = provider_b.chat_count()

            _open_web_session(page, clio, workspace_id, s2_id)
            picked_s2 = _select_composer_model(page, "llama.cpp server", PROVIDER_B_MODEL)

            retry_responses: list[dict[str, Any]] = []

            def _capture_retry(resp: Any) -> None:
                if "/retry" in resp.url:
                    try:
                        body = resp.json()
                    except Exception:
                        body = resp.text()
                    retry_responses.append({"url": resp.url, "status": resp.status, "body": body})

            page.on("response", _capture_retry)
            retry_btn = (
                page.locator('[data-slot="session-transcript"]')
                .get_by_role("button", name="Retry", exact=True)
                .first
            )
            retry_btn.wait_for(state="visible", timeout=10_000)
            retry_btn.click()
            page.wait_for_timeout(2500)
            page.remove_listener("response", _capture_retry)

            s2_retry_succeeded = False
            s2_after_retry = _get_session(clio, s2_id)
            s2_msgs_after_retry = _get_messages(clio, s2_id)
            if retry_responses and retry_responses[0]["status"] == 202:
                s2_after_retry, s2_msgs_after_retry = _wait_assistant_count(clio, s2_id, 2)
                page.wait_for_timeout(1200)
                s2_assts = [m for m in s2_msgs_after_retry if m.get("role") == "assistant"]
                s2_retry_succeeded = (
                    len(s2_assts) >= 2
                    and s2_assts[-1].get("stop_reason") == "end_turn"
                    and s2_assts[-1].get("error_info") is None
                    and s2_after_retry.get("state") == "completed"
                    and s2_after_retry.get("provider_id") == "llama_cpp"
                    and s2_after_retry.get("model_id") == PROVIDER_B_MODEL
                    and provider_a.chat_count() == a_before_s2_retry
                    and provider_b.chat_count() > b_before_s2_retry
                )

            ui_s2_after_retry = _collect_ui_alerts(page)
            page.screenshot(path=str(SHOTS / "s2-after-ui-retry.png"), full_page=True)
            evidence["scenarios"]["s2_composer_switch_ui_retry"] = {
                "passed": s2_retry_succeeded,
                "picked_provider_b_in_ui": picked_s2,
                "retry_http_responses": retry_responses,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s2_retry,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s2_retry,
                "session_after_retry": _session_summary(s2_after_retry),
                "messages": [_msg_summary(m) for m in s2_msgs_after_retry],
                "ui_after_retry": ui_s2_after_retry,
            }
            if not s2_retry_succeeded:
                evidence["defects_found"].append(
                    f"s2_composer_switch_ui_retry_failed:status={retry_responses[0]['status'] if retry_responses else 'none'}"
                )

            # ================================================================
            # SCENARIO 3: Direct cross-model retry API (exact TurnModelExhausted
            # payload: execute=true, provider_id=llama_cpp, model_id=healthy-b)
            # ================================================================
            s3_id = _create_session(clio, workspace_id, "Issue 1529 Cross-Model Retry API")
            _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages",
                json={"text": "Scenario 3 Turn 1: fail on Provider A then retry on Provider B"},
            ).raise_for_status()
            _, s3_msgs_t1 = _wait_assistant_count(clio, s3_id, 1)
            s3_failed_asst_id = [m for m in s3_msgs_t1 if m.get("role") == "assistant"][0]["id"]
            a_before_s3 = provider_a.chat_count()
            b_before_s3 = provider_b.chat_count()

            s3_retry_resp = _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages/{s3_failed_asst_id}/retry",
                json={
                    "execute": True,
                    "provider_id": "llama_cpp",
                    "model_id": PROVIDER_B_MODEL,
                },
            )
            s3_retry_body = (
                s3_retry_resp.json()
                if s3_retry_resp.headers.get("content-type", "").startswith("application/json")
                else s3_retry_resp.text[:500]
            )
            s3_ok = False
            s3_after = _get_session(clio, s3_id)
            s3_msgs_final = s3_msgs_t1
            if s3_retry_resp.status_code == 202:
                s3_after, s3_msgs_final = _wait_assistant_count(clio, s3_id, 2)
                s3_assts = [m for m in s3_msgs_final if m.get("role") == "assistant"]
                s3_ok = (
                    len(s3_assts) >= 2
                    and s3_assts[-1].get("stop_reason") == "end_turn"
                    and s3_assts[-1].get("error_info") is None
                    and s3_after.get("state") == "completed"
                    and provider_a.chat_count() == a_before_s3
                    and provider_b.chat_count() > b_before_s3
                    and s3_after.get("provider_id") == "llama_cpp"
                    and s3_after.get("model_id") == PROVIDER_B_MODEL
                )

            evidence["scenarios"]["s3_cross_model_retry_api"] = {
                "passed": s3_ok,
                "http_status": s3_retry_resp.status_code,
                "response_body": s3_retry_body,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s3,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s3,
                "session_after": _session_summary(s3_after),
                "messages": [_msg_summary(m) for m in s3_msgs_final],
            }
            if not s3_ok:
                evidence["defects_found"].append(
                    f"s3_cross_model_retry_api_failed:status={s3_retry_resp.status_code}"
                )

            # ================================================================
            # SCENARIO 5 (before global switch): Retry with genuinely unknown
            # model must refuse cleanly without mutating session or calling LMs
            # ================================================================
            s5_before_session = _session_summary(_get_session(clio, s3_id))
            a_before_s5 = provider_a.chat_count()
            b_before_s5 = provider_b.chat_count()
            s5_resp = _api(
                clio,
                "POST",
                f"/v1/sessions/{s3_id}/messages/{s3_failed_asst_id}/retry",
                json={
                    "execute": True,
                    "provider_id": "llama_cpp",
                    "model_id": "nonexistent-model-999",
                },
            )
            s5_after_session = _session_summary(_get_session(clio, s3_id))
            s5_ok = (
                s5_resp.status_code in {400, 422, 501}
                and provider_a.chat_count() == a_before_s5
                and provider_b.chat_count() == b_before_s5
                and s5_after_session == s5_before_session
            )
            evidence["scenarios"]["s5_unknown_model_retry_refused"] = {
                "passed": s5_ok,
                "http_status": s5_resp.status_code,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s5,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s5,
                "session_before": s5_before_session,
                "session_after": s5_after_session,
                "response_body": s5_resp.json()
                if s5_resp.headers.get("content-type", "").startswith("application/json")
                else s5_resp.text[:500],
            }
            if not s5_ok:
                evidence["defects_found"].append(
                    f"s5_unknown_model_retry_refused_failed:status={s5_resp.status_code}"
                )

            # ================================================================
            # SCENARIO 4: Global provider switch (PUT /v1/providers/lm) to
            # Provider B -> Retry failed Turn 1 AND send Turn 2 in same session
            # ================================================================
            s4_id = _create_session(clio, workspace_id, "Issue 1529 Global Provider Switch")
            _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages",
                json={"text": "Scenario 4 Turn 1: fail on Provider A before global switch"},
            ).raise_for_status()
            _, s4_msgs_t1 = _wait_assistant_count(clio, s4_id, 1)
            s4_failed_asst_id = [m for m in s4_msgs_t1 if m.get("role") == "assistant"][0]["id"]

            put_lm = _api(
                clio,
                "PUT",
                "/v1/providers/lm",
                json={
                    "provider": "llama_cpp",
                    "provider_id": "llama_cpp",
                    "model": PROVIDER_B_MODEL,
                    "api_base": provider_b.base_url,
                },
            )
            put_lm.raise_for_status()
            wait_lm = _api(clio, "GET", "/v1/providers/lm/wait?timeout=30")
            wait_lm.raise_for_status()

            s4_after_global_switch = _get_session(clio, s4_id)
            a_before_s4 = provider_a.chat_count()
            b_before_s4 = provider_b.chat_count()

            s4_retry = _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages/{s4_failed_asst_id}/retry",
                json={"execute": True},
            )
            s4_retry_ok = False
            s4_msgs_after_retry = s4_msgs_t1
            if s4_retry.status_code == 202:
                _, s4_msgs_after_retry = _wait_assistant_count(clio, s4_id, 2)
                s4_assts = [m for m in s4_msgs_after_retry if m.get("role") == "assistant"]
                s4_retry_ok = (
                    s4_assts[-1].get("stop_reason") == "end_turn"
                    and s4_assts[-1].get("error_info") is None
                )

            _api(
                clio,
                "POST",
                f"/v1/sessions/{s4_id}/messages",
                json={"text": "Scenario 4 Turn 2: continue after global switch"},
            ).raise_for_status()
            s4_final, s4_msgs_final = _wait_assistant_count(clio, s4_id, 3 if s4_retry_ok else 2)
            _open_web_session(page, clio, workspace_id, s4_id)
            ui_s4 = _collect_ui_alerts(page)
            page.screenshot(path=str(SHOTS / "s4-after-global-switch.png"), full_page=True)

            s4_assts_final = [m for m in s4_msgs_final if m.get("role") == "assistant"]
            s4_ok = (
                s4_retry_ok
                and s4_assts_final[-1].get("stop_reason") == "end_turn"
                and s4_assts_final[-1].get("error_info") is None
                and s4_final.get("state") == "completed"
                and provider_a.chat_count() == a_before_s4
                and provider_b.chat_count() >= b_before_s4 + 2
                and len(ui_s4["replyErrors"]) == 1
                and not ui_s4["hasTraceback"]
            )
            evidence["scenarios"]["s4_global_provider_switch"] = {
                "passed": s4_ok,
                "session_after_global_switch": _session_summary(s4_after_global_switch),
                "retry_http_status": s4_retry.status_code,
                "provider_a_calls_delta": provider_a.chat_count() - a_before_s4,
                "provider_b_calls_delta": provider_b.chat_count() - b_before_s4,
                "session_final": _session_summary(s4_final),
                "messages": [_msg_summary(m) for m in s4_msgs_final],
                "ui_final": ui_s4,
            }
            if not s4_ok:
                evidence["defects_found"].append("s4_global_provider_switch_failed")

            evidence["console_errors"] = console_errors[:30]
            browser.close()
    finally:
        EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        clio.close()
        provider_a.close()
        provider_b.close()

    summary = {
        k: {
            "passed": v.get("passed"),
            **{
                sk: v[sk]
                for sk in (
                    "http_status",
                    "retry_http_status",
                    "provider_a_calls_delta",
                    "provider_b_calls_delta",
                )
                if sk in v
            },
        }
        for k, v in evidence["scenarios"].items()
    }
    print("::notice title=1529-summary::" + json.dumps(summary, separators=(",", ":")))
    print(
        "::notice title=1529-defects::"
        + json.dumps(evidence["defects_found"], separators=(",", ":"))
    )
    print(json.dumps(evidence, indent=2, default=str))

    return 0 if not evidence["defects_found"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
