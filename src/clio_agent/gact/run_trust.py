"""An unattended run trusts the plugins its agent needs, and records each one.

Nobody is there to take the trust step (:mod:`clio_agent.gact.unattended`), so a plugin of
the run's agent that has not passed it is trusted for the run: that plugin alone, not the
rest of its marketplace. The trust ends with the run (:mod:`clio_agent.gact.run_end`): the
store has it while a turn of the run's session tree is running, and the run's next turn takes
it again (:func:`open_turn`).

What a script brings (:mod:`clio_agent.plugins.script_content`) is trusted for the run too, and
every run that uses it says so, because it may change between runs. What the script itself
defines is no question: whoever runs the script runs it. A plugin class from a file of its own
is one, like any plugin nobody accepted yet: without ``accept`` the run is refused
(:func:`refuse_unasked`), whatever an earlier run said.

An update a person has not reviewed stays held. The exception is what the script names
together with its marketplace (``Marketplace(...).plugin("spectra")``, or the agent
``acme/chemist``): the script asks for that marketplace as it is now.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from clio.settings import UnattendedTrust
from clio.versions import PluginRef
from clio_agent.gact.run_end import is_running, when_ended
from clio_agent.plugins import run_holds, script_content
from clio_agent.plugins.loader import tree_digests
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, PluginRecord
from clio_agent.plugins.store import AGENTS_DIGEST

logger = logging.getLogger(__name__)

REASON = "unattended_run"
#: The script that defines the agent made an attended session for it.
SCRIPT_REASON = "attended_script_run"

#: A plugin and the marketplace it comes from.
Trusted = tuple[str, str]


@contextmanager
def starting(app: Any) -> Iterator[str]:
    """The name of a run whose session does not exist yet, to trust plugins for.

    :func:`started` gives the trust to the session. When none is made it is taken back.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    run = f"starting-{uuid.uuid4().hex}"
    try:
        yield run
    except BaseException:
        run_holds.release(plugin_service(app).store, run)
        raise


def started(app: Any, run: str, session_id: str) -> None:
    """``session_id`` is the root session of the run :func:`starting` named ``run``."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    run_holds.rename(plugin_service(app).store, run, session_id)


def open_turn(app: Any, session_id: str) -> None:
    """A turn of ``session_id`` starts: its run holds what it trusted until it ends."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.unattended import TRUSTED_KEY, UNATTENDED_KEY, run_root  # noqa: PLC0415
    from clio_agent.gact.unattended_trust import setting_of  # noqa: PLC0415
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    root = run_root(app, session_id)
    metadata = (root.metadata or {}) if root is not None else {}
    if not metadata.get(UNATTENDED_KEY):
        return
    rows = [
        row for row in metadata.get(TRUSTED_KEY) or [] if row["marketplace"] != SCRIPT_MARKETPLACE
    ]
    if not rows:
        return
    if setting_of(app, session_id) is not UnattendedTrust.accept:
        logger.info("run trust not renewed reason=unattended_trust_changed run=%s", root.id)
        end_with_run(app, root.id)  # what it holds from before this turn goes with it all the same
        return
    store = plugin_service(app).store
    for row in rows:
        plugin, market = str(row["plugin"]), str(row["marketplace"])
        try:
            _take_again(store, root.id, plugin, market, str(row.get("digest") or ""))
        except StoreError as exc:  # uninstalled since: the agent runs as it was pinned
            logger.warning(
                "run trust not renewed reason=%s run=%s plugin=%s marketplace=%s: %s",
                *(exc.code, root.id, plugin, market, exc),
            )
    end_with_run(app, root.id)


def _take_again(store: Any, run: str, plugin: str, market: str, digest: str) -> None:
    """Trust ``plugin`` for ``run`` again, unless it is trusted. A row that names the
    marketplace itself is its agents, and all of it when it is not trusted at all."""

    if plugin != market:
        if run_holds.join(store, run, [(market, plugin)]):
            return
        records = [*store.installed_records(), *store.pending()]
        found = [
            record for record in records if (record.marketplace, record.id) == (market, plugin)
        ]
        # The run may have trusted an update that waits now that the run before is over.
        waits = any(record.executable_digest == digest for record in found[1:])
        if found and (waits or not store.trusted(found[0])):
            store.trust(market, reason=REASON, plugins=frozenset({plugin}), run=run)
        return
    entry = store.marketplaces().get(market) or {}
    if not entry.get("trusted"):
        store.trust(market, reason=REASON, run=run)
        return
    held = [(market, part) for part in entry.get("trusted_digests") or {}]
    run_holds.join(store, run, held)
    if _held_agents(store, f"{market}/"):
        store.trust(market, reason=REASON, plugins=frozenset({AGENTS_DIGEST}), run=run)


def end_with_turn(app: Any, run: str) -> None:
    """Take back what was trusted for ``run`` just now, once its turn has ended.

    Trusted between two turns, it is held for the next, which ends it (:func:`open_turn`), as what
    a run is given before its first turn is. No turn runs then, so to wait for the end would take
    it back at once, while the caller reads that the plugin is trusted.
    """

    if is_running(app, run):
        end_with_run(app, run)


def end_with_run(app: Any, run: str) -> None:
    """Take back what ``run`` trusted once it has ended: at once when no turn of it runs."""

    when_ended(app, run, "clio-run-trust", _end)


def _end(app: Any, run: str) -> None:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    goes_on = False

    def unless() -> bool:
        nonlocal goes_on
        goes_on = is_running(app, run)
        return goes_on

    back = run_holds.release(plugin_service(app).store, run, unless=unless)
    if goes_on:  # its next turn has started, or CLIO is looking whether one is due
        end_with_run(app, run)
    if back:
        logger.info("run trust ended reason=run_ended run=%s plugins=%s", run, ",".join(back))


def trust_for_run(
    app: Any, ref: str, delta: Any, mode: str | None, *, run: str, only_script: bool = False
) -> list[Trusted]:
    """Trust, until ``run`` ends, every plugin that ``ref`` with ``delta`` needs and is not
    trusted, or is trusted only because another run is using it.

    ``only_script``: the run does not accept what nobody was asked about
    (:mod:`clio_agent.gact.unattended_trust`), so only what the script itself defines is trusted.

    An agent that does not resolve for another reason is left to the caller's own
    resolution, which reports why.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415
    from clio_agent.plugins.resolve import ResolutionError  # noqa: PLC0415
    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

    service = plugin_service(app)
    trusted = trust_brought(service, ref, only_script=only_script)
    if not only_script and (market := _held_agents(service.store, ref)):
        service.store.trust(market, reason=REASON, plugins=frozenset({AGENTS_DIGEST}), run=run)
        trusted.append((market, market))
    try:
        markets = _marketplaces(service, ref)
        agents = [] if only_script else [(name, AGENTS_DIGEST) for name in markets]
        joined = run_holds.join(service.store, run, agents)
        trusted += [(name, name) for name, _part in joined if (name, name) not in trusted]
        for plugin, market in () if only_script else _held_and_named(service, ref):
            service.store.trust(market, reason=REASON, plugins=frozenset({plugin}), run=run)
            trusted.append((plugin, market))
        while True:
            # Trusting a plugin loads its Python, which may name further plugins.
            resolution, untrusted = service.with_untrusted(ref, delta=delta, mode=mode)
            used = [(str(row["marketplace"]), str(row["id"])) for row in resolution.plugins]
            joined = run_holds.join(service.store, run, [] if only_script else used)
            trusted += [(plugin, market) for market, plugin in joined]
            needed = [
                (record.id, record.marketplace)
                for record in untrusted
                if (record.id, record.marketplace) not in trusted
                and not only_script
                and record.marketplace != SCRIPT_MARKETPLACE
            ]
            if not needed and not joined:
                break
            for plugin, market in needed:
                service.store.trust(market, reason=REASON, plugins=frozenset({plugin}), run=run)
                trusted.append((plugin, market))
    except (AgentNotFound, ResolutionError):
        pass  # the session's own resolution raises it, typed
    if any(market != SCRIPT_MARKETPLACE for _plugin, market in trusted):
        installed_changed(app)
    return trusted


def _brought(service: Any, ref: str) -> list[PluginRecord]:
    """What the script of the agent ``ref`` brings that runs under trust."""

    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

    try:
        records = service.brought(service.lookup(ref)).values()
    except AgentNotFound:  # the session's own resolution raises it, typed
        return []
    return [record for record in records if record.has_executable_parts]


def trust_brought(
    service: Any, ref: str, *, reason: str = REASON, only_script: bool = False
) -> list[Trusted]:
    """Trust what the script of the agent ``ref`` brings, as it is now; ``only_script``: only
    what the script itself defines."""

    trusted = []
    for record in _brought(service, ref):
        if only_script and not script_content.runs_in_script(record):
            continue
        script_content.trust(service.store, record, reason=reason)
        trusted.append((record.id, SCRIPT_MARKETPLACE))
    return trusted


def refuse_unasked(app: Any, ref: str) -> None:
    """Refuse a run of ``ref`` that does not accept plugins nobody was asked about, when its
    script brings a plugin class that needs trust.

    Raises:
        SessionAgentUnavailable: It brings one.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        plugin_service,
    )
    from clio_agent.gact.unattended_trust import REASON_REFUSED  # noqa: PLC0415

    rows = [
        {
            "code": "plugin_untrusted",
            "message": f"{REASON_REFUSED}: nobody has accepted the plugin {record.id!r}, and this "
            "run does not accept one by itself. Leave unattended_trust at "
            "UnattendedTrust.accept to run it",
            "plugin": record.id,
        }
        for record in _brought(plugin_service(app), ref)
        if not script_content.runs_in_script(record)
    ]
    if rows:
        raise SessionAgentUnavailable(ref, "agent_resolution_failed", rows)


def _held_agents(store: Any, ref: str) -> str:
    """The trusted marketplace of the agent ``ref`` when its agents changed since, or ''."""

    market = ref.partition("/")[0] if "/" in ref else ""
    entry = store.marketplaces().get(market) if market else None
    if entry is None or not entry.get("trusted"):
        return ""  # an untrusted one is trusted whole (session_run_setup)
    folder = Path(str(entry.get("snapshot") or "")) / "agents"
    known = (entry.get("trusted_digests") or {}).get(AGENTS_DIGEST)
    return market if folder.is_dir() and tree_digests(folder)[0] != known else ""


def _marketplaces(service: Any, ref: str) -> set[str]:
    """The marketplaces of the agent ``ref`` and of every agent it is a variation of."""

    entry = service.lookup(ref)
    found = {entry.marketplace}
    while entry.variation is not None:
        entry = service.lookup(entry.variation.extends)
        found.add(entry.marketplace)
    return found


def _held_and_named(service: Any, ref: str) -> list[Trusted]:
    """The updates held for trust of the plugins a script's agent names by marketplace."""

    named: list[PluginRef] = []
    entry = service.lookup(ref)
    while entry.script_variation is not None:
        named += [PluginRef.parse(text) for text in entry.script_variation.add]
        entry = service.lookup(entry.script_variation.extends)
    if entry.marketplace == SCRIPT_MARKETPLACE:
        named += [selection.ref for selection in entry.spec.plugins]
    qualified = {(row.id, row.marketplace) for row in named if row.marketplace}
    if not qualified:
        return []
    return sorted({(r.id, r.marketplace) for r in service.store.pending()} & qualified)


def trust_child(app: Any, parent_id: str, agent_id: str) -> None:
    """Trust what ``agent_id`` needs before an unattended run's session starts it as a
    child (a workflow step that runs an agent of the script), and record it."""

    from clio_agent.gact.unattended import (  # noqa: PLC0415
        is_unattended,
        record_trusted,
        run_root,
    )
    from clio_agent.gact.unattended_trust import setting_of  # noqa: PLC0415
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415

    if not agent_id.startswith(f"{SCRIPT_MARKETPLACE}/") or not is_unattended(app, parent_id):
        return
    run = run_root(app, parent_id).id
    only = setting_of(app, parent_id) is not UnattendedTrust.accept
    if only:
        refuse_unasked(app, agent_id)
    for plugin, market in trust_for_run(app, agent_id, Delta(), None, run=run, only_script=only):
        record_trusted(app, parent_id, plugin, marketplace=market)
    end_with_run(app, run)


def delta_of(metadata: Mapping[str, Any]) -> Any:
    """The session delta a new session's ``metadata`` carries."""

    from clio_agent.gact.agents.resolution import AGENT_DELTA_KEY  # noqa: PLC0415
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415

    raw = metadata.get(AGENT_DELTA_KEY) or {}
    return Delta(tuple(raw.get("add") or ()), tuple(raw.get("remove") or ()))


__all__ = [
    "REASON",
    "SCRIPT_REASON",
    "Trusted",
    "delta_of",
    "end_with_run",
    "end_with_turn",
    "open_turn",
    "refuse_unasked",
    "started",
    "starting",
    "trust_brought",
    "trust_child",
    "trust_for_run",
]
