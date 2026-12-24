"""Hosted Windows synthetic proof for iowarp/clio-agent #1529 on 171eacff + gact-tui a694847e2.

Exercises rate-limit / quota failures and switching to a functioning provider in the
SAME conversation across:
  1. Composer model switch -> follow-up Turn 2 (+ Turn 3 model persistence + page reload)
  2. Composer model switch -> Web UI "Retry" button on the failed Turn 1
  3. Direct cross-model retry API (the exact payload TurnModelExhausted sends)
  4. Global provider switch (PUT /v1/providers/lm) -> Retry + follow-up Turn 2
  5. Negative contract check: retry with a genuinely unknown/unevidenced model still refuses cleanly

Runs against the installed ``clio_agent`` wheel and branded ``gact-tui`` web bundle
from artifact ``win-web-product-171eacffd`` (no credentials, loopback only).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from conftest import Clio, wait_for
from playwright.sync_api import Page, sync_playwright

import clio_agent

assert Path(clio_agent.__file__).resolve().is_relative_to(sys.prefix), (
    f"Expected installed wheel under {sys.prefix}, got {clio_agent.__file__}"
)

ROOT = Path(os.environ["RUNNER_TEMP"]) / "proof-1529"
SHOTS = ROOT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
EVIDENCE_PATH = ROOT / "1529-evidence.json"

V3_HEADERS = {"X-GACT-Version": "0.3"}

PROVIDER_A_MODEL = "rate-limited-a"
PROVIDER_B_MODEL = "healthy-b"
PROVIDER_A_QUOTA_TEXT = (
    "Provider A five-hour usage limit reached; quota resets at 2026-07-01T18:00:00Z."
)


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


def _api(clio: Clio, method: str, path: str, **kwargs: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {clio.token}", **V3_HEADERS}
    extra = kwargs.pop("headers", None)
    if extra:
        headers.update(extra)
    return httpx.request(method, f"{clio.url}{path}", headers=headers, timeout=30.0, **kwargs)


def _create_session(clio: Clio, workspace_id: str, title: str) -> str:
    resp = _api(
        clio,
        "POST",
        "/v1/sessions",
        json={"workspace_id": workspace_id, "title": title},
    )
    resp.raise_for_status()
    return str(resp.json()["id"])


def _get_session(clio: Clio, sid: str) -> dict[str, Any]:
    resp = _api(clio, "GET", f"/v1/sessions/{sid}")
    resp.raise_for_status()
    return resp.json()


def _get_messages(clio: Clio, sid: str) -> list[dict[str, Any]]:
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
    clio: Clio, sid: str, expected_assistants: int, timeout: float = 45.0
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


def _open_web_session(page: Page, clio: Clio, workspace_id: str, sid: str) -> None:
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
    evidence: dict[str, Any] = {
        "installed_clio_agent": clio_agent.__file__,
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
    clio = Clio(
        ROOT / "server",
        provider_a,  # type: ignore[arg-type]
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
            "body": reg.json() if reg.headers.get("content-type", "").startswith("application/json") else reg.text[:500],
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
            tech_toggle = page.locator('[data-slot="session-transcript"]').get_by_text(
                "Technical details", exact=False
            ).first
            ui_t1_technical_text = ""
            if tech_toggle.count() > 0:
                tech_toggle.click()
                page.wait_for_timeout(400)
                ui_t1_technical_text = (
                    page.locator('[data-slot="session-transcript"]').inner_text() or ""
                )
                page.screenshot(
                    path=str(SHOTS / "s1-01b-technical-details.png"), full_page=True
                )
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
                and PROVIDER_A_QUOTA_TEXT in str((t1_asst.get("error_info") or {}).get("message", ""))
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
                    PROVIDER_A_QUOTA_TEXT in a["text"]
                    and not a["inTranscript"]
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
            # model must still refuse cleanly (never silently fall back)
            # ================================================================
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
            evidence["scenarios"]["s5_unknown_model_retry_refused"] = {
                "passed": s5_resp.status_code in {400, 422, 501},
                "http_status": s5_resp.status_code,
                "response_body": s5_resp.json()
                if s5_resp.headers.get("content-type", "").startswith("application/json")
                else s5_resp.text[:500],
            }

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

            evidence["candidate_agent_sha"] = os.environ.get("CANDIDATE_AGENT_SHA", "")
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
    print("::notice title=1529-defects::" + json.dumps(evidence["defects_found"], separators=(",", ":")))
    print(json.dumps(evidence, indent=2, default=str))

    return 0 if not evidence["defects_found"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
