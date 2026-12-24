"""Hosted proof for #2371 (not for merge): the stopped-child wait against open children.

Installed Windows SDK, real ``clio-agent serve``, a controlled vLLM-compatible stream.
The parent delegates to ``explore`` children and waits on them. It checks what the new
stopped-child handling (agent waits pass ``settle_stopped``) does to children that are
stopped, yielded or batched, and to a follow-up to a stopped child:

* D: the person stops a reasoning child; the parent's wait returns ``stopped``. A later
  message from the parent to the stopped child is held: its receipt says
  ``delivery: held`` (``stopped_by_person``), the child does not run, and once the person
  resumes it the kept message is answered and a wait returns that answer.
* E: a child is refused a read by the person's rule, then yields its assignment open.
  The parent's wait has no time limit and still returns, ``interrupted``
  ``awaiting_input``, with the child unfinished (never ``stopped``), marked ``waiting``,
  and its last report naming the refused read. A message to it is not held
  (``delivery: eligible``); it finishes and a wait returns its answer.
* F: ``spawn_agents_parallel(wait=true)`` with one child that answers and one the person
  stops: the batch reports both outcomes.
* G (#1971): a child's reads are refused by the person's rule and fail, then it answers a
  placeholder. The parent's untimed wait returns the placeholder with
  ``failed_tool_calls`` naming the refusal (``outcome: denied``) and the failure.
* H (#1971): a child's read is refused and it then ends with no output. The parent's
  untimed wait returns ``failed`` with the real reason and the refused read.

Refusals are ordinary: a person's deny rule on ``*vault*`` paths, over synthetic files.

The model is a controlled stream served from this process, not a real Minerva run.
Evidence goes to ``children-evidence/`` under the checkout, written even on failure.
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
EXPLORER = "read-only explorer"  # only the explore child's system prompt says this
OUT = REPO / "children-evidence"
DELTA = "The pebble rests; considering its weight again. "
DELTA_TOKENS = 8
DELTA_EVERY_S = 0.05
# Bounds this harness's own stream so a defect cannot hang the runner; not a CLIO limit.
HARNESS_STREAM_BOUND_S = 240.0
MARKERS = ("KID-D", "KID-E", "KID-F1", "KID-F2", "KID-G", "KID-H")
VAULT_RULE = {
    "action": "deny",
    "scope": "workspace",
    "scope_id": "*",
    "tool_name_pattern": "*",
    "path_pattern": "*vault*",
}


def _all_text(body: dict[str, Any]) -> str:
    return "\n".join(
        scripted._text_of(m.get("content"))
        for m in body.get("messages") or []
        if isinstance(m, dict) and m.get("role") != "tool"
    )


class _ProofConversation(scripted.Conversation):
    """Adds ``any``: a substring of every non-tool message (a child's assignment and its
    mail may arrive outside the latest person message)."""

    def __init__(self, body: dict[str, Any]) -> None:
        super().__init__(body)
        self.everything = _all_text(body)
        if not self.user:
            self.user = self.everything
        self.since_tool = _since_tool(body)

    def matches(self, when: dict[str, Any]) -> bool:
        rest = {k: v for k, v in when.items() if k not in {"any", "since_tool"}}
        if "any" in when and str(when["any"]).lower() not in self.everything.lower():
            return False
        if "since_tool" in when:
            wanted = when["since_tool"]
            if wanted is None and self.since_tool:
                return False
            if wanted is not None and (
                not self.since_tool or scripted.resolve_tool(str(wanted), [self.since_tool]) is None
            ):
                return False
        return super().matches(rest)


def _since_tool(body: dict[str, Any]) -> str:
    """The latest tool result's name after the latest person message, whatever follows it
    (CLIO may append a notice after a tool result; ``after_tool`` then reads empty)."""
    messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    names: dict[str, str] = {}
    latest = ""
    for message in messages[last_user + 1 :]:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id"):
                    names[str(call["id"])] = str((call.get("function") or {}).get("name") or "")
        elif message.get("role") == "tool":
            latest = names.get(str(message.get("tool_call_id") or ""), "?") or "?"
    return latest


def _tail(row: dict[str, Any]) -> list[list[str]]:
    """The request's last three messages as (role, start of text), so a wake's trigger is
    visible in evidence."""
    return [[str(part) for part in m] for m in (row.get("messages") or [])[-3:]]


scripted.Conversation = _ProofConversation  # proof harness: the base handler reads this name


def _marker(text: str) -> str:
    found = [m for m in MARKERS if m in text]
    return max(found, key=len) if found else ""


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
        label, reply, _calls = self.srv.script.choose(convo)
        if not reply.get("reason_forever"):
            super()._complete(body)
            return
        server = cast_server(self.srv)
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "rule": label,
            "marker": _marker(_all_text(body)),
            "after_tool": convo.after_tool,
            "started": time.time(),
            "deltas": 0,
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

        def write(delta: dict[str, Any]) -> None:
            payload = {
                "id": ident,
                "object": "chat.completion.chunk",
                "created": created,
                "model": MODEL,
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        try:
            write({"role": "assistant", "content": ""})
            while True:
                if time.time() - record["started"] > HARNESS_STREAM_BOUND_S:
                    record["end"] = "harness_bound"
                    break
                write({"reasoning": DELTA})
                record["deltas"] += 1
                record["last_delta_at"] = time.time()
                time.sleep(DELTA_EVERY_S)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as exc:
            record["end"] = f"client_disconnected:{type(exc).__name__}"
        finally:
            record["ended"] = time.time()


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


def _kid(marker: str, **extra: Any) -> dict[str, Any]:
    return {"system": EXPLORER, "any": marker, **extra}


def _pw(marker: str, after: str | None) -> dict[str, Any]:
    return {"user": marker, "since_tool": after}


def _calls_after(model: ReasoningModel, marker: str, since: float) -> list[dict[str, Any]]:
    """The parent's model requests after ``since`` (a wake after it already answered)."""
    return [
        {"at": r["at"], "rule": r["rule"], "step": r.get("step"), "tail": _tail(r)}
        for r in model.requests()
        if r.get("at", 0) > since and marker in str(r.get("user", ""))
    ]


def rules(handles: dict[str, Any]) -> list[dict[str, Any]]:
    """Every case's rules; follow-ups appear once their handles are known."""
    read = {"path": "notes.txt"}
    found: list[dict[str, Any]] = [
        # Children. A follow-up message is matched first, so it ends the assignment.
        {"when": _kid("KID-D-FINISH"), "reply": {"text": "ANSWER-D the pebble weighs 12 g."}},
        {"when": _kid("KID-E-FINISH"), "reply": {"text": "ANSWER-E the pebble weighs 12 g."}},
        {"when": _kid("KID-F2"), "reply": {"text": "ANSWER-F2 the pebble weighs 12 g."}},
        _call(
            _kid("KID-E", after_tool="read_file"),
            "submit",
            {"answer": "PARTIAL-E the note is read.", "assignment_disposition": "yield"},
        ),
        {"when": _kid("KID-E", after_tool="submit"), "reply": {"text": "PARTIAL-E-TEXT"}},
        {"when": _kid("KID-D", after_tool="read_file"), "reply": {"reason_forever": True}},
        {"when": _kid("KID-F1", after_tool="read_file"), "reply": {"reason_forever": True}},
        _call(_kid("KID-D", tool_count=0), "read_file", read),
        _call(_kid("KID-E", tool_count=0), "read_file", {"path": "vault-e.txt"}),
        _call(_kid("KID-F1", tool_count=0), "read_file", read),
        # #1971: refused and failed reads, then a placeholder answer or no output at all.
        _call(_kid("KID-G", tool_count=0), "read_file", {"path": "vault-g.txt"}),
        _call(_kid("KID-G", tool_count=1), "read_file", {"path": "missing-g.txt"}),
        {"when": _kid("KID-G"), "reply": {"text": "PLACEHOLDER-G: no findings."}},
        _call(_kid("KID-H", tool_count=0), "read_file", {"path": "vault-h.txt"}),
        {"when": _kid("KID-H"), "reply": {"text": ""}},
        # Case D, first turn: spawn, wait, report.
        _call(
            _pw("ALPHA-D", None),
            "spawn_agent_task",
            {"agent": "explore", "task": "KID-D: read notes.txt, then think it over."},
        ),
        _call(
            _pw("ALPHA-D", "spawn_agent_task"),
            "wait_tasks",
            {"tasks": ["{{tool_json:task_id}}"], "return_when": "all"},
        ),
        {"when": _pw("ALPHA-D", "wait_tasks"), "reply": {"text": "ALPHA-D-SAW {{tool_result}}"}},
        # Case E, first turn: spawn, a bounded wait (a yielded child stays open), report.
        _call(
            _pw("ALPHA-E", None),
            "spawn_agent_task",
            {"agent": "explore", "task": "KID-E: read vault-e.txt and report back."},
        ),
        _call(
            _pw("ALPHA-E", "spawn_agent_task"),
            "wait_tasks",
            {"tasks": ["{{tool_json:task_id}}"], "return_when": "all", "timeout_s": 25},
        ),
        {"when": _pw("ALPHA-E", "wait_tasks"), "reply": {"text": "ALPHA-E-SAW {{tool_result}}"}},
        # Cases G and H (#1971): spawn, untimed wait, report.
        *[
            row
            for case, task in (
                ("G", "KID-G: read vault-g.txt and missing-g.txt, then report."),
                ("H", "KID-H: read vault-h.txt, then report."),
            )
            for row in (
                _call(
                    _pw(f"ALPHA-{case}", None),
                    "spawn_agent_task",
                    {"agent": "explore", "task": task},
                ),
                _call(
                    _pw(f"ALPHA-{case}", "spawn_agent_task"),
                    "wait_tasks",
                    {"tasks": ["{{tool_json:task_id}}"], "return_when": "all"},
                ),
                {
                    "when": _pw(f"ALPHA-{case}", "wait_tasks"),
                    "reply": {"text": f"ALPHA-{case}-SAW {{{{tool_result}}}}"},
                },
            )
        ],
        # Case F: a batch with wait=true.
        _call(
            _pw("ALPHA-F", None),
            "spawn_agents_parallel",
            {
                "spawns": [
                    {
                        "agent": "explore",
                        "task": "KID-F1: read notes.txt, then think it over.",
                        "name": "kid-f1",
                    },
                    {
                        "agent": "explore",
                        "task": "KID-F2: say what a pebble weighs.",
                        "name": "kid-f2",
                    },
                ],
                "wait": True,
            },
        ),
        {
            "when": _pw("ALPHA-F", "spawn_agents_parallel"),
            "reply": {"text": "ALPHA-F-SAW {{tool_result}}"},
        },
    ]
    for case in ("D", "E"):
        handle = handles.get(case)
        if not handle:
            continue
        found += [
            _call(
                _pw(f"BRAVO-{case}", None),
                "send_agent_message",
                {"target": handle, "message": f"KID-{case}-FINISH: give your answer now."},
            ),
            _call(
                _pw(f"BRAVO-{case}", "send_agent_message"),
                "wait_tasks",
                {"tasks": [handle], "return_when": "all", "timeout_s": 240},
            ),
            {
                "when": _pw(f"BRAVO-{case}", "wait_tasks"),
                "reply": {"text": f"BRAVO-{case}-SAW {{{{tool_result}}}}"},
            },
        ]
    if handles.get("D"):
        found += [
            _call(
                _pw("CHARLIE-D", None),
                "wait_tasks",
                {"tasks": [handles["D"]], "return_when": "all", "timeout_s": 120},
            ),
            {
                "when": _pw("CHARLIE-D", "wait_tasks"),
                "reply": {"text": "CHARLIE-D-SAW {{tool_result}}"},
            },
        ]
    if handles.get("F"):
        found += [
            _call(
                _pw("BRAVO-F", None),
                "wait_tasks",
                {"tasks": list(handles["F"]), "return_when": "all", "timeout_s": 120},
            ),
            {
                "when": _pw("BRAVO-F", "wait_tasks"),
                "reply": {"text": "BRAVO-F-SAW {{tool_result}}"},
            },
        ]
    return found


class Proof:
    """One case's evidence, written even when an assertion fails."""

    def __init__(self, name: str, clio: Clio, model: ReasoningModel) -> None:
        self.name, self.clio, self.model = name, clio, model
        self.data: dict[str, Any] = {"case": name, "marks": {}}
        OUT.mkdir(parents=True, exist_ok=True)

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
            {**{k: v for k, v in row.items() if k != "messages"}, "tail": _tail(row)}
            for row in self.model.requests()
        ][-60:]
        self.data["late_op_rejected_count"] = len(self.log_lines("late_op rejected"))
        (OUT / f"{self.name}.json").write_text(
            json.dumps(self.data, indent=1, default=str), encoding="utf-8"
        )
        try:
            shutil.copy(self.clio.log_path(), OUT / f"{self.name}-server.log")
        except OSError:
            pass


def _patch(clio: Clio, path: str, body: Any) -> Any:
    response = httpx.patch(
        clio.url + path, json=body, headers={"Authorization": f"Bearer {clio.token}"}, timeout=30
    )
    response.raise_for_status()
    return response.json() if response.content else None


def _status(clio: Clio, sid: str) -> str:
    with clio.client() as client:
        return client.sessions.get(sid).status


def _texts(clio: Clio, sid: str) -> list[str]:
    """Assistant texts, oldest first (the API lists newest first)."""
    with clio.client() as client:
        messages = list(client.messages.list(sid))[::-1]
    return [m.text() for m in messages if m.role == "assistant"]


def _whole_output(clio: Clio, sid: str, call_id: str) -> str:
    """A tool call's whole stored output (a transcript part holds a bounded preview)."""
    if not call_id:
        return ""
    body = clio.get(f"/v1/sessions/{sid}/tools?ids={call_id}")
    rows = body.get("tools") or []
    if not rows:
        return ""
    output = rows[0].get("output")
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            return output
    if isinstance(output, list) and all(isinstance(b, dict) and "text" in b for b in output):
        # Stored as content blocks: the tool's result is each block's text.
        texts = []
        for block in output:
            text = str(block.get("text") or "")
            try:
                texts.append(json.dumps(json.loads(text), default=str))
            except ValueError:
                texts.append(text)
        return "\n".join(texts)
    return json.dumps(output, default=str)


def _tool_parts(clio: Clio, sid: str) -> list[dict[str, Any]]:
    """The delegation tool parts, oldest first, each result with its whole output."""
    with clio.client() as client:
        messages = list(client.messages.list(sid))[::-1]
    found = []
    for message in messages:
        for part in message.parts:
            name = part.tool_name or ""
            if name.endswith(
                ("wait_tasks", "spawn_agent_task", "spawn_agents_parallel", "send_agent_message")
            ):
                is_result = getattr(part, "type", "") == "tool_result"
                call_id = str(getattr(part, "call_id", "") or "")
                found.append(
                    {
                        "tool": name,
                        "type": getattr(part, "type", None),
                        "call_id": call_id,
                        "state": getattr(part, "state", None),
                        "input": part.input,
                        "text": (part.text or "")[:16000],
                        "content": [(c.text or "")[:16000] for c in (part.content or [])],
                        "whole": _whole_output(clio, sid, call_id) if is_result else "",
                    }
                )
    return found


def _results(parts: list[dict[str, Any]], tool: str) -> list[str]:
    """Each call's result: its whole output when stored, else the part's own text."""
    return [
        p.get("whole") or p["text"] + "\n".join(p["content"])
        for p in parts
        if p["tool"].endswith(tool)
    ]


def _task(clio: Clio, handle: str) -> dict[str, Any]:
    return clio.get(f"/v1/agent-tasks/{handle}")


def _tasks(clio: Clio, parent: str) -> list[dict[str, Any]]:
    return list(clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"] or [])


def _send(clio: Clio, sid: str, text: str) -> None:
    with clio.client() as client:
        client.messages.post(sid, text)


def _parent(clio: Clio, title: str) -> str:
    with clio.client() as client:
        parent = client.sessions.create(title=title, approval_mode="bypass").id
    _patch(clio, f"/v1/sessions/{parent}/agent", {"add": ["delegation"]})
    return parent


def _reasoning(model: ReasoningModel, marker: str, *, deltas: int) -> dict[str, Any]:
    def live() -> dict[str, Any] | None:
        rows = [r for r in model.streams() if r["marker"] == marker and r["ended"] is None]
        return rows[-1] if rows and rows[-1]["deltas"] >= deltas else None

    return wait_for(live, 240, f"{marker} reasoning after its tool result")


def _idle(clio: Clio, sid: str, label: str, timeout: float = 300) -> None:
    wait_for(lambda: _status(clio, sid) not in BUSY, timeout, label)


def _answered(clio: Clio, sid: str, marker: str) -> bool:
    """The person's ``marker`` message has an assistant reply after it."""
    with clio.client() as client:
        messages = list(client.messages.list(sid))[::-1]
    asked = [i for i, m in enumerate(messages) if m.role == "user" and marker in m.text()]
    return bool(asked) and any(m.role == "assistant" for m in messages[asked[-1] + 1 :])


def _follow_up(clio: Clio, sid: str, text: str, label: str, timeout: float = 300) -> None:
    """Send ``text`` and wait for its own turn: the post is accepted before the turn runs."""
    _send(clio, sid, text)
    marker = text.split(":", 1)[0]
    wait_for(
        lambda: _answered(clio, sid, marker) and _status(clio, sid) not in BUSY, timeout, label
    )


def _stream_closed(model: ReasoningModel, stream_id: str) -> dict[str, Any]:
    return wait_for(
        lambda: next(
            (r for r in model.streams() if r["id"] == stream_id and r["ended"] is not None), None
        ),
        60,
        "the stopped child's stream to close",
    )


def _quiet(model: ReasoningModel, marker: str, since: float) -> list[dict[str, Any]]:
    """Reasoning streams for ``marker`` opened after ``since`` (none after a Stop)."""
    return [r for r in model.streams() if r["marker"] == marker and r["started"] > since]


def _case_d(clio: Clio, model: ReasoningModel, handles: dict[str, Any]) -> None:
    proof = Proof("case-d-stopped-then-follow-up", clio, model)
    try:
        parent = _parent(clio, "Proof 2371 D")
        proof.data["parent"] = parent
        _send(clio, parent, "ALPHA-D: delegate the pebble question and wait for it.")
        task = wait_for(lambda: (_tasks(clio, parent) or [None])[0], 240, "the D child task")
        handle, child = task["task_id"], task["child_session_id"]
        proof.data.update(handle=handle, child=child)
        stream = _reasoning(model, "KID-D", deltas=60)
        proof.data["parent_status_before_stop"] = _status(clio, parent)
        stopped = proof.mark("stop_pressed")
        with clio.client() as client:
            client.sessions.cancel(child, children="stop")
        proof.data["stream_after_stop"] = _stream_closed(model, stream["id"])
        _idle(clio, parent, "the D parent to finish after the Stop")
        proof.mark("parent_idle_after_stop")
        proof.data["task_after_stop"] = _task(clio, handle)
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_stop"] = parts
        proof.data["parent_texts_after_stop"] = _texts(clio, parent)
        waits = _results(parts, "wait_tasks")
        assert waits and '"stopped"' in waits[-1], waits
        assert any("ALPHA-D-SAW" in t for t in proof.data["parent_texts_after_stop"])
        time.sleep(10)
        idle_at = proof.data["marks"]["parent_idle_after_stop"]
        proof.data["parent_calls_after_idle"] = _calls_after(model, "ALPHA-D", idle_at)
        proof.data["stop_turn_calls"] = _calls_after(model, "ALPHA-D", stopped)
        assert not _quiet(model, "KID-D", stopped + 1), "the stopped child reasoned again"

        handles["D"] = handle
        model.play(rules(handles), default={"text": "Done."})
        follow = proof.mark("follow_up_sent")
        _follow_up(
            clio,
            parent,
            "BRAVO-D: ask the stopped child to finish, then wait for it.",
            "the D follow-up turn",
        )
        proof.mark("parent_idle_after_follow_up")
        proof.data["task_after_follow_up"] = _task(clio, handle)
        proof.data["child_status_after_follow_up"] = _status(clio, child)
        proof.data["tasks_after_follow_up"] = _tasks(clio, parent)
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_follow_up"] = parts
        proof.data["parent_texts_after_follow_up"] = _texts(clio, parent)
        proof.data["child_texts"] = _texts(clio, child)
        proof.data["follow_up_streams"] = _quiet(model, "KID-D", follow)
        sends = _results(parts, "send_agent_message")
        waits = [w for w in _results(parts, "wait_tasks") if w]
        assert sends, "the parent did not message the stopped child"
        # The receipt says the message is held by the person's Stop, not just accepted.
        assert '"delivery": "held"' in sends[-1], sends[-1]
        assert '"stopped_by_person"' in sends[-1], sends[-1]
        # A person's Stop holds agent mail until the person acts (conversation_stop_hold):
        # the parent's wait settles the held child as stopped at once instead of timing out.
        assert len(waits) >= 2 and '"stopped"' in waits[-1], waits
        assert '"timed_out": false' in waits[-1], waits[-1]
        assert not proof.data["follow_up_streams"], "a held message started the stopped child"
        assert any("BRAVO-D-SAW" in t for t in proof.data["parent_texts_after_follow_up"])

        resumed = proof.mark("person_resumed_child")
        proof.data["resume"] = clio.post(f"/v1/sessions/{child}/agent-controls/{handle}/resume")
        proof.data["task_after_resume"] = wait_for(
            lambda: next(
                (t for t in [_task(clio, handle)] if t.get("status") not in {"active", "pending"}),
                None,
            ),
            240,
            "the resumed D child to finish",
        )
        proof.data["child_texts_after_resume"] = _texts(clio, child)
        proof.data["resume_streams"] = _quiet(model, "KID-D", resumed)
        _idle(clio, parent, "the D parent after the resumed child finished")
        _follow_up(clio, parent, "CHARLIE-D: wait for the child again.", "the D resumed wait")
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_resume"] = parts
        proof.data["parent_texts_after_resume"] = _texts(clio, parent)
        waits = [w for w in _results(parts, "wait_tasks") if w]
        assert any("ANSWER-D" in t for t in proof.data["child_texts_after_resume"])
        assert len(waits) >= 3 and "ANSWER-D" in waits[-1], waits
        assert '"stopped"' not in waits[-1], waits[-1]
        assert any("CHARLIE-D-SAW" in t for t in proof.data["parent_texts_after_resume"])
    finally:
        proof.save()


def _case_e(clio: Clio, model: ReasoningModel, handles: dict[str, Any]) -> None:
    proof = Proof("case-e-yielded", clio, model)
    try:
        parent = _parent(clio, "Proof 2371 E")
        proof.data["parent"] = parent
        _send(clio, parent, "ALPHA-E: delegate the note and wait for it.")
        task = wait_for(lambda: (_tasks(clio, parent) or [None])[0], 240, "the E child task")
        handle, child = task["task_id"], task["child_session_id"]
        proof.data.update(handle=handle, child=child)
        _idle(clio, parent, "the E parent's bounded wait to return")
        proof.mark("parent_idle_after_wait")
        proof.data["task_after_wait"] = _task(clio, handle)
        proof.data["child_status_after_wait"] = _status(clio, child)
        proof.data["child_texts_after_wait"] = _texts(clio, child)
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_wait"] = parts
        proof.data["parent_texts_after_wait"] = _texts(clio, parent)
        waits = _results(parts, "wait_tasks")
        assert waits, "the E parent never waited"
        assert '"stopped"' not in waits[-1], waits[-1]
        # A yielded child stays open: the wait does not end early for it (a person or a
        # message may still answer it), and when the wait returns it says what the child
        # is waiting for and what it was refused.
        assert '"timed_out": true' in waits[-1], waits[-1]
        assert '"interrupted"' not in waits[-1], waits[-1]
        assert '"waiting": "awaiting_input"' in waits[-1], waits[-1]
        assert "PARTIAL-E" in waits[-1], waits[-1]
        assert '"outcome": "denied"' in waits[-1] and "denied by permission gate" in waits[-1]
        assert proof.data["task_after_wait"].get("status") not in {"completed", "failed"}
        assert any("ALPHA-E-SAW" in t for t in proof.data["parent_texts_after_wait"])

        handles["E"] = handle
        model.play(rules(handles), default={"text": "Done."})
        proof.mark("follow_up_sent")
        _follow_up(
            clio,
            parent,
            "BRAVO-E: ask the child to finish, then wait for it.",
            "the E follow-up turn",
        )
        proof.mark("parent_idle_after_follow_up")
        proof.data["task_after_follow_up"] = _task(clio, handle)
        proof.data["tasks_after_follow_up"] = _tasks(clio, parent)
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_follow_up"] = parts
        proof.data["parent_texts_after_follow_up"] = _texts(clio, parent)
        proof.data["child_texts"] = _texts(clio, child)
        waits = _results(parts, "wait_tasks")
        sends = _results(parts, "send_agent_message")
        assert sends and '"delivery": "eligible"' in sends[-1], sends
        assert '"held"' not in sends[-1], sends[-1]
        assert len(waits) >= 2 and "ANSWER-E" in waits[-1], waits
        assert '"stopped"' not in waits[-1], waits[-1]
    finally:
        proof.save()


def _case_refused(clio: Clio, model: ReasoningModel, proof: Proof, case: str) -> list[str]:
    """Run one #1971 parent: spawn, untimed wait, and the parent's own report."""
    parent = _parent(clio, f"Proof 1971 {case}")
    proof.data["parent"] = parent
    sent = proof.mark("alpha_sent")
    _send(clio, parent, f"ALPHA-{case}: delegate the vault check and wait for it.")
    task = wait_for(lambda: (_tasks(clio, parent) or [None])[0], 240, f"the {case} child task")
    handle, child = task["task_id"], task["child_session_id"]
    proof.data.update(handle=handle, child=child)
    _idle(clio, parent, f"the {case} parent's untimed wait to return")
    proof.data["wait_returned_after_s"] = round(proof.mark("parent_idle") - sent, 1)
    # Bounded by the child's own end, not by a timeout: the untimed wait returned.
    assert proof.data["wait_returned_after_s"] < 120, proof.data["wait_returned_after_s"]
    proof.data["task_after_wait"] = _task(clio, handle)
    proof.data["child_status_after_wait"] = _status(clio, child)
    proof.data["child_texts"] = _texts(clio, child)
    parts = _tool_parts(clio, parent)
    proof.data["parent_tools"] = parts
    proof.data["parent_texts"] = _texts(clio, parent)
    waits = _results(parts, "wait_tasks")
    assert waits, f"the {case} parent never waited"
    assert any(f"ALPHA-{case}-SAW" in t for t in proof.data["parent_texts"])
    time.sleep(10)
    idle_at = proof.data["marks"]["parent_idle"]
    proof.data["parent_calls_after_idle"] = _calls_after(model, f"ALPHA-{case}", idle_at)
    assert not proof.data["parent_calls_after_idle"], "the parent kept running after its report"
    return waits


def _case_g(clio: Clio, model: ReasoningModel, handles: dict[str, Any]) -> None:
    proof = Proof("case-g-refused-then-placeholder", clio, model)
    try:
        waits = _case_refused(clio, model, proof, "G")
        final = waits[-1]
        assert proof.data["task_after_wait"].get("status") == "completed", proof.data
        assert "PLACEHOLDER-G" in final, final
        assert '"failed_tool_calls"' in final, final
        assert '"outcome": "denied"' in final and "denied by permission gate" in final, final
        assert "missing-g.txt" in final, final
    finally:
        proof.save()


def _case_h(clio: Clio, model: ReasoningModel, handles: dict[str, Any]) -> None:
    proof = Proof("case-h-refused-then-empty", clio, model)
    try:
        waits = _case_refused(clio, model, proof, "H")
        final = waits[-1]
        # The child's turn made a (refused) call, which counts as operation output, so it
        # settles completed with an empty answer; the parent still gets the real reason.
        assert proof.data["task_after_wait"].get("status") == "completed", proof.data
        assert not any(t.strip() for t in proof.data["child_texts"]), proof.data["child_texts"]
        assert '"failed_tool_calls"' in final, final
        assert '"outcome": "denied"' in final and "denied by permission gate" in final, final
        assert '"answer": ""' in final, final
    finally:
        proof.save()


def _batch_child(clio: Clio, rows: list[dict[str, Any]], marker: str, name: str) -> dict[str, Any]:
    for row in rows:
        if name in json.dumps(row, default=str):
            return row
    for row in rows:
        with clio.client() as client:
            msgs = client.messages.list(row["child_session_id"])
        if any(marker in (m.text() or "") for m in msgs):
            return row
    raise AssertionError(f"no batch child carries {marker}: {rows}")


def _case_f(clio: Clio, model: ReasoningModel, handles: dict[str, Any]) -> None:
    proof = Proof("case-f-batch-wait", clio, model)
    try:
        parent = _parent(clio, "Proof 2371 F")
        proof.data["parent"] = parent
        _send(clio, parent, "ALPHA-F: survey the pebble with two children and wait for both.")
        wait_for(lambda: len(_tasks(clio, parent)) >= 2, 240, "the two batch children")
        stream = _reasoning(model, "KID-F1", deltas=60)
        rows = _tasks(clio, parent)
        f1 = _batch_child(clio, rows, "KID-F1", "kid-f1")
        f2 = next(r for r in rows if r["task_id"] != f1["task_id"])
        proof.data.update(f1=f1, f2=f2)
        proof.data["parent_status_before_stop"] = _status(clio, parent)
        proof.data["parent_tools_before_stop"] = _tool_parts(clio, parent)
        proof.data["f2_before_stop"] = _task(clio, f2["task_id"])
        stopped = proof.mark("stop_pressed")
        with clio.client() as client:
            client.sessions.cancel(f1["child_session_id"], children="stop")
        proof.data["stream_after_stop"] = _stream_closed(model, stream["id"])
        _idle(clio, parent, "the F parent to finish after the Stop")
        proof.mark("parent_idle_after_stop")
        proof.data["f1_after_stop"] = _task(clio, f1["task_id"])
        proof.data["f2_after_stop"] = _task(clio, f2["task_id"])
        parts = _tool_parts(clio, parent)
        proof.data["parent_tools_after_stop"] = parts
        proof.data["parent_texts_after_stop"] = _texts(clio, parent)
        batch = _results(parts, "spawn_agents_parallel")
        assert batch, "the batch call left no result"
        proof.data["batch_reported_both"] = '"stopped"' in batch[-1] and "ANSWER-F2" in batch[-1]
        if not proof.data["batch_reported_both"]:
            # The batch returned early (mail): the person asks the parent to wait again.
            handles["F"] = [f1["task_id"], f2["task_id"]]
            model.play(rules(handles), default={"text": "Done."})
            _follow_up(
                clio, parent, "BRAVO-F: wait for both children again.", "the F follow-up wait"
            )
            parts = _tool_parts(clio, parent)
            proof.data["parent_tools_after_follow_up"] = parts
            waits = _results(parts, "wait_tasks")
            assert waits, parts
            final = waits[-1]
        else:
            final = batch[-1]
        assert '"stopped"' in final and "ANSWER-F2" in final, final
        time.sleep(10)
        idle_at = proof.data["marks"]["parent_idle_after_stop"]
        proof.data["parent_calls_after_idle"] = _calls_after(model, "ALPHA-F", idle_at)
        proof.data["stop_turn_calls"] = _calls_after(model, "ALPHA-F", stopped)
        assert not _quiet(model, "KID-F1", stopped + 1), "the stopped child reasoned again"
    finally:
        proof.save()


# Boots one real server (clio-core included) for five cases; each step is bounded
# well under this, and the explore children each probe their model once (~70 s).
@pytest.mark.timeout(2700)
def test_children_after_stop(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio(
        "children",
        extra_env={
            "CLIO_LM_PROVIDER": "vllm",
            "CLIO_LM_MODEL": MODEL,
            "CLIO_TOOLS_DEFERRAL": "0",
        },
    )
    clio.model.close()
    clio.model = ReasoningModel()
    model = clio.model
    clio.extra_env["CLIO_LM_API_BASE"] = model.base_url
    handles: dict[str, Any] = {}
    model.play(rules(handles), default={"text": "Done."})
    clio.start()
    (clio.workspace / "notes.txt").write_text("A pebble weighs 12 g.\n", encoding="utf-8")
    # The person's ordinary deny rule: reads of *vault* files are refused (#1971 cases).
    rule = httpx.post(
        clio.url + "/v1/policies",
        json=VAULT_RULE,
        headers={"Authorization": f"Bearer {clio.token}"},
        timeout=30,
    )
    rule.raise_for_status()
    for case in "EGH":
        (clio.workspace / f"vault-{case.lower()}.txt").write_text(
            "Synthetic vault entry.\n", encoding="utf-8"
        )
    failures: dict[str, str] = {}
    cases = (("D", _case_d), ("E", _case_e), ("F", _case_f), ("G", _case_g), ("H", _case_h))
    for name, case in cases:
        try:
            case(clio, model, handles)
        except BaseException as error:  # noqa: BLE001 - record each case, then fail once
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            failures[name] = f"{type(error).__name__}: {str(error)[:3000]}"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps({"failures": failures, "handles": handles, "rule": rule.json()}, indent=1),
        encoding="utf-8",
    )
    assert not failures, failures
