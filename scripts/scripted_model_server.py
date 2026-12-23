#!/usr/bin/env python3
"""A scripted OpenAI-compatible model server for end-to-end journeys.

CLIO runs for real against it: the agent loop, tool routing, MCP servers, permission gate,
sandbox, persistence and the event stream. Only the model's replies are scripted. Point
CLIO's LM Studio provider at it::

    python scripts/scripted_model_server.py --script journey.json --port 0 --port-file port.txt
    CLIO_LM_PROVIDER=lm_studio CLIO_LM_API_BASE=http://127.0.0.1:<port>/v1 \
        CLIO_LM_MODEL=clio-scripted clio-agent serve

The script is standard library only, so any Python 3.10+ can run it from a CLIO checkout
(gact-tui's UI journeys run it from the pinned ``external`` checkout).

Script format (JSON)::

    {
      "model": "clio-scripted",            # optional; the id /v1/models reports
      "context_length": 131072,            # optional
      "rules": [
        {"when": {"user": "notes.txt", "step": 0},
         "reply": {"calls": [{"name": "read_file", "arguments": {"path": "notes.txt"}}]}},
        {"when": {"user": "notes.txt", "after_tool": "read_file"},
         "reply": {"text": "notes.txt says: {{tool_result}}"}}
      ],
      "default": {"text": "Nothing is scripted for that."}
    }

A request matches the first rule whose ``when`` holds:

* ``user``: case-insensitive substring of the latest person message;
* ``step``: how many model replies this turn already has (0 = the turn's first call);
* ``after_tool``: the latest message is the result of this tool (``"*"``: any tool);
* ``system``: case-insensitive substring of the system prompt;
* ``history``: case-insensitive substring of everything the request carries before the
  latest person message (system prompt and earlier turns), which proves earlier context
  reached the model.

A reply's ``calls`` name a tool by its exact name or by the unique offered tool whose name
ends with it (``read_file`` matches ``fs_read_file``). A rule whose calls name a tool the
request does not offer does not match, so calls without tools (titles, summaries) fall
through to later rules or the default. ``{{tool_result}}`` and ``{{user}}`` in ``text``
expand to the latest tool result and person message. ``delay_s`` holds the reply, which
keeps a turn in flight for interrupt and restart journeys.

Control routes: ``GET /__scripted/journal`` lists every request (path, matched rule, the
model asked for, messages and the offered tool names); ``POST /__scripted/script``
replaces the script; ``POST /__scripted/reset`` clears the journal.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

DEFAULT_SCRIPT: dict[str, Any] = {"rules": [], "default": {"text": "Nothing is scripted for that."}}
_TOOL_RESULT_LIMIT = 4000


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return "" if content is None else str(content)


def _offered_tools(body: dict[str, Any]) -> list[str]:
    names = []
    for tool in body.get("tools") or []:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict) and function.get("name"):
            names.append(str(function["name"]))
    return names


def resolve_tool(name: str, offered: list[str]) -> str | None:
    """The offered tool ``name`` means: exact, else the unique name ending with it."""
    if name in offered:
        return name
    pattern = re.compile(rf"(^|[_.:/-]){re.escape(name)}$")
    hits = [tool for tool in offered if pattern.search(tool)]
    return hits[0] if len(hits) == 1 else None


class Conversation:
    """What a rule can match on in one chat-completions request."""

    def __init__(self, body: dict[str, Any]) -> None:
        messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
        self.offered = _offered_tools(body)
        self.system = "\n".join(
            _text_of(m.get("content")) for m in messages if m.get("role") in {"system", "developer"}
        )
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        self.user = _text_of(messages[last_user].get("content")) if last_user >= 0 else ""
        self.history = "\n".join(_text_of(m.get("content")) for m in messages[: max(last_user, 0)])
        self.step = sum(1 for m in messages[last_user + 1 :] if m.get("role") == "assistant")
        self.last = messages[-1] if messages else {}
        self.after_tool = ""
        self.tool_result = ""
        if self.last.get("role") == "tool":
            self.tool_result = _text_of(self.last.get("content"))[:_TOOL_RESULT_LIMIT]
            call_id = self.last.get("tool_call_id")
            for message in reversed(messages):
                for call in message.get("tool_calls") or []:
                    if call.get("id") == call_id:
                        self.after_tool = str((call.get("function") or {}).get("name") or "")
                        break
                if self.after_tool:
                    break
            self.after_tool = self.after_tool or "?"

    def matches(self, when: dict[str, Any]) -> bool:
        if "user" in when and str(when["user"]).lower() not in self.user.lower():
            return False
        if "system" in when and str(when["system"]).lower() not in self.system.lower():
            return False
        if "history" in when and str(when["history"]).lower() not in self.history.lower():
            return False
        if "step" in when and int(when["step"]) != self.step:
            return False
        if "after_tool" in when:
            wanted = when["after_tool"]
            if wanted is None:
                return not self.after_tool
            if not self.after_tool:
                return False
            if wanted != "*" and resolve_tool(str(wanted), [self.after_tool]) is None:
                return False
        return True


class Script:
    """The rules, swappable while the server runs."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.lock = threading.Lock()
        self.journal: list[dict[str, Any]] = []
        self.data = data

    def choose(self, convo: Conversation) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        """``(rule label, reply, resolved calls)`` for this request."""
        with self.lock:
            rules = list(self.data.get("rules") or [])
            default = dict(self.data.get("default") or DEFAULT_SCRIPT["default"])
        for index, rule in enumerate(rules):
            if not convo.matches(dict(rule.get("when") or {})):
                continue
            reply = dict(rule.get("reply") or {})
            calls = []
            for call in reply.get("calls") or []:
                name = resolve_tool(str(call.get("name")), convo.offered)
                if name is None:
                    break
                calls.append({"name": name, "arguments": call.get("arguments") or {}})
            else:
                return str(rule.get("name") or f"rule[{index}]"), reply, calls
        return "default", default, []

    def record(self, entry: dict[str, Any]) -> None:
        with self.lock:
            self.journal.append(entry)


def _expand(text: str, convo: Conversation) -> str:
    return text.replace("{{tool_result}}", convo.tool_result).replace("{{user}}", convo.user)


def _tokens(value: Any) -> int:
    return max(1, len(json.dumps(value, ensure_ascii=False)) // 4)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def srv(self) -> Server:
        return cast("Server", self.server)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self.srv.verbose:
            sys.stderr.write("scripted-model: " + format % args + "\n")

    def _json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        data = json.loads(self.rfile.read(length) or b"{}")
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        model, window = self.srv.model, self.srv.context_length
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in {"/v1/models", "/models"}:
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": model,
                            "object": "model",
                            "owned_by": "clio-scripted",
                            "context_length": window,
                            "max_context_length": window,
                        }
                    ],
                },
            )
        elif path == "/api/v0/models":
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": model,
                            "object": "model",
                            "type": "llm",
                            "state": "loaded",
                            "max_context_length": window,
                            "loaded_context_length": window,
                        }
                    ],
                },
            )
        elif path == "/api/v1/models":
            self._json(
                200,
                {
                    "models": [
                        {
                            "key": model,
                            "type": "llm",
                            "display_name": model,
                            "max_context_length": window,
                            "loaded_instances": [
                                {"id": model, "config": {"context_length": window}}
                            ],
                        }
                    ]
                },
            )
        elif path in {"/health", "/__scripted/health"}:
            self._json(200, {"ok": True, "model": model})
        elif path == "/__scripted/journal":
            with self.srv.script.lock:
                self._json(200, {"requests": list(self.srv.script.journal)})
        else:
            self._json(404, {"error": {"message": f"not scripted: GET {path}"}})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        try:
            body = self._body()
        except ValueError as exc:
            self._json(400, {"error": {"message": f"invalid JSON: {exc}"}})
            return
        if path in {"/v1/chat/completions", "/chat/completions"}:
            self._complete(body)
        elif path == "/__scripted/script":
            with self.srv.script.lock:
                self.srv.script.data = body
            self._json(200, {"ok": True, "rules": len(body.get("rules") or [])})
        elif path == "/__scripted/reset":
            with self.srv.script.lock:
                self.srv.script.journal.clear()
            self._json(200, {"ok": True})
        elif path.startswith("/api/v1/models/"):
            self._json(200, {"status": "ok", "instance_id": self.srv.model})
        else:
            self._json(404, {"error": {"message": f"not scripted: POST {path}"}})

    def _complete(self, body: dict[str, Any]) -> None:
        convo = Conversation(body)
        label, reply, calls = self.srv.script.choose(convo)
        text = _expand(str(reply.get("text") or ""), convo)
        if calls and not convo.offered:
            calls = []
        self.srv.script.record(
            {
                "at": time.time(),
                "rule": label,
                "model": str(body.get("model") or ""),
                "authorization": self.headers.get("Authorization") or "",
                "step": convo.step,
                "user": convo.user[:500],
                "after_tool": convo.after_tool,
                "tool_result": convo.tool_result[:500],
                "offered": convo.offered,
                "calls": calls,
                "stream": bool(body.get("stream")),
                # The whole request, as (role, start of the text).
                "messages": [
                    (str(m.get("role")), _text_of(m.get("content"))[:500])
                    for m in body.get("messages") or []
                    if isinstance(m, dict)
                ],
            }
        )
        delay = float(reply.get("delay_s") or self.srv.delay_s or 0)
        if delay:
            time.sleep(delay)
        tool_calls = [
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])},
            }
            for c in calls
        ]
        finish = "tool_calls" if tool_calls else "stop"
        usage = {
            "prompt_tokens": _tokens(body.get("messages")),
            "completion_tokens": _tokens([text, tool_calls]),
        }
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        ident, created, model = (
            f"chatcmpl-{uuid.uuid4().hex[:16]}",
            int(time.time()),
            self.srv.model,
        )
        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": text or None}
            if tool_calls:
                message["tool_calls"] = tool_calls
            self._json(
                200,
                {
                    "id": ident,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "usage": usage,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                },
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> None:
            payload = {
                "id": ident,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        chunk({"role": "assistant", "content": ""})
        for start in range(0, len(text), 24):
            chunk({"content": text[start : start + 24]})
        for index, call in enumerate(tool_calls):
            chunk({"tool_calls": [{"index": index, **call}]})
        chunk({}, finish)
        if (body.get("stream_options") or {}).get("include_usage"):
            tail = {
                "id": ident,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [],
                "usage": usage,
            }
            self.wfile.write(f"data: {json.dumps(tail)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        port: int,
        script: Script,
        *,
        model: str,
        context_length: int,
        delay_s: float,
        verbose: bool,
    ) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.script, self.model, self.context_length = script, model, context_length
        self.delay_s, self.verbose = delay_s, verbose


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--script", type=Path, help="journey script (JSON); default: none")
    parser.add_argument("--port", type=int, default=0, help="0 picks a free port")
    parser.add_argument("--port-file", type=Path, help="write the bound port here")
    parser.add_argument("--delay", type=float, default=0.0, help="seconds before every reply")
    parser.add_argument("--verbose", action="store_true", help="log every request to stderr")
    args = parser.parse_args(argv)
    data = json.loads(args.script.read_text(encoding="utf-8")) if args.script else DEFAULT_SCRIPT
    server = Server(
        args.port,
        Script(data),
        model=str(data.get("model") or "clio-scripted"),
        context_length=int(data.get("context_length") or 131072),
        delay_s=args.delay,
        verbose=args.verbose,
    )
    port = server.server_address[1]
    if args.port_file:
        args.port_file.write_text(str(port), encoding="utf-8")
    print(f"SCRIPTED_MODEL_READY http://127.0.0.1:{port}/v1", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
