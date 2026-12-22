"""Pydantic models for the runtime-packages API and ledger."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EcosystemId = Literal["python", "npm", "browser"]
EcosystemState = Literal["ready", "preparing", "failed", "missing", "needs_repair"]
PackageState = Literal["installed", "missing"]
PackageOrigin = Literal["default", "agent", "person", "unknown"]
ActorKind = Literal["default", "agent", "person"]
HistoryAction = Literal["install", "uninstall", "restore", "update", "repair"]
HistoryOutcome = Literal["succeeded", "failed"]


def utc_now() -> str:
    """ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class Actor(BaseModel):
    """Who installed, removed, or restored a runtime package."""

    model_config = ConfigDict(extra="forbid")

    kind: ActorKind
    session_id: str | None = None
    turn_id: str | None = None
    session_title: str | None = None


class EcosystemStatus(BaseModel):
    """Live health and disk footprint of one managed runtime ecosystem."""

    model_config = ConfigDict(extra="forbid")

    id: EcosystemId
    state: EcosystemState
    reason: str | None = None
    location: str
    tool_version: str | None = None
    size_bytes: int = 0
    error: str | None = None


class RuntimePackage(BaseModel):
    """Live state and provenance of one package in CLIO's managed runtime."""

    model_config = ConfigDict(extra="forbid")

    id: str
    ecosystem: EcosystemId
    name: str
    display_name: str | None = None
    version: str | None = None
    state: PackageState
    size_bytes: int | None = None
    location: str | None = None
    origin: PackageOrigin
    installed_at: str | None = None
    installed_by: Actor | None = None
    requested_by: list[Actor] = Field(default_factory=list)
    summary: str | None = None
    required_by: list[str] = Field(default_factory=list)
    impact: str | None = None
    impact_key: str | None = None
    removable: bool = True
    restorable: bool = False


class RuntimePackagesResponse(BaseModel):
    """Response payload for ``GET /v1/runtime/packages``."""

    model_config = ConfigDict(extra="forbid")

    ecosystems: list[EcosystemStatus]
    packages: list[RuntimePackage]
    running: list[dict[str, Any]] = Field(default_factory=list)


class InstallPackageRequest(BaseModel):
    """Request payload for ``POST /v1/runtime/packages``."""

    model_config = ConfigDict(extra="forbid")

    ecosystem: EcosystemId
    name: str = Field(min_length=1, max_length=256)
    version: str | None = None


class RuntimePackageImpactError(BaseModel):
    """409 payload when removing a default or depended-on package without confirmation."""

    model_config = ConfigDict(extra="forbid")

    error: Literal["runtime_package_impact"] = "runtime_package_impact"
    impact: str
    impact_key: str | None = None
    required_by: list[str] = Field(default_factory=list)


class RuntimePackageHistoryEntry(BaseModel):
    """One append-only JSONL ledger event."""

    model_config = ConfigDict(extra="forbid")

    id: str
    at: str = Field(default_factory=utc_now)
    action: HistoryAction
    ecosystem: EcosystemId
    name: str
    version: str | None = None
    previous_version: str | None = None
    actor: Actor
    outcome: HistoryOutcome
    error: str | None = None
    operation_id: str | None = None


class RuntimePackageHistoryResponse(BaseModel):
    """Response payload for ``GET /v1/runtime/packages/history``."""

    model_config = ConfigDict(extra="forbid")

    entries: list[RuntimePackageHistoryEntry]
    next_before: str | None = None
