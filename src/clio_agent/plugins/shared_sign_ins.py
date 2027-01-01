"""Parts of a plugin that sign in beside the agent's commands: told and asked, never silent.

On Windows without its newer sandbox each program of a plugin runs in a container of its own. One
that cannot runs in the sandbox of the agent's commands (:mod:`clio_agent.runtime.windows_containers`),
where what is opened to one program can be read by the others while it runs, and its memory too. So
what such a part signs in with is shared with them. The plugin's card says it on the part's line,
and accepting the card is the yes; it is kept in the store's record of the marketplace, by plugin.

A plugin accepted before its card said so is asked about once, before the agent works with it
(:func:`missing`, asked by :mod:`clio_agent.gact.shared_sign_in_question`). A part that turns out
to need it only when it runs is stopped until that answer (:func:`check`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from clio_agent.plugins.records import PRODUCT_MARKETPLACES, SCRIPT_MARKETPLACE, PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

__all__ = ["KEY", "NotAnsweredError", "allow_for_now", "check", "cover", "missing"]

#: Where it is kept in the plugin store's record of a marketplace: the parts, by plugin.
KEY = "shared_sign_ins"
#: What was allowed with nobody there, until CLIO ends: ``(marketplace, plugin, part)``.
_FOR_NOW: set[tuple[str, str, str]] = set()
_LOCK = threading.Lock()


class NotAnsweredError(PermissionError):
    """The person was not asked yet whether this part may share what it signs in with."""


def _sharing(record: PluginRecord) -> set[str]:
    """The names of ``record``'s parts that would share what they sign in with, here and now."""
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415 - heavy
    from clio_agent.plugins.card import sharing_parts  # noqa: PLC0415 - heavy
    from clio_agent.plugins.own_access import outside_containers  # noqa: PLC0415 - heavy

    if record.marketplace in PRODUCT_MARKETPLACES or record.marketplace == SCRIPT_MARKETPLACE:
        return set()  # CLIO's own, and what a script's author brings to their own run
    parts = sharing_parts(declaration_of(record), outside_containers)
    return {part.name for part, signs_in in parts if signs_in}


def cover(entry: dict[str, Any], records: Iterable[PluginRecord]) -> None:
    """Note in a marketplace's stored ``entry`` that the person accepted the cards of
    ``records``, which named these parts. For the trust step, under the store's lock."""
    for record in records:
        if names := _sharing(record):
            entry.setdefault(KEY, {})[record.id] = sorted(names)


def missing(store: PluginStore, record: PluginRecord) -> set[str]:
    """The parts of ``record`` whose sharing no card said and nobody allowed."""
    names = _sharing(record)
    return {name for name in names if not _allowed(store.view(), record, name)}


def _allowed(state: dict[str, Any], record: PluginRecord, part: str) -> bool:
    from clio_agent.plugins.personal_state import holder_of  # noqa: PLC0415 - import cycle

    with _LOCK:
        if (record.marketplace, record.id, part) in _FOR_NOW:
            return True
    return part in ((holder_of(state, record.marketplace) or {}).get(KEY) or {}).get(record.id, ())


def allow_for_now(record: PluginRecord, parts: Iterable[str]) -> None:
    """Allow ``parts`` until CLIO ends, where a setting answered and no person saw the card."""
    with _LOCK:
        _FOR_NOW.update((record.marketplace, record.id, part) for part in parts)


def check(plugin: str, part: str) -> None:
    """Let ``part`` of the plugin start beside the agent's commands, or say what it waits for.

    Raises:
        NotAnsweredError: It signs in with something, and nobody was asked about sharing it.
    """
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.store import PluginStore  # noqa: PLC0415 - import cycle

    store = PluginStore(plugin_store_root())
    for record in store.every_installed_record():
        if record.id == plugin and part in missing(store, record):
            logger.warning("plugin part waits reason=sign_in_not_answered part=%s/%s", plugin, part)
            raise NotAnsweredError(
                f"{part} of {plugin} does not run in a container of its own, so what it signs in "
                "with could be read by the agent's commands while it runs. CLIO asks you about "
                "it with your next message. reason=sign_in_not_answered"
            )
