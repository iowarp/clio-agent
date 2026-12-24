"""Hosted Windows synthetic proof for iowarp/clio-agent #635 and #642 on b0882e5c6.

Runs against the installed ``clio_agent`` wheel and branded ``gact-tui`` web bundle
from artifact ``win-web-product-b0882e5c6`` (no provider credentials, loopback only).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
from conftest import Clio, Model, scripted, wait_for
from playwright.sync_api import sync_playwright

import clio_agent

assert Path(clio_agent.__file__).resolve().is_relative_to(sys.prefix), (
    f"Expected installed wheel under {sys.prefix}, got {clio_agent.__file__}"
)

ROOT = Path(os.environ["RUNNER_TEMP"]) / "proof-635-642"
SHOTS = ROOT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
EVIDENCE_PATH = ROOT / "635-642-evidence.json"

V3_HEADERS = {"X-GACT-Version": "0.3"}

SYNTHETIC_MCP_SCRIPT = """import sys
from pathlib import Path
from fastmcp import FastMCP

flag_path = Path(sys.argv[1])
if flag_path.exists() and flag_path.read_text(encoding="utf-8").strip() == "FAIL":
    sys.stderr.write("synthetic mcp forced failure\\n")
    sys.exit(2)

mcp = FastMCP("synthetic-sse-mcp")

@mcp.tool()
def ping(value: str = "pong") -> str:
    return f"pong:{value}"

mcp.run(transport="stdio")
"""


@dataclass(frozen=True)
class SSEFrame:
    wire_id: int | None
    event_type: str
    data: dict[str, Any]
    received_at: float

    def summary(self) -> dict[str, Any]:
        payload = self.data.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        return {
            "wire_id": self.wire_id,
            "event_type": self.event_type,
            "data_type": self.data.get("type"),
            "replay": self.data.get("replay"),
            "entity_revision": self.data.get("entity_revision"),
            "session_id": self.data.get("session_id")
            or (self.data.get("scope") or {}).get("session_id"),
            "status": payload.get("status") or payload.get("state"),
            "reason": payload.get("reason"),
            "server_id": payload.get("server_id"),
        }


class SSECollector:
    """Thread-safe live SSE reader over real HTTP."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str],
        label: str,
    ) -> None:
        self.url = url
        self.headers = dict(headers)
        self.label = label
        self.frames: list[SSEFrame] = []
        self.error: str | None = None
        self.status_code: int | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._client = httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
        )
        self._response: httpx.Response | None = None
        self._thread = threading.Thread(target=self._run, name=f"sse-{label}", daemon=True)

    def start(self) -> "SSECollector":
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            with self._client.stream("GET", self.url, headers=self.headers) as resp:
                self._response = resp
                self.status_code = resp.status_code
                resp.raise_for_status()
                cur_id: int | None = None
                cur_event: str = ""
                cur_data: list[str] = []
                for raw_line in resp.iter_lines():
                    if self._stop.is_set():
                        break
                    line = raw_line.rstrip("\r\n")
                    if line == "":
                        if cur_data:
                            raw_json = "\n".join(cur_data)
                            try:
                                parsed = json.loads(raw_json)
                            except ValueError:
                                parsed = {"raw": raw_json}
                            frame = SSEFrame(
                                wire_id=cur_id,
                                event_type=cur_event or str(parsed.get("type") or ""),
                                data=parsed if isinstance(parsed, dict) else {"value": parsed},
                                received_at=time.monotonic(),
                            )
                            with self._cond:
                                self.frames.append(frame)
                                self._cond.notify_all()
                        cur_id = None
                        cur_event = ""
                        cur_data = []
                        continue
                    if line.startswith(":"):
                        continue
                    field, sep, value = line.partition(":")
                    if not sep:
                        continue
                    if value.startswith(" "):
                        value = value[1:]
                    if field == "id":
                        try:
                            cur_id = int(value)
                        except ValueError:
                            cur_id = None
                    elif field == "event":
                        cur_event = value
                    elif field == "data":
                        cur_data.append(value)
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                with self._cond:
                    self.error = repr(exc)
                    self._cond.notify_all()

    def wait_for(
        self,
        predicate: Callable[[list[SSEFrame]], Any],
        *,
        timeout: float = 15.0,
        what: str = "SSE condition",
    ) -> Any:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if self.error is not None:
                    raise AssertionError(f"SSE[{self.label}] failed: {self.error}")
                val = predicate(self.frames)
                if val:
                    return val
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    seen = [f.summary() for f in self.frames[-20:]]
                    raise AssertionError(
                        f"Timed out after {timeout:.1f}s waiting for {what} on SSE[{self.label}]; "
                        f"seen={json.dumps(seen)}"
                    )
                self._cond.wait(timeout=min(remaining, 0.25))

    def snapshot(self) -> list[SSEFrame]:
        with self._cond:
            return list(self.frames)

    def close(self) -> None:
        self._stop.set()
        resp = self._response
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass
        self._thread.join(timeout=3.0)


def _post_turn(server: Clio, sid: str, prompt: str) -> None:
    resp = httpx.post(
        f"{server.url}/v1/sessions/{sid}/messages",
        headers=server._headers(),
        json={"parts": [{"type": "text", "text": prompt}]},
        timeout=30.0,
    )
    resp.raise_for_status()


def _post_turn_and_wait_idle(
    server: Clio, model: Model, sid: str, prompt: str, timeout: float = 90.0
) -> dict[str, Any]:
    start_reqs = len(model.requests())
    _post_turn(server, sid, prompt)

    def _done() -> dict[str, Any] | None:
        if len(model.requests()) <= start_reqs:
            return None
        row = server.get(f"/v1/sessions/{sid}")
        if row.get("status") not in {"running", "stopping"}:
            return row
        return None

    row = wait_for(_done, timeout, f"session {sid} settle after turn")
    assert row["status"] == "idle", f"Expected idle for {sid}, got {row}"
    return row


def _get_v3(server: Clio, path: str) -> dict[str, Any]:
    resp = httpx.get(
        server.url + path,
        headers={**server._headers(), **V3_HEADERS},
        timeout=20.0,
    )
    resp.raise_for_status()
    return resp.json()


def _is_session_scoped_event_for(frame: SSEFrame, sid: str) -> bool:
    if frame.wire_id == 0:
        return False
    if frame.event_type in {"server.connected", "stream.live", "server.heartbeat"}:
        return False
    data = frame.data
    if data.get("session_id") == sid:
        return True
    scope = data.get("scope")
    if isinstance(scope, dict) and scope.get("session_id") == sid:
        return True
    payload = data.get("payload")
    if isinstance(payload, dict) and payload.get("session_id") == sid:
        return True
    return False


def _run_playwright_checks(
    server: Clio,
    *,
    sid_a: str,
    sid_b: str,
    mcp_id: str,
    mcp_flag: Path,
) -> dict[str, Any]:
    sse_requests: list[dict[str, Any]] = []
    mcp_requests: list[dict[str, Any]] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    observer_script = """
    (() => {
      window.__clioStatusEvents = [];
      window.__clioAriaBusyEvents = [];
      const describe = (el) => ({
        tag: el.tagName,
        role: el.getAttribute('role'),
        dataStatus: el.getAttribute('data-status'),
        dataState: el.getAttribute('data-state'),
        ariaLabel: el.getAttribute('aria-label'),
        text: (el.textContent || '').trim().slice(0, 80),
      });
      const check = (reason) => {
        const stopBtns = Array.from(document.querySelectorAll('button')).filter((b) => {
          const label = ((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '') + ' ' + (b.textContent || '')).trim();
          return /^stop\\b|stop generating|cancel turn|interrupt/i.test(label);
        });
        const runningNodes = Array.from(document.querySelectorAll('[data-status="running"], [data-state="running"]'));
        const busyNodes = Array.from(document.querySelectorAll('[aria-busy="true"]'));
        if (stopBtns.length > 0 || runningNodes.length > 0) {
          window.__clioStatusEvents.push({
            at: Date.now(),
            path: location.pathname,
            reason,
            stopCount: stopBtns.length,
            stopLabels: stopBtns.map((b) => (b.getAttribute('aria-label') || b.textContent || '').trim()).slice(0, 5),
            runningNodes: runningNodes.map(describe).slice(0, 5),
          });
        }
        if (busyNodes.length > 0 && window.__clioAriaBusyEvents.length < 10) {
          window.__clioAriaBusyEvents.push({
            at: Date.now(),
            path: location.pathname,
            reason,
            nodes: busyNodes.map(describe).slice(0, 5),
          });
        }
      };
      const obs = new MutationObserver(() => check('mutation'));
      const attach = () => {
        if (!document.documentElement) return;
        obs.observe(document.documentElement, { childList: true, subtree: true, attributes: true });
        check('init');
      };
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', attach);
      } else {
        attach();
      }
    })();
    """

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            service_workers="block",
        )
        context.add_init_script(observer_script)
        context.route(
            "**/*",
            lambda route: (
                route.continue_()
                if urlsplit(route.request.url).hostname == "127.0.0.1"
                else route.abort()
            ),
        )
        page = context.new_page()
        page.set_default_timeout(20000)
        page.on(
            "request",
            lambda req: (
                sse_requests.append(
                    {
                        "url": req.url,
                        "last_event_id": req.headers.get("last-event-id"),
                        "x_gact_version": req.headers.get("x-gact-version"),
                    }
                )
                if "/events" in urlsplit(req.url).path
                else (
                    mcp_requests.append({"method": req.method, "url": req.url})
                    if "/v1/mcp" in urlsplit(req.url).path
                    else None
                )
            ),
        )
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        try:
            url_a = f"{server.url}/workspaces/ws_default/sessions/{sid_a}"
            url_b = f"{server.url}/workspaces/ws_default/sessions/{sid_b}"

            page.goto(url_a, wait_until="domcontentloaded")
            endpoint = page.locator("#endpoint")
            alpha_text = page.get_by_text("Alpha reply from scripted model.").first
            endpoint.or_(alpha_text).first.wait_for(timeout=60000)
            if endpoint.is_visible():
                endpoint.fill(server.url)
                if page.locator("#service-name").is_visible():
                    page.locator("#service-name").fill("CLIO")
                page.get_by_role("button", name="Connect", exact=True).click()
                endpoint.wait_for(state="hidden", timeout=20000)
                page.goto(url_a, wait_until="domcontentloaded")
                alpha_text.wait_for(timeout=30000)
            page.wait_for_timeout(1500)
            initial_obs = page.evaluate("() => window.__clioStatusEvents || []")
            page.screenshot(path=str(SHOTS / "01-session-a-initial.png"))

            # Navigate to Session B via sidebar link if visible, else goto
            link_b = page.get_by_text("Session B Beta").first
            if link_b.is_visible():
                link_b.click()
            else:
                page.goto(url_b, wait_until="domcontentloaded")
            page.get_by_text("Beta reply from scripted model.").first.wait_for(timeout=30000)
            page.wait_for_timeout(1500)
            page.screenshot(path=str(SHOTS / "02-session-b.png"))

            # Revisit finished Session A via sidebar link (SPA revisit) and reset observer first
            page.evaluate("() => { window.__clioStatusEvents = []; }")
            sse_count_before_revisit = len(sse_requests)
            link_a = page.get_by_text("Session A Alpha").first
            if link_a.is_visible():
                link_a.click()
                revisit_via = "sidebar_click"
            else:
                page.goto(url_a, wait_until="domcontentloaded")
                revisit_via = "goto"
            alpha_text.wait_for(timeout=30000)
            page.wait_for_timeout(2000)
            revisit_obs = page.evaluate("() => window.__clioStatusEvents || []")
            revisit_sse = sse_requests[sse_count_before_revisit:]
            page.screenshot(path=str(SHOTS / "03-session-a-revisit.png"))

            # Full page reload on finished Session A
            sse_count_before_reload = len(sse_requests)
            page.reload(wait_until="domcontentloaded")
            alpha_text.wait_for(timeout=30000)
            page.wait_for_timeout(2000)
            reload_obs = page.evaluate("() => window.__clioStatusEvents || []")
            reload_aria_busy = page.evaluate("() => window.__clioAriaBusyEvents || []")
            reload_sse = sse_requests[sse_count_before_reload:]
            page.screenshot(path=str(SHOTS / "04-session-a-reload.png"))

            # Observe UI reaction while Session A is open and global MCP reconnect events fire
            mcp_req_before = len(mcp_requests)
            mcp_flag.write_text("FAIL", encoding="utf-8")
            r_err = httpx.post(
                f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
                headers=server._headers(),
                timeout=30.0,
            )
            assert r_err.status_code == 502, f"Expected 502, got {r_err.status_code}: {r_err.text}"
            page.wait_for_timeout(1200)

            mcp_flag.write_text("OK", encoding="utf-8")
            r_ok = httpx.post(
                f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
                headers=server._headers(),
                timeout=30.0,
            )
            assert r_ok.status_code == 200, f"Expected 200, got {r_ok.status_code}: {r_ok.text}"
            page.wait_for_timeout(1500)
            mcp_req_after = mcp_requests[mcp_req_before:]
            toast_text = page.locator("[data-sonner-toast]").all_inner_texts()
            page.screenshot(path=str(SHOTS / "05-session-a-after-global-mcp.png"))

            assert not revisit_obs, f"Running status regressed on revisit: {revisit_obs}"
            assert not reload_obs, f"Running status regressed on reload: {reload_obs}"
            assert not page_errors, f"Page errors in Web UI: {page_errors}"
            assert not console_errors, f"Console errors in Web UI: {console_errors}"

            return {
                "revisit_via": revisit_via,
                "initial_running_observations": initial_obs,
                "revisit_running_observations": revisit_obs,
                "reload_running_observations": reload_obs,
                "reload_aria_busy_observations": reload_aria_busy,
                "all_sse_requests": sse_requests,
                "revisit_sse_requests": revisit_sse,
                "reload_sse_requests": reload_sse,
                "mcp_requests_triggered_by_global_events": mcp_req_after,
                "toasts_after_global_mcp_events": toast_text,
                "console_errors": console_errors,
                "page_errors": page_errors,
            }
        finally:
            context.close()
            browser.close()


def main() -> None:
    crash_entered = threading.Event()
    crash_release = threading.Event()

    class ProofHandler(scripted.Handler):
        def _complete(self, body: dict[str, Any]) -> None:
            conv = scripted.Conversation(body)
            if "HOLD_FOR_CRASH" in conv.user:
                crash_entered.set()
                crash_release.wait(timeout=30.0)
            super()._complete(body)

    model = Model()
    model.server.RequestHandlerClass = ProofHandler
    model.play(
        [
            {
                "when": {"user": "Say alpha", "step": 0},
                "reply": {"text": "Alpha reply from scripted model."},
            },
            {
                "when": {"user": "Say beta", "step": 0},
                "reply": {"text": "Beta reply from scripted model."},
            },
            {
                "when": {"user": "HOLD_FOR_CRASH", "step": 0},
                "reply": {"text": "Should never finish before crash."},
            },
        ],
        default={"text": "Synthetic fallback reply."},
    )

    mcp_dir = ROOT / "mcp"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    mcp_script = mcp_dir / "synthetic_mcp.py"
    mcp_flag = mcp_dir / "state.flag"
    mcp_script.write_text(SYNTHETIC_MCP_SCRIPT, encoding="utf-8")
    mcp_flag.write_text("OK", encoding="utf-8")

    env = {
        "USERPROFILE": str(ROOT),
        "HOME": str(ROOT),
        "CLIO_HOST_STATE_DIR": str(ROOT / "coordination"),
        "CLIO_KIT_CACHE_DIR": str(ROOT / "kit"),
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
    }
    server = Clio(ROOT, model, workspace=ROOT / "workspace", extra_env=env)
    evidence: dict[str, Any] = {
        "installed_clio_agent": clio_agent.__file__,
        "web_dir": os.environ.get("CLIO_WEB_DIR", ""),
    }

    collectors: list[SSECollector] = []
    try:
        server.start()
        wait_for(
            lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"],
            80,
            "agent_ready",
        )
        print("SERVER READY on port", server.port, "installed", clio_agent.__file__)

        # Create Session A & Session B
        sid_a = server.post(
            "/v1/sessions", {"workspace_id": "ws_default", "title": "Session A Alpha"}
        )["id"]
        sid_b = server.post(
            "/v1/sessions", {"workspace_id": "ws_default", "title": "Session B Beta"}
        )["id"]
        evidence["sessions"] = {"a": sid_a, "b": sid_b}

        # Install synthetic external stdio MCP server
        install_resp = httpx.post(
            f"{server.url}/v1/mcp/servers",
            headers=server._headers(),
            json={
                "name": "synthetic-sse-mcp",
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(mcp_script), str(mcp_flag)],
            },
            timeout=30.0,
        )
        install_resp.raise_for_status()
        mcp_row = install_resp.json()
        mcp_id = mcp_row["id"]
        assert mcp_row["status"] == "ready" and "ping" in mcp_row.get("tools", []), mcp_row
        evidence["synthetic_mcp"] = mcp_row
        print("INSTALLED SYNTHETIC MCP", mcp_id, mcp_row.get("tools"))

        # ------------------------------------------------------------------ #
        # PART 1: Live global session_id="" fan-out + session isolation (#635)
        # ------------------------------------------------------------------ #
        s_a_v2 = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers=server._headers(),
            label="A-v2-live",
        ).start()
        s_a_v3 = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS},
            label="A-v3-live",
        ).start()
        s_b_v3 = SSECollector(
            f"{server.url}/v1/sessions/{sid_b}/events",
            headers={**server._headers(), **V3_HEADERS},
            label="B-v3-live",
        ).start()
        s_global_v3 = SSECollector(
            f"{server.url}/v1/events",
            headers={**server._headers(), **V3_HEADERS},
            label="global-v3-live",
        ).start()
        collectors.extend([s_a_v2, s_a_v3, s_b_v3, s_global_v3])

        s_a_v2.wait_for(
            lambda fs: [f.event_type for f in fs[:2]] == ["server.connected", "session.snapshot"],
            what="A-v2 preamble",
        )
        s_a_v3.wait_for(
            lambda fs: [f.event_type for f in fs[:2]] == ["stream.live", "session.upserted"],
            what="A-v3 preamble",
        )
        s_b_v3.wait_for(
            lambda fs: [f.event_type for f in fs[:2]] == ["stream.live", "session.upserted"],
            what="B-v3 preamble",
        )
        s_global_v3.wait_for(
            lambda fs: len(fs) >= 1 and fs[0].event_type == "stream.live",
            what="global-v3 preamble",
        )
        assert all(f.wire_id == 0 for f in s_a_v2.snapshot()[:2])
        assert all(f.wire_id == 0 for f in s_a_v3.snapshot()[:2])
        assert s_a_v2.snapshot()[1].data["payload"]["authoritative"] is True

        # 1a. Run Session A turn -> verify live delivery on A, zero leakage to B
        _post_turn_and_wait_idle(server, model, sid_a, "Say alpha")
        s_a_v2.wait_for(
            lambda fs: any(
                f.event_type == "session.status_changed"
                and (f.data.get("payload") or {}).get("status") == "idle"
                for f in fs
            ),
            timeout=30.0,
            what="A-v2 idle status",
        )
        s_a_v3.wait_for(
            lambda fs: any(
                f.event_type == "session.upserted"
                and f.wire_id
                and f.wire_id > 0
                and (f.data.get("payload") or {}).get("state") == "completed"
                for f in fs
            ),
            timeout=30.0,
            what="A-v3 completed status",
        )
        time.sleep(0.5)
        leaked_a_to_b = [
            f.summary() for f in s_b_v3.snapshot() if _is_session_scoped_event_for(f, sid_a)
        ]
        assert not leaked_a_to_b, f"Session A events leaked to Session B: {leaked_a_to_b}"
        assert all(not f.data.get("replay") for f in s_a_v2.snapshot() if (f.wire_id or 0) > 0)
        assert all(not f.data.get("replay") for f in s_a_v3.snapshot() if (f.wire_id or 0) > 0)

        # 1b. Trigger REAL global mcp.server.reconnected (session_id="")
        rec_resp = httpx.post(
            f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
            headers=server._headers(),
            timeout=30.0,
        )
        rec_resp.raise_for_status()

        def _find_mcp_event(kind: str, frames: list[SSEFrame]) -> SSEFrame | None:
            for f in frames:
                if (
                    f.event_type == kind
                    and (f.data.get("payload") or {}).get("server_id") == mcp_id
                ):
                    return f
            return None

        rec_a_v2 = s_a_v2.wait_for(
            lambda fs: _find_mcp_event("mcp.server.reconnected", fs),
            what="mcp.server.reconnected on A-v2",
        )
        rec_a_v3 = s_a_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.reconnected", fs),
            what="mcp.server.reconnected on A-v3",
        )
        rec_b_v3 = s_b_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.reconnected", fs),
            what="mcp.server.reconnected on B-v3",
        )
        rec_g_v3 = s_global_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.reconnected", fs),
            what="mcp.server.reconnected on global-v3",
        )
        id_rec = rec_a_v3.wire_id
        assert id_rec and id_rec > 0
        assert {rec_a_v2.wire_id, rec_a_v3.wire_id, rec_b_v3.wire_id, rec_g_v3.wire_id} == {id_rec}
        assert all("replay" not in f.data for f in (rec_a_v2, rec_a_v3, rec_b_v3, rec_g_v3)), (
            "Live global fan-out must not carry replay flag"
        )

        # 1c. Trigger REAL global mcp.server.error (session_id="")
        mcp_flag.write_text("FAIL", encoding="utf-8")
        err_resp = httpx.post(
            f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
            headers=server._headers(),
            timeout=30.0,
        )
        assert err_resp.status_code == 502, (
            f"Expected 502, got {err_resp.status_code}: {err_resp.text}"
        )

        err_a_v2 = s_a_v2.wait_for(
            lambda fs: _find_mcp_event("mcp.server.error", fs),
            what="mcp.server.error on A-v2",
        )
        err_a_v3 = s_a_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.error", fs),
            what="mcp.server.error on A-v3",
        )
        err_b_v3 = s_b_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.error", fs),
            what="mcp.server.error on B-v3",
        )
        err_g_v3 = s_global_v3.wait_for(
            lambda fs: _find_mcp_event("mcp.server.error", fs),
            what="mcp.server.error on global-v3",
        )
        id_err = err_a_v3.wire_id
        assert id_err and id_err > id_rec
        assert {err_a_v2.wire_id, err_a_v3.wire_id, err_b_v3.wire_id, err_g_v3.wire_id} == {id_err}
        assert all("replay" not in f.data for f in (err_a_v2, err_a_v3, err_b_v3, err_g_v3))

        # 1d. Run Session B turn -> verify live delivery on B, zero leakage to A
        _post_turn_and_wait_idle(server, model, sid_b, "Say beta")
        s_b_v3.wait_for(
            lambda fs: any(
                f.event_type == "session.upserted"
                and (f.wire_id or 0) > id_err
                and (f.data.get("payload") or {}).get("state") == "completed"
                for f in fs
            ),
            timeout=30.0,
            what="B-v3 completed status",
        )
        time.sleep(0.5)
        leaked_b_to_a = [
            f.summary() for f in s_a_v3.snapshot() if _is_session_scoped_event_for(f, sid_b)
        ]
        assert not leaked_b_to_a, f"Session B events leaked to Session A: {leaked_b_to_a}"

        evidence["part1_live_fanout_and_isolation"] = {
            "id_reconnected": id_rec,
            "id_error": id_err,
            "leaked_a_to_b": leaked_a_to_b,
            "leaked_b_to_a": leaked_b_to_a,
            "a_v2_count": len(s_a_v2.snapshot()),
            "a_v3_count": len(s_a_v3.snapshot()),
            "b_v3_count": len(s_b_v3.snapshot()),
            "global_v3_count": len(s_global_v3.snapshot()),
        }
        print("PART 1 PASS:", json.dumps(evidence["part1_live_fanout_and_isolation"]))
        print("::notice::PART1=" + json.dumps(evidence["part1_live_fanout_and_isolation"]))

        for c in collectors:
            c.close()
        collectors.clear()

        # ------------------------------------------------------------------ #
        # PART 2: Reconnect / Last-Event-ID & merged replay (#635 + #642)
        # ------------------------------------------------------------------ #
        a_msg_state = server.get(f"/v1/sessions/{sid_a}/message-state")
        a_msgs_v3 = _get_v3(server, f"/v1/sessions/{sid_a}/messages")
        a_next_cursor = int(a_msg_state["next_cursor"])
        a_v3_cursor = int(a_msgs_v3["cursor"])
        assert a_next_cursor == a_v3_cursor, (a_next_cursor, a_v3_cursor)
        assert a_next_cursor >= id_err, (a_next_cursor, id_err)

        # 2a. Full replay from Last-Event-ID: 0 on Session A (v2 and v3)
        r_a_v2 = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), "Last-Event-ID": "0"},
            label="A-v2-replay-0",
        ).start()
        r_a_v3 = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS, "Last-Event-ID": "0"},
            label="A-v3-replay-0",
        ).start()
        collectors.extend([r_a_v2, r_a_v3])

        r_a_v2.wait_for(
            lambda fs: any(f.wire_id == id_err for f in fs),
            what="A-v2 full replay through id_err",
        )
        r_a_v3.wait_for(
            lambda fs: any(f.wire_id == id_err for f in fs),
            what="A-v3 full replay through id_err",
        )
        time.sleep(0.3)

        v2_frames = r_a_v2.snapshot()
        v3_frames = r_a_v3.snapshot()
        v2_replayed = [f for f in v2_frames[2:] if (f.wire_id or 0) > 0]
        v3_replayed = [f for f in v3_frames[2:] if (f.wire_id or 0) > 0]
        v2_ids = [f.wire_id for f in v2_replayed]
        v3_ids = [f.wire_id for f in v3_replayed]
        assert v2_ids == sorted(v2_ids) and len(v2_ids) == len(set(v2_ids)), v2_ids
        assert v3_ids == sorted(v3_ids) and len(v3_ids) == len(set(v3_ids)), v3_ids
        assert {id_rec, id_err}.issubset(set(v2_ids)), v2_ids
        assert {id_rec, id_err}.issubset(set(v3_ids)), v3_ids
        assert all(f.data.get("replay") is True for f in v2_replayed), [
            f.summary() for f in v2_replayed if f.data.get("replay") is not True
        ]
        assert all(f.data.get("replay") is True for f in v3_replayed), [
            f.summary() for f in v3_replayed if f.data.get("replay") is not True
        ]
        assert not any(_is_session_scoped_event_for(f, sid_b) for f in v3_replayed)

        # #642 wire check on finished Session A full replay from 0:
        preamble_v3 = v3_frames[1]
        assert preamble_v3.event_type == "session.upserted"
        assert preamble_v3.wire_id == 0
        assert preamble_v3.data["entity_revision"] == a_next_cursor
        assert preamble_v3.data["payload"]["state"] == "completed"
        replayed_v3_session_upserts = [
            f.summary() for f in v3_replayed if f.event_type == "session.upserted"
        ]
        assert replayed_v3_session_upserts, "Expected replayed session.upserted frames"
        assert all(
            row["status"] == "completed"
            and row["replay"] is True
            and int(row["entity_revision"]) <= a_next_cursor
            for row in replayed_v3_session_upserts
        ), f"Stale non-completed or higher-revision upsert on replay: {replayed_v3_session_upserts}"

        preamble_v2 = v2_frames[1]
        assert preamble_v2.event_type == "session.snapshot"
        assert preamble_v2.data["payload"]["authoritative"] is True
        assert preamble_v2.data["payload"]["status"] == "idle"
        replayed_v2_statuses = [
            f.summary() for f in v2_replayed if f.event_type == "session.status_changed"
        ]
        assert replayed_v2_statuses and all(r["replay"] is True for r in replayed_v2_statuses)
        assert replayed_v2_statuses[-1]["status"] == "idle"

        r_a_v2.close()
        r_a_v3.close()
        collectors.clear()

        # 2b. Mid-stream Last-Event-ID: id_rec -> zero duplicate of id_rec, replays id_err, then live!
        r_mid = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS, "Last-Event-ID": str(id_rec)},
            label="A-v3-replay-mid",
        ).start()
        collectors.append(r_mid)
        r_mid.wait_for(
            lambda fs: any(f.wire_id == id_err for f in fs),
            what="A-v3 mid-resume id_err",
        )
        mid_replayed = [f for f in r_mid.snapshot()[2:] if (f.wire_id or 0) > 0]
        assert all((f.wire_id or 0) > id_rec for f in mid_replayed), [
            f.summary() for f in mid_replayed
        ]
        assert all(f.data.get("replay") is True for f in mid_replayed)
        assert not any(_is_session_scoped_event_for(f, sid_b) for f in mid_replayed)

        # Trigger a fresh live reconnect while r_mid is open
        mcp_flag.write_text("OK", encoding="utf-8")
        rec2_resp = httpx.post(
            f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
            headers=server._headers(),
            timeout=30.0,
        )
        rec2_resp.raise_for_status()
        live_after_mid = r_mid.wait_for(
            lambda fs: next(
                (
                    f
                    for f in fs
                    if f.event_type == "mcp.server.reconnected" and (f.wire_id or 0) > id_err
                ),
                None,
            ),
            what="live mcp.server.reconnected after mid resume",
        )
        id_rec2 = live_after_mid.wire_id
        assert id_rec2 and id_rec2 > id_err and "replay" not in live_after_mid.data
        r_mid.close()
        collectors.clear()

        # 2c. Head-cursor live-only reconnect (Last-Event-ID = next_cursor) -> ZERO replay, live works!
        head_cursor = int(server.get(f"/v1/sessions/{sid_a}/message-state")["next_cursor"])
        assert head_cursor >= id_rec2
        r_head = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS, "Last-Event-ID": str(head_cursor)},
            label="A-v3-head-only",
        ).start()
        collectors.append(r_head)
        r_head.wait_for(
            lambda fs: len(fs) >= 2 and fs[1].event_type == "session.upserted",
            what="A-v3 head preamble",
        )
        time.sleep(0.4)
        assert len(r_head.snapshot()) == 2, [f.summary() for f in r_head.snapshot()]
        assert r_head.snapshot()[1].data["entity_revision"] == head_cursor
        assert r_head.snapshot()[1].data["payload"]["state"] == "completed"

        rec3_resp = httpx.post(
            f"{server.url}/v1/mcp/servers/{mcp_id}/reconnect",
            headers=server._headers(),
            timeout=30.0,
        )
        rec3_resp.raise_for_status()
        live_after_head = r_head.wait_for(
            lambda fs: next(
                (
                    f
                    for f in fs
                    if f.event_type == "mcp.server.reconnected" and (f.wire_id or 0) > head_cursor
                ),
                None,
            ),
            what="live event on head-only stream",
        )
        assert "replay" not in live_after_head.data
        r_head.close()
        collectors.clear()

        # 2d. Beyond-head cursor (999999) -> v3 emits stream.gap(cursor_epoch_reset) + replays
        r_gap = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS, "Last-Event-ID": "999999"},
            label="A-v3-epoch-reset",
        ).start()
        collectors.append(r_gap)
        gap_frame = r_gap.wait_for(
            lambda fs: next((f for f in fs if f.event_type == "stream.gap"), None),
            what="stream.gap cursor_epoch_reset",
        )
        assert gap_frame.wire_id == 0
        assert gap_frame.data["payload"]["reason"] == "cursor_epoch_reset"
        assert gap_frame.data["payload"]["requested_cursor"] == "999999"
        r_gap.wait_for(
            lambda fs: any(f.wire_id == live_after_head.wire_id for f in fs),
            what="replay after cursor_epoch_reset",
        )
        r_gap.close()
        collectors.clear()

        evidence["part2_reconnect_and_replay"] = {
            "a_next_cursor_before_rec2": a_next_cursor,
            "v2_replayed_ids": v2_ids,
            "v3_replayed_ids": v3_ids,
            "v3_replayed_session_upserts": replayed_v3_session_upserts,
            "v2_replayed_status_changes": replayed_v2_statuses,
            "mid_resume_replayed_ids": [f.wire_id for f in mid_replayed],
            "live_after_mid_id": id_rec2,
            "head_cursor_live_id": live_after_head.wire_id,
            "epoch_reset_gap": gap_frame.summary(),
        }
        print("PART 2 PASS:", json.dumps(evidence["part2_reconnect_and_replay"]))
        print("::notice::PART2=" + json.dumps(evidence["part2_reconnect_and_replay"]))

        # ------------------------------------------------------------------ #
        # PART 3: Real Installed Branded Web UI Revisit + Live Global Observe
        # ------------------------------------------------------------------ #
        ui_evidence = _run_playwright_checks(
            server,
            sid_a=sid_a,
            sid_b=sid_b,
            mcp_id=mcp_id,
            mcp_flag=mcp_flag,
        )
        evidence["part3_web_ui_revisit_and_global_mcp"] = ui_evidence
        print("PART 3 PASS:", json.dumps(ui_evidence))
        print("::notice::PART3=" + json.dumps(ui_evidence))

        # ------------------------------------------------------------------ #
        # PART 4: Real Crash/Restart Stale `running` Recovery + Post-Restart Cursor
        # ------------------------------------------------------------------ #
        pre_restart_a_head = int(server.get(f"/v1/sessions/{sid_a}/message-state")["next_cursor"])
        sid_c = server.post(
            "/v1/sessions", {"workspace_id": "ws_default", "title": "Session C Crash"}
        )["id"]
        _post_turn(server, sid_c, "HOLD_FOR_CRASH")
        assert crash_entered.wait(timeout=45.0), "Scripted model never entered HOLD_FOR_CRASH"
        wait_for(
            lambda: server.get(f"/v1/sessions/{sid_c}").get("status") == "running",
            15.0,
            "Session C running before crash",
        )
        pre_crash_c_v3 = _get_v3(server, f"/v1/sessions/{sid_c}")
        assert pre_crash_c_v3["state"] == "running", pre_crash_c_v3

        # Hard kill while Session C is running, then restart on same store
        server.kill()
        crash_release.set()
        server.start()
        wait_for(
            lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"],
            80,
            "agent_ready after restart",
        )

        post_c_v2 = server.get(f"/v1/sessions/{sid_c}")
        post_c_v3 = _get_v3(server, f"/v1/sessions/{sid_c}")
        post_a_v2 = server.get(f"/v1/sessions/{sid_a}")
        post_a_v3 = _get_v3(server, f"/v1/sessions/{sid_a}")
        post_b_v3 = _get_v3(server, f"/v1/sessions/{sid_b}")

        assert post_c_v2["status"] == "error", post_c_v2
        assert post_c_v3["state"] == "failed", post_c_v3
        interruption = (post_c_v2.get("metadata") or {}).get("restart_interruption")
        assert interruption and interruption.get("reason") == "server_restart_interrupted", (
            post_c_v2
        )
        assert post_a_v2["status"] == "idle" and post_a_v3["state"] == "completed", (
            post_a_v2,
            post_a_v3,
        )
        assert post_b_v3["state"] == "completed", post_b_v3

        # Verify SSE snapshot on crashed Session C reports failed, NOT running
        r_c_post = SSECollector(
            f"{server.url}/v1/sessions/{sid_c}/events",
            headers={**server._headers(), **V3_HEADERS},
            label="C-v3-post-restart",
        ).start()
        collectors.append(r_c_post)
        r_c_post.wait_for(
            lambda fs: len(fs) >= 2 and fs[1].event_type == "session.upserted",
            what="C-v3 post-restart preamble",
        )
        assert r_c_post.snapshot()[1].data["payload"]["state"] == "failed"
        r_c_post.close()
        collectors.clear()

        # Verify revisiting Session A after restart with pre-restart cursor gets cursor_epoch_reset
        r_a_post = SSECollector(
            f"{server.url}/v1/sessions/{sid_a}/events",
            headers={**server._headers(), **V3_HEADERS, "Last-Event-ID": str(pre_restart_a_head)},
            label="A-v3-post-restart-cursor",
        ).start()
        collectors.append(r_a_post)
        post_gap = r_a_post.wait_for(
            lambda fs: next((f for f in fs if f.event_type == "stream.gap"), None),
            what="A-v3 post-restart cursor_epoch_reset",
        )
        assert post_gap.data["payload"]["reason"] == "cursor_epoch_reset"
        assert r_a_post.snapshot()[1].data["payload"]["state"] == "completed"
        r_a_post.close()
        collectors.clear()

        evidence["part4_restart_recovery"] = {
            "session_c_id": sid_c,
            "post_c_v2_status": post_c_v2["status"],
            "post_c_v3_state": post_c_v3["state"],
            "restart_interruption": interruption,
            "post_a_v3_state": post_a_v3["state"],
            "post_b_v3_state": post_b_v3["state"],
            "pre_restart_a_head": pre_restart_a_head,
            "post_restart_gap": post_gap.summary(),
        }
        print("PART 4 PASS:", json.dumps(evidence["part4_restart_recovery"]))
        print("::notice::PART4=" + json.dumps(evidence["part4_restart_recovery"]))

        EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        print("ALL #635/#642 SYNTHETIC PROOF CHECKS PASSED")
    except Exception as exc:
        print("::error::PROOF_FAILED=" + repr(exc).replace("\n", " ")[:1200])
        raise
    finally:
        crash_release.set()
        for c in collectors:
            c.close()
        if not EVIDENCE_PATH.exists():
            EVIDENCE_PATH.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
        try:
            server.close()
        finally:
            model.close()


if __name__ == "__main__":
    main()
