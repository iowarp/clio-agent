"""Compatibility wrapper delegating plugin account grant sync to ``AuthEngine.grant_observer``."""

from __future__ import annotations

import asyncio
from typing import Any

from clio_agent.auth.engine import get_auth_engine
from clio_agent.auth.grant_sync import REFRESH_LEAD_S, SYNC_INTERVAL_S

__all__ = [
    "REFRESH_LEAD_S",
    "SYNC_INTERVAL_S",
    "start",
    "sync_account_grants",
    "sync_agent_github_cli",
]


def sync_account_grants(app: Any) -> None:
    """Write, refresh, or delete declared plugin grant files once (blocking)."""
    get_auth_engine(app).grant_observer.sync_once_blocking()


def sync_agent_github_cli(app: Any) -> None:
    """Keep the agent's ``gh`` account equal to the user's GitHub link (blocking)."""
    get_auth_engine(app).grant_observer.sync_once_blocking()


def start(app: Any) -> asyncio.Task[None]:
    """Start the unified ``AuthEngine`` grant-sync and expiry sweep loop."""
    return get_auth_engine(app).grant_observer.start()
