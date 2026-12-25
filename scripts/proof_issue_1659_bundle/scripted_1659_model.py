#!/usr/bin/env python3
"""Minimal stdlib-only OpenAI-compatible scripted model server for Issue #1659 bundle recheck."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

JOURNAL: list[dict] = []
JOURNAL_LOCK = threading.Lock()


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _pick_response(messages: list[dict]) -> tuple[str | None, list[dict] | None]:
    last_user = ""
    last_user_idx = -1
    system_texts: list[str] = []
    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        txt = _text_of(msg.get("content"))
        if role == "user":
            last_user = txt
            last_user_idx = idx
        elif role == "system":
            system_texts.append(txt)

    has_tool_after_last_user = any(
        isinstance(m, dict) and m.get("role") == "tool"
        for m in messages[last_user_idx + 1 :]
    ) if last_user_idx >= 0 else False

    joined_sys = "\n".join(system_texts)
    if "alpha-turn-one" in last_user:
        return "Parent turn one reply: alpha baseline established.", None
    if "beta-turn-two" in last_user:
        return "Parent turn two reply: beta later work excluded from turn-one branch.", None
    if "branch-next-independent" in last_user:
        return "Branched continuation reply: independent fork answer confirmed.", None
    if "branch-post-reload-check" in last_user:
        return "Post-reload independent fork reply confirmed.", None
    if "delegate-specialist" in last_user:
        if has_tool_after_last_user:
            return "Delegated specialist launched from parent.", None
        return None, [
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": "spawn_agent_task",
                    "arguments": json.dumps(
                        {
                            "task": "Inspect synthetic delegation checkpoint and reply concisely.",
                            "agent": "self",
                            "name": "Delegated specialist",
                        }
                    ),
                },
            }
        ]
    if "Inspect synthetic delegation checkpoint" in last_user or "Inspect synthetic delegation checkpoint" in joined_sys:
        return "Delegated specialist completed its isolated check.", None
    if "delegated-followup-check" in last_user:
        return "Delegated child follow-up reply confirmed.", None
    return "Delegated specialist completed its isolated check.", None


class Scripted1659Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    journal_path: Path | None = None

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stdout.write(f"[scripted-1659] {fmt % args}\n")
        sys.stdout.flush()

    def _send_json(self, status: int, body: dict | list) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        p = self.path.rstrip("/")
        if p in ("/v1/models", "/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": "clio-scripted",
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "clio-proof",
                        }
                    ],
                },
            )
            return
        if p == "/health":
            self._send_json(200, {"ok": True})
            return
        if p == "/journal":
            with JOURNAL_LOCK:
                self._send_json(200, list(JOURNAL))
            return
        self._send_json(404, {"error": {"message": f"Not found: {self.path}"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if self.path.rstrip("/") not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": {"message": f"Unsupported route: {self.path}"}})
            return

        messages = payload.get("messages") or []
        reply_text, tool_calls = _pick_response(messages)
        model = str(payload.get("model") or "clio-scripted")
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())

        entry = {
            "ts": time.time(),
            "stream": bool(payload.get("stream")),
            "message_count": len(messages),
            "roles": [m.get("role") for m in messages if isinstance(m, dict)],
            "last_user": next(
                (_text_of(m.get("content"))[:160] for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user"),
                "",
            ),
            "reply_text": reply_text,
            "tool_calls": [tc["function"]["name"] for tc in tool_calls] if tool_calls else [],
        }
        with JOURNAL_LOCK:
            JOURNAL.append(entry)
            if self.journal_path is not None:
                self.journal_path.write_text(json.dumps(JOURNAL, indent=2), encoding="utf-8")

        if payload.get("stream"):
            chunks: list[dict] = []
            if tool_calls:
                stream_tcs = [
                    {
                        "index": idx,
                        "id": tc["id"],
                        "type": "function",
                        "function": tc["function"],
                    }
                    for idx, tc in enumerate(tool_calls)
                ]
                chunks.append(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": None, "tool_calls": stream_tcs},
                                "finish_reason": None,
                            }
                        ],
                    }
                )
                chunks.append(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                    }
                )
            else:
                chunks.append(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": reply_text or ""},
                                "finish_reason": None,
                            }
                        ],
                    }
                )
                chunks.append(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                )
            body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            raw_body = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(raw_body)))
            self.end_headers()
            self.wfile.write(raw_body)
            return

        msg_obj: dict = {"role": "assistant", "content": reply_text}
        finish_reason = "stop"
        if tool_calls:
            msg_obj["content"] = None
            msg_obj["tool_calls"] = tool_calls
            finish_reason = "tool_calls"
        self._send_json(
            200,
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "message": msg_obj, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 16, "completion_tokens": 8, "total_tokens": 24},
            },
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--journal-file", required=True)
    args = parser.parse_args()

    Scripted1659Handler.journal_path = Path(args.journal_file)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Scripted1659Handler)
    port = server.server_address[1]
    ready_path = Path(args.ready_file)
    ready_path.parent.mkdir(parents=True, exist_ok=True)
    ready_path.write_text(json.dumps({"host": "127.0.0.1", "port": port}), encoding="utf-8")
    sys.stdout.write(f"[scripted-1659] listening on http://127.0.0.1:{port}\n")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
