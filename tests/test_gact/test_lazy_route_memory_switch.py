"""The memory switches mount with their own group, whatever was requested before."""

from __future__ import annotations

from clio_agent.gact.lazy_routes import _route_tier
from clio_agent.gact.lazy_routes_tier2 import tier2_groups_for_path


def test_a_memory_switch_is_a_deferred_route_of_the_memory_group() -> None:
    """SABOTAGE: drop the ending rule and the first PUT after a start answers 404."""
    for path in ("/v1/workspaces/ws_1/memory", "/v1/sessions/sess_1/memory"):
        assert _route_tier(path, "PUT", b"") == 2
        assert tier2_groups_for_path(path) == ("memory_context",)


def test_chat_core_paths_keep_their_tier() -> None:
    assert _route_tier("/v1/workspaces/ws_1", "GET", b"") == 1
    assert _route_tier("/v1/sessions/sess_1/messages", "GET", b"") == 1
    assert _route_tier("/v1/memory/stats", "GET", b"") == 1
