"""Exact historical text bytes retained by complete filesystem read receipts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from clio_agent.gact.artifacts.records import ArtifactVersion, Custody
from clio_agent.platform_paths import path_is_within

_MAX_RECORDED_TEXT_BYTES = 16 * 1024 * 1024


def _matching_read_payload(
    record: dict[str, Any],
    *,
    tool_name: str | None,
    target_path: Path,
    expected_sha: str,
    expected_size: int | None = None,
) -> bytes | None:
    if record.get("status") != "completed" or tool_name != "fs_read_file":
        return None
    output = record.get("output")
    value = output.get("structuredContent") if isinstance(output, dict) else None
    if not isinstance(value, dict):
        return None
    content, path = value.get("content"), value.get("path")
    size_bytes = value.get("size_bytes")
    if (
        not isinstance(content, str)
        or not isinstance(path, str)
        or not isinstance(size_bytes, int)
        or size_bytes < 0
        or size_bytes > _MAX_RECORDED_TEXT_BYTES
        or (expected_size is not None and size_bytes != expected_size)
        or len(content) > size_bytes
        or value.get("truncated") is not False
        or not path_is_within(Path(path), target_path)
        or not path_is_within(target_path, Path(path))
    ):
        return None
    try:
        payload = content.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if len(payload) == size_bytes and hashlib.sha256(payload).hexdigest() == expected_sha:
        return payload
    return None


def recorded_read_bytes(transcript: dict[str, Any], version: ArtifactVersion) -> bytes | None:
    """Return only an untruncated UTF-8 read matching this version's exact hash.

    This preserves legacy referenced inputs after a workspace edit or deletion.
    No newline/BOM normalization, partial-read assembly, current-file substitution
    or ledger mutation is allowed. The caller still owns workspace containment.
    Provider-owned objects retain their store's custody/integrity checks.
    """
    producer = version.producer or {}
    if (
        version.custody is not Custody.WORKSPACE_REFERENCED
        or producer.get("tool") != "fs_read_file"
        or producer.get("storage_receipt")
        or not version.path
        or not version.sha256
        or version.size_bytes is None
        or version.size_bytes > _MAX_RECORDED_TEXT_BYTES
    ):
        return None
    target_path = Path(version.path)
    for row in [transcript, *transcript.get("children", [])]:
        if row["session"]["id"] != producer.get("session_id"):
            continue
        tool_names = {
            part["call_id"]: part.get("tool_name")
            for message in row.get("messages", [])
            for part in message.get("parts", [])
            if part.get("type") == "tool_call"
        }
        for record in row.get("tool_records", []):
            if record.get("call_id") != producer.get("call_id"):
                continue
            payload = _matching_read_payload(
                record,
                tool_name=record.get("tool") or tool_names.get(record["call_id"]),
                target_path=target_path,
                expected_sha=version.sha256,
                expected_size=version.size_bytes,
            )
            if payload is not None:
                return payload
    return None


def recorded_read_bytes_for_path(
    transcript: dict[str, Any],
    path: str | Path,
    expected_sha: str,
) -> tuple[bytes, str] | None:
    """Recover exact recorded UTF-8 bytes for ``path`` matching ``expected_sha``.

    Searches only the active-branch ``transcript`` tool records for a completed,
    untruncated ``fs_read_file`` of the same resolved path whose UTF-8 bytes
    match ``expected_sha`` and ``size_bytes`` exactly. Returns ``(bytes, call_id)``
    or ``None``. Caller still owns workspace containment.
    """
    if not expected_sha or not str(path):
        return None
    target_path = Path(path)
    for row in [transcript, *transcript.get("children", [])]:
        tool_names = {
            part["call_id"]: part.get("tool_name")
            for message in row.get("messages", [])
            for part in message.get("parts", [])
            if part.get("type") == "tool_call"
        }
        for record in row.get("tool_records", []):
            call_id = str(record.get("call_id") or "")
            payload = _matching_read_payload(
                record,
                tool_name=record.get("tool") or tool_names.get(call_id),
                target_path=target_path,
                expected_sha=expected_sha,
            )
            if payload is not None:
                return payload, call_id
    return None
