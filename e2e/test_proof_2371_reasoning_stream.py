"""Scratch proof for #2371/#2372 (not for merge): a child that reasons without end.

A parent delegates to the explore subagent and waits on it with ``wait_tasks``. The child
reads a file and, after that tool result, its model streams ``reasoning`` deltas without
ever answering, the shape seen on ALCF Minerva. The model is a controlled
vLLM-compatible stream served from this process, so this proves CLIO's contract with
such a stream; it is not a run against Minerva.

* Case A: an explicit ``CLIO_LM_MAX_TOKENS`` ends the child step with ``length``.
* Case B: the person presses Stop on the parent while the child reasons.
* Case C: the person presses Stop on the child while the parent waits.

Each case records what the stream observed (requests, the ``max_tokens`` sent, deltas
written, when CLIO closed the connection), task and session states, the parent's view
and every ``late_op rejected`` log line, into ``.cloud-run/proof-2371``.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import scripted_model_server as scripted  # pyright: ignore[reportMissingImports]
from conftest import BUSY, NOTHING, REPO, Clio, Model, wait_for

pytestmark = pytest.mark.e2e

MODEL = "controlled-reasoner"
PARENT = "PARENT-2371"
CHILD = "CHILD-2371"
PROOF = REPO / ".cloud-run" / "proof-2371"
DELTA = "The pebble rests; considering its weight again. "
DELTA_TOKENS = 8
DELTA_EVERY_S = 0.05
# Bounds this harness's own stream so a defect cannot hang the runner; not a CLIO limit.
HARNESS_STREAM_BOUND_S = 240.0


class ReasoningHandler(scripted.Handler):
    """The scripted handler, shaped as vLLM, plus a reply that only ever reasons."""

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in {"/v1/models", "/models"}:
            row = {
                "id": MODEL,
                "object": "model",
                "owned_by": "vllm",
                "root": MODEL,
                "max_model_len": 131072,
            }
            self._json(200, {"object": "list", "data": [row]})
        elif path in {"/version", "/v1/version"}:
            self._json(200, {"version": "0.11.0"})
        else:
            super().do_GET()

    def _complete(self, body: dict[str, Any]) -> None:
        convo = scripted.Conversation(body)
        if not _user_text(body):
            roles = [
                (str(m.get("role")), len(scripted._text_of(m.get("content"))))
                for m in body.get("messages") or []
                if isinstance(m, dict)
            ]
            self.srv.script.record(
                {"at": time.time(), "no_user_message": True, "roles": roles, "rule": "-"}
            )
        label, reply, _calls = self.srv.script.choose(convo)
        if not reply.get("reason_forever"):
            super()._complete(body)
            return
        server = cast_server(self.srv)
        cap = body.get("max_tokens") or body.get("max_completion_tokens")
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "rule": label,
            "user": convo.user[:200],
            "child": CHILD in convo.user,
            "after_tool": convo.after_tool,
            "stream": bool(body.get("stream")),
            "max_tokens": body.get("max_tokens"),
            "max_completion_tokens": body.get("max_completion_tokens"),
            "body_keys": sorted(body),
            "started": time.time(),
            "deltas": 0,
            "tokens": 0,
            "last_delta_at": None,
            "ended": None,
            "end": None,
        }
        server.add_stream(record)
        self.srv.script.record({"at": record["started"], "rule": label, "reason_forever": True})
        ident, created = f"chatcmpl-{uuid.uuid4().hex[:16]}", int(time.time())
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def write(delta: dict[str, Any], finish: str | None = None) -> None:
            payload = {
                "id": ident,
                "object": "chat.completion.chunk",
                "created": created,
                "model": MODEL,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        try:
            write({"role": "assistant", "content": ""})
            while True:
                if cap and record["tokens"] >= int(cap):
                    write({}, "length")
                    usage = {
                        "prompt_tokens": 100,
                        "completion_tokens": record["tokens"],
                        "total_tokens": 100 + record["tokens"],
                    }
                    tail = {
                        "id": ident,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": MODEL,
                        "choices": [],
                        "usage": usage,
                    }
                    self.wfile.write(f"data: {json.dumps(tail)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    record["end"] = "finish_length"
                    break
                if time.time() - record["started"] > HARNESS_STREAM_BOUND_S:
                    record["end"] = "harness_bound"
                    break
                write({"reasoning": DELTA})
                record["deltas"] += 1
                record["tokens"] += DELTA_TOKENS
                record["last_delta_at"] = time.time()
                time.sleep(DELTA_EVERY_S)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as exc:
            record["end"] = f"client_disconnected:{type(exc).__name__}"
        finally:
            record["ended"] = time.time()


def _user_text(body: dict[str, Any]) -> str:
    messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
    users = [m for m in messages if m.get("role") == "user"]
    return scripted._text_of(users[-1].get("content")) if users else ""


class _ProofConversation(scripted.Conversation):
    """A child turn may carry its assignment outside a user message; match on its text."""

    def __init__(self, body: dict[str, Any]) -> None:
        super().__init__(body)
        if not self.user:
            self.user = "\n".join(
                scripted._text_of(m.get("content"))
                for m in body.get("messages") or []
                if isinstance(m, dict) and m.get("role") != "tool"
            )


scripted.Conversation = _ProofConversation  # scratch harness: the base handler reads this name


class ReasoningServer(scripted.Server):
    def __init__(self, script: scripted.Script) -> None:
        ThreadingHTTPServer.__init__(self, ("127.0.0.1", 0), ReasoningHandler)
        self.script, self.model, self.context_length = script, MODEL, 131072
        self.delay_s, self.verbose = 0.0, False
        self.streams: list[dict[str, Any]] = []
        self.streams_lock = threading.Lock()

    def add_stream(self, record: dict[str, Any]) -> None:
        with self.streams_lock:
            self.streams.append(record)

    def snapshot(self) -> list[dict[str, Any]]:
        with self.streams_lock:
            return [dict(row) for row in self.streams]


def cast_server(server: Any) -> ReasoningServer:
    assert isinstance(server, ReasoningServer)
    return server


class ReasoningModel(Model):
    """``conftest.Model`` with the vLLM-shaped reasoning server."""

    def __init__(self) -> None:  # noqa: D107 - same contract as Model
        self.script = scripted.Script({"rules": [], "default": NOTHING})
        self.server = ReasoningServer(self.script)
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def streams(self) -> list[dict[str, Any]]:
        return cast_server(self.server).snapshot()


def _call(when: dict[str, Any], tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"when": when, "reply": {"text": "", "calls": [{"name": tool, "arguments": arguments}]}}


def _search(when: dict[str, Any], tool: str) -> dict[str, Any]:
    return _call(when, "search_tools", {"query": f"+{tool} {tool}"})


def rules() -> list[dict[str, Any]]:
    spawn = {"agent": "explore", "task": f"{CHILD}: read notes.txt, then think it over."}
    wait = {"tasks": ["{{tool_json:task_id}}"], "return_when": "all"}
    child_after = {"user": CHILD, "after_tool": "*"}
    return [
        # The child: one cheap tool, then reasoning that never answers.
        {"when": {**child_after}, "reply": {"reason_forever": True}},
        _call({"user": CHILD, "step": 0}, "read_file", {"path": "notes.txt"}),
        _call({"user": CHILD, "step": 0}, "glob", {"pattern": "*.txt"}),
        _search({"user": CHILD, "step": 0}, "read_file"),
        # The parent: spawn the child, wait on it, then say what the wait returned.
        _call({"user": PARENT, "step": 0}, "spawn_agent_task", spawn),
        _search({"user": PARENT, "step": 0}, "spawn_agent_task"),
        _call(
            {"user": PARENT, "after_tool": "search_tools", "tool_count": 1},
            "spawn_agent_task",
            spawn,
        ),
        _call({"user": PARENT, "after_tool": "spawn_agent_task"}, "wait_tasks", wait),
        _search({"user": PARENT, "after_tool": "spawn_agent_task"}, "wait_tasks"),
        {
            "when": {"user": PARENT, "after_tool": "search_tools", "tool_count": 2},
            "reply": {
                "text": "",
                "calls": [
                    {
                        "name": "wait_tasks",
                        "arguments": {
                            "tasks": ["{{tool_json:spawn_agent_task:-1.task_id}}"],
                            "return_when": "all",
                        },
                    }
                ],
            },
        },
        {
            "when": {"user": PARENT, "after_tool": "search_tools", "tool_count": 3},
            "reply": {
                "text": "",
                "calls": [
                    {
                        "name": "wait_tasks",
                        "arguments": {
                            "tasks": ["{{tool_json:spawn_agent_task:-1.task_id}}"],
                            "return_when": "all",
                        },
                    }
                ],
            },
        },
        {
            "when": {"user": PARENT, "after_tool": "wait_tasks"},
            "reply": {"text": "PARENT-SAW {{tool_result}}"},
        },
    ]


class Proof:
    """Collects one case's evidence and writes it even when an assertion fails."""

    def __init__(self, name: str, clio: Clio, model: ReasoningModel) -> None:
        self.name, self.clio, self.model = name, clio, model
        self.data: dict[str, Any] = {"case": name, "marks": {}}
        PROOF.mkdir(parents=True, exist_ok=True)

    def mark(self, label: str) -> float:
        now = time.time()
        self.data["marks"][label] = now
        return now

    def log_lines(self, needle: str) -> list[str]:
        try:
            text = self.clio.log_path().read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [line for line in text.splitlines() if needle in line]

    def save(self) -> None:
        self.data["streams"] = self.model.streams()
        self.data["journal_tail"] = [
            {k: v for k, v in row.items() if k != "messages"} for row in self.model.requests()
        ][-40:]
        self.data["late_op_rejected"] = self.log_lines("late_op rejected")[-60:]
        self.data["late_op_rejected_count"] = len(self.log_lines("late_op rejected"))
        self.data["discard_open_text"] = self.log_lines("discard_open_text")[-20:]
        (PROOF / f"{self.name}.json").write_text(
            json.dumps(self.data, indent=1, default=str), encoding="utf-8"
        )
        try:
            shutil.copy(self.clio.log_path(), PROOF / f"{self.name}-server.log")
        except OSError:
            pass


def _patch(clio: Clio, path: str, body: Any) -> Any:
    response = httpx.patch(
        clio.url + path, json=body, headers={"Authorization": f"Bearer {clio.token}"}, timeout=30
    )
    response.raise_for_status()
    return response.json() if response.content else None


def _start_parent(clio: Clio, proof: Proof) -> tuple[str, dict[str, Any]]:
    (clio.workspace / "notes.txt").write_text("A pebble weighs 12 g.\n", encoding="utf-8")
    with clio.client() as client:
        parent = client.sessions.create(title="Proof 2371", approval_mode="bypass").id
    _patch(clio, f"/v1/sessions/{parent}/agent", {"add": ["delegation"]})
    with clio.client() as client:
        client.messages.post(parent, f"{PARENT}: delegate the pebble question and wait.")
    proof.data["parent"] = parent
    try:
        task = wait_for(
            lambda: (clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"] or [None])[0],
            180,
            "the child task",
        )
    except pytest.fail.Exception:
        proof.data["explain"] = clio.explain()
        raise
    proof.data["task"] = task
    return parent, task


def _child_reasoning(model: ReasoningModel, proof: Proof, *, deltas: int) -> dict[str, Any]:
    def live() -> dict[str, Any] | None:
        rows = [r for r in model.streams() if r["child"] and r["ended"] is None]
        return rows[-1] if rows and rows[-1]["deltas"] >= deltas else None

    try:
        return wait_for(live, 180, "the child reasoning after its tool result")
    except pytest.fail.Exception:
        proof.data["streams_at_timeout"] = model.streams()
        raise


def _status(clio: Clio, sid: str) -> str:
    with clio.client() as client:
        return client.sessions.get(sid).status


def _assistant_texts(clio: Clio, sid: str) -> list[str]:
    with clio.client() as client:
        return [m.text() for m in client.messages.list(sid) if m.role == "assistant"]


def _parent_wait_parts(clio: Clio, sid: str) -> list[dict[str, Any]]:
    with clio.client() as client:
        messages = client.messages.list(sid)
    found = []
    for message in messages:
        for part in message.parts:
            name = part.tool_name or ""
            if name.endswith(("wait_tasks", "spawn_agent_task")):
                found.append(
                    {
                        "tool": name,
                        "state": getattr(part, "state", None),
                        "input": part.input,
                        "text": (part.text or "")[:3000],
                        "content": [(c.text or "")[:3000] for c in (part.content or [])],
                    }
                )
    return found


TERMINAL = {"completed", "failed", "cancelled"}


def _settled(clio: Clio, handle: str, seen: list[tuple[float, str]]) -> dict[str, Any] | None:
    row = clio.get(f"/v1/agent-tasks/{handle}")
    status = str(row.get("status"))
    if not seen or seen[-1][1] != status:
        seen.append((time.time(), status))
    return row if status in TERMINAL else None


# Boots a real server (clio-core included); each step is bounded well under this.
@pytest.mark.timeout(900)
def test_a_explicit_output_limit(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio(
        "limit",
        extra_env={
            "CLIO_LM_PROVIDER": "vllm",
            "CLIO_LM_MODEL": MODEL,
            "CLIO_LM_MAX_TOKENS": "400",
        },
    )
    clio.model.close()
    clio.model = ReasoningModel()
    model = clio.model
    clio.extra_env["CLIO_LM_API_BASE"] = model.base_url
    model.play(rules(), default={"text": "Done."})
    proof = Proof("case-a-output-limit", clio, model)
    try:
        clio.start()
        parent, task = _start_parent(clio, proof)
        handle, child = task["task_id"], task["child_session_id"]
        proof.data["child"] = child
        seen: list[tuple[float, str]] = []
        proof.data["task_statuses"] = seen
        settled = wait_for(lambda: _settled(clio, handle, seen), 180, "the child task to settle")
        proof.mark("child_settled")
        proof.data["task_settled"] = settled
        proof.data["task_result"] = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")
        wait_for(lambda: _status(clio, parent) not in BUSY, 180, "the parent turn to finish")
        proof.mark("parent_idle")
        wait_for(lambda: _status(clio, child) not in BUSY, 60, "the child turn to finish")
        proof.data["child_status"] = _status(clio, child)
        proof.data["parent_status"] = _status(clio, parent)
        proof.data["parent_texts"] = _assistant_texts(clio, parent)
        proof.data["child_texts"] = _assistant_texts(clio, child)
        proof.data["parent_tools"] = _parent_wait_parts(clio, parent)
        time.sleep(15)
        proof.mark("quiet_window_end")
        streams = [r for r in model.streams() if r["child"]]
        assert streams, "the child never reached the reasoning stream"
        assert all(r["max_tokens"] == 400 or r["max_completion_tokens"] == 400 for r in streams)
        assert all(r["end"] == "finish_length" for r in streams), streams
        assert settled["status"] == "failed", settled
        typed = json.dumps([settled, proof.data["task_result"]], default=str)
        assert "output_truncated" in typed or "truncat" in typed.lower(), typed[:4000]
        reason = str((proof.data.get("task_result") or {}).get("reason") or "")
        assert "truncated" in reason, f"the failed task's reason is {reason!r}"
        assert any("PARENT-SAW" in t for t in proof.data["parent_texts"]), proof.data
    finally:
        proof.save()


def _stop_case(
    clio: Clio,
    model: ReasoningModel,
    name: str,
    stop: Callable[[str, str], None],
    *,
    settle: bool = True,
) -> None:
    proof = Proof(name, clio, model)
    try:
        before = len(proof.log_lines("late_op rejected"))
        proof.data["late_op_before"] = before
        parent, task = _start_parent(clio, proof)
        handle, child = task["task_id"], task["child_session_id"]
        proof.data["child"] = child
        stream = _child_reasoning(model, proof, deltas=60)
        proof.data["parent_status_before_stop"] = _status(clio, parent)
        proof.data["parent_tools_before_stop"] = _parent_wait_parts(clio, parent)
        stopped = proof.mark("stop_pressed")
        at_stop = next(r for r in model.streams() if r["id"] == stream["id"])
        proof.data["stream_at_stop"] = at_stop
        stop(parent, child)
        seen: list[tuple[float, str]] = []
        proof.data["task_statuses"] = seen
        if not settle:
            # A Stop on the child alone: record what the waiting parent is told over time.
            timeline: list[dict[str, Any]] = []
            proof.data["after_stop_timeline"] = timeline
            deadline = time.time() + 90
            while time.time() < deadline:
                row = clio.get(f"/v1/agent-tasks/{handle}")
                timeline.append(
                    {
                        "t": round(time.time() - stopped, 2),
                        "parent": _status(clio, parent),
                        "child": _status(clio, child),
                        "task_status": row.get("status"),
                        "live_state": row.get("live_state"),
                        "error_reason": row.get("error_reason"),
                    }
                )
                if timeline[-1]["parent"] not in BUSY:
                    proof.mark("parent_idle")
                    break
                time.sleep(2)
            proof.data["task_last"] = clio.get(f"/v1/agent-tasks/{handle}")
            proof.data["parent_tools_after_stop"] = _parent_wait_parts(clio, parent)
            proof.data["parent_texts_after_stop"] = _assistant_texts(clio, parent)
        else:
            try:
                settled = wait_for(
                    lambda: _settled(clio, handle, seen), 60, "the child task to settle"
                )
            finally:
                proof.data["task_last"] = clio.get(f"/v1/agent-tasks/{handle}")
            proof.mark("child_settled")
            proof.data["task_settled"] = settled
            wait_for(lambda: _status(clio, parent) not in BUSY, 60, "the parent turn to end")
            proof.mark("parent_idle")
        wait_for(lambda: _status(clio, child) not in BUSY, 60, "the child turn to end")
        proof.mark("child_idle")
        ended = wait_for(
            lambda: next(
                (r for r in model.streams() if r["id"] == stream["id"] and r["ended"]), None
            ),
            60,
            "CLIO to close the upstream stream",
        )
        proof.data["stream_closed_after_stop_s"] = round(ended["ended"] - stopped, 3)
        proof.data["deltas_written_after_stop"] = ended["deltas"] - at_stop["deltas"]
        proof.data["last_delta_after_stop_s"] = round((ended["last_delta_at"] or 0) - stopped, 3)
        time.sleep(15)
        proof.mark("quiet_window_end")
        proof.data["parent_status"] = _status(clio, parent)
        proof.data["child_status"] = _status(clio, child)
        proof.data["parent_texts"] = _assistant_texts(clio, parent)
        proof.data["child_texts"] = _assistant_texts(clio, child)
        proof.data["parent_tools"] = _parent_wait_parts(clio, parent)
        proof.data["task_result"] = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")
        later = [
            r
            for r in model.streams()
            if r["child"] and r["started"] > stopped and r["id"] != stream["id"]
        ]
        proof.data["streams_started_after_stop"] = later
        late = proof.log_lines("late_op rejected")[before:]
        proof.data["late_op_after_stop"] = late[:60]
        assert ended["end"].startswith("client_disconnected"), ended
        assert proof.data["stream_closed_after_stop_s"] < 15, proof.data
        assert not later, later
        assert not late, late[:10]
        assert proof.data["parent_status"] not in BUSY, (
            "the parent still waits after its child was stopped",
            proof.data.get("after_stop_timeline", [])[-3:],
        )
        if not settle:
            told = json.dumps(proof.data["parent_tools"], default=str)
            assert "stopped" in told.lower(), told[:4000]
    finally:
        proof.save()


# Boots a real server (clio-core included) and runs two delegations on it.
@pytest.mark.timeout(900)
def test_b_c_user_stop(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio("stop", extra_env={"CLIO_LM_PROVIDER": "vllm", "CLIO_LM_MODEL": MODEL})
    clio.model.close()
    clio.model = ReasoningModel()
    model = clio.model
    clio.extra_env["CLIO_LM_API_BASE"] = model.base_url
    model.play(rules(), default={"text": "Done."})
    clio.start()
    with clio.client() as client:

        def stop_parent(parent: str, _child: str) -> None:
            client.sessions.cancel(parent, children="stop")

        def stop_child(_parent: str, child: str) -> None:
            client.sessions.cancel(child, children="stop")

        _stop_case(clio, model, "case-b-stop-parent", stop_parent)
        _stop_case(clio, model, "case-c-stop-child", stop_child, settle=False)
