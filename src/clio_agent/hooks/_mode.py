"""On, Watch and Off: what the person lets hooks do, for a conversation, a plugin or one hook.

It is a run setting of the conversation, :data:`MODE_KEY`, kept with its other settings
(:mod:`clio_agent.gact.session_settings`) on the root conversation, so a subagent has the mode
of the conversation that started it. ``PATCH /v1/sessions/{id}/settings`` changes it, also
while a turn runs: the next hook that is due reads it. No tool, hook or plugin can.

Its value is one mode for everything, or one object::

    {"conversation": "on", "plugins": {"lab-safety": "watch"}, "behaviors": {"lab.hide": "off"}}

The quietest mode that covers a hook is its mode: Off goes before Watch, and Watch before On.
The server's own value (:data:`MODE_KEY` in its configuration, or :data:`MODE_ENV`) counts the
same way, so a server started with ``CLIO_HOOKS=off`` runs none. An administrator's policy that
sets the key decides alone. An administrator's hooks ignore all of this.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from clio.hooks.words import HookMode
from clio_agent.hooks._hook import Hook

#: The key of the setting, of a conversation and of the server.
MODE_KEY = "hooks.mode"
MODE_ENV = "CLIO_HOOKS"

_QUIET = (HookMode.off, HookMode.watch)
_PARTS = ("conversation", "plugins", "behaviors")


def _quietest(*modes: HookMode) -> HookMode:
    return next((mode for mode in _QUIET if mode in modes), HookMode.on)


@dataclass(frozen=True)
class HookModes:
    """The modes somebody set. What is not named is on."""

    conversation: HookMode = HookMode.on
    #: By the plugin's id.
    plugins: Mapping[str, HookMode] = field(default_factory=dict)
    #: By the hook's id, ``<plugin>.<name>`` or that of its ``hooks.json`` entry.
    behaviors: Mapping[str, HookMode] = field(default_factory=dict)

    def of(self, hook: Hook) -> HookMode:
        """The mode of one hook."""

        if hook.administrators:
            return HookMode.on
        return _quietest(
            self.conversation,
            self.plugins.get(hook.plugin, HookMode.on),
            self.behaviors.get(hook.id, HookMode.on),
        )

    def with_(self, other: HookModes) -> HookModes:
        """Both together, the quieter one everywhere."""

        def both(
            mine: Mapping[str, HookMode], theirs: Mapping[str, HookMode]
        ) -> dict[str, HookMode]:
            return {
                name: _quietest(mine.get(name, HookMode.on), theirs.get(name, HookMode.on))
                for name in {**mine, **theirs}
            }

        return HookModes(
            _quietest(self.conversation, other.conversation),
            both(self.plugins, other.plugins),
            both(self.behaviors, other.behaviors),
        )

    def to_json(self) -> dict[str, Any]:
        """The object form."""

        return {
            "conversation": str(self.conversation),
            "plugins": {name: str(mode) for name, mode in self.plugins.items()},
            "behaviors": {name: str(mode) for name, mode in self.behaviors.items()},
        }


def read_modes(value: Any) -> HookModes:
    """The modes in a setting's value.

    Raises:
        ValueError: It is neither a mode nor the object form.
    """

    if value is None:
        return HookModes()
    if not isinstance(value, Mapping):
        return HookModes(_mode(value))
    if unknown := sorted(set(value) - set(_PARTS)):
        raise ValueError(f"has no {', '.join(unknown)}; it takes {', '.join(_PARTS)}")
    named: list[dict[str, HookMode]] = []
    for part in _PARTS[1:]:
        given = value.get(part) or {}
        if not isinstance(given, Mapping):
            raise ValueError(f"{part} takes an object of id to mode")
        named.append({str(name): _mode(mode) for name, mode in given.items()})
    return HookModes(_mode(value.get("conversation", HookMode.on)), *named)


def _mode(value: Any) -> HookMode:
    if isinstance(value, bool):  # YAML reads a bare on and off as these
        return HookMode.on if value else HookMode.off
    try:
        return HookMode(str(value).strip().lower())
    except ValueError:
        raise ValueError(f"a mode is {', '.join(HookMode)}, not {value!r}") from None


def check_setting(value: Any, _unattended: bool) -> dict[str, Any]:
    """A conversation's value for :data:`MODE_KEY`, in its object form."""

    return read_modes(value).to_json()


def combined(server: Any, own: Any) -> dict[str, Any]:
    """The effective value of a conversation: the server's and its own together."""

    return read_modes(server).with_(read_modes(own)).to_json()


def server_modes() -> HookModes:
    """The server's own value. A workspace's file cannot set it: that would switch off the
    person's guards from inside the project they guard."""

    from clio_agent import conf  # noqa: PLC0415 - app layer

    given: Any = conf.resolve("hooks.mode", env="CLIO_HOOKS", default="on", user_only=True)
    return read_modes(given)


def modes_of(session_id: str) -> HookModes:
    """What holds for ``session_id``'s conversation."""

    from clio_agent.gact import context  # noqa: PLC0415 - app layer
    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    app = context.active_app()
    server = server_modes()
    if not session_id or getattr(getattr(app, "state", None), "sessions", None) is None:
        return server
    return server.with_(read_modes(session_value(MODE_KEY, session_id=session_id, app=app)))


__all__ = [
    "MODE_ENV",
    "MODE_KEY",
    "HookModes",
    "check_setting",
    "combined",
    "modes_of",
    "read_modes",
    "server_modes",
]
