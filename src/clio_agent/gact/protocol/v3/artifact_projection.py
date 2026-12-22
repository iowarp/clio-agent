"""The transcript's artifact entity: what a ``resource_link`` part shows as a file card.

A ``resource_link`` part (``gact/artifacts/wire.py``) carries an artifact's identity in its
metadata. The client reads it as an artifact entity: id, name, media type, version, custody
and, when the artifact shows as more than its file name, its ``presentation`` as the entity's
``producer`` (a paper's title, type and members).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Mapping

__all__ = ["artifact_created_at_lookup", "artifact_entity"]


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def artifact_created_at_lookup(app: Any) -> Callable[[str], str | None]:
    """Memoized ``artifact_id -> version.created_at`` lookup backed by ``ArtifactRegistry``.

    Uses the same source ``GET /v1/sessions/{id}/artifacts`` reads so a transcript's
    projected artifact card carries the artifact's own write time rather than the
    containing message's timestamp. Opens the registry lazily on first artifact lookup.
    """
    cache: dict[str, str | None] = {}
    registry: Any = None
    loaded = False

    def lookup(artifact_id: str) -> str | None:
        nonlocal registry, loaded
        if not artifact_id:
            return None
        if artifact_id in cache:
            return cache[artifact_id]
        if not loaded:
            loaded = True
            from clio_agent.gact.artifacts import get_registry  # noqa: PLC0415

            registry = get_registry(app)
        found = registry.get_by_artifact_id(artifact_id) if registry is not None else None
        value = str(found[1].created_at) if found is not None and found[1].created_at else None
        cache[artifact_id] = value
        return value

    return lookup


def artifact_entity(
    part: Mapping[str, Any],
    part_id: str,
    *,
    session_id: str,
    created_at: str,
    artifact_created_at: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """The artifact id and entity a ``resource_link`` part projects to."""
    metadata = _mapping(part.get("metadata"))
    artifact_id = str(metadata.get("artifact_id") or part.get("uri") or part_id)
    version = metadata.get("version")
    presentation = metadata.get("presentation")
    entity: dict[str, Any] = {
        "id": artifact_id,
        "session_id": session_id,
        "name": str(part.get("name") or Path(artifact_id).name or "Artifact"),
        "media_type": str(
            part.get("mime_type") or part.get("media_type") or "application/octet-stream"
        ),
        "uri": str(part.get("uri") or ""),
    }
    if isinstance(version, int) and not isinstance(version, bool) and version > 0:
        entity["version"] = version
    for key, wire in (
        ("workspace_id", "workspace_id"),
        ("fetch_path", "fetch_url"),
        ("custody", "custody"),
        ("sha256", "sha256"),
    ):
        if metadata.get(wire):
            entity[key] = str(metadata[wire])
    if isinstance(metadata.get("size_bytes"), int):
        entity["size"] = int(metadata["size_bytes"])
    if isinstance(presentation, Mapping) and presentation:
        entity["producer"] = dict(presentation)
    entity["created_at"] = (
        str(artifact_created_at or "") or str(metadata.get("created_at") or "") or created_at
    )
    return artifact_id, entity
