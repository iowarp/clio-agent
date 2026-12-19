"""Normalized flow result projection: ``answer``, typed ``payload``, ``also_produced``.

Every completed flow run exposes one uniform ``result`` envelope regardless of
whether the flow returned plain prose, a typed mapping, or workspace files/logs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_VERIFIED_FILE_STATUSES = frozenset({"verified", "written", "saved"})


def normalize_result(content: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project a completed flow checkpoint's result into ``{answer, payload, also_produced}``."""

    if str(content.get("status") or "running") != "completed":
        return None
    raw = content.get("result")
    answer, payload = _split_answer_and_payload(raw)
    also_produced = _collect_also_produced(content)
    return {
        "answer": answer,
        "payload": payload,
        "also_produced": also_produced,
    }


def _split_answer_and_payload(raw: Any) -> tuple[str, Any]:
    if isinstance(raw, Mapping):
        if "answer" in raw and raw["answer"] is not None:
            answer = str(raw["answer"])
        else:
            answer = json.dumps(dict(raw), indent=2, sort_keys=True, default=str)
        typed = {str(k): v for k, v in raw.items() if k != "answer"}
        return answer, typed or None
    if isinstance(raw, str):
        return raw, None
    if raw is None:
        return "", None
    if isinstance(raw, list):
        return json.dumps(raw, indent=2, sort_keys=True, default=str), raw
    return str(raw), raw


def _norm_path(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").lower()


def _file_label(path: str, relative_path: str = "") -> str:
    cleaned_rel = relative_path.replace("\\", "/").strip().lstrip("./")
    if cleaned_rel:
        return cleaned_rel
    return Path(path).name or path


def _collect_also_produced(content: Mapping[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def add_file(path: str, *, label: str = "", role: str = "") -> None:
        cleaned = str(path or "").strip()
        if not cleaned:
            return
        norm = _norm_path(cleaned)
        if norm in seen_paths:
            return
        seen_paths.add(norm)
        entry: dict[str, Any] = {
            "kind": "file",
            "label": label or _file_label(cleaned),
            "path": cleaned,
        }
        if role:
            entry["role"] = role
        items.append(entry)

    steps = content.get("steps")
    if isinstance(steps, Mapping):
        for step in steps.values():
            if not isinstance(step, Mapping):
                continue
            name = str(step.get("name") or "")
            step_result = step.get("result")
            relative_path = str(step.get("relative_path") or "")
            if name.endswith("FlowWorkspace.write") and isinstance(step_result, str):
                add_file(
                    step_result,
                    label=_file_label(step_result, relative_path),
                    role="saved file",
                )
            elif name.endswith("FlowWorkspace.append") and isinstance(step_result, str):
                add_file(
                    step_result,
                    label=_file_label(step_result, relative_path),
                    role="appended file",
                )
            elif (
                isinstance(step_result, Mapping)
                and str(step_result.get("status") or "").lower() in _VERIFIED_FILE_STATUSES
                and isinstance(step_result.get("path"), str)
            ):
                add_file(
                    step_result["path"],
                    label=_file_label(step_result["path"], relative_path),
                    role="saved file",
                )

    view = content.get("view")
    if isinstance(view, Mapping) and isinstance(view.get("folder"), str) and view["folder"].strip():
        folder = view["folder"].strip()
        items.append(
            {
                "kind": "artifact",
                "label": Path(folder).name or folder,
                "role": "isolated run folder",
                "path": folder,
            }
        )

    return items


__all__ = ["normalize_result"]
