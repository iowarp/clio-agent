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


def managed_policy_rows() -> list[Any]:
    """The row of this computer's managed policy, or none when nothing about one is to say."""
    from clio_agent.policy.administrators_hooks import KEY  # noqa: PLC0415
    from clio_agent.policy.administrators_hooks import (  # noqa: PLC0415
        VARIABLE as HOOKS_VARIABLE,
    )
    from clio_agent.policy.loader import (  # noqa: PLC0415
        POLICY_REFUSED,
        active_managed_policy,
        active_managed_policy_source_path,
        managed_policy_notices,
        policy_remedy,
    )
    from clio_agent.policy.sources import VARIABLE, PolicyNoticeReason  # noqa: PLC0415
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415

    envelope, notices = active_managed_policy(), managed_policy_notices()
    if envelope is None and not notices:
        return []
    # What matters most first: its sentence is the one the health row shows.
    remedies = {
        PolicyNoticeReason.policy_not_loaded: policy_remedy(),
        PolicyNoticeReason.variable_ignored: f"Start CLIO without {VARIABLE}.",
        PolicyNoticeReason.earlier_sign_ins_need_store: (
            "Ask whoever manages this computer for a system credential store."
        ),
        PolicyNoticeReason.earlier_sign_ins_need_unlock: (
            "Unlock the encrypted vault with `clio-agent auth unlock` or in Settings, Security."
        ),
        PolicyNoticeReason.earlier_sign_ins_not_moved: (
            "Sign in again, then delete the folders entries and named of the vault."
        ),
        PolicyNoticeReason.policy_changeable: (
            "Let only an administrator write the policy file and its folder."
        ),
        PolicyNoticeReason.setting_ignored: (
            f"Remove {KEY} from your config.yaml and start CLIO without {HOOKS_VARIABLE}."
        ),
        PolicyNoticeReason.policy_ignored: "Ask whoever manages this computer to keep one policy.",
    }
    reasons = [reason for reason in remedies if any(n.reason is reason for n in notices)]
    in_force = (
        f"A managed policy applies: {envelope.profile.name}."
        if envelope is not None
        else POLICY_REFUSED
        if PolicyNoticeReason.policy_not_loaded in reasons
        else "No managed policy applies."
    )
    unread = PolicyNoticeReason.policy_not_loaded in reasons
    state = IntegrationState.DEGRADED if notices else IntegrationState.READY
    return [
        IntegrationStatus(
            name="managed_policy",
            state=IntegrationState.MISCONFIGURED if unread else state,
            summary=" ".join([in_force, *(notice.message for notice in notices)]),
            config_source=active_managed_policy_source_path() or "clio_agent.policy",
            next_action=" ".join(remedies[reason] for reason in reasons) or "No action required.",
            details={
                "reason": reasons[0].value if reasons else "",
                "notices": [notice.to_wire() for notice in notices],
            },
            required=False,
        )
    ]


def optional_rows() -> list[Any]:
    """The optional pieces' rows, and the managed policy's when there is one to report."""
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
        *managed_policy_rows(),
    ]
