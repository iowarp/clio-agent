"""GACT ``/v1/health`` wire types (SPEC 3.4), re-exported by :mod:`clio_agent.gact.types`."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel


class IntegrationProgressComponent(BaseModel):
    """One component inside ``IntegrationProgress.components``."""

    status: Literal["pending", "preparing", "ready", "skipped"]
    label: str
    detail: Optional[str] = None
    updated_at: Optional[float] = None


class IntegrationProgress(BaseModel):
    """Background preparation progress for ``managed_packages`` while preparing."""

    phase: Optional[str] = None
    completed_count: Optional[int] = None
    total_count: Optional[int] = None
    components: Optional[dict[str, IntegrationProgressComponent]] = None
    started_at: Optional[float] = None


class Integration(BaseModel):
    """One subsystem row in ``/v1/health.integrations[]`` (v0.2 §3.4).

    ``name``/``status``/``detail`` are the v0.2 back-compat triple. The richer optional
    fields (#800) carry the :class:`clio_agent.runtime.status.IntegrationStatus` detail so
    the single doctor engine loses nothing on the wire. ``summary`` is one plain sentence
    saying what the row means for the person and ``next_action`` the step they take
    ("No action required." when none), defined once per row in
    :mod:`clio_agent.runtime.health_wording` and :mod:`clio_agent.runtime.health_remedies`,
    each with a stable key; a row the catalog does not cover has no ``next_action_key``. ``detail`` is the probe's own technical text
    (mechanism, ports, counts, and any engineer note), for a folded technical view.
    """

    name: str
    status: Literal["ready", "degraded", "unavailable"]
    detail: str = ""
    summary: Optional[str] = None
    # Stable message keys (``health.<row>.<id>``, ``health.no_action``, ``health.next.<id>``)
    # a client translates instead of matching the English text, and the typed values
    # (path, command, setting, provider, ...) the next step's text fills in.
    summary_key: Optional[str] = None
    config_source: Optional[str] = None
    next_action: Optional[str] = None
    next_action_key: Optional[str] = None
    next_action_params: Optional[dict[str, str]] = None
    endpoint: Optional[str] = None
    required: bool = True
    reason: Optional[str] = None  # typed row reason, e.g. clio_core_starting (additive)
    # Sandbox row only (None elsewhere): whether agent tools are OS-fenced now, whether the
    # user must acknowledge running without a fence, and the banner text when they must.
    active: Optional[bool] = None
    acknowledgement_required: Optional[bool] = None
    warning: Optional[str] = None
    # Stable message key of ``warning`` (sandbox row only; no params).
    warning_key: Optional[str] = None
    # Sandbox row only: each part that is weaker than it could be on this computer, with the
    # reason, the check that settled it and what that said (``runtime/sandbox_weaker.py``).
    weaker: Optional[list[dict[str, Any]]] = None
    # managed_packages row only, while background preparation is running (None elsewhere).
    progress: Optional[IntegrationProgress] = None


class HealthResponse(BaseModel):
    """GET /v1/health — SPEC §3.4 with v0.2 integration_health additions."""

    healthy: bool
    uptime_s: int
    overall_status: Optional[Literal["ready", "degraded", "unavailable"]] = None
    integrations: Optional[list[Integration]] = None
    # #772: whether the tool-runtime hooks (permission gate + tool observer) are installed.
    # ``False``: the install *failed* and tools would run ungated/unobserved, the worst silent
    # fallback, surfaced (``app.state.tool_hooks_install_error``, logged as
    # ``reason=tool_runtime_hooks_install_failed``). ``None``: not determined yet, deferred
    # agent init has not installed the hooks (or the agent failed: ``agent_init_error``).
    tool_hooks_installed: Optional[bool] = None
    # When each startup step ran, in seconds since the process started (gact/boot_timing.py):
    # ``steps`` (finished), ``running`` and ``marks`` such as ``serving`` and ``agent_ready``.
    boot: Optional[dict[str, Any]] = None
    # ``starting`` until the startup row (task runtime, marketplace, agent) is up, then ``ready``
    # (gact/boot_timing.readiness); ``failed`` once the task runtime's start failed, until CLIO
    # restarts. ``starting`` lists what is still coming up; ``failure`` says why it failed.
    readiness: Optional[Literal["starting", "ready", "failed"]] = None
    starting: Optional[list[str]] = None
    failure: Optional[dict[str, str]] = None
