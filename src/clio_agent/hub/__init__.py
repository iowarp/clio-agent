"""Self-contained Organization Hub package (OTLP/HTTP receiver, org rollups, policy server, case intake).

Enabled when ``hub.enabled = true`` (``CLIO_HUB_ENABLED=true``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio_agent.hub.ingest import ingest_otlp_logs, ingest_otlp_metrics, ingest_otlp_traces
    from clio_agent.hub.store import HubTelemetryStore, get_hub_store

__all__ = [
    "HubTelemetryStore",
    "get_hub_store",
    "ingest_otlp_logs",
    "ingest_otlp_metrics",
    "ingest_otlp_traces",
]


def __getattr__(name: str) -> Any:
    """Lazy-export Hub store/ingest so importing ``clio_agent.hub.routes`` never loads pyarrow."""
    if name in {"HubTelemetryStore", "get_hub_store"}:
        from clio_agent.hub import store  # noqa: PLC0415

        return getattr(store, name)
    if name in {"ingest_otlp_logs", "ingest_otlp_metrics", "ingest_otlp_traces"}:
        from clio_agent.hub import ingest  # noqa: PLC0415

        return getattr(ingest, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
