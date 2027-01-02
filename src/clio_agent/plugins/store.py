"""Installed marketplaces, plugin records, frozen agent specs and user agents.

Stage 1 of resolution happens here: installing a marketplace snapshots its
files, loads every plugin into a record, imports each agent class once and
stores its frozen spec with the checksum. Sessions never read marketplace
sources directly; they read this store.

Trust (``docs/design/sdk/plugins-and-composition.md``, "External plugins and trust"):

* plugins that ship inside an installed Python package (``core``,
  ``orchestration``) and the shipped default marketplace are trusted;
* any other git repository or external marketplace needs the explicit trust
  step before its executable parts load or run;
* an update that changes executable parts (server commands, Python tools,
  hooks, flows) is held as pending until the trust step runs again, while an
  update that changes only text (skills, fragments) applies to the next session.

Layout under ``<config>/plugins/`` (on Windows a deep ``<config>`` moves a new store to
a short root on the config drive, see :func:`clio_agent.paths.plugin_store_dir`)::

    state.json                     marketplaces, active and pending records, specs, trust
    snapshots/<market>/<digest>/   immutable copies the records point into
    sources/                       git fetch cache keyed by (url, commit)
    my-plugins/                    the person's plugin files, for a store that is not theirs
    snapshots/<place>/<digest>/    one version of a plugin file (plugins/personal_versions.py)
    user-agents/<id>.json          parent plus delta, saved from the + menu
    resolved/<digest>.json         pinned session resolutions
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import logging
import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from filelock import FileLock

from clio.agent import AgentSpec
from clio.versions import PluginRef, valid_plugin_id
from clio_agent.platform_paths import (
    _replace_with_backoff,
    remove_tree,
)
from clio_agent.plugins import (
    marketplace_updates,
    not_read,
    own_reading,
    peer_names,
    personal_state,
    run_holds,
)
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE, builtin_records
from clio_agent.plugins.claude_code import import_claude_plugin
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.findings import ManifestError
from clio_agent.plugins.loader import (
    PluginLoadError,
    carry_digests,
    hashing_once,
    load_plugin,
    loading_once,
    tree_digests,
)
from clio_agent.plugins.manifest import within
from clio_agent.plugins.marketplace import (
    GitPin,
    MarketplaceContents,
    load_agent_specs,
    probe_marketplace,
    read_marketplace,
)
from clio_agent.plugins.package_files import outside_link, source_stamp
from clio_agent.plugins.personal_versions import write_version
from clio_agent.plugins.plugin_secrets import forget_plugin_secrets
from clio_agent.plugins.records import (
    DEFAULT_MARKETPLACE,
    NEEDS_NEWER_CLIO,
    SCRIPT_MARKETPLACE,
    Diagnostic,
    PluginRecord,
)
from clio_agent.plugins.source import PluginSource, SourceProblem
from clio_agent.plugins.sources import (
    FetchedSource,
    SourceError,
    detach_cached,
    fetch,
    fetch_cache_names,
)
from clio_agent.plugins.store_relocation import relocate_plugin_store
from clio_agent.plugins.user_agent import UserAgent

logger = logging.getLogger(__name__)
USER_MARKETPLACE = "user"
PRIVATE_LOCAL_MARKETPLACE = personal_state.MY_PLUGINS
#: ``trusted_digests`` key for a marketplace's ``agents/`` folder (not a valid plugin id).
AGENTS_DIGEST = "@agents"
STATE_VERSION = 1
#: The reader's version. Bump it when reading an installed snapshot gives a different
#: record than before (a hook event the importer maps, ``follows`` (3) now read): installed
#: marketplaces are then re-read from their own snapshots, without fetching.
READER_VERSION = 4


class Approved(StrEnum):
    """What a person approves for a plugin beyond its card, and the key it is kept under."""

    #: A host, as ``network`` has it.
    host = "approved_hosts"
    #: A method at a host for code that only reads, as ``POST api.example.org``.
    method = "approved_methods"
    #: A sign-in at an endpoint they did not connect, as ``ndp ndp.example.org``.
    sign_in = "approved_sign_ins"
    #: A capability for its pages that its class does not list, as ``microphone``.
    capability = "approved_capabilities"


class StoreError(RuntimeError):
    """An install, trust, update or user-agent operation was refused."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details) if details else {}


def _now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat()


from .snapshot import _copy_tree, _Prefetch  # noqa: E402, F401 - re-exported for callers/tests


def _runs_from_another_copy(row: dict[str, Any] | None, copies: list[Path]) -> bool:
    """Whether the stored plugin ``row`` is usable, and is in none of ``copies``."""

    if row is None or not PluginRecord.from_dict(row).valid:
        return False
    return not any(Path(row["root"]).is_relative_to(copy) for copy in copies)


@dataclass
class _StateView:
    """One parsed ``state.json`` revision and what readers derived from it (read-only)."""

    revision: tuple[int, int, int, int]
    state: dict[str, Any]
    installed: tuple[PluginRecord, ...] | None = None
    specs: dict[str, AgentSpec] | None = None


#: The latest :class:`_StateView` per ``state.json`` path, shared by every store on it.
_STATE_VIEWS: dict[str, _StateView] = {}


class PluginStore:
    """The persistent install state for one CLIO configuration directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = root / "state.json"
        self.lock = FileLock(str(root / "state.lock"))
        relocate_plugin_store(root, self.lock)  # a moved store: its recorded paths point here
        self._remove_look_alike()
        self._move_my_plugins()

    @property
    def my_plugins(self) -> Path:
        """The folder of the person's own plugin files (:mod:`clio_agent.plugins.personal`)."""

        return personal_state.my_plugins_folder(self.root)

    def _remove_look_alike(self) -> None:
        """Take out a marketplace somebody else named as CLIO's own.

        A CLIO before this one installed it under that name while its own was not there. What it
        brought ran as CLIO's, so its files go as well: a conversation pinned to it stops.
        """

        entry = self.view()["marketplaces"].get(DEFAULT_MARKETPLACE)
        if entry is None or entry.get("default"):
            return
        logger.warning(
            "marketplace removed reason=marketplace_name_reserved name=%s url=%s: only CLIO's own "
            "marketplace has this name; install it again under another",
            *(DEFAULT_MARKETPLACE, entry.get("url")),
        )
        try:
            self.uninstall(DEFAULT_MARKETPLACE)
            copies = self.root / "snapshots" / DEFAULT_MARKETPLACE
            if copies.is_dir():
                remove_tree(copies)
        except (OSError, StoreError) as exc:
            logger.error("marketplace files left reason=look_alike_files_left: %r", exc)

    def _move_my_plugins(self) -> None:
        from clio_agent.plugins import personal_move  # noqa: PLC0415 - it uses this

        try:
            personal_move.move(self)
        except (OSError, StoreError) as exc:
            # They stay where they are, and the next start goes on.
            logger.error(
                "plugin files not moved reason=my_plugins_move_failed to=%s: %r",
                *(self.my_plugins, exc),
            )

    # ------------------------------------------------------------------ state
    @contextmanager
    def changing(self) -> Iterator[dict[str, Any]]:
        """The stored state to change in place, under the store's lock.

        It is written when the block ends, if it says something else than before. An
        exception leaves the stored state as it was.
        """

        with self.lock:
            state = self.read_state()
            before = json.dumps(state, sort_keys=True)
            yield state
            if json.dumps(state, sort_keys=True) != before:
                self._write_state(state)

    def _empty(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "marketplaces": {},
            "plugins": {},
            "pending": {},
            "agents": {},
        }

    def read_state(self) -> dict[str, Any]:
        # Under the lock: on Windows a read that opens state.json while _write_state
        # replaces it fails with EACCES, and its open handle blocks that replace.
        with self.lock:
            if not self.state_path.is_file():
                return self._empty()
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise StoreError("plugin_state_unreadable", f"{self.state_path}: {exc}") from exc
        if data.get("version") != STATE_VERSION:
            raise StoreError(
                "plugin_state_version",
                f"{self.state_path} is in format {data.get('version')}, and CLIO "
                f"{marketplace_updates.current_clio_version()} reads format {STATE_VERSION}. A newer "
                "CLIO wrote it: update CLIO. Nothing of it was changed.",
            )
        return data

    def _write_state(self, state: dict[str, Any]) -> None:
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        _replace_with_backoff(temporary, self.state_path)

    def revision(self) -> tuple[int, int, int, int]:
        """An identity of the stored state that changes on every write.

        Every write replaces ``state.json`` (``_write_state``), so its inode, size
        and modification time change with it, whichever process wrote it. Readers
        that cache what they derived from the store (A2UI catalogs) compare this
        instead of relying on the writer to tell them. The last number moves when this CLIO
        has read for itself what a newer one stored (:mod:`.own_reading`).
        """

        try:
            stat = self.state_path.stat()
        except FileNotFoundError:
            return (0, 0, 0, 0)
        times = own_reading.times(str(self.state_path))
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns, times)

    def _view(self) -> _StateView:
        """The parsed state for readers, parsed again only when :meth:`revision` moves.

        Shared and read-only: writers start from :meth:`read_state`, a private copy.
        """

        revision = self.revision()
        key = str(self.state_path)
        view = _STATE_VIEWS.get(key)
        if view is not None and view.revision == revision and revision[:3] != (0, 0, 0):
            return view
        # A write between the stat and the read stores newer content under the older
        # revision; the next read sees the newer revision and parses again.
        state = own_reading.over(key, self.read_state(), self._read_soon)
        view = _StateView(revision, state)
        _STATE_VIEWS[key] = view
        return view

    def _read_soon(self, market: str) -> None:
        """Read a marketplace a newer CLIO read, on a thread: no reader of the store waits."""

        threading.Thread(
            target=self._read_for_itself, args=(market,), name="clio-own-reading", daemon=True
        ).start()

    def _read_for_itself(self, market: str) -> None:
        key = str(self.state_path)
        try:
            state = self.read_state()
            if market in state["marketplaces"]:
                own_reading.keep(key, state, market, self._read_again)
        except (StoreError, OSError, ValueError) as exc:
            logger.error(
                "marketplace not read reason=own_reading_failed marketplace=%s: %r", market, exc
            )
        finally:
            own_reading.done(key, market)

    def _read_again(self, state: dict[str, Any], market: str) -> dict[str, Any]:
        return self._reapply(state, market, state["marketplaces"][market])

    def view(self) -> dict[str, Any]:
        """The stored state for readers: shared, so never to be changed (:meth:`changing`)."""

        return self._view().state

    # ---------------------------------------------------------------- reading
    def marketplaces(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._view().state["marketplaces"])

    def records(self, project: str | Path | None = None) -> list[PluginRecord]:
        """Every usable plugin record: built-ins first, then installed ones.

        A project's plugins exist only in its workspace, so they are among them only for the
        ``project`` (its folder) whose they are.
        """

        return [*builtin_records(), *self.installed_records(project)]

    def installed_records(self, project: str | Path | None = None) -> list[PluginRecord]:
        """The installed plugin records, without the built-ins; ``project`` as in :meth:`records`.

        Reading them never loads the built-ins, whose Python parts import the agent
        engine: the first :meth:`records` in a process pays for that import.
        """

        return self._there(self.every_installed_record(), project)

    def every_installed_record(self) -> list[PluginRecord]:
        """:meth:`installed_records` with the plugins of every project: for what follows a
        conversation's own plugins by marketplace and id, never for what offers or picks one."""

        view = self._view()
        installed = view.installed
        if installed is None:
            installed = view.installed = tuple(
                PluginRecord.from_dict(row) for row in view.state["plugins"].values()
            )
        return list(installed)

    def project_records(self) -> list[PluginRecord]:
        """The plugins of every project, each as its own project has it."""

        return [
            record
            for name, entry in self._view().state["marketplaces"].items()
            if entry.get("project")
            for record in self.installed_records(entry["project"])
            if record.marketplace == name
        ]

    def peers_by_id(self, record: PluginRecord) -> frozenset[str]:
        """The peers of ``record`` that a setting with their id alone is about
        (:func:`.peer_names.by_id`)."""

        return peer_names.by_id(self._view().state, record)

    def pending(self, project: str | Path | None = None) -> list[PluginRecord]:
        """The versions that wait for trust; ``project`` as in :meth:`records`."""

        return self._there(self._every_pending_record(), project)

    def _every_pending_record(self) -> list[PluginRecord]:
        return [PluginRecord.from_dict(row) for row in self._view().state["pending"].values()]

    def _there(self, records: list[PluginRecord], project: str | Path | None) -> list[PluginRecord]:
        entries = self._view().state["marketplaces"]
        return [
            record
            for record in records
            if personal_state.is_there(entries.get(record.marketplace), record.id, project)
        ]

    def holds_run_trust(self) -> bool:
        """Whether an unattended run holds trust here (:mod:`clio_agent.plugins.run_holds`)."""

        return bool(self._view().state.get("run_trust"))

    def trusted(self, record: PluginRecord) -> bool:
        if record.marketplace == BUILTIN_MARKETPLACE:
            return True
        if record.marketplace == SCRIPT_MARKETPLACE:
            from clio_agent.plugins import script_content  # noqa: PLC0415 - import cycle

            return script_content.trusted(self.root, record)
        state = self._view().state
        market = state["marketplaces"].get(record.marketplace) or {}
        if not market.get("trusted"):
            return False
        if market.get("place"):
            waiting = state["pending"].get(f"{record.marketplace}/{record.id}")
            if waiting is not None and waiting["root"] == record.root:
                return False  # its code is the trusted one, and its card is not
        return (market.get("trusted_digests") or {}).get(record.id) == record.executable_digest

    # ----------------------------------------------------- what the person set
    def approved(self, market: str, plugin: str, kind: Approved) -> tuple[str, ...]:
        """What of one kind the person approved for a plugin, apart from what it declares."""

        return tuple(personal_state.settings_of(self._view().state, market, kind.value, plugin))

    def approve(self, market: str, plugin: str, kind: Approved, entry: str) -> None:
        """Keep the person's approval of ``entry`` for a plugin, until it is removed.

        Raises:
            StoreError: ``plugin_not_installed``.
        """

        with self.changing() as state:
            entries = self._settings(state, market, kind.value).setdefault(plugin, [])
            if entry not in entries:
                entries.append(entry)

    def withdraw(self, market: str, plugin: str, kind: Approved, entry: str) -> bool:
        """Take the approval of ``entry`` back. ``False``: it was not approved."""

        with self.changing() as state:
            kept = self._settings(state, market, kind.value)
            entries = kept.get(plugin) or []
            if entry not in entries:
                return False
            entries.remove(entry)
            if not entries:
                del kept[plugin]
            return True

    def approved_hosts(self, market: str, plugin: str) -> tuple[str, ...]:
        """The hosts the person approved for a plugin, apart from those it declares."""

        return self.approved(market, plugin, Approved.host)

    def approve_host(self, market: str, plugin: str, host: str) -> None:
        """:meth:`approve` for a host."""

        self.approve(market, plugin, Approved.host, host)

    def withdraw_host(self, market: str, plugin: str, host: str) -> bool:
        """:meth:`withdraw` for a host."""

        return self.withdraw(market, plugin, Approved.host, host)

    def only_when_picked(self, market: str, plugin: str) -> bool:
        """Whether the person set a plugin to "Only when I pick it"."""

        return bool(
            personal_state.settings_of(self._view().state, market, "only_when_picked", plugin)
        )

    def set_only_when_picked(self, market: str, plugin: str, on: bool) -> None:
        """Have a plugin apply, and its viewers open files, only where the person picks it.

        Raises:
            StoreError: ``plugin_not_installed``.
        """

        with self.changing() as state:
            kept = self._settings(state, market, "only_when_picked")
            if on:
                kept[plugin] = True
            else:
                kept.pop(plugin, None)

    @staticmethod
    def _settings(state: dict[str, Any], market: str, name: str) -> dict[str, Any]:
        """The table to change."""

        holder = personal_state.holder_of(state, market)
        if holder is None:
            raise StoreError("plugin_not_installed", f"marketplace {market!r} is not installed")
        return holder.setdefault(name, {})

    def project_of(self, market: str) -> str:
        """The folder of the project whose plugins ``market`` holds, or empty."""

        entry = self._view().state["marketplaces"].get(market) or {}
        return str(entry.get("project") or "")

    def agent_specs(self) -> dict[str, AgentSpec]:
        view = self._view()
        specs = view.specs
        if specs is None:
            specs = view.specs = not_read.readable_specs(view.state["agents"])
        return dict(specs)

    def not_read(self) -> dict[tuple[str, str], Diagnostic]:
        """Why each installed plugin this CLIO cannot use is set aside, by marketplace and id
        (:mod:`clio_agent.plugins.not_read`)."""

        return not_read.not_read(self._view().state, self.every_installed_record())

    def user_agents(self) -> dict[str, UserAgent]:
        base = self.root / "user-agents"
        out: dict[str, UserAgent] = {}
        for path in sorted(base.glob("*.json")) if base.is_dir() else []:
            try:
                agent = UserAgent.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, KeyError):
                continue
            out[f"{USER_MARKETPLACE}/{agent.id}"] = agent
        return out

    # ---------------------------------------------------------------- install
    def _snapshot(self, market: str, source: Path) -> Path:
        if source.is_file():
            try:
                return write_version(self.root, market, PluginSource.at(source))
            except (SourceProblem, ManifestError) as exc:
                raise StoreError("marketplace_invalid", str(exc)) from exc
        link = outside_link(source)
        if link is not None:
            raise StoreError(
                "marketplace_invalid",
                f"{link.relative_to(source).as_posix()} is a link to a folder or to a file "
                "outside the marketplace",
            )
        exec_digest, text_digest = tree_digests(source)
        digest = hashlib.sha256(f"{exec_digest}{text_digest}".encode()).hexdigest()[:16]
        target = self.root / "snapshots" / market / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_tree(source, target, link_immutable=within(self.root / "sources", source))
        carry_digests(source, target)
        return target

    def _read(self, path: Path, *, trusted: bool, name: str = "") -> MarketplaceContents:
        try:
            return read_marketplace(path, trusted=trusted, name_hint=name)
        except (PluginLoadError, OSError, json.JSONDecodeError) as exc:
            raise StoreError("marketplace_invalid", str(exc)) from exc

    def install(
        self,
        source: str,
        *,
        ref: str = "",
        commit: str = "",
        name: str = "",
        default: bool = False,
        parent: str = "",
        pinned: bool | None = None,
        floor_commit: str = "",
    ) -> dict[str, Any]:
        """Install a marketplace (or a single plugin). Returns a summary.

        Only the shipped default marketplace is trusted at install; every other
        source waits for :meth:`trust`. The folder of the person's own plugins is read where
        it is, not installed (:meth:`~clio_agent.plugins.personal.PersonalPlugins.refresh`).
        """

        if name == PRIVATE_LOCAL_MARKETPLACE or source == str(self.my_plugins):
            return self._read_my_plugins(source)
        with hashing_once(), loading_once(self.root / "snapshots"):
            return self._install(
                source,
                ref=ref,
                commit=commit,
                name=name,
                default=default,
                parent=parent,
                tracking=(pinned, floor_commit),
            )

    def _read_my_plugins(self, source: str) -> dict[str, Any]:
        from clio_agent.plugins.personal import PersonalPlugins  # noqa: PLC0415 - it uses this

        if Path(source) != self.my_plugins:
            raise StoreError(
                "marketplace_name_reserved",
                f"{PRIVATE_LOCAL_MARKETPLACE!r} is the name of the person's own plugins, which "
                f"are in {self.my_plugins}",
            )
        mine = PersonalPlugins(self)
        mine.refresh()
        return mine.summary()

    def _install(
        self,
        source: str,
        *,
        ref: str,
        commit: str,
        name: str,
        default: bool,
        parent: str,
        tracking: tuple[bool | None, str] = (None, ""),
    ) -> dict[str, Any]:
        try:
            # A federated child's source is named by its parent's marketplace file.
            fetched = fetch(
                source,
                cache=self.root / "sources",
                ref=ref,
                commit=commit,
                declared=bool(parent),
            )
        except SourceError as exc:
            raise StoreError("source_unavailable", str(exc)) from exc
        try:
            probe = probe_marketplace(fetched.path, name)
        except (PluginLoadError, OSError, json.JSONDecodeError) as exc:
            raise StoreError("marketplace_invalid", str(exc)) from exc
        market = name or probe.name
        if not valid_plugin_id(market):
            raise StoreError(
                "marketplace_name_invalid", f"marketplace name {market!r} is not a valid id"
            )
        reserved = (BUILTIN_MARKETPLACE, USER_MARKETPLACE, SCRIPT_MARKETPLACE)
        if market in (*reserved, PRIVATE_LOCAL_MARKETPLACE) or market.startswith(
            personal_state.PROJECT_PREFIX
        ):
            raise StoreError("marketplace_name_reserved", f"{market!r} is reserved")
        if not default:
            # Checked again under the lock; this only spares a refused install its fetches.
            self._check_name_free(self.read_state(), market, fetched.url, parent)
        if not default and not commit and probe.min_clio_version:
            running = marketplace_updates.current_clio_version()
            if not marketplace_updates.clio_version_compatible(probe.min_clio_version, running):
                raise StoreError(
                    "clio_version_too_old",
                    f"marketplace {market!r} requires CLIO {probe.min_clio_version} "
                    f"(running {running})",
                    details={
                        "marketplace": market,
                        "required_clio_version": probe.min_clio_version,
                        "clio_version": running,
                    },
                )
        prefetch = _Prefetch(probe.git_plugins, self.root / "sources")
        try:
            return self._install_snapshot(
                fetched,
                probe,
                prefetch,
                source=source,
                market=market,
                ref=ref,
                commit=commit,
                default=default,
                parent=parent,
                tracking=tracking,
            )
        finally:
            prefetch.close()

    @staticmethod
    def _check_name_free(state: dict[str, Any], market: str, url: str, parent: str) -> None:
        previous = state["marketplaces"].get(market) or {}
        if market == DEFAULT_MARKETPLACE and not previous.get("default"):
            # The name says that a plugin is CLIO's own and runs in the server.
            raise StoreError(
                "marketplace_name_reserved",
                f"{market!r} is the name of CLIO's own marketplace; {url} needs another",
            )
        if previous and (previous.get("url") != url or previous.get("parent", "") != parent):
            # A name is the marketplace's identity and carries its trust: another
            # source (or another federating parent) never takes it over.
            raise StoreError(
                "marketplace_name_taken",
                f"a marketplace named {market!r} is already installed from "
                f"{previous.get('url')}; remove it before installing {url}",
            )

    def _install_snapshot(
        self,
        fetched: FetchedSource,
        probe: MarketplaceContents,
        prefetch: _Prefetch,
        *,
        source: str,
        market: str,
        ref: str,
        commit: str,
        default: bool,
        parent: str,
        tracking: tuple[bool | None, str] = (None, ""),
    ) -> dict[str, Any]:
        stamp = source_stamp(fetched.path) if fetched.local else ""
        snapshot = self._snapshot(market, fetched.path)
        with self.lock:
            state = self.read_state()
            previous = state["marketplaces"].get(market) or {}
            if not default:
                self._check_name_free(state, market, fetched.url, parent)
        entry = marketplace_updates.build_marketplace_entry(
            fetched,
            probe,
            previous,
            market=market,
            source=source,
            ref=ref,
            commit=commit,
            tracking=tracking,
            snapshot=snapshot,
            source_stamp=stamp,
            default=default,
            parent=parent,
            cache_name=self._cache_name(fetched),
        )
        # Prepare (read, hash, snapshot git plugins, import trusted plugins/agents)
        # outside state.lock so foreground turns and /v1/health never stall on sync.
        prepared = self._prepare_apply(market, snapshot, entry, approve=default, prefetch=prefetch)
        with self.lock:
            state = self.read_state()
            if not default:
                self._check_name_free(state, market, fetched.url, parent)
            current_entry = state["marketplaces"].get(market)
            if current_entry:
                self._guard_reload_errors(state, market, prepared)
            state["marketplaces"][market] = entry
            summary = self._commit_apply(
                state, market, entry, prepared, preserve_failed=bool(current_entry)
            )
            self._write_state(state)
        for pin in summary.pop("federated_pins", []):
            try:
                federated = self.install(pin.url, commit=pin.commit, name=pin.name, parent=market)
            except StoreError as exc:
                # One unreachable or refused child never undoes its parent's install.
                summary["diagnostics"].append(
                    Diagnostic("error", f"federated_{exc.code}", str(exc), pin.name).to_dict()
                )
                continue
            summary.setdefault("federated", []).append(federated)
        return summary

    def _cache_name(self, fetched: FetchedSource) -> str:
        """The fetch cache folder holding ``fetched``, or "" when it is not in the cache."""
        cache = self.root / "sources"
        return "" if fetched.local or fetched.path.parent != cache else fetched.path.name

    def _git_plugins(
        self, pins: list[GitPin], market: str, prefetch: _Prefetch | None = None
    ) -> tuple[list[PluginRecord], list[Diagnostic], list[str], list[Path]]:
        """The plugins ``pins`` name, what is wrong with them, the fetched checkouts and the
        copies they were read from."""

        copies: list[Path] = []
        records: list[PluginRecord] = []
        diagnostics: list[Diagnostic] = []
        cached: list[str] = []
        prefetch = prefetch or _Prefetch([], self.root / "sources")
        for pin in pins:
            try:
                fetched = prefetch.get(pin)
            except SourceError as exc:
                diagnostics.append(
                    Diagnostic("error", "plugin_source_unavailable", str(exc), pin.name)
                )
                continue
            if name := self._cache_name(fetched):
                cached.append(name)
            path = (fetched.path / pin.path).resolve() if pin.path else fetched.path
            if not within(fetched.path, path) or not path.is_dir():
                diagnostics.append(
                    Diagnostic(
                        "error",
                        "plugin_source_missing",
                        f"{pin.url}@{pin.commit}: no folder {pin.path!r}",
                        pin.name,
                    )
                )
                continue
            snapshot = self._snapshot(market, path)
            copies.append(snapshot)
            if (snapshot / "plugin.json").is_file() or (snapshot / "plugin.py").is_file():
                try:
                    records.append(load_plugin(snapshot, marketplace=market, trusted=False))
                except PluginLoadError as exc:
                    diagnostics.append(exc.diagnostic(pin.name))
            else:
                records.append(import_claude_plugin(snapshot, entry=pin.entry, marketplace=market))
        return records, diagnostics, cached, copies

    def _prepare_apply(
        self,
        market: str,
        snapshot: Path,
        entry: dict[str, Any],
        *,
        approve: bool = False,
        prefetch: _Prefetch | None = None,
        only: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        """Read ``snapshot`` and load trusted content without holding ``self.lock``."""

        trusted = bool(entry["trusted"])
        approve = trusted and approve
        digests: dict[str, str] = dict(entry["trusted_digests"])
        before = dict(digests)
        if approve and not only:
            digests.clear()
        contents = self._read(snapshot, trusted=False, name=market)
        git_records, git_diags, git_cached, git_copies = self._git_plugins(
            contents.git_plugins, market, prefetch
        )
        diagnostics = [*contents.diagnostics, *git_diags]
        records: list[PluginRecord] = []
        held: list[str] = []
        pending_updates: dict[str, dict[str, Any]] = {}
        failed_record_ids: set[str] = set()
        record_error_diags: list[Diagnostic] = []
        for record in [*contents.plugins, *git_records]:
            prev_digest = digests.get(record.id)
            if approve and (not only or record.id in only):
                digests[record.id] = record.executable_digest
            known = digests.get(record.id)
            trusted_ok = True
            if trusted and known == record.executable_digest:
                record, trusted_ok = self._load_trusted(record, market, diagnostics)
            elif trusted and record.has_executable_parts:
                held.append(record.id)
                if known:
                    pending_updates[f"{market}/{record.id}"] = record.to_dict()
                    continue
            rec_errors = [d for d in record.diagnostics if d.severity == "error"]
            if not trusted_ok or rec_errors:
                failed_record_ids.add(record.id)
                record_error_diags.extend(rec_errors)
                if prev_digest is not None:
                    digests[record.id] = prev_digest
                else:
                    digests.pop(record.id, None)
            records.append(record)
        # Trust in some plugins of a marketplace is none in its agents' Python.
        agents = approve and (not only or AGENTS_DIGEST in only)
        agent_specs, failed_agents = self._prepare_agents(
            market, snapshot, entry, digests, agents, diagnostics
        )
        needs = str(entry.get("min_clio_version") or "")
        diagnostics = not_read.explained(diagnostics, needs)
        record_error_diags = not_read.explained(record_error_diags, needs)
        records = [not_read.explained_record(record, needs) for record in records]
        loaded_valid_ids = {r.id for r in records if r.id not in failed_record_ids}
        failed_plugins = (
            {d.plugin for d in diagnostics if d.severity == "error" and d.plugin} - loaded_valid_ids
        ) | failed_record_ids
        for plugin in failed_plugins & set(before):
            digests.setdefault(plugin, before[plugin])  # the version before is still trusted
        return {
            "trusted": trusted,
            "digests": digests,
            "git_cached": git_cached,
            "copies": [snapshot, *git_copies],
            "diagnostics": diagnostics,
            "record_error_diags": record_error_diags,
            "records": records,
            "held": held,
            "pending_updates": pending_updates,
            "agent_specs": agent_specs,
            "failed_plugins": failed_plugins,
            "failed_record_ids": failed_record_ids,
            "failed_agents": failed_agents,
            "federated": list(contents.federated),
        }

    @staticmethod
    def _reload_has_valid_progress(
        state: dict[str, Any], market: str, prepared: dict[str, Any]
    ) -> bool:
        """Whether reloading ``market`` advances at least one valid plugin or agent."""

        failed_plugins: set[str] = set(prepared.get("failed_plugins") or ())
        failed_record_ids: set[str] = set(prepared.get("failed_record_ids") or ())
        failed_agents = bool(prepared.get("failed_agents"))

        prev_plugins = {
            k.split("/", 1)[1]: v
            for k, v in state["plugins"].items()
            if k.split("/", 1)[0] == market
        }
        prev_pending = {
            k.split("/", 1)[1]: v
            for k, v in state["pending"].items()
            if k.split("/", 1)[0] == market
        }
        prev_agents = {
            k.split("/", 1)[1]: v
            for k, v in state["agents"].items()
            if k.split("/", 1)[0] == market
        }

        def _plugin_sig(row: dict[str, Any]) -> tuple[str, str, str]:
            return (
                str(row.get("version") or ""),
                str(row.get("executable_digest") or ""),
                str(row.get("text_digest") or ""),
            )

        records: list[PluginRecord] = prepared["records"]
        valid_records = [r for r in records if r.id not in failed_record_ids]
        for record in valid_records:
            prev = prev_plugins.get(record.id)
            if prev is None or _plugin_sig(prev) != (
                record.version,
                record.executable_digest,
                record.text_digest,
            ):
                return True

        held_set = set(prepared["held"])
        for key, row in prepared["pending_updates"].items():
            pid = key.split("/", 1)[1]
            if pid in failed_plugins:
                continue
            prev = prev_pending.get(pid)
            if prev is None or _plugin_sig(prev) != _plugin_sig(row):
                return True

        # Legitimate removal of a previously installed plugin that did not fail loading.
        present_or_failed = {r.id for r in records} | held_set | failed_plugins
        if any(pid not in present_or_failed for pid in prev_plugins):
            return True

        agent_specs = prepared["agent_specs"]
        if agent_specs is not None:
            for spec in agent_specs:
                prev = prev_agents.get(spec.id)
                if prev is None or str(prev.get("checksum") or "") != spec.checksum:
                    return True
            if not failed_agents:
                new_agent_ids = {spec.id for spec in agent_specs}
                if any(aid not in new_agent_ids for aid in prev_agents):
                    return True

        return False

    @classmethod
    def _guard_reload_errors(
        cls, state: dict[str, Any], market: str, prepared: dict[str, Any]
    ) -> None:
        """Abort an existing marketplace reload if it only produced errors and no valid progress."""

        # What needs a newer CLIO is set aside alone (:mod:`.not_read`): no mistake in the rest.
        error_diags = [
            d
            for d in (*prepared["diagnostics"], *(prepared.get("record_error_diags") or ()))
            if d.severity == "error" and d.code != NEEDS_NEWER_CLIO
        ]
        if not error_diags:
            return
        if cls._reload_has_valid_progress(state, market, prepared):
            return
        details = "; ".join(
            f"{d.plugin}: {d.message}" if d.plugin else d.message for d in error_diags[:3]
        )
        raise StoreError(
            "marketplace_invalid",
            f"reload of marketplace {market!r} failed validation; kept previous working "
            f"revision: {details}",
        )

    @staticmethod
    def _commit_apply(
        state: dict[str, Any],
        market: str,
        entry: dict[str, Any],
        prepared: dict[str, Any],
        *,
        preserve_failed: bool = False,
    ) -> dict[str, Any]:
        """Merge a prepared apply into ``state`` (fast, in-memory, under ``self.lock``).

        A plugin that could not be read keeps the version before with ``preserve_failed``;
        without, only when that is another copy than the one that was read now.
        """

        entry["trusted_digests"] = prepared["digests"]
        entry["fetch_cache"] = sorted({*(entry.get("fetch_cache") or []), *prepared["git_cached"]})
        records: list[PluginRecord] = prepared["records"]
        held: list[str] = prepared["held"]
        failed: set[str] = set(prepared["failed_plugins"])
        failed_plugins = {
            pid
            for pid in failed
            if preserve_failed
            or _runs_from_another_copy(state["plugins"].get(f"{market}/{pid}"), prepared["copies"])
        }
        failed_record_ids = failed_plugins & set(prepared["failed_record_ids"])
        agents_failed = bool(prepared["failed_agents"])
        for key, value in prepared["pending_updates"].items():
            state["pending"][key] = value
        for key in [k for k in state["plugins"] if k.split("/", 1)[0] == market]:
            pid = key.split("/", 1)[1]
            if pid not in {record.id for record in records} | set(held) | failed_plugins:
                del state["plugins"][key]
                # One that is set aside is still installed: what the person set for it stays.
                if pid not in failed:
                    personal_state.forget_settings(entry, pid)
        held_now = {f"{market}/{rid}" for rid in held}
        for key in [k for k in state["pending"] if k.split("/", 1)[0] == market]:
            if key not in held_now:
                del state["pending"][key]
        applied_ids: list[str] = []
        for record in records:
            key = f"{market}/{record.id}"
            if record.id in failed_record_ids and key in state["plugins"]:
                # Preserve the last working plugin record when its reload failed validation.
                continue
            state["plugins"][key] = record.to_dict()
            if record.id not in held:
                applied_ids.append(record.id)
        agent_specs = prepared["agent_specs"]
        agents: list[str] | None
        if agent_specs is None:
            agents = None
        else:
            loaded_agent_ids = {spec.id for spec in agent_specs}
            usable = not_read.readable_specs(state["agents"]) if agents_failed else {}
            for key in [k for k in state["agents"] if k.split("/", 1)[0] == market]:
                aid = key.split("/", 1)[1]
                if key in usable and aid not in loaded_agent_ids:
                    # Preserve previously working agents when agent import failed on reload.
                    continue
                del state["agents"][key]
            for spec in agent_specs:
                state["agents"][f"{market}/{spec.id}"] = spec.to_dict()
            agents = [spec.id for spec in agent_specs]
        seen_diags: set[tuple[str, str, str, str]] = set()
        diagnostics: list[Diagnostic] = []
        for diag in [*prepared["diagnostics"], *(prepared.get("record_error_diags") or ())]:
            sig = (diag.severity, diag.code, diag.message, diag.plugin)
            if sig not in seen_diags:
                seen_diags.add(sig)
                diagnostics.append(diag)
        federated = prepared["federated"]
        agents_pending = agents is None or agents_failed
        entry["diagnostics"] = [row.to_dict() for row in diagnostics]
        entry["agents_pending_trust"] = agents_pending
        # Read by this reader: the next start does not re-read it (B4, nothing rescanned).
        entry["reader"] = READER_VERSION
        entry["read_by"] = marketplace_updates.current_clio_version()
        entry["federated"] = [
            {"name": pin.name, "url": pin.url, "commit": pin.commit} for pin in federated
        ]
        return {
            "marketplace": market,
            "format": entry["format"],
            "trusted": prepared["trusted"],
            "commit": str(entry.get("commit") or ""),
            "plugins": applied_ids,
            "pending_trust": held + (["agents"] if agents_pending else []),
            "agents": agents or [],
            "diagnostics": [row.to_dict() for row in diagnostics],
            "federated_pins": list(federated),
        }

    def _apply(
        self,
        state: dict[str, Any],
        market: str,
        snapshot: Path,
        entry: dict[str, Any],
        *,
        approve: bool = False,
        prefetch: _Prefetch | None = None,
        only: frozenset[str] = frozenset(),
        preserve_failed: bool = False,
    ) -> dict[str, Any]:
        """Apply ``snapshot`` as ``market``'s content (``only``: approve just these plugins)."""

        prepared = self._prepare_apply(
            market, snapshot, entry, approve=approve, prefetch=prefetch, only=only
        )
        return self._commit_apply(state, market, entry, prepared, preserve_failed=preserve_failed)

    def reapply(
        self,
        state: dict[str, Any],
        market: str,
        entry: dict[str, Any],
        *,
        approve: bool = False,
        only: frozenset[str] = frozenset(),
        preserve_failed: bool = False,
        run: str = "",
    ) -> dict[str, Any]:
        """Read what is stored of ``market`` again, with its trust as ``entry`` has it now.

        ``approve``, ``only`` and ``run`` are as for :meth:`trust`. What a newer CLIO stored of
        it stays as that one has it (:mod:`.own_reading`).
        """

        if not own_reading.read_by_newer(entry):
            return self._reapply(
                state,
                market,
                entry,
                approve=approve,
                only=only,
                preserve_failed=preserve_failed,
                run=run,
            )
        mine = copy.deepcopy(state)
        summary = self._reapply(
            mine,
            market,
            mine["marketplaces"][market],
            approve=approve,
            only=only,
            preserve_failed=preserve_failed,
            run=run,
        )
        own_reading.merge(state, mine, market)
        return summary

    def _reapply(
        self,
        state: dict[str, Any],
        market: str,
        entry: dict[str, Any],
        *,
        approve: bool = False,
        only: frozenset[str] = frozenset(),
        preserve_failed: bool = False,
        run: str = "",
    ) -> dict[str, Any]:
        """:meth:`reapply` into ``state`` itself."""

        if entry.get("place"):
            return personal_state.reapply(
                state, market, entry, self.root, approve=approve, only=only, remember=not run
            )
        return self._apply(
            state,
            market,
            Path(str(entry["snapshot"])),
            entry,
            approve=approve,
            only=only,
            preserve_failed=preserve_failed,
        )

    @staticmethod
    def _load_trusted(
        record: PluginRecord, market: str, diagnostics: list[Diagnostic]
    ) -> tuple[PluginRecord, bool]:
        if record.format != "agent-plugins" or not record.python_pending:
            return record, True
        try:
            return load_plugin(Path(record.root), marketplace=market, trusted=True), True
        except PluginLoadError as exc:
            diagnostics.append(exc.diagnostic(record.id))
            return record, False

    @staticmethod
    def _prepare_agents(
        market: str,
        snapshot: Path,
        entry: dict[str, Any],
        digests: dict[str, str],
        approve: bool,
        diagnostics: list[Diagnostic],
    ) -> tuple[list[Any] | None, bool]:
        """Import the marketplace's ``agents/`` when trusted as it is. ``None`` = held."""

        folder = snapshot / "agents"
        digest = tree_digests(folder)[0] if folder.is_dir() else ""
        prev_digest = digests.get(AGENTS_DIGEST)
        if approve and digest:
            digests[AGENTS_DIGEST] = digest
        if digest and entry["trusted"] and digests.get(AGENTS_DIGEST) != digest:
            return None, False  # changed since trust: the trusted agents stay until the trust step
        if not digest or not entry["trusted"] or entry["format"] == "claude-code":
            return [], False
        diagnostics[:] = [d for d in diagnostics if d.code != "marketplace_untrusted"]
        specs, agent_diags = load_agent_specs(snapshot, market)
        diagnostics.extend(agent_diags)
        failed = any(d.severity == "error" for d in agent_diags)
        if failed:
            if prev_digest is not None:
                digests[AGENTS_DIGEST] = prev_digest
            else:
                digests.pop(AGENTS_DIGEST, None)
        return list(specs), failed

    def trust(
        self,
        market: str,
        *,
        reason: str = "explicit_trust_step",
        snapshot: str = "",
        plugins: frozenset[str] = frozenset(),
        run: str = "",
    ) -> dict[str, Any]:
        """The explicit trust step: trust the marketplace's current executable parts.

        ``reason`` records who trusted it: the person in Settings or the CLI
        (``explicit_trust_step``), or a plugin Clio wrote, approved in its
        conversation or under bypass (:mod:`clio_agent.plugins.authored`).
        ``snapshot``, when given, is the content that was reviewed: a marketplace
        whose installed content changed since is refused, never trusted unseen.
        ``plugins``, when given, trusts only those plugins of the marketplace (a plugin
        Clio wrote in the person's private marketplace); the others keep their state.
        ``run``, when given, is the unattended run that trusts them: it holds the trust
        until it ends (:mod:`clio_agent.plugins.run_holds`).
        """

        from clio_agent.plugins import (  # noqa: PLC0415 - they use this
            own_access,
            personal_packages,
            seen_cards,
            shared_sign_ins,
            trusted_packages,
        )

        try:
            personal_packages.find_packages(self, market, plugins)
        except PluginPackagesError as exc:
            raise StoreError(exc.finding.code.value, str(exc)) from exc
        found = trusted_packages.find(self, market, plugins)
        confined = own_access.can_confine()  # it may start a process: not under the lock
        with self.lock:
            state = self.read_state()
            entry = state["marketplaces"].get(market)
            if entry is None:
                raise StoreError(
                    "marketplace_not_installed", f"marketplace {market!r} is not installed"
                )
            if snapshot and entry["snapshot"] != snapshot:
                raise StoreError(
                    "trust_content_changed",
                    f"marketplace {market!r} changed after it was reviewed; review it again",
                )
            before = run_holds.before_trust(state, market, run) if run else None
            entry["trusted"] = True
            entry["trust_reason"] = reason
            summary = self.reapply(
                state, market, entry, approve=True, only=plugins, preserve_failed=True, run=run
            )
            entry["trusted_at"] = _now()
            summary["diagnostics"] += found.keep(entry)
            # The card said so. On bypass, and for a run, nobody saw one.
            if not run:
                here = {r.split("/", 1)[1] for r in state["plugins"] if r.startswith(f"{market}/")}
                trusted = plugins & here if plugins else here
                seen = reason != "authored_bypass"
                seen_cards.note(entry, trusted, seen=seen)
                if seen and not confined:
                    own_access.cover(entry, trusted)
                if seen:
                    refs = (state["plugins"].get(f"{market}/{plugin}") for plugin in trusted)
                    rows = [PluginRecord.from_dict(row) for row in refs if row is not None]
                    shared_sign_ins.cover(entry, rows)
            if before is not None:
                run_holds.after_trust(state, market, plugins, before)
            else:
                run_holds.person_trusted(state, market, plugins)
            self._write_state(state)
        if own_reading.read_by_newer(entry):
            self._read_for_itself(market)
        summary.pop("federated_pins", None)
        found.start()
        return summary

    def reread_installed(self) -> list[dict[str, Any]]:
        """Re-read from its snapshot each installed marketplace that another reader read.

        That is every one when this CLIO reads plugins in another way than the one that wrote
        the store, and those a newer CLIO read, or an older one could not read in full
        (:func:`.not_read.must_read_again`).

        Trust carries over through the executable digests: content that has not
        changed keeps its trust, and a record whose executable parts now read
        differently is held for the trust step as on any update. Returns one result
        per re-read marketplace; an unreadable snapshot is reported, not skipped.

        One a newer CLIO read is read for this one alone, and the store keeps it as that one has
        it (:mod:`.own_reading`).
        """

        for market, entry in self.read_state()["marketplaces"].items():
            if own_reading.read_by_newer(entry):
                self._read_for_itself(market)
        with self.lock:
            state = self.read_state()
            # A marketplace records the reader that last read it. A store written before
            # that record existed has the store-wide stamp, which covers every entry.
            current = state.get("reader") == READER_VERSION
            records = [*self.every_installed_record(), *self._every_pending_record()]
            specs = self.agent_specs()
            stale = {
                market: entry
                for market, entry in state["marketplaces"].items()
                if not own_reading.read_by_newer(entry)
                and (
                    entry.get("reader", READER_VERSION if current else None) != READER_VERSION
                    or not_read.must_read_again(
                        entry,
                        unknown=not_read.unknown_to_this_clio(
                            market, records, stored=state["agents"], specs=specs
                        ),
                    )
                )
            }
            if not stale:
                return []
            results: list[dict[str, Any]] = []
            for market, entry in stale.items():
                raw_snapshot = str(entry.get("snapshot") or "").strip()
                snapshot = Path(raw_snapshot) if raw_snapshot else None
                in_place = bool(entry.get("place"))
                if not in_place and (snapshot is None or not snapshot.is_dir()):
                    entry["diagnostics"] = [
                        *entry.get("diagnostics", []),
                        Diagnostic(
                            "error",
                            "snapshot_missing",
                            f"{raw_snapshot or '<empty>'} is not on disk",
                            market,
                        ).to_dict(),
                    ]
                    entry["reader"] = READER_VERSION  # reported once, not on every start
                    entry["read_by"] = marketplace_updates.current_clio_version()
                    continue
                try:
                    results.append(self.reapply(state, market, entry))
                except StoreError as exc:
                    results.append({"marketplace": market, "error": exc.code, "message": str(exc)})
            state["reader"] = READER_VERSION
            self._write_state(state)
            return results

    def record_source_stamp(self, market: str, stamp: str) -> None:
        """Record that ``market``'s local source, at ``stamp``, matches its snapshot."""
        with self.lock:
            state = self.read_state()
            entry = state["marketplaces"].get(market)
            if entry is None or entry.get("source_stamp") == stamp:
                return
            entry["source_stamp"] = stamp
            self._write_state(state)

    def update(self, market: str) -> dict[str, Any]:
        return marketplace_updates.update_marketplace_checked(self, market)

    def uninstall(self, market: str) -> list[str]:
        """Remove ``market``, the federated marketplaces it brought, and their fetched checkouts.

        Afterwards nothing of the marketplace is left in the state or in the fetch cache
        (``sources/``) that another installed marketplace does not also use, so adding it
        again is a first install. Local source folders are never deleted. Snapshots stay for the
        conversations that pinned them; :mod:`clio_agent.plugins.snapshot_gc` collects them.
        Returns the marketplaces removed.

        Raises:
            StoreError: ``marketplace_not_installed``; ``marketplace_protected`` for the
                default marketplace, the person's own plugins or a project's; or ``marketplace_files_not_removed`` when a fetched checkout could
                not be deleted (the marketplace is removed from the state either way, and the
                message names the folder).
        """
        failures: list[str] = []
        detached_caches: list[Path] = []
        with self.lock:
            state = self.read_state()
            markets: dict[str, dict[str, Any]] = state["marketplaces"]
            if market not in markets:
                raise StoreError(
                    "marketplace_not_installed", f"marketplace {market!r} is not installed"
                )
            removed = [market]
            for name in removed:
                removed += [
                    child
                    for child, row in markets.items()
                    if row.get("parent") == name and child not in removed
                ]
            for name in removed:
                target_entry = markets[name]
                if target_entry.get("default"):
                    raise StoreError(
                        "marketplace_protected",
                        f"default marketplace {name!r} cannot be uninstalled",
                    )
                if target_entry.get("place"):
                    raise StoreError(
                        "marketplace_protected",
                        f"{name!r} is the plugin files in {target_entry['source']}. Remove a "
                        "file there to take its plugin out",
                    )
            dropped = [markets.pop(name) for name in removed]
            for table in ("plugins", "pending", "agents"):
                for key in [k for k in state[table] if k.split("/", 1)[0] in removed]:
                    del state[table][key]
            self._write_state(state)
            in_use = {name for row in markets.values() for name in fetch_cache_names(row)}
            caches_to_delete = sorted(
                {n for row in dropped for n in fetch_cache_names(row)} - in_use
            )
            cache_root = self.root / "sources"
            for name in caches_to_delete:
                detached, detach_failures = detach_cached(cache_root, name)
                detached_caches.extend(detached)
                failures.extend(detach_failures)
        try:
            forget_plugin_secrets(removed)
        except Exception as exc:  # noqa: BLE001 - said below; the marketplace is gone
            failures.append(f"the secrets given to its plugins: {type(exc).__name__}")
        for trash in detached_caches:
            try:
                remove_tree(trash)
            except OSError as exc:
                failures.append(f"{trash}: {exc}")
        if failures:
            raise StoreError(
                "marketplace_files_not_removed",
                f"marketplace {market!r} was removed, but this of it could not be "
                "deleted: " + "; ".join(failures),
            )
        return removed

    # ------------------------------------------------------------ user agents
    def save_user_agent(self, agent: UserAgent, *, create_only: bool = False) -> Path:
        """Publish one local definition atomically; create-only refuses name collisions."""
        if not valid_plugin_id(agent.id):
            raise StoreError("user_agent_id_invalid", f"agent id {agent.id!r} is not a valid id")
        for value in (*agent.add, *agent.remove):
            PluginRef.parse(value)
        base = self.root / "user-agents"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{agent.id}.json"
        with self.lock:
            if create_only and path.exists():
                raise StoreError(
                    "user_agent_exists", f"Agent {agent.id!r} already exists; choose another name"
                )
            temporary = path.parent / f".{uuid.uuid4().hex[:16]}.tmp"
            try:
                temporary.write_text(json.dumps(agent.to_dict(), indent=1), encoding="utf-8")
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return path

    def delete_user_agent(self, agent_id: str) -> None:
        path = self.root / "user-agents" / f"{agent_id}.json"
        if not path.is_file():
            raise StoreError("user_agent_not_found", f"user agent {agent_id!r} does not exist")
        path.unlink()

    # ------------------------------------------------------------------ pins
    def save_resolution(self, digest: str, payload: dict[str, Any]) -> Path:
        """Pin a resolution atomically, with staging owned by this writer.

        A digest leaves out where the plugins are, so the same one is resolved again after a
        marketplace update that changed other plugins, and by a CLIO installed somewhere else.
        The pin then follows to the copies that are installed now: one that kept naming the old
        ones would differ from what is installed after every resolution.
        """
        base = self.root / "resolved"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{digest}.json"
        text = json.dumps(payload, sort_keys=True)
        with self.lock:
            if path.is_file() and path.read_text(encoding="utf-8") == text:
                return path
            temporary = path.parent / f".{uuid.uuid4().hex[:16]}.tmp"
            try:
                temporary.write_text(text, encoding="utf-8")
                _replace_with_backoff(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return path

    def load_resolution(self, digest: str) -> dict[str, Any] | None:
        path = self.root / "resolved" / f"{digest}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
