"""Site-agnostic cluster staging facts discovered from the JARVIS resource graph.

Reads ``$JARVIS_RESOURCE_GRAPH`` (or standard JARVIS site resource graph files)
to discover:

1. A cluster-shared writable filesystem (``fs`` entries with ``shared: true``)
   so staged remote datasets are readable from both login nodes and compute
   nodes (for JARVIS jobs and remotely deployed CLIO instances).
2. An optional site-declared Globus receiving collection mapping so clusters
   with Globus Connect Server use native Globus Transfer automatically, while
   clusters without one fall back cleanly to direct collection HTTPS with a
   structured transport record.

No site names or cluster paths are hardcoded here; all facts come from the
resource graph on the host.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from clio_agent.gact.storage.globus_destination import GlobusDestination

logger = logging.getLogger(__name__)

JARVIS_RESOURCE_GRAPH_ENV = "JARVIS_RESOURCE_GRAPH"
CLIO_STORAGE_ROOT_ENV = "CLIO_STORAGE_ROOT"

_QUOTA_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgtp]?i?b?)?\s*$", re.IGNORECASE)
_QUOTA_MULTIPLIERS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
    "tib": 1024**4,
    "p": 1024**5,
    "pb": 1024**5,
    "pib": 1024**5,
}
_PREFERRED_STAGING_ROLES = frozenset({"staging", "scratch", "shared_scratch", "data"})


@dataclass(frozen=True)
class ClusterFilesystem:
    """One filesystem entry parsed from a JARVIS resource graph."""

    mount: Path
    shared: bool
    device: str = ""
    quota_bytes: int | None = None
    role: str = ""
    globus_collection_id: str = ""
    globus_collection_root: str = ""


@dataclass(frozen=True)
class ClusterStagingGraph:
    """Cluster staging facts resolved from the host's JARVIS resource graph."""

    graph_path: Path | None
    explicit_env: bool
    filesystems: tuple[ClusterFilesystem, ...]
    shared_root: Path | None
    globus_collection_id: str = ""
    globus_collection_root: str = ""
    globus_local_root: Path | None = None


def _expand_mount(raw: str) -> Path | None:
    text = raw.strip()
    if not text:
        return None
    expanded = os.path.expanduser(os.path.expandvars(text))
    # Reject unexpanded variables such as ${SCRATCH} when unset in the environment.
    if "$" in expanded:
        return None
    path = Path(expanded)
    if not path.is_absolute():
        return None
    return path


def _parse_quota(raw: Any) -> int | None:
    if isinstance(raw, (int, float)) and raw >= 0:
        return int(raw)
    if not isinstance(raw, str):
        return None
    match = _QUOTA_RE.match(raw)
    if not match:
        return None
    amount = float(match.group(1))
    unit = (match.group(2) or "").lower()
    multiplier = _QUOTA_MULTIPLIERS.get(unit)
    if multiplier is None:
        return None
    return int(amount * multiplier)


def _candidate_graph_paths() -> list[tuple[Path, bool]]:
    candidates: list[tuple[Path, bool]] = []
    env_path = os.environ.get(JARVIS_RESOURCE_GRAPH_ENV, "").strip()
    if env_path:
        candidates.append((Path(os.path.expanduser(os.path.expandvars(env_path))), True))
    home = Path.home()
    for fallback in (
        home / ".jarvis" / "resource_graph.yaml",
        home / ".clio-relay" / "jarvis-cd" / "site" / "resource_graph.yaml",
    ):
        candidates.append((fallback, False))
    return candidates


def _is_writable_dir(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(path, os.W_OK | os.X_OK)
    except OSError:
        return False


def _pick_shared_root(filesystems: list[ClusterFilesystem]) -> Path | None:
    writable_shared = [fs for fs in filesystems if fs.shared and _is_writable_dir(fs.mount)]
    if not writable_shared:
        return None

    def _rank(entry: ClusterFilesystem) -> tuple[int, int, int]:
        role_score = 1 if entry.role.lower() in _PREFERRED_STAGING_ROLES else 0
        quota_score = entry.quota_bytes if entry.quota_bytes is not None else -1
        has_globus = 1 if entry.globus_collection_id else 0
        return (role_score, has_globus, quota_score)

    best = max(writable_shared, key=_rank)
    return best.mount.resolve()


def discover_cluster_staging() -> ClusterStagingGraph:
    """Read the host's JARVIS resource graph (if any) without mutating disk."""
    for candidate, explicit_env in _candidate_graph_paths():
        if not candidate.is_file():
            continue
        try:
            loaded = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            logger.debug("Ignoring unreadable resource graph %s: %s", candidate, exc)
            continue
        if not isinstance(loaded, Mapping):
            continue

        filesystems: list[ClusterFilesystem] = []
        raw_fs = loaded.get("fs")
        if isinstance(raw_fs, list):
            for item in raw_fs:
                if not isinstance(item, Mapping):
                    continue
                mount = _expand_mount(str(item.get("mount") or ""))
                if mount is None:
                    continue
                filesystems.append(
                    ClusterFilesystem(
                        mount=mount,
                        shared=bool(item.get("shared", False)),
                        device=str(item.get("dev") or item.get("device") or ""),
                        quota_bytes=_parse_quota(item.get("avail") or item.get("quota")),
                        role=str(item.get("role") or ("staging" if item.get("staging") else "")),
                        globus_collection_id=str(item.get("globus_collection_id") or "").strip(),
                        globus_collection_root=str(
                            item.get("globus_collection_root") or ""
                        ).strip(),
                    )
                )

        globus_id = ""
        globus_root = ""
        globus_local: Path | None = None
        raw_globus = loaded.get("globus")
        if isinstance(raw_globus, Mapping):
            globus_id = str(
                raw_globus.get("collection_id") or raw_globus.get("endpoint_id") or ""
            ).strip()
            globus_root = str(
                raw_globus.get("collection_root") or raw_globus.get("root") or ""
            ).strip()
            raw_local = str(raw_globus.get("local_root") or raw_globus.get("mount") or "").strip()
            globus_local = _expand_mount(raw_local) if raw_local else None

        if not globus_id:
            for fs_entry in filesystems:
                if fs_entry.globus_collection_id and fs_entry.globus_collection_root:
                    globus_id = fs_entry.globus_collection_id
                    globus_root = fs_entry.globus_collection_root
                    globus_local = fs_entry.mount
                    break

        shared_root = _pick_shared_root(filesystems)
        return ClusterStagingGraph(
            graph_path=candidate.resolve(),
            explicit_env=explicit_env,
            filesystems=tuple(filesystems),
            shared_root=shared_root,
            globus_collection_id=globus_id,
            globus_collection_root=globus_root,
            globus_local_root=globus_local.resolve() if globus_local is not None else None,
        )

    return ClusterStagingGraph(
        graph_path=None,
        explicit_env=False,
        filesystems=(),
        shared_root=None,
    )


def _path_is_on_shared_fs(path: Path, graph: ClusterStagingGraph) -> bool:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return False
    for fs_entry in graph.filesystems:
        if not fs_entry.shared:
            continue
        try:
            if resolved.is_relative_to(fs_entry.mount.resolve()):
                return True
        except OSError:
            continue
    return False


def globus_destination_from_graph(storage_root: Path) -> GlobusDestination | None:
    """Build a validated ``GlobusDestination`` when the resource graph declares one."""
    from clio_agent.gact.storage.globus_destination import GlobusDestination  # noqa: PLC0415

    graph = discover_cluster_staging()
    if not graph.globus_collection_id or not graph.globus_collection_root:
        return None
    local_root = graph.globus_local_root or graph.shared_root
    if local_root is None:
        return None
    try:
        destination = GlobusDestination(
            collection_id=graph.globus_collection_id,
            collection_root=graph.globus_collection_root,
            local_root=str(local_root),
        )
        destination.validate_storage(storage_root)
        return destination
    except ValueError as exc:
        logger.debug("Resource-graph Globus destination did not match storage root: %s", exc)
        return None


def resolve_storage_root(default_root: Path) -> Path:
    """Resolve the connected-sources root, preferring cluster shared FS when available.

    Precedence:
    1. Explicit ``CLIO_STORAGE_ROOT`` environment variable.
    2. ``default_root`` unchanged when no explicit ``$JARVIS_RESOURCE_GRAPH`` is
       set or ``default_root`` already resides on a ``shared: true`` cluster mount.
    3. ``<shared_root>/.clio-staging/<scope>/connected-sources`` when an explicit
       ``$JARVIS_RESOURCE_GRAPH`` declares a writable ``shared: true`` mount and
       ``default_root`` lives on node-local storage (e.g. ``/tmp``).
    """
    override = os.environ.get(CLIO_STORAGE_ROOT_ENV, "").strip()
    if override:
        return Path(os.path.expanduser(os.path.expandvars(override))).resolve()

    graph = discover_cluster_staging()
    if not graph.explicit_env or graph.shared_root is None:
        return default_root
    if _path_is_on_shared_fs(default_root, graph):
        return default_root

    scope_hash = hashlib.sha256(str(default_root.resolve()).encode("utf-8")).hexdigest()[:12]
    relocated = graph.shared_root / ".clio-staging" / f"clio-{scope_hash}" / "connected-sources"
    logger.info(
        "cluster_staging: relocating connected-sources from node-local %s to shared FS %s (graph=%s)",
        default_root,
        relocated,
        graph.graph_path,
    )
    return relocated


def cluster_staging_status(store_root: Path) -> dict[str, Any]:
    """Return safe, site-agnostic cluster staging facts for ``connected_data_status``."""
    graph = discover_cluster_staging()
    return {
        "resource_graph_path": str(graph.graph_path) if graph.graph_path else None,
        "shared_root": str(graph.shared_root) if graph.shared_root else None,
        "storage_root": str(store_root),
        "storage_on_shared_fs": _path_is_on_shared_fs(store_root, graph)
        if graph.graph_path is not None
        else None,
        "globus_collection_declared": bool(graph.globus_collection_id),
    }
