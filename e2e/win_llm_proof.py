"""Hosted proof only: exercise installed CLIO with an offline vLLM-compatible peer."""

import json
import os
import select
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import clio_agent
from conftest import Clio, Model, scripted, wait_for

assert Path(clio_agent.__file__).resolve().is_relative_to(sys.prefix)
mode = sys.argv[1]
root = Path(os.environ["RUNNER_TEMP"]) / ("llm-" + mode)
guard = Path(__file__).parent / "fresh_guard"
sys.path.insert(0, str(guard))
import sitecustomize

model_id = "controlled-budget" if mode == "known" else "controlled-vllm-unspecified"
calls = []
probes = []
streams = {}
keys = {
    "reasoning_effort",
    "thinking_token_budget",
    "chat_template_kwargs",
    "thinking",
    "reasoning",
    "extra_body",
}


class Provider(scripted.Handler):
    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path in {"/models", "/v1/models"}:
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": model_id,
                            "owned_by": "vllm",
                            "object": "model",
                            "root": model_id,
                            "max_model_len": 131072,
                        }
                    ],
                },
            )
        elif path in {"/version", "/v1/version"}:
            self._json(200, {"version": "0.11.0"})
        elif path == "/metrics":
            self.send_response(200)
            payload = b"process_start_time_seconds 1770000000\n"
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            super().do_GET()

    def _complete(self, body):
        convo = scripted.Conversation(body)
        if "record_sum" in convo.offered and len(convo.offered) == 1:
            probes.append("record_sum")
            return super()._complete(body)
        label = next((w for w in convo.user.split() if w.startswith("CASE-")), "unmatched")
        row = (
            label,
            body["model"],
            body.get("stream"),
            {k: v for k, v in body.items() if k in keys},
        )
        print("POST", self.path, row, flush=True)
        calls.append(row)
        if label not in {"CASE-natural", "CASE-delayed"} or label in streams:
            return super()._complete(body)
        state = streams[label] = {
            "start": time.monotonic(),
            "sent": 0,
            "closed": False,
            "resumed": 0,
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def delta(data):
            chunk = {
                "id": "chatcmpl-controlled",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model_id,
                "choices": [{"index": 0, "delta": data, "finish_reason": None}],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        try:
            delta({"role": "assistant"})
            for _ in range(5):
                delta({"reasoning": "EARLYMARKER "})
                state["sent"] += 1
                time.sleep(0.08)
            if label == "CASE-delayed":
                (root / "delay").touch()
            while time.monotonic() - state["start"] < 75:
                if select.select([self.connection], [], [], 0.04)[0]:
                    if not self.connection.recv(1):
                        state["closed"] = "eof"
                        break
                if label == "CASE-delayed" and (root / "more").exists():
                    delta({"reasoning": "LATEFORBIDDEN "})
                    state["resumed"] += 1
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError) as exc:
            state["closed"] = type(exc).__name__
        finally:
            state["end"] = time.monotonic()
            print("STREAM", label, state, flush=True)


model = Model()
model.server.RequestHandlerClass = Provider
model.server.model = model_id
model.play(
    [
        {
            "when": {"user": "Use the record_sum tool"},
            "reply": {"calls": [{"name": "record_sum", "arguments": {"a": 21, "b": 21}}]},
        }
    ],
    default={"text": "NORMALANSWER"},
)
env = {
    "CLIO_LM_PROVIDER": "vllm",
    "CLIO_LM_MODEL": model_id,
    "CLIO_HOME_VAULT_DIR": str(root / "vault"),
    "CLIO_HOST_STATE_DIR": str(root / "host"),
    "CLIO_KIT_CACHE_DIR": str(root / "kit"),
    "HOME": str(root),
    "USERPROFILE": str(root),
    "PYTHONPATH": str(guard),
    "NO_PROXY": "localhost,127.0.0.1,::1",
    "HTTP_PROXY": "http://127.0.0.1:1",
    "HTTPS_PROXY": "http://127.0.0.1:1",
}
if mode == "watchdog":
    env.update(
        CLIO_GACT_TURN_TIMEOUT_S="7",
        CLIO_LM_INTER_TOKEN_IDLE_S="1",
        CLIO_MAX_LM_CALL_S="3",
        CLIO_ARC_LIVENESS_STOP_NO_PROGRESS_S="2",
        WORKER_PROOF=str(root),
    )
server = Clio(root, model, workspace=root / "workspace", extra_env=env)
if mode == "known":
    cat = server.home / "config" / "model-catalog.d"
    cat.mkdir(parents=True, exist_ok=True)
    (cat / "fixture.yaml").write_text(
        json.dumps(
            [
                {
                    "family": model_id,
                    "matchPatterns": [model_id],
                    "capabilities": {"reasoning": True, "chat": True},
                    "quirks": {
                        "thinking": {
                            "mechanism": "budget-tokens",
                            "budgetByLevel": {"low": 1111, "high": 3579},
                        }
                    },
                }
            ]
        )
    )


def messages():
    data = server.get(route + "/messages")
    return data["messages"] if isinstance(data, dict) else data


def submit(tag, effort):
    body = {"parts": [{"type": "text", "text": f"CASE-{tag} Reply briefly."}]}
    if effort is not None:
        body["behavior"] = {"reasoning_effort": effort}
    server.post(route + "/messages", body)


def normal(tag, effort, want):
    n = len(calls)
    count = len(messages())
    submit(tag, effort)

    def settled():
        rows = messages()
        if len(rows) >= count + 2 and server.get(route)["status"] in ("idle", "error"):
            return rows

    rows = wait_for(settled, 65, tag)
    print(
        "SETTLED",
        tag,
        server.get(route)["status"],
        [(m.get("role"), m.get("stop_reason"), m.get("error_info")) for m in rows[:2]],
    )
    assert len(calls) == n + 1 and calls[-1] == ("CASE-" + tag, model_id, True, want), calls[n:]
    assert server.get(route)["status"] == "idle"
    assert "NORMALANSWER" in json.dumps(rows[:2]) and "LATEFORBIDDEN" not in json.dumps(rows)


def timeout(tag):
    delayed = tag == "delayed"
    label = "CASE-" + tag
    n = len(calls)
    submit(tag, "low")
    state = wait_for(lambda: streams.get(label), 45, "live stream")
    if delayed:
        wait_for(
            lambda: (root / "transport-held").exists() and (root / "session-held").exists(),
            5,
            "real worker parked",
        )
        print("BEFORE", (root / "before").read_text())
        assert "clio-session-" + sid in (root / "before").read_text()
        assert "token=False alive=True cancelled=False" in (root / "before").read_text()

    def timeout_message():
        return next(
            (m for m in messages() if m.get("error_info") and m["id"] not in previous_errors), None
        )

    row = wait_for(timeout_message, 40, "watchdog settlement")
    previous_errors.add(row["id"])
    error = row["error_info"]
    print(
        "WATCHDOG",
        tag,
        round(time.monotonic() - state["start"], 2),
        error,
        server.get(route)["status"],
        state,
    )
    assert error["error"] == "provider_timeout" and error["details"]["phase"] == "execute"
    assert error["details"]["no_progress_timeout_s"] == 7
    assert state["sent"] == 5 and len(calls) == n + 1
    if delayed:
        assert error["details"]["worker_detached"] and not state["closed"]
        wait_for(
            lambda: "reason=session_worker_detached" in server.log_tail(60000),
            8,
            "worker detachment",
        )
        (root / "more").touch()
        wait_for(lambda: state["resumed"] >= 3, 3, "late provider bytes")
        (root / "session-resume").touch()
        wait_for(
            lambda: (root / "after").exists() and "cancelled=" in (root / "after").read_text(),
            4,
            "worker resumption",
        )
        print("RESUME", (root / "after").read_text())
        assert "token=True alive=True cancelled=True" in (root / "after").read_text()
        (root / "transport-resume").touch()
        wait_for(lambda: (root / "exited").exists(), 10, "same worker exited")
        assert not (root / "expired").exists()
    wait_for(lambda: state["closed"], 8, "HTTP disconnect")
    time.sleep(1.5)
    stable = next(m for m in messages() if m["id"] == row["id"])
    assert stable["error_info"] == error and stable["parts"] == row["parts"]
    assert "LATEFORBIDDEN" not in json.dumps(messages()) and len(calls) == n + 1
    print(
        "CLOSED",
        tag,
        state["closed"],
        "late writes",
        state["resumed"],
        "unchanged failure, calls",
        len(calls) - n,
    )
    normal("recovery-" + tag, None, {})
    assert next(m for m in messages() if m["id"] == row["id"])["parts"] == row["parts"]


previous_errors = set()
route = ""
try:
    print("OWNED", mode, server.port, server.core_port, model.base_url, clio_agent.__file__)
    server.start()
    wait_for(lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"], 100, "agent_ready")
    assert server.get("/v1/system/sandbox")["active"]
    lm = server.get("/v1/providers/lm")
    print(
        "LM",
        {
            k: lm.get(k)
            for k in (
                "provider_id",
                "provider",
                "model",
                "configured",
                "thinking_level",
                "thinking_effective",
            )
        },
    )
    assert lm["provider_id"] == "vllm" and lm["provider"] == "openai" and lm["model"] == model_id
    assert lm["api_base"].rstrip("/") == model.base_url
    report = server.get(
        "/v1/providers/vllm/handshake?"
        + urlencode({"api_base": model.base_url, "refresh": "true"}),
        timeout=60,
    )
    print("HANDSHAKE", report.get("models"), "probes", len(probes))
    assert any(r.get("id") == model_id for r in report["models"])
    sid = server.post(
        "/v1/sessions", {"workspace_id": "ws_default", "title": "Controlled local stream"}
    )["id"]
    route = "/v1/sessions/" + sid
    if mode == "watchdog":
        normal("warm", None, {})
        timeout("natural")
        assert (root / "installed").exists()
        timeout("delayed")
        time.sleep(2)
        assert len(calls) == 5 and not any("LATEFORBIDDEN" in str(row) for row in messages())
    else:
        for tag, effort in (
            ("unset", None),
            ("low", "low"),
            ("off", "off"),
            ("high", "high"),
            ("again", None),
        ):
            want = {}
            if mode == "known" and effort:
                want = (
                    {"chat_template_kwargs": {"enable_thinking": False}}
                    if effort == "off"
                    else {"thinking_token_budget": {"low": 1111, "high": 3579}[effort]}
                )
            elif effort not in (None, "off"):
                want = {"reasoning_effort": effort}
            normal(tag, effort, want)
    print("RESULT", mode, "turn calls", len(calls), "probe calls", len(probes))
finally:
    for owner in ("session", "transport"):
        (root / (owner + "-resume")).touch()
    try:
        if server.process and server.process.poll() is None:
            if route:
                print(
                    "FINAL",
                    server.get(route)["status"],
                    [
                        (m.get("role"), m.get("stop_reason"), str(m.get("error_info"))[:450])
                        for m in messages()[:3]
                    ],
                )
            server._remember_tree()
            server.post("/v1/server/shutdown", timeout=20)
            rc = server.process.wait(timeout=90)
            print("SHUTDOWN", mode, rc)
            assert rc == 0
            server.process = None
    finally:
        server.close()
        model.close()
        log = server.log_path().read_text(encoding="utf-8", errors="replace")
        for line in log.splitlines():
            if "PROOF_" in line or any(
                s in line
                for s in (
                    "reason=session_worker_",
                    "watchdog task did not retire",
                    "sdk stream cancelled",
                    "late_op rejected",
                    "worker_delay",
                    "malformed_local_entry",
                    "Sitecustomize",
                    "sitecustomize.py",
                )
            ):
                print(line[:350])
        print("LATE_OPS", log.count("late_op rejected"))
        assert not log.count("late_op rejected")
