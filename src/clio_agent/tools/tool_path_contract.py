"""Which arguments of a tool are paths, and on which machine, as its server declares them.

CLIO cannot tell from an argument's name or value whether ``/data/run.vti`` is a file on
the machine CLIO runs on, a file on the remote machine a server works on, or no file at
all. A server says so in the private ``_meta`` of the tool definition::

    _meta["ai.iowarp.clio/paths"] = {
        "path": {"machine": "remote", "access": "read", "host": "node08"},
        "out": {"machine": "local", "access": "write"},
    }

``machine`` is ``local`` (the machine CLIO runs on), ``remote`` (another machine the server
reaches; ``host`` optionally names it, for display) or ``none`` (path-shaped, but no file,
for example a name inside a dataset). ``access`` is ``read`` (the default) or ``write``.

Some tools pick the machine per call through another argument: a server address, a host,
a session. Such an entry names that argument in ``remote_when_set``::

    "path": {"machine": "local", "access": "read", "remote_when_set": "pvserver"}

When the call sets ``pvserver`` to a non-empty string, ``path`` is on the remote machine
that argument reaches (machine ``remote``, ``host`` the argument's value, for display).
When the call leaves it unset, empty or not a string, the entry's own ``machine`` and
``host`` apply. ``access`` is the entry's either way. ``remote_when_set`` names a
top-level argument.

A path inside an object argument is declared by its dotted key, for example
``"view.path"`` for ``arguments["view"]["path"]``. CLIO looks up the exact top-level key
first (an argument may have a dot in its name), then walks the nested objects; a missing
step, or a step that is not an object, means the path is not set in this call.

The contract is honoured where CLIO reasons about a call's files: folder access
(:mod:`clio_agent.gact.folder_access`), provenance
(:mod:`clio_agent.gact.artifacts.external_inputs`, ``declared_path_edges``,
``transform_edges``) and the sandbox note on a confined server's failed call
(:mod:`clio_agent.gact.artifacts.violations`). Every reader passes the call's arguments
to :func:`call_paths`, the one place an entry is resolved against them (its value by
:func:`argument_value`, its machine by :meth:`DeclaredPath.for_call`), so all of them see
the same value and machine for the same call.

The execution boundary binds the called tool's definition for the duration of the call
(:func:`bind_call`), so the readers ask by tool name (:func:`declared_args`) without
reaching for a tool executor. A malformed declaration is ignored with the typed log reason
``path_declaration_invalid``; the call itself is never refused for it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

#: The private tool-definition ``_meta`` key a server declares its path arguments under.
PATHS_META_KEY = "ai.iowarp.clio/paths"

MACHINE_LOCAL = "local"
MACHINE_REMOTE = "remote"
MACHINE_NONE = "none"
MACHINES = frozenset({MACHINE_LOCAL, MACHINE_REMOTE, MACHINE_NONE})
ACCESS_READ = "read"
ACCESS_WRITE = "write"
ACCESSES = frozenset({ACCESS_READ, ACCESS_WRITE})

_MAX_HOST_CHARS = 255
_MAX_ARG_NAME_CHARS = 255


def _one_line(value: str, limit: int) -> bool:
    return len(value) <= limit and "\n" not in value and "\r" not in value


@dataclass(frozen=True)
class DeclaredPath:
    """One declared path argument.

    Attributes:
        machine: ``local``, ``remote`` or ``none`` (see the module docstring).
        access: ``read`` or ``write``.
        host: The remote machine's name, for display; empty when not declared.
        remote_when_set: The argument that, when a call sets it, puts this path on the
            remote machine it reaches; empty when the machine is fixed.
    """

    machine: str
    access: str = ACCESS_READ
    host: str = ""
    remote_when_set: str = ""

    def for_call(self, args: Mapping[str, Any]) -> DeclaredPath:
        """This entry as it applies to a call with ``args``.

        A non-empty string in the ``remote_when_set`` argument makes the path ``remote``,
        with that value as its display ``host`` (left empty when it is not one short
        line). Otherwise the entry applies as declared.
        """

        if not self.remote_when_set:
            return self
        value = args.get(self.remote_when_set)
        if not isinstance(value, str) or not value.strip():
            return self
        host = value.strip()
        return replace(
            self,
            machine=MACHINE_REMOTE,
            host=host if _one_line(host, _MAX_HOST_CHARS) else "",
        )


_EMPTY: Mapping[str, DeclaredPath] = MappingProxyType({})

#: The tool the running call invokes and its declaration (bound by the execution boundary).
_CALL: ContextVar[tuple[str, Mapping[str, DeclaredPath]] | None] = ContextVar(
    "clio_tool_path_contract_call", default=None
)


def _tool_meta(tool: Any) -> Mapping[str, Any]:
    """The ``_meta`` mapping of a listed tool (FastMCP model or plain mapping)."""

    if tool is None:
        return {}
    meta = getattr(tool, "meta", None) or getattr(tool, "_meta", None)
    if meta is None and isinstance(tool, Mapping):
        meta = tool.get("_meta") or tool.get("meta")
    dump = getattr(meta, "model_dump", None)
    if callable(dump):
        meta = dump(by_alias=True, exclude_none=True)
    return meta if isinstance(meta, Mapping) else {}


def _entry(tool_name: str, arg: Any, raw: Any) -> DeclaredPath | None:
    if not isinstance(arg, str) or not arg or not isinstance(raw, Mapping):
        return _invalid(tool_name, arg, "entry_not_an_object")
    machine = raw.get("machine")
    access = raw.get("access", ACCESS_READ)
    host = raw.get("host", "")
    remote_when_set = raw.get("remote_when_set", "")
    if machine not in MACHINES:
        return _invalid(tool_name, arg, "machine_unknown")
    if access not in ACCESSES:
        return _invalid(tool_name, arg, "access_unknown")
    if not isinstance(host, str) or len(host) > _MAX_HOST_CHARS or "\n" in host:
        return _invalid(tool_name, arg, "host_invalid")
    if "remote_when_set" in raw and (
        not isinstance(remote_when_set, str)
        or not remote_when_set.strip()
        or not _one_line(remote_when_set, _MAX_ARG_NAME_CHARS)
    ):
        return _invalid(tool_name, arg, "remote_when_set_invalid")
    return DeclaredPath(
        machine=machine,
        access=access,
        host=host.strip(),
        remote_when_set=remote_when_set.strip(),
    )


def _invalid(tool_name: str, arg: Any, detail: str) -> DeclaredPath | None:
    logger.warning(
        "tool path declaration ignored reason=path_declaration_invalid tool=%s arg=%r detail=%s",
        tool_name,
        arg,
        detail,
    )
    return None


def declared_paths(tool: Any, tool_name: str = "") -> Mapping[str, DeclaredPath]:
    """The path arguments ``tool``'s definition declares (empty when it declares none).

    Args:
        tool: A listed tool definition (a FastMCP ``Tool`` or a plain mapping).
        tool_name: The tool's name, for the log line of a malformed declaration.
    """

    raw = _tool_meta(tool).get(PATHS_META_KEY)
    if raw is None:
        return _EMPTY
    if not isinstance(raw, Mapping):
        _invalid(tool_name, PATHS_META_KEY, "declaration_not_an_object")
        return _EMPTY
    out: dict[str, DeclaredPath] = {}
    for arg, entry in raw.items():
        declared = _entry(tool_name, arg, entry)
        if declared is not None:
            out[arg] = declared
    return MappingProxyType(out) if out else _EMPTY


def bind_call(tool_name: str, tool: Any) -> Any:
    """Bind the running call's tool and its declared path arguments; return ``tool``.

    Called by the execution boundary before a call starts, in the call's own context, so
    the observer's provenance and sandbox readers see the called tool's declaration. A
    later call rebinds it; a reader asking about another tool gets nothing.
    """

    _CALL.set((tool_name, declared_paths(tool, tool_name)))
    return tool


def argument_value(args: Mapping[str, Any], name: str) -> Any:
    """The value a declared key names in a call's ``args`` (``None`` when not set).

    The exact top-level key wins; otherwise a dotted key (``view.path``) walks the nested
    objects, and a missing step or a step that is not an object is not set.
    """

    if name in args:
        return args[name]
    if "." not in name:
        return None
    value: Any = args
    for step in name.split("."):
        if not isinstance(value, Mapping) or step not in value:
            return None
        value = value[step]
    return value


class CallPath(NamedTuple):
    """One declared path as it applies to a call: its key, per-call entry and value."""

    arg: str
    declared: DeclaredPath
    value: Any


def call_paths(tool_name: str, args: Mapping[str, Any]) -> list[CallPath]:
    """The running call's declared paths, resolved against the call's ``args``.

    The one resolver every reader uses. Empty unless ``tool_name`` is the running call's
    tool. Each entry's machine is :meth:`DeclaredPath.for_call` (``remote_when_set``) and
    its value is :func:`argument_value` (dotted keys); ``value`` is ``None`` when the call
    does not set it.
    """

    bound = _CALL.get()
    if bound is None or bound[0] != tool_name:
        return []
    return [
        CallPath(arg, spec.for_call(args), argument_value(args, arg))
        for arg, spec in bound[1].items()
    ]


def call_declared_paths(tool_name: str, args: Mapping[str, Any]) -> Mapping[str, DeclaredPath]:
    """The running call's declared entries by key, as :func:`call_paths` resolves them."""

    return MappingProxyType({p.arg: p.declared for p in call_paths(tool_name, args)})


def declared_args(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    machine: str | None = None,
    access: str | None = None,
) -> frozenset[str]:
    """The running call's declared path arguments, filtered by their per-call machine and access."""

    return frozenset(
        arg
        for arg, declared in call_declared_paths(tool_name, args).items()
        if (machine is None or declared.machine == machine)
        and (access is None or declared.access == access)
    )


__all__ = [
    "ACCESS_READ",
    "ACCESS_WRITE",
    "MACHINE_LOCAL",
    "MACHINE_NONE",
    "MACHINE_REMOTE",
    "PATHS_META_KEY",
    "CallPath",
    "DeclaredPath",
    "argument_value",
    "bind_call",
    "call_declared_paths",
    "call_paths",
    "declared_args",
    "declared_paths",
]
