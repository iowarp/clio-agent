"""The doctor's rows for optional pieces: each reports and none is required.

Gathered here so the runtime probe lists them in one entry
(:meth:`clio_agent.runtime.status.RuntimeProbe.collect`).
"""

from __future__ import annotations

from typing import Any, Literal


def _runtime_health_posture(posture: Any) -> Literal["healthy", "degraded", "error"]:
    if posture.active_backend == "policy_blocked":
        return "error"
    if posture.active_backend == "os_keyring":
        return "healthy"
    if posture.active_backend == "encrypted_file":
        return "healthy" if not posture.locked else "degraded"
    return "degraded"


def probe_secret_store() -> Any:
    """Report the active ``Vault`` backend posture for ``clio doctor`` and ``/v1/health``."""
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415
    from clio_agent.vault import get_vault  # noqa: PLC0415

    try:
        posture = get_vault().posture()
    except Exception as exc:  # noqa: BLE001
        return IntegrationStatus(
            name="secret_store",
            state=IntegrationState.UNAVAILABLE,
            summary=f"Secret store probe failed: {exc}",
            config_source="clio_agent.vault",
            next_action="Run `clio doctor` and verify secret storage policy settings.",
            details={"reason": "probe_error", "error": str(exc)},
            required=False,
        )

    health = _runtime_health_posture(posture)
    details = {
        "active_backend": posture.active_backend,
        "store_label": posture.store_label,
        "policy_mode": posture.policy_mode,
        "policy_locked": posture.policy_locked,
        "locked": posture.locked,
        "home_scope": posture.home_scope,
        "host_reason": posture.host_reason,
        "runtime_posture": health,
    }
    if posture.active_backend == "policy_blocked":
        return IntegrationStatus(
            name="secret_store",
            state=IntegrationState.MISCONFIGURED,
            summary=(
                f"Secret storage is policy-blocked ({posture.policy_mode}): "
                f"{posture.host_reason or 'no compliant backend available'}."
            ),
            config_source=f"policy:{posture.policy_mode}",
            next_action=(
                "Enable an OS keyring backend or adjust managed security.secret_storage.mode "
                "to encrypted_or_os on headless hosts."
            ),
            details=details,
            required=False,
        )
    if health == "degraded":
        summary = f"Secret store using {posture.active_backend} ({posture.store_label or 'locked'})"
        action = (
            "Unlock the encrypted vault (`clio auth unlock` or CLIO_SECRET_PASSPHRASE)."
            if posture.active_backend == "encrypted_file" and posture.locked
            else "Configure an OS keyring or encrypted_or_os vault for stronger at-rest protection."
        )
        return IntegrationStatus(
            name="secret_store",
            state=IntegrationState.DEGRADED,
            summary=summary,
            config_source=f"policy:{posture.policy_mode}",
            next_action=action,
            details=details,
            required=False,
        )
    return IntegrationStatus(
        name="secret_store",
        state=IntegrationState.READY,
        summary=(
            f"Secret store ready via {posture.active_backend} "
            f"({posture.store_label or posture.home_scope})."
        ),
        config_source=f"policy:{posture.policy_mode}",
        next_action="No action required.",
        details=details,
        required=False,
    )


def optional_rows() -> list[Any]:
    """The compaction prompt, certificates, browser, ripgrep, fenced-ssh and secret_store rows."""
    from clio_agent.compaction_prompt import probe_compaction_prompt  # noqa: PLC0415
    from clio_agent.gact.browser.install import probe_browser  # noqa: PLC0415
    from clio_agent.runtime.certificates import probe_certificates  # noqa: PLC0415
    from clio_agent.runtime.fence_ssh import probe_fence_ssh  # noqa: PLC0415
    from clio_agent.runtime.ripgrep import probe_ripgrep  # noqa: PLC0415

    return [
        probe_compaction_prompt(),
        probe_certificates(),
        probe_browser(),
        probe_ripgrep(),
        probe_fence_ssh(),
        probe_secret_store(),
    ]
