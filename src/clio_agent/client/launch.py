"""Launch settings from a script: what a server is started with, and refusing the rest.

A setting that belongs to the server's process (the write fence on or off, telemetry)
can only be given to a server the script starts::

    Local(settings={"sandbox.enabled": False}, linger=300)
    Local(telemetry=Telemetry("https://otel.example.org", headers={"x-team": "infra"}))

:func:`require` is the other half: a server that already runs either has the value, or
the setting is refused (:class:`~clio_agent.client.connection.SettingRefused`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx

from clio_agent.client.errors import error_from_response
from clio_agent.client.secret import Secret
from clio_agent.launch_settings import nested

if TYPE_CHECKING:
    from clio_agent.client.connection import Connection
    from clio_agent.client.deploy import Local

#: The key ``sandbox=`` sets.
SANDBOX_KEY = "sandbox.enabled"
#: Acknowledges a start without the fence (``docs/PERMISSIONS.md``).
_ACCEPT_UNSANDBOXED = "CLIO_ACCEPT_UNSANDBOXED"
_READ_TIMEOUT_S = 180.0
_OTLP = "OTEL_EXPORTER_OTLP_"
#: Exporter variables of the script's own that must not reach the endpoint it names here.
_OTLP_INHERITED = (
    f"{_OTLP}HEADERS",
    *(f"{_OTLP}{signal}_HEADERS" for signal in ("TRACES", "METRICS", "LOGS")),
)
#: Stands for the headers of a :class:`Telemetry` in what a server must have.
_HEADERS = "the telemetry headers"


class Frozen(Mapping[str, Any]):
    """A read-only mapping that can be compared and hashed, so a target can be a key."""

    __slots__ = ("_items", "_key")

    def __init__(self, items: Mapping[str, Any], key: Any) -> None:
        self._items = dict(items)
        self._key = key

    def __getitem__(self, name: str) -> Any:
        return self._items[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __eq__(self, other: object) -> bool:
        return self._key == other._key if isinstance(other, Frozen) else self._items == other

    def __hash__(self) -> int:
        return hash(self._key)

    def __repr__(self) -> str:
        return repr(self._items)


def frozen_settings(settings: Mapping[str, Any]) -> Frozen:
    """``settings`` checked and made read-only.

    Raises:
        TypeError: They are not a mapping, or a value cannot be written to a file.
        ValueError: A key cannot be a launch setting.
    """

    if not isinstance(settings, Mapping):
        raise TypeError(
            f'settings takes config keys, such as {{"sandbox.enabled": False}}; got {settings!r}'
        )
    nested(settings)
    if "gact.port" in settings:
        raise ValueError("a server's port is Local(port=...), not a launch setting")
    for key, value in settings.items():
        if isinstance(value, Secret):
            raise TypeError(
                f"settings[{key!r}] is a Secret, and launch settings are written to a file: "
                "give it to the server in the environment (server_env=)"
            )
        try:
            json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise TypeError(f"settings[{key!r}] must be a plain JSON value: {exc}") from None
    return Frozen(settings, json.dumps(dict(settings), sort_keys=True))


@dataclass(frozen=True)
class Telemetry:
    """Send a server's OpenTelemetry spans and metrics to a collector (OTLP over HTTP).

    Prompts and answers are never exported.

    Attributes:
        endpoint: The collector's URL, such as ``"https://otel.example.org"``.
        headers: Sent with every export; a value may be a
            :class:`~clio_agent.client.secret.Secret`.
    """

    endpoint: str
    headers: Mapping[str, str | Secret] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        parts = urlsplit(self.endpoint) if isinstance(self.endpoint, str) else None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(
                "Telemetry(...) takes the collector's URL, such as 'https://otel.example.org'; "
                f"got {self.endpoint!r}"
            )
        for name, value in dict(self.headers).items():
            if not isinstance(name, str) or not isinstance(value, str | Secret):
                raise TypeError(f"Telemetry(headers=...): {name!r} takes text or a Secret")
        # A plain value is held as a Secret too: neither is shown.
        held = {k: v if isinstance(v, Secret) else Secret(v) for k, v in self.headers.items()}
        object.__setattr__(self, "headers", Frozen(held, frozenset(held.items())))

    def settings(self) -> dict[str, Any]:
        """The launch settings that turn it on."""

        return {"telemetry.enabled": True, "telemetry.collector_url": self.endpoint}

    def environment(self) -> dict[str, str]:
        """The headers, which no config key holds, as the exporter's own variable."""

        pairs = [
            f"{quote(name, safe='')}={quote(value.reveal(), safe='')}"
            for name, value in self.headers.items()
            if isinstance(value, Secret)
        ]
        return {f"{_OTLP}HEADERS": ",".join(pairs)} if pairs else {}


def settings_of(on: Local) -> dict[str, Any]:
    """Every launch setting ``on`` asks for: its own, and its telemetry's."""

    telemetry = on.telemetry.settings() if on.telemetry is not None else {}
    return {**on.settings, **telemetry}


def environment_of(on: Local) -> tuple[dict[str, str], tuple[str, ...]]:
    """What a server started for ``on`` gets in its environment for them, and what it must
    not inherit."""

    env = {_ACCEPT_UNSANDBOXED: "1"} if settings_of(on).get(SANDBOX_KEY) is False else {}
    if on.telemetry is None:
        return env, ()
    return {**env, **on.telemetry.environment()}, _OTLP_INHERITED


def key_of(on: Local) -> str:
    """What identifies a server started for ``on``: its launch settings and its home.

    Telemetry headers count by name only: a digest of a value could confirm a guess.
    """

    from clio_agent import __version__  # noqa: PLC0415

    what = {
        "version": __version__,
        "settings": settings_of(on),
        "headers": sorted(on.telemetry.headers) if on.telemetry is not None else [],
        "home": on.home,
        "own_vault": on.own_vault,
    }
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()[:24]


# --------------------------------------------------------------------------- #
# a server that already runs
# --------------------------------------------------------------------------- #


def _body(http: httpx.Client, path: str) -> dict[str, Any]:
    from clio_agent.client.connection import read  # noqa: PLC0415

    # A server still busy with its own start can take a while over its first answers.
    response = read(http, path, timeout=_READ_TIMEOUT_S)
    if not response.is_success:
        raise error_from_response(response)
    return dict(response.json())


def _value_on(http: httpx.Client, key: str) -> tuple[bool, Any]:
    """Whether a route shows the server's value of ``key``, and the value.

    For the fence that is what is in force, whatever was configured.
    """

    if key == SANDBOX_KEY:
        return True, bool(_body(http, "/v1/system/sandbox").get("active"))
    for row in _body(http, "/v1/settings/runtime").get("settings") or []:
        if row.get("key") == key:
            return True, row.get("value")
    effective = _body(http, "/v1/policy/effective").get("effective") or {}
    return (True, effective[key].get("value")) if key in effective else (False, None)


def _shown(key: str, value: Any) -> str:
    if key == SANDBOX_KEY:
        return f"its sandbox is {'on' if value else 'off'}"
    return f"its {key} is {value!r}"


def require(connection: Connection, http: httpx.Client, wanted: Mapping[str, Any]) -> None:
    """Refuse ``wanted`` unless the server behind ``connection`` has those values.

    Raises:
        SettingRefused: It has another value, or no route shows the one it has.
    """

    from clio_agent.client.connection import SettingRefused  # noqa: PLC0415

    for key, value in wanted.items():
        if key in connection.launched_with and connection.launched_with[key] == value:
            continue
        shown, found = (False, None) if key == _HEADERS else _value_on(http, key)
        if shown and found == value:
            continue
        has = _shown(key, found) if shown else f"its value of {key} cannot be read"
        raise SettingRefused(key, value, connection.base_url, has)


def required_by(on: Local) -> dict[str, Any]:
    """What a server ``on`` attaches to must have."""

    headers = {_HEADERS: True} if on.telemetry is not None and on.telemetry.headers else {}
    return {**settings_of(on), **headers}


__all__ = [
    "SANDBOX_KEY",
    "Frozen",
    "Telemetry",
    "environment_of",
    "frozen_settings",
    "key_of",
    "require",
    "required_by",
    "settings_of",
]
