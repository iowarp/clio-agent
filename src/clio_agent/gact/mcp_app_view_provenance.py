"""Recursive provenance extraction for closed MCP App views.

Walks arbitrary nested mappings and lists in a tool's opening arguments or run-view
descriptor to gather:

- primary ``data_paths`` (datasets, files, URIs — excluding ``ui://`` and ``host:port``),
- ``supporting_files`` (auxiliary files such as geometry STLs, overlays, masks, or
  attachments, preserving any short human ``label``/``name``/``title``), and
- concise ``view_details`` (generic human-readable hints like ``reader``, ``format``,
  ``color_by``, ``field``, ``variable``, ``sheet``, or ``layer``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_PATH_INPUT_KEYS = (
    "path",
    "paths",
    "file",
    "files",
    "filepath",
    "filepaths",
    "file_path",
    "file_paths",
    "filename",
    "filenames",
    "file_name",
    "file_names",
    "data_path",
    "data_paths",
    "dataset",
    "datasets",
    "input",
    "inputs",
    "uri",
    "uris",
    "source",
    "sources",
)
_PATH_INPUT_KEY_SET = frozenset(_PATH_INPUT_KEYS)
_SUPPORTING_CONTAINER_KEYS = frozenset(
    {
        "geometry",
        "geometries",
        "overlay",
        "overlays",
        "annotation",
        "annotations",
        "mask",
        "masks",
        "asset",
        "assets",
        "auxiliary",
        "support",
        "supporting",
        "reference",
        "references",
        "background",
        "backgrounds",
        "attachment",
        "attachments",
        "mesh",
        "meshes",
    }
)
_VIEW_DETAIL_KEYS = (
    "reader",
    "format",
    "color_by",
    "field",
    "variable",
    "array",
    "channel",
    "column",
    "sheet",
    "table",
    "layer",
)
_VIEW_DETAIL_KEY_SET = frozenset(_VIEW_DETAIL_KEYS)
_LABEL_KEYS = ("label", "name", "title")
_HOST_PORT_RE = re.compile(r"^(?:\[[^\]]+\]|(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]+):[0-9]{1,5}$")
_PATHLIKE_RE = re.compile(r"[\\/]|\.[A-Za-z0-9]{1,8}$")
_MAX_PROVENANCE_DEPTH = 8
_MAX_DETAIL_VALUE_LEN = 80


def _is_valid_data_path(value: str) -> bool:
    text = value.strip()
    if not text or "\n" in text or "\r" in text:
        return False
    if text.lower().startswith("ui://"):
        return False
    if _HOST_PORT_RE.match(text):
        return False
    return True


def _short_item_label(mapping: Mapping[str, Any]) -> str:
    for key in _LABEL_KEYS:
        raw = mapping.get(key)
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if (
            text
            and len(text) <= _MAX_DETAIL_VALUE_LEN
            and "\n" not in text
            and "\r" not in text
            and not _HOST_PORT_RE.match(text)
        ):
            return text
    return ""


def extract_view_inputs(
    value: Any,
    *,
    primary_out: list[str],
    supporting_out: list[dict[str, str]],
    details_out: dict[str, str],
    supporting: bool = False,
    depth: int = 0,
    seen: set[int] | None = None,
) -> None:
    """Recursively collect primary paths, supporting files, and view details."""
    if depth > _MAX_PROVENANCE_DEPTH or value is None:
        return
    if not isinstance(value, (Mapping, list, tuple)):
        return
    if seen is None:
        seen = set()
    obj_id = id(value)
    if obj_id in seen:
        return
    seen.add(obj_id)

    if isinstance(value, Mapping):
        item_label = _short_item_label(value)
        for raw_key, val in value.items():
            key = str(raw_key).lower()
            if key not in _PATH_INPUT_KEY_SET:
                continue
            if isinstance(val, str) and _is_valid_data_path(val):
                cleaned = val.strip()
                if supporting:
                    supporting_out.append({"path": cleaned, "label": item_label})
                else:
                    primary_out.append(cleaned)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if isinstance(item, str) and _is_valid_data_path(item):
                        cleaned = item.strip()
                        if supporting:
                            supporting_out.append({"path": cleaned, "label": item_label})
                        else:
                            primary_out.append(cleaned)
                    elif isinstance(item, (Mapping, list, tuple)):
                        extract_view_inputs(
                            item,
                            primary_out=primary_out,
                            supporting_out=supporting_out,
                            details_out=details_out,
                            supporting=supporting,
                            depth=depth + 1,
                            seen=seen,
                        )
            elif isinstance(val, Mapping):
                extract_view_inputs(
                    val,
                    primary_out=primary_out,
                    supporting_out=supporting_out,
                    details_out=details_out,
                    supporting=supporting,
                    depth=depth + 1,
                    seen=seen,
                )

        if not supporting:
            for raw_key, val in value.items():
                key = str(raw_key).lower()
                if key not in _VIEW_DETAIL_KEY_SET or key in details_out:
                    continue
                if isinstance(val, str):
                    cleaned = val.strip()
                    if (
                        cleaned
                        and len(cleaned) <= _MAX_DETAIL_VALUE_LEN
                        and "\n" not in cleaned
                        and "\r" not in cleaned
                        and not _HOST_PORT_RE.match(cleaned)
                    ):
                        details_out[key] = cleaned

        for raw_key, val in value.items():
            key = str(raw_key).lower()
            if key in _PATH_INPUT_KEY_SET:
                continue
            child_supporting = supporting or (key in _SUPPORTING_CONTAINER_KEYS)
            if (
                isinstance(val, str)
                and child_supporting
                and _is_valid_data_path(val)
                and _PATHLIKE_RE.search(val.strip())
            ):
                supporting_out.append({"path": val.strip(), "label": ""})
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if (
                        isinstance(item, str)
                        and child_supporting
                        and _is_valid_data_path(item)
                        and _PATHLIKE_RE.search(item.strip())
                    ):
                        supporting_out.append({"path": item.strip(), "label": ""})
                    elif isinstance(item, (Mapping, list, tuple)):
                        extract_view_inputs(
                            item,
                            primary_out=primary_out,
                            supporting_out=supporting_out,
                            details_out=details_out,
                            supporting=child_supporting,
                            depth=depth + 1,
                            seen=seen,
                        )
            elif isinstance(val, Mapping):
                extract_view_inputs(
                    val,
                    primary_out=primary_out,
                    supporting_out=supporting_out,
                    details_out=details_out,
                    supporting=child_supporting,
                    depth=depth + 1,
                    seen=seen,
                )
        return

    for item in value:
        if isinstance(item, (Mapping, list, tuple)):
            extract_view_inputs(
                item,
                primary_out=primary_out,
                supporting_out=supporting_out,
                details_out=details_out,
                supporting=supporting,
                depth=depth + 1,
                seen=seen,
            )


def dedupe_paths(items: list[str]) -> list[str]:
    """Preserve order while removing empty or duplicate path strings."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def dedupe_supporting_files(
    items: list[dict[str, str]],
    *,
    exclude: set[str],
) -> list[dict[str, str]]:
    """Deduplicate supporting files by path, excluding any already in primary paths."""
    by_path: dict[str, dict[str, str]] = {}
    order: list[str] = []
    for item in items:
        path = str(item.get("path") or "").strip()
        if not path or path in exclude:
            continue
        label = str(item.get("label") or "").strip()
        if path not in by_path:
            by_path[path] = {"path": path, "label": label}
            order.append(path)
        elif label and not by_path[path]["label"]:
            by_path[path]["label"] = label
    return [by_path[path] for path in order]


__all__ = [
    "dedupe_paths",
    "dedupe_supporting_files",
    "extract_view_inputs",
]
