"""The settings of a run, one module each. To add a setting, add a module here.

No list is kept: :func:`modules` finds every module of this package, and
``Agent(**settings)``, ``run(...)``, the banner and ``result.settings`` know its names from
then on. A module is plain constants and functions, called by :mod:`clio.running`. Only
``SETTINGS`` is required; it is empty in a module that only takes part in a session::

    # src/clio/run_settings/effort.py
    SETTINGS = {"effort": "how hard the model thinks (Effort)"}      # name: one-line meaning

    def check(name, value): ...            # return the value to use, or raise Type/ValueError
    def message_fields(given): ...         # a dict merged into POST /v1/sessions/{id}/messages

What it may define:

``FIXED``
    The names a session keeps from its creation: ``session(id=..., <name>=...)`` is refused.
``SESSION_KEYS``
    The server's keys of a setting it keeps for the session tree (:mod:`._session`), so an
    existing session can change it: ``session(id=..., <name>=...)`` and
    ``chat.change(<name>=...)``. ``session_fields`` puts their values under ``settings``.
``check(name, value)``
    Validates one value before anything is connected. Not called for ``None``, which a
    script gives to lift a class's setting.
``combine(name, nearer, farther)``
    The value when two layers (a run and its class) give the setting: for a dict that
    merges by key. Without it, the nearer one applies alone.
``session_fields(given)``
    Fields of the session's create request (``POST /v1/sessions``), and of its change
    request (``PATCH``) when an earlier session is continued.
``launch_settings(given)``
    ``{config key: value}``: what the server has to be started with, for a setting that
    belongs to the server's process and not to a session. Called before anything is
    connected. With any, the run gets a server started with them (one per distinct set);
    where ``on=`` names a server the script cannot start, the run is refused with
    :class:`~clio_agent.client.connection.SettingRefused` unless that server already has
    those values. Return ``{}`` when the server's own value will do.
``launched(run, given)``
    Runs once the server and the workspace are known, before the banner is printed. It may
    replace the module's row in ``run.settings`` with what the server really has, which
    the banner, ``result.settings`` and the session's record then show.
``message_fields(given)``
    Fields of each message's request. Defining it also lets a session's ``run`` take the
    module's settings: ``chat.run("...", effort="high")``.
``before_session(run, given)``
    Runs once the server, the agent, the model and the workspace are known and no session
    exists. Raise a :class:`~clio_agent.client.connection.ServerSetupError` to stop there.
``on_session(run, given)``
    Runs once ``run.session`` exists, before its first message.
``after_result(run, result, given)``
    Runs when a run has ended, before the script gets ``result``.
``on_close(run)``
    Runs when the session is closed.
``server_values(run)``
    ``{name: value}``: what the session has for this module's settings when nobody gave
    them. ``result.settings`` then shows it with the source ``server``.
``banner(settings)``
    ``[(label, text, source), ...]``: lines of the start-up banner. ``settings`` is
    ``{name: SettingValue}`` for the given settings of this module, and ``banner_values``.
``banner_values(run)``
    ``{name: value}``: what the server would use for settings nobody gave, for the banner,
    which is printed before the session exists. ``banner`` gets them with the source
    ``server``.
``show(name, value)``
    The value as ``result.settings`` and the session's record hold it. Hide secrets here.

``given`` is ``{name: checked value}`` for the module's settings that somebody gave; a name
nobody gave is absent, and ``None`` asks for the server's own value. ``run`` is a
:class:`Run`. Two modules may add to the same nested object (``{"metadata": {...}}``), but
setting the same field twice is an error. Modules run in name order, and one that needs
server or client code imports it inside its functions.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from types import ModuleType
from typing import TYPE_CHECKING, Any

from clio._discovery import load_modules

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.settings import SettingValue
    from clio_agent.client.client import ClioClient
    from clio_agent.client.model_check import ModelUse
    from clio_agent.client.run_api import RunSession

#: Every function a module here may define.
HOOKS = frozenset(
    {
        "after_result",
        "banner",
        "banner_values",
        "before_session",
        "check",
        "combine",
        "launch_settings",
        "launched",
        "message_fields",
        "on_close",
        "on_session",
        "server_values",
        "session_fields",
        "show",
    }
)


@dataclass
class Run:
    """What a setting's functions are given: one conversation of an agent, and its server."""

    #: The agent's class.
    agent: type[Agent]
    client: ClioClient
    #: Every setting somebody gave, checked, with its source.
    settings: dict[str, SettingValue]
    model: ModelUse
    workspace_id: str
    #: The workspace's folder on the server's machine.
    workspace_root: str
    #: ``None`` until the session exists.
    session: RunSession | None = None
    #: For a module to keep something from one of its functions to the next.
    state: dict[str, Any] = field(default_factory=dict)


@cache
def modules() -> tuple[ModuleType, ...]:
    """The modules of this package, in name order."""

    return load_modules(__name__, "SETTINGS", HOOKS)


def defining(hook: str) -> Iterator[tuple[ModuleType, Any]]:
    """Every module that defines ``hook``, with that function."""

    for module in modules():
        function = getattr(module, hook, None)
        if function is not None:
            yield module, function


def given(module: ModuleType, settings: Mapping[str, SettingValue]) -> dict[str, Any]:
    """The values of ``module``'s settings that somebody gave."""

    return {name: settings[name].value for name in module.SETTINGS if name in settings}


def fields(hook: str, settings: Mapping[str, SettingValue]) -> dict[str, Any]:
    """The request fields every module's ``hook`` contributes, merged."""

    merged: dict[str, Any] = {}
    for module, function in defining(hook):
        merge(merged, function(given(module, settings)), module.__name__)
    return merged


def merge(into: dict[str, Any], more: Mapping[str, Any], who: str, at: str = "") -> None:
    """Add ``more`` to ``into``, joining nested objects.

    Raises:
        ValueError: Both hold a field, with different values.
    """

    for key, value in more.items():
        if key not in into:
            into[key] = dict(value) if isinstance(value, Mapping) else value
        elif isinstance(into[key], dict) and isinstance(value, Mapping):
            merge(into[key], value, who, f"{at}{key}.")
        elif into[key] != value:
            raise ValueError(
                f"{who.rsplit('.', 1)[-1]} sets {at}{key}, which another setting of this run "
                "already sets to something else; give one of them"
            )


def names(hook: str) -> set[str]:
    """The settings of every module that defines ``hook``."""

    return {name for module, _function in defining(hook) for name in module.SETTINGS}


def fixed() -> set[str]:
    """The settings a session keeps from its creation."""

    return {name for module in modules() for name in getattr(module, "FIXED", ())}


def choice(name: str, value: Any, allowed: Iterable[str]) -> str:
    """``value``, which must be one of ``allowed``.

    Raises:
        TypeError: It is not text.
        ValueError: It is another text.
    """

    options = list(allowed)
    listed = ", ".join(repr(str(option)) for option in options)
    if not isinstance(value, str):
        raise TypeError(f"{name} takes one of {listed}; got {value!r}")
    if value not in options:
        raise ValueError(f"{name} is one of {listed}; got {value!r}")
    return value


def positive(name: str, value: Any, *, whole: bool = False) -> int | float:
    """``value``, which must be a number above zero.

    Raises:
        TypeError: It is not a number (a whole one, with ``whole``).
        ValueError: It is zero or less.
    """

    kinds, noun = ((int,), "a whole number") if whole else ((int, float), "a number")
    if isinstance(value, bool) or not isinstance(value, kinds):
        raise TypeError(f"{name} takes {noun}, or None for no limit; got {value!r}")
    if not value > 0:
        raise ValueError(f"{name} must be more than 0, or None for no limit; got {value!r}")
    return value


__all__ = [
    "HOOKS",
    "Run",
    "choice",
    "defining",
    "fields",
    "fixed",
    "given",
    "merge",
    "modules",
    "names",
    "positive",
]
