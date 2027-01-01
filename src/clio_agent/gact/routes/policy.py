"""HTTP routes for organizational policy inspection, compilation, and wire preview."""

from __future__ import annotations

from typing import Any, Literal

from clio_schemas.policy_profile import PolicyProfile
from clio_schemas.telemetry import WirePreviewComparison
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from clio_agent import conf
from clio_agent.gact.provenance.tiers import (
    ProjectedMetadataEvent,
    effective_tier,
    project_event_for_tier,
)
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.policy.factory import (
    PolicyCompilationError,
    PolicyFactory,
    organization_policy_template,
)
from clio_agent.policy.loader import (
    active_managed_policy,
    active_managed_policy_source_path,
    lock_reason,
    locked_keys,
    managed_defaults,
    managed_policy_notices,
    recent_policy_violations,
    reload_managed_policy,
)
from clio_agent.policy.model_providers import ALLOWED_KEY, REQUIRE_KEY, provider_rule
from clio_agent.provenance_config import configured_agentic_store
from clio_agent.runtime.report_redaction import Redactor

_GOVERNANCE_KEYS: tuple[tuple[str, str, Any], ...] = (
    ("provenance.agentic.store", "CLIO_PROVENANCE_AGENTIC_STORE", "native"),
    ("provenance.agentic.max_remote_tier", "CLIO_PROVENANCE_MAX_REMOTE_TIER", "metadata"),
    ("provenance.agentic.allow_dev_factory", "CLIO_PROVENANCE_ALLOW_DEV_FACTORY", False),
    ("provenance.artifacts.provider", "CLIO_ARTIFACT_PROVENANCE_PROVIDER", "native"),
    (
        "provenance.artifacts.max_remote_tier",
        "CLIO_ARTIFACT_PROVENANCE_MAX_REMOTE_TIER",
        "redacted",
    ),
    ("telemetry.enabled", "CLIO_TELEMETRY_ENABLED", False),
    ("telemetry.max_tier", "CLIO_TELEMETRY_MAX_TIER", "metadata"),
    ("telemetry.collector_url", "CLIO_TELEMETRY_COLLECTOR_URL", ""),
    ("telemetry.identity_mode", "CLIO_TELEMETRY_IDENTITY_MODE", "anonymous"),
    ("telemetry.org_unit", "CLIO_TELEMETRY_ORG_UNIT", ""),
    ("sandbox.enabled", "CLIO_SANDBOX_ENABLED", True),
    ("hooks.allow_managed_only", "CLIO_HOOKS_ALLOW_MANAGED_ONLY", False),
    ("secrets.mode", "CLIO_SECRETS_MODE", "os_preferred"),
    (
        "secrets.forbid_plaintext_file_fallback",
        "CLIO_SECRETS_FORBID_PLAINTEXT_FILE_FALLBACK",
        False,
    ),
    ("secrets.allow_env_credential_seeding", "CLIO_SECRETS_ALLOW_ENV_CREDENTIAL_SEEDING", True),
    ("secrets.require_revoke_on_signout", "CLIO_SECRETS_REQUIRE_REVOKE_ON_SIGNOUT", True),
    ("models.require_approved_providers", "CLIO_MODELS_REQUIRE_APPROVED_PROVIDERS", False),
    ("models.allowed_providers", "CLIO_MODELS_ALLOWED_PROVIDERS", []),
    ("workspace.require_data_classification", "CLIO_WORKSPACE_REQUIRE_DATA_CLASSIFICATION", False),
)


class _WirePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    event_type: str = Field(default="lm.call")
    session_id: str = Field(default="sess_preview_001")
    workspace_id: str = Field(default="ws_preview")
    turn_id: str = Field(default="turn_preview_001")
    status: str = Field(default="completed")
    summary: str = Field(default="Inspecting /home/alice/project/secret.h5 for alice@example.org")
    payload: dict[str, Any] = Field(
        default_factory=lambda: {
            "provider_id": "copilot",
            "model_id": "gpt-6.2-sol",
            "duration_ms": 842.5,
            "input_tokens": 1200,
            "output_tokens": 350,
            "cache_read_tokens": 600,
            "estimated_cost_usd": 0.014,
            "prompt": "Analyze C:\\Users\\alice\\data\\report.csv with key sk-1234567890abcdef1234567890",
            "result": "Contact alice@example.org or call 555-555-0199; host 10.20.30.40?token=xyz",
            "tool_name": "read_file",
        }
    )


def register_policy_routes(app: FastAPI) -> None:
    """Register ``/v1/policy/*`` governance, template, compiler, and wire-preview routes."""

    @app.get("/v1/policy/effective")
    async def get_effective_policy(reload: bool = False) -> dict[str, Any]:
        if reload:
            reload_managed_policy()
            conf.reload()
            try:
                from clio_agent.telemetry.exporter import get_telemetry_service  # noqa: PLC0415

                get_telemetry_service().record_secret_store_health()
            except Exception:  # noqa: BLE001
                pass
        envelope = active_managed_policy()
        store = conf.store()
        effective: dict[str, dict[str, Any]] = {}
        rule = provider_rule()
        for key, env_var, default_val in _GOVERNANCE_KEYS:
            value = store.resolve(key, env=env_var, default=default_val)
            source = store.source(key, env=env_var)
            reason = lock_reason(key)
            effective[key] = {
                "value": value,
                "source": source,
                "locked": source == "managed",
                "reason": reason or None,
            }
        # What is enforced, so that the page and the refusals never disagree.
        effective[REQUIRE_KEY]["value"] = rule.required
        effective[ALLOWED_KEY]["value"] = list(rule.allowed)
        return {
            "managed": envelope is not None,
            "source_path": active_managed_policy_source_path() or None,
            "envelope": envelope.model_dump(mode="json") if envelope is not None else None,
            "locked": locked_keys(),
            "defaults": managed_defaults(),
            "effective": effective,
            "violations": recent_policy_violations(),
            "notices": [notice.to_wire() for notice in managed_policy_notices()],
        }

    @app.get("/v1/policy/template")
    async def get_policy_template() -> dict[str, Any]:
        template = organization_policy_template()
        return {
            "template": template.model_dump(mode="json"),
        }

    @app.post("/v1/policy/compile")
    async def compile_policy(body: dict[str, Any]) -> dict[str, Any]:
        try:
            profile = PolicyProfile.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_policy_profile", "errors": exc.errors()},
            ) from exc
        try:
            return PolicyFactory.compile_bundle(profile)
        except PolicyCompilationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": exc.code, "message": exc.message},
            ) from exc

    @app.post("/v1/policy/preview-wire")
    async def preview_wire(body: _WirePreviewRequest | None = None) -> dict[str, Any]:
        req = body or _WirePreviewRequest()
        event = SemanticEvent(
            event_type=req.event_type,
            session_id=req.session_id,
            trace_id=f"session:{req.session_id}",
            workspace_id=req.workspace_id,
            turn_id=req.turn_id,
            status=req.status,
            summary=req.summary,
            payload=dict(req.payload),
        )
        # Plane A effective tier
        active_store = configured_agentic_store()
        if active_store == "flowcept":
            max_remote = conf.resolve(
                "provenance.agentic.max_remote_tier",
                env="CLIO_PROVENANCE_MAX_REMOTE_TIER",
                default="metadata",
                cast=conf.as_str,
            )
            prov_tier = effective_tier(
                configured_tier="metadata",
                max_allowed_tier="full",
                policy_max_tier=max_remote,
            )
        else:
            prov_tier = "full"

        # Plane B constructive metadata projection (content excluded by construction)
        projected = ProjectedMetadataEvent.from_semantic_event(event)
        metadata_payload = projected.to_dict()

        # Redactor v2 pass
        redactor = Redactor()
        redacted_event = project_event_for_tier(event, "redacted", redactor=redactor)
        redacted_payload = redacted_event.to_dict() if redacted_event is not None else {}

        # Plane A provenance record
        prov_event = project_event_for_tier(event, prov_tier)
        provenance_record = prov_event.to_dict() if prov_event is not None else {}

        # Identify payload fields dropped by construction from metadata_payload
        allowed_meta_keys = set(metadata_payload.keys())
        dropped_fields = sorted(
            key for key in event.payload if key not in allowed_meta_keys and key != "tool_name"
        )
        if event.summary:
            dropped_fields = sorted({*dropped_fields, "summary"})

        telem_enabled = conf.resolve(
            "telemetry.enabled", env="CLIO_TELEMETRY_ENABLED", default=False, cast=conf.as_bool
        )
        effective_telem_tier: Literal["off", "metadata"] = "metadata" if telem_enabled else "off"
        rule_counts = {
            str(item["rule"]): int(item["count"])
            for item in redactor.summary()
            if isinstance(item, dict) and "rule" in item and "count" in item
        }

        comparison = WirePreviewComparison(
            event_type=event.event_type,
            effective_telemetry_tier=effective_telem_tier,
            effective_provenance_tier=prov_tier,
            provenance_record=provenance_record,
            metadata_payload=metadata_payload,
            redacted_payload=redacted_payload,
            redaction_rule_counts=rule_counts,
            dropped_fields=dropped_fields,
        )
        return comparison.model_dump(mode="json")


__all__ = ["register_policy_routes"]
