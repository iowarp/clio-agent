"""Projection helpers for the GACT health route."""

from __future__ import annotations

from typing import Any, Literal

from clio_agent.gact.providers.boot_selection import LM_PROVIDER_UNCONFIGURED
from clio_agent.gact.types import (
    Integration,
    IntegrationProgress,
    IntegrationProgressComponent,
)
from clio_agent.policy.model_providers import ProviderNotAllowed
from clio_agent.runtime import health_wording
from clio_agent.runtime.status import (
    IntegrationState,
    IntegrationStatus,
    RuntimeReport,
)

_PROBE_STATE_TO_WIRE: dict[str, Literal["ready", "degraded", "unavailable"]] = {
    IntegrationState.READY.value: "ready",
    IntegrationState.SKIPPED.value: "ready",
    IntegrationState.DEGRADED.value: "degraded",
    IntegrationState.MISCONFIGURED.value: "degraded",
    IntegrationState.UNAVAILABLE.value: "unavailable",
}


def integration_to_wire(item: IntegrationStatus) -> Integration:
    """Project one runtime probe to the health wire without losing detail."""

    active: bool | None = None
    acknowledgement_required: bool | None = None
    warning: str | None = None
    warning_key: str | None = None
    weaker: list[dict[str, Any]] | None = None
    if item.name == "sandbox":
        from clio_agent.runtime.sandbox_doctor import sandbox_acknowledgement  # noqa: PLC0415

        verdict = sandbox_acknowledgement(item)
        active = bool(verdict["active"])
        acknowledgement_required = bool(verdict["acknowledgement_required"])
        warning = verdict["warning"]
        warning_key = verdict["warning_key"]
        weaker = verdict["weaker"]
    step = health_wording.next_step(item)
    return Integration(
        active=active,
        acknowledgement_required=acknowledgement_required,
        warning=warning,
        warning_key=warning_key,
        weaker=weaker,
        name=item.name,
        status=_PROBE_STATE_TO_WIRE.get(item.state.value, "degraded"),
        detail=health_wording.technical_detail(item),
        summary=health_wording.plain_summary(item),
        summary_key=health_wording.summary_key(item),
        config_source=item.config_source or None,
        next_action=step.text,
        next_action_key=step.key,
        next_action_params=dict(step.params) if step.params else None,
        endpoint=item.endpoint,
        required=item.required,
        reason=_row_reason(item),
        progress=_row_progress(item),
    )


def _row_reason(item: IntegrationStatus) -> str | None:
    """The row's typed ``details["reason"]`` for the wire, when the probe set one."""

    reason = (item.details or {}).get("reason")
    return str(reason) if reason else None


_COMPONENT_STATUSES = frozenset({"pending", "preparing", "ready", "skipped"})


def _row_progress(item: IntegrationStatus) -> IntegrationProgress | None:
    """Typed preparation progress for ``managed_packages`` while preparing, else ``None``."""

    if item.name != "managed_packages":
        return None
    details = item.details or {}
    if details.get("state") != "preparing":
        return None
    raw_components = details.get("components")
    components: dict[str, IntegrationProgressComponent] | None = None
    if isinstance(raw_components, dict):
        parsed: dict[str, IntegrationProgressComponent] = {}
        for key, entry in raw_components.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            status = entry.get("status")
            if status not in _COMPONENT_STATUSES:
                continue
            updated = entry.get("updated_at")
            parsed[key] = IntegrationProgressComponent(
                status=status,
                label=str(entry.get("label") or key),
                detail=str(entry["detail"]) if entry.get("detail") is not None else None,
                updated_at=float(updated) if isinstance(updated, (int, float)) else None,
            )
        if parsed:
            components = parsed
    completed = details.get("completed_count")
    total = details.get("total_count")
    started = details.get("started_at")
    phase = details.get("phase")
    return IntegrationProgress(
        phase=str(phase) if phase else None,
        completed_count=completed if isinstance(completed, int) else None,
        total_count=total if isinstance(total, int) else None,
        components=components,
        started_at=float(started) if isinstance(started, (int, float)) else None,
    )


def refused_provider_report(
    report: RuntimeReport, refusal: ProviderNotAllowed | None
) -> RuntimeReport:
    """Report a server model whose provider the policy does not allow as such.

    The provider may answer its probe; no turn runs on it, so the row never reads ready.
    """

    if refusal is None:
        return report
    row = IntegrationStatus(
        name="lm_provider",
        state=IntegrationState.MISCONFIGURED,
        summary=str(refusal),
        config_source="policy:models.allowed_providers",
        next_action="Choose a model of an allowed provider.",
        details=refusal.details(),
        required=True,
    )
    return RuntimeReport(
        integrations=[row if item.name == "lm_provider" else item for item in report.integrations]
    )


def unconfigured_provider_report(
    report: RuntimeReport, *, provider_configured: bool
) -> RuntimeReport:
    """Report an unselected LM provider as ``unconfigured`` -- a setup choice, not an outage.

    Until the user picks a provider (``PUT /v1/providers/lm``, the config file, or
    ``CLIO_LM_PROVIDER`` -- never the committed ``lm_studio`` default), the probe
    engine's default-LM-Studio row says nothing true about this server: a headless
    remote host has no LM Studio by design. The row becomes SKIPPED (wire ``ready``,
    not required) with the typed reason ``lm_provider_unconfigured``.
    """

    if provider_configured:
        return report
    integrations = [
        IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.SKIPPED,
            summary="Choose a language model when starting a session.",
            config_source="session:model-selection",
            next_action="Select a provider and model in the message composer.",
            details={"reason": LM_PROVIDER_UNCONFIGURED},
            required=False,
        )
        if item.name == "lm_provider"
        else item
        for item in report.integrations
    ]
    return RuntimeReport(integrations=integrations)
