"""Canonical 7-state authentication lifecycle machine with monotonic generation fencing."""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from typing import Any

from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthLifecycleState,
    AuthSubjectKey,
    AuthSubjectSnapshot,
    PublicPendingFlow,
)

logger = logging.getLogger(__name__)

_SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*)\S+"),
)


def redact_provider_error(text: str, *, store: Any | None = None) -> str:
    """Keep the provider's verbatim error text while scrubbing embedded secrets."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    if store is not None:
        redact = getattr(store, "redact_text", None)
        if callable(redact):
            try:
                cleaned = str(redact(cleaned))
            except Exception:  # noqa: BLE001
                pass
        secret_strings_fn = getattr(store, "secret_strings", None)
        if callable(secret_strings_fn):
            try:
                for secret_val in sorted(secret_strings_fn(), key=len, reverse=True):
                    if secret_val and len(secret_val) >= 6 and secret_val in cleaned:
                        cleaned = cleaned.replace(secret_val, "[REDACTED]")
            except Exception:  # noqa: BLE001
                pass
    cleaned = _SECRET_PATTERNS[0].sub(r"\1[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[1].sub(r"\1\2[REDACTED]", cleaned)
    return cleaned


@dataclass(slots=True)
class SubjectStateRecord:
    """Mutable per-subject state guarded by :class:`AuthStateMachine`."""

    snapshot: AuthSubjectSnapshot
    credential_revision: str = ""


class AuthStateMachine:
    """Thread-safe lifecycle state store with monotonic generation compare-and-swap.

    Invariants:
    - Every transition increments ``generation`` by 1.
    - Entering ``signing_in`` or ``checking`` clears any prior stale ``error_message`` so
      no error banner can ever flash between sign-in completion and post-sign-in readiness.
    - Asynchronous probes/refreshes pass ``expected_generation`` when committing; stale
      completions from superseded flows are rejected and logged with structured reason
      ``stale_generation_discarded``.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, SubjectStateRecord] = {}

    def ensure_subject(
        self,
        key: AuthSubjectKey,
        spec: AuthAdapterSpec,
        *,
        initial_state: AuthLifecycleState = "signed_out",
        account_label: str | None = None,
        expires_at: float | None = None,
        scopes: tuple[str, ...] | None = None,
        credential_location: dict[str, Any] | None = None,
        credential_revision: str = "",
        extra: dict[str, Any] | None = None,
    ) -> AuthSubjectSnapshot:
        with self._lock:
            existing = self._records.get(key.subject_id)
            if existing is not None:
                return existing.snapshot
            snap = AuthSubjectSnapshot(
                subject_id=key.subject_id,
                domain=key.domain,
                provider_id=key.provider_id,
                account_key=key.account_key,
                display_name=spec.display_name,
                state=initial_state,
                generation=1,
                methods=spec.methods,
                supports_logout=spec.supports_logout,
                configured=spec.configured,
                setup_requirement=spec.setup_requirement,
                account_label=account_label,
                scopes=scopes if scopes is not None else spec.scopes,
                expires_at=expires_at,
                credential_fields=spec.credential_fields,
                dependent_targets=spec.dependent_targets,
                credential_location=credential_location,
                updated_at=time.time(),
                extra=dict(extra or {}),
            )
            self._records[key.subject_id] = SubjectStateRecord(
                snapshot=snap,
                credential_revision=credential_revision,
            )
            return snap

    def get(self, subject_id: str) -> AuthSubjectSnapshot | None:
        with self._lock:
            record = self._records.get(subject_id)
            return record.snapshot if record is not None else None

    def revision(self, subject_id: str) -> str:
        with self._lock:
            record = self._records.get(subject_id)
            return record.credential_revision if record is not None else ""

    def list_all(self) -> list[AuthSubjectSnapshot]:
        with self._lock:
            return [rec.snapshot for rec in self._records.values()]

    def transition(
        self,
        subject_id: str,
        new_state: AuthLifecycleState,
        *,
        expected_generation: int | None = None,
        pending_flow: PublicPendingFlow | None = None,
        keep_pending_flow: bool = False,
        account_label: str | None = None,
        keep_account_label: bool = True,
        scopes: tuple[str, ...] | None = None,
        expires_at: float | None = None,
        keep_expires_at: bool = True,
        error_message: str | None = None,
        error_code: str | None = None,
        credential_location: dict[str, Any] | None = None,
        models_count: int | None = None,
        credential_revision: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AuthSubjectSnapshot | None:
        """Atomically transition ``subject_id`` to ``new_state``.

        Returns the new snapshot, or ``None`` when ``expected_generation`` did not match
        (meaning a newer transition superseded this operation).
        """
        with self._lock:
            record = self._records.get(subject_id)
            if record is None:
                return None
            current = record.snapshot
            if expected_generation is not None and current.generation != expected_generation:
                logger.info(
                    "reason=stale_generation_discarded subject_id=%s expected_gen=%s current_gen=%s target_state=%s",
                    subject_id,
                    expected_generation,
                    current.generation,
                    new_state,
                )
                return None

            clear_error = new_state in ("signing_in", "checking", "ready", "signed_out")
            next_error = None if clear_error else error_message
            next_error_code = None if clear_error else error_code

            if new_state == "signed_out":
                next_pending = None
                next_label = None
                next_expires = None
                next_models = None
                next_cred_loc = None
                next_revision = ""
            else:
                next_pending = current.pending_flow if keep_pending_flow else pending_flow
                next_label = (
                    account_label
                    if account_label is not None
                    else (current.account_label if keep_account_label else None)
                )
                next_expires = (
                    expires_at
                    if expires_at is not None
                    else (current.expires_at if keep_expires_at else None)
                )
                next_models = models_count if models_count is not None else current.models_count
                next_cred_loc = (
                    credential_location
                    if credential_location is not None
                    else current.credential_location
                )
                next_revision = (
                    credential_revision
                    if credential_revision is not None
                    else record.credential_revision
                )

            merged_extra = dict(current.extra)
            if extra:
                merged_extra.update(extra)

            next_snapshot = replace(
                current,
                state=new_state,
                generation=current.generation + 1,
                pending_flow=next_pending,
                account_label=next_label,
                scopes=scopes if scopes is not None else current.scopes,
                expires_at=next_expires,
                error_message=next_error,
                error_code=next_error_code,
                credential_location=next_cred_loc,
                models_count=next_models,
                updated_at=time.time(),
                extra=merged_extra,
            )
            record.snapshot = next_snapshot
            record.credential_revision = next_revision
            return next_snapshot
