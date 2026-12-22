"""Service coordinating runtime-package inspection, operations, locks, and history."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack
from typing import Any, Literal

from anyio.to_thread import run_sync
from filelock import FileLock

from clio_agent.gact.infrastructure.models import InfrastructureOperation
from clio_agent.gact.infrastructure.operation_events import OperationEventLog
from clio_agent.gact.infrastructure.operation_models import OperationStep
from clio_agent.gact.infrastructure.operation_progress import OperationTracker
from clio_agent.gact.infrastructure.store import InfrastructureStore
from clio_agent.runtime import package_preparation
from clio_agent.runtime.runtime_packages.inspect import (
    inspect_browser,
    inspect_npm,
    inspect_python,
    installed_defaults_on_disk,
)
from clio_agent.runtime.runtime_packages.layout import (
    REQUIRED_BY_IMPACT_KEY,
    DefaultPackageSpec,
    defaults_catalog,
    document_python_env,
    document_python_executable,
    ecosystem_lock_path,
)
from clio_agent.runtime.runtime_packages.ledger import RuntimePackagesLedger, new_entry_id
from clio_agent.runtime.runtime_packages.models import (
    Actor,
    EcosystemId,
    HistoryAction,
    RuntimePackage,
    RuntimePackageHistoryEntry,
    RuntimePackageHistoryResponse,
    RuntimePackageImpactError,
    RuntimePackagesResponse,
    utc_now,
)
from clio_agent.runtime.runtime_packages.operations import (
    install_browser_chromium,
    install_npm_package,
    install_python_package,
    npm_needs_python_repair,
    repair_browser_ecosystem,
    repair_npm_ecosystem,
    repair_python_ecosystem,
    uninstall_browser_chromium,
    uninstall_npm_package,
    uninstall_python_package,
)
from clio_agent.runtime.runtime_packages.validation import (
    canonical_name,
    validate_package_name,
    validate_version_specifier,
)

logger = logging.getLogger(__name__)

SERVICE_ID = "runtime_packages"
TARGET_ID = "local"
_LOCK_ORDER: dict[EcosystemId, int] = {"python": 0, "npm": 1, "browser": 2}
_REBUILD_ACTIONS: frozenset[HistoryAction] = frozenset({"repair", "restore"})


class PackageNotFoundError(LookupError):
    """Requested package is not installed or is not a known default."""


class PackageImpactConfirmationRequired(RuntimeError):
    """Removing a default or depended-on package requires explicit confirmation."""

    def __init__(self, detail: RuntimePackageImpactError) -> None:
        super().__init__(detail.impact)
        self.detail = detail


def _package_target_phrase(ecosystem: EcosystemId, name: str, version: str | None = None) -> str:
    if ecosystem == "browser":
        return "bundled Chromium"
    eco_label = "Python" if ecosystem == "python" else "npm"
    base = f"{eco_label} package {name}"
    return f"{base} ({version})" if version else base


def _operation_params(
    action: HistoryAction,
    ecosystem: EcosystemId,
    name: str,
    version: str | None = None,
) -> dict[str, str]:
    params: dict[str, str] = {"ecosystem": ecosystem}
    if action != "repair":
        params["name"] = name
    if version:
        params["version"] = version
    return params


def _operation_title_key(action: HistoryAction) -> str:
    return f"infrastructure.operation.runtime_packages.{action}.title"


def _operation_progress_key(action: HistoryAction, phase: str) -> str:
    return f"runtime_packages.progress.{action}.{phase}"


def _running_step(label: str, key: str, params: dict[str, str], started_at: str) -> OperationStep:
    return OperationStep(
        id="step-1",
        label=label,
        label_key=key,
        label_params=dict(params),
        state="running",
        started_at=started_at,
        message=label,
        message_key=key,
        message_params=dict(params),
    )


def _affected_ecosystems(ecosystem: EcosystemId, action: HistoryAction) -> tuple[EcosystemId, ...]:
    if action == "repair":
        # Python repair rebuilds the managed venv hosting nodejs_wheel (what npm runs on).
        if ecosystem == "python" or (ecosystem == "npm" and npm_needs_python_repair()):
            return ("python", "npm")
        return (ecosystem,)
    if action in {"install", "restore"} and ecosystem == "npm" and npm_needs_python_repair():
        return ("python", "npm")
    return (ecosystem,)


def _run_package_install(
    ecosystem: EcosystemId,
    canonical: str,
    version: str | None,
    restore_default: DefaultPackageSpec | None,
    emit: Callable[[str, str], None],
) -> str | None:
    if ecosystem == "python":
        return install_python_package(
            canonical, version, restore_default=restore_default, emit=emit
        )
    if ecosystem == "npm":
        return install_npm_package(canonical, version, restore_default=restore_default, emit=emit)
    return install_browser_chromium(emit=emit)


class RuntimePackagesService:
    """Own live inspection, per-ecosystem locking, operations, and ledger updates."""

    def __init__(
        self,
        store: InfrastructureStore,
        events: OperationEventLog,
        *,
        ledger: RuntimePackagesLedger | None = None,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self.events = events
        self.ledger = ledger or RuntimePackagesLedger()
        self._on_state_change = on_state_change
        self._locks: defaultdict[EcosystemId, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._active_lock = threading.Lock()
        self._active_ops: dict[str, tuple[tuple[EcosystemId, ...], HistoryAction, bool]] = {}

    def _notify_state_change(self) -> None:
        if self._on_state_change is None:
            return
        try:
            self._on_state_change()
        except Exception as exc:  # noqa: BLE001 - never fail an operation on cache callback
            logger.warning("Runtime packages state-change callback failed: %r", exc)

    def _mark_active(
        self,
        op_id: str,
        ecosystems: Iterable[EcosystemId],
        action: HistoryAction,
    ) -> None:
        ordered = tuple(sorted(set(ecosystems), key=lambda eco: _LOCK_ORDER[eco]))
        tracks_doc_runtime = "python" in ordered and (
            action == "repair" or not document_python_executable(document_python_env()).is_file()
        )
        with self._active_lock:
            self._active_ops[op_id] = (ordered, action, tracks_doc_runtime)
        if tracks_doc_runtime:
            package_preparation.begin_runtime_operation()

    def _unmark_active(self, op_id: str) -> None:
        with self._active_lock:
            entry = self._active_ops.pop(op_id, None)
        if entry is not None and entry[2]:
            package_preparation.end_runtime_operation()

    def _active_state(self) -> tuple[frozenset[EcosystemId], frozenset[EcosystemId]]:
        with self._active_lock:
            active: set[EcosystemId] = set()
            rebuilding: set[EcosystemId] = set()
            for ecosystems, action, _ in self._active_ops.values():
                active.update(ecosystems)
                if action in _REBUILD_ACTIONS:
                    rebuilding.update(ecosystems)
            return frozenset(active), frozenset(rebuilding)

    def _running_operations(self) -> list[dict[str, Any]]:
        return [
            op.model_dump(mode="json")
            for op in self.store.operations()
            if op.service_id == SERVICE_ID and op.state in {"queued", "running"}
        ]

    def _sync_defaults_from_disk(
        self,
        defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec] | None = None,
        *,
        exclude: set[tuple[EcosystemId, str]] | None = None,
    ) -> None:
        catalog = defaults if defaults is not None else defaults_catalog()
        seen = self.ledger.seen_keys()
        skip = seen | (exclude or set())
        if len(skip) >= len(catalog) and all(key in skip for key in catalog):
            return
        on_disk = installed_defaults_on_disk(catalog, skip_keys=skip)
        if on_disk:
            self.ledger.sync_installed_defaults(on_disk, exclude=exclude)

    def list_packages_sync(self) -> RuntimePackagesResponse:
        """Read live state for all three ecosystems in parallel and merge ledger provenance."""
        defaults = defaults_catalog()
        self._sync_defaults_from_disk(defaults)
        provenance = self.ledger.provenance_map(default_keys=set(defaults.keys()))
        active, rebuilding = self._active_state()
        with ThreadPoolExecutor(max_workers=3) as pool:
            py_future = pool.submit(
                inspect_python,
                defaults,
                provenance,
                active_ecosystems=active,
                rebuilding_ecosystems=rebuilding,
            )
            npm_future = pool.submit(
                inspect_npm,
                defaults,
                provenance,
                active_ecosystems=active,
                rebuilding_ecosystems=rebuilding,
            )
            br_future = pool.submit(
                inspect_browser,
                defaults,
                provenance,
                active_ecosystems=active,
                rebuilding_ecosystems=rebuilding,
            )
            py_status, py_pkgs = py_future.result()
            npm_status, npm_pkgs = npm_future.result()
            br_status, br_pkgs = br_future.result()
        return RuntimePackagesResponse(
            ecosystems=[py_status, npm_status, br_status],
            packages=[*py_pkgs, *npm_pkgs, *br_pkgs],
            running=self._running_operations(),
        )

    async def list_packages(self) -> RuntimePackagesResponse:
        """Async wrapper for live package inspection."""
        return await run_sync(self.list_packages_sync)

    def history(
        self, *, limit: int = 50, before: str | None = None
    ) -> RuntimePackageHistoryResponse:
        """Return paginated newest-first history entries."""
        self._sync_defaults_from_disk()
        return self.ledger.history(limit=limit, before=before)

    def _find_package_sync(
        self, ecosystem: EcosystemId, name: str
    ) -> tuple[RuntimePackage | None, DefaultPackageSpec | None]:
        defaults = defaults_catalog()
        provenance = self.ledger.provenance_map()
        key = canonical_name(ecosystem, name)
        if ecosystem == "python":
            _, pkgs = inspect_python(defaults, provenance)
        elif ecosystem == "npm":
            _, pkgs = inspect_npm(defaults, provenance)
        else:
            _, pkgs = inspect_browser(defaults, provenance)
        matched = next(
            (pkg for pkg in pkgs if canonical_name(ecosystem, pkg.name) == key),
            None,
        )
        return matched, defaults.get((ecosystem, key))

    def _create_operation(
        self,
        *,
        action: HistoryAction,
        actor: Actor,
        title: str,
        label: str,
        params: dict[str, str],
        ecosystems: tuple[EcosystemId, ...],
    ) -> InfrastructureOperation:
        initiator: Literal["agent", "person"] = "agent" if actor.kind == "agent" else "person"
        running_now = not any(self._locks[eco].locked() for eco in ecosystems)
        extra: dict[str, Any]
        if running_now:
            started_at = utc_now()
            running_key = _operation_progress_key(action, "running")
            extra = {
                "state": "running",
                "progress": label,
                "progress_key": running_key,
                "started_at": started_at,
                "current_step": 0,
                "steps": [_running_step(label, running_key, params, started_at)],
            }
        else:
            extra = {
                "state": "queued",
                "progress": f"Queued: {label}",
                "progress_key": _operation_progress_key(action, "queued"),
            }
        row = InfrastructureOperation(
            service_id=SERVICE_ID,
            target_id=TARGET_ID,
            action=action,
            initiator=initiator,
            session_id=actor.session_id,
            turn_id=actor.turn_id,
            title=title,
            title_key=_operation_title_key(action),
            title_params=dict(params),
            progress_params=dict(params),
            **extra,
        )
        return self.store.put_operation(row)

    def _run_with_ecosystem_locks_sync(
        self,
        ecosystems: tuple[EcosystemId, ...],
        work: Callable[[], str | None],
    ) -> str | None:
        ordered = tuple(sorted(set(ecosystems), key=lambda eco: _LOCK_ORDER[eco]))
        with ExitStack() as stack:
            for eco in ordered:
                lock_file = ecosystem_lock_path(eco)
                lock_file.parent.mkdir(parents=True, exist_ok=True)
                stack.enter_context(FileLock(str(lock_file), timeout=300))
            return work()

    async def _execute_operation(
        self,
        op: InfrastructureOperation,
        *,
        ecosystem: EcosystemId,
        name: str,
        action: HistoryAction,
        actor: Actor,
        previous_version: str | None,
        step_title: str,
        work: Callable[[Callable[[str, str], None]], str | None],
        lock_ecosystems: tuple[EcosystemId, ...] = (),
        repaired_dependencies: list[EcosystemId] | None = None,
    ) -> InfrastructureOperation:
        tracker = OperationTracker(self.store, self.events, op)
        loop = asyncio.get_running_loop()
        log_tail: list[str] = []
        lock_set: set[EcosystemId] = {*lock_ecosystems, ecosystem}
        ordered_locks: tuple[EcosystemId, ...] = tuple(
            sorted(lock_set, key=lambda eco: _LOCK_ORDER[eco])
        )

        def emit_threadsafe(line: str, stream: str) -> None:
            log_tail.append(line)
            if len(log_tail) > 200:
                log_tail.pop(0)
            loop.call_soon_threadsafe(tracker.log_text, line, stream)

        async with AsyncExitStack() as stack:
            for eco in ordered_locks:
                await stack.enter_async_context(self._locks[eco])
            base_params = dict(op.title_params or _operation_params(action, ecosystem, name))
            if tracker.row.state != "running":
                started_at = utc_now()
                running_key = _operation_progress_key(action, "running")
                tracker.put(
                    state="running",
                    progress=step_title,
                    progress_key=running_key,
                    progress_params=dict(base_params),
                    started_at=started_at,
                    current_step=0,
                    steps=[_running_step(step_title, running_key, base_params, started_at)],
                )
                self._notify_state_change()
            installed_version: str | None = None
            error_text: str | None = None
            canonical = canonical_name(ecosystem, name)
            try:
                installed_version = await run_sync(
                    self._run_with_ecosystem_locks_sync,
                    ordered_locks,
                    lambda: work(emit_threadsafe),
                )
            except Exception as exc:
                error_text = str(exc)
                logger.warning(
                    "Runtime package %s %s:%s failed: %s",
                    action,
                    ecosystem,
                    canonical,
                    error_text,
                )
                self.ledger.append(
                    RuntimePackageHistoryEntry(
                        id=new_entry_id(),
                        action=action,
                        ecosystem=ecosystem,
                        name=canonical,
                        version=None,
                        previous_version=previous_version,
                        actor=actor,
                        outcome="failed",
                        error=error_text,
                        operation_id=op.id,
                    )
                )
                self._unmark_active(op.id)
                self._notify_state_change()
                final_op = tracker.finish(
                    "failed",
                    f"{step_title} failed",
                    progress_key=_operation_progress_key(action, "failed"),
                    progress_params=dict(base_params),
                    error=error_text,
                    logs="\n".join(log_tail[-100:]),
                )
                return final_op

            recorded_action: HistoryAction = action
            if (
                action == "install"
                and previous_version is not None
                and installed_version is not None
                and installed_version != previous_version
            ):
                recorded_action = "update"

            done_text = (
                f"{step_title} completed ({installed_version})"
                if installed_version and action != "uninstall"
                else f"{step_title} completed"
            )
            done_params = dict(base_params)
            if installed_version and action not in {"uninstall", "repair"}:
                done_params["version"] = installed_version
            # If this operation bootstrapped a fresh runtime env (e.g. installing a Python
            # or npm package before first prep), record the newly-prepared defaults with
            # their real disk mtimes before appending this operation's own history entry.
            sync_exclude: set[tuple[EcosystemId, str]] | None = (
                {(ecosystem, canonical)}
                if (action == "restore" or (ecosystem == "browser" and action != "repair"))
                else None
            )
            await run_sync(lambda: self._sync_defaults_from_disk(exclude=sync_exclude))
            for dep_eco in repaired_dependencies or ():
                if dep_eco == ecosystem:
                    continue
                self.ledger.append(
                    RuntimePackageHistoryEntry(
                        id=new_entry_id(),
                        action="repair",
                        ecosystem=dep_eco,
                        name=dep_eco,
                        version=None,
                        previous_version=None,
                        actor=actor,
                        outcome="succeeded",
                        error=None,
                        operation_id=op.id,
                    )
                )
            self.ledger.append(
                RuntimePackageHistoryEntry(
                    id=new_entry_id(),
                    action=recorded_action,
                    ecosystem=ecosystem,
                    name=canonical,
                    version=installed_version if action not in {"uninstall", "repair"} else None,
                    previous_version=previous_version,
                    actor=actor,
                    outcome="succeeded",
                    error=None,
                    operation_id=op.id,
                )
            )
            self._unmark_active(op.id)
            self._notify_state_change()
            final_op = tracker.finish(
                "succeeded",
                done_text,
                progress_key=_operation_progress_key(action, "succeeded"),
                progress_params=done_params,
                logs="\n".join(log_tail[-100:]),
            )
            return final_op

    def _spawn(
        self,
        op_id: str,
        ecosystems: EcosystemId | tuple[EcosystemId, ...],
        action: HistoryAction,
        coro: Any,
    ) -> asyncio.Task[InfrastructureOperation]:
        eco_tuple = (ecosystems,) if isinstance(ecosystems, str) else ecosystems
        self._mark_active(op_id, eco_tuple, action)
        self._notify_state_change()
        task: asyncio.Task[InfrastructureOperation] = asyncio.create_task(coro)
        self._tasks[op_id] = task  # type: ignore[assignment]

        def _done(_t: asyncio.Task[InfrastructureOperation]) -> None:
            self._tasks.pop(op_id, None)
            self._unmark_active(op_id)

        task.add_done_callback(_done)
        return task

    async def start_install(
        self,
        ecosystem: EcosystemId,
        raw_name: str,
        raw_version: str | None = None,
        *,
        actor: Actor | None = None,
        wait: bool = False,
    ) -> InfrastructureOperation:
        """Validate and start an install operation (returns immediately unless ``wait=True``)."""
        name = validate_package_name(ecosystem, raw_name)
        version = validate_version_specifier(ecosystem, raw_version)
        resolved_actor = actor or Actor(kind="person")
        current, default_spec = await run_sync(self._find_package_sync, ecosystem, name)
        previous_version = current.version if current and current.state == "installed" else None
        restore_spec = (
            default_spec
            if (
                default_spec is not None
                and (current is None or current.state == "missing")
                and version is None
            )
            else None
        )
        canonical = canonical_name(ecosystem, name)
        affected = _affected_ecosystems(ecosystem, "install")
        phrase = _package_target_phrase(ecosystem, canonical, version)
        label = f"Installing {phrase}"
        op = self._create_operation(
            action="install",
            actor=resolved_actor,
            title=f"Install {phrase}",
            label=label,
            params=_operation_params("install", ecosystem, canonical, version),
            ecosystems=affected,
        )
        task = self._spawn(
            op.id,
            affected,
            "install",
            self._execute_operation(
                op,
                ecosystem=ecosystem,
                name=canonical,
                action="install",
                actor=resolved_actor,
                previous_version=previous_version,
                step_title=label,
                work=lambda emit: _run_package_install(
                    ecosystem, canonical, version, restore_spec, emit
                ),
                lock_ecosystems=affected,
            ),
        )
        return await task if wait else op

    async def start_uninstall(
        self,
        ecosystem: EcosystemId,
        raw_name: str,
        *,
        confirm: bool = False,
        actor: Actor | None = None,
        wait: bool = False,
    ) -> InfrastructureOperation:
        """Validate impact, check confirmation, and start an uninstall operation."""
        name = validate_package_name(ecosystem, raw_name)
        canonical = canonical_name(ecosystem, name)
        resolved_actor = actor or Actor(kind="person")
        current, default_spec = await run_sync(self._find_package_sync, ecosystem, canonical)
        if current is None or current.state != "installed":
            raise PackageNotFoundError(f"{ecosystem} package {canonical!r} is not installed")

        needs_confirm = default_spec is not None or bool(current.required_by)
        if needs_confirm and not confirm:
            impact_text = (
                current.impact
                or (default_spec.impact if default_spec else None)
                or f"Removing {canonical} may break tools that depend on it."
            )
            impact_key = (
                current.impact_key
                or (default_spec.impact_key if default_spec else None)
                or REQUIRED_BY_IMPACT_KEY
            )
            raise PackageImpactConfirmationRequired(
                RuntimePackageImpactError(
                    impact=impact_text,
                    impact_key=impact_key,
                    required_by=list(current.required_by),
                )
            )

        previous_version = current.version
        affected: tuple[EcosystemId, ...] = (ecosystem,)
        phrase = _package_target_phrase(ecosystem, canonical)
        label = f"Uninstalling {phrase}"
        op = self._create_operation(
            action="uninstall",
            actor=resolved_actor,
            title=f"Uninstall {phrase}",
            label=label,
            params=_operation_params("uninstall", ecosystem, canonical),
            ecosystems=affected,
        )

        def run_uninstall(emit: Callable[[str, str], None]) -> str | None:
            if ecosystem == "python":
                uninstall_python_package(canonical, emit=emit)
            elif ecosystem == "npm":
                uninstall_npm_package(canonical, emit=emit)
            else:
                uninstall_browser_chromium(emit=emit)
            return None

        task = self._spawn(
            op.id,
            ecosystem,
            "uninstall",
            self._execute_operation(
                op,
                ecosystem=ecosystem,
                name=canonical,
                action="uninstall",
                actor=resolved_actor,
                previous_version=previous_version,
                step_title=label,
                work=run_uninstall,
            ),
        )
        return await task if wait else op

    async def start_restore(
        self,
        ecosystem: EcosystemId,
        raw_name: str,
        *,
        actor: Actor | None = None,
        wait: bool = False,
    ) -> InfrastructureOperation:
        """Reinstall a pinned default package."""
        name = validate_package_name(ecosystem, raw_name)
        canonical = canonical_name(ecosystem, name)
        resolved_actor = actor or Actor(kind="person")
        current, default_spec = await run_sync(self._find_package_sync, ecosystem, canonical)
        if default_spec is None:
            raise PackageNotFoundError(
                f"{ecosystem} package {canonical!r} is not a default CLIO package and cannot be restored"
            )
        previous_version = current.version if current and current.state == "installed" else None
        affected = _affected_ecosystems(ecosystem, "restore")
        phrase = _package_target_phrase(ecosystem, canonical)
        label = f"Restoring default {phrase}"
        op = self._create_operation(
            action="restore",
            actor=resolved_actor,
            title=f"Restore default {phrase}",
            label=label,
            params=_operation_params("restore", ecosystem, canonical),
            ecosystems=affected,
        )
        task = self._spawn(
            op.id,
            affected,
            "restore",
            self._execute_operation(
                op,
                ecosystem=ecosystem,
                name=canonical,
                action="restore",
                actor=resolved_actor,
                previous_version=previous_version,
                step_title=label,
                work=lambda emit: _run_package_install(
                    ecosystem, canonical, None, default_spec, emit
                ),
                lock_ecosystems=affected,
            ),
        )
        return await task if wait else op

    async def start_repair(
        self,
        ecosystem: EcosystemId,
        *,
        actor: Actor | None = None,
        wait: bool = False,
    ) -> InfrastructureOperation:
        """Rebuild an ecosystem's runtime with all defaults plus active additions."""
        resolved_actor = actor or Actor(kind="person")
        defaults = defaults_catalog()
        default_keys = set(defaults.keys())
        active_additions = self.ledger.active_additions(ecosystem, default_keys=default_keys)
        python_additions = (
            self.ledger.active_additions("python", default_keys=default_keys)
            if ecosystem == "npm"
            else []
        )
        affected = _affected_ecosystems(ecosystem, "repair")
        repaired_dependencies: list[EcosystemId] = []
        eco_label = {
            "python": "Python runtime",
            "npm": "Node.js and npm runtime",
            "browser": "bundled Chromium",
        }[ecosystem]
        label = f"Repairing {eco_label}"
        op = self._create_operation(
            action="repair",
            actor=resolved_actor,
            title=f"Repair {eco_label}",
            label=label,
            params=_operation_params("repair", ecosystem, ecosystem),
            ecosystems=affected,
        )

        def run_repair(emit: Callable[[str, str], None]) -> str | None:
            if ecosystem == "python":
                return repair_python_ecosystem(active_additions=active_additions, emit=emit)
            if ecosystem == "npm":
                rebuilt_python = repair_npm_ecosystem(
                    active_additions=active_additions,
                    python_additions=python_additions,
                    emit=emit,
                )
                if rebuilt_python:
                    repaired_dependencies.append("python")
                return None
            return repair_browser_ecosystem(emit=emit)

        task = self._spawn(
            op.id,
            affected,
            "repair",
            self._execute_operation(
                op,
                ecosystem=ecosystem,
                name=ecosystem,
                action="repair",
                actor=resolved_actor,
                previous_version=None,
                step_title=label,
                work=run_repair,
                lock_ecosystems=affected,
                repaired_dependencies=repaired_dependencies,
            ),
        )
        return await task if wait else op

    def operation_error_message(self, op: InfrastructureOperation) -> str | None:
        return op.error
