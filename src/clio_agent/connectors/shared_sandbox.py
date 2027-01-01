"""A person's server that runs beside the agent's commands with a key: asked about once.

On Windows without its newer sandbox a connector's server runs in a container of its own. One that
cannot runs in the sandbox of the agent's commands (:mod:`clio_agent.runtime.windows_containers`),
and they can read the key CLIO gives it while it runs. A server the person wrote into ``mcp.yaml``
always runs there, and they can read the values of its ``env``: CLIO cannot tell which of them are
keys, so the question names them all. The person is asked where they turn the connector on, and
for the others with the next message (:mod:`clio_agent.gact.connector_outside`). Until there is a
yes the server does not start (:func:`check`). The answer is kept in ``connectors.yaml`` for the
server as it is declared, like the one about running outside the sandbox.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clio_agent.connectors import outside_sandbox, state
from clio_agent.connectors.entries import PLACEHOLDER, Entry
from clio_agent.connectors.materialize import resolved
from clio_agent.connectors.outside_sandbox import Decision
from clio_agent.plugins.shared_sign_ins import NotAnsweredError

if TYPE_CHECKING:
    from clio_agent.tools.mcp_config import MCPServerSpec

logger = logging.getLogger(__name__)

__all__ = [
    "FIELD",
    "WRITTEN",
    "allow_for_now",
    "check",
    "decision",
    "forget",
    "named",
    "needed",
    "question",
    "record",
    "served",
    "waiting",
]

#: The stored choice's key.
FIELD = "shares_sandbox"
#: What the name of a server from a person's ``mcp.yaml`` is kept under, beside the connectors.
WRITTEN = "mcp.yaml:"
#: The variables CLIO adds to a saved server that a plugin brings along.
_OF_CLIO = frozenset({"PLUGIN_ROOT", "PLUGIN_DATA"})


@dataclass(frozen=True)
class _Written:
    """A server of a person's ``mcp.yaml``: the names of the values it is given, and what it is."""

    title: str
    values: tuple[str, ...]
    line: tuple[str, ...]
    #: A plugin brought it along, so it has a container where its program works in one.
    by_plugin: bool

    @property
    def key(self) -> str:
        """The fingerprint an answer is given for. Another value of a variable asks nothing."""
        shape = json.dumps([self.line, self.values])
        return hashlib.sha256(shape.encode("utf-8")).hexdigest()[:16]


#: Those this process has seen, by :func:`served`'s name for them.
_SEEN: dict[str, _Written] = {}
#: Servers that turned out, when they started, to run beside the commands.
_WAITING: set[str] = set()
#: Those allowed with nobody there, until CLIO ends.
_FOR_NOW: set[str] = set()
_LOCK = threading.Lock()


def served(spec: MCPServerSpec) -> str:
    """What the server ``spec`` is asked about by: its connector, or its name in ``mcp.yaml``;
    empty for a plugin's own, which its card is about, and for one at an address."""
    if spec.connector:
        return spec.connector
    if spec.transport != "stdio" or not (spec.saved_as or spec.source in ("user", "workspace")):
        return ""
    scope = "user" if spec.saved_as else spec.source
    name = f"{WRITTEN}{scope}:{spec.saved_as or spec.name}"
    values = tuple(sorted(set(spec.env) - _OF_CLIO))
    _SEEN[name] = _Written(
        spec.saved_as or spec.name, values, (spec.command, *spec.args), bool(spec.saved_as)
    )
    return name


def _keys(found: Entry | None) -> tuple[str, ...]:
    """The needs of ``found`` whose secret its program is given."""
    if found is None or found.is_url:
        return ()
    given = found.server.get("env") or {}
    told = {key for value in given.values() for key in PLACEHOLDER.findall(str(value))}
    return tuple(need.key for need in found.needs if need.kind == "secret" and need.key in told)


def _given(server: str) -> tuple[str, ...]:
    if server.startswith(WRITTEN):
        return _SEEN[server].values if server in _SEEN else ()
    return _keys(state.all_entries().get(server))


def _server_key(server: str) -> str:
    found = _SEEN.get(server)
    return found.key if found is not None else outside_sandbox.server_key(server)


def named(server: str) -> str:
    """What the person calls it."""
    if server in _SEEN:
        return _SEEN[server].title
    return str(getattr(state.all_entries().get(server), "name", "") or server)


def _what(server: str) -> str:
    """What it is given there, in words."""
    if not server.startswith(WRITTEN):
        return "its key"
    return f"the values you gave it ({', '.join(_given(server))})"


def question(server: str) -> tuple[str, str]:
    """The question about ``server``, and what the person needs to know to answer it."""
    asked = f"Let {named(server)}'s server run beside the agent's commands with {_what(server)}?"
    read = "those values" if server.startswith(WRITTEN) else "the key"
    return asked, (
        f"{asked} It does not run in a container of its own on this computer. While it runs, the "
        f"agent's commands and plugins' programs that run there can read {read}. Without your "
        "yes it does not start."
    )


def waiting() -> set[str]:
    """The servers of an ``mcp.yaml`` that did not start, since nobody answered yet."""
    with _LOCK:
        return {name for name in _WAITING if name.startswith(WRITTEN)}


def needed(server: str) -> bool:
    """Whether ``server`` would share what it is given here, and the person did not allow it."""
    from clio_agent.plugins.own_access import outside_containers  # noqa: PLC0415 - heavy

    if not _given(server) or _allowed(server):
        return False
    if server in _WAITING:
        return True
    if (written := _SEEN.get(server)) is not None:
        return not written.by_plugin or outside_containers(written.line)
    if outside_sandbox.allowed(server):
        return False  # it does not run in that sandbox at all
    found = resolved(state.all_entries()[server], state.choice(server).values)
    return outside_containers((str(found["command"]), *map(str, found["args"])))


def decision(server: str) -> Decision | None:
    """The person's answer for the server as it is now; ``None``: not asked."""
    stored: Any = state.field_value(server, FIELD)
    if not isinstance(stored, Mapping) or stored.get("server") != _server_key(server):
        return None
    value = stored.get("decision")
    return value if value in ("allow", "deny") else None


def record(server: str, value: Decision) -> None:
    """Keep the person's answer for the server as it is now."""
    state.set_field(server, FIELD, {"decision": value, "server": _server_key(server)})


def forget(server: str) -> None:
    """Take the answer back: the server does not start, and the person is asked again."""
    with _LOCK:
        _FOR_NOW.discard(server)
    state.set_field(server, FIELD, None)


def allow_for_now(server: str) -> None:
    """Allow it until CLIO ends, where a setting answered and no person saw the question."""
    with _LOCK:
        _FOR_NOW.add(server)


def _allowed(server: str) -> bool:
    return server in _FOR_NOW or decision(server) == "allow"


def check(server: str) -> tuple[str, ...]:
    """Let ``server`` start beside the agent's commands: what it shares there, by name.

    Raises:
        NotAnsweredError: It is given something, and the person did not allow that.
    """
    keys = tuple(f"{server}/{key}" for key in _given(server))
    if not keys or _allowed(server):
        return keys
    with _LOCK:
        _WAITING.add(server)
    refused = decision(server) == "deny"
    reason = "sign_in_not_shared" if refused else "sign_in_not_answered"
    logger.warning("server waits reason=%s server=%s", reason, server)
    again = (
        "change its entry in mcp.yaml"
        if server.startswith(WRITTEN)
        else "add it again in a conversation"
    )
    then = (
        f"You did not allow that. To be asked again, {again}."
        if refused
        else "CLIO asks you about it with your next message."
    )
    raise NotAnsweredError(
        f"{named(server)}'s server does not run in a container of its own on this computer, so "
        f"{_what(server)} could be read by the agent's commands while it runs. {then} "
        f"reason={reason}"
    )
