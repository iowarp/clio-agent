"""ARC Memory Layer - Agent Runtime Context (v0.2.0+)"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio_agent.arc.cache import LRUCache
    from clio_agent.arc.index import BTreeIndex
    from clio_agent.arc.memory import ARCMemory
    from clio_agent.arc.retrieval import ContextRetriever
    from clio_agent.arc.schema import (
        Context,
        Conversation,
        Invocation,
        Message,
        RoutingDecision,
        ToolCall,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ARCMemory": ("clio_agent.arc.memory", "ARCMemory"),
    "BTreeIndex": ("clio_agent.arc.index", "BTreeIndex"),
    "Context": ("clio_agent.arc.schema", "Context"),
    "ContextRetriever": ("clio_agent.arc.retrieval", "ContextRetriever"),
    "Conversation": ("clio_agent.arc.schema", "Conversation"),
    "Invocation": ("clio_agent.arc.schema", "Invocation"),
    "LRUCache": ("clio_agent.arc.cache", "LRUCache"),
    "Message": ("clio_agent.arc.schema", "Message"),
    "RoutingDecision": ("clio_agent.arc.schema", "RoutingDecision"),
    "ToolCall": ("clio_agent.arc.schema", "ToolCall"),
}

__all__ = [
    # Memory
    "ARCMemory",
    # Schemas
    "Context",
    "Conversation",
    "Invocation",
    "Message",
    "RoutingDecision",
    "ToolCall",
    # Cache & Index
    "LRUCache",
    "BTreeIndex",
    # Retrieval
    "ContextRetriever",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name), attr_name)
    globals()[name] = value
    return value
