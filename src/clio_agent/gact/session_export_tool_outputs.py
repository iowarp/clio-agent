"""Authoritative tool-output reference discovery for session export.

A session's ``tool-output/<session_id>/`` directory is optional: sessions whose
tool calls stayed inline never create it. Export must therefore distinguish a
never-needed directory from missing referenced outputs without guessing from
user/assistant prose or arbitrary filenames.

Recorded paths discovered here are evidence only, never authority for
filesystem reads. :func:`clio_agent.gact.session_export_archive.include_tool_outputs`
still enumerates only the server-resolved owning session folder.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from clio_agent.gact.task_result_spill import TASK_RESULT_SAVED_REASON
from clio_agent.tools.mcp_result_projection import RESULT_SPILLED_MARKER, RESULT_SPILLED_SOURCE
from clio_agent.tools.mcp_results import CONTENT_BLOCK_BINARY_REF_REASON
from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME

_MANAGED_VIEWED_MEDIA_PREFIX = "clio-tool-output:"
_EXTENDED_PREFIX = "\\\\?\\"
_UNC_EXTENDED_PREFIX = "\\\\?\\UNC\\"
_RESULT_SPILLED_PATH_RE = re.compile(r"the full result is in `([^`\r\n]+)`")
_RESULT_SPILLED_UNSAVED_PHRASE = "the full result could not be saved"


@dataclass(frozen=True)
class ReferencedToolOutputs:
    """Structured tool-output references owned by, or unresolved for, one session."""

    owned_relative_paths: tuple[str, ...]
    unowned_references: tuple[str, ...]
    has_unspecified_store_reference: bool

    @property
    def needs_store(self) -> bool:
        """Whether this session's authoritative records require its tool-output store."""
        return bool(self.owned_relative_paths or self.has_unspecified_store_reference)


def _strip_extended_prefix(raw: str) -> str:
    if raw.startswith(_UNC_EXTENDED_PREFIX):
        return "\\\\" + raw[len(_UNC_EXTENDED_PREFIX) :]
    return raw.removeprefix(_EXTENDED_PREFIX)


def _norm_key(raw: str) -> str:
    return os.path.normcase(os.path.normpath(_strip_extended_prefix(raw)))


def _norm_rel(rel: str) -> str:
    posix = rel.replace("\\", "/")
    return posix.lower() if os.name == "nt" else posix


def _relative_posix_within(candidate_raw: str, folder_keys: tuple[str, ...]) -> str | None:
    """Return POSIX path of ``candidate_raw`` inside one of ``folder_keys``, or ``None``.

    Purely lexical (never touches the filesystem or follows symlinks).
    """
    cleaned = _strip_extended_prefix(candidate_raw)
    if not cleaned:
        return None
    norm_candidate = os.path.normpath(cleaned)
    key_candidate = os.path.normcase(norm_candidate)
    for folder_key in folder_keys:
        if key_candidate == folder_key:
            return None
        prefix = folder_key if folder_key.endswith(os.sep) else folder_key + os.sep
        if key_candidate.startswith(prefix):
            rel = norm_candidate[len(prefix) :]
            posix = rel.replace("\\", "/").strip("/")
            if not posix:
                return None
            parts = PurePosixPath(posix).parts
            if not parts or any(part in ("", ".", "..") for part in parts):
                return None
            return "/".join(parts)
    return None


def _folder_keys(folder: Path) -> tuple[str, ...]:
    keys = [_norm_key(str(folder))]
    try:
        resolved = _norm_key(str(folder.resolve()))
    except OSError:
        resolved = ""
    if resolved and resolved not in keys:
        keys.append(resolved)
    return tuple(keys)


def _rel_from_spill_segments(raw: str, sid: str) -> str | None:
    """Fallback lexical match for moved/imported paths containing ``tool-output/<sid>/...``."""
    parts = PurePosixPath(_strip_extended_prefix(raw).replace("\\", "/")).parts
    for idx in range(len(parts) - 2):
        if parts[idx] == SPILL_DIRNAME and parts[idx + 1] == sid:
            tail = parts[idx + 2 :]
            if tail and not any(part in ("", ".", "..") for part in tail):
                return "/".join(tail)
    return None


def _normalize_managed_snapshot(
    raw: str, sid: str, exported_sids: set[str]
) -> tuple[str, str | None]:
    """Classify a ``clio-tool-output:<rel>`` viewed-media reference.

    Returns ``("owned", rel_posix)``, ``("other_exported", None)``, or ``("unowned", raw)``.
    """
    inner = raw.removeprefix(_MANAGED_VIEWED_MEDIA_PREFIX).replace("\\", "/").strip("/")
    parts = PurePosixPath(inner).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return "unowned", raw
    if parts[0] == sid:
        if len(parts) < 2:
            return "unowned", raw
        return "owned", "/".join(parts[1:])
    if parts[0] in exported_sids:
        return "other_exported", None
    return "unowned", raw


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


def _collect_structured_paths(value: Any) -> list[str]:
    """Extract only typed tool-output file paths from structured tool result payloads.

    Only top-level stringified tool outputs or MCP ``type: "text"`` content blocks
    (including those inside MCP result envelopes) are JSON-decoded; nested strings
    (such as file contents returned by ``read_file`` or shell ``stdout``) are never
    parsed so arbitrary document text cannot spoof a spill reference.
    """
    found: list[str] = []
    seen_ids: set[int] = set()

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
                parsed = _parse_json_container(text)
                if parsed is not None:
                    walk_mapping(parsed)

    def walk_mapping(node: Any) -> None:
        if isinstance(node, list):
            node_id = id(node)
            if node_id in seen_ids:
                return
            seen_ids.add(node_id)
            for item in node:
                walk_mapping(item)
            return
        if not isinstance(node, Mapping):
            return
        node_id = id(node)
        if node_id in seen_ids:
            return
        seen_ids.add(node_id)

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

        # Nested MCP CallToolResult envelopes (e.g. task-wrapped shell_bash results).
        if "isError" in node or "resultType" in node or "structuredContent" in node:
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


def _iter_structured_tool_outputs(
    row: Mapping[str, Any],
) -> tuple[Iterable[Any], list[str], bool]:
    """Yield structured tool output objects, injection-named paths, and unspecified spill flag."""
    payloads: list[Any] = []
    injection_refs: list[str] = []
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
                        injection_refs.append(spilled_path)
                    elif unspecified:
                        has_unspecified_spilled_injection = True
                else:
                    has_unspecified_spilled_injection = True
                continue
            if part_type != "tool_result":
                continue
            for key in ("result", "content", "content_blocks"):
                if key in part:
                    payloads.append(part[key])
            metadata = part.get("metadata")
            if isinstance(metadata, Mapping) and "result" in metadata:
                payloads.append(metadata["result"])

    return payloads, injection_refs, has_unspecified_spilled_injection


def referenced_tool_outputs(
    row: Mapping[str, Any],
    *,
    sid: str,
    folder: Path,
    workspace_root: Path,
    exported_folders: Mapping[str, Path],
) -> ReferencedToolOutputs:
    """Resolve authoritative tool-output store references recorded in ``row``."""
    payloads, injection_refs, has_spilled_injection = _iter_structured_tool_outputs(row)
    raw_refs: list[str] = list(injection_refs)
    for payload in payloads:
        raw_refs.extend(_collect_structured_paths(payload))

    own_keys = _folder_keys(folder)
    other_keys: dict[str, tuple[str, ...]] = {
        other_sid: _folder_keys(other_folder)
        for other_sid, other_folder in exported_folders.items()
        if other_sid != sid
    }
    exported_sids = set(exported_folders)

    owned: list[str] = []
    owned_seen: set[str] = set()
    unowned: list[str] = []
    unowned_seen: set[str] = set()

    def add_owned(rel: str) -> None:
        key = _norm_rel(rel)
        if key not in owned_seen:
            owned_seen.add(key)
            owned.append(rel)

    def add_unowned(raw: str) -> None:
        if raw not in unowned_seen:
            unowned_seen.add(raw)
            unowned.append(raw)

    for raw in raw_refs:
        if raw.startswith(_MANAGED_VIEWED_MEDIA_PREFIX):
            kind, value = _normalize_managed_snapshot(raw, sid, exported_sids)
            if kind == "owned" and value is not None:
                add_owned(value)
            elif kind == "unowned" and value is not None:
                add_unowned(value)
            continue

        candidate = raw
        if not os.path.isabs(_strip_extended_prefix(raw)):
            candidate = str(workspace_root / raw)

        rel = _relative_posix_within(candidate, own_keys)
        if rel is not None:
            add_owned(rel)
            continue

        if any(_relative_posix_within(candidate, keys) is not None for keys in other_keys.values()):
            continue

        moved_rel = _rel_from_spill_segments(candidate, sid)
        if moved_rel is not None:
            add_owned(moved_rel)
            continue

        if any(
            _rel_from_spill_segments(candidate, other_sid) is not None for other_sid in other_keys
        ):
            continue

        add_unowned(raw)

    return ReferencedToolOutputs(
        owned_relative_paths=tuple(owned),
        unowned_references=tuple(unowned),
        has_unspecified_store_reference=has_spilled_injection,
    )
