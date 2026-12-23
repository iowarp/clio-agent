"""An unattended run trusts the plugins its agent needs, and records each one.

Nobody is there to take the trust step (:mod:`clio_agent.gact.unattended`), so a plugin of
the run's agent that has not passed it is trusted for the run: that plugin alone, not the
rest of its marketplace. What a script's agent brings itself
(:mod:`clio_agent.plugins.script_content`) is trusted the same way, and every run that uses
it says so, because the person running the script wrote it and may change it between runs.

An update a person has not reviewed stays held. The exception is what the script names
together with its marketplace (``Marketplace(...).plugin("spectra")``, or the agent
``acme/chemist``): the script asks for that marketplace as it is now.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio.versions import PluginRef
from clio_agent.plugins import script_content
from clio_agent.plugins.loader import tree_digests
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.plugins.store import AGENTS_DIGEST

_REASON = "unattended_run"

#: A plugin and the marketplace it comes from.
Trusted = tuple[str, str]


def trust_for_run(app: Any, ref: str, delta: Any, mode: str | None) -> list[Trusted]:
    """Trust every plugin that ``ref`` with ``delta`` needs and is not trusted.

    An agent that does not resolve for another reason is left to the caller's own
    resolution, which reports why.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415
    from clio_agent.plugins.resolve import ResolutionError  # noqa: PLC0415
    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

    service = plugin_service(app)
    trusted: list[Trusted] = []
    if market := _held_agents(service.store, ref):
        service.store.trust(market, reason=_REASON, plugins=frozenset({AGENTS_DIGEST}))
        trusted.append((market, market))
    try:
        for plugin, market in _held_and_named(service, ref):
            service.store.trust(market, reason=_REASON, plugins=frozenset({plugin}))
            trusted.append((plugin, market))
        while True:
            # Trusting a plugin loads its Python, which may name further plugins.
            needed = [
                (record.id, record.marketplace)
                for record in service.untrusted_plugins(ref, delta=delta, mode=mode)
                if (record.id, record.marketplace) not in trusted
            ]
            if not needed:
                break
            for plugin, market in needed:
                if market == SCRIPT_MARKETPLACE:
                    script_content.trust(service.store, plugin, reason=_REASON)
                else:
                    service.store.trust(market, reason=_REASON, plugins=frozenset({plugin}))
                trusted.append((plugin, market))
    except (AgentNotFound, ResolutionError):
        pass  # the session's own resolution raises it, typed
    if any(market != SCRIPT_MARKETPLACE for _plugin, market in trusted):
        installed_changed(app)
    return trusted


def brought_by_script(resolution: Any) -> list[Trusted]:
    """The script plugins of ``resolution`` with parts that run under trust."""

    ids = [row["id"] for row in resolution.plugins if row["marketplace"] == SCRIPT_MARKETPLACE]
    running = {str(row["plugin"]) for row in resolution.mcp_servers.values()}
    running |= {str(row["plugin"]) for row in resolution.subagents}
    return [(plugin, SCRIPT_MARKETPLACE) for plugin in ids if plugin in running]


def _held_agents(store: Any, ref: str) -> str:
    """The trusted marketplace of the agent ``ref`` when its agents changed since, or ''."""

    market = ref.partition("/")[0] if "/" in ref else ""
    entry = store.marketplaces().get(market) if market else None
    if entry is None or not entry.get("trusted"):
        return ""  # an untrusted one is trusted whole (session_run_setup)
    folder = Path(str(entry.get("snapshot") or "")) / "agents"
    known = (entry.get("trusted_digests") or {}).get(AGENTS_DIGEST)
    return market if folder.is_dir() and tree_digests(folder)[0] != known else ""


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

    from clio_agent.gact.unattended import is_unattended, record_trusted  # noqa: PLC0415
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415

    if not agent_id.startswith(f"{SCRIPT_MARKETPLACE}/") or not is_unattended(app, parent_id):
        return
    for plugin, market in trust_for_run(app, agent_id, Delta(), None):
        record_trusted(app, parent_id, plugin, marketplace=market)


def delta_of(metadata: Mapping[str, Any]) -> Any:
    """The session delta a new session's ``metadata`` carries."""

    from clio_agent.gact.agents.resolution import AGENT_DELTA_KEY  # noqa: PLC0415
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415

    raw = metadata.get(AGENT_DELTA_KEY) or {}
    return Delta(tuple(raw.get("add") or ()), tuple(raw.get("remove") or ()))


__all__ = ["Trusted", "brought_by_script", "delta_of", "trust_child", "trust_for_run"]
