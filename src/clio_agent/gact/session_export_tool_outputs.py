"""Authoritative tool-output reference discovery for session export.

A session's ``tool-output/<session_id>/`` directory — and its optional legacy
compaction directory ``<user_data_dir>/tool-output/<session_id>/legacy-spill/``
— are optional: sessions whose tool calls stayed inline never create them.
Export must therefore distinguish a never-needed directory from missing
referenced outputs without guessing from user/assistant prose or arbitrary
filenames.

Recorded paths discovered here are evidence only, never authority for
filesystem reads. :func:`clio_agent.gact.session_export_archive.include_tool_outputs`
still enumerates only the server-resolved owning session directories.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from clio_agent.gact import viewed_media as _viewed_media
from clio_agent.gact.legacy_transcript_bound import LEGACY_SPILL_SUBDIR, LEGACY_TEXT_SPILL_RE
from clio_agent.gact.structured_wire_bound import BOUNDED_MARKER
from clio_agent.gact.task_result_spill import TASK_RESULT_SAVED_REASON
from clio_agent.tools.mcp_result_projection import RESULT_SPILLED_MARKER, RESULT_SPILLED_SOURCE
from clio_agent.tools.mcp_results import CONTENT_BLOCK_BINARY_REF_REASON
from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME

_MANAGED_REFERENCE: str = getattr(_viewed_media, "MANAGED_REFERENCE", "clio-tool-output:")
_EXTENDED_PREFIX = "\\\\?\\"
_UNC_EXTENDED_PREFIX = "\\\\?\\UNC\\"
_RESULT_SPILLED_PATH_RE = re.compile(r"the full result is in `([^`\r\n]+)`")
_RESULT_SPILLED_UNSAVED_PHRASE = "the full result could not be saved"
_LEGACY_SUBDIR_NORM = os.path.normcase(LEGACY_SPILL_SUBDIR)


@dataclass
class ReferencedToolOutputs:
    """Structured tool-output references owned by, or unresolved for, one session."""

    owned_relative_paths: dict[str, str] = field(default_factory=dict)
    legacy_relative_paths: dict[str, str] = field(default_factory=dict)
    unowned_references: list[str] = field(default_factory=list)
    has_unspecified_store_reference: bool = False

    @property
    def needs_store(self) -> bool:
        """Whether this session's authoritative records require its workspace store."""
        return bool(self.owned_relative_paths or self.has_unspecified_store_reference)

    @property
    def needs_legacy_store(self) -> bool:
        """Whether this session's authoritative records require its legacy-spill store."""
        return bool(self.legacy_relative_paths)


def _strip_extended_prefix(raw: str) -> str:
    if raw.startswith(_UNC_EXTENDED_PREFIX):
        return "\\\\" + raw[len(_UNC_EXTENDED_PREFIX) :]
    return raw.removeprefix(_EXTENDED_PREFIX)


def _store_reference(raw: str) -> tuple[str, str, bool] | None:
    """Read only the stable store suffix, including paths recorded before a move.

    Returns ``(session_id, relative_posix_path, is_legacy_spill)`` or ``None``
    when ``raw`` is outside any canonical ``tool-output/<sid>/`` layout.
    """
    is_managed = raw.startswith(_MANAGED_REFERENCE)
    cleaned = raw.removeprefix(_MANAGED_REFERENCE) if is_managed else _strip_extended_prefix(raw)
    parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    if ".." in parts:
        return None
    if not is_managed:
        for i in range(len(parts) - 3, -1, -1):
            if os.path.normcase(parts[i]) == SPILL_DIRNAME:
                parts = parts[i + 1 :]
                break
        else:
            return None
    if len(parts) < 2 or any(part in ("", ".") or ":" in part for part in parts):
        return None
    sid = parts[0]
    tail = parts[1:]
    if not is_managed and os.path.normcase(tail[0]) == _LEGACY_SUBDIR_NORM:
        if len(tail) < 2:
            return None
        return sid, "/".join(tail[1:]), True
    return sid, "/".join(tail), False


def _parse_json_container(raw: str) -> Any:
    stripped = raw.lstrip()
    if not (stripped.startswith("{") or stripped.startswith("[")):
        return None
    try:
        parsed = json.loads(stripped)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, (Mapping, list)) else None


def _extract_result_spilled_ref(
    text: str, *, authoritative_injection: bool
) -> tuple[str | None, bool]:
    """Extract a saved path from a ``result_spilled`` header without scanning samples.

    Returns ``(path_or_none, has_unspecified_reference)``.
    """
    header = text.split("\n\n", 1)[0]
    if not authoritative_injection and not header.startswith(f"{RESULT_SPILLED_MARKER} "):
        return None, False
    if _RESULT_SPILLED_UNSAVED_PHRASE in header:
        return None, False
    match = _RESULT_SPILLED_PATH_RE.search(header)
    if match is not None:
        candidate = match.group(1).strip()
        if candidate:
            return candidate, False
    return None, authoritative_injection


def _extract_legacy_text_spill_ref(text: str) -> str | None:
    """Extract a saved legacy-spill path from ``_bound_text_with_spill``'s trailing marker."""
    match = LEGACY_TEXT_SPILL_RE.search(text)
    if match is None:
        return None
    candidate = match.group(1).strip()
    if not candidate:
        return None
    parsed = _store_reference(candidate)
    if parsed is None or not parsed[2]:
        return None
    return candidate


def _collect_structured_paths(value: Any) -> list[str]:
    """Extract only typed tool-output file paths from structured tool result payloads.

    Only top-level stringified tool outputs or MCP ``type: "text"`` content blocks
    (including those inside MCP result envelopes) are JSON-decoded; nested strings
    (such as file contents returned by ``read_file`` or shell ``stdout``) are never
    parsed so arbitrary document text cannot spoof a spill reference.
    """
    found: list[str] = []
    seen: dict[int, Any] = {}

    def walk_content_blocks(blocks: Any) -> None:
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, Mapping):
                continue
            walk_mapping(block)
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                text = block["text"]
                spilled_path, _ = _extract_result_spilled_ref(text, authoritative_injection=False)
                if spilled_path is not None:
                    found.append(spilled_path)
                    continue
                legacy_path = _extract_legacy_text_spill_ref(text)
                if legacy_path is not None:
                    found.append(legacy_path)
                parsed = _parse_json_container(text)
                if parsed is not None:
                    walk_mapping(parsed)

    def walk_mapping(node: Any) -> None:
        if isinstance(node, list):
            node_id = id(node)
            if node_id in seen:
                return
            seen[node_id] = node
            for item in node:
                walk_mapping(item)
            return
        if not isinstance(node, Mapping):
            return
        node_id = id(node)
        if node_id in seen:
            return
        seen[node_id] = node

        # 1. Shell stream spill (shell_output.py / shell_foreground.py).
        if node.get("status") == "spilled":
            path = node.get("path")
            if isinstance(path, str) and path.strip():
                found.append(path.strip())

        # 2. Task result spill (task_result_spill.py).
        if node.get("reason") == TASK_RESULT_SAVED_REASON:
            path = node.get("path")
            if isinstance(path, str) and path.strip():
                found.append(path.strip())
            text_files = node.get("text_files")
            if isinstance(text_files, Mapping):
                for item in text_files.values():
                    if isinstance(item, str) and item.strip():
                        found.append(item.strip())

        # 3. Wire binary content block spill (mcp_results.py).
        if node.get("elided") == CONTENT_BLOCK_BINARY_REF_REASON:
            path = node.get("path")
            if isinstance(path, str) and path.strip():
                found.append(path.strip())

        # 4. Viewed media snapshot (viewed_media.py).
        snapshot = node.get("snapshot")
        snapshot_sha = node.get("snapshot_sha256")
        if (
            isinstance(snapshot, str)
            and snapshot.strip()
            and isinstance(snapshot_sha, str)
            and snapshot_sha.strip()
        ):
            found.append(snapshot.strip())

        # 5. Search payload file (search/records.py).
        payload_file = node.get("payload_file")
        if isinstance(payload_file, str) and payload_file.strip():
            found.append(payload_file.strip())

        # 6. Ripgrep messages spill (tools/fs_search_rg.py).
        rg_file = node.get("rg_messages_file")
        if isinstance(rg_file, str) and rg_file.strip():
            found.append(rg_file.strip())

        # 7. Legacy transcript compaction spill (legacy_transcript_bound.py).
        if (
            node.get("truncated") is True
            or node.get(BOUNDED_MARKER) is True
            or node.get("name") == "_omitted"
        ):
            full_path = node.get("full_output_path")
            if isinstance(full_path, str) and full_path.strip():
                found.append(full_path.strip())

        # Nested MCP CallToolResult envelopes (e.g. task-wrapped shell_bash results).
        if any(
            k in node for k in ("isError", "resultType", "structuredContent", "structured_content")
        ):
            if isinstance(node.get("content"), list):
                walk_content_blocks(node["content"])
            if isinstance(node.get("content_blocks"), list):
                walk_content_blocks(node["content_blocks"])

        for child in node.values():
            walk_mapping(child)

    if isinstance(value, str):
        spilled_path, _ = _extract_result_spilled_ref(value, authoritative_injection=False)
        if spilled_path is not None:
            found.append(spilled_path)
        else:
            legacy_path = _extract_legacy_text_spill_ref(value)
            if legacy_path is not None:
                found.append(legacy_path)
            parsed = _parse_json_container(value)
            if parsed is not None:
                walk_mapping(parsed)
    elif isinstance(value, list):
        walk_content_blocks(value)
        walk_mapping(value)
    elif isinstance(value, Mapping):
        walk_mapping(value)
        if isinstance(value.get("content"), list):
            walk_content_blocks(value["content"])
        if isinstance(value.get("content_blocks"), list):
            walk_content_blocks(value["content_blocks"])
    return found


def _collect_legacy_part_refs(part: Mapping[str, Any], out: list[str]) -> None:
    """Collect authoritative legacy-compaction spill paths from a tool part."""
    for key in ("arguments", "input"):
        val = part.get(key)
        if isinstance(val, Mapping) and val.get("truncated") is True:
            full_path = val.get("full_output_path")
            if isinstance(full_path, str) and full_path.strip():
                out.append(full_path.strip())
        elif isinstance(val, str):
            legacy_path = _extract_legacy_text_spill_ref(val)
            if legacy_path is not None:
                out.append(legacy_path)

    pres = part.get("presentation")
    if isinstance(pres, Mapping) and isinstance(pres.get("blocks"), list):
        for block in pres["blocks"]:
            if not isinstance(block, Mapping):
                continue
            for field_name in ("text", "detail"):
                text = block.get(field_name)
                if isinstance(text, str):
                    legacy_path = _extract_legacy_text_spill_ref(text)
                    if legacy_path is not None:
                        out.append(legacy_path)


def _iter_structured_tool_outputs(
    row: Mapping[str, Any],
) -> tuple[Iterable[Any], list[str], bool]:
    """Yield structured tool output objects, direct spill paths, and unspecified spill flag."""
    payloads: list[Any] = []
    direct_refs: list[str] = []
    has_unspecified_spilled_injection = False

    for record in row.get("tool_records") or ():
        if isinstance(record, Mapping) and "output" in record:
            payloads.append(record["output"])

    for event in row.get("semantic_events") or ():
        if not isinstance(event, Mapping):
            continue
        if event.get("event_type") not in {"tool.call.completed", "tool.call.failed"}:
            continue
        payload = event.get("payload")
        if isinstance(payload, Mapping) and "result" in payload:
            payloads.append(payload["result"])

    for message in row.get("messages") or ():
        if not isinstance(message, Mapping):
            continue
        msg_meta = message.get("metadata")
        if isinstance(msg_meta, Mapping):
            spill_path = msg_meta.get("tools_called_spill_path")
            if isinstance(spill_path, str) and spill_path.strip():
                direct_refs.append(spill_path.strip())
            tools_called = msg_meta.get("tools_called")
            if isinstance(tools_called, list):
                for item in tools_called:
                    if isinstance(item, Mapping) and item.get("name") == "_omitted":
                        full_path = item.get("full_output_path")
                        if isinstance(full_path, str) and full_path.strip():
                            direct_refs.append(full_path.strip())
            for key, val in msg_meta.items():
                if key == "tools_called":
                    continue
                if isinstance(val, Mapping) and val.get("truncated") is True:
                    full_path = val.get("full_output_path")
                    if isinstance(full_path, str) and full_path.strip():
                        direct_refs.append(full_path.strip())

        for part in message.get("parts") or ():
            if not isinstance(part, Mapping):
                continue
            part_type = part.get("type")
            if part_type == "injection" and part.get("source") == RESULT_SPILLED_SOURCE:
                text = part.get("text")
                if isinstance(text, str):
                    spilled_path, unspecified = _extract_result_spilled_ref(
                        text, authoritative_injection=True
                    )
                    if spilled_path is not None:
                        direct_refs.append(spilled_path)
                    elif unspecified:
                        has_unspecified_spilled_injection = True
                else:
                    has_unspecified_spilled_injection = True
                continue
            if part_type == "tool_call":
                _collect_legacy_part_refs(part, direct_refs)
                continue
            if part_type != "tool_result":
                continue
            _collect_legacy_part_refs(part, direct_refs)
            for key in ("result", "structured_content", "text", "content", "content_blocks"):
                if key in part:
                    payloads.append(part[key])
            metadata = part.get("metadata")
            if isinstance(metadata, Mapping) and "result" in metadata:
                payloads.append(metadata["result"])

    return payloads, direct_refs, has_unspecified_spilled_injection


def referenced_tool_outputs(
    rows: list[dict[str, Any]],
) -> dict[str, ReferencedToolOutputs]:
    """Charge each reference to the exported session that owns its file, even in a parent report."""
    by_session = {row["session"]["id"]: ReferencedToolOutputs() for row in rows}
    owners = {os.path.normcase(sid): refs for sid, refs in by_session.items()}
    for row in rows:
        refs = by_session[row["session"]["id"]]
        payloads, paths, unspecified = _iter_structured_tool_outputs(row)
        refs.has_unspecified_store_reference = unspecified
        for payload in payloads:
            paths.extend(_collect_structured_paths(payload))
        for raw in dict.fromkeys(paths):
            target = _store_reference(raw)
            if target is None or (owner := owners.get(os.path.normcase(target[0]))) is None:
                refs.unowned_references.append(raw)
                continue
            _, rel, is_legacy = target
            bucket = owner.legacy_relative_paths if is_legacy else owner.owned_relative_paths
            bucket.setdefault(os.path.normcase(rel), rel)
    return by_session
