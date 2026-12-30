"""The infrastructure store and runtime of one application."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def initialize_infrastructure_state(app: Any, state_root: Path) -> None:
    """Load the durable store of ``state_root`` and install it and its runtime on ``app.state``."""

    from clio_agent.gact.infrastructure.runtime import InfrastructureRuntime  # noqa: PLC0415
    from clio_agent.gact.infrastructure.served_defaults import (  # noqa: PLC0415
        ollama_context_default_lookup,
    )
    from clio_agent.gact.infrastructure.store import InfrastructureStore  # noqa: PLC0415
    from clio_agent.gact.infrastructure.transport import (  # noqa: PLC0415
        InfrastructureTransportRegistry,
    )
    from clio_agent.providers.capabilities.server_defaults import (  # noqa: PLC0415
        register_context_default_lookup,
    )

    durable_store = InfrastructureStore(state_root / "infrastructure.json")

    def update_state(target_id: str, state: str) -> None:
        try:
            durable_store.set_transport_state(target_id, state)
        except KeyError:
            return

    transports = InfrastructureTransportRegistry(update_state)
    app.state.infrastructure_store = durable_store
    app.state.infrastructure_transports = transports
    app.state.infrastructure_runtime = InfrastructureRuntime(durable_store, transports)
    # Discovery learns the default context a CLIO-deployed Ollama applies before
    # a model loads (no Ollama endpoint reports it).
    register_context_default_lookup("infrastructure", ollama_context_default_lookup(durable_store))


__all__ = ["initialize_infrastructure_state"]
