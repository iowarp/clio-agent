"""Where a plugin file applies, and moving it to where it is to apply.

:class:`AppliesTo` is the one word for it: on the question about a plugin, in My plugins, in a
tool's result and in the app. It is not kept beside anything that says the same. Two things the
store has already give it:

* the place the file is in: a project's plugins apply in that project;
* "only when picked" (``only_when_picked`` of the place's record): the plugin applies only in the
  conversations it was added to, each of which names it in its own plugins
  (:mod:`clio_agent.gact.plugin_scope`). A branch of a conversation is a copy, so it has it too.

What CLIO makes for a person applies in the conversation it was made in, unless they choose more
as they accept it. A file they saved among their own applies to all of theirs.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.plugins import authored, personal_packages, personal_state
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.personal_versions import load_version
from clio_agent.plugins.plugin_secrets import move_plugin_secrets
from clio_agent.plugins.records import PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore


class AppliesTo(StrEnum):
    """Where a plugin is used."""

    #: The conversations it was added to, and no other.
    here = "here"
    #: The conversations of the project whose folder holds it.
    workspace = "workspace"
    #: Every conversation of the person.
    every_conversation = "every_conversation"


def applies_to(place: Place, picked: bool) -> AppliesTo:
    """Where a plugin file of ``place`` applies; ``picked``: only where it is added."""

    if picked:
        return AppliesTo.here
    return AppliesTo.workspace if place is Place.project else AppliesTo.every_conversation


def move(
    store: PluginStore,
    plugin: str,
    old: tuple[str, Place, Path],
    new: tuple[str, Place, Path, str],
) -> str:
    """Move a plugin's file to the other place, with all that the person decided about it.

    The versions they accepted, what they approved and their secrets go along, so nothing is
    asked again. What the plugin kept (its records, settings and data) is by its id and stays.

    Args:
        store: The plugin store.
        plugin: The plugin's id.
        old: The marketplace, the place and the folder it is in.
        new: Those it goes to, with the project's folder.

    Returns:
        The plugin's reference from now on.

    Raises:
        StoreError: ``plugin_not_installed``; ``plugin_file_taken``: there is a file of that name;
            ``plugin_files_unreadable``: the file could not be moved.
    """

    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    was, _place, folder = old
    market, place, target, project = new
    moved: PluginRecord | None = None
    with store.changing() as state:
        entry = state["marketplaces"].get(was) or {}
        name = next(
            (name for name, row in (entry.get("files") or {}).items() if row["plugin"] == plugin),
            None,
        )
        if name is None:
            raise StoreError("plugin_not_installed", f"{was}/{plugin} is no plugin file here")
        if (target / name).exists():
            raise StoreError(
                "plugin_file_taken", f"{target} has a file {name} already. Rename one of the two"
            )
        there = personal_state.place_entry(state, market, target, place, project)
        moved = _hand_over(state, entry, there, plugin, name)
        personal_state.close(state, store.root, was)
        personal_state.close(state, store.root, market)
        try:
            target.mkdir(parents=True, exist_ok=True)
            shutil.move(folder / name, target / name)
        except OSError as exc:  # the state is written only when this block ends
            raise StoreError("plugin_files_unreadable", f"{name} was not moved: {exc}") from exc
    authored.move_record(store.root, plugin, was, market)
    move_plugin_secrets(was, market, plugin)
    personal_packages.remove(f"{was}/{plugin}")
    if moved is not None:
        personal_packages.install(moved)
    return f"{market}/{plugin}"


def _hand_over(
    state: dict[str, Any], old: dict[str, Any], new: dict[str, Any], plugin: str, name: str
) -> PluginRecord | None:
    """Give one place's record what the other had of a plugin; the version that runs."""

    runs = personal_state.running(state, old, plugin)
    waits = personal_state.candidate(state, old, plugin)
    personal_state.end_run_hold(state, old["id"], plugin)
    for table in ("plugins", "pending"):
        state[table].pop(f"{old['id']}/{plugin}", None)
    for kept in (*personal_state.SETTINGS, "accepted", "trusted_digests"):
        held: Mapping[str, Any] = old.get(kept) or {}
        if plugin in held:
            new.setdefault(kept, {})[plugin] = held[plugin]
            del old[kept][plugin]
    new["files"][name] = {**old["files"].pop(name), "others": []}
    record = None
    if runs is not None:
        record = load_version(Path(runs.root), new["id"], plugin, trusted=True)
        state["plugins"][f"{new['id']}/{plugin}"] = record.to_dict()
        new["trusted"] = True
        new["trusted_digests"][plugin] = record.executable_digest
    if waits is not None:
        personal_state.wait(state, new, waits)
    return record


__all__ = ["AppliesTo", "applies_to", "move"]
