"""The scope an accepted MCP task is recorded under: who answers for its work.

A task's ``auth_scope`` is written when the server accepts the call and required again
before CLIO reattaches the task (after a restart, or when its connection stopped). It
names the server's identity -- its namespace, the plugin or connector it was declared
for, its address and the account CLIO reaches it with -- never how the server is
launched. A plugin update that changes the command, args, paths or timeouts keeps its
in-flight work reachable: the job lives on the server's side, and that server's own
``tasks/get`` confirms it still owns the task.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from clio_agent.tools.mcp_config import MCPServerSpec

#: ``CLIO_ACCOUNT_<PROVIDER>_FILE`` (``plugins.host_semantics.account_variable``).
_ACCOUNT_PREFIX, _ACCOUNT_SUFFIX = "CLIO_ACCOUNT_", "_FILE"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def server_scope(server: str, spec: MCPServerSpec | Mapping[str, Any] | None) -> str:
    """The scope of work on ``server`` declared by ``spec``.

    A mapping (a server without a declaration: its name and transport) is its own
    identity.
    """
    if not isinstance(spec, MCPServerSpec):
        return _digest(dict(spec or {}))
    return _digest(
        {
            "server": server,
            "transport": spec.transport,
            "source": spec.source,
            "connector": spec.connector,
            "url": spec.url,
            "connection": spec.auth.connection_id if spec.auth is not None else None,
            "accounts": {
                key: value
                for key, value in spec.env.items()
                if key.startswith(_ACCOUNT_PREFIX) and key.endswith(_ACCOUNT_SUFFIX)
            },
        }
    )


def recorded_scopes(server: str, spec: MCPServerSpec | Mapping[str, Any] | None) -> set[str]:
    """Every scope a task on ``server`` may carry under ``spec``: :func:`server_scope`,
    and the whole-declaration digest that tasks accepted before it were recorded with."""
    return {server_scope(server, spec), _digest(spec)}
