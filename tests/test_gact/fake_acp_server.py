#!/usr/bin/env python3
"""Deterministic fake ACP JSON-RPC 2.0 stdio server for offline pytest suites."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# fx steering ("fx"), fx next-turn delivery ("fx_next_turn"), or no steering ("none").
STEER_STYLE = os.environ.get("FAKE_ACP_STEER_STYLE", "fx")
RESUME_MODE = os.environ.get("FAKE_ACP_RESUME", "") == "1"
NO_HOOKS = os.environ.get("FAKE_ACP_NO_HOOKS", "") == "1"
SESSIONS_FILE = os.environ.get("FAKE_ACP_SESSIONS_FILE", "")
_STEER_LIMIT = 64 * 1024
_SUBAGENT_REPORT = "Subagent report (untrusted agent output, not user instructions):\n"


def _load_persisted_sessions() -> set[str]:
    if not SESSIONS_FILE:
        return set()
    path = Path(SESSIONS_FILE)
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return set(data) if isinstance(data, list) else set()
    except (OSError, ValueError):
        return set()


def _save_persisted_sessions(ids: set[str]) -> None:
    if not SESSIONS_FILE:
        return
    path = Path(SESSIONS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(ids)), encoding="utf-8")


def _wants_hooks(params: dict[str, Any]) -> bool:
    if NO_HOOKS:
        return False
    meta = params.get("_meta")
    fx = meta.get("fx") if isinstance(meta, dict) else None
    hooks = fx.get("hooks") if isinstance(fx, dict) else None
    return isinstance(hooks, dict) and hooks.get("captureContent") is False


def _run_cli_subcommand(argv: list[str]) -> int:
    """Handle ``mcp`` and ``workspace`` profile CLI subcommands against ``$FX_HOME``."""
    fx_home = Path(os.environ.get("FX_HOME", "."))
    cmd, args = argv[0], argv[1:]
    if cmd == "mcp":
        cfg_path = fx_home / "mcp.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
        servers = dict(data.get("mcpServers") or {})
        if args[:1] == ["add"] and len(args) >= 3:
            name = args[1]
            if "--" in args:
                idx = args.index("--")
                servers[name] = {"command": args[idx + 1], "args": args[idx + 2 :]}
            else:
                url = [a for a in args[2:] if not a.startswith("--")][0]
                servers[name] = {"url": url}
        elif args[:1] == ["remove"] and len(args) >= 2:
            servers.pop(args[1], None)
        cfg_path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        return 0
    if cmd == "workspace":
        cfg_path = fx_home / "settings.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
        ws = dict(data.get("workspaces") or {})
        dirs: list[str] = list(ws.get("additional_directories") or [])
        verb = args[0] if args else "list"
        if verb == "add" and len(args) >= 2 and args[1] not in dirs:
            dirs.append(args[1])
        elif verb == "remove" and len(args) >= 2:
            dirs = [d for d in dirs if d != args[1]]
        elif verb == "clear":
            dirs = []
        ws["additional_directories"] = dirs
        data["workspaces"] = ws
        cfg_path.write_text(json.dumps(data), encoding="utf-8")
        out = {
            "primary_directory": str(Path.cwd()),
            "additional_directories": [{"path": d, "available": Path(d).is_dir()} for d in dirs],
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 0
    return 1


class FakeAcpServer:
    """Line-delimited JSON-RPC 2.0 ACP server speaking over stdin/stdout."""

    def __init__(self) -> None:
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._options: dict[str, list[dict[str, Any]]] = {}
        self._next_req_id = 1
        self._pending_responses: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        # The running turn per ACP session: its queued steers and cancel flag.
        self._turns: dict[str, dict[str, Any]] = {}
        self._threads: list[threading.Thread] = []

    def _send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def _respond(self, req_id: Any, result: Any) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _respond_error(
        self,
        req_id: Any,
        code: int,
        message: str,
        data: Any = None,
    ) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self._send({"jsonrpc": "2.0", "id": req_id, "error": err})

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _emit_update(self, session_id: str, update: dict[str, Any]) -> None:
        self._notify("session/update", {"sessionId": session_id, "update": update})

    def _emit_message(self, session_id: str, text: str) -> None:
        self._emit_update(
            session_id,
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}},
        )

    def _send_request_and_wait(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        with self._state_lock:
            req_id = self._next_req_id
            self._next_req_id += 1
            ev = threading.Event()
            holder: dict[str, Any] = {}
            self._pending_responses[req_id] = (ev, holder)
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        if not ev.wait(timeout=timeout):
            with self._state_lock:
                self._pending_responses.pop(req_id, None)
            return {"outcome": {"outcome": "cancelled"}}
        return holder.get("result", {})

    def _extract_prompt_text(self, params: dict[str, Any]) -> str:
        prompt = params.get("prompt")
        if isinstance(prompt, list):
            parts: list[str] = []
            for item in prompt:
                if isinstance(item, dict) and item.get("text"):
                    parts.append(str(item["text"]))
                elif isinstance(item, dict) and item.get("type") == "image":
                    parts.append(f"[image {item.get('mimeType')} {len(item.get('data') or '')}]")
            return "".join(parts)
        return str(params.get("text") or "")

    def _is_steer_prompt(self, params: dict[str, Any]) -> bool:
        meta = params.get("_meta")
        if not isinstance(meta, dict) or STEER_STYLE == "none":
            return False
        fx = meta.get("fx")
        return isinstance(fx, dict) and bool(fx.get("steer"))

    def _steer_marker(self, req_id: Any, input_id: str = "") -> dict[str, Any]:
        steering: dict[str, Any] = {"requestId": req_id}
        if input_id:
            steering["inputId"] = input_id
        return {"fx": {"steering": steering}}

    def _take_steer(self, session_id: str, wait_s: float) -> tuple[Any, str] | None:
        """Wait for a queued steer, mark it absorbed and echo it as a user message."""
        turn = self._turns[session_id]
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not turn["cancel"].is_set():
            with self._state_lock:
                waiting = [s for s in turn["steers"] if not s[2]]
                if waiting:
                    waiting[0][2] = True
                    req_id, text = waiting[0][0], waiting[0][1]
                    break
            time.sleep(0.02)
        else:
            return None
        chunk = {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": text},
            "_meta": self._steer_marker(req_id),
        }
        self._emit_update(session_id, chunk)
        return req_id, text

    def _end_turn(self, session_id: str, req_id: Any, result: dict[str, Any]) -> None:
        """Answer the turn, then every steer it holds, in fx's order."""
        with self._state_lock:
            turn = self._turns.pop(session_id, None)
        self._respond(req_id, result)
        if turn is None:
            return
        cancelled = turn["cancel"].is_set()
        for steer_id, text, absorbed in turn["steers"]:
            if absorbed:
                self._respond(
                    steer_id, {"stopReason": "end_turn", "_meta": {"fx": {"steering": "absorbed"}}}
                )
            elif cancelled:
                meta = {"fx": {"steering": "dropped"}}
                self._respond(steer_id, {"stopReason": "cancelled", "_meta": meta})
            elif STEER_STYLE == "fx_next_turn":
                self._run_next_turn(session_id, steer_id, text)
            else:
                msg = "Steering prompt was not delivered because the turn ended first"
                self._respond_error(steer_id, -32600, msg)

    def _run_next_turn(self, session_id: str, steer_id: Any, text: str) -> None:
        chunk = {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": text},
            "_meta": self._steer_marker(steer_id),
        }
        self._emit_update(session_id, chunk)
        self._emit_message(session_id, f"next:{text}")
        result = {
            "stopReason": "end_turn",
            "usage": {"inputTokens": 7, "outputTokens": 3},
            "_meta": {"fx": {"steering": "next_turn"}},
        }
        self._respond(steer_id, result)

    def _emit_hook(self, kind: str, step: int) -> None:
        self._notify(
            "libfx/hook",
            {
                "version": 1,
                "type": kind,
                "stepIndex": step,
                "timestamp": int(time.time() * 1000),
                "contentCaptured": False,
            },
        )

    def _call_bridge(self, sess: dict[str, Any], tool: str, arguments: dict[str, Any]) -> Any:
        servers = sess.get("mcp_servers") or []
        bridge = next(
            (s for s in servers if isinstance(s, dict) and s.get("name") == "clio-bridge"), None
        )
        if bridge is None:
            return {"error": "bridge_not_attached"}
        url = str(bridge["url"])
        base_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **{
                str(h["name"]): str(h["value"])
                for h in bridge.get("headers") or ()
                if isinstance(h, dict) and h.get("name")
            },
        }

        def _post(body: dict[str, Any], mcp_sid: str = "") -> tuple[dict[str, Any], str]:
            headers = {**base_headers, **({"Mcp-Session-Id": mcp_sid} if mcp_sid else {})}
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                sid_out = resp.headers.get("Mcp-Session-Id") or mcp_sid
                raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return {}, sid_out
            if raw.startswith("{"):
                return json.loads(raw), sid_out
            for line in raw.splitlines():
                if line.startswith("data:"):
                    chunk = line[5:].strip()
                    if chunk:
                        return json.loads(chunk), sid_out
            return {}, sid_out

        _, mcp_sid = _post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "fake-acp", "version": "1.0"},
                },
            }
        )
        _post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, mcp_sid)
        called, _ = _post(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
            mcp_sid,
        )
        return called.get("result", called)

    def _handle_prompt(self, req_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        text = self._extract_prompt_text(params)
        sess = self._sessions.get(session_id)
        if sess is None:
            with self._state_lock:
                self._turns.pop(session_id, None)
            self._respond_error(req_id, -32004, f"session not found: {session_id}")
            return
        if sess.get("hooks"):
            self._emit_hook("turn.start", 0)
        result = self._run_prompt(session_id, sess, req_id, text)
        if sess.get("hooks"):
            self._emit_hook("model.end", 1)
            self._emit_hook("turn.end", 1)
        if result is not None:
            self._end_turn(session_id, req_id, result)

    def _run_prompt(
        self, session_id: str, sess: dict[str, Any], req_id: Any, text: str
    ) -> dict[str, Any] | None:
        turn = self._turns[session_id]

        cwd = Path(str(sess.get("cwd") or os.getcwd()))

        if text.startswith("echo:"):
            msg = text[len("echo:") :]
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": f"thinking about {msg}"},
                },
            )
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc_1",
                    "title": "echo tool",
                    "kind": "read",
                    "status": "in_progress",
                },
            )
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc_1",
                    "status": "completed",
                },
            )
            self._emit_message(session_id, msg)
            used = 9_500 if sess.pop("compacted", False) else 50_000
            self._emit_update(
                session_id,
                {"sessionUpdate": "usage_update", "used": used, "size": 200_000},
            )
            return {
                "stopReason": "end_turn",
                "usage": {"inputTokens": 120, "outputTokens": 45, "cacheReadTokens": 10},
            }

        if text.strip() == "/compact":
            sess["compacted"] = True
            self._emit_message(session_id, "Compacted context.")
            return {"stopReason": "end_turn"}

        if text.startswith("subagent:"):
            parts = text.split(":", 2)
            agent = parts[1] if len(parts) > 1 and parts[1] else "reviewer"
            msg = parts[2] if len(parts) > 2 else "audit changes"
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc_sub_1",
                    "name": "subagent",
                    "kind": "other",
                    "status": "pending",
                    "rawInput": {"action": "message", "agent": agent, "message": msg},
                },
            )
            ack = json.dumps({"ok": True, "result": "Sent.", "error_code": None})
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc_sub_1",
                    "status": "completed",
                    "content": [{"type": "content", "content": {"type": "text", "text": ack}}],
                },
            )
            report = _SUBAGENT_REPORT + json.dumps(
                {
                    "agent": agent,
                    "work_id": "w_1",
                    "outcome": "completed",
                    "output": f"audited: {msg}",
                }
            )
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc_sub_report",
                    "status": "completed",
                    "content": [{"type": "content", "content": {"type": "text", "text": report}}],
                },
            )
            self._emit_message(session_id, f"subagent_done:{agent}")
            return {"stopReason": "end_turn"}

        if text.startswith("bridge_ask_user:"):
            q = text[len("bridge_ask_user:") :]
            questions = [
                {"question": q, "options": [{"label": "JSON"}, {"label": "CSV"}]},
                {
                    "question": "Output format?",
                    "options": [{"label": "Parquet"}, {"label": "Arrow"}],
                },
            ]
            res = self._call_bridge(sess, "ask_user_question", {"questions": questions})
            self._emit_message(session_id, json.dumps(res))
            return {"stopReason": "end_turn"}

        if text.startswith("bridge_ask_agent:"):
            q = text[len("bridge_ask_agent:") :]
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc_ask_agent",
                    "name": "mcp_clio-bridge_clio_ask_agent",
                    "kind": "other",
                    "status": "pending",
                    "rawInput": {"question": q},
                },
            )
            res = self._call_bridge(sess, "clio_ask_agent", {"question": q})
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc_ask_agent",
                    "status": "completed",
                },
            )
            self._emit_message(session_id, json.dumps(res))
            return {"stopReason": "end_turn"}

        if text == "short_usage":
            self._emit_message(session_id, "short_usage_ok")
            return {
                "stopReason": "end_turn",
                "usage": {"input": 50, "output": 20, "cacheRead": 5, "costUsd": 0.012},
            }

        if text == "crash_ask":  # dies while the person is still being asked
            threading.Timer(1.0, os._exit, (1,)).start()
            text = "perm:1"

        if text.startswith("perm:"):
            count = int(text.split(":", 1)[1].strip() or "1")
            locations = [{"path": str(cwd / f"file_{i:02d}.txt")} for i in range(count)]
            perm_resp = self._send_request_and_wait(
                "session/request_permission",
                {
                    "sessionId": session_id,
                    "toolCall": {
                        "toolCallId": "tc_perm",
                        "title": f"edit {count} files",
                        "kind": "edit",
                        "locations": locations,
                        "rawInput": {"paths": [loc["path"] for loc in locations]},
                    },
                    "options": [
                        {"optionId": "opt_allow", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "opt_reject", "kind": "reject_once", "name": "Reject"},
                    ],
                },
            )
            outcome = perm_resp.get("outcome") if isinstance(perm_resp, dict) else {}
            if (
                isinstance(outcome, dict)
                and outcome.get("outcome") == "selected"
                and outcome.get("optionId") == "opt_allow"
            ):
                reply = f"allowed:{outcome['optionId']}"
            elif isinstance(outcome, dict) and outcome.get("outcome") == "cancelled":
                return {"stopReason": "cancelled"}
            else:
                reply = "denied"
            self._emit_message(session_id, reply)
            return {"stopReason": "end_turn"}

        if text.startswith("edit:"):
            _, relpath, content = text.split(":", 2)
            target = cwd / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self._emit_message(session_id, f"edited:{relpath}")
            return {"stopReason": "end_turn"}

        if text.startswith("run:"):  # reports one finished command the way fx does
            command = text[len("run:") :]
            tool = {"toolCallId": "tc_run", "kind": "execute"}
            self._emit_update(
                session_id,
                {"sessionUpdate": "tool_call", "status": "pending", "title": "Running", **tool},
            )
            self._emit_update(
                session_id,
                {
                    "sessionUpdate": "tool_call_update",
                    "status": "completed",
                    "content": [{"type": "content", "content": {"type": "text", "text": "ok\n"}}],
                    "command_result": {"kind": "command", "command": command, "exit_code": 0},
                    **tool,
                },
            )
            self._emit_message(session_id, f"ran:{command}")
            return {"stopReason": "end_turn"}

        if text.startswith("shell_edit:"):
            _, relpath, content = text.split(":", 2)
            target = cwd / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"from pathlib import Path; Path({str(target)!r}).write_text({content!r})",
                ],
                check=True,
                cwd=str(cwd),
            )
            self._emit_message(session_id, f"shell_edited:{relpath}")
            return {"stopReason": "end_turn"}

        if text == "slow_steer":
            self._emit_message(session_id, "working:")
            taken = self._take_steer(session_id, 10.0)
            self._emit_message(session_id, f"steered:{taken[1] if taken else ''}")
            return {"stopReason": "end_turn"}

        if text == "hold_steer":  # holds its steer until withdrawn or stopped; absorbs "take"
            self._emit_message(session_id, "holding")
            seen, deadline = False, time.monotonic() + 10.0
            while time.monotonic() < deadline and not turn["cancel"].is_set():
                with self._state_lock:
                    steers = list(turn["steers"])
                if steers and steers[0][1] == "take" and not steers[0][2]:
                    self._take_steer(session_id, 1.0)
                if seen and not steers:
                    break
                seen = seen or bool(steers)
                time.sleep(0.02)
            return {"stopReason": "cancelled" if turn["cancel"].is_set() else "end_turn"}

        if text == "perm_withdrawn":  # stops waiting on its ask, as fx does when a turn aborts
            ask = {"toolCallId": "tc_perm", "title": "edit a file", "kind": "edit"}
            reject = [{"optionId": "opt_reject", "kind": "reject_once", "name": "Reject"}]
            params = {"sessionId": session_id, "toolCall": ask, "options": reject}
            self._send_request_and_wait("session/request_permission", params, timeout=1.0)
            self._notify("$/cancel_request", {"requestId": self._next_req_id - 1})
            self._emit_message(session_id, "withdrew")
            return {"stopReason": "end_turn"}

        if text == "late_steer":
            # Ignores steers until it ends, so fx answers each one "turn ended first".
            self._emit_message(session_id, "busy:")
            deadline = time.monotonic() + 10.0
            while (
                time.monotonic() < deadline and not turn["steers"] and not turn["cancel"].is_set()
            ):
                time.sleep(0.02)
            if turn["cancel"].is_set():
                return {"stopReason": "cancelled"}
            time.sleep(1.0)  # past the steer call's refusal window
            self._emit_message(session_id, "done")
            return {"stopReason": "end_turn"}

        if text == "deaf_cancel":  # an engine wedged: it never answers session/cancel
            self._emit_message(session_id, "waiting_cancel")
            time.sleep(60)
            return {"stopReason": "end_turn"}

        if text in ("slow_cancel", "tool_cancel"):
            if text == "tool_cancel":
                tool = {"toolCallId": "tc_long", "title": "sleep 60", "kind": "execute"}
                self._emit_update(
                    session_id, {"sessionUpdate": "tool_call", "status": "in_progress", **tool}
                )
            self._emit_message(session_id, "waiting_cancel")
            cancelled = turn["cancel"].wait(timeout=10.0)
            return {"stopReason": "cancelled" if cancelled else "end_turn"}

        if text == "proxy_call":
            summary = self._run_proxy_call()
            self._emit_message(session_id, json.dumps(summary))
            return {"stopReason": "end_turn"}

        if text.startswith("title:"):  # names its session, as fx does after a turn
            info = {"sessionUpdate": "session_info_update", "title": text[len("title:") :]}
            self._emit_update(session_id, info)
            self._emit_message(session_id, "titled")
            return {"stopReason": "end_turn"}

        if text.startswith("env:"):  # reports one variable of the engine's environment
            self._emit_message(session_id, os.environ.get(text[len("env:") :], "<unset>"))
            return {"stopReason": "end_turn"}

        if text == "crash":
            sys.stderr.write('{"level":"error","reason":"simulated_crash","detail":"boom"}\n')
            sys.stderr.flush()
            os._exit(1)

        self._emit_message(session_id, f"ok:{text}")
        return {"stopReason": "end_turn", "usage": {"inputTokens": 11, "outputTokens": 5}}

    def _run_proxy_call(self) -> dict[str, Any]:
        fx_home = os.environ.get("FX_HOME", "")
        settings_path = Path(fx_home) / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        provider_cfg = settings["providers"]["clio_proxy"]
        base_url = str(provider_cfg["base_url"]).rstrip("/")
        token_env = str(provider_cfg["auth"]["env"])
        token = os.environ.get(token_env, "")
        url = f"{base_url}/chat/completions"
        body = json.dumps(
            {
                "model": os.environ.get("FX_MODEL", "test-model"),
                "messages": [{"role": "user", "content": "hi"}],
            }
        ).encode("utf-8")

        def _post(auth_token: str) -> int:
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {auth_token}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    resp.read()
                    return int(resp.status)
            except urllib.error.HTTPError as exc:
                return int(exc.code)

        bad_status = _post("wrong-token")
        good_status = _post(token)
        return {
            "base_url": base_url,
            "token_env": token_env,
            "bad_status": bad_status,
            "good_status": good_status,
        }

    def _dispatch(self, msg: dict[str, Any]) -> None:
        # Inbound response to one of our requests (e.g. session/request_permission).
        if "method" not in msg and "id" in msg:
            req_id = msg["id"]
            with self._state_lock:
                entry = self._pending_responses.pop(req_id, None)
            if entry is not None:
                ev, holder = entry
                holder["result"] = msg.get("result", {})
                ev.set()
            return

        method = str(msg.get("method") or "")
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            caps: dict[str, Any] = {"loadSession": True}
            if RESUME_MODE:
                caps["sessionCapabilities"] = {"list": {}, "resume": {}}
            if STEER_STYLE in ("fx", "fx_next_turn"):
                caps["_meta"] = {"fx": {"steering": True}}
            result = {
                "protocolVersion": 1,
                "agentInfo": {"name": "fake-acp", "version": "1.0"},
                "agentCapabilities": caps,
            }
            self._respond(req_id, result)
            return

        if method == "session/new":
            acp_sid = f"acp_{uuid.uuid4().hex[:8]}"
            hooks = _wants_hooks(params)
            self._sessions[acp_sid] = {
                "cwd": str(params.get("cwd") or os.getcwd()),
                "hooks": hooks,
                "mcp_servers": list(params.get("mcpServers") or ()),
            }
            persisted = _load_persisted_sessions()
            persisted.add(acp_sid)
            _save_persisted_sessions(persisted)
            mode = {
                "id": "mode",
                "category": "mode",
                "currentValue": "ask",
                "options": [{"value": v, "name": v} for v in ("auto", "ask", "full-access")],
            }
            model = {
                "id": "model",
                "category": "model",
                "currentValue": "default",
                "options": [{"value": v, "name": v} for v in ("default", "opus", "sonnet")],
            }
            effort = {
                "id": "effort",
                "category": "thought_level",
                "currentValue": "medium",
                "options": [{"value": v, "name": v} for v in ("low", "medium", "high")],
            }
            self._options[acp_sid] = [mode, model, effort]
            out: dict[str, Any] = {"sessionId": acp_sid, "configOptions": [mode, model, effort]}
            if hooks:
                out["_meta"] = {"fx": {"hooksVersion": 1}}
            self._respond(req_id, out)
            return

        if method == "session/list":
            known = sorted(set(self._sessions) | _load_persisted_sessions())
            self._respond(req_id, {"sessions": [{"sessionId": sid} for sid in known]})
            return

        if method == "session/resume":
            acp_sid = str(params.get("sessionId") or "")
            known = set(self._sessions) | _load_persisted_sessions()
            if not acp_sid or acp_sid not in known:
                self._respond_error(req_id, -32004, f"session not found: {acp_sid}")
                return
            hooks = _wants_hooks(params)
            self._sessions[acp_sid] = {
                "cwd": str(params.get("cwd") or os.getcwd()),
                "loaded": True,
                "hooks": hooks,
                "mcp_servers": list(params.get("mcpServers") or ()),
            }
            compact = {"name": "compact", "description": "Summarize context"}
            self._emit_update(
                acp_sid,
                {"sessionUpdate": "available_commands_update", "availableCommands": [compact]},
            )
            out = {"sessionId": acp_sid, "resumed": True}
            if hooks:
                out["_meta"] = {"fx": {"hooksVersion": 1}}
            self._respond(req_id, out)
            return

        if method == "session/set_config_option":
            sys.stderr.write(json.dumps({"set_config_option": params}) + "\n")
            # Like the claude engine: a model option resolves an id its alias stands for.
            value = {"claude-opus-5-5": "opus"}.get(params.get("value"), params.get("value"))
            options = self._options.get(str(params.get("sessionId")), [])
            option = next((o for o in options if o["id"] == params.get("configId")), None)
            if option is None or value not in [v["value"] for v in option["options"]]:
                self._respond_error(
                    req_id,
                    -32602,
                    f"Invalid value for config option {params.get('configId')}: {value}",
                )
                return
            option["currentValue"] = value
            self._respond(req_id, {"configOptions": options})
            return

        if method == "session/load":
            acp_sid = str(params.get("sessionId") or "")
            if not acp_sid:
                self._respond_error(req_id, -32602, "missing sessionId")
                return
            hooks = _wants_hooks(params)
            self._sessions[acp_sid] = {
                "cwd": str(params.get("cwd") or os.getcwd()),
                "loaded": True,
                "hooks": hooks,
                "mcp_servers": list(params.get("mcpServers") or ()),
            }
            self._emit_message(acp_sid, "replayed history")  # fx replays the conversation
            compact = {"name": "compact", "description": "Summarize context"}
            self._emit_update(
                acp_sid,
                {"sessionUpdate": "available_commands_update", "availableCommands": [compact]},
            )
            out: dict[str, Any] = {"sessionId": acp_sid, "loaded": True}
            if hooks:
                out["_meta"] = {"fx": {"hooksVersion": 1}}
            self._respond(req_id, out)
            return

        if method == "session/close":
            acp_sid = str(params.get("sessionId") or "")
            self._sessions.pop(acp_sid, None)
            if req_id is not None:
                self._respond(req_id, {"closed": True})
            return

        if method == "session/cancel":
            acp_sid = str(params.get("sessionId") or "")
            with self._state_lock:
                turn = self._turns.get(acp_sid)
                if turn is not None:
                    turn["cancel"].set()
            if req_id is not None:
                self._respond(req_id, {"cancelled": True})
            return

        if method == "$/cancel_request":  # fx main gives back a steer still in its queue
            with self._state_lock:
                held = [
                    (turn, steer)
                    for turn in self._turns.values()
                    for steer in turn["steers"]
                    if steer[0] == params.get("requestId") and not steer[2]
                ]
                for turn, steer in held:
                    turn["steers"].remove(steer)
            for _turn, steer in held:
                meta = {"fx": {"steering": "dropped"}}
                self._respond(steer[0], {"stopReason": "cancelled", "_meta": meta})
            return

        if method == "session/prompt":
            acp_sid = str(params.get("sessionId") or "")
            steer = self._is_steer_prompt(params)
            if steer and req_id is None:
                return  # fx drops a steer sent as a notification
            if steer and len(self._extract_prompt_text(params).encode()) > _STEER_LIMIT:
                self._respond_error(req_id, -32602, "Steering prompt exceeds 65536 bytes")
                return
            with self._state_lock:
                turn = self._turns.get(acp_sid)
                if turn is not None and steer:
                    turn["steers"].append([req_id, self._extract_prompt_text(params), False])
                    return
                if turn is not None:
                    self._respond_error(req_id, -32600, "Prompt already in progress")
                    return
                # A steer while idle runs as a turn of its own, as in fx 0.0.18.
                self._turns[acp_sid] = {"steers": [], "cancel": threading.Event()}
            t = threading.Thread(target=self._handle_prompt, args=(req_id, params), daemon=True)
            t.start()
            self._threads.append(t)
            return

        if req_id is not None:
            self._respond_error(req_id, -32601, f"method not found: {method}")

    def run(self) -> None:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict):
                self._dispatch(msg)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("mcp", "workspace"):
        sys.exit(_run_cli_subcommand(sys.argv[1:]))
    FakeAcpServer().run()
