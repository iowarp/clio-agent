"""PolicyFactory: validates PolicyProfile, compiles PolicyEnvelope, and renders OS bundles."""

from __future__ import annotations

import json
import plistlib
from datetime import datetime, timezone
from typing import Any

import yaml
from clio_schemas.policy_profile import (
    AgenticProvenancePolicy,
    ArtifactProvenancePolicy,
    ModelGovernancePolicy,
    PolicyDeliverySource,
    PolicyEnvelope,
    PolicyProfile,
    ProvenancePolicy,
    SecurityGovernancePolicy,
    TelemetryPolicy,
    WorkspaceGovernancePolicy,
)

from clio_agent.policy.loader import canonical_policy_sha256


class PolicyCompilationError(ValueError):
    """Typed compilation error when a PolicyProfile violates semantic invariants."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def organization_policy_template() -> PolicyProfile:
    """Return the single Organization starting template for managed policies."""
    return PolicyProfile(
        profile_id="organization",
        name="Organization",
        version="1.0.0",
        description=(
            "Starting template for a managed organization: activity stays on each computer "
            "by default, pseudonymous usage telemetry is enabled (add your collector URL), "
            "approved model providers are configurable, and the OS sandbox is required."
        ),
        organization="Organization",
        contact_email="security@organization.example",
        reason="Managed by organization policy",
        provenance=ProvenancePolicy(
            agentic=AgenticProvenancePolicy(
                store="native",
                max_remote_tier="metadata",
                allow_dev_factory=False,
            ),
            artifacts=ArtifactProvenancePolicy(provider="native", max_remote_tier="redacted"),
        ),
        telemetry=TelemetryPolicy(
            enabled=True,
            collector_url="",
            signals=["metrics", "traces", "logs"],
            allow_external_collectors=False,
            max_tier="metadata",
            identity_mode="pseudonymous_cohort",
        ),
        models=ModelGovernancePolicy(
            require_approved_providers=True,
            allowed_providers=["copilot", "openai", "anthropic"],
        ),
        workspace=WorkspaceGovernancePolicy(
            require_data_classification=False,
        ),
        security=SecurityGovernancePolicy(
            sandbox_required=True,
            hooks_managed_only=False,
        ),
    )


class PolicyFactory:
    """Compiles a declarative ``PolicyProfile`` into a verified envelope and OS artifacts."""

    @classmethod
    def validate_profile(cls, profile: PolicyProfile) -> None:
        """Validate semantic invariants that go beyond Pydantic field types."""
        # PolicyProfile.models.allowed_providers allows [] at schema level;
        # PolicyFactory.compile() MUST reject an empty list when approved providers
        # are required.
        if profile.models.require_approved_providers and not profile.models.allowed_providers:
            raise PolicyCompilationError(
                "empty_allowed_providers",
                "models.allowed_providers must be non-empty when "
                "models.require_approved_providers is true.",
            )
        if profile.models.allowed_providers and any(
            not p.strip() for p in profile.models.allowed_providers
        ):
            raise PolicyCompilationError(
                "invalid_allowed_provider",
                "models.allowed_providers cannot contain blank provider identifiers.",
            )

    @classmethod
    def compile(
        cls,
        profile: PolicyProfile,
        *,
        source: PolicyDeliverySource = "bundle",
    ) -> PolicyEnvelope:
        """Compile ``profile`` into a signed-ready ``PolicyEnvelope`` with locked keys."""
        cls.validate_profile(profile)
        locked: dict[str, Any] = {}
        defaults: dict[str, Any] = {}
        lock_reasons: dict[str, str] = {}

        base_reason = (
            profile.reason
            or f"Locked by {profile.organization or profile.name} ({profile.profile_id})"
        )

        locked["provenance.agentic.store"] = profile.provenance.agentic.store
        locked["provenance.agentic.max_remote_tier"] = profile.provenance.agentic.max_remote_tier
        locked["provenance.agentic.allow_dev_factory"] = False
        locked["provenance.artifacts.provider"] = profile.provenance.artifacts.provider
        locked["provenance.artifacts.max_remote_tier"] = (
            profile.provenance.artifacts.max_remote_tier
        )
        locked["telemetry.enabled"] = profile.telemetry.enabled
        locked["telemetry.max_tier"] = profile.telemetry.max_tier
        locked["telemetry.signals"] = list(profile.telemetry.signals)
        locked["telemetry.allow_external_collectors"] = profile.telemetry.allow_external_collectors
        locked["telemetry.identity_mode"] = profile.telemetry.identity_mode
        if profile.telemetry.collector_url:
            locked["telemetry.collector_url"] = profile.telemetry.collector_url
        if profile.telemetry.org_unit:
            locked["telemetry.org_unit"] = profile.telemetry.org_unit
        if profile.security.sandbox_required:
            locked["sandbox.enabled"] = True
            lock_reasons["sandbox.enabled"] = f"{base_reason}: OS sandbox is mandatory."
        if profile.security.hooks_managed_only:
            locked["hooks.allow_managed_only"] = True
        ss = profile.security.secret_storage
        if ss.mode != "os_preferred" or ss.forbid_plaintext_file_fallback:
            effective_mode = "os_required" if ss.mode == "os_required" else "encrypted_or_os"
            locked["secrets.mode"] = effective_mode
            lock_reasons["secrets.mode"] = (
                f"{base_reason}: secret storage mode is locked to {effective_mode}."
            )
        else:
            defaults["secrets.mode"] = ss.mode
        if ss.forbid_plaintext_file_fallback:
            locked["secrets.forbid_plaintext_file_fallback"] = True
            lock_reasons["secrets.forbid_plaintext_file_fallback"] = (
                f"{base_reason}: unencrypted file secret fallback is forbidden."
            )
        if not ss.allow_env_credential_seeding:
            locked["secrets.allow_env_credential_seeding"] = False
            lock_reasons["secrets.allow_env_credential_seeding"] = (
                f"{base_reason}: environment credential seeding is disabled."
            )
        if ss.require_revoke_on_signout:
            defaults["secrets.require_revoke_on_signout"] = True
        if not ss.allow_remote_grant_forwarding:
            locked["secrets.allow_remote_grant_forwarding"] = False
            lock_reasons["secrets.allow_remote_grant_forwarding"] = (
                f"{base_reason}: remote credential grant forwarding is disabled."
            )
        default_locations = ["in_process_local", "laptop_relay", "org_hub"]
        if list(ss.allowed_issuer_locations) != default_locations:
            locked["secrets.allowed_issuer_locations"] = list(ss.allowed_issuer_locations)
            lock_reasons["secrets.allowed_issuer_locations"] = (
                f"{base_reason}: allowed Grant Issuer locations are restricted."
            )
        if ss.max_remote_grant_ttl_s is not None:
            locked["secrets.max_remote_grant_ttl_s"] = int(ss.max_remote_grant_ttl_s)
            lock_reasons["secrets.max_remote_grant_ttl_s"] = (
                f"{base_reason}: remote grant lifetime is capped at "
                f"{int(ss.max_remote_grant_ttl_s)}s."
            )
        if profile.models.require_approved_providers:
            locked["models.require_approved_providers"] = True
            locked["models.allowed_providers"] = list(profile.models.allowed_providers)
        if profile.workspace.require_data_classification:
            locked["workspace.require_data_classification"] = True
        if profile.academic.disclosure_footer:
            defaults["academic.disclosure_footer"] = True

        defaults["provenance.agentic.native.max_segment_mb"] = (
            profile.provenance.agentic.native.max_segment_mb
        )
        defaults["provenance.agentic.native.max_total_mb"] = (
            profile.provenance.agentic.native.max_total_mb
        )
        defaults["provenance.agentic.native.retention_days"] = (
            profile.provenance.agentic.native.retention_days
        )
        defaults["provenance.agentic.flowcept.spool_max_mb"] = (
            profile.provenance.agentic.flowcept.spool_max_mb
        )
        defaults["telemetry.spool.max_mb"] = profile.telemetry.spool.max_mb
        defaults["telemetry.spool.max_age_days"] = profile.telemetry.spool.max_age_days

        for key in locked:
            lock_reasons.setdefault(key, base_reason)

        sha = canonical_policy_sha256(profile, locked, defaults)
        return PolicyEnvelope(
            profile=profile,
            source=source,
            issued_at=_now_iso(),
            sha256=sha,
            locked=locked,
            defaults=defaults,
            lock_reasons=lock_reasons,
        )

    @classmethod
    def compile_bundle(cls, profile: PolicyProfile) -> dict[str, Any]:
        """Compile ``profile`` into canonical envelope + Windows/macOS/Linux/Hub artifacts."""
        envelope = cls.compile(profile, source="bundle")
        envelope_dict = envelope.model_dump(mode="json")
        hub_json = json.dumps(envelope_dict, indent=2, sort_keys=True)
        linux_yaml = yaml.safe_dump(envelope_dict, sort_keys=True)

        escaped_json = (
            json.dumps(envelope_dict, sort_keys=True).replace("\\", "\\\\").replace('"', '\\"')
        )
        windows_reg = "\r\n".join(
            [
                "Windows Registry Editor Version 5.00",
                "",
                r"[HKEY_LOCAL_MACHINE\SOFTWARE\Policies\IOWarp\CLIO]",
                f'"PolicyJson"="{escaped_json}"',
                "",
            ]
        )

        mobileconfig_obj = {
            "PayloadType": "Configuration",
            "PayloadVersion": 1,
            "PayloadIdentifier": f"ai.iowarp.clio.policy.{profile.profile_id}",
            "PayloadUUID": f"clio-policy-{envelope.sha256[:16]}",
            "PayloadDisplayName": f"CLIO Policy — {profile.name}",
            "PayloadOrganization": profile.organization or "IOWarp CLIO",
            "PayloadContent": [
                {
                    "PayloadType": "ai.iowarp.clio",
                    "PayloadVersion": 1,
                    "PayloadIdentifier": f"ai.iowarp.clio.settings.{profile.profile_id}",
                    "PayloadUUID": f"clio-settings-{envelope.sha256[:16]}",
                    "PayloadDisplayName": profile.name,
                    "PolicyJson": json.dumps(envelope_dict, sort_keys=True),
                }
            ],
        }
        macos_mobileconfig = plistlib.dumps(mobileconfig_obj, fmt=plistlib.FMT_XML).decode("utf-8")

        human_summary = [
            f"Profile: {profile.name} ({profile.profile_id} v{profile.version})",
            f"Execution provenance store: {profile.provenance.agentic.store} "
            f"(remote cap: {profile.provenance.agentic.max_remote_tier})",
            f"Artifact provenance provider: {profile.provenance.artifacts.provider} "
            f"(remote cap: {profile.provenance.artifacts.max_remote_tier})",
            f"Operational OTel telemetry: {'enabled' if profile.telemetry.enabled else 'disabled'} "
            f"(hard ceiling: {profile.telemetry.max_tier}; content never leaves the machine)",
            f"Locked settings: {len(envelope.locked)} keys",
        ]
        if profile.models.require_approved_providers:
            human_summary.append(
                f"Approved model providers: {', '.join(profile.models.allowed_providers)}"
            )
        if profile.security.sandbox_required:
            human_summary.append("OS write sandbox: mandatory (cannot be disabled)")

        return {
            "envelope": envelope_dict,
            "artifacts": {
                "hub_json": hub_json,
                "linux_yaml": linux_yaml,
                "windows_reg": windows_reg,
                "macos_mobileconfig": macos_mobileconfig,
            },
            "human_summary": human_summary,
        }


__all__ = [
    "PolicyCompilationError",
    "PolicyFactory",
    "organization_policy_template",
]
