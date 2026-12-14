"""First-class session artifacts — record model, registry projection, minting floor.

Campaign A (artifacts) slice S1. This package owns the artifact record model
(:mod:`records`), the in-memory registry projection + boot fold + SessionStore
small-index patcher (:mod:`registry`), and the tool-declared designation table
(:mod:`designation`) that says which output paths mint.

Design authority: ``docs/design/artifact-provenance-design.md`` (v2) and the
owner-locked decisions in issue #966. Storage is a PROJECTION over the existing
``_emit_semantic_event`` log (RULE 4 / #737) — this package adds no new store.
Events are trace-only this slice; the wire lights up in S2 (#968).
"""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    # cas
    "CASStore": ("clio_agent.gact.artifacts.cas", "CASStore"),
    "IngestedIdentity": ("clio_agent.gact.artifacts.cas", "IngestedIdentity"),
    "cas_budget_bytes": ("clio_agent.gact.artifacts.cas", "cas_budget_bytes"),
    "cas_max_file_bytes": ("clio_agent.gact.artifacts.cas", "cas_max_file_bytes"),
    "cas_root_for": ("clio_agent.gact.artifacts.cas", "cas_root_for"),
    "hash_stat_cache": ("clio_agent.gact.artifacts.cas", "hash_stat_cache"),
    "ingest_identity": ("clio_agent.gact.artifacts.cas", "ingest_identity"),
    # cas_gc
    "CASGCResult": ("clio_agent.gact.artifacts.cas_gc", "CASGCResult"),
    "enforce_cas_budget": ("clio_agent.gact.artifacts.cas_gc", "enforce_cas_budget"),
    "post_turn_cas_budget_check": (
        "clio_agent.gact.artifacts.cas_gc",
        "post_turn_cas_budget_check",
    ),
    "run_boot_cas_gc": ("clio_agent.gact.artifacts.cas_gc", "run_boot_cas_gc"),
    # designation
    "ARTIFACT_SUFFIXES": ("clio_agent.gact.artifacts.designation", "ARTIFACT_SUFFIXES"),
    "OUTPUT_PATH_ARG_NAMES": ("clio_agent.gact.artifacts.designation", "OUTPUT_PATH_ARG_NAMES"),
    "kind_for_path": ("clio_agent.gact.artifacts.designation", "kind_for_path"),
    # environment
    "EnvironmentRecord": ("clio_agent.gact.artifacts.environment", "EnvironmentRecord"),
    "EnvironmentTier": ("clio_agent.gact.artifacts.environment", "EnvironmentTier"),
    "capture_environment": ("clio_agent.gact.artifacts.environment", "capture_environment"),
    # export
    "ExportBundle": ("clio_agent.gact.artifacts.export", "ExportBundle"),
    "build_artifact_bundle": ("clio_agent.gact.artifacts.export", "build_artifact_bundle"),
    "build_session_bundle": ("clio_agent.gact.artifacts.export", "build_session_bundle"),
    "register_export_gc_roots": ("clio_agent.gact.artifacts.export", "register_export_gc_roots"),
    # grounding
    "ground_answer_artifacts": ("clio_agent.gact.artifacts.grounding", "ground_answer_artifacts"),
    "registered_deliverable_paths_by_ext": (
        "clio_agent.gact.artifacts.grounding",
        "registered_deliverable_paths_by_ext",
    ),
    # lineage
    "build_lineage": ("clio_agent.gact.artifacts.lineage", "build_lineage"),
    # minting
    "compute_identity": ("clio_agent.gact.artifacts.minting", "compute_identity"),
    "drain_turn_artifacts": ("clio_agent.gact.artifacts.minting", "drain_turn_artifacts"),
    "hash_max_file_bytes": ("clio_agent.gact.artifacts.minting", "hash_max_file_bytes"),
    "mint_artifact": ("clio_agent.gact.artifacts.minting", "mint_artifact"),
    "mint_pack_declared_paths": ("clio_agent.gact.artifacts.minting", "mint_pack_declared_paths"),
    "mint_tool_declared_outputs": (
        "clio_agent.gact.artifacts.minting",
        "mint_tool_declared_outputs",
    ),
    # model_identity
    "ARTIFACTS_RESULT_KEY": ("clio_agent.gact.artifacts.model_identity", "ARTIFACTS_RESULT_KEY"),
    "annotate_workflow_state_artifacts": (
        "clio_agent.gact.artifacts.model_identity",
        "annotate_workflow_state_artifacts",
    ),
    "artifact_id_uri": ("clio_agent.gact.artifacts.model_identity", "artifact_id_uri"),
    "merge_artifact_identity": (
        "clio_agent.gact.artifacts.model_identity",
        "merge_artifact_identity",
    ),
    "record_call_artifacts": ("clio_agent.gact.artifacts.model_identity", "record_call_artifacts"),
    "resolve_registered_version": (
        "clio_agent.gact.artifacts.model_identity",
        "resolve_registered_version",
    ),
    # proposals
    "Proposal": ("clio_agent.gact.artifacts.proposals", "Proposal"),
    "ProposalOutcome": ("clio_agent.gact.artifacts.proposals", "ProposalOutcome"),
    "RejectionReason": ("clio_agent.gact.artifacts.proposals", "RejectionReason"),
    "build_create_artifact_tool": (
        "clio_agent.gact.artifacts.proposals",
        "build_create_artifact_tool",
    ),
    "promote_proposal": ("clio_agent.gact.artifacts.proposals", "promote_proposal"),
    "promote_proposals": ("clio_agent.gact.artifacts.proposals", "promote_proposals"),
    "proposals_per_turn": ("clio_agent.gact.artifacts.proposals", "proposals_per_turn"),
    "validate_kind": ("clio_agent.gact.artifacts.proposals", "validate_kind"),
    # records
    "ArtifactKind": ("clio_agent.gact.artifacts.records", "ArtifactKind"),
    "ArtifactRecord": ("clio_agent.gact.artifacts.records", "ArtifactRecord"),
    "ArtifactVersion": ("clio_agent.gact.artifacts.records", "ArtifactVersion"),
    "Custody": ("clio_agent.gact.artifacts.records", "Custody"),
    "EvidenceClass": ("clio_agent.gact.artifacts.records", "EvidenceClass"),
    "IdentityEvidence": ("clio_agent.gact.artifacts.records", "IdentityEvidence"),
    "Mechanism": ("clio_agent.gact.artifacts.records", "Mechanism"),
    "new_artifact_id": ("clio_agent.gact.artifacts.records", "new_artifact_id"),
    # registry
    "ArtifactRegistry": ("clio_agent.gact.artifacts.registry", "ArtifactRegistry"),
    "FoldResult": ("clio_agent.gact.artifacts.registry", "FoldResult"),
    "get_registry": ("clio_agent.gact.artifacts.registry", "get_registry"),
    "rebuild_registry_at_boot": (
        "clio_agent.gact.artifacts.registry_boot",
        "rebuild_registry_at_boot",
    ),
    # reproduce
    "ArtifactNode": ("clio_agent.gact.artifacts.reproduce", "ArtifactNode"),
    "ReproduceScript": ("clio_agent.gact.artifacts.reproduce", "ReproduceScript"),
    "StageVerdict": ("clio_agent.gact.artifacts.reproduce", "StageVerdict"),
    "compile_notebook": ("clio_agent.gact.artifacts.reproduce", "compile_notebook"),
    "compile_reproduce": ("clio_agent.gact.artifacts.reproduce", "compile_reproduce"),
    # transforms
    "AgentRole": ("clio_agent.gact.artifacts.transforms", "AgentRole"),
    "EdgeEvidence": ("clio_agent.gact.artifacts.transforms", "EdgeEvidence"),
    "EdgeRole": ("clio_agent.gact.artifacts.transforms", "EdgeRole"),
    "Instrument": ("clio_agent.gact.artifacts.transforms", "Instrument"),
    "ProvEdge": ("clio_agent.gact.artifacts.transforms", "ProvEdge"),
    "ReplayContract": ("clio_agent.gact.artifacts.transforms", "ReplayContract"),
    "TransformKind": ("clio_agent.gact.artifacts.transforms", "TransformKind"),
    "TransformRecord": ("clio_agent.gact.artifacts.transforms", "TransformRecord"),
    "TransformStatus": ("clio_agent.gact.artifacts.transforms", "TransformStatus"),
    "compute_replay_contract": (
        "clio_agent.gact.artifacts.transforms",
        "compute_replay_contract",
    ),
    "observe_tool_transform": ("clio_agent.gact.artifacts.transforms", "observe_tool_transform"),
    "record_transform": ("clio_agent.gact.artifacts.transforms", "record_transform"),
    # versions
    "VersionAction": ("clio_agent.gact.artifacts.versions", "VersionAction"),
    "VersionDecision": ("clio_agent.gact.artifacts.versions", "VersionDecision"),
    "decide_version": ("clio_agent.gact.artifacts.versions", "decide_version"),
    "reconcile_designated_path": (
        "clio_agent.gact.artifacts.versions",
        "reconcile_designated_path",
    ),
    "workspace_lease_clean": ("clio_agent.gact.artifacts.versions", "workspace_lease_clean"),
    # wire
    "artifact_uri": ("clio_agent.gact.artifacts.wire", "artifact_uri"),
    "resource_link_part": ("clio_agent.gact.artifacts.wire", "resource_link_part"),
    "ui_payload_uri": ("clio_agent.gact.artifacts.wire", "ui_payload_uri"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    value = getattr(importlib.import_module(mod_name), attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "ARTIFACT_SUFFIXES",
    "OUTPUT_PATH_ARG_NAMES",
    "AgentRole",
    "CASGCResult",
    "CASStore",
    "IngestedIdentity",
    "cas_budget_bytes",
    "cas_max_file_bytes",
    "cas_root_for",
    "enforce_cas_budget",
    "hash_stat_cache",
    "ingest_identity",
    "post_turn_cas_budget_check",
    "run_boot_cas_gc",
    "ArtifactKind",
    "ArtifactRecord",
    "ArtifactRegistry",
    "ArtifactVersion",
    "Custody",
    "EdgeEvidence",
    "EdgeRole",
    "EnvironmentRecord",
    "EnvironmentTier",
    "EvidenceClass",
    "FoldResult",
    "IdentityEvidence",
    "Instrument",
    "Mechanism",
    "Proposal",
    "ProvEdge",
    "ReplayContract",
    "TransformKind",
    "TransformRecord",
    "TransformStatus",
    "VersionAction",
    "VersionDecision",
    "build_lineage",
    "capture_environment",
    "compute_replay_contract",
    "decide_version",
    "observe_tool_transform",
    "reconcile_designated_path",
    "record_transform",
    "workspace_lease_clean",
    "ARTIFACTS_RESULT_KEY",
    "ProposalOutcome",
    "RejectionReason",
    "annotate_workflow_state_artifacts",
    "artifact_id_uri",
    "artifact_uri",
    "merge_artifact_identity",
    "record_call_artifacts",
    "resolve_registered_version",
    "build_create_artifact_tool",
    "compute_identity",
    "drain_turn_artifacts",
    "ArtifactNode",
    "ExportBundle",
    "ReproduceScript",
    "StageVerdict",
    "build_artifact_bundle",
    "build_session_bundle",
    "compile_notebook",
    "compile_reproduce",
    "get_registry",
    "ground_answer_artifacts",
    "hash_max_file_bytes",
    "register_export_gc_roots",
    "registered_deliverable_paths_by_ext",
    "kind_for_path",
    "mint_artifact",
    "mint_pack_declared_paths",
    "mint_tool_declared_outputs",
    "new_artifact_id",
    "promote_proposal",
    "promote_proposals",
    "proposals_per_turn",
    "rebuild_registry_at_boot",
    "resource_link_part",
    "ui_payload_uri",
    "validate_kind",
]
