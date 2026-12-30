"""Session creation's run setup: the reserved metadata, the flow, unattended trust.

``POST /v1/sessions`` calls :func:`prepare_run` off the loop in place of a bare
``prepare_session_agent``. It resolves the agent (trusting first, in an unattended run,
its marketplace when it is named as ``marketplace/id``, and each plugin it needs:
:mod:`clio_agent.gact.run_trust`), admits ``flow``
through the same check ``run_flow`` uses (adding the plugin that provides it when the
agent lacks it, and trusting an untrusted one only in an unattended run), trusts what a
script's own agent brings itself when that script makes the session (``from_script``), and writes
the server-owned metadata: ``agent_flow`` without ``input`` or ``depth`` (the
agent's-own-flow branch of :func:`clio_agent.flows.runner.run_agent_flow`),
``unattended`` and ``run_limits``. :func:`store_settings` writes ``session_settings``, and
:func:`accept_inputs` ``session_inputs``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio.settings import UnattendedTrust
from clio_agent.gact import run_trust
from clio_agent.gact.run_trust import Trusted, brought_by_script, delta_of, trust_for_run
from clio_agent.gact.session_inputs import Accepted, InputsRefused, accept, record
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.unattended import (
    RUN_LIMITS_KEY,
    UNATTENDED_KEY,
    record_trusted,
    reserved_keys,
)
from clio_agent.gact.unattended_trust import setting_in
from clio_agent.plugins import script_content
from clio_agent.plugins.records import SCRIPT_MARKETPLACE

if TYPE_CHECKING:
    from clio_agent.gact.session_settings import SettingRefused


class FlowRefused(RuntimeError):
    """A session's ``flow`` cannot start; ``refusal`` is ``run_flow``'s typed refusal."""

    def __init__(self, refusal: dict[str, Any]) -> None:
        super().__init__(str(refusal.get("error") or refusal.get("reason")))
        self.refusal = refusal


@dataclass
class PreparedRun:
    """The resolved agent and what was trusted for this run: each plugin with its
    marketplace, or a whole marketplace under its own name."""

    resolution: Any
    trusted: list[Trusted] = field(default_factory=list)


def refuse_reserved_metadata(metadata: dict[str, Any] | None) -> None:
    """422 when a client's ``metadata`` carries keys only the server sets."""

    keys = reserved_keys(metadata)
    if not keys:
        return
    raise HTTPException(
        status_code=422,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="metadata_reserved",
                message=(
                    f"metadata may not set {', '.join(keys)}: the server sets them "
                    "(a session runs a flow through the 'flow' field)"
                ),
                details={"keys": keys},
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def store_settings(app: Any, req: Any, metadata: dict[str, Any]) -> None:
    """Check the request's ``settings`` and put them in the session's metadata (in place).

    Raises:
        HTTPException: 422 with the typed reason and the key at fault.
    """

    from clio_agent.gact.session_settings import (  # noqa: PLC0415
        SESSION_SETTINGS_KEY,
        SettingRefused,
        requested_settings,
    )

    try:
        settings = requested_settings(req.settings, unattended=req.unattended)
        _refuse_denied_folder(app, req, settings)
    except SettingRefused as exc:
        raise HTTPException(status_code=422, detail=refused_envelope(exc)) from exc
    if settings:
        metadata[SESSION_SETTINGS_KEY] = settings


def _refuse_denied_folder(app: Any, req: Any, settings: dict[str, Any]) -> None:
    """Refuse a ``sandbox.write`` folder that a person's own rule keeps from agents."""

    from clio_agent.gact import run_sandbox  # noqa: PLC0415
    from clio_agent.gact.session_settings import SETTING_LOCKED, SettingRefused  # noqa: PLC0415

    folders = settings.get(run_sandbox.WRITE_KEY) or []
    denied = run_sandbox.denied_folder(app, folders, workspace_id=str(req.workspace_id or ""))
    if denied:
        raise SettingRefused(
            SETTING_LOCKED,
            f"a session cannot set {run_sandbox.WRITE_KEY}: a permission rule denies agents "
            f"{denied}. Leave the folder out, or change the rule in CLIO",
            key=run_sandbox.WRITE_KEY,
            folder=denied,
        )


def refused_envelope(exc: SettingRefused) -> dict[str, Any]:
    """The body for a refused setting: its typed reason, and the key at fault."""

    return ErrorEnvelope(
        error=ErrorInfo(error=exc.code, message=str(exc), details=exc.details, recoverable=True)
    ).model_dump(exclude_none=True)


def accept_inputs(app: Any, req: Any, metadata: dict[str, Any]) -> Accepted:
    """Check the request's ``inputs``, and put the plain values and the names of the rest in
    the session's metadata (in place). The secrets are in what it returns alone.

    Raises:
        InputsRefused: One cannot be used (:mod:`clio_agent.gact.session_inputs`).
    """

    accepted = accept(app, req.inputs)
    record(accepted, metadata)
    return accepted


def inputs_refused_envelope(exc: InputsRefused) -> dict[str, Any]:
    """The 422 body for refused ``inputs``."""

    error = ErrorInfo(error=exc.code, message=str(exc), details=exc.details, recoverable=True)
    return ErrorEnvelope(error=error).model_dump(exclude_none=True)


def flow_refused_envelope(exc: FlowRefused) -> dict[str, Any]:
    """The 422 body for a refused ``flow``: the same typed reason ``run_flow`` returns."""

    reason = str(exc.refusal.get("reason") or "flow_refused")
    return ErrorEnvelope(
        error=ErrorInfo(
            error=reason,
            message=str(exc),
            details={k: v for k, v in exc.refusal.items() if k not in {"accepted", "error"}},
            recoverable=True,
        )
    ).model_dump(exclude_none=True)


def _trust(app: Any, market: str, run: str) -> None:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import installed_changed  # noqa: PLC0415

    plugin_service(app).store.trust(market, reason=run_trust.REASON, run=run)
    installed_changed(app)


def _untrusted_market(app: Any, requested: str) -> str:
    """The installed, untrusted marketplace a ``marketplace/id`` agent ref names, or ''."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    market = requested.split("/", 1)[0] if "/" in requested else ""
    entry = plugin_service(app).store.marketplaces().get(market) if market else None
    return market if entry is not None and not entry.get("trusted") else ""


def _flow_plugin(
    app: Any, resolution: Any, flow_id: str, *, accepts: bool, run: str
) -> tuple[str, list[Trusted]]:
    """The plugin to add so the agent can run ``flow_id`` (``""``: it can already, or no
    plugin has it), and what was trusted for it."""

    from clio_agent.gact import authored_trust  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.plugin_authoring import (  # noqa: PLC0415
        installed_changed,
        outside_flows,
        untrusted_flow,
    )

    store = plugin_service(app).store
    resolved = {row["id"] for row in resolution.flows}
    if flow_id in resolved:
        return "", []
    outside = next((r for r in outside_flows(store, resolved) if r["flow"] == flow_id), None)
    if outside is not None:
        return outside["ref"], []
    found = untrusted_flow(store, flow_id)
    if found is None:
        return "", []  # flow_refusal names it as not resolved
    if not accepts:
        raise FlowRefused(
            {
                "reason": "flow_not_trusted",
                "error": f"flow {flow_id!r} is from the {found['plugin']} plugin, not trusted "
                "yet; trust it in Settings or with `clio-agent plugin trust`",
                "plugin": found["plugin"],
            }
        )
    authored_trust.trust_plugin(store, found, reason=run_trust.REASON, run=run)
    installed_changed(app)
    return found["ref"], [(found["plugin"], found["marketplace"])]


def prepare_run(
    app: Any,
    req: Any,
    metadata: dict[str, Any],
    requested: str,
    *,
    conversation_mode: str | None = None,
    run: str = "",
) -> PreparedRun:
    """Resolve the session's agent and flow and write the run metadata (in place).

    ``run`` names the run that what an unattended one trusts is held for
    (:func:`clio_agent.gact.run_trust.starting`).

    Raises:
        SessionAgentUnavailable: The agent (or the agent with the flow's plugin) does
            not resolve.
        FlowRefused: ``flow`` cannot start; carries ``run_flow``'s typed refusal.
        SettingRefused: The session's settings name a tool the agent does not have.
    """

    from clio_agent.flows.values import _plain  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_DELTA_KEY,
        AGENT_REF_KEY,
        FROM_SCRIPT_KEY,
        default_agent_ref,
        default_conversation_mode,
        plugin_service,
        prepare_session_agent,
    )
    from clio_agent.gact.flow_tools import flow_refusal  # noqa: PLC0415

    # Before a session there is nobody to put a question to: only ``accept`` trusts, and
    # without it the agent resolves as for a person, who is told what is not trusted.
    accepts = setting_in(metadata) is UnattendedTrust.accept
    trusted: list[Trusted] = []

    def trust_needed() -> None:
        ref = requested or str(metadata.get(AGENT_REF_KEY) or "") or default_agent_ref(app)
        mode = conversation_mode
        if mode is None:
            mode = default_conversation_mode(app)
        found = trust_for_run(app, ref, delta_of(metadata), mode, run=run, only_script=not accepts)
        trusted.extend(row for row in found if row not in trusted)

    if req.from_script or req.unattended:
        # It runs what its class names: the person's plugin files do not join it.
        metadata[FROM_SCRIPT_KEY] = True
    where = str(req.workspace_id or "")
    if req.unattended:
        if accepts and (market := _untrusted_market(app, requested)):
            _trust(app, market, run)
            trusted.append((market, market))
        trust_needed()
    elif req.from_script and requested.startswith(f"{SCRIPT_MARKETPLACE}/"):
        script_content.trust(
            plugin_service(app).store, requested.partition("/")[2], reason=run_trust.SCRIPT_REASON
        )
    resolution = prepare_session_agent(
        app, metadata, requested, conversation_mode=conversation_mode, workspace_id=where
    )
    from clio_agent.gact.plugin_join import join_set_up_plugins  # noqa: PLC0415

    # The plugins the person has set up join the new conversation (by its delta).
    resolution = join_set_up_plugins(
        app,
        metadata,
        requested,
        resolution,
        conversation_mode=conversation_mode,
        workspace_id=where,
    )
    if req.flow is not None:
        flow_plugin, trusted_for_it = _flow_plugin(
            app, resolution, req.flow.id, accepts=req.unattended and accepts, run=run
        )
        trusted += trusted_for_it
        if flow_plugin:
            delta = dict(metadata.get(AGENT_DELTA_KEY) or {})
            added = list(dict.fromkeys([*delta.get("add", []), flow_plugin]))
            metadata[AGENT_DELTA_KEY] = {"add": added, "remove": list(delta.get("remove", []))}
            if req.unattended:
                trust_needed()  # what the flow's plugin requires
            resolution = prepare_session_agent(
                app, metadata, requested, conversation_mode=conversation_mode, workspace_id=where
            )
        refusal = flow_refusal(resolution, req.flow.id, req.flow.options)
        if refusal is not None:
            raise FlowRefused(refusal)
        metadata["agent_flow"] = {"id": req.flow.id, "options": _plain(req.flow.options)}
    from clio_agent.gact.session_tool_names import refuse_unknown_tools  # noqa: PLC0415

    refuse_unknown_tools(app, metadata, resolution)
    if req.unattended:
        metadata[UNATTENDED_KEY] = True
        trusted += [row for row in brought_by_script(resolution) if row not in trusted]
    if limits := req.run_limits():
        metadata[RUN_LIMITS_KEY] = limits
    return PreparedRun(resolution, trusted)


def record_run_trust(app: Any, session_id: str, prepared: PreparedRun, run: str) -> None:
    """Record on the new session what was trusted for ``run`` while preparing it, and have
    the session hold it."""

    if prepared.trusted:
        run_trust.started(app, run, session_id)
    for plugin, market in prepared.trusted:
        record_trusted(app, session_id, plugin, marketplace=market)


__all__ = [
    "FlowRefused",
    "PreparedRun",
    "accept_inputs",
    "flow_refused_envelope",
    "inputs_refused_envelope",
    "prepare_run",
    "record_run_trust",
    "refuse_reserved_metadata",
    "refused_envelope",
    "store_settings",
]
