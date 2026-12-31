"""Plane B OpenTelemetry service: metadata subscriber, OTLP/HTTP 1.3 exporter, and local rollups."""

from __future__ import annotations

import logging
import shutil
import threading
from datetime import UTC, datetime
from typing import Any, Literal, cast

import httpx
from clio_schemas.telemetry import TelemetryStorageStatus

from clio_agent import conf, paths
from clio_agent.gact.provenance.jsonl_rotation import journal_storage_stats
from clio_agent.gact.provenance.tiers import ProjectedMetadataEvent
from clio_agent.provenance_config import configured_agentic_store, configured_jsonl_root
from clio_agent.runtime.certificates import tls_context
from clio_agent.telemetry.config import (
    TelemetryConfig,
    build_resource_attributes,
    load_telemetry_config,
    resolve_seat_id,
)
from clio_agent.telemetry.local_store import OperationalRollupStore
from clio_agent.telemetry.otel_mapping import OtelBatchAccumulator
from clio_agent.telemetry.spool import OtelDiskSpool, OtelSignalKind
from clio_agent.traceparent import TraceParent

logger = logging.getLogger(__name__)

_SERVICE_LOCK = threading.Lock()
_SERVICE_SINGLETON: TelemetryService | None = None


class TelemetryService:
    """Process-wide Plane B OpenTelemetry service.

    Subscribes to ``ProvenanceDispatcher.subscribe_metadata()`` so it receives
    ONLY ``ProjectedMetadataEvent`` (constructive metadata tier, hard ceiling).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._accumulator = OtelBatchAccumulator()
        self._local_store = OperationalRollupStore(
            paths.user_data_dir() / "telemetry" / "local_rollups.sqlite",
            scope="local",
        )
        cfg = load_telemetry_config()
        self._spool = OtelDiskSpool(
            spool_dir=paths.user_data_dir() / "telemetry" / "spool",
            max_mb=cfg.spool_max_mb,
            max_age_days=cfg.spool_max_age_days,
        )
        self._stop_event = threading.Event()
        self._flush_thread: threading.Thread | None = None
        self._last_export_ok_at: str = ""
        self._last_export_error: str = ""
        self._exported_batches: int = 0
        self._spooled_batches: int = 0
        self._started = False

    @property
    def local_store(self) -> OperationalRollupStore:
        return self._local_store

    @property
    def spool(self) -> OtelDiskSpool:
        return self._spool

    def ensure_started(self) -> None:
        """Start background periodic flush loop if not already running."""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop_event.clear()
            self._flush_thread = threading.Thread(
                target=self._flush_loop,
                name="clio-otel-flush",
                daemon=True,
            )
            self._flush_thread.start()

    def stop(self) -> None:
        """End the periodic flush, and send what was recorded since the last one.

        What cannot be sent is kept in the spool, for the next server on this home.
        """
        self._stop_event.set()
        try:
            self.flush_now()
        except Exception as exc:  # noqa: BLE001 - telemetry never fails a shutdown
            logger.warning(
                "the last telemetry was not exported reason=telemetry_final_flush_failed error=%r",
                exc,
            )
        with self._lock:
            thread, self._flush_thread, self._started = self._flush_thread, None, False
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def join_trace(self, turn_id: str, parent: TraceParent) -> None:
        """Export the spans of ``turn_id`` in ``parent``'s trace."""
        with self._lock:
            self._accumulator.join_trace(turn_id, parent)

    def _flush_loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = load_telemetry_config()
            if self._stop_event.wait(timeout=cfg.flush_interval_s):
                break
            try:
                self.flush_now()
            except Exception as exc:
                logger.debug("telemetry_flush_loop_error error=%s", exc)

    def on_metadata_event(self, event: ProjectedMetadataEvent) -> None:
        """Handle one constructive ``ProjectedMetadataEvent`` from ``ProvenanceDispatcher``."""
        self.ensure_started()
        cfg = load_telemetry_config()
        seat_id = resolve_seat_id(
            cfg.identity_mode,
            org_unit=cfg.org_unit,
            subject_id=cfg.subject_id,
        )
        # Always populate local offline rollups (This CLIO scope)
        try:
            self._local_store.record_metadata_event(
                event,
                seat_id=seat_id,
                org_unit=cfg.org_unit,
                rollout_ring=cfg.rollout_ring,
            )
        except Exception as exc:
            logger.debug("telemetry_local_rollup_error error=%s", exc)

        # Accumulate OTLP spans/metrics when remote export is enabled
        if cfg.enabled:
            with self._lock:
                self._accumulator.record_metadata_event(
                    event,
                    org_unit=cfg.org_unit,
                    rollout_ring=cfg.rollout_ring,
                    include_traces="traces" in cfg.signals,
                )

    def emit_lifecycle_log(self, event_name: str, attributes: dict[str, Any] | None = None) -> None:
        """Emit an allow-listed out-of-session daemon/policy lifecycle OTel log."""
        cfg = load_telemetry_config()
        if not cfg.enabled or "logs" not in cfg.signals:
            return
        with self._lock:
            self._accumulator.record_lifecycle_log(event_name, dict(attributes or {}))

    def record_runtime_health(self, subsystem: str, posture: str) -> None:
        """Record a host subsystem posture gauge locally and for OTLP export."""
        cfg = load_telemetry_config()
        seat_id = resolve_seat_id(
            cfg.identity_mode,
            org_unit=cfg.org_unit,
            subject_id=cfg.subject_id,
        )
        try:
            self._local_store.record_host_health(seat_id, subsystem, posture)
        except Exception:
            pass
        if cfg.enabled:
            with self._lock:
                self._accumulator.record_runtime_health(subsystem, posture)

    def record_secret_store_health(self) -> str:
        """Record the active ``secret_store`` subsystem posture for Fleet Health."""
        try:
            from clio_agent.vault import get_vault  # noqa: PLC0415

            p = get_vault().posture()
            if p.active_backend == "policy_blocked":
                posture = "error"
            elif p.active_backend == "os_keyring" or (
                p.active_backend == "encrypted_file" and not p.locked
            ):
                posture = "healthy"
            else:
                posture = "degraded"
        except Exception:  # noqa: BLE001
            posture = "error"
        self.record_runtime_health("secret_store", posture)
        return posture

    def _send_otlp(
        self,
        cfg: TelemetryConfig,
        signal: OtelSignalKind,
        payload: dict[str, Any],
    ) -> bool:
        if cfg.otlp_protocol not in {"", "http/json"}:
            self._last_export_error = f"unsupported_otlp_protocol:{cfg.otlp_protocol}"
            return False
        url = cfg.signal_endpoint(signal)
        if not url:
            return False
        headers = cfg.signal_headers(signal)
        headers["Content-Type"] = "application/json"
        if cfg.auth_token and not any(k.lower() == "authorization" for k in headers):
            headers["Authorization"] = f"Bearer {cfg.auth_token}"
        try:
            resp = httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=cfg.export_timeout_s,
                verify=tls_context(),
            )
            if 200 <= resp.status_code < 300:
                self._last_export_ok_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._last_export_error = ""
                self._exported_batches += 1
                return True
            self._last_export_error = f"http_{resp.status_code}"
            return False
        except Exception as exc:
            self._last_export_error = type(exc).__name__
            return False

    def flush_now(self) -> dict[str, Any]:
        """Drain accumulated OTLP payloads, export to collector (or spool on outage), and drain spool."""
        cfg = load_telemetry_config()
        if not cfg.enabled:
            st = self._spool.stats()
            return {
                "enabled": False,
                "exported": 0,
                "spooled": 0,
                "drained_from_spool": 0,
                "queued_bytes": st.queued_bytes,
            }

        spool_stats = self._spool.stats()
        with self._lock:
            self._accumulator.record_spool_bytes(
                spool_stats.queued_bytes,
                spool_stats.failed_batches,
            )
            resource_attrs = build_resource_attributes(cfg)
            payloads = self._accumulator.drain_otlp_payloads(
                resource_attrs,
                signals=cfg.signals,
            )

        # First drain previously spooled batches in FIFO order
        drain_res = self._spool.drain(lambda sig, body: self._send_otlp(cfg, sig, body))

        exported = 0
        spooled = 0
        behind = drain_res["failed"] > 0
        for signal, body in payloads.items():
            sig = cast(OtelSignalKind, signal)
            # A batch that failed is ahead of this one: enqueue to preserve order, and do
            # not wait out the collector's timeout again.
            if behind:
                self._spool.enqueue(sig, body)
                self._spooled_batches += 1
                spooled += 1
                continue
            if self._send_otlp(cfg, sig, body):
                exported += 1
            else:
                behind = True
                self._spool.enqueue(sig, body)
                self._spooled_batches += 1
                spooled += 1

        after = self._spool.stats()
        return {
            "enabled": True,
            "collector_url": cfg.collector_url,
            "exported": exported,
            "spooled": spooled,
            "drained_from_spool": drain_res["sent"],
            "failed_spool_batches": after.failed_batches,
            "queued_bytes": after.queued_bytes,
            "last_export_ok_at": self._last_export_ok_at,
            "last_export_error": self._last_export_error,
        }

    def storage_status(self) -> TelemetryStorageStatus:
        """Return ``TelemetryStorageStatus`` for settings/hygiene views."""
        cfg = load_telemetry_config()
        store_raw = configured_agentic_store()
        agentic_store: Literal["native", "flowcept"] = (
            "flowcept" if store_raw == "flowcept" else "native"
        )
        artifacts_raw = (
            conf.resolve(
                "provenance.artifacts.provider",
                env="CLIO_PROVENANCE_ARTIFACTS_PROVIDER",
                default="native",
                cast=conf.as_str,
            )
            .strip()
            .lower()
        )
        artifacts_provider: Literal["native", "cmf"] = "cmf" if artifacts_raw == "cmf" else "native"

        j_stats = journal_storage_stats(configured_jsonl_root())
        native_max_total_mb = max(
            1,
            conf.resolve(
                "provenance.agentic.native.max_total_mb",
                env="CLIO_PROVENANCE_NATIVE_MAX_TOTAL_MB",
                default=1024,
                cast=conf.as_int,
            ),
        )
        native_retention_days = max(
            1,
            conf.resolve(
                "provenance.agentic.native.retention_days",
                env="CLIO_PROVENANCE_NATIVE_RETENTION_DAYS",
                default=30,
                cast=conf.as_int,
            ),
        )
        fc_max_mb = max(
            1,
            conf.resolve(
                "provenance.agentic.flowcept.spool_max_mb",
                env="CLIO_PROVENANCE_FLOWCEPT_SPOOL_MAX_MB",
                default=256,
                cast=conf.as_int,
            ),
        )

        # Flowcept spool bytes on disk (read-only inspection)
        fc_dir = paths.user_data_dir() / "provenance" / "flowcept_spool"
        fc_bytes = 0
        fc_segs = 0
        if fc_dir.exists():
            for seg in fc_dir.glob("spool_*.wal"):
                try:
                    fc_bytes += seg.stat().st_size
                    fc_segs += 1
                except OSError:
                    pass

        spool_stats = self._spool.stats()
        try:
            free_mb = int(shutil.disk_usage(paths.user_data_dir()).free // (1024 * 1024))
        except OSError:
            free_mb = 0

        return TelemetryStorageStatus(
            agentic_store=agentic_store,
            artifacts_provider=artifacts_provider,
            native_active_bytes=int(j_stats.get("active_bytes", 0)),
            native_rotated_bytes=int(j_stats.get("zst_bytes", 0)),
            native_rotated_segments=int(j_stats.get("zst_segments", 0)),
            native_max_total_mb=native_max_total_mb,
            native_retention_days=native_retention_days,
            flowcept_spool_bytes=fc_bytes,
            flowcept_spool_segments=fc_segs,
            flowcept_spool_max_mb=fc_max_mb,
            flowcept_confirmation_status=(
                "disabled"
                if agentic_store != "flowcept"
                else ("pending" if fc_segs else "confirmed")
            ),
            otel_enabled=cfg.enabled,
            otel_spool_queued_bytes=spool_stats.queued_bytes,
            otel_spool_failed_batches=spool_stats.failed_batches,
            otel_spool_max_mb=cfg.spool_max_mb,
            otel_spool_max_age_days=cfg.spool_max_age_days,
            free_disk_mb=max(0, free_mb),
        )

    def runtime_status(self) -> dict[str, Any]:
        """Combined status payload for ``GET /v1/telemetry/status`` and ``GET /v1/health``."""
        cfg = load_telemetry_config()
        storage = self.storage_status().model_dump(mode="json")
        signal_endpoints = {
            sig: ep for sig in ("traces", "metrics", "logs") if (ep := cfg.signal_endpoint(sig))
        }
        return {
            **storage,
            "collector_url": cfg.collector_url,
            "collector_source": cfg.collector_source,
            "otlp_protocol": cfg.otlp_protocol,
            "signal_endpoints": signal_endpoints,
            "signals": list(cfg.signals),
            "identity_mode": cfg.identity_mode,
            "org_unit": cfg.org_unit,
            "rollout_ring": cfg.rollout_ring,
            "deployment_mode": cfg.deployment_mode,
            "exported_batches": self._exported_batches,
            "spooled_batches": self._spooled_batches,
            "last_export_ok_at": self._last_export_ok_at,
            "last_export_error": self._last_export_error,
        }


def get_telemetry_service() -> TelemetryService:
    """Return the process-wide ``TelemetryService`` singleton."""
    global _SERVICE_SINGLETON  # noqa: PLW0603
    with _SERVICE_LOCK:
        if _SERVICE_SINGLETON is None:
            _SERVICE_SINGLETON = TelemetryService()
        return _SERVICE_SINGLETON


def stop_telemetry() -> None:
    """:meth:`TelemetryService.stop`, for a process that has one."""
    service = _SERVICE_SINGLETON
    if service is not None:
        service.stop()
