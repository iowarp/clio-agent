"""Launch settings: configuration values given to one server by whoever started it.

``CLIO_LAUNCH_SETTINGS`` names a JSON file holding one object of dotted config keys::

    {"sandbox.enabled": false, "telemetry.enabled": true}

The server's configuration reads it above every ``config.yaml`` and below an operator's
managed locks (:mod:`clio_agent.conf`), for that process only; it is never written to a
``config.yaml``. It may set the keys a workspace's file may not
(``conf.WORKSPACE_PROTECTED_KEYS``): those are refused because a workspace is often a
folder somebody else wrote, while this file comes from the program that runs the server.

A file that is named and cannot be read stops the server: starting without what its
launcher asked for would be a silent downgrade.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Names the file.
LAUNCH_SETTINGS_ENV = "CLIO_LAUNCH_SETTINGS"
#: Set (to ``1``) on a server a script starts: it stops when its last client leaves.
STOP_WITH_LAST_CLIENT_ENV = "CLIO_STOP_WITH_LAST_CLIENT"
#: Set (to ``1``) on a script's server that does not stop that way: one inside the
#: script's process, and one it leaves running on another machine.
STARTED_BY_SCRIPT_ENV = "CLIO_STARTED_BY_SCRIPT"
#: Typed outcome of a preparation such a server leaves to the first use.
REASON_PREPARED_ON_FIRST_USE = "script_started_prepares_on_first_use"
#: What whoever started a server tells that one server about itself. A command its agents
#: run does not get it: a CLIO started there would take over settings that are not its own.
SERVER_OWN_ENV = frozenset(
    {
        LAUNCH_SETTINGS_ENV,
        STOP_WITH_LAST_CLIENT_ENV,
        STARTED_BY_SCRIPT_ENV,
        "CLIO_LINGER_S",
        "CLIO_SERVE_MANAGED",
    }
)
#: Typed reason: a managed lock holds a launch setting at another value.
LAUNCH_SETTING_LOCKED = "launch_setting_locked"


def started_by_script() -> bool:
    """Whether a script started this server, not a person who keeps it.

    Such a server downloads nothing at start for agents that may never need it: the
    browser, the document packages and the page plugins' servers are prepared when they
    are first used.
    """

    return "1" in (
        os.environ.get(STOP_WITH_LAST_CLIENT_ENV),
        os.environ.get(STARTED_BY_SCRIPT_ENV),
    )


class LaunchSettingsUnreadable(ValueError):
    """The file ``CLIO_LAUNCH_SETTINGS`` names cannot be used."""

    def __init__(self, path: str, why: str) -> None:
        super().__init__(
            f"launch_settings_unreadable: {LAUNCH_SETTINGS_ENV} names {path}, which {why}. It "
            'must be a JSON object of config keys, such as {"sandbox.enabled": false}.'
        )


def nested(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Dotted ``settings`` in the nested shape of a ``config.yaml``.

    Raises:
        ValueError: A key is not a dotted path, or one key lies inside another's value.
    """

    document: dict[str, Any] = {}
    for key, value in settings.items():
        parts = key.split(".") if isinstance(key, str) else []
        if not parts or not all(part.strip() for part in parts):
            raise ValueError(f"{key!r} is not a config key")
        node = document
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ValueError(f"{key} lies inside another setting's value")
        if parts[-1] in node:
            raise ValueError(f"{key} is set twice")
        node[parts[-1]] = value
    return document


def read(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The launch settings of a process with the environment ``env`` (default: this one's),
    by dotted key.

    Raises:
        LaunchSettingsUnreadable: A file is named and cannot be used.
    """

    source = env if env is not None else os.environ
    path = (source.get(LAUNCH_SETTINGS_ENV) or "").strip()
    if not path:
        return {}
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise LaunchSettingsUnreadable(path, f"cannot be read ({exc.strerror or exc})") from exc
    except ValueError as exc:
        raise LaunchSettingsUnreadable(path, f"is not JSON ({exc})") from exc
    if not isinstance(found, dict):
        raise LaunchSettingsUnreadable(path, "does not hold a JSON object")
    try:
        nested(found)
    except ValueError as exc:
        raise LaunchSettingsUnreadable(path, f"holds an unusable key ({exc})") from exc
    return found


def write(path: Path, settings: Mapping[str, Any]) -> None:
    """Write ``settings`` to ``path``, readable by this account only."""

    path.unlink(missing_ok=True)
    path.touch(mode=0o600)
    path.write_text(json.dumps(dict(settings), sort_keys=True), encoding="utf-8")


def _leaves(value: Any, at: str) -> dict[str, Any]:
    """Every dotted key ``value`` at ``at`` sets, its parents included."""

    out = {at: value}
    if isinstance(value, Mapping):
        for name, inner in value.items():
            out |= _leaves(inner, f"{at}.{name}")
    return out


def overridden(settings: Mapping[str, Any], locked: Mapping[str, Any]) -> list[str]:
    """The keys of ``settings`` that a managed lock holds at another value."""

    return sorted(
        key
        for key, value in settings.items()
        if any(name in locked and locked[name] != own for name, own in _leaves(value, key).items())
        or any(key.startswith(f"{name}.") for name in locked)
    )


__all__ = [
    "started_by_script",
    "LAUNCH_SETTINGS_ENV",
    "LAUNCH_SETTING_LOCKED",
    "REASON_PREPARED_ON_FIRST_USE",
    "SERVER_OWN_ENV",
    "STARTED_BY_SCRIPT_ENV",
    "STOP_WITH_LAST_CLIENT_ENV",
    "LaunchSettingsUnreadable",
    "nested",
    "overridden",
    "read",
    "write",
]
