"""Normalized flow result projection: ``answer``, typed ``payload``, ``also_produced``.

Every completed flow run exposes one uniform ``result`` envelope regardless of
whether the flow returned plain prose, a typed mapping, or workspace files/logs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Standard human-readable labels for well-known structured collections in a flow's payload.
_COLLECTION_LABELS: dict[str, str] = {
    "verified": "Verified claims",
    "sources": "Sources",
    "rejected": "Rejected claims",
    "gaps_unresolved": "Open questions",
}

_VERIFIED_FILE_STATUSES = frozenset({"verified", "written", "saved"})


def normalize_result(content: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project a completed flow checkpoint's result into ``{answer, payload, also_produced}``."""

    if str(content.get("status") or "running") != "completed":
        return None
    raw = content.get("result")
    answer, payload = _split_answer_and_payload(raw)
    also_produced = _collect_also_produced(content, raw, payload)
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
        typed = {str(k): v for k, v in raw.items() if k not in {"answer", "also_produced"}}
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


def _collect_also_produced(
    content: Mapping[str, Any], raw: Any, payload: Any
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()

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

    def add_keyed(
        kind: str, key: str, label: str, *, count: int | None = None, role: str = ""
    ) -> None:
        marker = (kind, key)
        if marker in seen_keys:
            return
        seen_keys.add(marker)
        entry: dict[str, Any] = {"kind": kind, "key": key, "label": label}
        if role:
            entry["role"] = role
        if count is not None:
            entry["count"] = count
        items.append(entry)

    # 1. Explicit pass-through if a flow declared its own ``also_produced`` descriptors.
    if isinstance(raw, Mapping) and isinstance(raw.get("also_produced"), list):
        for entry in raw["also_produced"]:
            if not isinstance(entry, Mapping):
                continue
            kind = str(entry.get("kind") or "artifact")
            if kind == "file" and entry.get("path"):
                add_file(
                    str(entry["path"]),
                    label=str(entry.get("label") or ""),
                    role=str(entry.get("role") or ""),
                )
            elif entry.get("key") and entry.get("label"):
                count = entry.get("count")
                add_keyed(
                    kind,
                    str(entry["key"]),
                    str(entry["label"]),
                    count=int(count) if isinstance(count, int) else None,
                    role=str(entry.get("role") or ""),
                )
            elif entry.get("label"):
                cleaned_entry = {str(k): v for k, v in entry.items() if v is not None}
                items.append(cleaned_entry)

    # 2. Verified saved report / copy of the answer declared on the flow's result mapping.
    if isinstance(raw, Mapping):
        persistence = raw.get("persistence")
        if (
            isinstance(persistence, Mapping)
            and str(persistence.get("status") or "").lower() in _VERIFIED_FILE_STATUSES
            and isinstance(persistence.get("path"), str)
            and persistence["path"].strip()
        ):
            add_file(persistence["path"], role="saved copy of this answer")
        report_path = raw.get("report_path")
        if isinstance(report_path, str) and report_path.strip():
            add_file(report_path, role="saved copy of this answer")
        for list_key in ("artifacts", "files"):
            entries = raw.get(list_key)
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, str) and entry.strip():
                        add_file(entry, role="saved file")
                    elif isinstance(entry, Mapping) and isinstance(entry.get("path"), str):
                        add_file(
                            entry["path"],
                            label=str(entry.get("label") or ""),
                            role=str(entry.get("role") or "saved file"),
                        )

    # 3. Files written or appended through recorded ``ctx.step`` side effects.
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

    # 4. Structured collections and non-redundant workflow_state inside typed payload.
    if isinstance(payload, Mapping):
        for key, label in _COLLECTION_LABELS.items():
            value = payload.get(key)
            if isinstance(value, list) and len(value) > 0:
                add_keyed("collection", key, label, count=len(value))
        ws = payload.get("workflow_state")
        if isinstance(ws, Mapping) and ws:
            flow_key = str(content.get("flow") or "").replace("-", "_")
            non_mirror_keys = [k for k in ws if str(k) != flow_key]
            if non_mirror_keys:
                add_keyed("state", "workflow_state", "Workflow state", count=len(non_mirror_keys))

    # 5. Isolated workflow run folder, when present on the published view.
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
