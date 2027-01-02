"""My plugins and a project's plugins: the files a person edits, and the versions that run.

A plugin file is a ``.py`` file or a folder in one of two places:

=================  =======================================  ================================
Place              Folder                                   Applies to
=================  =======================================  ================================
``personal``       ``my-plugins/`` in CLIO's configuration  Every conversation of the person,
                                                            or those it was added to
``project``        ``.clio-agent/shared/plugins/``          The conversations of the workspace
=================  =======================================  ================================

:meth:`PersonalPlugins.refresh` notices what changed and reads it, without running it. It is
called when it matters: before a turn, when an agent is resolved, and when the app lists
plugins. No watcher runs: nothing of a changed file applies earlier than the next message, and
the look is one walk over the files' sizes and times. The server that runs a workspace's agent
looks, so a remote agent's project is read where it is.

What runs is the version the person accepted (:mod:`.personal_versions`), never the file. A
changed file applies by itself or waits:

* the text of a plugin of the person's own (its ``.md`` files and pictures) applies, unless
  CLIO wrote it: what an agent changes is always asked about;
* code, and anything the card shows, waits, with the difference to the version that runs. After
  "Accept future edits too" only what the card shows does;
* a project's plugin waits for every change, its text included, because others write it;
* a file with a mistake waits for the person to correct it.

A project is one folder: the same files in a clone or a worktree are asked about once there, and
files that were accepted in a project are never asked about again in it.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.plugins import applies_to as places
from clio_agent.plugins import authored, personal_packages, personal_state, seen_cards
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE
from clio_agent.plugins.card import Card, CardDifference, CardSetting, card, difference
from clio_agent.plugins.code import CodeHome, home_of
from clio_agent.plugins.declaration import PluginDeclaration, RuntimeId
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.loader import PluginLoadError
from clio_agent.plugins.npm_card import BroughtNpm, brought_npm
from clio_agent.plugins.personal_state import (
    MY_PLUGINS,
    Place,
    place_allowed,
    project_market,
    project_plugins_folder,
)
from clio_agent.plugins.personal_versions import (
    FileReading,
    declaration_of,
    is_version,
    keep_card,
    left_out_rows,
    load_version,
    lock_of,
    plugin_files,
    read_file,
    source_digest,
    stamp_of,
    version_id,
)
from clio_agent.plugins.plugin_secrets import forget_plugin_secrets
from clio_agent.plugins.records import Diagnostic, PluginRecord
from clio_agent.plugins.store import Approved, StoreError
from clio_agent.runtime import sandbox_outside
from clio_agent.runtime.managed_runtimes import download_bytes

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

#: When this process last looked at a place, by store and marketplace (``time.monotonic``).
_LOOKS: dict[tuple[str, str], float] = {}


class ChangeKind(StrEnum):
    """What became of a changed plugin file."""

    #: The new version runs from the next message.
    applied = "applied"
    #: It waits for the person.
    waiting = "waiting"
    #: It has a mistake, or shares its id. The version accepted before goes on.
    mistake = "mistake"
    #: The file is gone, and the plugin with it.
    removed = "removed"


@dataclass(frozen=True)
class PluginChange:
    """One changed plugin file, as :meth:`PersonalPlugins.refresh` found it."""

    kind: ChangeKind
    ref: str
    #: The file's name in its place; empty when it is gone.
    file: str = ""
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class Waiting:
    """A version of a plugin that runs only once the person accepts it."""

    ref: str
    place: Place
    #: The file, and its name in its place.
    path: Path
    #: Names the version, for :meth:`PersonalPlugins.accept` and ``decline``.
    version: str
    #: Its card; ``None`` for a plugin of another host's format, which has none.
    card: Card | None
    #: What the card of the version that runs does not show; ``None`` when none runs.
    difference: CardDifference | None
    #: Its code is other than that of the version that runs.
    code_changed: bool
    #: The packages it installs, as ``(name, version)``; empty while they are not looked up,
    #: which accepting it does.
    packages: tuple[tuple[str, str], ...]
    #: The npm packages it installs, in the same way; ``None``: none, or not looked up.
    npm: BroughtNpm | None
    #: Those are other than the packages of the version that runs.
    packages_changed: bool
    #: "Accept future edits too" can be offered with it.
    can_keep_applying: bool
    #: The person said no to this version, or went back from it: they are not asked again.
    set_aside: bool
    #: Where it applies once accepted, when the person does not choose.
    applies_to: AppliesTo
    #: What they can choose as they accept it: for the first version of what CLIO made.
    choices: tuple[AppliesTo, ...]


@dataclass(frozen=True)
class PluginFileRow:
    """One plugin file, as My plugins lists it."""

    ref: str
    #: Its id; the file's name when none can be read.
    plugin: str
    place: Place
    path: Path
    #: The version that runs, and its card.
    running: PluginRecord | None
    running_card: Card | None
    waiting: Waiting | None
    #: What is wrong with the file, with the line.
    diagnostics: tuple[Diagnostic, ...]
    #: What of it is not part of the plugin: rows of :class:`~.package_contents.LeftOut`.
    left_out: tuple[dict[str, str], ...]
    #: Where else a plugin has this id. Until one of them is renamed it applies nowhere.
    taken_by: tuple[str, ...]
    applies_to: AppliesTo
    #: Where it can be set to apply, from here.
    choices: tuple[AppliesTo, ...]
    keep_applying: bool
    #: "Accept future edits too" can be set.
    can_keep_applying: bool
    approved_hosts: tuple[str, ...]
    #: ``POST api.example.org``: what its code that only reads may send there.
    approved_methods: tuple[str, ...]
    #: ``ndp ndp.example.org``: where it may use a sign-in, beside what they connected.
    approved_sign_ins: tuple[str, ...]
    #: ``microphone``: what its pages may use, beside what its class lists.
    approved_capabilities: tuple[str, ...]
    #: There is an earlier version to go back to.
    can_undo: bool
    #: The types of file its viewers open by the person's yes to it.
    opens: tuple[str, ...]


@dataclass(frozen=True)
class _Folder:
    """One of the two places, for the project at hand."""

    place: Place
    market: str
    path: Path
    project: str = ""


@dataclass
class _Look:
    """What a refresh of one place found outside the store's lock."""

    stamps: dict[str, str]
    readings: dict[str, FileReading] = field(default_factory=dict)


def can_confine(market: str) -> bool:
    """Whether the code of a plugin file runs in a process this computer confines."""

    from clio_agent.plugins import own_access  # noqa: PLC0415 - heavy

    return home_of(market) is not CodeHome.server and own_access.can_confine()


class PersonalPlugins:
    """The person's own plugin files, and those of one project."""

    def __init__(self, store: PluginStore, project: str | Path | None = None) -> None:
        """Look at the plugin files of ``store``.

        Args:
            store: The person's plugin store.
            project: The folder of the workspace, whose plugins count too. Without it there are
                only the person's own.
        """

        self.store = store
        self.project = Path(project) if project else None

    def _folders(self) -> list[_Folder]:
        """The places there are; one a managed policy turned off is none."""

        found = [_Folder(Place.personal, MY_PLUGINS, self.store.my_plugins)]
        if self.project is not None:
            path = project_plugins_folder(self.project)
            project = str(self.project)
            found.append(_Folder(Place.project, project_market(project), path, project))
        return [folder for folder in found if place_allowed(folder.place)]

    def _folder(self, ref: str) -> tuple[_Folder, str]:
        market, _, plugin = ref.partition("/")
        for folder in self._folders():
            if folder.market == market and plugin:
                return folder, plugin
        raise _not_there(ref)

    @contextmanager
    def _changing(self) -> Iterator[dict[str, Any]]:
        try:
            with self.store.changing() as state:
                yield state
        except (PluginLoadError, OSError) as exc:
            raise StoreError("snapshot_missing", f"a kept version cannot be read: {exc}") from exc

    # ------------------------------------------------------------------ noticing

    def refresh(self) -> tuple[PluginChange, ...]:
        """Notice what changed in the plugin files, and read it.

        A change found after something ran outside the sandbox since the last look may not be
        the person's (:func:`~clio_agent.runtime.sandbox_outside.ran_since`), so "Accept
        future edits too" is suspended for it.

        Returns:
            What became of each changed file. Nothing changed: nothing, after one look at the
            files' sizes and times, without the store's lock.
        """

        changes: list[PluginChange] = []
        for folder in self._folders():
            key, now = (str(self.store.root), folder.market), time.monotonic()
            changes += self._refresh(folder, sandbox_outside.ran_since(_LOOKS.get(key, 0.0)))
            _LOOKS[key] = now
        for change in changes:
            logger.info(
                "plugin file %s ref=%s file=%s diagnostics=%s",
                *(change.kind, change.ref, change.file),
                ",".join(row.code for row in change.diagnostics),
            )
        return tuple(changes)

    def _refresh(self, folder: _Folder, outside_fence: bool) -> list[PluginChange]:
        try:
            files = plugin_files(folder.path)
        except OSError as exc:
            # What was read before goes on: nobody took the plugins out.
            logger.warning(
                "plugin files not read reason=plugin_folder_unreadable folder=%s: %s",
                *(folder.path, exc),
            )
            return []
        entry = self.store.view()["marketplaces"].get(folder.market) or {}
        if entry and not entry.get("place"):
            return []  # could not be moved here yet, which the start logged (personal_move)
        known = entry.get("files") or {}
        if not files and not known:
            return []
        look = _Look({name: stamp_of(path) for name, path in files.items()})
        changed = [
            name for name in files if _known_stamp(known, name) != _with_others(look, known, name)
        ]
        in_place = entry.get("source") == str(folder.path)  # else the home was moved
        if not changed and set(known) <= set(files) and in_place:
            return []
        for name in changed:
            look.readings[name] = self._read(folder, files[name], known.get(name) or {})
        with self._changing() as state:
            changes = self._settle(state, folder, look, outside_fence)
        for change in changes:
            if change.kind is ChangeKind.removed:
                personal_packages.remove(change.ref)
            elif change.kind is ChangeKind.applied:
                state = self.store.view()
                entry = state["marketplaces"][folder.market]
                record = personal_state.running(state, entry, change.ref.partition("/")[2])
                if record is not None:
                    personal_packages.install(record)
        return changes

    def _read(self, folder: _Folder, path: Path, known: Mapping[str, Any]) -> FileReading:
        """Read a changed file; one that was only touched is known already."""

        if known.get("source") and not known.get("others") and not path.is_symlink():
            stamp = stamp_of(path)
            same_reader = stamp.split(":")[0] == known["stamp"].split(":")[0]
            with suppress(OSError):  # it is read below, which says what is wrong
                if same_reader and source_digest(path) == known["source"]:
                    return FileReading(path.name, stamp, known["source"], known["plugin"])
        entry = self.store.view()["marketplaces"].get(folder.market) or {"accepted": {}}
        return read_file(
            self.store.root,
            folder.market,
            path,
            lambda plugin: personal_packages.accepted_locks(entry, plugin),
        )

    def _settle(
        self, state: dict[str, Any], folder: _Folder, look: _Look, outside_fence: bool
    ) -> list[PluginChange]:
        """Take what was found into the state."""

        entry = personal_state.place_entry(
            state, folder.market, folder.path, folder.place, folder.project
        )
        files: dict[str, dict[str, Any]] = entry["files"]
        news = _note(files, folder, look)
        shared = Counter(row["plugin"] for row in files.values() if row["plugin"])
        changes: list[PluginChange] = []
        for name, reading in news.items():
            plugin = files[name]["plugin"]
            ref = f"{folder.market}/{plugin or name}"
            if reading.record is None or shared[plugin] > 1:
                rows = reading.diagnostics or (_taken(name, plugin, files[name]["others"]),)
                state["pending"].pop(ref, None)
                if personal_state.running(state, entry, plugin) is None:
                    state["plugins"].pop(ref, None)  # a first version that is not in the file now
                changes.append(PluginChange(ChangeKind.mistake, ref, name, rows))
                continue
            kind = self._take(
                state, entry, folder, reading.record, folder.path / name, outside_fence
            )
            if kind is not None:
                changes.append(PluginChange(kind, ref, name, reading.diagnostics))
        there = {row["plugin"] for row in files.values()}
        held = {
            key.split("/", 1)[1]
            for table in ("plugins", "pending")
            for key, _row in personal_state.rows_of(state[table], folder.market)
        }
        for plugin in sorted(held - there):
            personal_state.remove(state, entry, plugin)
            try:
                forget_plugin_secrets([folder.market], plugin)
            except Exception as exc:  # noqa: BLE001 - said here; the plugin's file is gone
                logger.warning(
                    "a removed plugin's secrets are still saved reason=vault_not_available "
                    "plugin=%s/%s error=%s",
                    folder.market,
                    plugin,
                    type(exc).__name__,
                )
            changes.append(PluginChange(ChangeKind.removed, f"{folder.market}/{plugin}"))
        personal_state.close(state, self.store.root, folder.market)
        return changes

    def _take(
        self,
        state: dict[str, Any],
        entry: dict[str, Any],
        folder: _Folder,
        record: PluginRecord,
        file: Path,
        outside_fence: bool,
    ) -> ChangeKind | None:
        """Have a new version of a plugin run or wait; ``None`` when it is the one that runs."""

        plugin, own = record.id, folder.place is Place.personal
        current = personal_state.running(state, entry, plugin)
        if current is not None and _same(current, record):
            state["pending"].pop(f"{folder.market}/{plugin}", None)
            return None
        by_clio = own and self._by_clio(folder, plugin, file)
        known = any(row["root"] == record.root for row in personal_state.versions(entry, plugin))
        text = own and not record.has_executable_parts
        if current is None:
            applies = known or text
        else:
            told = self._difference(folder, current, record)
            unseen = told is not None and told.empty
            same_code = current.executable_digest == record.executable_digest
            only_text = own and same_code and (unseen or told is None) and not by_clio
            kept = bool((entry.get("keep_applying") or {}).get(plugin))
            kept = kept and not by_clio and not outside_fence
            applies = known or only_text or (kept and unseen and self._can_keep(folder, record))
        if not applies:
            personal_state.wait(state, entry, record)
            return ChangeKind.waiting
        if current is None and not known and by_clio:
            # What CLIO wrote reaches a conversation when it is added there, until the person
            # has it apply to more.
            entry.setdefault("only_when_picked", {})[plugin] = True
        self._keep(folder, personal_state.accept(state, entry, record))
        return ChangeKind.applied

    # -------------------------------------------------------------------- listing

    def listed(self) -> list[PluginFileRow]:
        """Every plugin file of the places, with what is wrong with it. It does not refresh."""

        state, ids = self.store.view(), self._ids()
        return [
            self._row(state, entry, folder, name, row, ids)
            for folder, entry, name, row in self._files()
        ]

    def _files(self) -> Iterator[tuple[_Folder, Mapping[str, Any], str, Mapping[str, Any]]]:
        """Every known plugin file: its place, the place's record, its name and its row."""

        markets = self.store.view()["marketplaces"]
        for folder in self._folders():
            entry = markets.get(folder.market) or {}
            for name, row in sorted((entry.get("files") or {}).items()):
                yield folder, entry, name, row

    def _ids(self) -> dict[str, set[str]]:
        """Where each installed plugin's id is used, by marketplace."""

        ids: dict[str, set[str]] = {}
        for record in self.store.records(self.project):
            ids.setdefault(record.id, set()).add(record.marketplace)
        return ids

    def _row(
        self,
        state: Mapping[str, Any],
        entry: Mapping[str, Any],
        folder: _Folder,
        name: str,
        row: Mapping[str, Any],
        ids: Mapping[str, set[str]],
    ) -> PluginFileRow:
        plugin = row["plugin"]
        market = folder.market
        taken = [str(folder.path / other) for other in row["others"]]
        taken += _elsewhere(ids, folder, plugin)
        shared = bool(row["others"])
        problems = [Diagnostic(**problem) for problem in row["diagnostics"]]
        if taken:
            problems.append(_taken(name, plugin, taken))
        if plugin and not personal_state.plugin_allowed(plugin):
            problems.append(_not_allowed(name, plugin))
        current = None if shared else personal_state.running(state, entry, plugin)
        kept = [] if shared else personal_state.versions(entry, plugin)
        return PluginFileRow(
            ref=f"{market}/{plugin or name}",
            plugin=plugin or name,
            place=folder.place,
            path=folder.path / name,
            running=current,
            running_card=self._card(folder, current) if current else None,
            waiting=self._waiting(state, entry, folder, name, plugin) if not taken else None,
            diagnostics=tuple(problems),
            left_out=tuple(row["left_out"]),
            taken_by=tuple(taken),
            applies_to=self._applies_to(folder, plugin),
            choices=self._choices(),
            keep_applying=bool((entry.get("keep_applying") or {}).get(plugin)),
            can_keep_applying=current is not None and self._can_keep(folder, current),
            approved_hosts=self.store.approved_hosts(market, plugin),
            approved_methods=self.store.approved(market, plugin, Approved.method),
            approved_sign_ins=self.store.approved(market, plugin, Approved.sign_in),
            approved_capabilities=self.store.approved(market, plugin, Approved.capability),
            can_undo=current is not None and any(it["root"] != current.root for it in kept),
            opens=tuple(sorted((entry.get("opens") or {}).get(plugin) or ())),
        )

    def find(self, plugin: str) -> Path | None:
        """The file of ``plugin``, by its id, or by its name while a mistake keeps the id from
        being read; ``None`` when there is none. The person's own come before the project's."""

        self.refresh()
        return next(
            (
                folder.path / name
                for folder, _entry, name, row in self._files()
                if plugin in (row["plugin"], Path(name).stem)
            ),
            None,
        )

    def folders(self) -> dict[str, str]:
        """The folder of each place, whether or not it is there yet."""

        return {folder.place.value: str(folder.path) for folder in self._folders()}

    def changes(self, ref: str, *, applied: bool = False) -> dict[str, Any]:
        """What the version that waits changes in the plugin's files: those added, removed and
        changed, and the text of it. A first version adds them all.

        Args:
            ref: The plugin.
            applied: What the version that runs changed of the one accepted before, instead.

        Raises:
            StoreError: ``plugin_not_installed``: nothing waits (or runs) under this reference.
        """

        folder, plugin = self._folder(ref)
        state = self.store.view()
        entry = state["marketplaces"].get(folder.market)
        runs = personal_state.running(state, entry, plugin) if entry else None
        new = runs if applied else personal_state.candidate(state, entry, plugin) if entry else None
        if entry is None or new is None:
            raise _not_there(ref)
        if applied:
            kept = personal_state.versions(entry, plugin)
            earlier = [row["root"] for row in kept if row["root"] != new.root]
            return authored.changes(Path(earlier[-1]) if earlier else None, Path(new.root))
        old = runs
        return authored.changes(Path(old.root) if old else None, Path(new.root))

    def waiting(self) -> list[Waiting]:
        """What the person is to be asked about now, in the order of the files.

        A version they said no to, or went back from, is not among them: a new change is.
        """

        rows = [row.waiting for row in self.listed()]
        return [row for row in rows if row is not None and not row.set_aside]

    def _waiting(
        self,
        state: Mapping[str, Any],
        entry: Mapping[str, Any],
        folder: _Folder,
        name: str,
        plugin: str,
    ) -> Waiting | None:
        record = personal_state.candidate(state, entry, plugin) if plugin else None
        if record is None:
            return None
        current = personal_state.running(state, entry, plugin)
        packages, now = _packages(record), _packages(current) if current else ()
        npm, npm_now = brought_npm(record), brought_npm(current) if current else None
        made = self._made_first(entry, folder, record)
        return Waiting(
            ref=f"{folder.market}/{plugin}",
            place=folder.place,
            path=folder.path / name,
            version=version_id(record.root),
            card=self._card(folder, record),
            difference=self._difference(folder, current, record) if current else None,
            code_changed=current is None or _code_changed(current, record),
            packages=packages,
            npm=npm,
            packages_changed=(packages, npm) != (now, npm_now),
            can_keep_applying=self._can_keep(folder, record),
            set_aside=personal_state.is_aside(entry, plugin, record.root),
            applies_to=AppliesTo.here if made else self._applies_to(folder, plugin),
            choices=self._choices() if made else (),
        )

    # ------------------------------------------------------------- where it applies

    def _by_clio(self, folder: _Folder, plugin: str, files: Path) -> bool:
        name = authored.record_name(folder.market, plugin)
        return authored.authorship(self.store.root, name, files) is not None

    def _made_first(self, entry: Mapping[str, Any], folder: _Folder, record: PluginRecord) -> bool:
        """Whether a version is the first of a plugin CLIO made: it applies where it was made,
        and the person can choose more. In a project's folder somebody chose already."""

        first = folder.place is Place.personal and not entry["accepted"].get(record.id)
        return first and self._by_clio(folder, record.id, Path(record.root))

    def _applies_to(self, folder: _Folder, plugin: str) -> AppliesTo:
        picked = self.store.only_when_picked(folder.market, plugin)
        return places.applies_to(folder.place, picked)

    def _choices(self) -> tuple[AppliesTo, ...]:
        there = {folder.place for folder in self._folders()}
        needs = {
            AppliesTo.workspace: Place.project,
            AppliesTo.every_conversation: Place.personal,
        }
        return tuple(to for to in AppliesTo if to not in needs or needs[to] in there)

    def set_applies_to(self, ref: str, to: AppliesTo) -> str:
        """Set where a plugin applies. Its file is moved when that is another place.

        ``here`` names no conversation: :mod:`clio_agent.gact.plugin_scope` does.

        Returns:
            The plugin's reference from now on.

        Raises:
            StoreError: ``plugin_not_installed``; ``applies_to_not_offered``: there is no project
                here, or a policy turned the place off; ``plugin_file_taken``;
                ``plugin_files_unreadable``.
        """

        folder, plugin = self._folder(ref)
        if not any(
            other == folder and row["plugin"] == plugin for other, _, _, row in self._files()
        ):
            raise _not_there(ref)
        there = self._place_for(folder, to)
        if there != folder:
            ref = places.move(
                self.store,
                plugin,
                (folder.market, folder.place, folder.path),
                (there.market, there.place, there.path, there.project),
            )
        with self._changing() as state:
            entry = state["marketplaces"][there.market]
            self._set_picked(entry, plugin, to is AppliesTo.here)
            runs = personal_state.running(state, entry, plugin)
            if runs is not None and not self._can_keep(there, runs):
                (entry.get("keep_applying") or {}).pop(plugin, None)
        self.refresh()
        return ref

    def _place_for(self, folder: _Folder, to: AppliesTo) -> _Folder:
        """The place a plugin of ``folder`` is in once it applies to ``to``."""

        if to not in self._choices():
            raise StoreError(
                "applies_to_not_offered", f"a plugin cannot be set to apply to {to.value} here"
            )
        if to is AppliesTo.here:
            return folder
        wanted = Place.project if to is AppliesTo.workspace else Place.personal
        return next(it for it in self._folders() if it.place is wanted)

    @staticmethod
    def _set_picked(entry: dict[str, Any], plugin: str, on: bool) -> None:
        if on:
            entry.setdefault("only_when_picked", {})[plugin] = True
        else:
            (entry.get("only_when_picked") or {}).pop(plugin, None)

    def applied(self) -> tuple[str, ...]:
        """The plugins that apply to every conversation here, by reference.

        Those are the usable ones that do not apply only where they are added.
        """

        return tuple(
            ref for ref in self.usable() if not self.store.only_when_picked(*ref.split("/", 1))
        )

    def usable(self) -> tuple[str, ...]:
        """The accepted plugins whose id no other plugin has, by reference."""

        state, ids = self.store.view(), self._ids()
        found: list[str] = []
        for folder, entry, _name, row in self._files():
            plugin = row["plugin"]
            if (
                plugin
                and not row["others"]
                and not _elsewhere(ids, folder, plugin)
                and personal_state.plugin_allowed(plugin)
                and personal_state.running(state, entry, plugin) is not None
            ):
                found.append(f"{folder.market}/{plugin}")
        return tuple(found)

    def summary(self) -> dict[str, Any]:
        """The person's own plugins as the install of a marketplace answers."""

        state = self.store.read_state()  # its own copy: the record may have to be made
        if MY_PLUGINS not in state["marketplaces"]:
            personal_state.place_entry(state, MY_PLUGINS, self.store.my_plugins, Place.personal, "")
        return personal_state.summary(state, MY_PLUGINS)

    # ------------------------------------------------------------------- deciding

    def accept(
        self,
        ref: str,
        version: str,
        *,
        keep_applying: bool = False,
        seen: bool = True,
        applies_to: AppliesTo | None = None,
    ) -> PluginRecord:
        """The person accepts a version: it runs from the next message, where it applies.

        One that runs already is theirs from now on: a conversation that accepts everything can
        have taken it while they looked at it, and what they chose with their yes still counts.

        Args:
            ref: The plugin, as ``marketplace/id``.
            version: The version they saw (:attr:`Waiting.version`).
            keep_applying: Later changes to its code and text apply without a question.
            seen: They saw its card. In a conversation that accepts everything nobody did.
            applies_to: Where it is to apply. Its file is moved when that is another place, and
                the record returned is of that. Without it, :attr:`Waiting.applies_to`.

        Raises:
            StoreError: ``plugin_not_installed``; ``trust_content_changed``: another version
                waits by now; ``plugin_id_taken``; ``keep_applying_not_offered``;
                ``requirements_failed``: the packages it needs cannot be had; as
                :meth:`set_applies_to`.
        """

        from clio_agent.plugins import own_access, shared_sign_ins  # noqa: PLC0415 - heavy

        folder, plugin = self._folder(ref)
        if applies_to is not None and self._place_for(folder, applies_to) != folder:
            self._candidate(self.store.view(), folder, plugin, version, running=True)
            before = self._applies_to(folder, plugin)
            moved = self.set_applies_to(ref, applies_to)
            try:
                return self.accept(moved, version, keep_applying=keep_applying, seen=seen)
            except StoreError:
                back = self.set_applies_to(moved, places.applies_to(folder.place, False))
                self.set_applies_to(back, before)
                raise
        taken = _elsewhere(self._ids(), folder, plugin)
        for other, _entry, name, row in self._files():
            if other == folder and row["plugin"] == plugin and row["others"]:
                taken.append(str(folder.path / name))
        if taken:
            raise StoreError(FindingCode.plugin_id_taken.value, str(_taken("", plugin, taken)))
        entry, shown = self._candidate(self.store.view(), folder, plugin, version, running=True)
        if keep_applying and not self._can_keep(folder, shown):
            raise _no_keeping(ref)
        self._find_packages(folder, plugin)
        confined = can_confine(folder.market)  # it may start a process: not under the lock
        with self._changing() as state:
            entry, record = self._candidate(state, folder, plugin, running=True)
            if _files(record) != _files(shown):  # its packages may be there now, and no more
                raise _changed(plugin)
            if not seen:
                if personal_state.candidate(state, entry, plugin) is None:
                    return record  # the person was first, and saw its card
                if personal_state.is_aside(entry, plugin, record.root):
                    raise _none_waits(plugin)  # the person was first, and said no
            if keep_applying and not self._can_keep(folder, record):
                raise _no_keeping(ref)
            first = not entry["accepted"].get(plugin)
            made = self._made_first(entry, folder, record)
            accepted = personal_state.accept(state, entry, record)
            personal_state.end_run_hold(state, folder.market, plugin)
            entry["trust_reason"], entry["trusted_at"] = "accepted", personal_state.now()
            if applies_to is not None:
                self._set_picked(entry, plugin, applies_to is AppliesTo.here)
            elif first:
                self._set_picked(entry, plugin, made)
            if keep_applying:
                entry.setdefault("keep_applying", {})[plugin] = True
            seen_cards.note(entry, [plugin], seen=seen)
            if seen and not confined:  # the card said so
                own_access.cover(entry, [plugin])
            if seen:
                shared_sign_ins.cover(entry, [accepted])
            self._keep(folder, accepted)
            personal_state.close(state, self.store.root, folder.market)
        personal_packages.install(accepted)
        authored.forget_before(self.store.root, authored.record_name(folder.market, plugin))
        return accepted

    def update_packages(self, ref: str) -> bool:
        """Look for newer versions of the Python packages of a plugin that runs.

        They wait for the person like any change. ``False``: it has the newest.

        Raises:
            StoreError: ``plugin_not_installed``; ``requirements_failed``.
        """

        folder, plugin = self._folder(ref)
        if ref not in {row.ref for row in self.listed() if row.running}:
            raise _not_there(ref)
        try:
            return personal_packages.renew(self.store, folder.market, plugin)
        except PluginPackagesError as exc:
            raise _no_packages(exc) from exc

    def _find_packages(self, folder: _Folder, plugin: str) -> None:
        try:
            personal_packages.find_packages(self.store, folder.market, {plugin})
        except PluginPackagesError as exc:
            raise _no_packages(exc) from exc

    def asked_about(self, ref: str) -> tuple[PluginRecord | None, PluginRecord | None]:
        """The version of a plugin the person is asked about, and the one that ran before it.

        It is the one that waits. When none does, it is the one that runs: its card may still be
        before the person when a conversation that accepts everything takes it, and their answer
        says what they chose on that card.

        Raises:
            StoreError: ``snapshot_missing``: the version from before is not on disk any more.
        """

        folder, plugin = self._folder(ref)
        state = self.store.view()
        entry = state["marketplaces"].get(folder.market)
        if entry is None:
            return None, None
        runs = personal_state.running(state, entry, plugin)
        if (waits := personal_state.candidate(state, entry, plugin)) is not None or runs is None:
            return waits, runs
        roots = [row["root"] for row in personal_state.versions(entry, plugin)]
        before = [root for root in roots if root != runs.root]
        if not before:
            return runs, None
        try:
            earlier = load_version(Path(before[-1]), folder.market, plugin, trusted=False)
        except (PluginLoadError, OSError) as exc:
            raise StoreError("snapshot_missing", f"a kept version cannot be read: {exc}") from exc
        return runs, earlier

    def decline(self, ref: str, version: str) -> None:
        """The person says no to a version: they are not asked about it again. Where CLIO had
        rewritten a file of theirs, the file is put back.

        A version that runs already because a conversation accepts everything, and whose card
        nobody had seen, does not go on: the one accepted before it runs again, or none.

        Raises:
            StoreError: As for :meth:`accept`. A version somebody accepted on its card is not
                declined any more: :meth:`undo` takes it back.
        """

        folder, plugin = self._folder(ref)
        earlier: PluginRecord | None = None
        with self._changing() as state:
            unseen = not seen_cards.was_seen(state, folder.market, plugin)
            entry, record = self._candidate(state, folder, plugin, version, running=unseen)
            if personal_state.candidate(state, entry, plugin) is None:
                earlier = personal_state.withdraw(state, entry, plugin)
                seen_cards.note(entry, [plugin], seen=True)
                personal_state.end_run_hold(state, folder.market, plugin)
                personal_state.close(state, self.store.root, folder.market)
            else:
                personal_state.set_aside(entry, plugin, record.root)
        if earlier is not None:
            personal_packages.install(earlier)
        if authored.put_back(self.store.root, plugin, folder.market, folder.path):
            self.refresh()  # the person's file is as it was before CLIO rewrote it

    def undo(self, ref: str) -> PluginRecord:
        """Have the version accepted before run again, from the next message.

        It puts back what runs. The person's file is not changed: the version in it waits, set
        aside, and the next change to the file is asked about against what runs then.

        Raises:
            StoreError: ``plugin_not_installed``; ``nothing_to_undo``: there is no earlier
                version.
        """

        folder, plugin = self._folder(ref)
        with self._changing() as state:
            entry = state["marketplaces"].get(folder.market)
            if entry is None:
                raise _not_there(ref)
            try:
                earlier = personal_state.go_back(state, entry, plugin)
            except LookupError:
                raise StoreError(
                    "nothing_to_undo",
                    f"{plugin} has no version accepted earlier. Remove its file to take it out",
                ) from None
            personal_state.end_run_hold(state, folder.market, plugin)
            personal_state.close(state, self.store.root, folder.market)
        personal_packages.install(earlier)
        return earlier

    def keep_applying(self, ref: str, on: bool) -> None:
        """Set "Accept future edits too" of a plugin.

        Raises:
            StoreError: ``plugin_not_installed``; ``keep_applying_not_offered``: its code would
                not be confined, so every change to it is asked about.
        """

        folder, plugin = self._folder(ref)
        with self._changing() as state:
            entry = state["marketplaces"].get(folder.market)
            record = entry and personal_state.running(state, entry, plugin)
            if entry is None or not record:
                raise _not_there(ref)
            if on and not self._can_keep(folder, record):
                raise _no_keeping(ref)
            if on:
                entry.setdefault("keep_applying", {})[plugin] = True
            else:
                (entry.get("keep_applying") or {}).pop(plugin, None)

    def _candidate(
        self,
        state: dict[str, Any],
        folder: _Folder,
        plugin: str,
        version: str = "",
        *,
        running: bool = False,
    ) -> tuple[dict[str, Any], PluginRecord]:
        """The version that waits, which is ``version`` when that is given. With ``running``, the
        one that runs when none waits."""

        entry = state["marketplaces"].get(folder.market)
        if entry is None or all(row["plugin"] != plugin for row in entry["files"].values()):
            raise _not_there(f"{folder.market}/{plugin}")
        record = personal_state.candidate(state, entry, plugin)
        if record is None:
            runs = personal_state.running(state, entry, plugin) if running else None
            if runs is None or (version and not is_version(runs.root, version)):
                raise _none_waits(plugin)
            return entry, runs
        if version and version_id(record.root) != version:
            raise _changed(plugin)
        return entry, record

    # ----------------------------------------------------------------------- cards

    def _card(self, folder: _Folder, record: PluginRecord) -> Card | None:
        stated = declaration_of(record)
        return None if stated is None else card(stated, _setting(folder))

    def _difference(
        self, folder: _Folder, old: PluginRecord, new: PluginRecord
    ) -> CardDifference | None:
        before, after = declaration_of(old), declaration_of(new)
        if before is None or after is None:
            return None
        return difference(before, after, _setting(folder))

    def _keep(self, folder: _Folder, record: PluginRecord) -> None:
        keep_card(record.root, self._card(folder, record))

    def _can_keep(self, folder: _Folder, record: PluginRecord) -> bool:
        """Whether changes may apply without a question: the code is confined, all of it, and
        the fence can keep an agent's commands from writing the file."""

        from clio_agent.runtime import sandbox  # noqa: PLC0415 - heavy

        stated: PluginDeclaration | None = declaration_of(record)
        if stated is None or stated.in_server or not can_confine(folder.market):
            return False
        fence = sandbox.current_state()
        landlock = fence is not None and fence.mechanism == sandbox.MECHANISM_LANDLOCK
        return not (folder.place is Place.project and landlock)


def _note(files: dict[str, dict[str, Any]], folder: _Folder, look: _Look) -> dict[str, FileReading]:
    """Write what a look found into the rows of a place's files.

    Returns:
        The readings of the files that say something else than before.
    """

    for name in set(files) - set(look.stamps):
        if not (folder.path / name).exists():  # else it was being replaced as we looked
            del files[name]
    news: dict[str, FileReading] = {}
    for name, reading in look.readings.items():
        row = files.get(name) or {}
        same = row.get("source") == reading.source and row.get("stamp") == reading.stamp
        if same and not row["others"]:
            continue  # another process took it in meanwhile
        if reading.record is None and not reading.diagnostics and row:
            row["stamp"] = reading.stamp  # only touched
            continue
        news[name] = reading
        files[name] = {
            "stamp": reading.stamp,
            "source": reading.source,
            # A file with a mistake is still the plugin it was.
            "plugin": reading.plugin or row.get("plugin", ""),
            "root": reading.record.root if reading.record else "",
            "diagnostics": [diagnostic.to_dict() for diagnostic in reading.diagnostics],
            "left_out": left_out_rows(reading.left_out),
        }
    for name, row in files.items():
        row["others"] = sorted(
            other
            for other, its in files.items()
            if other != name and row["plugin"] and its["plugin"] == row["plugin"]
        )
    return news


def _setting(folder: _Folder) -> CardSetting:
    """What the card of a plugin file depends on beside the file."""

    from clio_agent.plugins.own_access import outside_containers  # noqa: PLC0415 - heavy

    confined = can_confine(folder.market)
    sizes = {RuntimeId(name.value): size for name, size in download_bytes().items()}
    return CardSetting(
        can_confine=confined,
        outside_containers=outside_containers,
        project=folder.place is Place.project,
        download_bytes=sizes,
    )


def _elsewhere(ids: Mapping[str, set[str]], folder: _Folder, plugin: str) -> list[str]:
    """Where else an installed plugin has this id: a marketplace, or the other place."""

    names = {BUILTIN_MARKETPLACE: "CLIO itself", MY_PLUGINS: "My plugins"}
    others = sorted((ids.get(plugin) or set()) - {folder.market})
    return [names.get(market, f"the marketplace {market}") for market in others]


def _known_stamp(known: Mapping[str, Any], name: str) -> str | None:
    row = known.get(name)
    return None if row is None else f"{row['stamp']}|{','.join(row['others'])}"


def _with_others(look: _Look, known: Mapping[str, Any], name: str) -> str:
    """The stamp of a file with those that share its id, so that it is read again when one of
    them is gone."""

    others = (known.get(name) or {}).get("others") or []
    return f"{look.stamps[name]}|{','.join(other for other in others if other in look.stamps)}"


def _same(one: PluginRecord, other: PluginRecord) -> bool:
    return one.root == other.root or (one.executable_digest, one.text_digest) == (
        other.executable_digest,
        other.text_digest,
    )


def _taken(name: str, plugin: str, by: list[str]) -> Diagnostic:
    return Finding(
        code=FindingCode.plugin_id_taken,
        message=f"Another plugin is called {plugin} too: {', '.join(by)}.",
        file=name,
        fix="Give this one another id, or remove the other.",
    ).diagnostic(plugin)


def _not_allowed(name: str, plugin: str) -> Diagnostic:
    message = f"The policy of this computer does not allow the plugin {plugin}."
    fix = "Ask who manages this computer to add it to plugins.allowed_files."
    return Diagnostic("error", "plugin_not_allowed", message, plugin, name, 0, fix)


def _files(record: PluginRecord) -> tuple[str, str]:
    return record.executable_digest, record.text_digest


def _packages(record: PluginRecord) -> tuple[tuple[str, str], ...]:
    """The packages a version installs on this computer, by name and version."""

    lock = lock_of(Path(record.root))
    if lock is None or not lock.requirements:
        return ()
    try:
        return tuple((package.name, package.version) for package in lock.packages())
    except PluginPackagesError:
        return ()  # the lock is of another kind of computer; installing it says so


def _changed(plugin: str) -> StoreError:
    return StoreError(
        "trust_content_changed", f"{plugin} changed after it was reviewed; review it again"
    )


def _none_waits(plugin: str) -> StoreError:
    return StoreError(
        "trust_content_changed",
        f"no version of {plugin} waits for an answer any more: it was accepted, or its file "
        "changed. My plugins shows what runs now",
    )


def _no_packages(exc: PluginPackagesError) -> StoreError:
    found = exc.finding
    details = {"reason": exc.reason.value, "fix": found.fix}
    return StoreError(found.code.value, f"{found.message} {found.fix}".strip(), details=details)


def _not_there(ref: str) -> StoreError:
    return StoreError("plugin_not_installed", f"{ref!r} is no plugin file here")


def _no_keeping(ref: str) -> StoreError:
    return StoreError(
        "keep_applying_not_offered",
        f"the changes of {ref} are asked about one by one, because its code would not be "
        "confined on this computer",
    )


def _code_changed(old: PluginRecord, new: PluginRecord) -> bool:
    """Whether a version runs other code than another.

    The digest of the code also has what a manifest says the code reaches. That is no code, and
    the card shows it, so a change of the manifest and of text alone is none here.
    """

    if old.executable_digest == new.executable_digest:
        return False
    return bool(authored.changes(Path(old.root), Path(new.root))["executable_changed"])


__all__ = [
    "ChangeKind",
    "PersonalPlugins",
    "Place",
    "PluginChange",
    "PluginFileRow",
    "Waiting",
    "can_confine",
]
