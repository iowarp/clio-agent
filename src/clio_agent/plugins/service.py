"""One entry point for installed plugins, agents and session resolutions.

The server, the ``clio-agent plugin`` CLI and the pytest fixture all resolve
through :class:`PluginService`, so a plugin that passes ``plugin check``
resolves the same way in a session.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio.agent import (
    BUILDER_PLUGIN,
    CORE_PLUGIN,
    GUIDE_PLUGIN,
    MEMORY_PLUGIN,
    Agent,
    AgentSpec,
)
from clio.versions import PluginRef
from clio_agent.plugins import named_gone, person_peers, run_holds, script_content
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.plugins.prebuilt import adopt_prebuilt
from clio_agent.plugins.records import (
    DEFAULT_MARKETPLACE,
    SCRIPT_MARKETPLACE,
    Diagnostic,
    PluginRecord,
)
from clio_agent.plugins.resolution_digest import resolution_digest
from clio_agent.plugins.resolve import (
    NO_DELTA,
    Catalog,
    Delta,
    Resolution,
    ResolutionError,
    resolve_agent,
    resolve_subagent,
)
from clio_agent.plugins.script_agents import (
    ScriptVariation,
    read_script_agents,
    script_entry,
)
from clio_agent.plugins.store import (
    BUILTIN_MARKETPLACE,
    USER_MARKETPLACE,
    PluginStore,
    StoreError,
    UserAgent,
)

logger = logging.getLogger(__name__)

#: Typed ``removed`` reason of a plugin file that an agent does not resolve with.
DOES_NOT_FIT = "plugin_does_not_fit"
DEFAULT_AGENT = "clio/standard"


class _BootstrapStandardAgent(Agent):
    """Built-in fallback for ``clio/standard`` while the default marketplace syncs."""

    id = "standard"
    version = "1.0.0"
    name = "CLIO"
    role = "a general research assistant"
    description = "CLIO general assistant (built-in plugins while marketplace plugins sync in the background)."
    flow = "react"
    plugins = [CORE_PLUGIN, MEMORY_PLUGIN, GUIDE_PLUGIN, BUILDER_PLUGIN]


def _bootstrap_standard_entry() -> AgentEntry:
    return AgentEntry(DEFAULT_AGENT, DEFAULT_MARKETPLACE, _BootstrapStandardAgent.spec())


DEFAULT_MARKETPLACE_URL = "https://github.com/iowarp/clio-agent-marketplace.git"
DEFAULT_MARKETPLACE_BRANCH = "main"
# Shipped starting point and offline floor: installed when nothing is installed or the
# installed commit is older than this pin. Users follow DEFAULT_MARKETPLACE_BRANCH from here.
DEFAULT_MARKETPLACE_COMMIT = "8c8c3866856cb321072681d2dc64f8c3ebc0a894"
_SUBMODULE = Path(__file__).resolve().parents[3] / "external" / "clio-agent-marketplace"


class AgentNotFound(LookupError):
    """No installed agent answers to a reference."""

    def __init__(self, ref: str, reason: str = "agent_not_installed") -> None:
        super().__init__(f"agent {ref!r} is not installed")
        self.ref = ref
        self.reason = reason


def _kind(marketplace: str) -> str:
    """``script`` for an agent a script defined, else ``agent``."""

    return "script" if marketplace == SCRIPT_MARKETPLACE else "agent"


@dataclass(frozen=True)
class AgentEntry:
    """An installed agent as the + menu and routes list it."""

    ref: str
    marketplace: str
    spec: AgentSpec
    user_agent: UserAgent | None = None
    script_variation: ScriptVariation | None = None
    #: ``script/<id>`` when the agent's class brings parts of its own, else empty. The plugin
    #: classes it lists are in its spec like any plugin.
    script_plugin: str = ""

    @property
    def variation(self) -> UserAgent | ScriptVariation | None:
        """The parent-plus-changes record behind this entry; ``None`` for a whole agent."""

        return self.user_agent or self.script_variation

    def to_dict(self) -> dict[str, Any]:
        data = {
            "ref": self.ref,
            "id": self.user_agent.id if self.user_agent else self.spec.id,
            "name": self.user_agent.name if self.user_agent else self.spec.name,
            "description": (self.user_agent.description if self.user_agent else "")
            or self.spec.description,
            "role": self.spec.role,
            "version": self.spec.version,
            "marketplace": self.marketplace,
            "flow": self.spec.flow,
            "plugins": [
                *(selection.to_dict() for selection in self.spec.plugins),
                *([{"ref": self.script_plugin, "layer": "script"}] if self.script_plugin else []),
            ],
            "spec_checksum": self.spec.checksum,
            "kind": "user" if self.user_agent else _kind(self.marketplace),
        }
        variation = self.variation
        if variation is not None:
            data["extends"] = variation.extends
            data["delta"] = {"add": list(variation.add), "remove": list(variation.remove)}
        return data


def plugin_store_root(*, provision: bool = True) -> Path:
    """Resolve ``plugins.store_root`` or the default, without provisioning for policy reads."""

    from clio_agent import conf, paths  # noqa: PLC0415 - avoid import cycle at module load

    override = conf.resolve(
        "plugins.store_root", env="CLIO_PLUGIN_STORE", default="", cast=conf.as_str
    ).strip()
    if override:
        return Path(override).expanduser()
    return paths.plugin_store_dir(provision=provision)


def default_marketplace_source() -> str:
    """The shipped default marketplace: the checkout's submodule, else the URL at its pin."""

    from clio_agent import conf  # noqa: PLC0415

    configured = conf.resolve(
        "plugins.default_marketplace",
        env="CLIO_DEFAULT_MARKETPLACE",
        default="",
        cast=conf.as_str,
    ).strip()
    if configured:
        return configured
    if (_SUBMODULE / "ai.iowarp.clio" / "marketplace.json").is_file():
        return str(_SUBMODULE)
    return DEFAULT_MARKETPLACE_URL


def native_tool_names() -> frozenset[str]:
    """Every CLIO built-in tool a plugin may claim with ``native_tool``."""

    from clio_agent.gact.agents.native_tool_registry import NATIVE_TOOL_NAMES  # noqa: PLC0415

    return NATIVE_TOOL_NAMES


def ui_catalog_text(resolution: Resolution) -> str:
    """The generated half of ``core.rendering``: the components the UI can draw."""

    from clio_agent.gact.a2ui_catalogs.plugin import catalog_components  # noqa: PLC0415

    lines = []
    for row in resolution.catalogs:
        components, error = catalog_components(row["id"], row.get("path") or "")
        if error:
            lines.append(f"- {row['id']}: unavailable ({error})")
        else:
            lines.append(f"- {row['id']}: {', '.join(components)}")
    if not lines:
        return "No A2UI component catalog is available in this session."
    return "A2UI components this session can display, by catalog:\n" + "\n".join(lines)


class PluginService:
    """Installed plugins and agents, resolution and pinned session resolutions."""

    def __init__(
        self,
        store: PluginStore | None = None,
        *,
        native_tools: frozenset[str] | None = None,
        default_marketplace: bool | None = None,
    ) -> None:
        """``default_marketplace`` installs the shipped marketplace on first use.

        It defaults to on for the user's own store and off for an explicit one.
        """

        self.store = store or PluginStore(plugin_store_root())
        self._native_tools = native_tools
        self._install_default = (
            store is None if default_marketplace is None else default_marketplace
        )
        self._ready_lock = threading.Lock()
        self._ready = False
        self._background_sync_active = False
        self.ready_error: dict[str, Any] | None = None
        #: The pinned resolutions read so far, by digest.
        self._pinned: dict[str, Resolution] = {}

    def mark_background_sync_started(self) -> None:
        """Record that server boot is running :meth:`ready` in the background.

        While active, catalog/agent reads serve installed and built-in plugins
        immediately instead of blocking the first chat on marketplace sync.
        """
        self._background_sync_active = True

    def _ensure_ready_for_read(self) -> None:
        if self._ready or self._background_sync_active or self.ready_error is not None:
            return
        self.ready()

    def _use_bootstrap_standard(self) -> bool:
        """Whether the built-in stand-in may answer for ``clio/standard``.

        Ask before reading the store: the sync writes the store and then clears its flag, so
        the other order can find neither the installed agent nor the stand-in.
        """

        return self._install_default and (
            self._background_sync_active or self.ready_error is not None
        )

    @staticmethod
    def is_bootstrap_standard(resolution: Resolution) -> bool:
        """Whether ``resolution`` was pinned to the temporary built-in ``clio/standard``."""
        agent = resolution.agent
        return (
            str(agent.get("ref") or "") == DEFAULT_AGENT
            and str(agent.get("spec_checksum") or "") == _BootstrapStandardAgent.spec().checksum
        )

    def has_installed_default_agent(self) -> bool:
        """Whether the full default marketplace ``clio/standard`` is now installed."""
        if self._background_sync_active or self.ready_error is not None:
            return False
        return DEFAULT_AGENT in self.store.agent_specs()

    def ready(self) -> None:
        """Install or refresh the default marketplace once (idempotent, thread-safe).

        A failure is recorded on ``ready_error`` with a typed reason and logged;
        agents from other marketplaces stay usable.
        """

        if self._ready:
            return
        with self._ready_lock:
            if self._ready:
                return
            try:
                for result in self.store.reread_installed():
                    if result.get("error"):
                        logger.error(
                            "installed marketplace re-read failed reason=%s marketplace=%s: %s",
                            result["error"],
                            result["marketplace"],
                            result.get("message", ""),
                        )
                    else:
                        # An upgrade whose reader reads its snapshot differently (``follows``).
                        logger.info(
                            "installed marketplace re-read reason=reader_changed marketplace=%s "
                            "plugins=%d diagnostics=%d",
                            result["marketplace"],
                            len(result.get("plugins") or []),
                            len(result.get("diagnostics") or []),
                        )
                if back := run_holds.release_dead(self.store):
                    logger.info("run trust ended reason=server_gone plugins=%s", ",".join(back))
                if not self._install_default:
                    self._ready = True
                    return
                try:
                    self.ensure_default_marketplace()
                    self.ready_error = None
                except (OSError, ValueError, RuntimeError) as exc:
                    self.ready_error = {
                        "reason": "default_marketplace_unavailable",
                        "source": default_marketplace_source(),
                        "message": str(exc),
                    }
                    logger.error(
                        "default marketplace install failed reason=default_marketplace_unavailable "
                        "source=%s error=%r",
                        default_marketplace_source(),
                        exc,
                    )
                self._ready = True
            finally:
                self._background_sync_active = False

    def retry_ready(self) -> None:
        """Run :meth:`ready` again after its default-marketplace install failed.

        The person's retry from the boot status (``POST
        /v1/plugins/marketplaces/default/retry``); a no-op once the install succeeded.
        """

        with self._ready_lock:
            if self.ready_error is not None:
                self._ready = False
        self.ready()

    # ---------------------------------------------------------------- catalog
    def catalog(
        self, extra: list[PluginRecord] | None = None, *, project: str | Path | None = None
    ) -> Catalog:
        """What an agent resolves from, with the plugins of ``project`` (a workspace's folder)."""

        self._ensure_ready_for_read()
        records = self.store.records(project)
        # Every enabled connector's carrier is a plugin the person can add (CN9 *Amended*).
        from clio_agent.connectors.follow import carriers  # noqa: PLC0415

        extra = [*carriers(records), *person_peers.records(records), *(extra or [])]
        if extra:
            replaced = {(r.marketplace, r.id) for r in extra}
            records = [r for r in records if (r.marketplace, r.id) not in replaced]
            # A script's plugin is reached by its reference alone, never by its bare id.
            records += [r for r in extra if r.marketplace != SCRIPT_MARKETPLACE]
        extra_ids = {(r.marketplace, r.id) for r in extra or []}
        return Catalog(
            records=records,
            trusted=lambda record: (
                (record.marketplace, record.id) in extra_ids or self.store.trusted(record)
            ),
            native_tools=self._native_tools
            if self._native_tools is not None
            else native_tool_names(),
            default_marketplace=DEFAULT_MARKETPLACE,
            generators={"ui_catalog": ui_catalog_text},
            not_read=self.store.not_read(),
        )

    def brought(
        self, entry: AgentEntry, extra: Iterable[PluginRecord] | None = None
    ) -> dict[str, PluginRecord]:
        """The plugins that the script of ``entry`` brings with it, and those of the scripts'
        agents it is a variation of, by id.

        ``extra`` are those of an agent that is not stored yet.
        """

        parent = self.lookup(entry.variation.extends) if entry.variation is not None else None
        found = self.brought(parent) if parent is not None else {}
        market, _, agent_id = entry.ref.partition("/")
        if market != SCRIPT_MARKETPLACE:
            return found
        if extra is None:
            return found | script_content.current(self.store.root, agent_id)
        return found | {r.id: r for r in extra if r.marketplace == SCRIPT_MARKETPLACE}

    def _agent_ids(self, entry: AgentEntry) -> set[str]:
        """The ids of ``entry`` and of every agent it is a variation of."""

        above = self._agent_ids(self.lookup(entry.variation.extends)) if entry.variation else set()
        return above | {entry.ref.partition("/")[2].partition("@")[0]}

    def ensure_default_marketplace(self) -> dict[str, Any] | None:
        """Install or advance the default marketplace to the shipped floor if needed.

        The shipped pin is a starting point and offline floor, never a downgrade lock:
        if the user already updated past the pin on their followed branch, startup
        keeps their installed commit.
        """
        from clio_agent.plugins.marketplace_updates import (  # noqa: PLC0415
            record_floor_seen,
            should_install_default_floor,
        )

        source = default_marketplace_source()
        installed = self.store.marketplaces().get(DEFAULT_MARKETPLACE)
        if Path(source).is_dir():
            if installed and installed.get("source") == source:
                if self._local_source_unchanged(Path(source), installed):
                    return None
            return self.store.install(source, name=DEFAULT_MARKETPLACE, default=True)
        if source != DEFAULT_MARKETPLACE_URL:
            if installed and installed.get("source") == source:
                return None
            return self.store.install(source, name=DEFAULT_MARKETPLACE, default=True)

        should_install, reason = should_install_default_floor(
            installed,
            source=source,
            pin_commit=DEFAULT_MARKETPLACE_COMMIT,
            default_branch=DEFAULT_MARKETPLACE_BRANCH,
            cache=self.store.root / "sources",
        )
        if not should_install:
            if reason == "ahead_of_new_floor":
                record_floor_seen(
                    self.store,
                    DEFAULT_MARKETPLACE,
                    DEFAULT_MARKETPLACE_COMMIT,
                    default_branch=DEFAULT_MARKETPLACE_BRANCH,
                    verified_commit=str((installed or {}).get("commit") or ""),
                )
            elif installed and not installed.get("ref") and installed.get("pinned"):
                record_floor_seen(
                    self.store,
                    DEFAULT_MARKETPLACE,
                    DEFAULT_MARKETPLACE_COMMIT,
                    default_branch=DEFAULT_MARKETPLACE_BRANCH,
                )
            return None

        target_ref = str((installed or {}).get("ref") or "").strip() or DEFAULT_MARKETPLACE_BRANCH
        # A bundled runtime ships this pin installed (plugins/prebuilt.py): adopt it.
        adopted = adopt_prebuilt(
            self.store,
            market=DEFAULT_MARKETPLACE,
            url=DEFAULT_MARKETPLACE_URL,
            commit=DEFAULT_MARKETPLACE_COMMIT,
        )
        if adopted is not None:
            record_floor_seen(
                self.store,
                DEFAULT_MARKETPLACE,
                DEFAULT_MARKETPLACE_COMMIT,
                default_branch=target_ref,
            )
            return adopted
        return self.store.install(
            source,
            ref=target_ref,
            commit=DEFAULT_MARKETPLACE_COMMIT,
            name=DEFAULT_MARKETPLACE,
            default=True,
            pinned=False,
            floor_commit=DEFAULT_MARKETPLACE_COMMIT,
        )

    def _local_source_unchanged(self, source: Path, installed: Mapping[str, Any]) -> bool:
        """Whether the installed snapshot still holds ``source``'s content.

        The recorded source stamp answers without reading a file. A store from before
        stamps, or a source whose files were touched, is compared by content once and
        its stamp recorded, so the full-tree hash runs only when the stamp moved.
        """
        from clio_agent.plugins.loader import tree_digests  # noqa: PLC0415
        from clio_agent.plugins.package_files import source_stamp  # noqa: PLC0415

        raw_snapshot = str(installed.get("snapshot") or "").strip()
        snapshot = Path(raw_snapshot) if raw_snapshot else None
        if snapshot is None or not snapshot.is_dir():
            logger.info(
                "default marketplace reinstall reason=snapshot_missing path=%s",
                raw_snapshot or "<empty>",
            )
            return False
        stamp = source_stamp(source)
        if installed.get("source_stamp") == stamp:
            return True
        if tree_digests(snapshot) != tree_digests(source):
            logger.info("default marketplace reinstall reason=source_changed source=%s", source)
            return False
        self.store.record_source_stamp(DEFAULT_MARKETPLACE, stamp)
        return True

    # ----------------------------------------------------------------- agents
    def agents(self) -> list[AgentEntry]:
        self._ensure_ready_for_read()
        stand_in = self._use_bootstrap_standard()
        specs = self.store.agent_specs()
        if DEFAULT_AGENT not in specs and stand_in:
            specs[DEFAULT_AGENT] = _bootstrap_standard_entry().spec
        out = [AgentEntry(ref, ref.split("/", 1)[0], spec) for ref, spec in sorted(specs.items())]
        for ref, user_agent in sorted(self.store.user_agents().items()):
            try:
                parent = self.lookup(user_agent.extends)
            except AgentNotFound:
                continue
            out.append(AgentEntry(ref, USER_MARKETPLACE, parent.spec, user_agent))
        for ref, record in read_script_agents(self.store.root).items():
            try:
                out.append(script_entry(self, ref, record))
            except AgentNotFound as exc:
                logger.info("script agent not listed reason=%s ref=%s: %s", exc.reason, ref, exc)
        return out

    def lookup(self, ref: str, *, _seen: frozenset[str] = frozenset()) -> AgentEntry:
        """Find an agent by ``market/id``, ``id`` or ``user/id``, honoring ``@range``."""

        self._ensure_ready_for_read()
        text = str(ref or "").strip() or DEFAULT_AGENT
        name, _, version_range = text.partition("@")
        if name.startswith(f"{USER_MARKETPLACE}/"):
            if name in _seen:
                raise AgentNotFound(text, reason="user_agent_cycle")
            user_agent = self.store.user_agents().get(name)
            if user_agent is None:
                raise AgentNotFound(text)
            parent = self.lookup(user_agent.extends, _seen=_seen | {name})
            return AgentEntry(name, USER_MARKETPLACE, parent.spec, user_agent)
        if name.startswith(f"{SCRIPT_MARKETPLACE}/"):
            if name in _seen:
                raise AgentNotFound(text, reason="user_agent_cycle")
            record = read_script_agents(self.store.root).get(name)
            if record is None:
                raise AgentNotFound(text)
            return script_entry(self, name, record, seen=_seen | {name})
        stand_in = self._use_bootstrap_standard()
        specs = self.store.agent_specs()
        if "/" in name:
            matches = [(name, specs[name])] if name in specs else []
        else:
            matches = [(key, spec) for key, spec in specs.items() if key.split("/", 1)[1] == name]
            if len(matches) > 1:
                preferred = [m for m in matches if m[0].startswith(f"{DEFAULT_MARKETPLACE}/")]
                if len(preferred) != 1:
                    raise AgentNotFound(text, reason="agent_ambiguous")
                matches = preferred
        if not matches and name in (DEFAULT_AGENT, "standard") and stand_in:
            matches = [(DEFAULT_AGENT, _bootstrap_standard_entry().spec)]
        if not matches:
            raise AgentNotFound(text)
        key, spec = matches[0]
        if version_range and not PluginRef(spec.id, version_range).accepts(spec.version):
            raise AgentNotFound(text, reason="agent_version_mismatch")
        return AgentEntry(key, key.split("/", 1)[0], spec)

    def _user_delta(self, entry: AgentEntry) -> tuple[Delta, AgentEntry]:
        """Flatten a chain of variations (user or script agents) into one delta over the
        whole agent at its root."""

        variation = entry.variation
        brought = (entry.script_plugin,) if entry.script_plugin else ()
        if variation is None:
            return Delta(brought), entry
        delta, root = self._user_delta(self.lookup(variation.extends))
        return delta.then(Delta((*variation.add, *brought), variation.remove)), root

    def refuse_cycle(self, ref: str, parent: AgentEntry) -> None:
        """Refuse to save the variation ``ref`` when ``parent`` already inherits from it.

        Raises:
            StoreError: ``user_agent_cycle``.
        """

        ancestor = parent
        while ancestor.variation is not None:
            if ancestor.ref == ref:
                raise StoreError("user_agent_cycle", "This variation would inherit from itself")
            ancestor = self.lookup(ancestor.variation.extends)

    # ------------------------------------------------------------- resolution
    def _effective_mode(
        self, mode: str | None, *, root: AgentEntry, catalog: Catalog, alone: bool
    ) -> str | None:
        """Apply ``mode`` except on an agent defined with no plugins (``alone``), the
        temporary bootstrap fallback or an offline/minimal store."""
        from clio_agent.plugins.modes import mode_layer  # noqa: PLC0415

        layer = mode_layer(mode)
        if layer is None or not layer.plugins:
            return None
        if alone:
            logger.info(
                "conversation mode layer skipped reason=agent_carries_no_plugins mode=%s", layer.id
            )
            return None
        if root.spec.checksum == _BootstrapStandardAgent.spec().checksum:
            logger.info(
                "conversation mode layer deferred reason=bootstrap_standard mode=%s",
                layer.id,
            )
            return None
        if self._install_default and self.ready_error is not None:
            logger.info(
                "conversation mode layer deferred reason=default_marketplace_unavailable mode=%s",
                layer.id,
            )
            return None
        if not self._install_default:
            missing = [
                PluginRef.parse(raw).id
                for raw in layer.plugins
                if not catalog.candidates(PluginRef.parse(raw).id)
            ]
            if missing:
                logger.info(
                    "conversation mode layer skipped reason=mode_plugins_not_installed "
                    "mode=%s missing=%s",
                    layer.id,
                    ",".join(missing),
                )
                return None
        return layer.id

    def resolve(
        self,
        ref: str,
        *,
        delta: Delta = NO_DELTA,
        mode: str | None = None,
        extra: list[PluginRecord] | None = None,
        pin: bool = True,
        new: Iterable[str] | None = None,
        mine: bool = True,
        project: str | Path | None = None,
        given: Iterable[str] = (),
    ) -> Resolution:
        """Resolve an agent (with optional conversation mode and session delta) and pin it.

        ``new``, ``mine``, ``project`` and ``given`` are as for :meth:`resolve_entry`.
        """

        return self.resolve_entry(
            self.lookup(ref),
            delta=delta,
            mode=mode,
            extra=extra,
            pin=pin,
            new=new,
            mine=mine,
            project=project,
            given=given,
        )

    def resolve_entry(
        self,
        entry: AgentEntry,
        *,
        delta: Delta = NO_DELTA,
        mode: str | None = None,
        extra: list[PluginRecord] | None = None,
        pin: bool = True,
        untrusted: list[PluginRecord] | None = None,
        new: Iterable[str] | None = None,
        mine: bool = True,
        project: str | Path | None = None,
        given: Iterable[str] = (),
    ) -> Resolution:
        """:meth:`resolve` for an entry in hand, such as one that is not stored yet.

        ``new`` are the plugin references named for the first time (by default ``delta``'s
        additions): one that is not installed is refused. Any other the agent or its
        conversation names was there before, so the agent resolves without it, with why
        (:mod:`clio_agent.plugins.named_gone`).

        With ``untrusted``, a plugin that needs trust does not fail the resolution: it is
        added to that list. Its Python parts are still not loaded.

        The person's plugin files that apply to every conversation are in it unless ``mine``
        is off, and so are those of ``project``, the folder of the conversation's workspace
        (:mod:`clio_agent.plugins.personal`), and ``given``, those that apply only where they are
        added and that the conversation has. A script runs what its class names, so its agent
        has none of them, and neither has an agent defined with no plugins. One that does not
        fit the agent, such as one with a tool of the same name, is left out with a ``removed``
        row and a warning: a file must not keep a person from their conversations.
        """

        user_delta, root = self._user_delta(entry)
        scripted = SCRIPT_MARKETPLACE in (root.marketplace, entry.ref.split("/", 1)[0])
        alone = not entry.spec.plugins and not user_delta.add
        own: tuple[str, ...] = tuple(given)
        if mine and not scripted and not alone:
            files = PersonalPlugins(self.store, project)
            try:
                files.refresh()
            except (StoreError, OSError) as exc:
                # What was accepted goes on; the next look tries again.
                logger.error("plugin files not read reason=plugin_files_unreadable: %r", exc)
            own = tuple(dict.fromkeys((*files.applied(), *own)))

        def resolved(own: tuple[str, ...]) -> Resolution:
            return self._resolve_entry(
                entry,
                user_delta,
                root,
                delta=delta,
                mode=mode,
                extra=extra,
                untrusted=untrusted,
                new=new,
                own=own,
                project=project,
                alone=alone,
            )

        try:
            resolution = resolved(own)
        except ResolutionError:
            if not own:
                raise
            resolution = _with_those_that_fit(resolved, own)
        if entry.variation is not None:
            resolution.agent = {
                **resolution.agent,
                "ref": entry.ref,
                "kind": "user" if entry.user_agent is not None else "script",
                "extends": entry.variation.extends,
            }
        if pin:
            self._pin(resolution)
        return resolution

    def _resolve_entry(
        self,
        entry: AgentEntry,
        user_delta: Delta,
        root: AgentEntry,
        *,
        delta: Delta,
        mode: str | None,
        extra: list[PluginRecord] | None,
        untrusted: list[PluginRecord] | None,
        new: Iterable[str] | None,
        own: tuple[str, ...],
        project: str | Path | None,
        alone: bool,
    ) -> Resolution:
        """:meth:`resolve_entry` with the plugin files ``own``, and nothing pinned."""

        identity: dict[str, str] = {}
        if entry.user_agent is not None:
            identity = {
                "id": entry.user_agent.id,
                "name": entry.user_agent.name,
                "description": entry.user_agent.description,
                "parent": root.ref,
            }
        elif entry.script_variation is not None:
            identity = {"parent": root.ref}  # its spec already carries its own identity
        # A connector's plugin is added like any plugin; one whose connector is off
        # leaves with a typed ``removed`` row instead of failing (``connectors.follow``).
        from clio_agent.connectors.follow import drop_off  # noqa: PLC0415

        syncing = self._use_bootstrap_standard()
        installed = self.store.records(project)
        applied, dropped = drop_off(Delta(own).then(user_delta).then(delta), installed)
        catalog = self.catalog(extra, project=project)
        brought = self.brought(entry, extra)
        catalog.script_plugin = brought.get
        catalog.stand_ins = frozenset(brought) - self._agent_ids(entry)
        named = [*applied.add]
        if root.marketplace == SCRIPT_MARKETPLACE:  # a script's own agent, saved as it resolved
            named += [str(row.ref) for row in root.spec.plugins]
        first = delta.add if new is None else new
        if syncing:
            first = named  # the plugins are not here yet, which is not that they left
        # One that is named now is refused with what is wrong with it, not left out.
        asked = {PluginRef.parse(ref).id for ref in first}
        catalog.not_read = {
            key: why for key, why in catalog.not_read.items() if key[1] not in asked
        }
        gone = named_gone.gone(named, catalog, new=first)
        dropped = [*dropped, *gone]
        left = {row["id"] for row in gone}
        applied = Delta(
            tuple(ref for ref in applied.add if PluginRef.parse(ref).id not in left),
            applied.remove,
        )
        if untrusted is not None:
            catalog.trusted = _collecting(catalog.trusted, untrusted)
        effective_mode = self._effective_mode(
            mode,
            root=root,
            catalog=catalog,
            alone=alone,
        )
        resolution = resolve_agent(
            catalog,
            entry.spec,
            marketplace=root.marketplace,
            delta=applied,
            identity=identity,
            mode=effective_mode,
            gone=left,
        )
        if dropped:
            resolution.removed = [*resolution.removed, *dropped]
        # A server whose connector is off is left out, typed (``connectors.server_gate``).
        from clio_agent.connectors.server_gate import gate  # noqa: PLC0415

        if gate(resolution) or dropped:
            resolution.digest = resolution_digest(resolution.body())
        return resolution

    def with_untrusted(
        self, ref: str, *, delta: Delta = NO_DELTA, mode: str | None = None
    ) -> tuple[Resolution, list[PluginRecord]]:
        """An agent as it would resolve, and its plugins that need the trust step before a
        session can run it (their Python parts are not loaded). Nothing is pinned. The
        person's plugin files are not in it: what one of them needs is no reason to trust it.

        Raises:
            AgentNotFound: No installed agent answers to ``ref``.
            ResolutionError: It does not resolve for another reason.
        """

        found: list[PluginRecord] = []
        resolution = self.resolve_entry(
            self.lookup(ref), delta=delta, mode=mode, pin=False, untrusted=found, mine=False
        )
        return resolution, found

    def resolve_subagent(
        self, parent: Resolution, subagent_id: str, *, pin: bool = True
    ) -> Resolution:
        # A plugin of the parent's project is one its subagents may name too.
        projects = [self.store.project_of(str(row["marketplace"])) for row in parent.plugins]
        catalog = self.catalog(project=next(filter(None, projects), None))
        stored = catalog.trusted
        running = {str(row.get("root") or "") for row in parent.plugins}
        # The parent already runs its script's plugins, trusted, in the copy it was pinned to.
        catalog.script_plugin = lambda plugin_id: script_content.of_parent(
            self.store.root, parent, plugin_id
        )
        catalog.stand_ins = frozenset(
            str(row["id"]) for row in parent.plugins if row["marketplace"] == SCRIPT_MARKETPLACE
        ) - {str(parent.agent["id"])}
        catalog.trusted = lambda record: (
            (record.marketplace == SCRIPT_MARKETPLACE and record.root in running) or stored(record)
        )
        resolution = resolve_subagent(catalog, parent, subagent_id)
        from clio_agent.connectors.server_gate import gate  # noqa: PLC0415

        if gate(resolution):
            resolution.digest = resolution_digest(resolution.body())
        if pin:
            self._pin(resolution)
        return resolution

    def _pin(self, resolution: Resolution) -> None:
        self.store.save_resolution(resolution.digest, resolution.to_dict())
        # What was read before may name copies that are not the installed ones any more.
        self._pinned.pop(resolution.digest, None)

    def pinned(self, digest: str) -> Resolution | None:
        """The stored resolution with ``digest``, read once; ``None`` when it is not stored."""

        found = self._pinned.get(digest)
        if found is None and (data := self.store.load_resolution(digest)) is not None:
            found = self._pinned[digest] = Resolution.from_dict(data)
        return found

    def preview_removal(
        self, ref: str, plugin_id: str, *, delta: Delta = NO_DELTA, mode: str | None = None
    ) -> dict[str, Any]:
        """What else leaves if ``plugin_id`` is removed: the + menu's cascade preview."""

        before = self.resolve(ref, delta=delta, mode=mode, pin=False, new=())
        after = self.resolve(
            ref, delta=delta.then(Delta(remove=(plugin_id,))), mode=mode, pin=False, new=()
        )
        kept = set(after.plugin_ids)
        leaving = [row for row in before.plugins if row["id"] not in kept]
        return {
            "plugin": plugin_id,
            "removes": [
                {
                    "id": row["id"],
                    "reason": next(
                        (r for r in after.removed if r["id"] == row["id"]),
                        {"reason": "removed", "because": ""},
                    ),
                }
                for row in leaving
            ],
            "tools_removed": sorted(set(before.tool_names) - set(after.tool_names)),
        }

    # ------------------------------------------------------------ user agents
    def save_user_agent(
        self,
        agent_id: str,
        *,
        extends: str,
        add: list[str],
        remove: list[str],
        name: str = "",
        description: str = "",
        create_only: bool = False,
    ) -> AgentEntry:
        """Validate and save a local variation without creating inheritance cycles."""
        self.ready()
        with self.store.lock:
            parent = self.lookup(extends)
            self.refuse_cycle(f"{USER_MARKETPLACE}/{agent_id}", parent)
            if parent.variation is None and "@" not in extends:
                major = parent.spec.version.split(".", 1)[0]
                extends = f"{parent.ref}@^{major}"
            stored = self.store.user_agents().get(f"{USER_MARKETPLACE}/{agent_id}")
            earlier = stored.add if stored is not None else ()
            was = named_gone.as_saved(add, earlier, self.catalog())
            add = [was.get(ref, ref) for ref in add]
            # Refuse a delta that does not resolve before anything is stored.
            resolution = self.resolve(
                extends,
                delta=Delta(tuple(add), tuple(remove)),
                pin=False,
                mine=False,
                new=[ref for ref in add if ref not in earlier],
            )
            full = named_gone.peers_in_full(add, resolution)
            add = [full.get(ref, ref) for ref in add]
            user_agent = UserAgent(
                id=agent_id,
                name=name or agent_id,
                extends=extends,
                add=tuple(add),
                remove=tuple(remove),
                description=description,
            )
            self.store.save_user_agent(user_agent, create_only=create_only)
            return self.lookup(f"{USER_MARKETPLACE}/{agent_id}")


def _with_those_that_fit(
    resolved: Callable[[tuple[str, ...]], Resolution], own: tuple[str, ...]
) -> Resolution:
    """The agent with those of the plugin files ``own`` it resolves with, one after another.

    Raises:
        ResolutionError: It does not resolve without any of them either.
    """

    resolution = resolved(())
    fit: list[str] = []
    left: list[tuple[str, str]] = []
    for ref in own:
        try:
            resolution = resolved((*fit, ref))
        except ResolutionError as exc:
            left.append((ref, str(exc)))
            logger.warning("plugin file left out reason=%s ref=%s: %s", DOES_NOT_FIT, ref, exc)
        else:
            fit.append(ref)
    for ref, why in left:
        plugin = PluginRef.parse(ref).id
        resolution.removed = [
            *resolution.removed,
            {"id": plugin, "reason": DOES_NOT_FIT, "because": "", "ref": ref},
        ]
        problem = Diagnostic("warning", DOES_NOT_FIT, f"{ref} is left out: {why}", plugin)
        resolution.diagnostics = [*resolution.diagnostics, problem.to_dict()]
    resolution.digest = resolution_digest(resolution.body())
    return resolution


def _collecting(
    trusted: Callable[[PluginRecord], bool], untrusted: list[PluginRecord]
) -> Callable[[PluginRecord], bool]:
    """``trusted``, answering yes and adding each record it would refuse to ``untrusted``."""

    def check(record: PluginRecord) -> bool:
        if not trusted(record):
            untrusted.append(record)
        return True

    return check


__all__ = [
    "BUILTIN_MARKETPLACE",
    "DEFAULT_AGENT",
    "DEFAULT_MARKETPLACE",
    "AgentEntry",
    "AgentNotFound",
    "PluginService",
    "StoreError",
    "plugin_store_root",
]
