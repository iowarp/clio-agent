"""Core types for CLIO's unified sign-in and status protocol."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

AuthDomain = Literal["model", "storage", "mcp"]

AuthLifecycleState = Literal[
    "signed_out",
    "signing_in",
    "checking",
    "ready",
    "failed",
    "expired",
    "revoked",
]

SignInMethod = Literal[
    "redirect_oauth",
    "paste_code",
    "device_code",
    "api_key",
    "credentials",
    "local",
    "none",
]

ExportClass = Literal["access_token_only", "static_secret", "never"]


@dataclass(frozen=True, slots=True)
class AuthSubjectKey:
    """Canonical identifier for any authenticatable target in CLIO."""

    domain: AuthDomain
    provider_id: str
    account_key: str = "default"

    @property
    def subject_id(self) -> str:
        return f"{self.domain}:{self.provider_id}:{self.account_key}"

    @classmethod
    def parse(cls, subject_id: str) -> AuthSubjectKey:
        raw = subject_id.strip()
        parts = raw.split(":", 2)
        if len(parts) == 2 and parts[0] in ("model", "storage", "mcp"):
            domain: AuthDomain = parts[0]  # type: ignore[assignment]
            provider_id = parts[1].strip()
            if not provider_id:
                raise ValueError(f"Invalid auth subject id: {subject_id!r}")
            return cls(domain=domain, provider_id=provider_id, account_key="default")
        if len(parts) == 3 and parts[0] == "obsidian":
            return cls(
                domain="storage", provider_id="obsidian", account_key=parts[2].strip() or "default"
            )
        if len(parts) != 3 or parts[0] not in ("model", "storage", "mcp"):
            raise ValueError(f"Invalid auth subject id: {subject_id!r}")
        domain = parts[0]  # type: ignore[assignment]
        provider_id = parts[1].strip()
        account_key = parts[2].strip()
        if not provider_id or not account_key:
            raise ValueError(f"Invalid auth subject id: {subject_id!r}")
        return cls(domain=domain, provider_id=provider_id, account_key=account_key)


@dataclass(frozen=True, slots=True)
class CredentialFieldSpec:
    """Typed field descriptor for ``api_key`` or ``credentials`` sign-in methods."""

    name: str
    label: str
    field_type: Literal["text", "email", "password", "secret", "code"] = "text"
    required: bool = True
    placeholder: str = ""
    description: str = ""

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.field_type,
            "secret": self.field_type in ("password", "secret"),
            "required": self.required,
            "placeholder": self.placeholder,
            "description": self.description,
        }


@dataclass(frozen=True, slots=True)
class AuthEndpoints:
    """Provider-owned OAuth / API endpoints (declared as data, never hardcoded in engine)."""

    authorize_url: str = ""
    token_url: str = ""
    device_url: str = ""
    revoke_url: str = ""
    probe_url: str = ""

    def to_wire(self) -> dict[str, str]:
        return {
            k: v
            for k, v in (
                ("authorize_url", self.authorize_url),
                ("token_url", self.token_url),
                ("device_url", self.device_url),
                ("revoke_url", self.revoke_url),
                ("probe_url", self.probe_url),
            )
            if v
        }


@dataclass(frozen=True, slots=True)
class AuthAdapterSpec:
    """Declarative specification supplied by each thin provider adapter."""

    domain: AuthDomain
    provider_id: str
    display_name: str
    methods: tuple[SignInMethod, ...]
    secret_key_prefix: str = ""
    export_class: ExportClass = "access_token_only"
    scopes: tuple[str, ...] = ()
    endpoints: AuthEndpoints = field(default_factory=AuthEndpoints)
    fields: tuple[CredentialFieldSpec, ...] = ()
    supports_sign_out: bool = True
    requires_data_access_guard: bool = False
    dependent_targets: tuple[str, ...] = ()
    shared_subject_id: str | None = None
    configured: bool = True
    setup_requirement: str | None = None
    grant_provider_id: str | None = None
    logo: str = ""

    @property
    def supports_logout(self) -> bool:
        return self.supports_sign_out

    @property
    def credential_fields(self) -> tuple[CredentialFieldSpec, ...]:
        return self.fields


@dataclass(slots=True)
class StoredCredentialBundle:
    """Normalized credential payload stored in SecretStore and passed to probes/grants."""

    secret_key: str
    payload: dict[str, Any]
    access_token: str | None = None
    refresh_token: str | None = None
    expires_at: float | None = None
    scopes: tuple[str, ...] = ()
    account_label: str | None = None
    grant_tokens: list[dict[str, Any]] = field(default_factory=list)
    revision: str = ""


@dataclass(slots=True)
class BegunFlow:
    """Adapter return from ``begin_flow``: public UI instructions + secret state to persist."""

    flow_id: str
    method: SignInMethod
    secret_state: dict[str, Any] = field(default_factory=dict)
    authorization_url: str | None = None
    loopback: bool = False
    user_code: str | None = None
    verification_url: str | None = None
    verification_url_complete: str | None = None
    interval_s: float = 5.0
    expires_in_s: float = 600.0
    instructions: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DevicePending:
    """Returned by ``exchange_flow`` while a device-code or loopback flow is still awaiting user."""

    interval_s: float | None = None
    instructions: str | None = None


@dataclass(frozen=True, slots=True)
class PublicPendingFlow:
    """Non-secret pending sign-in flow view exposed over REST and SSE."""

    flow_id: str
    method: SignInMethod
    started_at: float
    expires_at: float
    authorization_url: str | None = None
    loopback: bool = False
    user_code: str | None = None
    verification_url: str | None = None
    verification_url_complete: str | None = None
    interval_s: float = 5.0
    instructions: str = ""

    def to_wire(self) -> dict[str, Any]:
        from datetime import UTC, datetime

        exp_iso = (
            datetime.fromtimestamp(self.expires_at, tz=UTC).isoformat() if self.expires_at else ""
        )
        out: dict[str, Any] = {
            "flow_id": self.flow_id,
            "method": self.method,
            "started_at": self.started_at,
            "expires_at": exp_iso,
            "authorization_url": self.authorization_url or "",
            "user_code": self.user_code or "",
            "verification_url": self.verification_url or "",
            "interval_s": self.interval_s,
            "automatic_callback": self.loopback,
            "loopback_unavailable_reason": "",
            "instructions": self.instructions,
        }
        if self.authorization_url:
            out["browser"] = {
                "authorization_url": self.authorization_url,
                "loopback": self.loopback,
            }
            out["loopback"] = self.loopback
        if self.user_code:
            out["device"] = {
                "user_code": self.user_code,
                "verification_url": self.verification_url or "",
                "verification_url_complete": self.verification_url_complete or "",
                "interval": self.interval_s,
            }
            out["interval"] = self.interval_s
        return out


@dataclass(frozen=True, slots=True)
class ProbeReady:
    """Probe confirmed credentials are live and usable."""

    account_label: str | None = None
    scopes: tuple[str, ...] = ()
    expires_at: float | None = None
    models_count: int | None = None
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProbeAuthRejected:
    """Upstream rejected credentials (401/403/invalid_grant)."""

    provider_error_text: str
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class ProbeExpired:
    """Credentials expired and cannot be refreshed."""

    provider_error_text: str


@dataclass(frozen=True, slots=True)
class ProbeFailed:
    """Transient or upstream error during probe (preserves provider's own text)."""

    provider_error_text: str


ProbeOutcome = ProbeReady | ProbeAuthRejected | ProbeExpired | ProbeFailed


@dataclass(frozen=True, slots=True)
class AuthSubjectSnapshot:
    """Immutable wire-ready snapshot of one subject's canonical auth state."""

    subject_id: str
    domain: AuthDomain
    provider_id: str
    account_key: str
    display_name: str
    state: AuthLifecycleState
    generation: int
    methods: tuple[SignInMethod, ...]
    supports_logout: bool = True
    configured: bool = True
    setup_requirement: str | None = None
    account_label: str | None = None
    scopes: tuple[str, ...] = ()
    expires_at: float | None = None
    error_message: str | None = None
    error_code: str | None = None
    pending_flow: PublicPendingFlow | None = None
    credential_fields: tuple[CredentialFieldSpec, ...] = ()
    dependent_targets: tuple[str, ...] = ()
    credential_location: dict[str, Any] | None = None
    models_count: int | None = None
    updated_at: float = field(default_factory=time.time)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_authenticated(self) -> bool:
        return self.state in ("checking", "ready")

    def to_wire(self) -> dict[str, Any]:
        from datetime import UTC, datetime

        expires_iso = (
            datetime.fromtimestamp(self.expires_at, tz=UTC).isoformat()
            if self.expires_at is not None
            else None
        )
        checked_iso = (
            datetime.fromtimestamp(self.updated_at, tz=UTC).isoformat() if self.updated_at else None
        )
        wire_fields = [f.to_wire() for f in self.credential_fields]
        wire_kind = {
            "model": "model_provider",
            "storage": "storage_account",
            "mcp": "mcp_server",
        }.get(self.domain, self.domain)
        payload: dict[str, Any] = {
            "subject_id": self.subject_id,
            "domain": self.domain,
            "kind": wire_kind,
            "provider_id": self.provider_id,
            "account_key": self.account_key,
            "display_name": self.display_name,
            "label": self.display_name,
            "state": self.state,
            "generation": self.generation,
            "version": self.generation,
            "methods": list(self.methods),
            "fields": wire_fields,
            "credential_fields": wire_fields,
            "is_authenticated": self.is_authenticated,
            "supports_logout": self.supports_logout,
            "supports_sign_out": self.supports_logout,
            "configured": self.configured,
            "setup_requirement": self.setup_requirement or "",
            "account_label": self.account_label or "",
            "account_name": self.account_label or "",
            "error_message": self.error_message or "",
            "scopes": list(self.scopes),
            "dependent_targets": list(self.dependent_targets),
            "pending_flow": self.pending_flow.to_wire() if self.pending_flow is not None else None,
            "expires_at": expires_iso,
            "checked_at": checked_iso,
            "credential_location": self.credential_location,
            "metadata": dict(self.extra),
            "updated_at": self.updated_at,
        }
        if self.error_code:
            payload["error_code"] = self.error_code
        if self.models_count is not None:
            payload["models_count"] = self.models_count
        if self.extra:
            payload["extra"] = dict(self.extra)
        return payload


class AuthError(RuntimeError):
    """Typed auth protocol error carrying HTTP status, machine code, and provider text."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        error_code: str = "auth_failed",
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.recoverable = recoverable


class AuthMutationBlockedError(AuthError):
    """Raised when active turns block a credential/account mutation (HTTP 409)."""

    def __init__(
        self,
        message: str = "Wait for active turns to finish before changing access.",
        *,
        active_sessions: list[str] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=409,
            error_code="active_turns_blocking",
            recoverable=True,
        )
        self.active_sessions = list(active_sessions or [])


class AuthFlowNotFoundError(AuthError):
    """Raised when a pending flow id does not exist or has expired."""

    def __init__(
        self,
        message: str = "This sign-in attempt has expired. Start sign-in again.",
    ) -> None:
        super().__init__(
            message,
            status_code=404,
            error_code="flow_not_found",
            recoverable=True,
        )
