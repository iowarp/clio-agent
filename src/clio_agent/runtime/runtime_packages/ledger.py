"""Append-only JSONL provenance and history ledger for runtime packages."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from uuid import uuid4

from filelock import FileLock

from clio_agent.runtime.runtime_packages.layout import defaults_catalog, ledger_path
from clio_agent.runtime.runtime_packages.models import (
    Actor,
    EcosystemId,
    PackageOrigin,
    RuntimePackageHistoryEntry,
    RuntimePackageHistoryResponse,
)
from clio_agent.runtime.runtime_packages.validation import canonical_name

logger = logging.getLogger(__name__)


def new_entry_id() -> str:
    """Generate a unique sortable ledger entry identifier."""
    return f"{int(time.time() * 1000):013d}-{uuid4().hex[:8]}"


class RuntimePackagesLedger:
    """Crash-safe JSONL store for runtime package provenance and action history.

    Never stores a second list of what is installed on disk: live package state is
    always read from ``uv pip list``, ``npm ls``, and the Chromium folder. This ledger
    records *who* installed, updated, removed, or restored what, and whether it worked.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = path
        self._thread_lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else ledger_path()

    def _file_lock(self) -> FileLock:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        return FileLock(str(target.with_suffix(".jsonl.lock")), timeout=30)

    def seen_keys(self) -> set[tuple[EcosystemId, str]]:
        """Return ``(ecosystem, canonical_name)`` for every package already in the ledger."""
        return {
            (entry.ecosystem, canonical_name(entry.ecosystem, entry.name))
            for entry in self.read_all()
        }

    def sync_installed_defaults(
        self,
        installed: dict[tuple[EcosystemId, str], tuple[str | None, str]],
        *,
        exclude: set[tuple[EcosystemId, str]] | None = None,
    ) -> int:
        """Seed one ``install`` entry per actually-installed default not yet in the ledger.

        Uses each package's real on-disk installation timestamp rather than seeding
        defaults eagerly before the runtime has been prepared.
        """
        if not installed:
            return 0
        excluded = exclude or set()
        candidates = {key: val for key, val in installed.items() if key not in excluded}
        if not candidates:
            return 0
        target = self.path
        with self._thread_lock:
            existing = self.seen_keys()
            missing = {key: val for key, val in candidates.items() if key not in existing}
            if not missing:
                return 0
            with self._file_lock():
                existing = self.seen_keys()
                missing = {key: val for key, val in candidates.items() if key not in existing}
                if not missing:
                    return 0
                target.parent.mkdir(parents=True, exist_ok=True)
                actor = Actor(kind="default")
                lines: list[str] = []
                for (eco, key), (version, installed_at) in sorted(
                    missing.items(), key=lambda item: (item[1][1], item[0][0], item[0][1])
                ):
                    entry = RuntimePackageHistoryEntry(
                        id=new_entry_id(),
                        at=installed_at,
                        action="install",
                        ecosystem=eco,
                        name=key,
                        version=version or None,
                        previous_version=None,
                        actor=actor,
                        outcome="succeeded",
                        error=None,
                        operation_id=None,
                    )
                    lines.append(entry.model_dump_json() + "\n")
                with target.open("a", encoding="utf-8") as stream:
                    stream.write("".join(lines))
                    stream.flush()
                return len(lines)

    def append(self, entry: RuntimePackageHistoryEntry) -> RuntimePackageHistoryEntry:
        """Append one immutable history event to the JSONL ledger."""
        target = self.path
        with self._thread_lock, self._file_lock():
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as stream:
                stream.write(entry.model_dump_json() + "\n")
                stream.flush()
        return entry

    def read_all(self) -> list[RuntimePackageHistoryEntry]:
        """Return all ledger entries in chronological (oldest-first) order."""
        target = self.path
        if not target.is_file():
            return []
        entries: list[RuntimePackageHistoryEntry] = []
        with self._thread_lock:
            try:
                raw_lines = target.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                logger.warning("Could not read runtime packages ledger %s: %s", target, exc)
                return []
        for idx, line in enumerate(raw_lines, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                entries.append(RuntimePackageHistoryEntry.model_validate(json.loads(stripped)))
            except Exception as exc:
                logger.warning("Skipping corrupt runtime packages ledger line %d: %s", idx, exc)
        return entries

    def history(
        self, *, limit: int = 50, before: str | None = None
    ) -> RuntimePackageHistoryResponse:
        """Return newest-first history entries with cursor pagination."""
        clamped = max(1, min(limit, 200))
        newest_first = list(reversed(self.read_all()))
        if before:
            start = next(
                (i + 1 for i, item in enumerate(newest_first) if item.id == before),
                len(newest_first),
            )
            newest_first = newest_first[start:]
        page = newest_first[:clamped]
        next_before = page[-1].id if len(newest_first) > clamped and page else None
        return RuntimePackageHistoryResponse(entries=page, next_before=next_before)

    def provenance_map(
        self,
        *,
        default_keys: set[tuple[EcosystemId, str]] | None = None,
    ) -> dict[tuple[EcosystemId, str], tuple[PackageOrigin, str | None, Actor | None, list[Actor]]]:
        """Derive ``(origin, installed_at, installed_by, requested_by)`` per package.

        A pinned default (including transitive dependencies of the default stack) keeps
        ``origin="default"`` and ``installed_by=Actor(kind="default")`` even after a
        person restores it or explicitly requests installing it; the person's or agent's
        explicit request is preserved in ``requested_by`` and in the history ledger.
        """
        defaults_set = default_keys if default_keys is not None else set(defaults_catalog().keys())
        provenance: dict[
            tuple[EcosystemId, str], tuple[PackageOrigin, str | None, Actor | None, list[Actor]]
        ] = {}
        for entry in self.read_all():
            if entry.outcome != "succeeded":
                continue
            key = (entry.ecosystem, canonical_name(entry.ecosystem, entry.name))
            is_default = key in defaults_set
            prev = provenance.get(key)
            prev_requesters = list(prev[3]) if prev is not None else []
            if entry.action in {"install", "update"}:
                if is_default:
                    requesters = prev_requesters
                    if entry.actor.kind != "default" and not any(
                        r.kind == entry.actor.kind and r.session_id == entry.actor.session_id
                        for r in requesters
                    ):
                        requesters = [*requesters, entry.actor]
                    installed_at = prev[1] if prev is not None and prev[1] else entry.at
                    provenance[key] = ("default", installed_at, Actor(kind="default"), requesters)
                else:
                    origin: PackageOrigin = entry.actor.kind
                    provenance[key] = (origin, entry.at, entry.actor, [])
            elif entry.action == "restore":
                provenance[key] = ("default", entry.at, Actor(kind="default"), prev_requesters)
            elif entry.action == "uninstall":
                provenance.pop(key, None)
        return provenance

    def active_additions(
        self,
        ecosystem: EcosystemId,
        *,
        default_keys: set[tuple[EcosystemId, str]] | None = None,
    ) -> list[tuple[str, str | None]]:
        """Return ``(canonical_name, version)`` for active non-default additions in ``ecosystem``.

        Used by ecosystem repair so person/agent additions are restored alongside defaults
        even if the overlay directory was cleared.
        """
        defaults_set = default_keys if default_keys is not None else set(defaults_catalog().keys())
        active: dict[str, str | None] = {}
        for entry in self.read_all():
            if entry.outcome != "succeeded" or entry.ecosystem != ecosystem:
                continue
            if entry.action == "repair":
                continue
            key = canonical_name(ecosystem, entry.name)
            if (ecosystem, key) in defaults_set:
                continue
            if entry.action in {"install", "update"}:
                active[key] = entry.version
            elif entry.action == "uninstall":
                active.pop(key, None)
        return sorted(active.items(), key=lambda item: item[0])
