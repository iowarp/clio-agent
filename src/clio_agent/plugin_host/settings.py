"""``host.settings``: what the person set for the plugin, and the models they gave its roles.

Both are the person's own configuration, in their ``config.yaml`` under ``plugins.settings``
and ``plugins.models``, by plugin. Each is read and written as one mapping, because the id of
a plugin may have dots.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from clio.host import HostError, HostReason
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugins.declaration import RolePart, SettingPart

_SETTINGS = "settings"
_MODELS = "models"


def _chosen(what: str, plugin: str) -> Mapping[str, Any]:
    from clio_agent import conf  # noqa: PLC0415

    everything: Any = conf.resolve(
        f"plugins.{what}", env=f"CLIO_PLUGINS_{what.upper()}", default={}, user_only=True
    )
    found = everything.get(plugin) if isinstance(everything, Mapping) else None
    return found if isinstance(found, Mapping) else {}


def _choose(what: str, plugin: str, name: str, value: Any) -> None:
    from clio_agent import conf  # noqa: PLC0415
    from clio_agent.user_config_document import (  # noqa: PLC0415
        USER_CONFIG_LOCK,
        read_document,
        user_config_path,
        write_document,
    )

    with USER_CONFIG_LOCK:
        path = user_config_path()
        document = read_document(path)
        section = document.setdefault("plugins", {}).setdefault(what, {}).setdefault(plugin, {})
        if value is None:
            section.pop(name, None)
        else:
            section[name] = value
        write_document(path, document)
        conf.reload()


def fits(part: SettingPart, value: Any) -> bool:
    """Whether a value is of the kind the setting's default is."""

    return _alike(part.default, value)


def _alike(default: bool | int | float | str, value: Any) -> bool:
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, int | float):
        return isinstance(value, int | float)
    return isinstance(value, str)


def setting_value(
    plugin: str, name: str, default: bool | int | float | str
) -> bool | int | float | str:
    """What the person set for ``name`` of ``plugin``, else ``default``."""

    chosen = _chosen(_SETTINGS, plugin).get(name)
    # One written for an earlier version of the plugin may be of another kind.
    return chosen if chosen is not None and _alike(default, chosen) else default


def setting_rows(plugin: str, parts: Iterable[SettingPart]) -> list[dict[str, Any]]:
    """What the plugin's page shows of its settings, in the order its class lists them.

    A row has ``name``, ``title``, ``description``, ``default``, ``value`` (the person's, else
    the default) and ``set``: the person gave it.
    """

    chosen = _chosen(_SETTINGS, plugin)
    return [
        {
            "name": part.name,
            "title": part.title or part.name,
            "description": part.description,
            "default": part.default,
            "value": setting_value(plugin, part.name, part.default),
            "set": part.name in chosen and _alike(part.default, chosen[part.name]),
        }
        for part in parts
    ]


def set_setting(part: SettingPart, plugin: str, value: bool | int | float | str | None) -> None:
    """Keep what the person chose for one setting; ``None`` goes back to its default.

    Raises:
        HostError: ``invalid`` for a value of another kind.
    """

    if value is not None and not fits(part, value):
        raise HostError(
            HostReason.invalid, f"{part.name} takes a value like {part.default!r}, not {value!r}"
        )
    _choose(_SETTINGS, plugin, part.name, value)


def role_model(plugin: str, role: str) -> dict[str, str] | None:
    """The model the person gave a role: ``{provider_id, model_id}``, or ``None``."""

    found = _chosen(_MODELS, plugin).get(role)
    return {key: str(value) for key, value in found.items()} if isinstance(found, Mapping) else None


def role_rows(plugin: str, parts: Iterable[RolePart]) -> list[dict[str, Any]]:
    """What the plugin's page shows of its roles, in the order its class lists them.

    A row has ``name``, ``title``, ``description``, ``kind``, ``prefers`` (what the plugin
    suggests) and ``model``: the person's choice, or ``None``.
    """

    return [
        {
            "name": part.name,
            "title": part.title or part.name,
            "description": part.description,
            "kind": part.role.value,
            "prefers": dict(part.prefers),
            "model": role_model(plugin, part.name),
        }
        for part in parts
    ]


def set_role_model(plugin: str, role: str, model: Mapping[str, str] | None) -> None:
    """Keep the model the person gave a role; ``None`` goes back to the plugin's suggestion."""

    _choose(_MODELS, plugin, role, dict(model) if model is not None else None)


class HostSettings:
    """:class:`clio.host.Settings` over the person's configuration."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def get(self, key: str) -> Any:
        """:meth:`clio.host.Settings.get`."""

        declared = self._scope.declaration
        parts = declared.of(SettingPart) if declared is not None else ()
        part = next((part for part in parts if part.name == key), None)
        if part is None:
            raise HostError(HostReason.setting_unknown, f"the plugin's class lists no {key!r}")
        return await run_off_loop(setting_value, self._scope.plugin, key, part.default)


__all__ = [
    "HostSettings",
    "fits",
    "role_model",
    "role_rows",
    "set_role_model",
    "set_setting",
    "setting_rows",
    "setting_value",
]
