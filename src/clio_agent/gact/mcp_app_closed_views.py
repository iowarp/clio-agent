"""Kept frames and typed closed-view records for MCP Apps and service-backed files.

When a live MCP App view or service-backed file ends (its compute allocation or run
finishes, its server stops, it is replaced, it expires, or the user closes it), CLIO
retains:

1. Rendered frames in session-owned storage under ``<sessions_dir>/mcp-app-frames/``
   with a bounded per-view cap (oldest dropped first), plus a copy of ``image/*``
   responses proxied through the view's service route so service-served images remain
   readable after the service disconnects.
2. A typed ``ClosedViewRecord`` persisted in ``session.metadata["mcp_app_closed_views"]``
   carrying the service name, site, data path(s), run id, closed reason, human message,
   closed timestamp, and frame descriptors.

Every view-scoped route remains capability-bound to ``data_ref`` (stored only as a
SHA-256 digest in metadata): a wrong ``data_ref`` still receives a plain ``not_found``.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import secrets
import shutil
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from clio_agent import paths
from clio_agent.gact.mcp_app_view_provenance import (
    dedupe_paths as _dedupe,
)
from clio_agent.gact.mcp_app_view_provenance import (
    dedupe_supporting_files as _dedupe_supporting_files,
)
from clio_agent.gact.mcp_app_view_provenance import (
    extract_view_inputs as _extract_view_inputs,
)

logger = logging.getLogger(__name__)

CLOSED_VIEWS_METADATA_KEY = "mcp_app_closed_views"
MAX_CLOSED_VIEWS_PER_SESSION = 64
DEFAULT_MAX_FRAMES_PER_VIEW = 24
MAX_FRAME_BYTES = 8 * 1024 * 1024

_SAFE_SEGMENT = re.compile(r"[^A-Za-z0-9._-]+")
_ALLOWED_IMAGE_TYPES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
}
_LOCAL_CLOSED_MESSAGES: dict[str, tuple[str, str]] = {
    "run_ended": (
        "mcp_app_run_ended",
        "The run finished, so this {service} view has ended.",
    ),
    "server_stopped": (
        "mcp_app_server_stopped",
        "The {service} server stopped, so this view is no longer live. Relaunch it to start it again.",
    ),
    "replaced": (
        "mcp_app_replaced",
        "This {service} view was replaced by a newer view.",
    ),
    "expired": (
        "mcp_app_expired",
        "This {service} view expired after being idle. Relaunch it to start it again.",
    ),
    "closed": (
        "mcp_app_closed",
        "This {service} view was closed. Relaunch it to start it again.",
    ),
}
_RUN_ENDED_LAST_FRAME_MESSAGE = "The run finished; this is its last frame."
_COMPUTE_DISCONNECT_MESSAGE = (
    "Compute is only allocated for certain periods of time; this {service} view "
    "disconnected when its resources were freed."
)


def max_frames_per_view() -> int:
    raw = os.environ.get("CLIO_MCP_APP_MAX_KEPT_FRAMES", "").strip()
    if raw:
        try:
            parsed = int(raw)
            if parsed >= 1:
                return min(parsed, 256)
        except ValueError:
            pass
    return DEFAULT_MAX_FRAMES_PER_VIEW


def _digest(data_ref: str) -> str:
    return hashlib.sha256(data_ref.encode("utf-8")).hexdigest()


def _safe_segment(value: str) -> str:
    cleaned = _SAFE_SEGMENT.sub("_", value.strip())
    return cleaned[:120] or "unknown"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_image_mime_type(raw: str | None) -> str | None:
    if not raw:
        return None
    base = raw.split(";", 1)[0].strip().lower()
    if base == "image/jpg":
        return "image/jpeg"
    return base if base in _ALLOWED_IMAGE_TYPES else None


_normalize_mime_type = normalize_image_mime_type


def _normalize_service_path(path: str | None) -> str | None:
    if not path:
        return None
    parsed = urlsplit(path)
    norm = parsed.path or "/"
    if not norm.startswith("/"):
        norm = "/" + norm
    return f"{norm}?{parsed.query}" if parsed.query else norm


def _frames_root(app: Any) -> Path:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    sessions_path = getattr(sessions, "_path", None)
    if isinstance(sessions_path, Path):
        return sessions_path.parent / "mcp-app-frames"
    return paths.user_data_dir() / "mcp-app-frames"


def _session_frames_dir(app: Any, sid: str) -> Path:
    return _frames_root(app) / _safe_segment(sid)


def _view_frames_dir(app: Any, sid: str, app_id: str) -> Path:
    return _session_frames_dir(app, sid) / _safe_segment(app_id)


def _live_frame_buckets(app: Any) -> dict[tuple[str, str], dict[str, Any]]:
    state = getattr(app, "state", None)
    if state is None:
        return {}
    buckets = getattr(state, "mcp_app_live_frames", None)
    if not isinstance(buckets, dict):
        buckets = {}
        state.mcp_app_live_frames = buckets
    return buckets


def _live_bucket(app: Any, sid: str, app_id: str) -> dict[str, Any]:
    buckets = _live_frame_buckets(app)
    key = (sid, app_id)
    bucket = buckets.get(key)
    if not isinstance(bucket, dict):
        bucket = {
            "frames": [],
            "next_index": 1,
            "frames_dropped": 0,
            "service_files": {},
        }
        buckets[key] = bucket
    return bucket


def _frame_url(
    sid: str,
    app_id: str,
    frame_id: str,
    data_ref: str | None,
    *,
    session_reference: bool = False,
) -> str:
    if session_reference:
        return (
            f"/v1/sessions/{quote(sid, safe='')}/references/closed-frames/"
            f"{quote(app_id, safe='')}/{quote(frame_id, safe='')}"
        )
    base = (
        f"/v1/sessions/{quote(sid, safe='')}/mcp-apps/"
        f"{quote(app_id, safe='')}/frames/{quote(frame_id, safe='')}"
    )
    if data_ref:
        return f"{base}?{urlencode({'data_ref': data_ref})}"
    return base


def _wire_frame(
    sid: str,
    app_id: str,
    entry: Mapping[str, Any],
    data_ref: str | None,
    *,
    session_reference: bool = False,
) -> dict[str, Any]:
    frame_id = str(entry.get("frame_id") or "")
    out: dict[str, Any] = {
        "frame_id": frame_id,
        "index": int(entry.get("index") or 0),
        "captured_at": str(entry.get("captured_at") or ""),
        "mime_type": str(entry.get("mime_type") or "image/png"),
        "width": entry.get("width") if isinstance(entry.get("width"), int) else None,
        "height": entry.get("height") if isinstance(entry.get("height"), int) else None,
        "bytes": int(entry.get("bytes") or 0),
        "source": str(entry.get("source") or "surface"),
        "url": _frame_url(sid, app_id, frame_id, data_ref, session_reference=session_reference),
    }
    return out


def _image_dimensions(data: bytes, mime_type: str) -> tuple[int | None, int | None]:
    """Read pixel dimensions from PNG/GIF/JPEG headers without extra dependencies."""
    if mime_type == "image/png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return (
            int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"),
        )
    if mime_type == "image/gif" and len(data) >= 10 and data[:6] in {b"GIF87a", b"GIF89a"}:
        return (
            int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"),
        )
    return (None, None)


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.debug("mcp_app_frame_unlink_failed path=%s", path, exc_info=True)


def _prune_bucket_locked(
    bucket: dict[str, Any],
    view_dir: Path,
    cap: int,
) -> None:
    frames: list[dict[str, Any]] = bucket["frames"]
    service_files: dict[str, str] = bucket["service_files"]
    while len(frames) > cap:
        evicted = frames.pop(0)
        bucket["frames_dropped"] = int(bucket.get("frames_dropped") or 0) + 1
        evicted_id = str(evicted.get("frame_id") or "")
        filename = str(evicted.get("filename") or "")
        if filename:
            _unlink_quiet(view_dir / filename)
        stale_paths = [k for k, v in service_files.items() if v == evicted_id]
        for key in stale_paths:
            service_files.pop(key, None)


def _store_frame_in_bucket(
    bucket: dict[str, Any],
    view_dir: Path,
    sid: str,
    app_id: str,
    *,
    data: bytes,
    sha: str,
    mime_type: str,
    ext: str,
    source: str,
    width: Any,
    height: Any,
    service_path: str | None,
    cap: int,
) -> tuple[dict[str, Any] | None, bool]:
    frames: list[dict[str, Any]] = bucket.setdefault("frames", [])
    service_files: dict[str, str] = bucket.setdefault("service_files", {})
    if frames and frames[-1].get("sha256") == sha:
        changed = False
        if service_path and service_files.get(service_path) != str(frames[-1]["frame_id"]):
            service_files[service_path] = str(frames[-1]["frame_id"])
            changed = True
        return frames[-1], changed

    w_int = width if isinstance(width, int) and width > 0 else None
    h_int = height if isinstance(height, int) and height > 0 else None
    if w_int is None or h_int is None:
        det_w, det_h = _image_dimensions(data, mime_type)
        w_int = w_int or det_w
        h_int = h_int or det_h

    index = int(bucket.get("next_index") or 0) or (
        max((int(f.get("index") or 0) for f in frames), default=0) + 1
    )
    bucket["next_index"] = index + 1
    frame_id = f"frame_{index:04d}_{sha[:8]}"
    filename = f"{frame_id}{ext}"
    try:
        view_dir.mkdir(parents=True, exist_ok=True)
        (view_dir / filename).write_bytes(data)
    except OSError:
        logger.warning("mcp_app_frame_write_failed sid=%s app_id=%s", sid, app_id, exc_info=True)
        return None, False

    entry: dict[str, Any] = {
        "frame_id": frame_id,
        "index": index,
        "captured_at": _now_iso(),
        "mime_type": mime_type,
        "width": w_int,
        "height": h_int,
        "bytes": len(data),
        "source": source,
        "filename": filename,
        "sha256": sha,
    }
    frames.append(entry)
    if service_path:
        service_files[service_path] = frame_id
    _prune_bucket_locked(bucket, view_dir, cap)
    return entry, True


def save_view_frame(
    app: Any,
    sid: str,
    app_id: str,
    *,
    data: bytes,
    mime_type: str,
    source: str,
    width: Any = None,
    height: Any = None,
    service_path: str | None = None,
    data_ref: str | None = None,
) -> dict[str, Any] | None:
    """Persist one rendered frame for ``(sid, app_id)`` inside session storage.

    Drops the oldest frame when the per-view cap is exceeded and deduplicates
    identical consecutive frames. Returns the wire frame descriptor, or ``None``
    when the payload is empty, too large, or not a supported image type.
    """
    norm_mime = _normalize_mime_type(mime_type)
    if norm_mime is None or not data or len(data) > MAX_FRAME_BYTES:
        return None
    ext = _ALLOWED_IMAGE_TYPES[norm_mime]
    sha = hashlib.sha256(data).hexdigest()
    norm_service_path = _normalize_service_path(service_path)
    cap = max_frames_per_view()
    view_dir = _view_frames_dir(app, sid, app_id)

    stored_closed = _load_closed_record_raw(app, sid, app_id)
    is_closed = stored_closed is not None and not _is_live_view(app, sid, app_id)
    target_bucket = (
        stored_closed if is_closed and stored_closed is not None else _live_bucket(app, sid, app_id)
    )
    entry, changed = _store_frame_in_bucket(
        target_bucket,
        view_dir,
        sid,
        app_id,
        data=data,
        sha=sha,
        mime_type=norm_mime,
        ext=ext,
        source=source,
        width=width,
        height=height,
        service_path=norm_service_path,
        cap=cap,
    )
    if entry is None:
        return None
    if is_closed and changed and stored_closed is not None:
        stored_closed["frames_cap"] = cap
        _save_closed_record_raw(app, sid, app_id, stored_closed)
    return _wire_frame(sid, app_id, entry, data_ref)


def capture_image_blocks(
    app: Any,
    sid: str,
    app_id: str,
    content: Any,
    *,
    source: str = "tool_result",
) -> None:
    """Capture any MCP ``image`` content blocks from a tool result as kept frames."""
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, Mapping) or block.get("type") != "image":
            continue
        raw_b64 = block.get("data")
        mime = block.get("mimeType") or block.get("mime_type") or "image/png"
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            continue
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (ValueError, TypeError):
            continue
        save_view_frame(app, sid, app_id, data=raw, mime_type=str(mime), source=source)


def _app_registry(app: Any) -> Any:
    return getattr(getattr(app, "state", None), "mcp_app_registry", None)


def _is_live_view(app: Any, sid: str, app_id: str) -> bool:
    registry = _app_registry(app)
    if registry is None:
        return False
    return registry.peek(sid, app_id) is not None


def _extract_data_paths(mapping: Any, out: list[str]) -> None:
    primary: list[str] = []
    supporting: list[dict[str, str]] = []
    details: dict[str, str] = {}
    _extract_view_inputs(
        mapping,
        primary_out=primary,
        supporting_out=supporting,
        details_out=details,
    )
    out.extend(primary or [item["path"] for item in supporting])


def _collect_view_provenance(
    app: Any, record: Any
) -> tuple[str, str | None, str | None, list[str], list[dict[str, str]], dict[str, str], str]:
    """Gather ``(service_name, site, run_id, data_paths, supporting_files, view_details, label)``."""
    from clio_agent.gact.mcp_app_calls import saved_call  # noqa: PLC0415
    from clio_agent.gact.mcp_app_link import served_operations  # noqa: PLC0415

    sid = str(getattr(record, "session_id", "") or "")
    app_id = str(getattr(record, "app_instance_id", "") or "")
    service_name = str(
        getattr(record, "source_namespace", None)
        or getattr(record, "source_server", None)
        or getattr(record, "tool_name", "app")
    )
    tool_name = str(getattr(record, "tool_name", "") or "")

    site: str | None = None
    run_id: str | None = None
    primary_paths: list[str] = []
    raw_supporting: list[dict[str, str]] = []
    view_details: dict[str, str] = {}
    label = ""

    saved = saved_call(app, sid, app_id)
    if isinstance(saved, Mapping):
        label = str(saved.get("label") or "").strip()

    served = served_operations(app, record)
    if served:
        first = served[0]
        if isinstance(first, Mapping):
            op = str(first.get("operation") or "").strip()
            if op:
                run_id = op
            s_val = str(first.get("site") or "").strip()
            if s_val:
                site = s_val

    run_views = getattr(getattr(app, "state", None), "relay_run_views", None)
    if run_views is not None:
        entries = getattr(run_views, "_entries", None)
        if isinstance(entries, Mapping):
            for entry in entries.values():
                if getattr(entry, "session_id", None) != sid:
                    continue
                if getattr(entry, "app_instance_id", None) != app_id and (
                    run_id is None or getattr(entry, "operation_id", None) != run_id
                ):
                    continue
                if run_id is None and getattr(entry, "operation_id", None):
                    run_id = str(entry.operation_id)
                if site is None:
                    raw_site = getattr(entry, "site_label", None) or getattr(entry, "site", None)
                    if raw_site:
                        site = str(raw_site)
                if not label and getattr(entry, "label", None):
                    label = str(entry.label)
                descriptor = getattr(entry, "descriptor", None)
                _extract_view_inputs(
                    descriptor,
                    primary_out=primary_paths,
                    supporting_out=raw_supporting,
                    details_out=view_details,
                )
                break

    for source in (
        getattr(record, "tool_input", None),
        getattr(record, "reopen_arguments", None),
        saved.get("arguments") if isinstance(saved, Mapping) else None,
    ):
        _extract_view_inputs(
            source,
            primary_out=primary_paths,
            supporting_out=raw_supporting,
            details_out=view_details,
        )

    data_paths = _dedupe(primary_paths)
    supporting_files = _dedupe_supporting_files(raw_supporting, exclude=set(data_paths))
    if not data_paths and supporting_files:
        data_paths = [item["path"] for item in supporting_files]
        supporting_files = []

    if not label:
        label = str(getattr(record, "title", "") or "").strip() or service_name or tool_name

    return service_name, site, run_id, data_paths, supporting_files, view_details, label


def _closed_message(
    reason: str,
    service_name: str,
    *,
    site: str | None,
    run_id: str | None,
    has_frames: bool = False,
) -> tuple[str, str]:
    code, template = _LOCAL_CLOSED_MESSAGES.get(
        reason,
        (
            "mcp_app_closed",
            f"This {{service}} view is no longer live ({reason}). Relaunch it to start it again.",
        ),
    )
    if reason == "run_ended":
        if has_frames:
            return code, _RUN_ENDED_LAST_FRAME_MESSAGE
        return code, template.format(service=service_name)
    if reason == "server_stopped" and (site or run_id):
        return code, _COMPUTE_DISCONNECT_MESSAGE.format(service=service_name)
    return code, template.format(service=service_name)


def _session_closed_map(app: Any, sid: str) -> dict[str, dict[str, Any]] | None:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return None
    session = sessions.get(sid)
    if session is None:
        return None
    raw = session.metadata.get(CLOSED_VIEWS_METADATA_KEY)
    if isinstance(raw, dict):
        return raw
    return {}


def _load_closed_record_raw(app: Any, sid: str, app_id: str) -> dict[str, Any] | None:
    closed_map = _session_closed_map(app, sid)
    if closed_map is None:
        return None
    entry = closed_map.get(app_id)
    return dict(entry) if isinstance(entry, Mapping) else None


def _save_closed_record_raw(app: Any, sid: str, app_id: str, stored: dict[str, Any]) -> None:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return
    session = sessions.get(sid)
    if session is None:
        return
    raw = session.metadata.get(CLOSED_VIEWS_METADATA_KEY)
    closed_map: dict[str, dict[str, Any]] = dict(raw) if isinstance(raw, Mapping) else {}
    closed_map[app_id] = stored
    while len(closed_map) > MAX_CLOSED_VIEWS_PER_SESSION:
        oldest_id = next(iter(closed_map))
        if oldest_id == app_id:
            break
        closed_map.pop(oldest_id, None)
        shutil.rmtree(_view_frames_dir(app, sid, oldest_id), ignore_errors=True)
    sessions.update(sid, metadata_patch={CLOSED_VIEWS_METADATA_KEY: closed_map})


def _wire_closed_view(
    sid: str,
    stored: Mapping[str, Any],
    *,
    data_ref: str | None,
    session_reference: bool = False,
) -> dict[str, Any]:
    app_id = str(stored.get("app_instance_id") or "")
    raw_frames = stored.get("frames")
    frames = [
        _wire_frame(sid, app_id, f, data_ref, session_reference=session_reference)
        for f in (raw_frames if isinstance(raw_frames, list) else [])
        if isinstance(f, Mapping)
    ]
    reason = str(stored.get("reason") or "closed")
    raw_supporting = stored.get("supporting_files")
    supporting_files = [
        {
            "path": str(item.get("path") or ""),
            "label": str(item.get("label") or ""),
        }
        for item in (raw_supporting if isinstance(raw_supporting, list) else [])
        if isinstance(item, Mapping) and str(item.get("path") or "").strip()
    ]
    raw_details = stored.get("view_details")
    view_details = (
        {
            str(k): str(v)
            for k, v in raw_details.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }
        if isinstance(raw_details, Mapping)
        else {}
    )
    return {
        "app_instance_id": app_id,
        "service_name": str(stored.get("service_name") or ""),
        "tool_name": str(stored.get("tool_name") or ""),
        "label": str(stored.get("label") or ""),
        "site": stored.get("site"),
        "data_paths": list(stored.get("data_paths") or []),
        "supporting_files": supporting_files,
        "view_details": view_details,
        "run_id": stored.get("run_id"),
        "reason": reason,
        "reason_code": str(stored.get("reason_code") or "mcp_app_closed"),
        "message": str(stored.get("message") or ""),
        "can_reopen": reason != "run_ended",
        "closed_at": str(stored.get("closed_at") or ""),
        "frames": frames,
        "last_frame": frames[-1] if frames else None,
        "frames_cap": int(stored.get("frames_cap") or max_frames_per_view()),
        "frames_dropped": int(stored.get("frames_dropped") or 0),
    }


def record_closed_view(app: Any, record: Any, reason: str) -> dict[str, Any] | None:
    """Persist a typed ``ClosedViewRecord`` for ``record`` and return its wire form."""
    sid = str(getattr(record, "session_id", "") or "")
    app_id = str(getattr(record, "app_instance_id", "") or "")
    data_ref = str(getattr(record, "data_ref", "") or "")
    if not (sid and app_id and data_ref):
        return None

    (
        service_name,
        site,
        run_id,
        data_paths,
        supporting_files,
        view_details,
        label,
    ) = _collect_view_provenance(app, record)
    cap = max_frames_per_view()
    bucket = _live_frame_buckets(app).pop((sid, app_id), None)
    frames = list(bucket.get("frames") or []) if isinstance(bucket, Mapping) else []
    frames_dropped = int(bucket.get("frames_dropped") or 0) if isinstance(bucket, Mapping) else 0
    service_files = dict(bucket.get("service_files") or {}) if isinstance(bucket, Mapping) else {}
    reason_code, message = _closed_message(
        reason, service_name, site=site, run_id=run_id, has_frames=bool(frames)
    )

    stored: dict[str, Any] = {
        "app_instance_id": app_id,
        "data_ref_sha256": _digest(data_ref),
        "service_name": service_name,
        "tool_name": str(getattr(record, "tool_name", "") or ""),
        "label": label,
        "site": site,
        "data_paths": data_paths,
        "supporting_files": supporting_files,
        "view_details": view_details,
        "run_id": run_id,
        "reason": reason,
        "reason_code": reason_code,
        "message": message,
        "closed_at": _now_iso(),
        "frames": frames,
        "frames_cap": cap,
        "frames_dropped": frames_dropped,
        "service_files": service_files,
    }
    _save_closed_record_raw(app, sid, app_id, stored)
    return _wire_closed_view(sid, stored, data_ref=data_ref)


def get_closed_view(app: Any, sid: str, app_id: str, data_ref: str) -> dict[str, Any] | None:
    """Return the persisted ``ClosedViewRecord`` when ``data_ref`` matches its digest."""
    stored = _load_closed_record_raw(app, sid, app_id)
    if stored is None:
        return None
    expected = str(stored.get("data_ref_sha256") or "")
    if not expected or not secrets.compare_digest(expected, _digest(data_ref)):
        return None
    return _wire_closed_view(sid, stored, data_ref=data_ref)


def closed_view_for_reference(app: Any, sid: str, uri: str) -> dict[str, Any] | None:
    """Match a missing reference URI to a closed view in ``sid`` without leaking ``data_ref``."""
    closed_map = _session_closed_map(app, sid)
    if not closed_map:
        return None
    needle = uri.strip()
    if not needle:
        return None
    for stored in reversed(list(closed_map.values())):
        if not isinstance(stored, Mapping):
            continue
        app_id = str(stored.get("app_instance_id") or "")
        run_id = str(stored.get("run_id") or "")
        data_paths = [str(p) for p in (stored.get("data_paths") or []) if isinstance(p, str)]
        supporting_paths = [
            str(item.get("path") or "")
            for item in (stored.get("supporting_files") or [])
            if isinstance(item, Mapping) and isinstance(item.get("path"), str)
        ]
        all_paths = [*data_paths, *supporting_paths]
        if needle == app_id or (run_id and needle == run_id) or needle in all_paths:
            return _wire_closed_view(sid, stored, data_ref=None, session_reference=True)
        if any(needle.endswith(f"/{Path(p).name}") or p.endswith(needle) for p in all_paths if p):
            return _wire_closed_view(sid, stored, data_ref=None, session_reference=True)
    return None


def _resolve_entry_file(
    app: Any, sid: str, app_id: str, frames: list[Any], frame_id: str
) -> tuple[Path, str] | None:
    entry = _find_frame_entry(frames, frame_id)
    if entry is None:
        return None
    filename = str(entry.get("filename") or "")
    if not filename or "/" in filename or "\\" in filename:
        return None
    target = _view_frames_dir(app, sid, app_id) / filename
    if not target.is_file():
        return None
    return target, str(entry.get("mime_type") or "image/png")


def read_closed_view_frame_for_session(
    app: Any, sid: str, app_id: str, frame_id: str
) -> tuple[Path, str] | None:
    """Read a kept frame of an already-closed view for an authenticated viewer of ``sid``."""
    stored = _load_closed_record_raw(app, sid, app_id)
    if stored is None:
        return None
    return _resolve_entry_file(app, sid, app_id, list(stored.get("frames") or []), frame_id)


def _find_frame_entry(frames: list[Any], frame_id: str) -> Mapping[str, Any] | None:
    for entry in frames:
        if isinstance(entry, Mapping) and str(entry.get("frame_id") or "") == frame_id:
            return entry
    return None


def _authorized_view_state(
    app: Any, sid: str, app_id: str, data_ref: str
) -> tuple[list[Any], Mapping[str, Any]] | None:
    registry = _app_registry(app)
    if registry is not None:
        try:
            registry.get(sid, app_id, data_ref)
        except KeyError:
            pass
        else:
            bucket = _live_frame_buckets(app).get((sid, app_id))
            if isinstance(bucket, Mapping):
                sf = bucket.get("service_files")
                return list(bucket.get("frames") or []), sf if isinstance(sf, Mapping) else {}
            return [], {}
    stored = _load_closed_record_raw(app, sid, app_id)
    if stored is None:
        return None
    expected = str(stored.get("data_ref_sha256") or "")
    if not expected or not secrets.compare_digest(expected, _digest(data_ref)):
        return None
    raw_sf = stored.get("service_files")
    return list(stored.get("frames") or []), raw_sf if isinstance(raw_sf, Mapping) else {}


def read_view_frame(
    app: Any, sid: str, app_id: str, frame_id: str, data_ref: str
) -> tuple[Path, str] | None:
    """Resolve one kept frame on disk after verifying ``data_ref`` (live or closed)."""
    state = _authorized_view_state(app, sid, app_id, data_ref)
    if state is None:
        return None
    frames, _service_files = state
    return _resolve_entry_file(app, sid, app_id, frames, frame_id)


def cached_service_file(
    app: Any, sid: str, app_id: str, data_ref: str, upstream_path: str
) -> tuple[Path, str] | None:
    """Return CLIO's saved copy of a service-proxied image when ``data_ref`` matches."""
    norm = _normalize_service_path(upstream_path)
    if norm is None:
        return None
    state = _authorized_view_state(app, sid, app_id, data_ref)
    if state is None:
        return None
    frames, service_files = state
    frame_id = service_files.get(norm)
    if not frame_id and "?" in norm:
        frame_id = service_files.get(norm.split("?", 1)[0])
    if not isinstance(frame_id, str) or not frame_id:
        return None
    return _resolve_entry_file(app, sid, app_id, frames, frame_id)


def erase_session_app_frames(app: Any, sid: str) -> int:
    """Remove all saved MCP App frames owned by ``sid`` when the session is erased."""
    buckets = _live_frame_buckets(app)
    for key in [k for k in buckets if k[0] == sid]:
        buckets.pop(key, None)
    target = _session_frames_dir(app, sid)
    if not target.exists():
        return 0
    shutil.rmtree(target, ignore_errors=True)
    return 1


__all__ = [
    "CLOSED_VIEWS_METADATA_KEY",
    "DEFAULT_MAX_FRAMES_PER_VIEW",
    "MAX_FRAME_BYTES",
    "cached_service_file",
    "capture_image_blocks",
    "closed_view_for_reference",
    "erase_session_app_frames",
    "get_closed_view",
    "max_frames_per_view",
    "normalize_image_mime_type",
    "read_closed_view_frame_for_session",
    "read_view_frame",
    "record_closed_view",
    "save_view_frame",
]
