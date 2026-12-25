"""Persistent defaults applied when a client creates a session without overrides."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from clio_agent.platform_paths import atomic_write_text

logger = logging.getLogger(__name__)

#: The only effort provenance a stored level is honoured with: the person chose
#: it. Builds before per-model levels force-wrote ``effort: "medium"`` into the
#: defaults file and into every new session's metadata without asking anyone;
#: those legacy values carry no source and are treated as unset.
EFFORT_SOURCE_USER = "user"

#: The level older builds force-wrote for everyone (never a person's choice).
LEGACY_FORCED_EFFORT = "medium"

#: Internal on-disk keys recording a configured startup provider/model that the
#: user explicitly cleared via ``PATCH /v1/session-defaults``. Never exposed on
#: ``SessionDefaults`` / ``SessionDefaultsResponse`` and cleared on rebind or
#: explicit model selection so valid fresh config is never suppressed.
_SUPPRESSED_CONFIG_PROVIDER_KEY = "suppressed_config_provider_id"
_SUPPRESSED_CONFIG_MODEL_KEY = "suppressed_config_model_id"


class SessionDefaultsResponse(BaseModel):
    """What the session-defaults routes serve: the defaults plus typed degradations."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str = ""
    model_id: str = ""
    effort: str | None = None
    effort_source: str | None = None
    mode: str = "edit"
    conversation_mode: str = "science"
    edit_mode: str = "diff"
    routing_mode: str = "auto"
    approval_mode: str = "ask"
    agent_ref: str = ""
    #: The agent a new session runs when it names none: ``agent_ref`` or the service default.
    default_agent_ref: str = ""
    degradations: list[dict[str, str]] = Field(default_factory=list)


class SessionDefaults(BaseModel):
    """Authoritative defaults for newly created sessions."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str = Field(default="", max_length=128)
    model_id: str = Field(default="", max_length=256)
    #: Starting thinking level for new sessions. ``None`` means "the selected
    #: model's own default": a fixed level here would override every model.
    effort: Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"] | None = (
        None
    )
    #: ``"user"`` when a person picked ``effort``; written only by :meth:`update`.
    effort_source: Literal["user"] | None = None
    mode: Literal["plan", "edit", "architect"] = "edit"
    conversation_mode: Literal["science", "coding"] = "science"
    edit_mode: Literal["diff", "whole", "patch"] = "diff"
    routing_mode: Literal["auto", "chat", "experts", "reasoning_only"] = "auto"
    approval_mode: Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"] = "ask"
    agent_ref: str = Field(default="", max_length=512)


class UpdateSessionDefaultsRequest(BaseModel):
    """Partial replacement accepted by ``PATCH /v1/session-defaults``."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=256)
    effort: Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"] | None = (
        None
    )
    mode: Literal["plan", "edit", "architect"] | None = None
    conversation_mode: Literal["science", "coding"] | None = None
    edit_mode: Literal["diff", "whole", "patch"] | None = None
    routing_mode: Literal["auto", "chat", "experts", "reasoning_only"] | None = None
    approval_mode: Literal["ask", "auto-edits", "bypass", "ai-review", "spotter-ai"] | None = None
    agent_ref: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_model_reference_pair(self) -> "UpdateSessionDefaultsRequest":
        """Require provider and model identifiers to change as one reference."""

        provider_present = "provider_id" in self.model_fields_set
        model_present = "model_id" in self.model_fields_set
        if provider_present != model_present:
            raise ValueError("provider_id and model_id must be updated together")
        if provider_present and bool((self.provider_id or "").strip()) != bool(
            (self.model_id or "").strip()
        ):
            raise ValueError("provider_id and model_id must both be set or both be empty")
        return self


class SessionDefaultsStore:
    """Thread-safe, atomically persisted session-default registry."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._load_degradation: dict[str, str] | None = None
        self._migration: dict[str, str] | None = None
        self._suppressed_config_ref: tuple[str, str] | None = None
        self._value = self._load()
        if self._value.effort is not None and self._value.effort_source != EFFORT_SOURCE_USER:
            self._migrate_legacy_effort()

    def _migrate_legacy_effort(self) -> None:
        """One-time migration of an effort written without provenance.

        Older builds force-wrote ``"medium"`` for everyone, so a sourceless
        ``"medium"`` is that default, not a choice: it is cleared (the model's
        own default applies) and reported as a typed degradation. Any OTHER
        sourceless level could only have come from a person and is kept, now
        marked user-sourced. The file is rewritten either way.
        """
        effort = self._value.effort
        if effort == LEGACY_FORCED_EFFORT:
            self._migration = {
                "reason": "session_defaults_legacy_effort_cleared",
                "effort": str(effort),
                "description": (
                    "a default reasoning effort of 'medium' written by an older build "
                    "(not chosen by anyone) was cleared; new sessions use the model default"
                ),
            }
            logger.warning("session defaults: reason=session_defaults_legacy_effort_cleared")
            self._value = self._value.model_copy(update={"effort": None})
        else:
            self._value = self._value.model_copy(update={"effort_source": EFFORT_SOURCE_USER})
        self._flush()

    @property
    def degradations(self) -> list[dict[str, str]]:
        """Typed load/migration facts a client should be able to see."""
        return [row for row in (self._load_degradation, self._migration) if row]

    def _load(self) -> SessionDefaults:
        if self._path is None or not self._path.exists():
            return SessionDefaults()
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("session defaults payload must be a JSON object")
            suppressed_provider = str(
                payload.pop(_SUPPRESSED_CONFIG_PROVIDER_KEY, "") or ""
            ).strip()
            suppressed_model = str(payload.pop(_SUPPRESSED_CONFIG_MODEL_KEY, "") or "").strip()
            loaded = SessionDefaults.model_validate(payload)
            if (
                suppressed_provider
                and suppressed_model
                and not loaded.provider_id
                and not loaded.model_id
            ):
                self._suppressed_config_ref = (suppressed_provider, suppressed_model)
            else:
                self._suppressed_config_ref = None
            return loaded
        except (OSError, json.JSONDecodeError, ValueError):
            quarantine_path = self._quarantine_corrupt_file()
            self._load_degradation = {
                "reason": "session_defaults_corrupt",
                "source_path": str(self._path),
                "quarantine_path": str(quarantine_path) if quarantine_path else "",
            }
            self._suppressed_config_ref = None
            return SessionDefaults()

    def _quarantine_corrupt_file(self) -> Path | None:
        """Move an unreadable defaults file aside without replacing prior evidence."""

        if self._path is None or not self._path.exists():
            return None
        quarantine = self._path.with_name(f"{self._path.name}.corrupt-{uuid4().hex}")
        try:
            self._path.replace(quarantine)
        except OSError:
            return None
        return quarantine

    @property
    def load_degradation(self) -> dict[str, str] | None:
        """Return typed evidence when persisted defaults could not be loaded."""

        return dict(self._load_degradation) if self._load_degradation is not None else None

    def is_config_choice_suppressed(self, provider_id: str, model_id: str) -> bool:
        """Whether ``(provider_id, model_id)`` was explicitly cleared by the user."""

        candidate = (provider_id.strip(), model_id.strip())
        if not candidate[0] or not candidate[1]:
            return False
        with self._lock:
            return self._suppressed_config_ref == candidate

    def get(self) -> SessionDefaults:
        """Return an immutable snapshot of the current defaults."""

        with self._lock:
            return self._value.model_copy(deep=True)

    def apply_patch(
        self,
        patch: UpdateSessionDefaultsRequest,
        *,
        configured_ref: tuple[str, str] | None = None,
    ) -> tuple[SessionDefaults, SessionDefaults, list[str], str]:
        """Apply a validated partial update, persisting only when state changes.

        Returns ``(before, after, changed_fields, suppressed_provider_id)``
        captured atomically under the store lock so callers never race when
        deciding whether to broadcast. When the user clears ``provider_id`` /
        ``model_id`` while ``configured_ref`` supplies a startup choice, that
        exact ``(provider_id, model_id)`` pair is persisted as suppressed so
        mounted clients invalidate and cold restarts do not revive it, while
        different fresh config remains eligible.
        """

        updates = patch.model_dump(exclude_none=True, exclude_unset=True)
        if "effort" in patch.model_fields_set:
            # A level here is the person's pick; an explicit null resets to the
            # selected model's own default.
            updates["effort"] = patch.effort
            updates["effort_source"] = EFFORT_SOURCE_USER if patch.effort else None
        normalized_configured: tuple[str, str] | None = None
        if configured_ref is not None:
            cfg_provider = configured_ref[0].strip()
            cfg_model = configured_ref[1].strip()
            if cfg_provider and cfg_model:
                normalized_configured = (cfg_provider, cfg_model)
        model_ref_patched = "provider_id" in patch.model_fields_set
        model_ref_cleared = model_ref_patched and not (patch.provider_id or "").strip()
        with self._lock:
            before = self._value.model_copy(deep=True)
            candidate = self._value.model_copy(update=updates)
            before_dump = before.model_dump()
            after_dump = candidate.model_dump()
            changed_fields = sorted(
                field for field, new_val in after_dump.items() if before_dump.get(field) != new_val
            )
            next_suppressed = self._suppressed_config_ref
            if model_ref_cleared:
                next_suppressed = normalized_configured
            elif model_ref_patched:
                next_suppressed = None
            suppressed_changed = next_suppressed != self._suppressed_config_ref
            suppressed_provider_id = ""
            if model_ref_cleared and suppressed_changed and next_suppressed is not None:
                suppressed_provider_id = next_suppressed[0]
                for field in ("model_id", "provider_id"):
                    if field not in changed_fields:
                        changed_fields.append(field)
                changed_fields.sort()
            if changed_fields or suppressed_changed:
                self._value = candidate
                self._suppressed_config_ref = next_suppressed
                self._flush()
            return (
                before,
                self._value.model_copy(deep=True),
                changed_fields,
                suppressed_provider_id,
            )

    def update(self, patch: UpdateSessionDefaultsRequest) -> SessionDefaults:
        """Apply a validated partial update and persist it atomically."""

        _, after, _, _ = self.apply_patch(patch)
        return after

    def clear_model_ref(self) -> SessionDefaults:
        """Clear stale stored defaults after a global LM provider rebind.

        Distinct from a user clear via ``PATCH /v1/session-defaults``: a rebind
        replaces the active provider rather than clearing selection, so it lifts
        any prior config-choice suppression instead of setting one.
        """

        with self._lock:
            self._value = self._value.model_copy(update={"provider_id": "", "model_id": ""})
            self._suppressed_config_ref = None
            self._flush()
            return self._value.model_copy(deep=True)

    def _flush(self) -> None:
        if self._path is None:
            return
        data = self._value.model_dump(mode="json")
        if self._suppressed_config_ref is not None:
            data[_SUPPRESSED_CONFIG_PROVIDER_KEY] = self._suppressed_config_ref[0]
            data[_SUPPRESSED_CONFIG_MODEL_KEY] = self._suppressed_config_ref[1]
        atomic_write_text(self._path, json.dumps(data, indent=2))


def apply_default_effort(metadata: dict[str, object], defaults: SessionDefaults) -> None:
    """Stamp a new session's starting level and its provenance into ``metadata``.

    A level the caller put in the create request is an explicit pick; otherwise
    the user-chosen default applies. Either way it is marked
    ``effort_source: "user"``; no level means the model's own default.
    """

    if not {"effort", "thinking_level"} & set(metadata) and defaults.effort:
        metadata["effort"] = defaults.effort
    if metadata.get("effort") or metadata.get("thinking_level"):
        metadata.setdefault("effort_source", EFFORT_SOURCE_USER)


def session_effort(metadata: Mapping[str, object]) -> str | None:
    """A session's starting level, only when a person chose it.

    Legacy sessions carry a force-written ``effort`` with no source; read-time
    that is treated as unset so the selected model's default applies.
    """

    if metadata.get("effort_source") != EFFORT_SOURCE_USER:
        return None
    value = metadata.get("effort") or metadata.get("thinking_level")
    return str(value) if value else None
