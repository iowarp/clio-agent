"""What the plugin store keeps of the folders of plugin files, in its one ``state.json``.

Each folder is a marketplace of the store, so its plugins resolve, are trusted and are held for
a run as any other's: the person's own is ``private-local``, a project's ``project-<key>``. Its
record has no commit and no snapshot of the whole; beside what every marketplace has, it has::

    place            "personal" or "project"
    project          the project's folder
    files            by name in the folder: stamp, source digest, plugin, the version made of
                     it (root), what is wrong with it, what of it does not ship
    accepted         by plugin: the versions the person accepted, oldest first, with ``undone``
                     for one they went back from
    set_aside        by plugin: the versions they said no to, or went back from
    keep_applying    by plugin: true
    opens            by plugin: the types of file its viewers open by the person's yes, each with
                     the view and when (:mod:`clio_agent.gact.views.made_viewers`)
    only_when_picked, own_access, shared_sign_ins, approved_hosts, approved_methods, approved_sign_ins,
    approved_capabilities
                     as for any marketplace

The version that runs is the plugin's row in ``plugins``; one that waits is in ``pending``. A
new plugin of the person's own is in ``plugins`` too, untrusted, so it can be found and offered;
a project's new plugin is only in ``pending``.

The functions that take a ``state`` change it in place; their caller holds the store's lock and
writes it.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from collections.abc import Iterator, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from clio_agent import paths
from clio_agent.plugins import run_holds
from clio_agent.plugins.loader import PluginLoadError
from clio_agent.plugins.personal_versions import load_version
from clio_agent.plugins.records import (
    BUILTIN_MARKETPLACE,
    SCRIPT_MARKETPLACE,
    Diagnostic,
    PluginRecord,
)

#: The marketplace of the person's own plugins, in the store and in every reference.
MY_PLUGINS = "private-local"
#: What the marketplace of a project's plugins starts with; no other may.
PROJECT_PREFIX = "project-"
#: The folder of the person's plugins, in CLIO's configuration folder.
MY_PLUGINS_FOLDER = "my-plugins"
#: The versions of a plugin that can be gone back to.
_VERSIONS_KEPT = 20


class Place(StrEnum):
    """The two places a plugin file can be in."""

    #: The person's own. Its plugins apply to all of their conversations, or to those each was
    #: added to (:mod:`.applies_to`).
    personal = "personal"
    #: A project's. They apply to the conversations of its workspace.
    project = "project"


def my_plugins_folder(store_root: Path) -> Path:
    """The folder of the person's plugin files.

    It is ``my-plugins/`` in CLIO's configuration folder, wherever the person's plugin store is.
    A store that is not theirs, such as a test's, has its own inside it.
    """

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - it uses this

    if store_root == plugin_store_root(provision=False):
        return paths.user_config_dir() / MY_PLUGINS_FOLDER
    return store_root / MY_PLUGINS_FOLDER


def project_plugins_folder(project: str | Path) -> Path:
    """The folder of a project's plugin files."""

    return paths.workspace_shared_dir(project) / "plugins"


def project_market(project: str | Path) -> str:
    """The marketplace of a project's plugins. A clone or a worktree is another project."""

    return f"{PROJECT_PREFIX}{paths.workspace_key(project)[:16]}"


# --------------------------------------------------------------- the policy's limits


def place_allowed(place: Place) -> bool:
    """Whether plugin files of ``place`` are used at all: a managed policy can say no."""

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    if place is Place.personal:
        return conf.resolve(
            "plugins.my_plugins", env="CLIO_MY_PLUGINS", default=True, cast=conf.as_bool
        )
    return conf.resolve(
        "plugins.project_plugins", env="CLIO_PROJECT_PLUGINS", default=True, cast=conf.as_bool
    )


def plugin_allowed(plugin: str) -> bool:
    """Whether a plugin file with this id is used: a managed policy can list those that are."""

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    listed: list[str] = conf.resolve(
        "plugins.allowed_files", env="CLIO_ALLOWED_PLUGIN_FILES", default=[], cast=conf.as_csv
    )
    return not listed or plugin in listed


def is_there(entry: Mapping[str, Any] | None, plugin: str, project: str | Path | None) -> bool:
    """Whether a plugin of the marketplace ``entry`` exists for who asks: a project's plugins
    only in that project, and a plugin file only where the policy lets it."""

    if entry is None or not entry.get("place"):
        return True
    place = Place(entry["place"])
    if place is Place.project and (project is None or entry["id"] != project_market(project)):
        return False
    return place_allowed(place) and plugin_allowed(plugin)


# ------------------------------------------------------------- what the person set


def holder_of(state: dict[str, Any], market: str) -> dict[str, Any] | None:
    """Where what the person set for the plugins of ``market`` is kept: its record, or
    ``None``. CLIO's own plugins and what scripts bring have none, and cannot be removed:
    theirs is beside those."""

    if market == BUILTIN_MARKETPLACE:
        return state
    if market == SCRIPT_MARKETPLACE:
        kept: dict[str, Any] = state.setdefault("script", {})
        return kept
    return state["marketplaces"].get(market)


def settings_of(state: dict[str, Any], market: str, name: str, plugin: str) -> Any:
    """What the person set under ``name`` for a plugin; empty when they did not."""

    return ((holder_of(state, market) or {}).get(name) or {}).get(plugin) or ()


#: What a place's record has of each plugin that is not its versions.
SETTINGS = (
    "approved_hosts",
    "approved_methods",
    "approved_sign_ins",
    "approved_capabilities",
    "unseen_cards",
    "only_when_picked",
    "keep_applying",
    "opens",
    "own_access",
    "shared_sign_ins",
    "packages",
    "set_aside",
)


def forget_settings(entry: dict[str, Any], plugin: str) -> None:
    """A plugin left: what the person set for it goes. That they accepted its versions stays,
    so the same files are not asked about again when they come back."""

    for name in SETTINGS:
        (entry.get(name) or {}).pop(plugin, None)


# ------------------------------------------------------------------- the record


def place_entry(
    state: dict[str, Any], market: str, folder: Path, place: Place, project: str
) -> dict[str, Any]:
    """The record of a folder of plugin files, made when there is none."""

    entry = state["marketplaces"].setdefault(
        market,
        {
            "id": market,
            "place": place.value,
            "project": project,
            "format": "agent-plugins",
            "trusted": False,
            "trust_reason": "",
            "trusted_digests": {},
            "fetch_cache": [],
            "installed_at": now(),
            "files": {},
            "accepted": {},
        },
    )
    entry["source"] = entry["url"] = str(folder)
    return entry


def close(state: dict[str, Any], store_root: Path, market: str) -> None:
    """End a change to a folder's plugins: say what is wrong with them, and name their content.

    ``snapshot`` is no folder here. It changes with every version, so that what is trusted is
    what was reviewed (:meth:`~clio_agent.plugins.store.PluginStore.trust`).
    """

    entry = state["marketplaces"][market]
    entry["diagnostics"] = [row for file in entry["files"].values() for row in file["diagnostics"]]
    roots = [
        f"{key}\0{row['root']}"
        for table in ("plugins", "pending")
        for key, row in sorted(rows_of(state[table], market))
    ]
    content = hashlib.sha256("\n".join(roots).encode()).hexdigest()[:16]
    entry["snapshot"] = str(store_root / "snapshots" / market / f"all-{content}")
    entry["updated_at"] = now()


def rows_of(table: Mapping[str, Any], market: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """The rows of a table of the state that are of ``market``."""

    return ((key, row) for key, row in table.items() if key.split("/", 1)[0] == market)


def now() -> str:
    """The time as the state has it."""

    return _dt.datetime.now(_dt.UTC).isoformat()


# -------------------------------------------------------------------- the versions


def running(state: Mapping[str, Any], entry: Mapping[str, Any], plugin: str) -> PluginRecord | None:
    """The version of a plugin that runs: the one the person accepted."""

    row = state["plugins"].get(f"{entry['id']}/{plugin}")
    if row is None or entry["trusted_digests"].get(plugin) != row["executable_digest"]:
        return None
    return PluginRecord.from_dict(row)


def candidate(
    state: Mapping[str, Any], entry: Mapping[str, Any], plugin: str
) -> PluginRecord | None:
    """The version of a plugin that waits for the person: a change, or the first one."""

    key = f"{entry['id']}/{plugin}"
    row = state["pending"].get(key)
    if row is None and running(state, entry, plugin) is None:
        row = state["plugins"].get(key)
    return None if row is None else PluginRecord.from_dict(row)


def versions(entry: Mapping[str, Any], plugin: str) -> list[dict[str, Any]]:
    """The accepted versions of a plugin that were not gone back from, oldest first."""

    return [row for row in entry["accepted"].get(plugin) or [] if not row.get("undone")]


def accept(
    state: dict[str, Any], entry: dict[str, Any], record: PluginRecord, *, remember: bool = True
) -> PluginRecord:
    """Have a version run from now on.

    Args:
        state: The store's state.
        entry: The record of the folder it is from.
        record: The version.
        remember: The person accepted it, and can go back to it. A run that trusts it until it
            ends does not.

    Raises:
        PluginLoadError: The version cannot be loaded.
        OSError: It is not on disk any more.
    """

    market, plugin = entry["id"], record.id
    record = load_version(Path(record.root), market, plugin, trusted=True)
    key = f"{market}/{plugin}"
    state["plugins"][key] = record.to_dict()
    state["pending"].pop(key, None)
    entry["trusted"] = True
    entry["trusted_digests"][plugin] = record.executable_digest
    if remember:
        kept = entry["accepted"].setdefault(plugin, [])
        if not kept or kept[-1]["root"] != record.root or kept[-1].get("undone"):
            kept.append({"root": record.root, "at": now()})
        del kept[:-_VERSIONS_KEPT]
        entry.setdefault("set_aside", {}).pop(plugin, None)
    return record


def set_aside(entry: dict[str, Any], plugin: str, root: str) -> None:
    """The person does not want a version: they are not asked about it again."""

    roots = entry.setdefault("set_aside", {}).setdefault(plugin, [])
    if root in roots:
        roots.remove(root)
    roots.append(root)
    del roots[:-_VERSIONS_KEPT]


def is_aside(entry: Mapping[str, Any], plugin: str, root: str) -> bool:
    """Whether the person said no to a version, or went back from it."""

    return root in ((entry.get("set_aside") or {}).get(plugin) or ())


def waits(state: Mapping[str, Any], record: PluginRecord) -> dict[str, Any] | None:
    """How the version ``record`` of a plugin file waits: ``{version, set_aside}``. ``None`` for
    a plugin of a marketplace, whose update is trusted with its source."""

    entry = state["marketplaces"].get(record.marketplace) or {}
    if not entry.get("place"):
        return None
    aside = is_aside(entry, record.id, record.root)
    return {"version": record.version, "set_aside": aside}


def wait(state: dict[str, Any], entry: dict[str, Any], record: PluginRecord) -> None:
    """Have a version wait for the person. The one that runs goes on."""

    market, plugin = entry["id"], record.id
    key = f"{market}/{plugin}"
    row = load_version(Path(record.root), market, plugin, trusted=False).to_dict()
    first = running(state, entry, plugin) is None
    if first and entry["place"] == Place.personal:
        state["plugins"][key] = row
        state["pending"].pop(key, None)
        return
    if first:
        state["plugins"].pop(key, None)
    state["pending"][key] = row


def remove(state: dict[str, Any], entry: dict[str, Any], plugin: str) -> None:
    """A plugin's file is gone: it leaves."""

    key = f"{entry['id']}/{plugin}"
    state["plugins"].pop(key, None)
    state["pending"].pop(key, None)
    forget_settings(entry, plugin)


def go_back(state: dict[str, Any], entry: dict[str, Any], plugin: str) -> PluginRecord:
    """Have the version accepted before the running one run again.

    The one gone back from waits, set aside, unless a later change waits already.

    Raises:
        LookupError: There is no earlier version.
    """

    kept = versions(entry, plugin)
    current = running(state, entry, plugin)
    if current is None:
        raise LookupError(plugin)
    left = [row for row in kept if row["root"] == current.root]
    earlier_ones = [row for row in kept if row["root"] != current.root]
    if not earlier_ones:
        raise LookupError(plugin)
    market, key = entry["id"], f"{entry['id']}/{plugin}"
    earlier = load_version(Path(earlier_ones[-1]["root"]), market, plugin, trusted=True)
    for row in left:
        row["undone"] = True
    state["plugins"][key] = earlier.to_dict()
    entry["trusted_digests"][plugin] = earlier.executable_digest
    if key not in state["pending"]:
        set_aside(entry, plugin, current.root)
        wait(state, entry, current)
    return earlier


def withdraw(state: dict[str, Any], entry: dict[str, Any], plugin: str) -> PluginRecord | None:
    """Take back a version that runs and that no person accepted: it waits, set aside.

    Returns:
        The version accepted before it, which runs again; ``None`` when there was none.
    """

    try:
        return go_back(state, entry, plugin)
    except LookupError:
        pass
    current = running(state, entry, plugin)
    if current is None:
        raise LookupError(plugin)
    for row in versions(entry, plugin):
        row["undone"] = True
    entry["trusted_digests"].pop(plugin, None)
    set_aside(entry, plugin, current.root)
    wait(state, entry, current)
    return None


def reapply(
    state: dict[str, Any],
    market: str,
    entry: dict[str, Any],
    store_root: Path,
    *,
    approve: bool,
    only: frozenset[str],
    remember: bool,
) -> dict[str, Any]:
    """Load what is kept of a folder's plugins again, with the trust ``entry`` has now.

    :meth:`~clio_agent.plugins.store.PluginStore.trust` comes here for these folders, and so do
    the end of a run's trust and a CLIO that reads plugins another way. A plugin trusted for
    the first time in this way was trusted where it was asked for, in one conversation: it is
    set to "Only when I pick it". :meth:`~clio_agent.plugins.personal.PersonalPlugins.accept`
    is what makes it apply everywhere.
    """

    from clio_agent.plugins.marketplace_updates import current_clio_version  # noqa: PLC0415
    from clio_agent.plugins.store import READER_VERSION  # noqa: PLC0415 - it uses this

    problems: list[Diagnostic] = []
    plugins = {
        key.split("/", 1)[1]
        for table in ("plugins", "pending")
        for key, _row in rows_of(state[table], market)
    }
    for plugin in sorted(plugins):
        key = f"{market}/{plugin}"
        try:
            waiting = candidate(state, entry, plugin)
            if approve and waiting is not None and (not only or plugin in only):
                first = not entry["accepted"].get(plugin)
                accept(state, entry, waiting, remember=remember)
                if first:
                    entry.setdefault("only_when_picked", {})[plugin] = True
                continue
            row = state["plugins"].get(key)
            if row is not None and running(state, entry, plugin) is None:
                # New, or a version whose trust just ended while an earlier one keeps its own.
                if plugin in entry["trusted_digests"]:
                    state["pending"][key] = row
                else:
                    wait(state, entry, PluginRecord.from_dict(row))
            for table, trusted in (("plugins", True), ("pending", False)):
                if (row := state[table].get(key)) is None:
                    continue
                trusted = trusted and running(state, entry, plugin) is not None
                record = load_version(Path(row["root"]), market, plugin, trusted=trusted)
                state[table][key] = record.to_dict()
                if trusted:  # the same files, whatever a newer CLIO makes of them
                    entry["trusted_digests"][plugin] = record.executable_digest
        except (OSError, PluginLoadError) as exc:
            problems.append(Diagnostic("error", "snapshot_missing", str(exc), plugin))
    entry["reader"] = READER_VERSION
    entry["read_by"] = current_clio_version()
    close(state, store_root, market)
    return summary(state, market, problems)


def summary(
    state: Mapping[str, Any], market: str, problems: list[Diagnostic] | None = None
) -> dict[str, Any]:
    """What an install of a marketplace answers, for a folder of plugin files."""

    entry = state["marketplaces"][market]
    ids = sorted(key.split("/", 1)[1] for key, _row in rows_of(state["plugins"], market))
    held = [plugin for plugin in ids if running(state, entry, plugin) is None]
    held += sorted(key.split("/", 1)[1] for key, _row in rows_of(state["pending"], market))
    return {
        "marketplace": market,
        "format": entry["format"],
        "trusted": entry["trusted"],
        "commit": "",
        "plugins": [plugin for plugin in ids if plugin not in held],
        "pending_trust": held,
        "agents": [],
        "diagnostics": [
            *entry.get("diagnostics", []),
            *(row.to_dict() for row in problems or ()),
        ],
    }


def end_run_hold(state: dict[str, Any], market: str, plugin: str) -> None:
    """The person decided about a plugin a run holds: what they decided stays when it ends."""

    run_holds.person_trusted(state, market, frozenset({plugin}))


__all__ = [
    "MY_PLUGINS",
    "MY_PLUGINS_FOLDER",
    "PROJECT_PREFIX",
    "SETTINGS",
    "Place",
    "accept",
    "candidate",
    "close",
    "end_run_hold",
    "forget_settings",
    "go_back",
    "is_aside",
    "is_there",
    "my_plugins_folder",
    "now",
    "place_allowed",
    "place_entry",
    "plugin_allowed",
    "project_market",
    "project_plugins_folder",
    "reapply",
    "remove",
    "rows_of",
    "running",
    "set_aside",
    "settings_of",
    "summary",
    "versions",
    "wait",
    "waits",
]
