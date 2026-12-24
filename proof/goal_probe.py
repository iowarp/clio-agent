#!/usr/bin/env python3
"""Hosted Windows reproof on real clio-agent serve + real clio-core (NO prewarming).

Proves on 709069a5e:
1. Unprewarmed first-process cold 17-session multi-branch study:
   - 0 loop-thread clio-core reads/writes, 32 open checks forwarded to judge.
   - Pre-judge /v1/health & /events latency has NO 201ms tiktoken/GIL spike.
   - Judge /v1/health & /events remain responsive.
2. Second cold 17-session study (steady-state cold comparison).
3. Deferred Stop -> Approved (goal already met, max_goal_iters=3) + duplicate resolve:
   - Suspended: judge_calls == 0, goal active/uncleared.
   - Approved: settles without correction turn, judges ONCE, clears goal_met.
   - Duplicate resolve: judge_calls remains 1.
4. Deferred Stop -> Approved (goal unmet -> redrive -> met, max_goal_iters=3):
   - Turn 1 judged once (met=False) -> redrive Turn 2 -> Turn 2 judged once (met=True).
5. Deferred Stop -> Denied (last-iteration case, max_goal_iters=1):
   - Turn 1 NOT judged; only correction Turn 2 judged ONCE; clears goal_met with iters_elapsed == 1.
6. Deferred Stop -> Cancelled while suspended (+ stale late approval rejected):
   - judge_calls == 0, main_turns == 1, goal cleared, gate cleared; stale allow stays 0 judges.
7. Regressions: direct Stop deny_once (max_goal_iters=1) + ordinary non-study unmet->redrive->met.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import psutil

MODEL_ID = "clio-probe-model"
STOP_SLEEP_S = 0.5
JUDGE_SLEEP_S = 1.2
PROBE_INTERVAL_S = 0.025
SETTLE_HOLD_S = 3.0
READY_TIMEOUT_S = 240.0
TURN_TIMEOUT_S = 120.0
BRANCH_COUNT = 16
MARKETPLACE_ROW = "default_marketplace"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _free_core_port_block(span: int = 5) -> int:
    floor, ceiling = 20_000, 32_000
    for _ in range(400):
        base = floor + secrets.randbelow(ceiling - floor - span)
        with ExitStack() as stack:
            try:
                for offset in range(span):
                    stack.enter_context(socket.socket()).bind(("0.0.0.0", base + offset))
            except OSError:
                continue
            return base
    raise RuntimeError("no free 5-port block for clio-core")


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return "" if content is None else str(content)


class ControlledModelServer:
    """OpenAI-compatible mock server with configurable turn receipt mode and judge inspection."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.receipt_mode = "first_turn"
        self.judge_windows: list[dict[str, Any]] = []
        self.main_turns: list[dict[str, Any]] = []
        self.aux_calls: list[dict[str, Any]] = []

        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send_json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if not length:
                    return {}
                data = json.loads(self.rfile.read(length) or b"{}")
                return data if isinstance(data, dict) else {}

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0].rstrip("/")
                if path in {"/v1/models", "/models"}:
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": MODEL_ID,
                                    "object": "model",
                                    "owned_by": "clio-probe",
                                    "context_length": 131072,
                                    "max_context_length": 131072,
                                }
                            ],
                        },
                    )
                elif path == "/api/v0/models":
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": MODEL_ID,
                                    "object": "model",
                                    "type": "llm",
                                    "state": "loaded",
                                    "max_context_length": 131072,
                                    "loaded_context_length": 131072,
                                }
                            ],
                        },
                    )
                elif path == "/api/v1/models":
                    self._send_json(
                        200,
                        {
                            "models": [
                                {
                                    "key": MODEL_ID,
                                    "type": "llm",
                                    "display_name": MODEL_ID,
                                    "max_context_length": 131072,
                                    "loaded_instances": [
                                        {"id": MODEL_ID, "config": {"context_length": 131072}}
                                    ],
                                }
                            ]
                        },
                    )
                else:
                    self._send_json(200, {"ok": True, "model": MODEL_ID})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0].rstrip("/")
                body = self._read_body()
                if path not in {"/v1/chat/completions", "/chat/completions"}:
                    self._send_json(200, {"status": "ok", "instance_id": MODEL_ID})
                    return

                messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
                system_text = "\n".join(
                    _text_of(m.get("content"))
                    for m in messages
                    if m.get("role") in {"system", "developer"}
                )
                user_texts = [
                    _text_of(m.get("content")) for m in messages if m.get("role") == "user"
                ]
                latest_user = user_texts[-1] if user_texts else ""
                all_text = "\n".join(_text_of(m.get("content")) for m in messages)
                offered = [
                    str((t.get("function") or {}).get("name") or "")
                    for t in (body.get("tools") or [])
                    if isinstance(t, dict)
                ]
                stream = bool(body.get("stream"))
                resp_fmt = body.get("response_format") or {}
                wants_json = isinstance(resp_fmt, dict) and resp_fmt.get("type") in {
                    "json_object",
                    "json_schema",
                }

                is_judge = (
                    "judge whether a stated goal condition" in system_text.lower()
                    or "read-only evaluator" in system_text.lower()
                )
                is_title = (
                    not is_judge
                    and not offered
                    and (
                        "short title" in system_text.lower()
                        or "session title" in system_text.lower()
                        or "concise title" in system_text.lower()
                        or "summarize" in system_text.lower()
                    )
                )

                start_ts = time.time()
                if is_judge:
                    time.sleep(JUDGE_SLEEP_S)
                    end_ts = time.time()
                    transcript_part = latest_user
                    if "[[ ## transcript ## ]]" in latest_user:
                        transcript_part = latest_user.split("[[ ## transcript ## ]]", 1)[1]
                        if "[[ ## previous_progress ## ]]" in transcript_part:
                            transcript_part = transcript_part.split(
                                "[[ ## previous_progress ## ]]", 1
                            )[0]
                    has_receipt = "RECEIPT_9917_OK" in transcript_part
                    has_open_checks = "--- study checks still open" in transcript_part
                    open_check_lines = [
                        line.strip()
                        for line in transcript_part.splitlines()
                        if "Synthetic branch " in line and "check " in line
                    ]
                    if has_receipt:
                        progress = "Verified receipt RECEIPT_9917_OK in transcript."
                        met = True
                        reason = "The transcript contains verified receipt RECEIPT_9917_OK."
                    else:
                        progress = "Initial draft observed; receipt token still missing."
                        met = False
                        reason = "Emit RECEIPT_9917_OK in the final answer to satisfy the goal."
                    if wants_json:
                        reply_text = json.dumps(
                            {
                                "progress": progress,
                                "met": met,
                                "reason": reason,
                                "next_action": "continue",
                            }
                        )
                    else:
                        reply_text = (
                            f"[[ ## progress ## ]]\n{progress}\n\n"
                            f"[[ ## met ## ]]\n{met}\n\n"
                            f"[[ ## reason ## ]]\n{reason}\n\n"
                            "[[ ## next_action ## ]]\ncontinue\n\n"
                            "[[ ## completed ## ]]\n"
                        )
                    with parent.lock:
                        idx = len(parent.judge_windows) + 1
                        parent.judge_windows.append(
                            {
                                "seq": idx,
                                "start_ts": start_ts,
                                "end_ts": end_ts,
                                "duration_s": round(end_ts - start_ts, 3),
                                "met": met,
                                "has_open_checks_header": has_open_checks,
                                "open_check_line_count": len(open_check_lines),
                                "stream": stream,
                                "wants_json": wants_json,
                                "transcript_len": len(transcript_part),
                            }
                        )
                elif is_title:
                    end_ts = time.time()
                    reply_text = "Study Probe Session"
                    with parent.lock:
                        parent.aux_calls.append(
                            {"at": start_ts, "system": system_text[:120], "stream": stream}
                        )
                else:
                    end_ts = time.time()
                    with parent.lock:
                        mode = parent.receipt_mode
                    if mode == "first_turn":
                        should_emit_receipt = True
                    elif mode == "on_stop_correction":
                        should_emit_receipt = "STOP_GATE_CHECK_REQUIRED" in all_text
                    elif mode == "on_defer_deny_correction":
                        should_emit_receipt = "SYNTHETIC_DEFER_DENY_CORRECTION" in all_text
                    elif mode == "on_goal_redrive":
                        should_emit_receipt = "Emit RECEIPT_9917_OK in the final answer" in all_text
                    elif mode == "never":
                        should_emit_receipt = False
                    else:
                        raise RuntimeError(f"Unknown receipt_mode: {mode}")
                    if should_emit_receipt:
                        reply_text = "Verification complete: RECEIPT_9917_OK."
                    else:
                        reply_text = "Initial draft recorded; awaiting verification."
                    with parent.lock:
                        idx = len(parent.main_turns) + 1
                        parent.main_turns.append(
                            {
                                "seq": idx,
                                "at": start_ts,
                                "emitted_receipt": should_emit_receipt,
                                "latest_user": latest_user[:240],
                                "reply": reply_text,
                            }
                        )

                cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
                created = int(time.time())
                usage = {"prompt_tokens": 64, "completion_tokens": 24, "total_tokens": 88}

                if stream:
                    chunks = [
                        {
                            "id": cid,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": MODEL_ID,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": reply_text},
                                    "finish_reason": None,
                                }
                            ],
                        },
                        {
                            "id": cid,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": MODEL_ID,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": usage,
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
                    self.wfile.flush()
                else:
                    self._send_json(
                        200,
                        {
                            "id": cid,
                            "object": "chat.completion",
                            "created": created,
                            "model": MODEL_ID,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": reply_text},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": usage,
                        },
                    )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


STOP_HOOK_SOURCE = r"""#!/usr/bin/env python3
import json
import sys
import time
from pathlib import Path

log_path = Path(sys.argv[1])
mode_path = Path(sys.argv[2])
sleep_s = float(sys.argv[3])

raw = sys.stdin.read()
try:
    env = json.loads(raw) if raw.strip() else {}
except Exception:
    env = {}

sid = str(env.get("session_id") or "")
turn_id = str(env.get("turn_id") or "")
mode = mode_path.read_text(encoding="utf-8").strip() if mode_path.exists() else "allow"

existing = 0
if log_path.exists():
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if row.get("session_id") == sid:
                existing += 1
        except Exception:
            pass
seq = existing + 1

start_ts = time.time()
time.sleep(sleep_s)
end_ts = time.time()

will_deny = mode == "deny_once" and seq == 1
will_defer = mode == "defer_once" and seq == 1
decision = "deny" if will_deny else ("defer" if will_defer else "allow")
entry = {
    "session_id": sid,
    "turn_id": turn_id,
    "seq": seq,
    "mode": mode,
    "decision": decision,
    "start_ts": start_ts,
    "end_ts": end_ts,
    "duration_s": round(end_ts - start_ts, 3),
}
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\n")

if will_deny:
    sys.stderr.write("STOP_GATE_CHECK_REQUIRED: synthetic stop gate demands one correction turn.\n")
    sys.exit(2)
if will_defer:
    sys.stdout.write(
        json.dumps(
            {
                "decision": "defer",
                "reason": "SYNTHETIC_DEFER_APPROVAL: human decision required before settling.",
            }
        )
        + "\n"
    )
    sys.exit(0)
sys.exit(0)
"""


SEED_STUDY_SOURCE = r"""#!/usr/bin/env python3
import asyncio
import json
import sys
import traceback
from pathlib import Path

from clio_agent.gact import server_boot
from clio_agent.gact.app import build_app
from clio_agent.gact.science_log.store import science_log

branch_count = int(sys.argv[1])
workspace_path = sys.argv[2]
out_path = Path(sys.argv[3])


async def main() -> None:
    app = build_app()
    app.state.server_boot = True
    async with app.router.lifespan_context(app):
        ready = await server_boot.await_task_runtime_ready(app)
        if not ready:
            raise RuntimeError("seed app did not reach task_runtime_ready")

        def _seed_sync() -> dict:
            arc = app.state.arc
            store_cls = type(getattr(arc, "_store", None)).__name__
            ws = app.state.workspaces.root_owner(workspace_path) or app.state.workspaces.list()[0]

            def _seed_one(tag: str) -> dict:
                root_sess = app.state.sessions.create(
                    workspace_id=ws.id,
                    title=f"Synthetic Cold Study Root {tag}",
                )
                q = log.write(
                    root_sess.id,
                    "question",
                    {
                        "statement": f"Synthetic multi-branch thermal benchmark convergence study ({tag})",
                        "scope": f"synthetic-grid-bench-{tag}",
                    },
                    [],
                    f"seed-q-root-{tag}",
                )
                study_id = q["id"]

                branch_sids: list[str] = []
                total_entries = 1
                for b in range(1, branch_count + 1):
                    branch = app.state.sessions.create(
                        workspace_id=ws.id,
                        title=f"Synthetic Study {tag} Branch {b:02d}",
                        metadata={"fork_origin": {"session_id": root_sess.id}},
                    )
                    branch_sids.append(branch.id)
                    h = log.write(
                        branch.id,
                        "hypothesis",
                        {
                            "claim": f"Synthetic branch {b:02d} converges under mesh refinement level {b}",
                            "refuting_prediction": f"Residual exceeds 0.05 on branch {b:02d}",
                        },
                        [{"relation": "question", "to": study_id}],
                        f"seed-h-{tag}-{b:02d}",
                    )
                    log.write(
                        branch.id,
                        "experiment",
                        {
                            "method": f"Synthetic 2D solver sweep on branch {b:02d}",
                            "sample_size": 4,
                        },
                        [{"relation": "hypothesis", "to": h["id"]}],
                        f"seed-e-{tag}-{b:02d}",
                    )
                    for k in (1, 2):
                        log.write(
                            branch.id,
                            "check",
                            {
                                "statement": (
                                    f"Synthetic branch {b:02d} check {k}: residual below 0.05 "
                                    f"under grid spacing h_{b:02d}_{k}"
                                ),
                                "role": "objective" if k == 1 else "evidence",
                                "method": f"synthetic_bench.check_{b:02d}_{k} -> verdict",
                                "basis": "synthetic benchmark acceptance threshold 0.05",
                            },
                            [{"relation": "serves", "to": h["id"]}],
                            f"seed-c-{tag}-{b:02d}-{k}",
                        )
                    total_entries += 4

                sessions_in_study = log.study_sessions(study_id)
                effective_entries = log.effective(study_id)
                return {
                    "root_sid": root_sess.id,
                    "study_id": study_id,
                    "branch_count": len(branch_sids),
                    "study_sessions_count": len(sessions_in_study),
                    "total_entries_written": total_entries,
                    "effective_count": len(effective_entries),
                }

            log = science_log(app)
            s1 = _seed_one("alpha")
            s2 = _seed_one("beta")
            return {
                "store_class": store_cls,
                "workspace_id": ws.id,
                "root_sid": s1["root_sid"],
                "study_id": s1["study_id"],
                "branch_count": s1["branch_count"],
                "study_sessions_count": s1["study_sessions_count"],
                "total_entries_written": s1["total_entries_written"],
                "effective_count": s1["effective_count"],
                "study_2": s2,
            }

        summary = await asyncio.to_thread(_seed_sync)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()
        raise SystemExit(1)
"""


class ClioInstance:
    def __init__(
        self, root: Path, model: ControlledModelServer, hooks_config: Path, audit_log: Path
    ) -> None:
        self.root = root
        self.home = root / "home"
        self.runtime = root / "runtime"
        self.workspace = root / "workspace"
        for d in (self.home, self.runtime, self.workspace):
            d.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.hooks_config = hooks_config
        self.audit_log = audit_log
        self.port = _free_port()
        self.core_port = _free_core_port_block()
        self.token = secrets.token_urlsafe(24)
        self.starts = 0
        self.process: subprocess.Popen[bytes] | None = None
        self._known_pids: dict[int, float] = {}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def env(self, *, audit_log: Path | None = None) -> dict[str, str]:
        return {
            **os.environ,
            "CLIO_AGENT_HOME": str(self.home),
            "CLIO_RUNTIME_STATE_DIR": str(self.runtime),
            "CLIO_CORE_PORT": str(self.core_port),
            "CLIO_ARC_CTE_FILE_CAPACITY": "256MB",
            "CLIO_DEFAULT_WORKSPACE": str(self.workspace),
            "CLIO_LM_PROVIDER": "lm_studio",
            "CLIO_LM_API_BASE": self.model.base_url,
            "CLIO_LM_MODEL": MODEL_ID,
            "CLIO_AUTH_TOKEN": self.token,
            "CLIO_SERVE_MANAGED": "1",
            "CLIO_HOOKS_CONFIG": str(self.hooks_config),
            "CLIO_STREAM_AUDIT_LOG": str(audit_log or self.audit_log),
            "PYTHONUNBUFFERED": "1",
        }

    def log_path(self) -> Path:
        return self.root / f"server-{self.starts:02d}.log"

    def _remember_tree(self) -> None:
        if self.process is None:
            return
        try:
            parent = psutil.Process(self.process.pid)
            for p in [parent, *parent.children(recursive=True)]:
                try:
                    self._known_pids[p.pid] = p.create_time()
                except psutil.Error:
                    pass
        except psutil.Error:
            pass

    def start(self) -> dict[str, Any]:
        self.starts += 1
        with self.log_path().open("wb") as log:
            proc = subprocess.Popen(
                [
                    sys.executable,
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
        self.process = proc
        self._remember_tree()
        deadline = time.monotonic() + READY_TIMEOUT_S
        last_err = ""
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                tail = self.log_path().read_text(encoding="utf-8", errors="replace")[-4000:]
                raise RuntimeError(f"clio-agent serve exited {proc.returncode}:\n{tail}")
            try:
                r = httpx.get(self.url + "/v1/health", headers=self.headers, timeout=5.0)
                body = r.json()
            except Exception as exc:
                last_err = repr(exc)
                time.sleep(0.5)
                continue
            if not isinstance(body, dict):
                time.sleep(0.5)
                continue
            if body.get("readiness") == "failed":
                tail = self.log_path().read_text(encoding="utf-8", errors="replace")[-4000:]
                raise RuntimeError(f"startup failed: {body}\n{tail}")
            boot = body.get("boot") or {}
            setup = next(
                (row for row in body.get("integrations") or [] if row.get("name") == MARKETPLACE_ROW),
                None,
            )
            syncing = setup is not None and setup.get("reason") == "default_marketplace_syncing"
            if "task_runtime_ready" in (boot.get("marks") or {}) and not syncing:
                self._remember_tree()
                return body
            time.sleep(0.5)
        tail = self.log_path().read_text(encoding="utf-8", errors="replace")[-4000:]
        raise RuntimeError(f"server not ready within {READY_TIMEOUT_S}s (last={last_err}):\n{tail}")

    def stop(self) -> None:
        self._remember_tree()
        if self.process is not None and self.process.poll() is None:
            try:
                httpx.post(self.url + "/v1/server/shutdown", headers=self.headers, timeout=10.0)
            except Exception:
                pass
            try:
                self.process.wait(timeout=25.0)
            except subprocess.TimeoutExpired:
                pass
        if self.process is not None and self.process.poll() != 0:
            raise RuntimeError("Goal server did not exit cleanly")
        for pid, ctime in self._known_pids.items():
            try:
                p = psutil.Process(pid)
                if abs(p.create_time() - ctime) < 0.01 and p.is_running():
                    raise RuntimeError(f"Goal descendant still alive: {pid}")
            except psutil.NoSuchProcess:
                continue
        print("GOAL CLEAN EXIT")
        self.process = None


def _read_audit_since(audit_log: Path, start_line: int) -> tuple[int, dict[str, Any]]:
    if not audit_log.exists():
        return start_line, {
            "stage_counts": {},
            "store_write_on_loop_thread_count": 0,
            "store_read_on_loop_thread_count": 0,
            "store_read_on_loop_thread_ops": [],
            "goal_events": [],
        }
    lines = audit_log.read_text(encoding="utf-8", errors="replace").splitlines()
    new_lines = lines[start_line:]
    stage_counts: dict[str, int] = {}
    loop_writes: list[dict[str, Any]] = []
    loop_reads: list[dict[str, Any]] = []
    goal_events: list[dict[str, Any]] = []
    for line in new_lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        stage = str(row.get("stage") or "")
        stage_counts[stage] = stage_counts.get(stage, 0) + 1
        if stage == "store.write_on_loop_thread":
            loop_writes.append(row)
        elif stage == "store.read_on_loop_thread":
            loop_reads.append(row)
        elif stage.startswith("goal."):
            goal_events.append(row)
    op_counts: dict[str, int] = {}
    for r in loop_reads:
        key = f"{r.get('op')}:{r.get('name', '')}"
        op_counts[key] = op_counts.get(key, 0) + 1
    return len(lines), {
        "stage_counts": stage_counts,
        "store_write_on_loop_thread_count": len(loop_writes),
        "store_read_on_loop_thread_count": len(loop_reads),
        "store_read_on_loop_thread_ops": sorted(
            f"{k} (x{v})" for k, v in op_counts.items()
        )[:40],
        "goal_events": goal_events,
    }


def _stats_in_windows(
    samples: list[dict[str, Any]], windows: list[tuple[float, float]]
) -> dict[str, Any]:
    in_win: list[dict[str, Any]] = []
    for s in samples:
        for lo, hi in windows:
            if s["recv_ts"] >= lo and s["send_ts"] <= hi:
                in_win.append(s)
                break
    ok = [s["elapsed_ms"] for s in in_win if s["ok"]]
    fails = [s for s in in_win if not s["ok"]]
    if not ok:
        return {"count": len(in_win), "ok": 0, "failures": len(fails), "max_ms": None}
    ordered = sorted(ok)
    p95_idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return {
        "count": len(in_win),
        "ok": len(ok),
        "failures": len(fails),
        "min_ms": round(ordered[0], 1),
        "median_ms": round(statistics.median(ordered), 1),
        "p95_ms": round(ordered[p95_idx], 1),
        "max_ms": round(ordered[-1], 1),
    }


def run_scenario(
    clio: ClioInstance,
    model: ControlledModelServer,
    stop_log: Path,
    mode_file: Path,
    *,
    name: str,
    stop_mode: str,
    max_goal_iters: int,
    receipt_mode: str,
    existing_sid: str | None = None,
    defer_action: str | None = None,
    defer_comment: str = "",
    duplicate_resolve: bool = False,
) -> dict[str, Any]:
    mode_file.write_text(stop_mode, encoding="utf-8")
    with model.lock:
        model.receipt_mode = receipt_mode
        start_main_idx = len(model.main_turns)
        start_judge_idx = len(model.judge_windows)

    audit_start_line = (
        len(clio.audit_log.read_text(encoding="utf-8", errors="replace").splitlines())
        if clio.audit_log.exists()
        else 0
    )

    if existing_sid is not None:
        sid = existing_sid
    else:
        with httpx.Client(headers=clio.headers, timeout=15.0) as client:
            r = client.post(
                clio.url + "/v1/sessions",
                json={"title": f"Probe {name}", "workspace_root": str(clio.workspace)},
            )
            r.raise_for_status()
            sid = r.json()["id"]

    stop_event = threading.Event()
    health_samples: list[dict[str, Any]] = []
    events_json_samples: list[dict[str, Any]] = []
    sse_events: list[dict[str, Any]] = []
    sse_errors: list[str] = []

    def poll_loop(url: str, target: list[dict[str, Any]]) -> None:
        with httpx.Client(headers=clio.headers, timeout=10.0) as c:
            while not stop_event.is_set():
                t0 = time.time()
                m0 = time.monotonic()
                ok = False
                code = 0
                err = ""
                try:
                    resp = c.get(url)
                    code = resp.status_code
                    ok = code == 200
                except Exception as exc:
                    err = repr(exc)
                elapsed_ms = (time.monotonic() - m0) * 1000.0
                target.append(
                    {
                        "send_ts": t0,
                        "recv_ts": time.time(),
                        "elapsed_ms": elapsed_ms,
                        "status": code,
                        "ok": ok,
                        "error": err,
                    }
                )
                stop_event.wait(PROBE_INTERVAL_S)

    def sse_loop() -> None:
        headers = {**clio.headers, "Accept": "text/event-stream"}
        try:
            with httpx.Client(headers=headers, timeout=httpx.Timeout(10.0, read=60.0)) as c:
                with c.stream("GET", f"{clio.url}/v1/sessions/{sid}/events") as resp:
                    cur_event = ""
                    for line in resp.iter_lines():
                        if stop_event.is_set():
                            break
                        if line.startswith("event:"):
                            cur_event = line.split(":", 1)[1].strip()
                        elif line.startswith("data:"):
                            data_str = line.split(":", 1)[1].strip()
                            ev_type = cur_event
                            payload: Any = None
                            try:
                                parsed = json.loads(data_str)
                                if isinstance(parsed, dict):
                                    if parsed.get("type"):
                                        ev_type = str(parsed["type"])
                                    payload = parsed.get("payload")
                            except Exception:
                                pass
                            if ev_type in {
                                "turn.started",
                                "message.completed",
                                "goal.armed",
                                "goal.evaluated",
                                "goal.met",
                                "goal.cleared",
                                "goal.continued",
                                "hook.stop.redrive",
                                "permission.requested",
                                "permission.resolved",
                            } or ev_type.startswith("goal."):
                                sse_events.append(
                                    {
                                        "recv_ts": round(time.time(), 3),
                                        "type": ev_type,
                                        "summary": {
                                            k: payload.get(k)
                                            for k in (
                                                "turn_id",
                                                "stop_hook_redrive",
                                                "met",
                                                "reason",
                                                "clear_reason",
                                                "iters_elapsed",
                                                "max_goal_iters",
                                                "id",
                                                "action",
                                            )
                                            if isinstance(payload, dict) and k in payload
                                        },
                                    }
                                )
        except Exception as exc:
            if not stop_event.is_set():
                sse_errors.append(repr(exc))

    t_health = threading.Thread(
        target=poll_loop, args=(f"{clio.url}/v1/health", health_samples), daemon=True
    )
    t_events = threading.Thread(
        target=poll_loop,
        args=(f"{clio.url}/v1/sessions/{sid}/events?cursor=0&limit=5", events_json_samples),
        daemon=True,
    )
    t_sse = threading.Thread(target=sse_loop, daemon=True)
    t_health.start()
    t_events.start()
    t_sse.start()
    time.sleep(0.4)

    defer_info: dict[str, Any] = {}
    with httpx.Client(headers=clio.headers, timeout=30.0) as client:
        cmd_resp = client.post(
            f"{clio.url}/v1/sessions/{sid}/commands/goal",
            json={
                "text": "Emit the verified completion receipt token RECEIPT_9917_OK",
                "args": {"max_goal_iters": max_goal_iters},
            },
        )
        cmd_resp.raise_for_status()

        if defer_action is not None:
            # Wait for the Stop hook to suspend the session with a pending_defer_permission_id.
            wait_deadline = time.monotonic() + TURN_TIMEOUT_S
            pending_pid = ""
            suspended_sess: dict[str, Any] = {}
            while time.monotonic() < wait_deadline:
                s_resp = client.get(f"{clio.url}/v1/sessions/{sid}")
                s_resp.raise_for_status()
                suspended_sess = s_resp.json()
                meta = suspended_sess.get("metadata") or {}
                pid = str(meta.get("pending_defer_permission_id") or "")
                gate = str(meta.get("execution_gate") or "")
                if suspended_sess.get("status") == "waiting_user" and pid and gate == pid:
                    pending_pid = pid
                    break
                time.sleep(0.15)
            if not pending_pid:
                raise RuntimeError(
                    f"[{name}] session never entered waiting_user defer state: {suspended_sess}"
                )
            # Hold briefly while suspended to confirm no premature judge call fires.
            time.sleep(1.0)
            with model.lock:
                judges_while_suspended = len(model.judge_windows) - start_judge_idx
                turns_while_suspended = len(model.main_turns) - start_main_idx
            suspended_goal = (suspended_sess.get("metadata") or {}).get("goal") or {}
            defer_info = {
                "permission_id": pending_pid,
                "status_while_suspended": suspended_sess.get("status"),
                "execution_gate_while_suspended": (suspended_sess.get("metadata") or {}).get(
                    "execution_gate"
                ),
                "judges_while_suspended": judges_while_suspended,
                "turns_while_suspended": turns_while_suspended,
                "goal_while_suspended": suspended_goal,
            }

            if defer_action == "cancel":
                c_resp = client.post(f"{clio.url}/v1/sessions/{sid}/cancel")
                c_resp.raise_for_status()
                defer_info["cancel_status"] = c_resp.status_code
                # Wait for idle + gate clear.
                c_deadline = time.monotonic() + 30.0
                while time.monotonic() < c_deadline:
                    s_cur = client.get(f"{clio.url}/v1/sessions/{sid}").json()
                    meta = s_cur.get("metadata") or {}
                    if s_cur.get("status") == "idle" and not meta.get("execution_gate"):
                        break
                    time.sleep(0.2)
                # Send a stale late approval after cancel to prove exact cancellation holds.
                stale_resp = client.post(
                    f"{clio.url}/v1/permissions/{pending_pid}",
                    json={"action": "allow"},
                )
                defer_info["stale_allow_after_cancel_status"] = stale_resp.status_code
                time.sleep(SETTLE_HOLD_S)
            else:
                body: dict[str, Any] = {"action": defer_action}
                if defer_comment:
                    body["answer"] = defer_comment
                p_resp = client.post(f"{clio.url}/v1/permissions/{pending_pid}", json=body)
                p_resp.raise_for_status()
                defer_info["resolve_status"] = p_resp.status_code

                # Wait for session to settle (idle + goal inactive + gate cleared).
                deadline = time.monotonic() + TURN_TIMEOUT_S
                idle_since: float | None = None
                while time.monotonic() < deadline:
                    s_resp = client.get(f"{clio.url}/v1/sessions/{sid}")
                    s_resp.raise_for_status()
                    last_session = s_resp.json()
                    meta = last_session.get("metadata") or {}
                    goal_meta = meta.get("goal") or {}
                    status = last_session.get("status")
                    if (
                        status == "idle"
                        and not meta.get("execution_gate")
                        and goal_meta
                        and goal_meta.get("active") is False
                    ):
                        if idle_since is None:
                            idle_since = time.monotonic()
                        if time.monotonic() - idle_since >= SETTLE_HOLD_S:
                            break
                    else:
                        idle_since = None
                    time.sleep(0.2)

                if duplicate_resolve:
                    dup_resp = client.post(
                        f"{clio.url}/v1/permissions/{pending_pid}",
                        json={"action": defer_action},
                    )
                    defer_info["duplicate_resolve_status"] = dup_resp.status_code
                    time.sleep(2.5)
        else:
            deadline = time.monotonic() + TURN_TIMEOUT_S
            idle_since = None
            while time.monotonic() < deadline:
                s_resp = client.get(f"{clio.url}/v1/sessions/{sid}")
                s_resp.raise_for_status()
                last_session = s_resp.json()
                goal_meta = (last_session.get("metadata") or {}).get("goal") or {}
                status = last_session.get("status")
                if status == "idle" and goal_meta and goal_meta.get("active") is False:
                    if idle_since is None:
                        idle_since = time.monotonic()
                    if time.monotonic() - idle_since >= SETTLE_HOLD_S:
                        break
                else:
                    idle_since = None
                time.sleep(0.25)

        final_session = client.get(f"{clio.url}/v1/sessions/{sid}").json()
        final_messages = client.get(f"{clio.url}/v1/sessions/{sid}/messages").json()

    stop_event.set()
    t_health.join(timeout=5.0)
    t_events.join(timeout=5.0)
    t_sse.join(timeout=5.0)

    _, audit_slice = _read_audit_since(clio.audit_log, audit_start_line)

    stop_rows: list[dict[str, Any]] = []
    if stop_log.exists():
        for line in stop_log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("session_id") == sid:
                stop_rows.append(row)

    with model.lock:
        scen_main = list(model.main_turns[start_main_idx:])
        scen_judge = list(model.judge_windows[start_judge_idx:])

    pre_judge_windows: list[tuple[float, float]] = []
    pre_judge_gaps_ms: list[float] = []
    for jw in scen_judge:
        earlier_stops = [sr for sr in stop_rows if sr["end_ts"] <= jw["start_ts"]]
        if earlier_stops:
            lo = max(sr["end_ts"] for sr in earlier_stops)
            hi = jw["start_ts"]
            if hi >= lo and (hi - lo) < 10.0:
                pre_judge_windows.append((lo, hi))
                pre_judge_gaps_ms.append(round((hi - lo) * 1000.0, 1))

    judge_win_pairs = [(jw["start_ts"], jw["end_ts"]) for jw in scen_judge]
    stop_win_pairs = [(sr["start_ts"], sr["end_ts"]) for sr in stop_rows]
    raw_msgs = (
        final_messages.get("items")
        or final_messages.get("messages")
        or []
        if isinstance(final_messages, dict)
        else (final_messages if isinstance(final_messages, list) else [])
    )
    completed_turn_ids = [
        str(ev["summary"]["turn_id"])
        for ev in sse_events
        if ev.get("type") == "message.completed"
        and isinstance(ev.get("summary"), dict)
        and ev["summary"].get("turn_id")
    ]
    user_turn_ids = completed_turn_ids or [
        str(m.get("turn_id") or m.get("id") or "")
        for m in raw_msgs
        if isinstance(m, dict) and m.get("role") == "user"
    ]
    meta_final = final_session.get("metadata") or {}

    return {
        "name": name,
        "session_id": sid,
        "stop_mode": stop_mode,
        "defer_action": defer_action,
        "max_goal_iters": max_goal_iters,
        "receipt_mode": receipt_mode,
        "final_status": final_session.get("status"),
        "final_execution_gate": meta_final.get("execution_gate", ""),
        "final_pending_defer_permission_id": meta_final.get("pending_defer_permission_id", ""),
        "final_goal": meta_final.get("goal"),
        "defer_info": defer_info,
        "user_turn_ids": user_turn_ids,
        "message_count": len(raw_msgs),
        "main_turn_count": len(scen_main),
        "main_turns": scen_main,
        "stop_hook_count": len(stop_rows),
        "stop_hook_windows": stop_rows,
        "judge_call_count": len(scen_judge),
        "judge_windows": scen_judge,
        "pre_judge_gaps_ms": pre_judge_gaps_ms,
        "health_during_stop": _stats_in_windows(health_samples, stop_win_pairs),
        "events_during_stop": _stats_in_windows(events_json_samples, stop_win_pairs),
        "health_during_pre_judge": _stats_in_windows(health_samples, pre_judge_windows),
        "events_during_pre_judge": _stats_in_windows(events_json_samples, pre_judge_windows),
        "health_during_judge": _stats_in_windows(health_samples, judge_win_pairs),
        "events_during_judge": _stats_in_windows(events_json_samples, judge_win_pairs),
        "health_overall_max_ms": round(max((s["elapsed_ms"] for s in health_samples), default=0.0), 1),
        "events_overall_max_ms": round(
            max((s["elapsed_ms"] for s in events_json_samples), default=0.0), 1
        ),
        "health_slow_samples_gt100ms": [
            {
                "send_ts": round(s["send_ts"], 3),
                "recv_ts": round(s["recv_ts"], 3),
                "elapsed_ms": round(s["elapsed_ms"], 1),
            }
            for s in health_samples
            if s["elapsed_ms"] > 100.0
        ][:20],
        "events_slow_samples_gt100ms": [
            {
                "send_ts": round(s["send_ts"], 3),
                "recv_ts": round(s["recv_ts"], 3),
                "elapsed_ms": round(s["elapsed_ms"], 1),
            }
            for s in events_json_samples
            if s["elapsed_ms"] > 100.0
        ][:20],
        "sse_timeline": sse_events,
        "sse_errors": sse_errors,
        "stream_audit": audit_slice,
    }


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="clio-reproof-deferred-spike-"))
    stop_script = root / "stop_hook.py"
    seed_script = root / "seed_study.py"
    seed_out = root / "seed_result.json"
    stop_log = root / "stop_hook_events.jsonl"
    mode_file = root / "stop_hook_mode.txt"
    hooks_json = root / "hooks.json"
    audit_log = root / "stream_audit.jsonl"
    seed_audit_log = root / "seed_audit.jsonl"

    stop_script.write_text(STOP_HOOK_SOURCE, encoding="utf-8")
    seed_script.write_text(SEED_STUDY_SOURCE, encoding="utf-8")
    hooks_json.write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "id": "reproof-stop-hook",
                        "on": ["Stop"],
                        "run": {
                            "type": "command",
                            "command": sys.executable,
                            "args": [
                                str(stop_script),
                                str(stop_log),
                                str(mode_file),
                                str(STOP_SLEEP_S),
                            ],
                        },
                        "timeoutMs": 15000,
                        "failClosed": False,
                        "enabled": True,
                        "loopLimit": 2,
                    }
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    model = ControlledModelServer()
    clio = ClioInstance(root, model, hooks_json, audit_log)
    report: dict[str, Any] = {
        "platform": sys.platform,
        "python": sys.version,
        "branch_count": BRANCH_COUNT,
    }
    try:
        # Phase 1: Seed 2 independent 17-session multi-branch science logs into real clio-core.
        seed_proc = subprocess.run(
            [sys.executable, str(seed_script), str(BRANCH_COUNT), str(clio.workspace), str(seed_out)],
            cwd=clio.workspace,
            env=clio.env(audit_log=seed_audit_log),
            capture_output=True,
            text=True,
            timeout=240,
        )
        if seed_proc.returncode != 0:
            raise RuntimeError(
                f"seed_study failed ({seed_proc.returncode}):\nSTDOUT:\n{seed_proc.stdout[-3000:]}\nSTDERR:\n{seed_proc.stderr[-3000:]}"
            )
        seed_info = json.loads(seed_out.read_text(encoding="utf-8"))
        report["seed_study"] = seed_info

        # Phase 2: Fresh UNPREWARMED clio-agent serve (zero warmup turns!).
        health = clio.start()
        report["boot_health"] = {
            "overall_status": health.get("overall_status"),
            "readiness": health.get("readiness"),
            "integrations": {
                row.get("name"): {
                    "status": row.get("status"),
                    "reason": row.get("reason"),
                    "summary": row.get("summary"),
                }
                for row in (health.get("integrations") or [])
                if isinstance(row, dict)
            },
        }

        # Scenario 1: UNPREWARMED first-process cold multi-branch study goal review.
        report["scenario_1_cold_study_first_judge"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="cold-multi-branch-study-unprewarmed-first-judge",
            stop_mode="allow",
            max_goal_iters=3,
            receipt_mode="first_turn",
            existing_sid=seed_info["root_sid"],
        )

        # Scenario 1b: Second independent cold 17-session multi-branch study.
        report["scenario_1b_cold_study_second_study"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="cold-multi-branch-study-second-study",
            stop_mode="allow",
            max_goal_iters=3,
            receipt_mode="first_turn",
            existing_sid=seed_info["study_2"]["root_sid"],
        )

        # Scenario 2: Deferred Stop -> Approved (goal already met, max_goal_iters=3) + duplicate resolve.
        report["scenario_2_defer_approve_goal_met"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="defer-approve-goal-met-and-idempotent",
            stop_mode="defer_once",
            max_goal_iters=3,
            receipt_mode="first_turn",
            defer_action="allow",
            duplicate_resolve=True,
        )

        # Scenario 3: Deferred Stop -> Approved (goal UNMET on Turn 1 -> redrive Turn 2 -> MET).
        report["scenario_3_defer_approve_unmet_redrive_met"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="defer-approve-unmet-redrive-met",
            stop_mode="defer_once",
            max_goal_iters=3,
            receipt_mode="on_goal_redrive",
            defer_action="allow",
        )

        # Scenario 4: Deferred Stop -> Denied (last-iteration case: max_goal_iters=1).
        report["scenario_4_defer_deny_last_iter_recovers"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="defer-deny-last-iteration-recovers",
            stop_mode="defer_once",
            max_goal_iters=1,
            receipt_mode="on_defer_deny_correction",
            defer_action="deny",
            defer_comment="SYNTHETIC_DEFER_DENY_CORRECTION: emit the missing receipt.",
        )

        # Scenario 5: Deferred Stop -> Cancelled while suspended (+ stale allow rejected).
        report["scenario_5_defer_cancel_preserves_cancellation"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="defer-cancel-preserves-cancellation",
            stop_mode="defer_once",
            max_goal_iters=3,
            receipt_mode="first_turn",
            defer_action="cancel",
        )

        # Scenario 6: Direct Stop deny_once regression (last-iteration case, max_goal_iters=1).
        report["scenario_6_stop_deny_last_iter_recovers"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="stop-deny-last-iteration-recovers",
            stop_mode="deny_once",
            max_goal_iters=1,
            receipt_mode="on_stop_correction",
        )

        # Scenario 7: Ordinary non-study unmet -> redrive -> met regression.
        report["scenario_7_ordinary_unmet_to_met"] = run_scenario(
            clio,
            model,
            stop_log,
            mode_file,
            name="ordinary-non-study-unmet-to-met",
            stop_mode="allow",
            max_goal_iters=3,
            receipt_mode="on_goal_redrive",
        )

        checks: list[str] = []

        # --- Assertions for Scenario 1 (UNPREWARMED FIRST JUDGE) ---
        s1 = report["scenario_1_cold_study_first_judge"]
        if s1["stream_audit"]["store_read_on_loop_thread_count"] != 0:
            checks.append(f"s1 loop reads != 0: {s1['stream_audit']['store_read_on_loop_thread_count']}")
        if s1["stream_audit"]["store_write_on_loop_thread_count"] != 0:
            checks.append(f"s1 loop writes != 0: {s1['stream_audit']['store_write_on_loop_thread_count']}")
        if not s1["judge_windows"] or s1["judge_windows"][0]["open_check_line_count"] != 32:
            checks.append(f"s1 open_check_line_count != 32: {s1['judge_windows']}")
        if (s1["health_during_pre_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1 UNPREWARMED pre-judge health stall: {s1['health_during_pre_judge']}")
        if (s1["events_during_pre_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1 UNPREWARMED pre-judge events stall: {s1['events_during_pre_judge']}")
        if (s1["health_during_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1 UNPREWARMED judge health stall: {s1['health_during_judge']}")
        if (s1["events_during_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1 UNPREWARMED judge events stall: {s1['events_during_judge']}")

        # --- Assertions for Scenario 1b ---
        s1b = report["scenario_1b_cold_study_second_study"]
        if s1b["stream_audit"]["store_read_on_loop_thread_count"] != 0:
            checks.append(f"s1b loop reads != 0: {s1b['stream_audit']['store_read_on_loop_thread_count']}")
        if s1b["stream_audit"]["store_write_on_loop_thread_count"] != 0:
            checks.append(f"s1b loop writes != 0: {s1b['stream_audit']['store_write_on_loop_thread_count']}")
        if not s1b["judge_windows"] or s1b["judge_windows"][0]["open_check_line_count"] != 32:
            checks.append(f"s1b open_check_line_count != 32: {s1b['judge_windows']}")
        if (s1b["health_during_pre_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1b pre-judge health stall: {s1b['health_during_pre_judge']}")
        if (s1b["events_during_pre_judge"].get("max_ms") or 0) > 100.0:
            checks.append(f"s1b pre-judge events stall: {s1b['events_during_pre_judge']}")

        # --- Assertions for Scenario 2 (Deferred Stop -> Approved, Goal Met + Idempotency) ---
        s2 = report["scenario_2_defer_approve_goal_met"]
        g2 = s2["final_goal"] or {}
        if s2["defer_info"].get("judges_while_suspended") != 0:
            checks.append(f"s2 judged prematurely while suspended: {s2['defer_info']}")
        if s2["main_turn_count"] != 1:
            checks.append(f"s2 main_turn_count != 1 (unexpected correction turn): {s2['main_turn_count']}")
        if s2["judge_call_count"] != 1:
            checks.append(f"s2 judge_call_count != 1 (stranded or double-judged): {s2['judge_call_count']}")
        if g2.get("clear_reason") != "goal_met" or g2.get("cleared") is not True:
            checks.append(f"s2 goal not cleared as goal_met: {g2}")
        if g2.get("iters_elapsed") != 1:
            checks.append(f"s2 iters_elapsed != 1: {g2}")
        if s2["final_execution_gate"] or s2["final_pending_defer_permission_id"] or s2["final_status"] != "idle":
            checks.append(
                f"s2 gate/status not clean: status={s2['final_status']} gate={s2['final_execution_gate']}"
            )

        # --- Assertions for Scenario 3 (Deferred Stop -> Approved, Unmet -> Redrive -> Met) ---
        s3 = report["scenario_3_defer_approve_unmet_redrive_met"]
        g3 = s3["final_goal"] or {}
        if s3["defer_info"].get("judges_while_suspended") != 0:
            checks.append(f"s3 judged prematurely while suspended: {s3['defer_info']}")
        if s3["main_turn_count"] != 2:
            checks.append(f"s3 main_turn_count != 2: {s3['main_turn_count']}")
        if s3["judge_call_count"] != 2:
            checks.append(f"s3 judge_call_count != 2: {s3['judge_call_count']}")
        if [j["met"] for j in s3["judge_windows"]] != [False, True]:
            checks.append(f"s3 judge verdicts != [False, True]: {s3['judge_windows']}")
        if g3.get("clear_reason") != "goal_met" or g3.get("iters_elapsed") != 2:
            checks.append(f"s3 goal != goal_met/iters=2: {g3}")
        if len(s3["user_turn_ids"]) >= 2 and g3.get("last_evaluated_turn_id") != s3["user_turn_ids"][-1]:
            checks.append(
                f"s3 last_evaluated_turn_id {g3.get('last_evaluated_turn_id')} != turn2 {s3['user_turn_ids'][-1]}"
            )

        # --- Assertions for Scenario 4 (Deferred Stop -> Denied, Last Iteration max_goal_iters=1) ---
        s4 = report["scenario_4_defer_deny_last_iter_recovers"]
        g4 = s4["final_goal"] or {}
        if s4["defer_info"].get("judges_while_suspended") != 0:
            checks.append(f"s4 judged prematurely while suspended: {s4['defer_info']}")
        if s4["main_turn_count"] != 2:
            checks.append(f"s4 main_turn_count != 2: {s4['main_turn_count']}")
        if s4["judge_call_count"] != 1:
            checks.append(f"s4 judge_call_count != 1 (must judge ONLY correction): {s4['judge_call_count']}")
        if g4.get("clear_reason") != "goal_met" or g4.get("iters_elapsed") != 1:
            checks.append(f"s4 goal != goal_met/iters=1: {g4}")
        if len(s4["user_turn_ids"]) >= 2 and g4.get("last_evaluated_turn_id") != s4["user_turn_ids"][-1]:
            checks.append(
                f"s4 last_evaluated_turn_id {g4.get('last_evaluated_turn_id')} != correction turn {s4['user_turn_ids'][-1]}"
            )

        # --- Assertions for Scenario 5 (Deferred Stop -> Cancelled while suspended) ---
        s5 = report["scenario_5_defer_cancel_preserves_cancellation"]
        g5 = s5["final_goal"] or {}
        if s5["defer_info"].get("judges_while_suspended") != 0:
            checks.append(f"s5 judged prematurely while suspended: {s5['defer_info']}")
        if s5["main_turn_count"] != 1:
            checks.append(f"s5 main_turn_count != 1 after cancel: {s5['main_turn_count']}")
        if s5["judge_call_count"] != 0:
            checks.append(f"s5 judge_call_count != 0 after cancel+stale allow: {s5['judge_call_count']}")
        if g5.get("active") is not False or g5.get("cleared") is not True:
            checks.append(f"s5 goal not cleared by cancel: {g5}")
        if s5["final_execution_gate"] or s5["final_status"] != "idle":
            checks.append(f"s5 gate/status not clean after cancel: status={s5['final_status']} gate={s5['final_execution_gate']}")

        # --- Assertions for Scenarios 6 & 7 (Regressions) ---
        s6 = report["scenario_6_stop_deny_last_iter_recovers"]
        g6 = s6["final_goal"] or {}
        if s6["main_turn_count"] != 2 or s6["judge_call_count"] != 1 or g6.get("clear_reason") != "goal_met":
            checks.append(f"s6 regression failed: turns={s6['main_turn_count']} judges={s6['judge_call_count']} goal={g6}")

        s7 = report["scenario_7_ordinary_unmet_to_met"]
        g7 = s7["final_goal"] or {}
        if s7["main_turn_count"] != 2 or s7["judge_call_count"] != 2 or g7.get("clear_reason") != "goal_met":
            checks.append(f"s7 regression failed: turns={s7['main_turn_count']} judges={s7['judge_call_count']} goal={g7}")

        report["verification_failures"] = checks
        report["passed"] = len(checks) == 0
        print("=== REPROOF_DEFERRED_SPIKE_REPORT_START ===")
        print(json.dumps(report, indent=2))
        print("=== REPROOF_DEFERRED_SPIKE_REPORT_END ===")
        return 0 if report["passed"] else 1
    finally:
        clio.stop()
        model.close()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
