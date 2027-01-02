#!/usr/bin/env python3
"""A scripted model server (OpenAI-compatible and Anthropic Messages) for journeys.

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
* ``tool_count``: how many tool results the conversation messages carry so far;
* ``after_tool``: the latest message is the result of this tool (``"*"``: any tool);
* ``system``: case-insensitive substring of the system prompt;
* ``history``: case-insensitive substring of everything the request carries before the
  latest person message (system prompt and earlier turns), which proves earlier context
  reached the model.

A reply's ``calls`` name a tool by its exact name or by the unique offered tool whose name
ends with it (``read_file`` matches ``fs_read_file``). A rule whose calls name a tool the
request does not offer does not match, so calls without tools (titles, summaries) fall
through to later rules or the default. Placeholders expand in both ``text`` and recursively
inside each call's ``arguments``:

* ``{{tool_result}}`` and ``{{user}}``: latest tool result text and latest person message;
* ``{{call_ref}}`` / ``{{call_ref:<index>}}`` / ``{{call_ref:<tool>:<index>}}`` (and
  aliases ``{{tool_call_id...}}``): the ``call:<session>/<call_id>`` reference tagged on an
  earlier tool result (falling back to ``[call_id=...]`` or the message's ``tool_call_id``);
* ``{{tool_json:<index>.<dot.path>}}`` / ``{{tool_json:<tool>:<index>.<dot.path>}}`` /
  ``{{tool_json:<dot.path>}}``: a field parsed from an earlier tool result's JSON payload;
* ``{{tool_regex:<index>:<pattern>}}`` / ``{{tool_regex:<tool>:<index>:<pattern>}}``: first
  regex match (group 1 if present, else group 0) from an earlier tool result.

``delay_s`` holds the reply, which keeps a turn in flight for interrupt and restart journeys.

``typing_s`` has a streamed reply write the arguments of its calls, or its text when it makes
none, over that many seconds, in small pieces cut anywhere, as a model writes; without it they
come at once. ``thinking`` is text the model thinks aloud before its reply. A
call's ``arguments`` given as text are sent as that text, whatever it is, for a call whose
JSON is broken.

``POST /v1/messages`` answers the Anthropic Messages API by the same rules: each reply opens
with a signed ``thinking`` block, and a call may name only a tool the request offers, in
``tools`` without ``defer_loading`` or by a ``tool_addition`` block. A reply's
``input_transformations`` is sent back as the API reports dropped thinking blocks.

Control routes: ``GET /__scripted/journal`` lists every request (path, matched rule, the
model asked for, messages and the offered tool names); ``POST /__scripted/script``
replaces the script; ``POST /__scripted/reset`` clears the journal.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

DEFAULT_SCRIPT: dict[str, Any] = {"rules": [], "default": {"text": "Nothing is scripted for that."}}
_TOOL_RESULT_LIMIT = 4000
_CALL_REF_RE = re.compile(r"\[(call:[^\[\]\s]+)\]")
_CALL_ID_TAG_RE = re.compile(r"\[call_id=([^\[\]\s]+)\]")
_PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
_MISSING = object()


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return "" if content is None else str(content)


def _extract_call_ref(text: str, fallback: str) -> str:
    """Extract CLIO's ``call:<session>/<call_id>`` reference from a tool result."""
    match = _CALL_REF_RE.search(text)
    if match:
        return match.group(1)
    tag = _CALL_ID_TAG_RE.search(text)
    if tag:
        return tag.group(1)
    return fallback


def _extract_json(text: str) -> Any:
    """Decode the first JSON object or array embedded in a tool result."""
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(text):
        starts = [p for p in (text.find("{", idx), text.find("[", idx)) if p != -1]
        if not starts:
            return None
        start = min(starts)
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            idx = start + 1
        else:
            return value
    return None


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


def _as_chat(body: dict[str, Any]) -> dict[str, Any]:
    """An Anthropic Messages request as the chat-completions body a rule is matched on."""
    system = _text_of(body.get("system"))
    rows: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    offered = {
        str(tool.get("name")): True
        for tool in body.get("tools") or []
        if not tool.get("defer_loading")
    }
    for message in body.get("messages") or []:
        role, content = message.get("role"), message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        text = _text_of([b for b in blocks if b.get("type") == "text"])
        for block in blocks:
            tool = block.get("tool") or {}
            name = str((tool.get("definition") or tool).get("name") or "")
            if block.get("type") == "tool_addition":
                offered[name] = True
            elif block.get("type") == "tool_removal":
                offered.pop(name, None)
            elif block.get("type") == "tool_result":
                result = _text_of(block.get("content"))
                rows.append(
                    {"role": "tool", "tool_call_id": block.get("tool_use_id"), "content": result}
                )
        calls = [
            {"id": b["id"], "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
            for b in blocks
            if b.get("type") == "tool_use"
        ]
        if role == "assistant":
            rows.append({"role": "assistant", "content": text, "tool_calls": calls})
        elif text:
            harness = role == "system" or text.startswith("[developer]")
            rows.append({"role": "developer" if harness else "user", "content": text})
    # A harness note after a tool result does not hide the result a rule is matched on.
    if rows and rows[-1]["role"] == "developer":
        last = next((i for i in range(len(rows) - 1, -1, -1) if rows[i]["role"] != "developer"), 0)
        rows.append(rows.pop(last))
    tools = [{"type": "function", "function": {"name": name}} for name in offered]
    return {**body, "messages": rows, "tools": tools}


def _defined_tools(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Every tool an Anthropic Messages request defines, in ``tools`` and in its messages."""
    blocks = [
        block
        for message in body.get("messages") or []
        if isinstance(message.get("content"), list)
        for block in message["content"]
    ]
    added = [(block.get("tool") or {}).get("definition") for block in blocks]
    return [*(body.get("tools") or []), *filter(None, added)]


class Conversation:
    """What a rule can match on in one request."""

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
        call_names: dict[str, str] = {}
        self.tool_outcomes: list[dict[str, Any]] = []
        for message in messages:
            if message.get("role") == "assistant":
                for call in message.get("tool_calls") or []:
                    if not isinstance(call, dict):
                        continue
                    cid = str(call.get("id") or "")
                    fname = str((call.get("function") or {}).get("name") or "")
                    if cid and fname:
                        call_names[cid] = fname
            elif message.get("role") == "tool":
                cid = str(message.get("tool_call_id") or "")
                raw_text = _text_of(message.get("content"))
                self.tool_outcomes.append(
                    {
                        "name": call_names.get(cid) or "?",
                        "tool_call_id": cid,
                        "call_ref": _extract_call_ref(raw_text, cid),
                        "text": raw_text,
                        "json": _extract_json(raw_text),
                    }
                )
        self.after_tool = ""
        self.tool_result = ""
        if self.last.get("role") == "tool" and self.tool_outcomes:
            latest = self.tool_outcomes[-1]
            self.tool_result = str(latest["text"])[:_TOOL_RESULT_LIMIT]
            self.after_tool = str(latest["name"]) or "?"

    def matches(self, when: dict[str, Any]) -> bool:
        if "user" in when and str(when["user"]).lower() not in self.user.lower():
            return False
        if "system" in when and str(when["system"]).lower() not in self.system.lower():
            return False
        if "history" in when and str(when["history"]).lower() not in self.history.lower():
            return False
        if "step" in when and int(when["step"]) != self.step:
            return False
        if "tool_count" in when and int(when["tool_count"]) != len(self.tool_outcomes):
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
        self.expected_authorization: str | None = None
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
            if self.expected_authorization is not None:
                entry["authorized"] = entry.pop("authorization") == self.expected_authorization
            self.journal.append(entry)


def _parse_int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _select_outcome(convo: Conversation, selector: str) -> dict[str, Any] | None:
    """Pick an earlier tool result by index, ``<tool>`` or ``<tool>:<index>``."""
    outcomes = convo.tool_outcomes
    if not outcomes:
        return None
    selector = selector.strip()
    if not selector:
        return outcomes[-1]
    idx = _parse_int(selector)
    if idx is not None:
        return outcomes[idx] if -len(outcomes) <= idx < len(outcomes) else None
    if ":" in selector:
        tool_name, idx_text = selector.rsplit(":", 1)
        idx = _parse_int(idx_text.strip())
        if idx is None:
            return None
        matched = [
            row for row in outcomes if resolve_tool(tool_name.strip(), [row["name"]]) is not None
        ]
        return matched[idx] if -len(matched) <= idx < len(matched) else None
    matched = [row for row in outcomes if resolve_tool(selector, [row["name"]]) is not None]
    return matched[-1] if matched else None


def _json_path(data: Any, path: str) -> Any:
    current = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            idx = _parse_int(segment)
            if idx is None or not (-len(current) <= idx < len(current)):
                return _MISSING
            current = current[idx]
        else:
            return _MISSING
    return current


def _resolve_placeholder(expr: str, convo: Conversation) -> Any:
    key = expr.strip()
    if key == "tool_result":
        return convo.tool_result
    if key == "user":
        return convo.user
    if key in {"call_ref", "tool_call_id"}:
        row = _select_outcome(convo, "")
        return row["call_ref"] if row is not None else _MISSING
    if key.startswith(("call_ref:", "tool_call_id:")):
        _, selector = key.split(":", 1)
        row = _select_outcome(convo, selector)
        return row["call_ref"] if row is not None else _MISSING
    if key == "wire_tool_call_id":
        row = _select_outcome(convo, "")
        return row["tool_call_id"] if row is not None else _MISSING
    if key.startswith("wire_tool_call_id:"):
        _, selector = key.split(":", 1)
        row = _select_outcome(convo, selector)
        return row["tool_call_id"] if row is not None else _MISSING
    if key.startswith("tool_json:"):
        spec = key.split(":", 1)[1].strip()
        selector = ""
        path = spec
        if spec.startswith("."):
            path = spec[1:]
        elif "." in spec:
            head, tail = spec.split(".", 1)
            if _parse_int(head) is not None or (
                ":" in head and _parse_int(head.rsplit(":", 1)[1].strip()) is not None
            ):
                selector, path = head, tail
        row = _select_outcome(convo, selector)
        if row is None or row["json"] is None or not path:
            return _MISSING
        return _json_path(row["json"], path)
    if key.startswith("tool_regex:"):
        rest = key.split(":", 1)[1]
        parts = rest.split(":", 2)
        if len(parts) == 2:
            selector, pattern = parts
        elif len(parts) == 3 and _parse_int(parts[1].strip()) is not None:
            selector, pattern = f"{parts[0]}:{parts[1]}", parts[2]
        else:
            return _MISSING
        row = _select_outcome(convo, selector)
        if row is None:
            return _MISSING
        match = re.search(pattern, str(row["text"]))
        if not match:
            return _MISSING
        return match.group(1) if match.lastindex else match.group(0)
    return _MISSING


def _expand(text: str, convo: Conversation) -> str:
    def _replace(match: re.Match[str]) -> str:
        resolved = _resolve_placeholder(match.group(1), convo)
        return match.group(0) if resolved is _MISSING else str(resolved)

    return _PLACEHOLDER_RE.sub(_replace, text)


def _expand_value(value: Any, convo: Conversation) -> Any:
    """Recursively expand placeholders in scripted tool-call arguments."""
    if isinstance(value, dict):
        return {k: _expand_value(v, convo) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_value(item, convo) for item in value]
    if isinstance(value, str):
        full = _PLACEHOLDER_RE.fullmatch(value)
        if full:
            resolved = _resolve_placeholder(full.group(1), convo)
            return value if resolved is _MISSING else resolved
        return _expand(value, convo)
    return value


def _raw_arguments(call: dict[str, Any]) -> str:
    """A call's arguments as they are sent: text as it is, anything else as JSON."""
    arguments = call["arguments"]
    return arguments if isinstance(arguments, str) else json.dumps(arguments)


def _typed(text: str, reply: dict[str, Any], calls: int) -> Iterator[str]:
    """``text`` in the pieces it is streamed in: at once, or over the reply's ``typing_s``."""
    seconds = float(reply.get("typing_s") or 0) / max(calls, 1)
    if not seconds:
        yield text
        return
    beat = 0.02
    size = max(1, math.ceil(len(text) * beat / seconds))
    for start in range(0, len(text), size):
        yield text[start : start + size]
        time.sleep(beat)


#: Content blocks that carry a file, and what one counts for: a model sees a picture, not
#: the base64 text it travels as.
_MEDIA_TYPES = frozenset({"image_url", "image", "input_audio", "file", "document"})
_MEDIA_TOKENS = 1_500


def _tokens(value: Any) -> int:
    """About what a provider counts: four characters a token, a flat share for each file."""
    media = 0

    def without_media(item: Any) -> Any:
        nonlocal media
        if isinstance(item, dict):
            kind = item.get("type")
            # A tool's schema also has "type", and there it can be a list of types.
            if isinstance(kind, str) and kind in _MEDIA_TYPES:
                media += 1
                return {}
            return {key: without_media(held) for key, held in item.items()}
        return [without_media(held) for held in item] if isinstance(item, list) else item

    text = json.dumps(without_media(value), ensure_ascii=False)
    return max(1, len(text) // 4 + media * _MEDIA_TOKENS)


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
        elif path == "/v1/messages":
            self._messages(body)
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

    def _answer(self, body: dict[str, Any]) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
        """The rule's reply to a chat-completions ``body``, its text and its calls; journaled."""
        convo = Conversation(body)
        label, reply, calls = self.srv.script.choose(convo)
        text = _expand(str(reply.get("text") or ""), convo)
        if calls and not convo.offered:
            calls = []
        calls = [
            {"name": c["name"], "arguments": _expand_value(c["arguments"], convo)} for c in calls
        ]
        self.srv.script.record(
            {
                "at": time.time(),
                "rule": label,
                "model": str(body.get("model") or ""),
                "authorization": self.headers.get("Authorization") or "",
                "user_agent": self.headers.get("User-Agent") or "",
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
        return reply, text, calls

    def _complete(self, body: dict[str, Any]) -> None:
        reply, text, calls = self._answer(body)
        tool_calls: list[dict[str, Any]] = [
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {"name": c["name"], "arguments": _raw_arguments(c)},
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
        if thinking := reply.get("thinking"):
            chunk({"reasoning_content": thinking})
        if reply.get("typing_s") and not tool_calls:
            for piece in _typed(text, reply, 1):
                chunk({"content": piece})
        else:
            for start in range(0, len(text), 24):
                chunk({"content": text[start : start + 24]})
        for index, call in enumerate(tool_calls):
            function = call["function"]
            if not reply.get("typing_s"):
                chunk({"tool_calls": [{"index": index, **call}]})
                continue
            named = {**call, "function": {**function, "arguments": ""}}
            chunk({"tool_calls": [{"index": index, **named}]})
            for piece in _typed(function["arguments"], reply, len(tool_calls)):
                chunk({"tool_calls": [{"index": index, "function": {"arguments": piece}}]})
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

    def _messages(self, body: dict[str, Any]) -> None:
        """One reply of the Anthropic Messages API, whole or as its event stream."""
        reply, text, calls = self._answer(_as_chat(body))
        content: list[dict[str, Any]] = [
            {"type": "thinking", "thinking": "", "signature": f"sig-{uuid.uuid4().hex}"}
        ]
        if text:
            content.append({"type": "text", "text": text})
        content += [
            {
                "type": "tool_use",
                "id": f"toolu_{uuid.uuid4().hex[:12]}",
                "name": call["name"],
                "input": call["arguments"],
            }
            for call in calls
        ]
        usage = {"input_tokens": _tokens(body), "output_tokens": _tokens(content)}
        message = {
            "id": f"msg_{uuid.uuid4().hex[:16]}",
            "type": "message",
            "role": "assistant",
            "model": str(body.get("model") or ""),
            "content": content,
            "stop_reason": "tool_use" if calls else "end_turn",
            "usage": usage,
            "input_transformations": list(reply.get("input_transformations") or []),
        }
        if not body.get("stream"):
            self._json(200, message)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def event(kind: str, **fields: Any) -> None:
            payload = json.dumps({"type": kind, **fields})
            self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())
            self.wfile.flush()

        # The API sends a tool's arguments as they are written only when the tool asks for it.
        eagerly = {
            tool["name"] for tool in _defined_tools(body) if tool.get("eager_input_streaming")
        }
        event("message_start", message={**message, "content": [], "stop_reason": None})
        for index, block in enumerate(content):
            deltas: Iterable[dict[str, Any]]
            if block["type"] == "thinking":
                start = {**block, "signature": ""}
                deltas = [{"type": "signature_delta", "signature": block["signature"]}]
            elif block["type"] == "text":
                start = {"type": "text", "text": ""}
                deltas = [{"type": "text_delta", "text": text}]
            else:
                start = {**block, "input": {}}
                raw = _raw_arguments({"arguments": block["input"]})
                pieces = _typed(raw, reply, len(calls))
                if block["name"] not in eagerly:
                    pieces = ("".join(all_of_it) for all_of_it in [pieces])  # after the start
                deltas = ({"type": "input_json_delta", "partial_json": p} for p in pieces)
            event("content_block_start", index=index, content_block=start)
            for delta in deltas:
                event("content_block_delta", index=index, delta=delta)
            event("content_block_stop", index=index)
        event("message_delta", delta={"stop_reason": message["stop_reason"]}, usage=usage)
        event("message_stop")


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
