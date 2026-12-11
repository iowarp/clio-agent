"""Append-only JSONL provenance and history ledger for runtime packages."""

from __future__ import annotations

import json
import logging
import os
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
    utc_now,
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

    def ensure_seeded(self) -> None:
        """Seed one ``install`` entry per pinned default on a fresh CLIO home."""
        target = self.path
        if target.is_file():
            return
        with self._thread_lock, self._file_lock():
            if target.is_file():
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            now = utc_now()
            actor = Actor(kind="default")
            lines: list[str] = []
            for spec in sorted(
                defaults_catalog().values(),
                key=lambda item: (item.ecosystem, item.name.casefold()),
            ):
                entry = RuntimePackageHistoryEntry(
                    id=new_entry_id(),
                    at=now,
                    action="install",
                    ecosystem=spec.ecosystem,
                    name=canonical_name(spec.ecosystem, spec.name),
                    version=spec.version or None,
                    previous_version=None,
                    actor=actor,
                    outcome="succeeded",
                    error=None,
                    operation_id=None,
                )
                lines.append(entry.model_dump_json() + "\n")
            tmp = target.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(lines), encoding="utf-8")
            os.replace(tmp, target)

    def append(self, entry: RuntimePackageHistoryEntry) -> RuntimePackageHistoryEntry:
        """Append one immutable history event to the JSONL ledger."""
        self.ensure_seeded()
        target = self.path
        with self._thread_lock, self._file_lock():
            with target.open("a", encoding="utf-8") as stream:
                stream.write(entry.model_dump_json() + "\n")
                stream.flush()
        return entry

    def read_all(self) -> list[RuntimePackageHistoryEntry]:
        """Return all ledger entries in chronological (oldest-first) order."""
        self.ensure_seeded()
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
