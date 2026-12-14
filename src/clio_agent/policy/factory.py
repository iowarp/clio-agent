"""PolicyFactory: validates PolicyProfile, compiles PolicyEnvelope, and renders OS bundles."""

from __future__ import annotations

import json
import plistlib
from datetime import datetime, timezone
from typing import Any

import yaml
from clio_schemas.policy_profile import (
    AcademicDisclosurePolicy,
    AgenticProvenancePolicy,
    ArtifactProvenancePolicy,
    FlowceptStoreSettings,
    ModelGovernancePolicy,
    PolicyDeliverySource,
    PolicyEnvelope,
    PolicyProfile,
    PrivacyRedactionPolicy,
    ProvenancePolicy,
    SecurityGovernancePolicy,
    TelemetryPolicy,
    WorkspaceGovernancePolicy,
)

from clio_agent.policy.loader import canonical_policy_sha256
from clio_agent.runtime.report_redaction import compile_org_id_patterns


class PolicyCompilationError(ValueError):
    """Typed compilation error when a PolicyProfile violates semantic invariants."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _presets() -> list[PolicyProfile]:
    return [
        PolicyProfile(
            profile_id="personal-default",
            name="Personal Default",
            version="1.0.0",
            description=(
                "Individual researcher defaults: local native execution provenance, "
                "operational telemetry off, no locked settings."
            ),
            organization="Personal",
            provenance=ProvenancePolicy(
                agentic=AgenticProvenancePolicy(store="native", max_remote_tier="metadata"),
                artifacts=ArtifactProvenancePolicy(provider="native", max_remote_tier="redacted"),
            ),
            telemetry=TelemetryPolicy(enabled=False, max_tier="metadata"),
        ),
        PolicyProfile(
            profile_id="iit-university-pilot",
            name="IIT University Pilot",
            version="1.0.0",
            description=(
                "Campus research pilot: local native provenance, pseudonymous cohort "
                "operational telemetry, IIT campus ID redaction, required OS sandbox, "
                "and academic AI disclosure footer."
            ),
            organization="Illinois Institute of Technology",
            contact_email="security@iit.edu",
            reason="Managed by Illinois Tech Research Computing pilot policy",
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
                signals=["metrics", "traces", "logs"],
                allow_external_collectors=False,
                max_tier="metadata",
                identity_mode="pseudonymous_cohort",
                org_unit="iit-pilot",
            ),
            models=ModelGovernancePolicy(
                require_approved_providers=True,
                allowed_providers=["copilot", "alcf", "anthropic", "openai"],
            ),
            privacy=PrivacyRedactionPolicy(org_id_patterns=[r"\bA\d{8}\b"]),
            security=SecurityGovernancePolicy(sandbox_required=True, hooks_managed_only=False),
            academic=AcademicDisclosurePolicy(disclosure_footer=True),
        ),
        PolicyProfile(
            profile_id="national-lab-restricted",
            name="National Lab Restricted",
            version="1.0.0",
            description=(
                "DOE / national lab posture: Flowcept institutional provenance capped at "
                "metadata tier, OTel metrics+logs only (no duplicate step spans), required "
                "workspace classification, OS sandbox, and managed-only hooks."
            ),
            organization="National Laboratory",
            contact_email="cybersecurity@lab.gov",
            reason="Enforced by National Lab scientific computing policy",
            provenance=ProvenancePolicy(
                agentic=AgenticProvenancePolicy(
                    store="flowcept",
                    max_remote_tier="metadata",
                    allow_dev_factory=False,
                    flowcept=FlowceptStoreSettings(privacy_tier="metadata", spool_max_mb=256),
                ),
                artifacts=ArtifactProvenancePolicy(provider="cmf", max_remote_tier="redacted"),
            ),
            telemetry=TelemetryPolicy(
                enabled=True,
                signals=["metrics", "logs"],
                allow_external_collectors=False,
                max_tier="metadata",
                identity_mode="attributed",
                org_unit="hpc-division",
            ),
            models=ModelGovernancePolicy(
                require_approved_providers=True,
                allowed_providers=["alcf", "ollama", "lmstudio"],
            ),
            workspace=WorkspaceGovernancePolicy(
                require_data_classification=True,
                default_classification="restricted_research",
            ),
            security=SecurityGovernancePolicy(sandbox_required=True, hooks_managed_only=True),
        ),
        PolicyProfile(
            profile_id="enterprise-regulated",
            name="Enterprise Regulated",
            version="1.0.0",
            description=(
                "Enterprise governed deployment: local native provenance with remote "
                "metadata ceiling, attributed institutional telemetry to internal Hub, "
                "approved model providers only, required sandbox and workspace classification."
            ),
            organization="Enterprise IT",
            contact_email="ai-governance@company.example",
            reason="Locked by Enterprise AI Governance policy",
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
                signals=["metrics", "traces", "logs"],
                allow_external_collectors=False,
                max_tier="metadata",
                identity_mode="attributed",
            ),
            models=ModelGovernancePolicy(
                require_approved_providers=True,
                allowed_providers=["copilot", "openai", "anthropic"],
            ),
            workspace=WorkspaceGovernancePolicy(
                require_data_classification=True,
                default_classification="confidential",
            ),
            security=SecurityGovernancePolicy(sandbox_required=True, hooks_managed_only=True),
        ),
    ]


def list_policy_presets() -> list[PolicyProfile]:
    """Return the 4 shipped institutional policy profile presets."""
    return _presets()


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
        if profile.privacy.org_id_patterns:
            compiled = compile_org_id_patterns(profile.privacy.org_id_patterns)
            if len(compiled) != len(profile.privacy.org_id_patterns):
                raise PolicyCompilationError(
                    "invalid_org_id_pattern",
                    "One or more privacy.org_id_patterns failed regex validation "
                    "(invalid syntax or exceeded 200-char limit).",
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
        is_personal = profile.profile_id == "personal-default"
        locked: dict[str, Any] = {}
        defaults: dict[str, Any] = {}
        lock_reasons: dict[str, str] = {}

        base_reason = (
            profile.reason
            or f"Locked by {profile.organization or profile.name} ({profile.profile_id})"
        )

        if not is_personal:
            locked["provenance.agentic.store"] = profile.provenance.agentic.store
            locked["provenance.agentic.max_remote_tier"] = (
                profile.provenance.agentic.max_remote_tier
            )
            locked["provenance.agentic.allow_dev_factory"] = False
            locked["provenance.artifacts.provider"] = profile.provenance.artifacts.provider
            locked["provenance.artifacts.max_remote_tier"] = (
                profile.provenance.artifacts.max_remote_tier
            )
            locked["telemetry.enabled"] = profile.telemetry.enabled
            locked["telemetry.max_tier"] = profile.telemetry.max_tier
            locked["telemetry.signals"] = list(profile.telemetry.signals)
            locked["telemetry.allow_external_collectors"] = (
                profile.telemetry.allow_external_collectors
            )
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
            if profile.models.require_approved_providers:
                locked["models.require_approved_providers"] = True
                locked["models.allowed_providers"] = list(profile.models.allowed_providers)
            if profile.workspace.require_data_classification:
                locked["workspace.require_data_classification"] = True
            if profile.privacy.org_id_patterns:
                locked["privacy.org_id_patterns"] = list(profile.privacy.org_id_patterns)
            if profile.academic.disclosure_footer:
                defaults["academic.disclosure_footer"] = True
        else:
            ss = profile.security.secret_storage
            defaults["provenance.agentic.store"] = profile.provenance.agentic.store
            defaults["provenance.artifacts.provider"] = profile.provenance.artifacts.provider
            defaults["telemetry.enabled"] = profile.telemetry.enabled
            defaults["secrets.mode"] = ss.mode
            defaults["secrets.forbid_plaintext_file_fallback"] = ss.forbid_plaintext_file_fallback
            defaults["secrets.allow_env_credential_seeding"] = ss.allow_env_credential_seeding
            defaults["secrets.require_revoke_on_signout"] = ss.require_revoke_on_signout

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
    "list_policy_presets",
]
