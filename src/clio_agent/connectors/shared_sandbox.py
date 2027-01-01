"""A connector's server that runs beside the agent's commands with a key: asked about once.

On Windows without its newer sandbox a connector's server runs in a container of its own. One that
cannot runs in the sandbox of the agent's commands (:mod:`clio_agent.runtime.windows_containers`),
and they can read the key CLIO gives it while it runs. So the person is asked where they turn the
connector on, and for one added before, with the next message that uses it
(:mod:`clio_agent.gact.connector_outside`). Until there is a yes the server does not start
(:func:`check`). The answer is kept in ``connectors.yaml`` for the connector and its server as it
is declared, like the one about running outside the sandbox.
"""

from __future__ import annotations

import logging
import threading

from clio_agent.connectors import outside_sandbox, state
from clio_agent.connectors.entries import PLACEHOLDER, Entry
from clio_agent.connectors.materialize import resolved
from clio_agent.connectors.outside_sandbox import Decision
from clio_agent.plugins.shared_sign_ins import NotAnsweredError

logger = logging.getLogger(__name__)

__all__ = ["FIELD", "allow_for_now", "check", "decision", "forget", "needed", "record"]

#: The stored choice's key.
FIELD = "shares_sandbox"
#: Connectors whose server turned out, when it started, to run beside the commands.
_WAITING: set[str] = set()
#: Those allowed with nobody there, until CLIO ends.
_FOR_NOW: set[str] = set()
_LOCK = threading.Lock()


def _keys(found: Entry | None) -> tuple[str, ...]:
    """The needs of ``found`` whose secret its program is given."""
    if found is None or found.is_url:
        return ()
    given = found.server.get("env") or {}
    named = {key for value in given.values() for key in PLACEHOLDER.findall(str(value))}
    return tuple(need.key for need in found.needs if need.kind == "secret" and need.key in named)


def needed(connector_id: str) -> bool:
    """Whether the connector's server would share a key here, and the person did not allow it."""
    from clio_agent.plugins.own_access import outside_containers  # noqa: PLC0415 - heavy

    found = state.all_entries().get(connector_id)
    if found is None or not _keys(found) or _allowed(connector_id):
        return False
    if outside_sandbox.allowed(connector_id):
        return False  # it does not run in that sandbox at all
    if connector_id in _WAITING:
        return True
    server = resolved(found, state.choice(connector_id).values)
    return outside_containers((str(server["command"]), *map(str, server["args"])))


def decision(connector_id: str) -> Decision | None:
    """The person's answer for the connector's current server; ``None``: not asked."""
    stored = state.field_value(connector_id, FIELD)
    server = outside_sandbox.server_key(connector_id)
    if not isinstance(stored, dict) or stored.get("server") != server:
        return None
    value = stored.get("decision")
    return value if value in ("allow", "deny") else None


def record(connector_id: str, value: Decision) -> None:
    """Keep the person's answer for the connector's current server."""
    server = outside_sandbox.server_key(connector_id)
    state.set_field(connector_id, FIELD, {"decision": value, "server": server})


def forget(connector_id: str) -> None:
    """Take the answer back: the server does not start, and the person is asked again."""
    with _LOCK:
        _FOR_NOW.discard(connector_id)
    state.set_field(connector_id, FIELD, None)


def allow_for_now(connector_id: str) -> None:
    """Allow it until CLIO ends, where a setting answered and no person saw the question."""
    with _LOCK:
        _FOR_NOW.add(connector_id)


def _allowed(connector_id: str) -> bool:
    return connector_id in _FOR_NOW or decision(connector_id) == "allow"


def check(connector_id: str) -> tuple[str, ...]:
    """Let the connector's server start beside the agent's commands: the keys it shares there.

    Raises:
        NotAnsweredError: It is given one, and the person did not allow that.
    """
    found = state.all_entries().get(connector_id)
    keys = tuple(f"{connector_id}/{key}" for key in _keys(found))
    if not keys or _allowed(connector_id):
        return keys
    with _LOCK:
        _WAITING.add(connector_id)
    refused = decision(connector_id) == "deny"
    reason = "sign_in_not_shared" if refused else "sign_in_not_answered"
    logger.warning("connector server waits reason=%s connector=%s", reason, connector_id)
    then = (
        "You did not allow that. To be asked again, add it again in a conversation."
        if refused
        else "CLIO asks you about it with your next message."
    )
    name = found.name if found is not None else connector_id
    raise NotAnsweredError(
        f"{name}'s server does not run in a container of its own on this computer, so its key "
        f"could be read by the agent's commands while it runs. {then} reason={reason}"
    )
