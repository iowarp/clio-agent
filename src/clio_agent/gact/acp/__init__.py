"""ACP-first coding harness package for GACT."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from clio_agent.gact.acp.engines import list_engines, register_custom_engine, resolve_engine
from clio_agent.gact.acp.types import (
    AcpEngineSpec,
    AcpEngineStatus,
    AcpError,
    AcpTurnResult,
    AuthMode,
)

if TYPE_CHECKING:
    from clio_agent.gact.acp.model_proxy import AcpModelProxy
    from clio_agent.gact.acp.supervisor import AcpSupervisor

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AcpModelProxy": ("clio_agent.gact.acp.model_proxy", "AcpModelProxy"),
    "AcpSupervisor": ("clio_agent.gact.acp.supervisor", "AcpSupervisor"),
}


def __getattr__(name: str) -> Any:
    if (spec := _LAZY_EXPORTS.get(name)) is not None:
        mod_name, attr_name = spec
        return getattr(importlib.import_module(mod_name), attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AcpEngineSpec",
    "AcpEngineStatus",
    "AcpError",
    "AcpModelProxy",
    "AcpSupervisor",
    "AcpTurnResult",
    "AuthMode",
    "list_engines",
    "register_custom_engine",
    "resolve_engine",
]
