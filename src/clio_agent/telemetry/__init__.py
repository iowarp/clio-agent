"""Self-contained Plane B OpenTelemetry support line and local rollup store.

Operational telemetry (cost, tokens, cache hits, throughput, latency, errors,
capability counts, host posture) is strictly separate from Plane A provenance:
it subscribes only to ``ProjectedMetadataEvent`` (hard-capped at ``metadata``
tier) and is never registered in ``GET /v1/provenance/providers``.
"""

from clio_agent.telemetry.config import TelemetryConfig, load_telemetry_config, resolve_seat_id
from clio_agent.telemetry.exporter import TelemetryService, get_telemetry_service

__all__ = [
    "TelemetryConfig",
    "TelemetryService",
    "get_telemetry_service",
    "load_telemetry_config",
    "resolve_seat_id",
]
