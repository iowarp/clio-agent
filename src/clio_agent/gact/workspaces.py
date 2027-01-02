"""Workspace registry — the parent scope of sessions (SPEC §4.1).

A workspace pins a filesystem root the agent's tools are allowed
to touch + isolates the session bucket. Persisted to disk so the
TUI's sidebar reflects what the user added across restarts.

Storage shape mirrors ``sessions.py`` for consistency: dataclass
records, threading.Lock, atomic temp-file flush. Every CLIO install
gets a default workspace at boot if none exist, so deploying a
fresh server doesn't strand the TUI in a "no workspaces" empty
state.
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Optional

from clio_agent.gact.workspace_roots import (
    GRANTED_ROOTS_CONFIG_KEY,
    WorkspaceRootConflict,
    additional_roots,
    canonical_root,
    same_root,
)
from clio_agent.gact.workspace_scope import resolve_workspace_storage_root

_WORKSPACE_ID_PREFIX = "ws_"
DEFAULT_WORKSPACE_ID = "ws_default"
#: The first-run default workspace's folder under CLIO's data folder (FP-D3).
FIRST_RUN_WORKSPACE_DIR = "workspace"

logger = logging.getLogger(__name__)


def configured_default_workspace_root() -> str:
    """The ``paths.default_workspace`` / ``CLIO_DEFAULT_WORKSPACE`` setting, or ``""``."""

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    return conf.resolve(
        "paths.default_workspace", env="CLIO_DEFAULT_WORKSPACE", default="", cast=conf.as_str
    ).strip()


def default_workspace_root() -> str:
    """The root a fresh ``ws_default`` is seeded with, created like a PATCHed root.

    The configured setting wins (``~`` is expanded; the directory is created if
    missing). Without it, a first run's conversations get their own folder under
    CLIO's data folder (``<data>/workspace``, FP-D3): the agent's outputs and the
    files a connector's server writes land there, never in whatever folder the
    server happened to be started from. The setting only seeds: an existing
    ``ws_default`` keeps its root and is repointed with
    ``PATCH /v1/workspaces/ws_default {"root_path": ...}``.

    Raises:
        ValueError: If the setting is not an absolute path or cannot be created.
    """

    configured = configured_default_workspace_root()
    if not configured:
        from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

        configured = str(paths.user_data_dir() / FIRST_RUN_WORKSPACE_DIR)
    root = Path(configured).expanduser()
    if not root.is_absolute():
        raise ValueError(
            "paths.default_workspace (CLIO_DEFAULT_WORKSPACE) must be an absolute path, "
            f"got {configured!r}"
        )
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(
            f"paths.default_workspace (CLIO_DEFAULT_WORKSPACE) could not be created: {root}: {exc}"
        ) from exc
    return str(root)


def workspace_path_basename(value: str) -> str:
    """Return a path basename using the syntax carried by ``value``.

    Workspace paths describe the connected agent host, which can use a
    different operating system from the GACT server.  Selecting the pure path
    parser from the wire value keeps a Windows workspace label stable when the
    server or CI runner is Linux, and vice versa.
    """

    path = value.strip()
    if not path:
        return ""
    if "\\" in path or (len(path) >= 2 and path[1] == ":"):
        return PureWindowsPath(path).name
    return PurePosixPath(path).name


def workspace_display_name(
    *,
    workspace_id: str,
    name: str,
    root_path: str,
    metadata: Optional[dict[str, Any]] = None,
    configured_display_name: str = "",
) -> str:
    """Return the server-authoritative short label for a workspace.

    Explicit display metadata wins, followed by an already-short configured
    name and finally the filesystem basename.  Full paths are deliberately not
    promoted into the primary label; clients can read them from ``path``.
    """

    candidates = [
        configured_display_name,
        str((metadata or {}).get("display_name") or ""),
        name,
    ]
    for candidate in candidates:
        label = candidate.strip()
        if label and "/" not in label and "\\" not in label:
            return label
    if root_path.strip():
        basename = workspace_path_basename(root_path)
        if basename:
            return basename
    for candidate in candidates:
        label = workspace_path_basename(candidate)
        if label:
            return label
    return workspace_id


def _without_legacy_derived_fields(row: dict[str, Any]) -> dict[str, Any]:
    """Strip the derived keys a legacy ``to_wire()`` flush wrote into a stored row.

    ``path`` and ``storage_root`` are emitted only by :meth:`Workspace.to_wire`, so
    ``path``'s presence identifies a row written by the superseded wire-shaped flush.
    Such a row also carries the DERIVED label in ``display_name``, the field whose
    semantics are "deliberately configured": leaving it there freezes a computed
    label and makes a later rename silently fail to move the displayed name. A
    configured label that the derivation does not reproduce is preserved.

    Args:
        row: One persisted workspace row as read from ``workspaces.json``.

    Returns:
        A new row carrying only source-of-truth :class:`Workspace` fields.
    """

    cleaned = {key: value for key, value in row.items() if key not in {"path", "storage_root"}}
    if "path" not in row:
        return cleaned
    configured = str(cleaned.get("display_name") or "").strip()
    if not configured:
        return cleaned
    metadata = cleaned.get("metadata")
    derived = workspace_display_name(
        workspace_id=str(cleaned.get("id") or ""),
        name=str(cleaned.get("name") or ""),
        root_path=str(cleaned.get("root_path") or ""),
        metadata=metadata if isinstance(metadata, dict) else None,
        configured_display_name="",
    )
    if configured == derived:
        cleaned["display_name"] = ""
    return cleaned


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _config_with_storage_root(root_path: str, metadata: Optional[dict[str, Any]]) -> dict[str, Any]:
    metadata = dict(metadata or {})
    configured = str(metadata.get("storage_root") or metadata.get("storage_path") or "").strip()
    if configured:
        return {"storage_root": configured}
    return {}


def _default_store_path() -> Path:
    """Same XDG-friendly resolution sessions.py uses, sibling file."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    return paths.user_config_dir() / "workspaces.json"


@dataclass
class Workspace:
    """A single workspace record."""

    id: str
    name: str
    root_path: str = ""
    display_name: str = ""
    connection_id: str = "local"
    created_at: str = field(default_factory=_utcnow_iso)
    updated_at: str = field(default_factory=_utcnow_iso)
    config: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        row = asdict(self)
        row["display_name"] = workspace_display_name(
            workspace_id=self.id,
            name=self.name,
            root_path=self.root_path,
            metadata=self.metadata,
            configured_display_name=self.display_name,
        )
        row["path"] = self.root_path
        row["storage_root"] = str(resolve_workspace_storage_root(self))
        return row


class WorkspaceStore:
    """Thread-safe workspace registry with optional JSON persistence.

    Construction
    ------------

    ``path=None`` → purely in-memory (used in tests). ``path=Path``
    → load on startup, atomic temp+rename on every mutation.

    Default workspace
    -----------------

    On load, if no workspaces exist (fresh install or missing file),
    a default ``ws_default`` workspace is materialised so the TUI
    always sees at least one row + sessions can pick a parent.
    """

    def __init__(self, *, path: Optional[Path] = None) -> None:
        self._lock = threading.Lock()
        self._path = path
        self._workspaces: dict[str, Workspace] = {}
        #: What a newer CLIO stored and this one does not know: a workspace's further fields, by
        #: its id, and whole rows. Every save writes them back, for the CLIO that knows them.
        self._unknown_fields: dict[str, dict[str, Any]] = {}
        self._unknown_rows: list[Any] = []
        self._load()
        if not self._workspaces:
            self._seed_default()
        else:
            self._report_unapplied_default_root()
            self._report_shared_roots()

    # ---- persistence -------------------------------------------------

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            import json

            data = json.loads(self._path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001 - unreadable workspaces store ignored
            return
        repaired = False
        for row in data.get("workspaces", []):
            try:
                if isinstance(row, dict):
                    row = _without_legacy_derived_fields(row)
                known = {it.name for it in fields(Workspace)}
                ws = Workspace(**{key: value for key, value in row.items() if key in known})
                self._workspaces[ws.id] = ws
            except Exception as exc:  # noqa: BLE001 - one row; the others are read
                logger.warning("workspace not read reason=workspace_row_unreadable: %r", exc)
                self._unknown_rows.append(row)
                continue
            if more := {key: value for key, value in row.items() if key not in known}:
                self._unknown_fields[ws.id] = more
            # Repair before boot replays grants. The config is shared with the raw
            # JSON row, so unrelated rows and fields survive this migration verbatim.
            if not isinstance(ws.config, dict) or not isinstance(ws.root_path, str):
                continue
            roots = ws.config.get(GRANTED_ROOTS_CONFIG_KEY)
            if isinstance(roots, list) and all(isinstance(path, str) for path in roots):
                distinct = additional_roots(ws.root_path, roots)
                if roots != distinct:
                    ws.config[GRANTED_ROOTS_CONFIG_KEY] = distinct
                    repaired = True
        if repaired:
            self._write_data(data)

    def _flush(self) -> None:
        if self._path is None:
            return
        # Persist the RECORD, never ``to_wire()``: the wire projection overwrites
        # ``display_name`` with the derived label, which reloads as a deliberately
        # configured one and freezes every later rename.
        rows = [self._unknown_fields.get(w.id, {}) | asdict(w) for w in self._workspaces.values()]
        rows += [
            row
            for row in self._unknown_rows
            if not isinstance(row, dict) or row.get("id") not in self._workspaces
        ]
        self._write_data({"workspaces": rows})

    def _write_data(self, data: dict[str, Any]) -> None:
        if self._path is None:
            return
        import json

        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(data, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self._path)

    def _seed_default(self) -> None:
        ws = Workspace(
            id=DEFAULT_WORKSPACE_ID,
            name="default",
            root_path=default_workspace_root(),
        )
        self._workspaces[ws.id] = ws
        self._flush()

    def _report_unapplied_default_root(self) -> None:
        """Say so when the setting differs from an existing ``ws_default`` (it only seeds)."""

        configured = configured_default_workspace_root()
        existing = self._workspaces.get(DEFAULT_WORKSPACE_ID)
        if not configured or existing is None:
            return
        if Path(configured).expanduser() != Path(existing.root_path):
            logger.warning(
                "default workspace setting not applied: reason=already_seeded "
                "configured=%s ws_default=%s; repoint it with PATCH /v1/workspaces/ws_default",
                configured,
                existing.root_path,
            )

    def _report_shared_roots(self) -> None:
        """Warn about stored workspaces that already share a root.

        Rows written before roots were unique are kept as they are, so their
        sessions stay attached; the store only refuses new duplicates.
        """

        by_root: dict[tuple[str, str], list[str]] = {}
        for ws in self._workspaces.values():
            key = canonical_root(ws.root_path)
            if key:
                by_root.setdefault((ws.connection_id, key), []).append(ws.id)
        for (_, root), ids in by_root.items():
            if len(ids) > 1:
                logger.warning(
                    "workspaces share a root: reason=shared_root_predates_uniqueness "
                    "root=%s workspace_ids=%s",
                    root,
                    ",".join(sorted(ids)),
                )

    def _root_owner_locked(
        self, root_path: str, *, connection_id: str, exclude: str = ""
    ) -> Optional[Workspace]:
        """The workspace already pinning ``root_path``'s folder, if any. Caller holds the lock."""

        for ws in self._workspaces.values():
            if ws.id == exclude or ws.connection_id != connection_id:
                continue
            if same_root(ws.root_path, root_path):
                return ws
        return None

    def root_owner(
        self, root_path: str, *, connection_id: str = "local", exclude: str = ""
    ) -> Optional[Workspace]:
        """The workspace already pinning ``root_path``'s folder, if any."""

        with self._lock:
            return self._root_owner_locked(root_path, connection_id=connection_id, exclude=exclude)

    # ---- public API --------------------------------------------------

    def create(
        self,
        *,
        name: str,
        root_path: str = "",
        storage_root: str = "",
        metadata: Optional[dict[str, Any]] = None,
    ) -> Workspace:
        """Create a new workspace + persist.

        Raises:
            WorkspaceRootConflict: Another workspace already pins this folder.
        """

        wid = _WORKSPACE_ID_PREFIX + uuid.uuid4().hex[:12]
        now = _utcnow_iso()
        ws = Workspace(
            id=wid,
            name=name or wid[-6:],
            root_path=root_path,
            created_at=now,
            updated_at=now,
            config={"storage_root": storage_root}
            if storage_root
            else _config_with_storage_root(root_path, metadata),
            metadata=dict(metadata or {}),
        )
        with self._lock:
            existing = self._root_owner_locked(root_path, connection_id=ws.connection_id)
            if existing is not None:
                raise WorkspaceRootConflict(root_path, existing)
            self._workspaces[wid] = ws
            self._flush()
        return ws

    def get(self, wid: str) -> Optional[Workspace]:
        with self._lock:
            return self._workspaces.get(wid)

    def list(self) -> list[Workspace]:
        with self._lock:
            return sorted(
                self._workspaces.values(),
                key=lambda w: w.created_at,
                reverse=True,
            )

    def delete(self, wid: str) -> bool:
        """Remove a workspace. Returns True if it existed.

        Refuses to delete ``ws_default`` so the system always has at
        least one workspace + the seeding invariant holds.
        """

        if wid == "ws_default":
            return False
        with self._lock:
            existed = wid in self._workspaces
            self._workspaces.pop(wid, None)
            self._flush()
        return existed

    def update(
        self,
        wid: str,
        *,
        name: Optional[str] = None,
        display_name: Optional[str] = None,
        root_path: Optional[str] = None,
        storage_root: Optional[str] = None,
        metadata_patch: Optional[dict[str, Any]] = None,
    ) -> Optional[Workspace]:
        """Apply a partial update + persist. Returns None for an unknown id.

        Raises:
            WorkspaceRootConflict: ``root_path`` is another workspace's folder.
                Nothing is changed.
        """

        with self._lock:
            ws = self._workspaces.get(wid)
            if ws is None:
                return None
            # Only a real move is checked: a rename resends the current root, and a
            # legacy duplicate must stay editable.
            if root_path is not None and not same_root(ws.root_path, root_path):
                existing = self._root_owner_locked(
                    root_path, connection_id=ws.connection_id, exclude=wid
                )
                if existing is not None:
                    raise WorkspaceRootConflict(root_path, existing)
            if name is not None:
                # A default/derived display label follows a rename. Preserve a
                # deliberately distinct display name, but never leave the old
                # generated label (for example "default") as the primary UI
                # identity after the workspace itself was renamed.
                if not ws.display_name or ws.display_name == ws.name:
                    ws.display_name = name
                ws.name = name
            if display_name is not None:
                ws.display_name = display_name
            if root_path is not None:
                roots = ws.config.get(GRANTED_ROOTS_CONFIG_KEY)
                if roots:
                    ws.config[GRANTED_ROOTS_CONFIG_KEY] = additional_roots(root_path, roots)
                ws.root_path = root_path
            if storage_root is not None:
                if storage_root:
                    ws.config["storage_root"] = storage_root
                else:
                    ws.config.pop("storage_root", None)
            if metadata_patch is not None:
                ws.metadata.update(metadata_patch)
            ws.updated_at = _utcnow_iso()
            self._flush()
            return ws

    def count(self) -> int:
        with self._lock:
            return len(self._workspaces)
