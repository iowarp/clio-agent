"""Translate fx's model recovery, compaction and child reports to ACP notices."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

_SUBAGENT_REPORT = "Subagent report (untrusted agent output, not user instructions):\n"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _subagent(update: Mapping[str, Any], opened: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if update.get("name") == "subagent" and opened is None:
        raw = _mapping(update.get("rawInput"))
        agent, msg = str(raw.get("agent") or "").strip(), str(raw.get("message") or "").strip()
        if raw.get("action") != "message" or not agent or agent == "parent":
            return {}
        return {"agent": agent, "status": "running", **({"current_call": msg} if msg else {})}
    raw_c = update.get("content")
    items = raw_c if isinstance(raw_c, list) else [raw_c]
    text = "".join(
        str((_mapping(b.get("content")) if b.get("type") == "content" else b).get("text") or "")
        for b in items
        if isinstance(b, Mapping)
    ).strip()
    if opened is None and not text.startswith(_SUBAGENT_REPORT):
        return None
    data: Mapping[str, Any] = {}
    with suppress(ValueError):
        data = _mapping(json.loads(text.removeprefix(_SUBAGENT_REPORT)))
    if "outcome" in data:
        if not (name := str(data.get("agent") or data.get("child_id") or "").strip()):
            return {}
        out = str(data.get("outcome") or "").strip().lower()
        row = {"agent": name, "status": "failed" if out == "lost" else out}
        fields = (("work_id", "work_id"), ("output", "outcome"), ("cause", "cause"))
        return row | {dst: v for src, dst in fields if (v := str(data.get(src) or "").strip())}
    op = _mapping(opened)
    agent, action = str(op.get("agent") or "").strip(), op.get("action")
    if agent and agent != "parent":
        if data.get("ok") is False or update.get("status") == "failed":
            cause = str(data.get("error_code") or data.get("result") or "failed")
            return {"agent": agent, "status": "failed", "cause": cause}
        if data.get("ok") is True and action in ("stop", "approve"):
            return {"agent": agent, "status": "stopped" if action == "stop" else "running"}
    return {}


def _notice(kind: str, title: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "sessionUpdate": "notice",
        "severity": "warning" if fields.get("status") == "failed" else "info",
        "title": title,
        "_meta": {"progress": {"kind": kind, **fields}},
    }


class Progress:
    """Keep engine counters and subagent identities local to one ACP session."""

    def __init__(self) -> None:
        self.calls: dict[str, Mapping[str, Any]] = {}
        self.context: tuple[int, int] | None = None
        self.compact: str | None = None

    def start(self, identity: int | str, prompt: list[dict[str, Any]]) -> None:
        self.calls.clear()
        text = "".join(part.get("text", "") for part in prompt if part.get("type") == "text")
        self.compact = str(identity) if text.strip() == "/compact" else None

    def finish(self, frame: Mapping[str, Any]) -> dict[str, Any] | None:
        if not self.compact or self.compact != str(frame.get("id")):
            return None
        identity, self.compact = self.compact, None
        stop = _mapping(frame.get("result")).get("stopReason")
        if stop == "cancelled":
            return None
        status = "completed" if stop == "end_turn" else "failed"
        return _notice(
            "compaction",
            f"Context compaction {status}.",
            {"compaction_id": identity, "status": status, "origin": "manual"},
        )

    def update(self, update: Mapping[str, Any]) -> dict[str, Any] | None:
        kind = update.get("sessionUpdate")
        if kind == "session_info_update":
            fx = _mapping(_mapping(update.get("_meta")).get("fx"))
            if "modelResponseRecovery" in fx:
                state = _mapping(fx["modelResponseRecovery"])
                info: dict[str, Any] = {
                    k: str(state.get(k) or "") for k in ("state", "message", "cause", "need")
                }
                if not state:
                    info["state"] = "cleared"
                if type(state.get("attempt")) is int:
                    info["attempt"] = state["attempt"]
                title = info["message"] or f"Model recovery: {info['state']}"
                return _notice("retry", title, info)
        elif kind == "usage_update":
            used, size = update.get("used"), update.get("size")
            if type(used) is not int or type(size) is not int or min(used, size) < 0:
                return None
            prev, self.context = self.context, (used, size)
            if prev and prev[1] == size and 0 < used < prev[0]:
                identity, self.compact = self.compact, None
                return _notice(
                    "compaction",
                    f"Context reduced from {prev[0]:,} to {used:,} tokens.",
                    {
                        "compaction_id": identity or f"auto_{prev[0]}_{used}",
                        "status": "completed",
                        "origin": "manual" if identity else "auto",
                        "before_tokens": prev[0],
                        "after_tokens": used,
                    },
                )
        elif kind in ("tool_call", "tool_call_update"):
            cid = str(update.get("toolCallId") or "")
            row = _subagent(update, self.calls.get(cid))
            if row is None:
                return None
            if cid and update.get("name") == "subagent":
                self.calls[cid] = _mapping(update.get("rawInput"))
            if row:
                return _notice("subagent", f"{row['agent']}: {row['status']}", row)
            return {}
        return None
