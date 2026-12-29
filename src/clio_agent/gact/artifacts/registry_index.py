"""SessionStore badge index — a fast per-session projection OF the registry.

Owner module (no-accretion ground rule): the small bounded ``metadata.artifacts``
badge stamped onto a session is a fast index for the UI, NEVER a rebuild source
(owner decision #966.8 / #966.4 — the full set always rebuilds from the event log).
Split out of :mod:`clio_agent.gact.artifacts.registry` so the registry file owns the
projection + fold + mint and this owns the badge stamp/read-back.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.artifacts.records import ArtifactRecord
    from clio_agent.gact.artifacts.registry import ArtifactRegistry

logger = logging.getLogger(__name__)

# Bounded SessionStore badge index: at most this many named artifacts per session
# before it truncates (``names_truncated=True``). Badges only; never a rebuild source.
_SESSION_INDEX_NAME_CAP = 64


def produced_by(record: "ArtifactRecord", session_ids: Collection[str]) -> bool:
    """Whether any version of ``record`` was produced by one of ``session_ids``.

    The session-scoping rule shared by the badge index and
    ``GET /v1/sessions/{sid}/artifacts``: records come from the session's workspace,
    but a session only owns the ones it produced.
    """
    return any(
        str((version.producer or {}).get("session_id") or "") in session_ids
        for version in record.versions
    )


def format_session_index(kept: list[tuple[str, Any]]) -> dict[str, Any]:
    """Format ``(name, head_version)`` pairs into the bounded SessionStore badge index."""
    ordered = sorted(kept, key=lambda item: item[0])
    names: dict[str, Any] = {}
    truncated = False
    for name, head in ordered:
        if len(names) >= _SESSION_INDEX_NAME_CAP:
            truncated = True
            break
        names[name] = {
            "v": head.version,
            "id": head.artifact_id,
            "kind": head.kind.value,
        }
    return {"count": len(ordered), "names": names, "names_truncated": truncated}


def build_session_index(
    registry: "ArtifactRegistry",
    workspace_id: str,
    session_id: str,
    *,
    exclude_call_ids: Collection[str] = (),
    exclude_turn_ids: Collection[str] = (),
    exclude_artifact_ids: Collection[str] = (),
) -> dict[str, Any]:
    """Build the bounded badge index of ``session_id``'s artifacts.

    Shape ``{count, names: {name: {v, id, kind}}, names_truncated}`` — small, bounded
    (:data:`_SESSION_INDEX_NAME_CAP` names). Session-scoped like
    ``GET /v1/sessions/{sid}/artifacts``: only records with a version this session
    produced, never the rest of a shared workspace (#1199). The full set always
    rebuilds from the event log; this is never read back as a source (owner
    decision #966.8 / #966.4).

    When ``exclude_call_ids``, ``exclude_turn_ids``, or ``exclude_artifact_ids``
    is non-empty, versions discarded under the shared active-branch attribution
    criteria are omitted from the projection without mutating the underlying
    append-only registry.
    """
    excluded_calls = frozenset(exclude_call_ids)
    excluded_turns = frozenset(exclude_turn_ids)
    excluded_aids = frozenset(exclude_artifact_ids)
    has_exclusions = bool(excluded_calls or excluded_turns or excluded_aids)
    discarded_fn: Any = None
    if has_exclusions:
        from clio_agent.gact.session_export_active import (  # noqa: PLC0415
            artifact_version_is_discarded,
        )

        discarded_fn = artifact_version_is_discarded
    discarded_calls_by_sid = {session_id: excluded_calls} if excluded_calls else None
    discarded_turns_by_sid = {session_id: excluded_turns} if excluded_turns else None

    kept: list[tuple[str, Any]] = []
    for record in registry.list_for_workspace(workspace_id):
        if not has_exclusions:
            if not produced_by(record, {session_id}):
                continue
            head = record.head
            if head is not None:
                kept.append((record.name, head))
            continue
        kept_versions = [
            version
            for version in record.versions
            if not discarded_fn(
                version,
                discarded_artifact_ids=excluded_aids,
                discarded_calls_by_sid=discarded_calls_by_sid,
                all_discarded_calls=excluded_calls,
                discarded_turns_by_sid=discarded_turns_by_sid,
                all_discarded_turns=excluded_turns,
            )
        ]
        if not any(
            str((version.producer or {}).get("session_id") or "") == session_id
            for version in kept_versions
        ):
            continue
        head = max(kept_versions, key=lambda version: (version.version, version.created_at))
        kept.append((record.name, head))
    return format_session_index(kept)


def patch_session_index(
    app: "FastAPI", sid: str, registry: "ArtifactRegistry", workspace_id: str
) -> None:
    """Stamp the bounded badge index onto the session's metadata (best-effort)."""
    store = getattr(app.state, "sessions", None) or getattr(app.state, "session_store", None)
    if store is None:
        return
    index = build_session_index(registry, workspace_id, sid)
    try:
        store.update(sid, metadata_patch={"artifacts": index})
    except Exception:  # noqa: BLE001 — a badge stamp must never break a turn
        logger.warning(
            "artifact session-index stamp skipped reason=store_update_failed sid=%s", sid
        )


def rehydrate_session_index(app: "FastAPI", sid: str) -> dict[str, Any]:
    """Read back a session's stored badge index (badges only), ``{}`` if none."""
    store = getattr(app.state, "sessions", None) or getattr(app.state, "session_store", None)
    if store is None:
        return {}
    session = store.get(sid)
    if session is None:
        return {}
    index = session.metadata.get("artifacts")
    return dict(index) if isinstance(index, dict) else {}


__all__ = [
    "build_session_index",
    "produced_by",
    "patch_session_index",
    "rehydrate_session_index",
]
