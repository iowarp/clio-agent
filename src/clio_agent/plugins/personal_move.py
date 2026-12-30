"""The one move of a person's plugins into ``my-plugins/``.

CLIO kept them in its plugin store: under ``local/private-local/plugins/`` since 0.9.6, and what
it wrote itself under ``authored/`` before that. The first start of a CLIO with ``my-plugins/``
(:mod:`clio_agent.plugins.personal`) moves them there as they are, with everything known of
them: that the person trusted a version, the version that runs, one that waits, the hosts they
approved and who wrote each version. References to ``private-local`` stay good, and a
conversation that has one goes on with it.

Until now a plugin of the person's was in the conversations it was picked for. It stays so:
each is set to "Only when I pick it".

The files are copied, then the state is written, then the old folder goes, all under the
store's lock. A start that was interrupted is made again from where it is.
"""

from __future__ import annotations

import json
import logging
import shutil
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.platform_paths import remove_tree, win_extended_path
from clio_agent.plugins import authored, personal_state
from clio_agent.plugins.personal_state import MY_PLUGINS, Place
from clio_agent.plugins.personal_versions import source_digest, stamp_of
from clio_agent.plugins.records import PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

#: What was beside the plugins and is not a plugin: the marketplace's own index.
_INDEX = "ai.iowarp.clio"
#: Where the submissions to the public marketplace are recorded, there and now in the store.
_SUBMISSIONS = "submissions.json"


@dataclass
class _Moved:
    """One plugin's folder on its way."""

    old: Path
    #: The marketplace it was installed as.
    market: str
    new: Path = field(default_factory=Path)


def move(store: PluginStore) -> list[str]:
    """Move the plugins an older CLIO kept in ``store``. Returns the names of their folders.

    Raises:
        OSError: A folder could not be copied or removed. The next start goes on.
    """

    local, older = store.root / "local" / MY_PLUGINS, store.root / "authored"
    if not (local / "plugins").is_dir() and not older.is_dir():
        return []
    with store.lock:
        found = [_Moved(folder, MY_PLUGINS) for folder in _folders(local / "plugins")]
        found += [_Moved(folder, folder.name) for folder in _folders(older)]
        for plugin in found:
            plugin.new = _copy(plugin.old, store.my_plugins)
            if plugin.market != MY_PLUGINS:
                _authorship(store.root, plugin)
        with store.changing() as state:
            _adopt(store, state, found)
        submissions = local / _SUBMISSIONS
        if submissions.is_file() and not (store.root / _SUBMISSIONS).exists():
            shutil.move(submissions, store.root / _SUBMISSIONS)
        remove_tree(local / "plugins")
        remove_tree(local / _INDEX)
        remove_tree(older)
        if left := sorted(path.name for path in local.iterdir()) if local.is_dir() else []:
            logger.warning(
                "plugin files moved reason=files_left_behind folder=%s files=%s",
                *(local, ",".join(left)),
            )
        else:
            remove_tree(local)
            with suppress(OSError):  # another folder is beside it
                local.parent.rmdir()
    names = [plugin.new.name for plugin in found]
    logger.info(
        "plugin files moved reason=my_plugins_folder to=%s files=%s",
        *(store.my_plugins, ",".join(names)),
    )
    return names


def _folders(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if path.is_dir() and path.name[0] != ".")


def _copy(old: Path, place: Path) -> Path:
    """Copy a plugin's folder to its new place, unless an interrupted start did."""

    place.mkdir(parents=True, exist_ok=True)
    names = (old.name if at == 1 else f"{old.name}-{at}" for at in count(1))
    for name in names:
        new = place / name
        if new.is_dir() and source_digest(new) == source_digest(old):
            return new
        if new.exists():
            continue
        staging = place / f".{name}.moving"
        remove_tree(staging)
        shutil.copytree(
            win_extended_path(old.absolute()),
            win_extended_path(staging.absolute()),
            symlinks=True,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        staging.rename(new)
        return new
    raise AssertionError("count() ends")  # pragma: no cover


def _authorship(store_root: Path, plugin: _Moved) -> None:
    """Record who wrote a plugin CLIO kept under ``authored/``, if nobody edited it since."""

    try:
        recorded = json.loads(plugin.old.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if recorded.get("digest") == authored.folder_digest(plugin.old):
        authored.record_first(
            store_root,
            plugin.new.name,
            plugin.new,
            session_id=str(recorded.get("session_id") or ""),
            written_at=str(recorded.get("written_at") or ""),
        )


def _adopt(store: PluginStore, state: dict[str, Any], found: list[_Moved]) -> None:
    """Give the plugins in their new place what the store knew of them in the old one."""

    markets = state["marketplaces"]
    was = {plugin.market: markets.get(plugin.market) or {} for plugin in found}
    if (markets.get(MY_PLUGINS) or {}).get("place"):
        was.pop(MY_PLUGINS, None)  # the state was written before the start was interrupted
    old = was.get(MY_PLUGINS)
    if old is not None or not markets.get(MY_PLUGINS, {}).get("place"):
        markets.pop(MY_PLUGINS, None)
    entry = personal_state.place_entry(state, MY_PLUGINS, store.my_plugins, Place.personal, "")
    if old:
        from clio_agent.plugins.store import Approved  # noqa: PLC0415 - import cycle

        approved = tuple(kind.value for kind in Approved)
        for key in ("trusted", "trust_reason", "trusted_at", "installed_at", *approved):
            if key in old:
                entry[key] = old[key]
    kept: set[str] = {row["plugin"] for row in entry["files"].values()}
    for plugin in found:
        if plugin.market in was:
            kept |= _adopt_one(state, entry, was[plugin.market], plugin)
    for key, _row in list(personal_state.rows_of(state["plugins"], MY_PLUGINS)):
        if key.split("/", 1)[1] not in kept:
            personal_state.remove(state, entry, key.split("/", 1)[1])
    for market in set(was) - {MY_PLUGINS}:
        markets.pop(market, None)
    personal_state.close(state, store.root, MY_PLUGINS)


def _adopt_one(
    state: dict[str, Any], entry: dict[str, Any], was: dict[str, Any], plugin: _Moved
) -> set[str]:
    """Take one plugin over; returns its id, or nothing when it was not installed."""

    rows = {
        table: {
            Path(row["root"]).name if plugin.market == MY_PLUGINS else plugin.old.name: (key, row)
            for key, row in personal_state.rows_of(state[table], plugin.market)
        }.get(plugin.old.name)
        for table in ("plugins", "pending")
    }
    held = rows["plugins"] or rows["pending"]
    if held is None:
        return set()
    plugin_id = held[0].split("/", 1)[1]
    for table, there in rows.items():
        if there is None:
            continue
        del state[table][there[0]]
        state[table][f"{MY_PLUGINS}/{plugin_id}"] = {**there[1], "marketplace": MY_PLUGINS}
    if rows["plugins"] is not None:
        record = PluginRecord.from_dict(rows["plugins"][1])
        digest = (was.get("trusted_digests") or {}).get(plugin_id)
        trusted = bool(was.get("trusted")) and digest == record.executable_digest
        if trusted or not record.has_executable_parts:
            at = str(was.get("trusted_at") or was.get("installed_at") or personal_state.now())
            entry["trusted"] = True
            entry["trusted_digests"][plugin_id] = record.executable_digest
            entry["accepted"][plugin_id] = [{"root": record.root, "at": at}]
    entry.setdefault("only_when_picked", {})[plugin_id] = True
    latest = PluginRecord.from_dict((rows["pending"] or held)[1])
    copy = Path(latest.root)
    if copy.is_dir() and source_digest(copy) == source_digest(plugin.new):
        entry["files"][plugin.new.name] = {
            "stamp": stamp_of(plugin.new),
            "source": source_digest(plugin.new),
            "plugin": plugin_id,
            "root": latest.root,
            "diagnostics": [row.to_dict() for row in latest.errors],
            "left_out": [],
            "others": [],
        }
    return {plugin_id}


__all__ = ["move"]
