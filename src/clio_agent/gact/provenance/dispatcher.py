"""Bounded off-turn fan-out for semantic provenance providers."""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, cast

from clio_agent.gact.provenance.deferred import ProviderUnavailableError
from clio_agent.gact.provenance.protocol import (
    ExecutionProvenanceReader,
    ProvenanceProvider,
    ProviderHealth,
    ProviderReceipt,
)
from clio_agent.gact.provenance.tiers import (
    PrivacyTier,
    ProjectedMetadataEvent,
    effective_tier,
    normalize_tier,
    project_event_for_tier,
)

if TYPE_CHECKING:
    from clio_agent.gact.semantic_events import SemanticEvent

logger = logging.getLogger(__name__)


class _ProviderWorker:
    """One bounded queue and worker for one provider."""

    def __init__(
        self,
        provider: ProvenanceProvider,
        *,
        queue_size: int,
        privacy_tier: PrivacyTier | None = None,
        policy_max_tier: PrivacyTier | None = None,
        org_id_patterns: tuple[str, ...] = (),
        session_salt: str = "",
    ) -> None:
        self.provider = provider
        self.queue: queue.Queue[SemanticEvent | None] = queue.Queue(maxsize=queue_size)
        default_tier = normalize_tier(
            str(getattr(provider, "default_tier", "full") or "full"), default="full"
        )
        max_allowed = normalize_tier(
            str(getattr(provider, "max_allowed_tier", "full") or "full"), default="full"
        )
        self.effective_tier: PrivacyTier = effective_tier(
            configured_tier=privacy_tier or default_tier,
            max_allowed_tier=max_allowed,
            policy_max_tier=policy_max_tier,
        )
        self._org_id_patterns = org_id_patterns
        self._session_salt = session_salt
        # flush_durable/flush_note are OPTIONAL provider instance attributes
        # (not part of the required Protocol surface -- only the flush()
        # METHOD is required) read ONCE here, at construction, since they are
        # a static property of the provider instance, not something that
        # changes call to call. Default True/"" is the honest stance for a
        # provider that does not set them (its emit() is already
        # synchronous, so an unstated flush() returning immediately IS a
        # real barrier); a provider with a genuine gap (Flowcept, a
        # factory-wrapped backend with no flush) sets flush_durable=False
        # with a flush_note explaining why, surfaced verbatim via
        # ProviderHealth/GET /v1/provenance/providers.
        self.health = ProviderHealth(
            name=provider.name,
            queryable=provider.queryable,
            durable=provider.durable,
            flush_durable=bool(getattr(provider, "flush_durable", True)),
            flush_note=str(getattr(provider, "flush_note", "") or ""),
        )
        self._lock = threading.Lock()
        # Watermark for flush(): wait for events submitted BEFORE the call, never for an
        # idle queue (Queue.join starves a reader while a turn keeps emitting).
        self._progress = threading.Condition()
        self._submitted = 0
        self._processed = 0
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"ProvenanceProvider-{provider.name}",
            daemon=True,
        )
        self._thread.start()

    def submit(self, event: SemanticEvent) -> ProviderReceipt:
        """Enqueue without blocking the semantic highway.

        Applies the dispatcher privacy gate before enqueueing. Counts
        ``queued``, never ``accepted``: this call only proves the event
        reached the queue. Whether the provider actually wrote it is decided in
        :meth:`_run`, where the provider's own outcome is known.
        """
        if self._closed:
            with self._lock:
                self.health.failed += 1
                self.health.status = "unavailable"
                self.health.last_error = "provider worker is closed"
            return ProviderReceipt.FAILED
        projected: SemanticEvent = event
        if self.effective_tier != "full":
            result = project_event_for_tier(
                event,
                self.effective_tier,
                org_id_patterns=self._org_id_patterns,
                session_salt=self._session_salt,
            )
            if result is None:
                with self._lock:
                    self.health.filtered += 1
                return ProviderReceipt.FILTERED
            if isinstance(result, ProjectedMetadataEvent):
                projected = result.to_semantic_event()
            else:
                projected = result
        try:
            # Counted under the same lock as the put, so the count order is the queue order.
            with self._progress:
                self.queue.put_nowait(projected)
                self._submitted += 1
        except queue.Full:
            with self._lock:
                self.health.overflow += 1
                self.health.status = "degraded"
                self.health.last_error = "provider queue overflow"
            return ProviderReceipt.OVERFLOW
        with self._lock:
            self.health.queued += 1
        return ProviderReceipt.ACCEPTED

    def snapshot(self) -> ProviderHealth:
        """Return a race-safe health copy.

        A deferred provider (F047) that is still detached reports
        ``unavailable`` with its attach error even before any event failed.
        """
        recheck = getattr(self.provider, "recheck", None)
        attached = bool(recheck()) if callable(recheck) else False
        reason = str(getattr(self.provider, "unavailable_reason", "") or "")
        with self._lock:
            if (
                attached
                and self.health.status == "unavailable"
                and self.health.last_error.startswith("provider_unavailable:")
            ):
                # Events failed while detached; the recheck attached it since.
                self.health.status = "ready"
                self.health.last_error = ""
            if reason:
                return replace(
                    self.health,
                    queue_depth=self.queue.qsize(),
                    status="unavailable",
                    last_error=f"provider_unavailable: {reason}",
                )
            return replace(self.health, queue_depth=self.queue.qsize())

    def _run(self) -> None:
        while True:
            event = self.queue.get()
            try:
                if event is None:
                    return
                try:
                    receipt = self.provider.emit(event)
                    with self._lock:
                        # The provider's OWN outcome decides the counter. A
                        # provider that returns nothing has no way to report a
                        # filter, so a returning emit is a write.
                        if receipt == ProviderReceipt.FILTERED:
                            self.health.filtered += 1
                        else:
                            self.health.accepted += 1
                        if self.health.status == "unavailable":
                            # A deferred provider attached late (F047).
                            self.health.status = "ready"
                except ProviderUnavailableError as exc:
                    with self._lock:
                        self.health.failed += 1
                        self.health.status = "unavailable"
                        self.health.last_error = str(exc)
                except Exception as exc:  # noqa: BLE001 - downstream cannot kill the worker
                    with self._lock:
                        self.health.failed += 1
                        first_failure = self.health.failed == 1
                        self.health.status = "degraded"
                        self.health.last_error = f"{type(exc).__name__}: {exc}"
                    if first_failure:
                        # No-silent-fallback: health captured this, but nothing
                        # read health during the CMF qualification and the
                        # zero-edges outcome went unnoticed (#1247). First
                        # failure per worker is LOUD; the rest stay counters.
                        logger.warning(
                            "provenance provider %s degraded on emit "
                            "(event_type=%s): %s: %s -- further failures are "
                            "counted in health only",
                            getattr(self.provider, "name", "?"),
                            getattr(event, "event_type", "?"),
                            type(exc).__name__,
                            exc,
                        )
            finally:
                self.queue.task_done()
                with self._progress:
                    self._processed += 1
                    self._progress.notify_all()

    def flush(self) -> None:
        """Block until every accepted event is processed AND, per this
        provider's own stated guarantee, actually persisted.

        ``queue.join()`` alone only proves ``provider.emit()`` returned for
        every accepted event — it says nothing about that provider's OWN
        downstream persistence. ``provider.flush()`` (REQUIRED by the
        Protocol) is the second, provider-owned half of the guarantee.
        Contained exactly like :meth:`_run` contains a raising ``emit``: a
        raising ``flush()`` is recorded in health, logged loudly on first
        occurrence, and never aborts a SIBLING provider's join/flush (an
        arbitrary user-supplied ``CLIO_SEMANTIC_TRACE_FACTORY`` backend is
        reachable here, so this must not be allowed to propagate into an API
        response or skip the rest of ``ProvenanceDispatcher.flush()``'s
        loop).
        """
        with self._progress:
            target = self._submitted
            self._progress.wait_for(lambda: self._processed >= target)
        try:
            self.provider.flush()
        except Exception as exc:  # noqa: BLE001 - a raising flush must not crash the caller or skip siblings
            with self._lock:
                self.health.failed += 1
                first_failure = self.health.failed == 1
                self.health.status = "degraded"
                self.health.last_error = f"{type(exc).__name__}: {exc}"
            if first_failure:
                # Mirrors _run's loud-first-failure posture (#1247): health
                # captures every occurrence, but nothing reads health unless
                # asked, so the FIRST failure per worker is also logged.
                logger.warning(
                    "provenance provider %s degraded on flush: %s: %s -- "
                    "further failures are counted in health only",
                    getattr(self.provider, "name", "?"),
                    type(exc).__name__,
                    exc,
                )

    def close(self) -> None:
        """Drain accepted events and close the provider exactly once."""
        if self._closed:
            return
        self._closed = True
        self.queue.join()
        self.queue.put(None)
        self._thread.join(timeout=10.0)
        try:
            self.provider.close()
        except Exception as exc:  # noqa: BLE001 - health carries teardown failures
            with self._lock:
                self.health.failed += 1
                self.health.status = "degraded"
                self.health.last_error = f"{type(exc).__name__}: {exc}"


class ProvenanceDispatcher:
    """SemanticTraceBackend-compatible bounded provider dispatcher."""

    def __init__(
        self,
        providers: list[ProvenanceProvider],
        *,
        queue_size: int = 4096,
        provider_tiers: dict[str, PrivacyTier] | None = None,
        policy_max_remote_tier: PrivacyTier | None = None,
        org_id_patterns: tuple[str, ...] = (),
        session_salt: str = "",
    ) -> None:
        self.name = providers[0].name if len(providers) == 1 else "provenance"
        if len(providers) == 1:
            provider = providers[0]
            # The legacy Python factory backend exposed these two inspection
            # attributes directly. Retain them when the dispatcher wraps the
            # sole provider so this migration does not break existing callers.
            if hasattr(provider, "config"):
                self.config = provider.config  # type: ignore[attr-defined]
            if hasattr(provider, "default_root"):
                self.default_root = provider.default_root  # type: ignore[attr-defined]
        tier_map = provider_tiers or {}
        self._session_salt = session_salt
        self._metadata_subscribers_lock = threading.Lock()
        self._metadata_subscribers: list[Callable[[ProjectedMetadataEvent], None]] = []
        self._metadata_subscriber_warned = False
        self._workers = {
            provider.name: _ProviderWorker(
                provider,
                queue_size=queue_size,
                privacy_tier=tier_map.get(provider.name),
                policy_max_tier=(
                    policy_max_remote_tier if provider.name not in {"jsonl", "native"} else None
                ),
                org_id_patterns=org_id_patterns,
                session_salt=session_salt if provider.name not in {"jsonl", "native"} else "",
            )
            for provider in providers
        }
        # Thin hook: wire Plane B OpenTelemetry subscriber (metadata-only allow-list).
        try:
            from clio_agent.telemetry.exporter import get_telemetry_service  # noqa: PLC0415

            self.subscribe_metadata(get_telemetry_service().on_metadata_event)
        except Exception as exc:
            logger.debug("telemetry_subscriber_attach_skipped error=%s", exc)

    def subscribe_metadata(self, consumer: Callable[[ProjectedMetadataEvent], None]) -> None:
        """Attach a Plane B telemetry consumer that receives ``ProjectedMetadataEvent`` only.

        Metadata subscribers are never exposed as provenance providers.
        """
        with self._metadata_subscribers_lock:
            if consumer not in self._metadata_subscribers:
                self._metadata_subscribers.append(consumer)

    def unsubscribe_metadata(self, consumer: Callable[[ProjectedMetadataEvent], None]) -> None:
        """Detach a previously registered Plane B metadata consumer."""
        with self._metadata_subscribers_lock:
            if consumer in self._metadata_subscribers:
                self._metadata_subscribers.remove(consumer)

    @property
    def provider_names(self) -> tuple[str, ...]:
        """Configured provider names in deterministic order."""
        return tuple(self._workers)

    @property
    def replay_paths(self) -> tuple[Path, ...]:
        """Durable journal roots exposed by replay-capable providers.

        Registry rebuilders must not reach through the dispatcher's private
        workers.  Providers publish their own replay roots and this adapter
        preserves them when provenance fan-out is enabled.
        """
        paths: list[Path] = []
        for worker in self._workers.values():
            for raw_path in getattr(worker.provider, "replay_paths", ()):
                path = raw_path if isinstance(raw_path, Path) else Path(str(raw_path))
                if path not in paths:
                    paths.append(path)
        return tuple(paths)

    @property
    def durable(self) -> bool:
        """Whether a replay-capable provider is configured."""
        return any(worker.provider.durable for worker in self._workers.values())

    def emit(self, event: SemanticEvent) -> None:
        """Fan out without blocking on any provider."""
        for worker in self._workers.values():
            worker.submit(event)
        with self._metadata_subscribers_lock:
            subscribers = tuple(self._metadata_subscribers)
        if subscribers:
            projected = ProjectedMetadataEvent.from_semantic_event(
                event, session_salt=self._session_salt
            )
            for consumer in subscribers:
                try:
                    consumer(projected)
                except Exception as exc:  # noqa: BLE001 - telemetry consumer cannot disrupt turns
                    if not self._metadata_subscriber_warned:
                        self._metadata_subscriber_warned = True
                        logger.warning(
                            "telemetry metadata subscriber failed (event_type=%s): %s: %s",
                            event.event_type,
                            type(exc).__name__,
                            exc,
                        )

    def session_events(self, session_id: str) -> Iterator[dict[str, Any]]:
        """Read the first complete local journal, draining its dispatcher queue.

        Recovery needs full records in append order, rather than a downstream
        analytics projection. Providers without a journal reader are not used.
        Never combine fan-out copies, which would duplicate or reorder mutations.
        """
        for worker in self._workers.values():
            reader = getattr(worker.provider, "session_events", None)
            if callable(reader):
                worker.flush()
                yield from cast(Callable[[str], Iterator[dict[str, Any]]], reader)(session_id)
                return

    def flush(self) -> None:
        """Wait until every accepted event is processed and, PER PROVIDER, as
        durably persisted as that provider can honestly promise.

        This is NOT a uniform hard barrier across every configured
        provider — check ``health()[...]["flush_durable"]`` (surfaced at
        ``GET /v1/provenance/providers``) to know which providers this call
        actually guarantees:

        * ``flush_durable=True`` (jsonl; native/CMF artifact providers): a
          returning ``flush()`` IS a real synchronous-persistence barrier
          for that provider — the #1247 CI regression this fixed (jsonl's
          own writer is async behind ``emit()``; the old ``queue.join()``-only
          implementation only proved hand-off, not persistence).
        * ``flush_durable=False`` (Flowcept; a factory backend with no
          ``flush``): this call still RUNS that provider's ``flush()`` (an
          honest no-op) but does NOT guarantee its buffered delivery has
          landed — a caller reading through that provider's own query path
          right after ``flush()`` can still race it (see
          ``routes/provenance.py``'s execution-provenance read).

        A provider whose ``flush()`` raises is CONTAINED per-provider
        (:meth:`_ProviderWorker.flush`) so one bad provider's failure never
        escapes into a caller (e.g. an API response) and never skips the
        join/flush of the OTHER configured providers.
        """
        for worker in self._workers.values():
            worker.flush()

    def forget_session(self, session_id: str) -> int:
        """Delete a deleted conversation's records from every provider that keeps them.

        Each worker's accepted events are drained first so none lands after the
        delete. Returns how many providers removed something; a provider without
        ``forget_session`` (an external service) keeps what it already received.
        """
        removed = 0
        for worker in self._workers.values():
            forget = getattr(worker.provider, "forget_session", None)
            if callable(forget):
                worker.flush()
                removed += bool(forget(session_id))
        return removed

    def close(self) -> None:
        """Drain and close every provider."""
        for worker in self._workers.values():
            worker.close()

    def health(self) -> list[dict[str, object]]:
        """Return bounded provider status rows."""
        return [worker.snapshot().to_dict() for worker in self._workers.values()]

    def reader(self, name: str) -> ExecutionProvenanceReader | None:
        """Return a configured provider's optional query capability."""
        worker = self._workers.get(name)
        provider = worker.provider if worker is not None else None
        return provider if isinstance(provider, ExecutionProvenanceReader) else None
