"""Artifact HTTP routes (#966 S2 / #968) — read + user-pin over the registry.

The outbound query surface for the artifact registry projection (owner decision
#966.8): list per session / per workspace, resolve one version by relay
``artifact_id`` or by name+``ref``, serve bytes hash-verified, and the
user-pinned designation channel (``POST .../pin``). Follows the ``memory.py``
route pattern — ``ErrorEnvelope`` typed errors, a clamped ``limit`` + ``before``
cursor, a bounded audit ledger — and is advertised via the ``x_clio_artifacts``
vendor capability flag.

The registry rebuilds LAZILY off the durable event log (RULE 4 / #737). Its boot
fold does unbounded synchronous I/O, so a first access is offloaded to a worker
thread (:func:`_registry`) — a route handler runs on the event loop, where a
first access would raise :class:`RegistryFoldOnLoopError`. Byte-serving,
re-hashing and the pin mint are likewise offloaded (blocking file I/O).

Artifact custody is provider-scoped. ``/bytes`` asks the selected store for owned bytes
before the workspace-reference fallback. Hashed objects are verified; mismatches
produce a typed ``integrity_violation``.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from clio_agent.gact.artifacts import dedup_enrichment
from clio_agent.gact.artifacts.cas import sha256_file as _sha256_file
from clio_agent.gact.artifacts.minting import (
    artifact_name_for_path,
    mint_artifact,
)
from clio_agent.gact.artifacts.records import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactVersion,
    Custody,
    Mechanism,
)
from clio_agent.gact.artifacts.registry import ArtifactRegistry, get_registry
from clio_agent.gact.artifacts.registry_index import produced_by
from clio_agent.gact.artifacts.wire import fetch_url_for, mime_for
from clio_agent.gact.artifacts.wire import version_uri as _version_uri
from clio_agent.gact.inline_safety import inline_safe
from clio_agent.gact.resource_mime import SNIFF_PREFIX_BYTES
from clio_agent.gact.runtime.retention import enforce_list_bound
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

# Clamp on ``limit`` so a listing can never turn into an unbounded dump.
_LIST_LIMIT_DEFAULT = 50
_LIST_LIMIT_MAX = 200
_HASH_CHUNK_BYTES = 1024 * 1024


def _artifact_error(
    *,
    status_code: int,
    error: str,
    message: str,
    details: Optional[dict[str, Any]] = None,
    recoverable: bool = False,
) -> HTTPException:
    """Build an ``ErrorEnvelope``-wrapped :class:`HTTPException` (SPEC §6.0)."""
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=error,
                message=message,
                details=details or {},
                recoverable=recoverable,
            )
        ).model_dump(exclude_none=True),
    )


def _audit(app: FastAPI, *, route: str, **fields: Any) -> None:
    """Append one bounded provenance row to the artifact-route audit ledger."""
    if not hasattr(app.state, "artifact_route_audit"):
        app.state.artifact_route_audit = []
    row = {"route": route, "at": time.time(), **fields}
    app.state.artifact_route_audit.append(row)
    enforce_list_bound(app, app.state.artifact_route_audit, "artifact_route_audit")


def _clamp_limit(limit: Optional[int]) -> int:
    """Clamp a caller ``limit`` into ``[1, _LIST_LIMIT_MAX]`` (default when unset)."""
    if limit is None:
        return _LIST_LIMIT_DEFAULT
    if limit < 1:
        return 1
    return min(limit, _LIST_LIMIT_MAX)


async def _registry(app: FastAPI) -> ArtifactRegistry:
    """Return the app's artifact registry, offloading a first-access boot fold.

    A built registry returns immediately; an unbuilt one is folded on a worker
    thread (the boot fold's synchronous I/O must never run on the event loop —
    ``get_registry`` raises :class:`RegistryFoldOnLoopError` if it would).
    """
    existing = getattr(app.state, "artifact_registry", None)
    if existing is not None:
        return existing
    return await asyncio.to_thread(get_registry, app)


def _workspace_root(app: FastAPI, workspace_id: str) -> Optional[Path]:
    """Resolve the bound workspace's root path, or ``None`` when unresolvable."""
    store = getattr(app.state, "workspaces", None)
    if store is None or not workspace_id:
        return None
    try:
        ws = store.get(workspace_id)
    except Exception:  # noqa: BLE001 — an unresolvable workspace is a typed skip
        return None
    root = str(getattr(ws, "root_path", "") or "") if ws is not None else ""
    if not root:
        return None
    return Path(root).expanduser().resolve(strict=False)


def _session_workspace_id(app: FastAPI, sid: str) -> Optional[str]:
    """The workspace id bound to a session, or ``None`` when the session is unknown."""
    store = getattr(app.state, "sessions", None) or getattr(app.state, "session_store", None)
    if store is None:
        return None
    session = store.get(sid)
    if session is None:
        return None
    return str(getattr(session, "workspace_id", "") or "")


def _version_wire(
    workspace_id: str,
    name: str,
    version: ArtifactVersion,
    registry: Optional[ArtifactRegistry] = None,
    *,
    app: Optional[FastAPI] = None,
) -> dict[str, Any]:
    """Project one immutable version to its route wire dict.

    ``registry`` (A9, #1176): merges in a dedup-time SUPPLEMENTAL annotation
    where the version's own is blank — decision logic lives in
    :func:`~clio_agent.gact.artifacts.dedup_enrichment.merged_annotation`.
    """
    annotation = dedup_enrichment.merged_annotation(version, registry)
    return {
        "artifact_id": version.artifact_id,
        "workspace_id": workspace_id,
        "name": name,
        "version": version.version,
        "kind": version.kind.value,
        "custody": version.custody.value,
        "mechanism": version.mechanism.value,
        "evidence_class": version.evidence.evidence_class.value,
        "sha256": version.sha256,
        "size_bytes": version.size_bytes,
        "media_type": mime_for(version, name, app=app, workspace_id=workspace_id),
        "authority": version.evidence.authority,
        "path": version.path,
        "created_at": version.created_at,
        "annotation": annotation,
        "producer": dict(version.producer),
        # S4 (#970): the ``wasRevisionOf`` edge + honest custody/kind markers.
        "prior_version": version.prior_version,
        "prior_sha256": version.prior_sha256,
        "kind_warning": version.kind_warning,
        "custody_gap": version.custody_gap,
        "uri": _version_uri(workspace_id, name, version),
        "fetch_url": fetch_url_for(version.artifact_id),
    }


def _record_wire(
    record: ArtifactRecord,
    registry: Optional[ArtifactRegistry] = None,
    *,
    app: Optional[FastAPI] = None,
) -> dict[str, Any]:
    """Project a logical record (its version chain + aliases) to its wire dict."""
    head = record.head
    return {
        "workspace_id": record.workspace_id,
        "name": record.name,
        "kind": record.kind.value,
        "latest_version": head.version if head is not None else 0,
        "head_artifact_id": head.artifact_id if head is not None else "",
        "aliases": dict(record.aliases),
        "versions": [
            _version_wire(record.workspace_id, record.name, v, registry, app=app)
            for v in record.versions
        ],
    }


def _record_wire_attributed(
    record: ArtifactRecord,
    registry: Optional[ArtifactRegistry] = None,
    *,
    app: Optional[FastAPI] = None,
) -> dict[str, Any]:
    """A record wire dict PLUS ``producing_session_ids`` (parent-aggregation, GAP B).

    Additive over :func:`_record_wire` — used only by ``?include_children=true`` so a
    caller sees WHICH session produced each merged artifact (the distinct producing
    session ids across the record's versions; a chain can span sessions). The
    flag-off listing uses the base :func:`_record_wire` unchanged.
    """
    wire = _record_wire(record, registry, app=app)
    wire["producing_session_ids"] = sorted(
        {str((v.producer or {}).get("session_id") or "") for v in record.versions} - {""}
    )
    return wire


def _paginate_records(
    records: list[ArtifactRecord], *, limit: int, before: Optional[str]
) -> tuple[list[ArtifactRecord], Optional[str]]:
    """Order records newest-first and apply the ``limit`` + ``before`` cursor.

    Order key: the head version's ``created_at`` descending, tie-broken by name
    (stable, deterministic). ``before`` is an ``artifact_id`` cursor that anchors on
    the RECORD OWNING that version id — ANY of the record's versions, head or
    superseded, resolves it. This is what keeps pagination stable when message ids
    cannot: a handed-out ``next_cursor`` is a head id at page time, but if that
    boundary record is re-versioned before the next page fetch its head id rotates;
    the stale id is still one of the record's versions, so it still resolves to the
    record's position and the page continues (rather than a hard 404). The page
    returns records strictly AFTER that record in the ordering (older). The returned
    ``next_cursor`` is the head ``artifact_id`` of the last record on this page when
    the limit truncated more, else ``None``. An ``artifact_id`` matching no known
    version is a 404.
    """

    def _key(r: ArtifactRecord) -> tuple[str, str]:
        head = r.head
        return (head.created_at if head is not None else "", r.name)

    ordered = sorted(records, key=_key, reverse=True)
    start = 0
    if before is not None:
        # Map EVERY version id (not just heads) to its owning record's position, so a
        # cursor whose boundary record was re-versioned in the inter-page window still
        # anchors (finding [3] — the head id it names is now a superseded version id).
        pos_by_version_id: dict[str, int] = {}
        for idx, rec in enumerate(ordered):
            for ver in rec.versions:
                pos_by_version_id[ver.artifact_id] = idx
        if before not in pos_by_version_id:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"cursor artifact not found: {before}",
                details={"before": before},
            )
        start = pos_by_version_id[before] + 1
    page = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and page:
        tail = page[-1].head
        next_cursor = tail.artifact_id if tail is not None else None
    return page, next_cursor


def _sha256_handle(handle: Any) -> str:
    """Stream the sha256 of an ALREADY-OPEN handle from its current position.

    Chunked so a multi-GB blob never lands in memory. Leaves the handle open (the
    caller ``seek(0)``s and streams the SAME handle to the client) so the bytes we
    hash are the bytes we serve — no re-open TOCTOU between verify and send.
    """
    digest = hashlib.sha256()
    while True:
        chunk = handle.read(_HASH_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()


def _stream_handle(handle: Any) -> Iterator[bytes]:
    """Yield an open handle's bytes in bounded chunks, closing it when exhausted.

    Starlette iterates this sync generator in a threadpool, so the file read never
    blocks the event loop and never buffers the whole file (never ``read_bytes``).
    """
    try:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        handle.close()


def register_artifacts_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the artifact read + user-pin routes on ``app`` (#968).

    Uniform ``register_<concern>_routes(app, deps)`` factory signature; the read
    routes need no cross-concern seam from ``deps`` (they reach the registry +
    workspace/session stores through ``app.state``).
    """

    # ---- listing ----------------------------------------------------------

    @app.get("/v1/sessions/{sid}/artifacts")
    def list_session_artifacts(
        sid: str,
        limit: int | None = None,
        before: str | None = None,
        include_children: bool = False,
        include_used: bool = False,
        scope: str = "durable",
    ) -> dict[str, Any]:
        """List THIS session's artifacts (newest-first, paginated), SESSION-scoped.

        Candidate records are drawn from the session's workspace (below), but a
        record is only returned if at least one of its versions was produced by this
        session — otherwise a brand-new session in a workspace with prior artifacts
        would inherit them (owner defect, 2026-08-05). A matched record is returned
        WHOLE (every version, not just the ones this session produced).

        ``?include_children=true`` (GAP B, S5 #971) also lists the descendant child
        sessions' workspaces AND treats their versions as in-scope too, so a parent
        ORCHESTRATOR sees its delegates' outputs: children resolve via the
        agent-task registry (bounded), their workspaces union with the parent's,
        records dedup by ``(workspace_id, name)``, and each row carries its
        ``producing_session_ids``. Flag off → own workspace + own session only,
        byte-identical to before.

        ``?include_used=true`` (#1191, OPTIONAL): additionally surfaces records this
        session USED but did not produce — a same-sha DEDUP onto a pre-existing
        version (:meth:`~clio_agent.gact.artifacts.registry.ArtifactRegistry.record_artifact_used`).
        Rides a SEPARATE top-level ``used`` list (same wire shape as ``artifacts``)
        — never merged in, and a record already under ``artifacts`` is never
        duplicated into ``used``. With ``include_children``, a descendant's uses
        count too. Flag off (the default): BYTE-IDENTICAL to before this param
        existed — no ``used``/``include_used`` key at all.

        ``?scope=active`` (OPTIONAL, default ``durable``): projects ``artifacts``,
        ``used``, ``count``, ``child_session_ids``, versions, heads, aliases, and
        pagination onto the authoritative active conversation branch (excluding
        rewound turns, discarded descendants, and pre-``/clear`` history) and echoes
        ``"scope": "active"`` on every page. Unscoped / ``scope=durable`` preserves
        the historical durable contract byte-identically.
        """
        if scope not in ("durable", "active"):
            raise _artifact_error(
                status_code=400,
                error="invalid_scope",
                message=f"invalid scope: {scope!r}; expected 'durable' or 'active'",
                details={"scope": scope},
                recoverable=True,
            )
        workspace_id = _session_workspace_id(app, sid)
        if workspace_id is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        registry = get_registry(app)  # a sync route: FastAPI runs it off the event loop
        child_ids: list[str] = []
        used_records: list[ArtifactRecord] = []
        if scope == "active":
            from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
                project_session_artifacts_active,
            )

            projection = project_session_artifacts_active(
                app,
                sid,
                workspace_id=workspace_id,
                registry=registry,
                include_children=include_children,
                include_used=include_used,
            )
            child_ids = projection.child_ids
            records = projection.produced_records
            used_records = projection.used_records
        else:
            if not include_children:
                records = registry.list_for_workspace(workspace_id)
            else:
                from clio_agent.gact.session_descendants import (  # noqa: PLC0415
                    descendant_session_ids,
                )

                child_ids = descendant_session_ids(app, sid, include_peer_continuations=False)
                workspaces = [workspace_id]
                for child in child_ids:
                    child_ws = _session_workspace_id(app, child)
                    if child_ws and child_ws not in workspaces:
                        workspaces.append(child_ws)
                records = []
                seen_records: set[tuple[str, str]] = set()
                for ws in workspaces:
                    for record in registry.list_for_workspace(ws):
                        key = (record.workspace_id, record.name)
                        if key not in seen_records:
                            seen_records.add(key)
                            records.append(record)
            # SESSION-scoped, not workspace-scoped (owner defect, 2026-08-05): a shared
            # workspace's records are only visible here if at least one version was
            # produced by THIS session or, with include_children, a descendant session —
            # otherwise a brand-new sibling session in a busy workspace inherits artifacts
            # it never produced. A matched record is returned WHOLE (every version, not
            # only the matching ones) — simplest honest semantics per the route's existing
            # convention (versions are never sliced elsewhere in this listing).
            allowed_session_ids = {sid, *child_ids}
            records = [record for record in records if produced_by(record, allowed_session_ids)]
            if include_used:
                produced_keys = {(r.workspace_id, r.name) for r in records}
                used_artifact_ids: set[str] = set()
                for scope_sid in allowed_session_ids:
                    used_artifact_ids |= registry.used_artifact_ids_for_session(scope_sid)
                seen_used_keys: set[tuple[str, str]] = set()
                for artifact_id in used_artifact_ids:
                    found = registry.get_by_artifact_id(artifact_id)
                    if found is None:
                        continue
                    used_record, _used_version = found
                    key = (used_record.workspace_id, used_record.name)
                    if key in produced_keys or key in seen_used_keys:
                        continue
                    seen_used_keys.add(key)
                    used_records.append(used_record)
                used_records.sort(key=lambda r: (r.workspace_id, r.name))
        page, next_cursor = _paginate_records(records, limit=_clamp_limit(limit), before=before)
        _audit(
            app,
            route="list_session_artifacts",
            session_id=sid,
            workspace_id=workspace_id,
            returned=len(page),
            include_children=include_children,
            include_used=include_used,
            scope=scope,
        )
        wire = _record_wire_attributed if include_children else _record_wire
        body: dict[str, Any] = {
            "artifacts": [wire(r, registry, app=app) for r in page],
            "count": len(records),
            "next_cursor": next_cursor,
        }
        if scope == "active":
            body["scope"] = "active"
        if include_children:
            body["include_children"] = True
            body["child_session_ids"] = child_ids
        if include_used:
            body["include_used"] = True
            body["used"] = [_record_wire(r, registry, app=app) for r in used_records]
        return body

    @app.get("/v1/workspaces/{wid}/artifacts")
    def list_workspace_artifacts(
        wid: str, limit: int | None = None, before: str | None = None
    ) -> dict[str, Any]:
        """List the artifacts of a workspace directly (newest-first, paginated)."""
        if app.state.workspaces.get(wid) is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"workspace not found: {wid}",
                details={"workspace_id": wid},
            )
        registry = get_registry(app)  # a sync route: store reads stay off the event loop
        records = registry.list_for_workspace(wid)
        page, next_cursor = _paginate_records(records, limit=_clamp_limit(limit), before=before)
        _audit(app, route="list_workspace_artifacts", workspace_id=wid, returned=len(page))
        return {
            "artifacts": [_record_wire(r, registry, app=app) for r in page],
            "count": len(records),
            "next_cursor": next_cursor,
        }

    @app.get("/v1/workspaces/{wid}/artifacts/{name}")
    async def resolve_artifact_by_name(wid: str, name: str, ref: str = "latest") -> dict[str, Any]:
        """Resolve one version by name + ``ref`` (``latest`` | ``vN`` | alias).

        Full alias resolution is LIVE (S4 #970): ``latest`` (the auto-maintained head
        alias), ``vN``, and ANY tracked alias resolve. The S2 placeholder ``409
        alias_resolution_not_available`` is gone — resolution is complete, so an
        unknown ref is now an honest ``404 not_found`` carrying the full set of
        resolvable refs in ``details.available`` (``latest``, every ``v1..vN``, and
        every named alias). A ``vN`` naming a version that does not exist is the same
        honest ``404``.
        """
        registry = await _registry(app)
        record = registry.get(wid, name)
        if record is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"artifact not found: {name}",
                details={"workspace_id": wid, "name": name},
            )
        version = _resolve_ref(record, ref)
        if version is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"artifact ref not resolvable: {ref}",
                details={
                    "workspace_id": wid,
                    "name": name,
                    "ref": ref,
                    "available": _available_refs(record),
                },
            )
        _audit(app, route="resolve_artifact_by_name", workspace_id=wid, name=name, ref=ref)
        return {
            "artifact": _record_wire(record, registry, app=app),
            "resolved": _version_wire(wid, name, version, registry, app=app),
            "ref": ref,
        }

    from clio_agent.gact.routes.artifact_extensions import (  # noqa: PLC0415
        register_artifact_extension_routes,
    )

    register_artifact_extension_routes(app)

    @app.get("/v1/artifacts/{artifact_id}")
    async def get_artifact(artifact_id: str) -> dict[str, Any]:
        """Resolve one version by its relay ``artifact_id`` + its logical record."""
        registry = await _registry(app)
        found = registry.get_by_artifact_id(artifact_id)
        if found is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"artifact not found: {artifact_id}",
                details={"artifact_id": artifact_id},
            )
        record, version = found
        _audit(app, route="get_artifact", artifact_id=artifact_id)
        return {
            "artifact": _record_wire(record, registry, app=app),
            "resolved": _version_wire(record.workspace_id, record.name, version, registry, app=app),
        }

    # ---- bytes (re-hash on read) -----------------------------------------

    @app.get("/v1/artifacts/{artifact_id}/bytes")
    async def get_artifact_bytes(artifact_id: str) -> Response:
        """Serve a version's bytes hash-verified, or a typed 409.

        Order (detection is the universal guarantee, design §7): resolve the version,
        ask the selected provider store for owned bytes, and verify the recorded hash.
        A reference-only version falls back to the contained workspace path and the
        existing typed custody/integrity results. A stat-pinned version has no content
        hash to verify.
        """
        registry = await _registry(app)
        found = registry.get_by_artifact_id(artifact_id)
        if found is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"artifact not found: {artifact_id}",
                details={"artifact_id": artifact_id},
            )
        record, version = found
        return await asyncio.to_thread(_serve_bytes, app, record, version)

    # ---- pin (user-designation channel) ----------------------------------

    @app.post("/v1/sessions/{sid}/artifacts/pin")
    async def pin_artifact(sid: str, request: Request) -> dict[str, Any]:
        """User-pinned designation: register a workspace file as an artifact.

        The user-pinned channel (owner decision #966.1). The harness hashes the file
        in-hand (mechanism ``harness``, ``hashed-at-use`` evidence — the model is
        never load-bearing in the chain of custody); a ``designation=user-pinned``
        producer note makes the channel visible in the record. Containment is
        enforced BEFORE any stat/hash (owner decision 10): a path outside the
        workspace root is refused with a typed error, no read. The whole mint is
        offloaded to a worker thread (blocking hash + the registry boot fold must
        not run on the event loop).
        """
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001 — a bad body is a typed 422, not a 500
            raise _artifact_error(
                status_code=422,
                error="invalid_request",
                message="pin request body must be JSON",
                recoverable=True,
            ) from exc
        if not isinstance(body, dict):
            raise _artifact_error(
                status_code=422,
                error="invalid_request",
                message="pin request body must be an object",
                recoverable=True,
            )
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            raise _artifact_error(
                status_code=422,
                error="invalid_request",
                message="pin requires a non-empty 'path'",
                details={"session_id": sid},
                recoverable=True,
            )
        workspace_id = _session_workspace_id(app, sid)
        if workspace_id is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        result = await asyncio.to_thread(
            _pin_mint,
            app,
            sid,
            workspace_id=workspace_id,
            raw_path=raw_path,
            name=str(body.get("name") or "").strip(),
            kind_override=str(body.get("kind") or "").strip(),
            annotation=str(body.get("annotation") or ""),
        )
        # ``result`` is either an HTTPException-raising tuple or the version wire.
        if isinstance(result, HTTPException):
            raise result
        _audit(
            app,
            route="pin_artifact",
            session_id=sid,
            workspace_id=workspace_id,
            artifact_id=result.get("artifact_id", ""),
        )
        return {"pinned": result}


def _resolve_ref(record: ArtifactRecord, ref: str) -> Optional[ArtifactVersion]:
    """Resolve a ``latest`` | ``vN`` | alias ``ref`` to a version (or ``None``).

    ``latest`` → the head; ``vN`` → the version numbered N; any other alias present
    in ``record.aliases`` → its target (full alias resolution, live in S4). An
    unknown ref returns ``None`` and the caller surfaces an honest ``404`` with the
    resolvable set.
    """
    ref = (ref or "latest").strip()
    if ref == "latest":
        return record.head
    if ref.startswith("v") and ref[1:].isdigit():
        target = int(ref[1:])
        return next((v for v in record.versions if v.version == target), None)
    alias_target = record.aliases.get(ref)
    if alias_target is not None:
        return next((v for v in record.versions if v.version == alias_target), None)
    return None


def _available_refs(record: ArtifactRecord) -> list[str]:
    """The full set of resolvable refs for a record — the honest 404 ``available``.

    ``latest`` + every ``v1..vN`` + every tracked alias name (``latest`` de-duped),
    sorted stably so the wire is deterministic. This is what makes an unknown-ref
    ``404`` honest now that resolution is complete (S4): the client is told exactly
    what WOULD resolve, not merely that its guess failed.
    """
    refs = {"latest"}
    refs.update(f"v{v.version}" for v in record.versions)
    refs.update(record.aliases.keys())
    return sorted(refs)


def _serve_bytes(
    app: FastAPI, record: ArtifactRecord, version: ArtifactVersion, *, consume: Any = None
) -> Any:
    """Serve a version's bytes through ONE typed resolution ladder (S6 #972).

    The single ladder — no second byte-serving path (review guard): (1) the
    selected provider's OWNED object (native SHA-256 CAS / CMF receipt-addressed
    local object; a CMF receipt with no resolvable object is a typed 409
    ``artifact_store_unavailable``, raised by the storage owner); (2) the native
    ``cas`` compatibility rung (self-validating blob under
    ``<root>/.clio/agent/artifacts/cas/``); (3) hash-pinned files in this
    workspace's canonical managed state; (4) the referenced project path
    (verified fallback; plain ``workspace-referenced`` 409s ``custody_not_cas``
    after the re-hash). Detection (the re-hash) is the universal guarantee
    (design §7). Runs on a worker thread; :func:`_artifact_error` HTTPExceptions
    propagate to FastAPI unchanged.
    """
    from clio_agent.gact.artifacts.storage import (  # noqa: PLC0415
        resolve_owned_artifact_or_raise,
        resolve_workspace_state_artifact_path,
    )

    root = _workspace_root(app, record.workspace_id)
    reader = consume or _open_verify_stream
    owned = resolve_owned_artifact_or_raise(
        app, version, workspace_root=root, error=_artifact_error
    )
    if owned is not None:
        return reader(owned, version.sha256, version, record.name)

    # Defence in depth: referenced bytes need a resolved owning workspace.
    # An UNRESOLVABLE root REFUSES the serve (typed ``containment_unresolved``) —
    # containment cannot be verified, so precision over recall (finding [5]).
    if root is None:
        raise _artifact_error(
            status_code=409,
            error="containment_unresolved",
            message="workspace root is unresolvable; cannot serve artifact bytes",
            details={
                "artifact_id": version.artifact_id,
                "workspace_id": record.workspace_id,
            },
        )
    recorded_sha = version.sha256

    # ---- Rung 1: CAS blob (the durable, app-owned source) --------------------
    if version.custody == Custody.CAS and recorded_sha:
        from clio_agent.gact.artifacts.cas import CASStore  # noqa: PLC0415

        blob = CASStore(root).blob_path(recorded_sha)
        if blob.is_file():
            # The CAS blob is app-private; its address IS its hash, but re-validate on
            # read anyway (detection is universal — self-heal/corruption is caught).
            return reader(blob, recorded_sha, version, record.name)
        # Blob absent (evicted / never ingested) — fall through to the referenced rung.

    # Managed source inputs and harness definitions are hash-pinned in this
    # workspace's canonical state store rather than its project directory.
    managed = resolve_workspace_state_artifact_path(version, workspace_root=root)
    if managed is not None:
        return reader(managed, recorded_sha, version, record.name)

    # ---- Rung 2: referenced workspace path -----------------------------------
    source = Path(version.path) if version.path else None
    if source is None or not source.is_file():
        raise _artifact_error(
            status_code=404,
            error="not_found",
            message="artifact bytes are not retrievable (source missing)",
            details={"artifact_id": version.artifact_id, "path": version.path},
        )
    from clio_agent.tools.file_policy import _is_relative_to  # noqa: PLC0415

    if not _is_relative_to(source.expanduser().resolve(strict=False), root):
        raise _artifact_error(
            status_code=403,
            error="path_outside_workspace",
            message="artifact path escapes its workspace root",
            details={"artifact_id": version.artifact_id},
        )
    if version.custody == Custody.CAS:
        # A CAS version whose blob was evicted: the workspace copy is still the
        # content — serve it, hash-verified, through the same streaming primitive.
        return reader(source, recorded_sha, version, record.name)

    # Non-served custody (workspace-referenced/external). Detection is still the
    # universal guarantee: re-hash the referenced file and 409 on a mismatch, then
    # point the client at the workspace file route (the bytes live there, not in CAS).
    if recorded_sha:
        try:
            actual = _sha256_file(source)
        except OSError as exc:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message="artifact bytes are not readable",
                details={"artifact_id": version.artifact_id},
            ) from exc
        if actual != recorded_sha:
            raise _artifact_error(
                status_code=409,
                error="integrity_violation",
                message="artifact content no longer matches its recorded hash",
                details={
                    "artifact_id": version.artifact_id,
                    "recorded_sha256": recorded_sha,
                    "actual_sha256": actual,
                },
            )
    from clio_agent.gact.artifacts.wire import workspace_file_fetch_url  # noqa: PLC0415

    raise _artifact_error(
        status_code=409,
        error="custody_not_cas",
        message=(
            "artifact bytes are workspace-referenced, not app-served; fetch via "
            "the workspace file route"
        ),
        details={
            "artifact_id": version.artifact_id,
            "custody": version.custody.value,
            "workspace_id": record.workspace_id,
            "fetch_via": workspace_file_fetch_url(record.workspace_id, source, root),
        },
    )


def _open_verify_stream(
    source: Path, recorded_sha: Optional[str], version: ArtifactVersion, record_name: str
) -> Response:
    """Open, hash-verify and stream a file through the SOLE byte-serving primitive.

    The ONE ``StreamingResponse`` site in the artifact routes (one-ladder review guard): hash
    + serve from ONE open handle so the served bytes ARE the verified bytes (no read-then-send
    TOCTOU), streamed chunked so a large blob never buffers in RAM. A recorded-hash MISMATCH is
    a 409 ``integrity_violation``; a stat-pinned version (no recorded sha) skips the check.
    Residual TOCTOU: a same-fd truncation between hash and stream is a documented app-private-
    store limit. Extended Windows paths preserve deep CAS downloads."""
    handle = _open_verified_handle(source, recorded_sha, version)
    try:
        head = handle.read(SNIFF_PREFIX_BYTES)
        handle.seek(0)
    except OSError:
        handle.close()
        raise
    media_type = mime_for(
        version, record_name, head=head
    )  # inline_safe: no script if a browser opens it
    return inline_safe(StreamingResponse(_stream_handle(handle), media_type=media_type))


def _open_verified_handle(
    source: Path, recorded_sha: Optional[str], version: ArtifactVersion
) -> Any:
    """Delegate verified ownership of the open object to the artifact store helper."""
    from clio_agent.gact.artifacts.storage import open_verified_artifact_handle

    return open_verified_artifact_handle(
        source,
        recorded_sha,
        artifact_id=version.artifact_id,
        hash_handle=_sha256_handle,
        error=_artifact_error,
    )


def _pin_mint(
    app: FastAPI,
    sid: str,
    *,
    workspace_id: str,
    raw_path: str,
    name: str,
    kind_override: str,
    annotation: str,
) -> Any:
    """Contain + hash + mint a user-pinned artifact (runs on a worker thread).

    Returns the version wire dict on success, or an :class:`HTTPException` the async
    caller re-raises (raising HTTP here would surface as a bare 500 through
    ``to_thread``).
    """
    from clio_agent.gact.artifacts.designation import kind_for_path  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415
    from clio_agent.tools.file_policy import _is_relative_to  # noqa: PLC0415

    root = _workspace_root(app, workspace_id)
    if root is None:
        return _artifact_error(
            status_code=409,
            error="containment_unresolved",
            message="workspace root is unresolvable; cannot pin",
            details={"workspace_id": workspace_id},
        )
    path = Path(raw_path)
    if not path.is_absolute():
        path = root / path
    resolved = path.expanduser().resolve(strict=False)
    if not _is_relative_to(resolved, root):
        return _artifact_error(
            status_code=403,
            error="path_outside_workspace",
            message="pin path escapes the workspace root",
            details={"workspace_id": workspace_id, "path": raw_path},
        )
    if not resolved.is_file():
        return _artifact_error(
            status_code=404,
            error="not_found",
            message=f"pin path is not a file: {raw_path}",
            details={"workspace_id": workspace_id, "path": raw_path},
        )
    try:
        # A user-pinned file uses the selected provider store. Native file storage
        # retains the S6 single-pass CAS/threshold semantics.
        ingested = ingest_artifact_identity(app, resolved, workspace_root=root)
    except OSError:
        return _artifact_error(
            status_code=409,
            error="stat_hash_failed",
            message="could not stat/hash the pin path",
            details={"workspace_id": workspace_id, "path": raw_path},
        )
    evidence = ingested.evidence
    kind = kind_for_path(resolved)
    if kind_override:
        try:
            kind = ArtifactKind(kind_override)
        except ValueError:
            return _artifact_error(
                status_code=422,
                error="invalid_request",
                message=f"unknown artifact kind: {kind_override}",
                details={"kind": kind_override},
                recoverable=True,
            )
    artifact_name = name or artifact_name_for_path(resolved)
    try:
        version = mint_artifact(
            app,
            sid,
            name=artifact_name,
            workspace_id=workspace_id,
            evidence=evidence,
            kind=kind,
            mechanism=Mechanism.HARNESS,
            producer={
                "designation": "user-pinned",
                "session_id": sid,
            },
            custody=ingested.custody,
            path=str(resolved),
            ingested=ingested,
            annotation=annotation,
            not_ingested_size=ingested.not_ingested_size,
        )
    except ValueError as exc:  # reserved kind (e.g. plan) — typed, not a 500
        return _artifact_error(
            status_code=422,
            error="reserved_kind",
            message=str(exc),
            details={"kind": kind.value},
            recoverable=True,
        )
    if version is None:
        return _artifact_error(
            status_code=500,
            error="mint_failed",
            message="artifact pin mint returned no version",
            details={"workspace_id": workspace_id, "name": artifact_name},
        )
    return _version_wire(workspace_id, artifact_name, version, get_registry(app), app=app)


__all__ = ["register_artifacts_routes"]
