"""Discovery and authorization of structured workspace references.

``context_ref`` parts are display-light handles supplied by a client.  This
module resolves every handle against the repositories already owned by the
active GACT app and replaces all display/provenance fields with server-owned
values before the part reaches the durable message ledger.

The model-facing DELIVERY of an admitted part lives in its own owner module,
:mod:`clio_agent.gact.context_reference_delivery`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent import conf
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.artifacts.storage import resolve_owned_artifact_path
from clio_agent.gact.artifacts.wire import mime_for
from clio_agent.gact.context_reference_domain import (
    CONTEXT_REFERENCE_CAPABILITY,
    CONTEXT_REFERENCE_KINDS,
    REFERENCE_SEARCH_KINDS,
    SUMMARY_REFERENCE_KINDS,
    ContextReferenceError,
)
from clio_agent.gact.context_reference_domain import (
    WorkspaceSession as _WorkspaceSession,
)
from clio_agent.gact.context_reference_file_io import (
    file_media_type as _file_media_type,
)
from clio_agent.gact.context_reference_file_io import (
    sha256_file as _sha256_file,
)
from clio_agent.gact.mentions import PLUGIN_ITEM, describe_item, describe_place, split_place
from clio_agent.gact.types import Message, Part

if TYPE_CHECKING:
    from fastapi import FastAPI


def summary_message_limit() -> int:
    """How many recent messages a bounded session summary may carry.

    Config: ``gact.context_references.summary_messages`` /
    ``CLIO_CONTEXT_REFERENCE_SUMMARY_MESSAGES``.
    """

    return conf.resolve(
        "gact.context_references.summary_messages",
        env="CLIO_CONTEXT_REFERENCE_SUMMARY_MESSAGES",
        default=5,
        cast=conf.as_int,
    )


def summary_excerpt_chars() -> int:
    """Character ceiling for one excerpt inside a bounded reference summary.

    Config: ``gact.context_references.summary_excerpt_chars`` /
    ``CLIO_CONTEXT_REFERENCE_SUMMARY_EXCERPT_CHARS``.
    """

    return conf.resolve(
        "gact.context_references.summary_excerpt_chars",
        env="CLIO_CONTEXT_REFERENCE_SUMMARY_EXCERPT_CHARS",
        default=600,
        cast=conf.as_int,
    )


def max_hashable_bytes() -> int:
    """Largest workspace file whose ``context_ref`` revision is a sha256 digest.

    A digest reads every byte, so pinning a multi-gigabyte file that way is a
    per-request read of that size. A larger file is pinned by its stat revision
    (``stat:<mtime_ns>:<size>``, the revision the picker already offers) and the
    delivery record says ``revision_basis: "stat"`` -- the pin is never presented
    as a content digest it is not.

    Config: ``gact.context_references.max_hashable_bytes`` /
    ``CLIO_CONTEXT_REFERENCE_MAX_HASHABLE_BYTES``.
    """

    return conf.resolve(
        "gact.context_references.max_hashable_bytes",
        env="CLIO_CONTEXT_REFERENCE_MAX_HASHABLE_BYTES",
        default=64 * 1024 * 1024,
        cast=conf.as_int,
    )


def _failure(
    *,
    status_code: int,
    error: str,
    message: str,
    ref_kind: str,
    ref_id: str,
    recoverable: bool = False,
    **details: Any,
) -> ContextReferenceError:
    return ContextReferenceError(
        status_code=status_code,
        error=error,
        message=message,
        details={"ref_kind": ref_kind, "ref_id": ref_id, **details},
        recoverable=recoverable,
    )


def _workspace_root(app: "FastAPI", workspace_id: str) -> Path:
    workspace = app.state.workspaces.get(workspace_id)
    if workspace is None:
        raise _failure(
            status_code=404,
            error="not_found",
            message=f"workspace not found: {workspace_id}",
            ref_kind="workspace",
            ref_id=workspace_id,
        )
    return Path(workspace.root_path or os.getcwd()).expanduser().resolve(strict=False)


def _contained_file(app: "FastAPI", workspace_id: str, ref_id: str) -> tuple[Path, Path]:
    root = _workspace_root(app, workspace_id)
    if not ref_id.strip() or Path(ref_id).is_absolute():
        raise _failure(
            status_code=400,
            error="context_ref_invalid",
            message="workspace_file ref_id must be a non-empty workspace-relative path",
            ref_kind="workspace_file",
            ref_id=ref_id,
            recoverable=True,
        )
    target = (root / ref_id).resolve(strict=False)
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise _failure(
            status_code=403,
            error="context_ref_inaccessible",
            message="workspace file reference escapes the active workspace",
            ref_kind="workspace_file",
            ref_id=ref_id,
            workspace_id=workspace_id,
        ) from exc
    if not target.is_file():
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="workspace file reference is missing or inaccessible",
            ref_kind="workspace_file",
            ref_id=ref_id,
            workspace_id=workspace_id,
            recoverable=True,
        )
    return root, target


def _stat_revision(path: Path) -> str:
    stat = path.stat()
    return f"stat:{stat.st_mtime_ns}:{stat.st_size}"


def _summary_excerpt(text: str) -> str:
    limit = summary_excerpt_chars()
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1] + "…"


def _message_excerpt(message: Message) -> str:
    return _summary_excerpt(
        "\n".join(part.text for part in message.parts if part.type == "text" and part.text)
    )


def _session_summary(app: "FastAPI", session: _WorkspaceSession) -> dict[str, Any]:
    message_limit = summary_message_limit()
    excerpt_limit = summary_excerpt_chars()
    messages = list(app.state.messages.get(session.id, []))[-message_limit:]
    return {
        "session_id": session.id,
        "title": session.title,
        "status": session.status,
        "updated_at": session.updated_at,
        "message_count": session.message_count,
        "recent": [
            {"message_id": message.id, "role": message.role, "excerpt": _message_excerpt(message)}
            for message in messages
            if _message_excerpt(message)
        ],
        "provenance": {
            "source": "session_message_repository",
            "bounded": True,
            "message_limit": message_limit,
            "excerpt_char_limit": excerpt_limit,
        },
    }


def _agent_run_summary(app: "FastAPI", task: Any) -> dict[str, Any]:
    result = app.state.task_history.read_content(task.result) if task.result is not None else None
    parent = (
        app.state.task_history.task_snapshot(task.owner.parent_handle)
        if task.owner.parent_handle
        else None
    )
    return {
        "task_id": task.handle,
        "parent_session_id": parent.owner.session_id if parent is not None else None,
        "child_session_id": task.owner.session_id,
        "status": task.status,
        "description": _summary_excerpt(
            task.description or "Description unavailable for this older task"
        ),
        "result_excerpt": _summary_excerpt(
            result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        ),
        "result_reference": task.result.model_dump(mode="json")
        if task.result is not None
        else None,
        "updated_at": task.updated_at,
        "provenance": {
            "source": "core_task_history",
            "bounded": True,
            "excerpt_char_limit": summary_excerpt_chars(),
        },
    }


def _resolve_file(
    app: "FastAPI",
    workspace_id: str,
    part: Part,
    *,
    enforce_revision: bool,
    session: _WorkspaceSession | None,
) -> tuple[Part, dict[str, Any]]:
    root = _workspace_root(app, workspace_id)
    file_id, locator = split_place(root, part.ref_id)
    _root, path = _contained_file(app, workspace_id, file_id)
    requested = part.revision
    try:
        stat_revision = _stat_revision(path)
        size = path.stat().st_size
        # Digesting pins content exactly but reads every byte; past the ceiling the
        # revision is the file's stat (mtime + size), and the record says so.
        by_stat = size > max_hashable_bytes()
        actual_sha = "" if by_stat else _sha256_file(path)
    except OSError as exc:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="workspace file could not be read",
            ref_kind="workspace_file",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
            recoverable=True,
            operation="read",
            original_error=type(exc).__name__,
        ) from exc
    actual_revision = stat_revision if by_stat else f"sha256:{actual_sha}"
    if enforce_revision and requested and requested not in {stat_revision, actual_revision}:
        raise _failure(
            status_code=409,
            error="context_ref_stale",
            message="workspace file changed after the reference was selected",
            ref_kind="workspace_file",
            ref_id=part.ref_id,
            recoverable=True,
            requested_revision=requested,
            actual_revision=actual_revision,
            actual_stat_revision=stat_revision,
        )
    media_type = _file_media_type(path)
    navigation = {"workspace_id": workspace_id, "path": file_id}
    delivery: dict[str, Any] = {
        "mode": "inline_text"
        if media_type.startswith("text/") and not locator
        else "workspace_path",
        "revision_basis": "stat" if by_stat else "sha256",
        "size_bytes": size,
        "workspace_path": file_id,
        "agent_host_path": str(path),
    }
    if actual_sha:
        delivery["sha256"] = actual_sha
    if locator:
        navigation["locator"] = delivery["locator"] = locator
        # Asked of the plugin once, as the message is accepted: delivery reads what was kept.
        delivery["described"] = (
            describe_place(app, workspace_id, session.id, path, part.ref_id, locator)
            if session is not None
            else _kept_delivery(part).get("described", "")
        )
    metadata = {
        "kind": "workspace_file",
        "ref_id": part.ref_id,
        "workspace_id": workspace_id,
        "requested_revision": requested,
        "resolved_revision": actual_revision,
        "media_type": media_type,
        "navigation": navigation,
        "delivery": delivery,
        "provenance": {"source": "workspace_file_repository", "path": file_id},
    }
    resolved = part.model_copy(
        update={
            "label": f"{path.name} › {locator}" if locator else path.name,
            "revision": actual_revision,
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    )
    return resolved, metadata


def _kept_delivery(part: Part) -> dict[str, Any]:
    """The delivery record admission wrote on ``part``."""

    kept = part.metadata.get("context_reference")
    delivery = kept.get("delivery") if isinstance(kept, dict) else None
    return dict(delivery) if isinstance(delivery, dict) else {}


def _resolve_plugin_item(
    app: "FastAPI", workspace_id: str, part: Part, session: _WorkspaceSession | None
) -> tuple[Part, dict[str, Any]]:
    """What a plugin says of the thing it named, asked once and kept with the message: the
    message stays deliverable when the plugin or the thing is gone."""

    if session is None:
        kept = part.metadata.get("context_reference")
        if not isinstance(kept, dict) or kept.get("ref_id") != part.ref_id:
            raise _failure(
                status_code=422,
                error="context_ref_invalid",
                message="the message holds no description of this reference",
                ref_kind=part.ref_kind,
                ref_id=part.ref_id,
            )
        return part, dict(kept)
    found = describe_item(app, workspace_id, session.id, part.ref_id)
    delivery: dict[str, Any] = {"mode": "described", "described": found.said.text}
    navigation = {
        "workspace_id": workspace_id,
        "mention": found.mention,
        "item": found.item,
        "group": found.group,
        "icon": found.icon,
    }
    if found.said.file:
        root, path = _contained_file(app, workspace_id, found.said.file)
        navigation["path"] = delivery["workspace_path"] = path.relative_to(root).as_posix()
        delivery["agent_host_path"] = str(path)
    metadata = {
        "kind": PLUGIN_ITEM,
        "ref_id": part.ref_id,
        "workspace_id": workspace_id,
        "requested_revision": "",
        "resolved_revision": "",
        "media_type": "text/plain",
        "navigation": navigation,
        "delivery": delivery,
        "provenance": {"source": "plugin", "plugin": found.plugin, "title": found.plugin_title},
    }
    return part.model_copy(
        update={
            "label": found.said.title or found.item,
            "revision": "",
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    ), metadata


def _artifact_path(app: "FastAPI", record: Any, version: Any) -> Path | None:
    root = _workspace_root(app, record.workspace_id)
    owned = resolve_owned_artifact_path(app, version, workspace_root=root)
    if owned is not None and owned.is_file():
        return owned
    if not version.path:
        return None
    candidate = Path(version.path).expanduser().resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _resolve_artifact(app: "FastAPI", workspace_id: str, part: Part) -> tuple[Part, dict[str, Any]]:
    found = get_registry(app).get_by_artifact_id(part.ref_id)
    if found is None:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="artifact reference is missing or inaccessible",
            ref_kind="artifact",
            ref_id=part.ref_id,
            recoverable=True,
        )
    record, version = found
    if record.workspace_id != workspace_id:
        raise _failure(
            status_code=403,
            error="context_ref_inaccessible",
            message="artifact does not belong to the active workspace",
            ref_kind="artifact",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
        )
    actual_revision = f"v{version.version}"
    if not part.revision:
        raise _failure(
            status_code=400,
            error="context_ref_revision_required",
            message="artifact references must pin an immutable revision",
            ref_kind="artifact",
            ref_id=part.ref_id,
            recoverable=True,
            actual_revision=actual_revision,
        )
    if part.revision != actual_revision:
        raise _failure(
            status_code=409,
            error="context_ref_stale",
            message="artifact reference revision does not match its immutable version",
            ref_kind="artifact",
            ref_id=part.ref_id,
            recoverable=True,
            requested_revision=part.revision,
            actual_revision=actual_revision,
        )
    path = _artifact_path(app, record, version)
    try:
        actual_sha = _sha256_file(path) if path is not None else ""
    except OSError as exc:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="artifact bytes could not be read",
            ref_kind="artifact",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
            recoverable=True,
            operation="read",
            original_error=type(exc).__name__,
        ) from exc
    recorded_sha = str(version.sha256 or "")
    if actual_sha and recorded_sha and actual_sha != recorded_sha:
        raise _failure(
            status_code=409,
            error="context_ref_stale",
            message="artifact bytes no longer match the pinned revision",
            ref_kind="artifact",
            ref_id=part.ref_id,
            recoverable=True,
            requested_revision=actual_revision,
            recorded_sha256=recorded_sha,
            actual_sha256=actual_sha,
        )
    media_type = mime_for(
        version, record.name, source=path, app=app, workspace_id=record.workspace_id
    )
    metadata = {
        "kind": "artifact",
        "ref_id": part.ref_id,
        "workspace_id": workspace_id,
        "requested_revision": part.revision,
        "resolved_revision": actual_revision,
        "media_type": media_type,
        "navigation": {
            "workspace_id": workspace_id,
            "artifact_id": version.artifact_id,
        },
        "delivery": {
            "mode": "inline_text" if media_type.startswith("text/") and path else "metadata",
            "sha256": actual_sha or recorded_sha,
            "size_bytes": version.size_bytes,
        },
        "provenance": {
            "source": "artifact_registry",
            "artifact_id": version.artifact_id,
            "name": record.name,
            "version": version.version,
            "custody": version.custody.value,
            "producer": dict(version.producer or {}),
        },
    }
    resolved = part.model_copy(
        update={
            "label": record.name,
            "revision": actual_revision,
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    )
    return resolved, metadata


def _resolve_session(app: "FastAPI", workspace_id: str, part: Part) -> tuple[Part, dict[str, Any]]:
    target = app.state.sessions.get(part.ref_id)
    if target is None or target.workspace_id != workspace_id:
        raise _failure(
            status_code=403 if target is not None else 404,
            error="context_ref_inaccessible",
            message="session reference is missing or outside the active workspace",
            ref_kind="session",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
        )
    summary = _session_summary(app, target)
    metadata = {
        "kind": "session",
        "ref_id": target.id,
        "workspace_id": workspace_id,
        "requested_revision": part.revision,
        "resolved_revision": target.updated_at,
        "media_type": "application/vnd.clio.session-summary+json",
        "navigation": {"workspace_id": workspace_id, "session_id": target.id},
        "delivery": {"mode": "bounded_summary", "summary": summary},
        "provenance": summary["provenance"],
    }
    resolved = part.model_copy(
        update={
            "label": target.title or target.id,
            "revision": target.updated_at,
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    )
    return resolved, metadata


def _resolve_agent_run(
    app: "FastAPI", workspace_id: str, part: Part
) -> tuple[Part, dict[str, Any]]:
    """Resolve a human-selected historical assignment without retargeting its handle."""
    from clio_agent.gact.task_access import TaskAccess, TaskCaller

    try:
        task = TaskAccess(
            app.state.task_history, TaskCaller("", app.state.human_principal, human_action=True)
        ).require(part.ref_id, "read")
        owner = app.state.sessions.get(task.owner.session_id)
        if (
            task.kind not in {"Session", "Subagent"}
            or owner is None
            or owner.workspace_id != workspace_id
        ):
            raise ValueError("Assignment unavailable")
    except ValueError as error:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="agent run reference is missing or outside the active workspace",
            ref_kind="agent_run",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
        ) from error
    summary = _agent_run_summary(app, task)
    metadata = {
        "kind": "agent_run",
        "ref_id": task.handle,
        "workspace_id": workspace_id,
        "requested_revision": part.revision,
        "resolved_revision": task.updated_at,
        "media_type": "application/vnd.clio.agent-run-summary+json",
        "navigation": {
            "workspace_id": workspace_id,
            "task_id": task.handle,
            "session_id": task.owner.session_id,
        },
        "delivery": {"mode": "task_summary", "summary": summary},
        "provenance": summary["provenance"],
    }
    return part.model_copy(
        update={
            "ref_id": task.handle,
            "label": task.label,
            "revision": task.updated_at,
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    ), metadata


def _resolve_evidence_snapshot(
    app: "FastAPI",
    workspace_id: str,
    part: Part,
    *,
    enforce_revision: bool,
) -> tuple[Part, dict[str, Any]]:
    from clio_agent.gact.context_reference_evidence import (  # noqa: PLC0415
        find_evidence_reference_snapshot,
    )

    found = find_evidence_reference_snapshot(app, workspace_id, part.ref_kind, part.ref_id)
    if found is None:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="evidence reference is missing or outside the active workspace",
            ref_kind=part.ref_kind,
            ref_id=part.ref_id,
            workspace_id=workspace_id,
            recoverable=True,
        )
    reference, payload = found
    actual_revision = str(reference["revision"])
    if not part.revision:
        raise _failure(
            status_code=400,
            error="context_ref_revision_required",
            message="evidence references must pin the selected snapshot revision",
            ref_kind=part.ref_kind,
            ref_id=part.ref_id,
            recoverable=True,
            actual_revision=actual_revision,
        )
    if enforce_revision and part.revision != actual_revision:
        raise _failure(
            status_code=409,
            error="context_ref_stale",
            message="evidence changed after the reference was selected",
            ref_kind=part.ref_kind,
            ref_id=part.ref_id,
            recoverable=True,
            requested_revision=part.revision,
            actual_revision=actual_revision,
        )
    summary = {
        "kind": part.ref_kind,
        "id": part.ref_id,
        "label": reference["label"],
        "detail": reference["detail"],
        "snapshot": payload,
    }
    metadata = {
        "kind": part.ref_kind,
        "ref_id": part.ref_id,
        "workspace_id": workspace_id,
        "requested_revision": part.revision,
        "resolved_revision": actual_revision,
        "media_type": reference["media_type"],
        "navigation": reference["navigation"],
        "delivery": {"mode": "bounded_summary", "summary": summary},
        "provenance": {
            "source": "session_evidence_repository",
            "session_id": reference["navigation"].get("session_id", ""),
        },
    }
    resolved = part.model_copy(
        update={
            "label": str(reference["label"]),
            "revision": actual_revision,
            "metadata": {**dict(part.metadata), "context_reference": metadata},
        }
    )
    return resolved, metadata


def resource_part_from_reference(app: "FastAPI", workspace_id: str, part: Part) -> Part:
    """Turn a ``context_ref{ref_kind: resource}`` handle into a ``resource_ref`` part.

    ``resource`` is a SEARCHABLE kind (the picker lists uploaded sources) but not a
    context-reference kind, so picking a resource row used to 400 with
    ``context_ref_kind_invalid`` -- a row the server offered and then refused. It
    is not a new attachment mechanism either: the composer already delivers an
    uploaded source as a ``resource_ref`` part with its own custody, revision and
    per-model delivery planning. So admission MAPS the picked handle onto that
    existing part type, revision-checked against the custody record, and the rest
    of the pipeline is unchanged.
    """

    store = getattr(app.state, "resource_store", None)
    record = store.get(workspace_id, part.ref_id) if store is not None else None
    if record is None:
        raise _failure(
            status_code=404,
            error="context_ref_inaccessible",
            message="resource reference is missing or outside the active workspace",
            ref_kind="resource",
            ref_id=part.ref_id,
            workspace_id=workspace_id,
            recoverable=True,
        )
    actual_revision = str(record.revision)
    if part.revision and part.revision != actual_revision:
        raise _failure(
            status_code=409,
            error="context_ref_stale",
            message="resource reference does not name the current immutable revision",
            ref_kind="resource",
            ref_id=part.ref_id,
            recoverable=True,
            requested_revision=part.revision,
            actual_revision=actual_revision,
        )
    if record.state != "ready":
        # The same gate the ``resource_ref`` admission path applies. Checking it
        # HERE (not only downstream) keeps both acceptance doors identical: the
        # off-loop-prepared path re-runs the resource loop over the mapped part,
        # the fully synchronous one does not.
        raise _failure(
            status_code=409,
            error="resource_not_ready",
            message="resource must finish upload and validation before submission",
            ref_kind="resource",
            ref_id=part.ref_id,
            recoverable=True,
            state=record.state,
        )
    return Part(
        type="resource_ref",
        id=part.id,
        resource_id=record.id,
        resource_revision=actual_revision,
        name=record.name,
        media_type=record.detected_mime,
        metadata={
            **dict(part.metadata),
            "picked_as": {"ref_kind": "resource", "ref_id": part.ref_id},
        },
    )


def _resolve_part_sync(
    app: "FastAPI",
    workspace_id: str,
    part: Part,
    *,
    enforce_revision: bool,
    session: _WorkspaceSession | None = None,
) -> tuple[Part, dict[str, Any]]:
    """One reference, checked against the store it is in.

    ``session`` is the conversation a message is being accepted in. Without it the message was
    accepted before, and what a plugin said of the reference then is read from it.
    """

    if part.ref_kind not in CONTEXT_REFERENCE_KINDS:
        raise _failure(
            status_code=400,
            error="context_ref_kind_invalid",
            message=f"unsupported context reference kind: {part.ref_kind or '<empty>'}",
            ref_kind=part.ref_kind,
            ref_id=part.ref_id,
            recoverable=True,
            allowed_kinds=sorted(CONTEXT_REFERENCE_KINDS),
        )
    if not part.ref_id:
        raise _failure(
            status_code=400,
            error="context_ref_invalid",
            message="context_ref requires ref_id; labels are display-only",
            ref_kind=part.ref_kind,
            ref_id=part.ref_id,
            recoverable=True,
        )
    if part.ref_kind == "workspace_file":
        return _resolve_file(
            app, workspace_id, part, enforce_revision=enforce_revision, session=session
        )
    if part.ref_kind == PLUGIN_ITEM:
        return _resolve_plugin_item(app, workspace_id, part, session)
    if part.ref_kind == "artifact":
        return _resolve_artifact(app, workspace_id, part)
    if part.ref_kind == "session":
        return _resolve_session(app, workspace_id, part)
    if part.ref_kind == "agent_run":
        return _resolve_agent_run(app, workspace_id, part)
    return _resolve_evidence_snapshot(app, workspace_id, part, enforce_revision=enforce_revision)


def authorize_context_reference_parts_sync(
    app: "FastAPI", session: _WorkspaceSession, parts: Iterable[Part]
) -> list[Part]:
    """Synchronously authorize and canonicalize every ``context_ref`` before persistence."""

    resolved: list[Part] = []
    for part in parts:
        if part.type != "context_ref":
            resolved.append(part)
            continue
        try:
            if part.ref_kind == "resource":
                resolved.append(resource_part_from_reference(app, session.workspace_id, part))
                continue
            canonical, _metadata = _resolve_part_sync(
                app,
                session.workspace_id,
                part,
                enforce_revision=True,
                session=session,
            )
        except ContextReferenceError as exc:
            raise exc.http_exception() from exc
        resolved.append(canonical)
    return resolved


async def authorize_context_reference_parts(
    app: "FastAPI", session: _WorkspaceSession, parts: Iterable[Part]
) -> list[Part]:
    """Authorize references off the event loop using the synchronous admission seam."""

    return await app.state.task_history.io.run(
        authorize_context_reference_parts_sync, app, session, list(parts)
    )


__all__ = [
    "CONTEXT_REFERENCE_CAPABILITY",
    "CONTEXT_REFERENCE_KINDS",
    "REFERENCE_SEARCH_KINDS",
    "SUMMARY_REFERENCE_KINDS",
    "ContextReferenceError",
    "authorize_context_reference_parts",
    "authorize_context_reference_parts_sync",
    "max_hashable_bytes",
    "resource_part_from_reference",
    "summary_excerpt_chars",
    "summary_message_limit",
]
