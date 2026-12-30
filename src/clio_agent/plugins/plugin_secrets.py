"""The secrets a person gives one plugin, kept in CLIO's vault.

A secret belongs to a plugin of a marketplace: another plugin, or one with the same id from
another marketplace, does not get it. It is named as the plugin names it: a
:class:`~clio.sign_in.SignIn` without a connection by its name, and a ``${NAME}`` of a server's
configuration by ``NAME``. Nothing here returns a value to the app or puts one in a message.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

logger = logging.getLogger(__name__)

_PREFIX = "plugin-secret/"


def _key(marketplace: str, plugin: str, name: str) -> str:
    return f"{_PREFIX}{marketplace}/{plugin}/{name}"


def plugin_secret(marketplace: str, plugin: str, name: str) -> str:
    """The value the person gave ``plugin`` for ``name``; empty when they gave none."""

    from clio_agent.vault import get_vault  # noqa: PLC0415

    return get_vault().secret(_key(marketplace, plugin, name)) or ""


def set_plugin_secret(marketplace: str, plugin: str, name: str, value: str | None) -> None:
    """Keep what the person gave ``plugin`` for ``name``; ``None`` forgets it.

    Raises:
        ValueError: The value is empty or holds a line break or another control character, which
            no request header can carry. The message does not say the value.
    """

    from clio_agent.vault import get_vault  # noqa: PLC0415

    key = _key(marketplace, plugin, name)
    if value is None:
        get_vault().delete_secret(key)
        return
    value = value.strip()
    if not value or not value.isprintable():
        raise ValueError("a secret is one line of text")
    get_vault().set_secret(key, value)


def forget_plugin_secrets(marketplaces: Iterable[str], plugin: str = "") -> None:
    """Forget what was given to the plugins of marketplaces that were removed, or to the one
    ``plugin`` of them that was."""

    from clio_agent.vault import get_vault  # noqa: PLC0415

    vault = get_vault()
    removed = tuple(
        _key(name, plugin, "") if plugin else f"{_PREFIX}{name}/" for name in marketplaces
    )
    for key in vault.list_secret_names():
        if key.startswith(removed):
            vault.delete_secret(key)
            logger.info("a removed plugin's secret was deleted key=%s", key)


def move_plugin_secrets(old: str, new: str, plugin: str) -> None:
    """Have what was given to ``plugin`` of one marketplace be that of the same in another: its
    file was moved."""

    from clio_agent.vault import get_vault  # noqa: PLC0415

    vault, had = get_vault(), _key(old, plugin, "")
    for key in vault.list_secret_names():
        if key.startswith(had) and (value := vault.secret(key)):
            vault.set_secret(_key(new, plugin, key.removeprefix(had)), value)
            vault.delete_secret(key)


__all__ = ["forget_plugin_secrets", "move_plugin_secrets", "plugin_secret", "set_plugin_secret"]
