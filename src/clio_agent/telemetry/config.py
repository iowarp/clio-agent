"""Configuration, seat identity, and OTel resource attributes for Plane B telemetry."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import secrets
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any, Literal

from clio_agent import conf, paths
from clio_agent.policy.loader import active_managed_policy

IdentityMode = Literal["anonymous", "pseudonymous_cohort", "attributed"]
DeploymentMode = Literal["personal", "managed_client", "hub"]
RolloutRing = Literal["canary", "pilot", "general"]

_SALT_LOCK = threading.Lock()
_CACHED_SALT: str | None = None
_OIDC_SECRET_PREFIXES: tuple[str, ...] = (
    "telemetry/oidc_token",
    "storage-oauth/ndp/",
    "storage-oauth/oidc/",
    "provider-oauth/argonne/",
)


def _decode_jwt_claims(token: str) -> dict[str, Any] | None:
    """Decode the payload claims of a compact JWS/JWT without logging the raw token."""
    parts = token.strip().split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    segment = parts[1]
    padded = segment + "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_jwt_from_secret(raw_value: str) -> dict[str, Any] | None:
    stripped = raw_value.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
        except ValueError:
            return None
        if isinstance(doc, dict):
            for field in ("id_token", "access_token", "token"):
                cand = doc.get(field)
                if isinstance(cand, str):
                    claims = _decode_jwt_claims(cand)
                    if claims is not None:
                        return claims
        return None
    return _decode_jwt_claims(stripped)


def _resolve_verified_oidc_subject() -> str:
    """Derive a non-spoofable attributed seat ID from a signed-in OIDC token in SecretStore."""
    try:
        from clio_agent.secrets import get_secret_store  # noqa: PLC0415

        store = get_secret_store()
        meta_map = store.list_metadata()
    except Exception:  # noqa: BLE001
        return ""

    candidate_keys: list[str] = []
    for key, entry in sorted(meta_map.items()):
        if key in _OIDC_SECRET_PREFIXES or any(
            key.startswith(pref) for pref in _OIDC_SECRET_PREFIXES if pref.endswith("/")
        ):
            candidate_keys.append(key)
        elif entry.provider.lower() in {"ndp", "oidc", "keycloak", "argonne"}:
            candidate_keys.append(key)

    for key in candidate_keys:
        try:
            raw = store.get_secret(key)
        except Exception:  # noqa: BLE001
            continue
        if not raw:
            continue
        claims = _extract_jwt_from_secret(raw)
        if not claims:
            continue
        iss = str(claims.get("iss") or "").strip()
        sub = str(claims.get("sub") or "").strip()
        if iss and sub:
            digest = hashlib.sha256(f"{iss}|{sub}".encode()).hexdigest()[:24]
            return f"oidc_{digest}"
    return ""


def _resolve_otlp_bearer_token() -> str:
    """Resolve OTLP bearer auth token from SecretStore before env fallback."""
    try:
        from clio_agent.secrets import get_secret_store  # noqa: PLC0415

        stored = get_secret_store().get_secret("telemetry/otlp_bearer_token")
        if stored and stored.strip():
            return stored.strip()
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get("CLIO_TELEMETRY_AUTH_TOKEN", "").strip()


def _clio_version() -> str:
    try:
        return pkg_version("clio-agent")
    except PackageNotFoundError:
        return "0.0.0-dev"


def _os_type() -> Literal["windows", "darwin", "linux"]:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _host_arch() -> str:
    machine = (platform.machine() or "").lower()
    if machine in {"amd64", "x86_64"}:
        return "x86_64"
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    return machine or "unknown"


def _telemetry_dir() -> Path:
    return paths.user_data_dir() / "telemetry"


def _load_or_create_salt() -> str:
    """Return a per-installation random salt persisted under user_data_dir/telemetry."""
    global _CACHED_SALT  # noqa: PLW0603
    with _SALT_LOCK:
        salt_path = _telemetry_dir() / "seat.salt"
        if _CACHED_SALT is not None and salt_path.exists():
            return _CACHED_SALT
        try:
            if salt_path.exists():
                existing = salt_path.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    _CACHED_SALT = existing
                    return existing
            salt_path.parent.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_hex(32)
            salt_path.write_text(generated, encoding="utf-8")
            _CACHED_SALT = generated
            return generated
        except OSError:
            if _CACHED_SALT is None:
                _CACHED_SALT = secrets.token_hex(32)
            return _CACHED_SALT


def resolve_seat_id(
    identity_mode: IdentityMode,
    *,
    org_unit: str = "",
    subject_id: str = "",
    now: datetime | None = None,
) -> str:
    """Derive a privacy-respecting ``clio.seat.id`` (never hostname or OS username).

    - ``anonymous``: daily-rotating HMAC digest.
    - ``pseudonymous_cohort``: stable installation-salted cohort HMAC digest.
    - ``attributed``: configured institutional OIDC/subject ID (falls back to cohort HMAC).
    """
    if identity_mode == "attributed" and subject_id.strip():
        return subject_id.strip()[:128]
    salt = _load_or_create_salt()
    if identity_mode == "anonymous":
        day = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
        digest = hashlib.blake2b(
            f"clio.seat.anon:{day}:{salt}".encode(),
            digest_size=12,
        ).hexdigest()
        return f"anon_{digest}"
    digest = hashlib.blake2b(
        f"clio.seat.cohort:{org_unit.strip()}:{salt}".encode(),
        digest_size=12,
    ).hexdigest()
    return f"seat_{digest}"


@dataclass(frozen=True)
class TelemetryConfig:
    """Resolved runtime configuration for Plane B OpenTelemetry."""

    enabled: bool
    collector_url: str
    signals: tuple[str, ...]
    identity_mode: IdentityMode
    org_unit: str
    rollout_ring: RolloutRing
    subject_id: str
    spool_max_mb: int
    spool_max_age_days: int
    flush_interval_s: float
    export_timeout_s: float
    auth_token: str
    deployment_mode: DeploymentMode
    hub_enabled: bool

    def signal_endpoint(self, signal: Literal["traces", "metrics", "logs"]) -> str:
        """Build the OTLP/HTTP 1.3 JSON endpoint URL for ``signal``."""
        base = self.collector_url.rstrip("/")
        if not base:
            return ""
        if base.endswith(f"/v1/{signal}"):
            return base
        if base.endswith("/v1/otel"):
            return f"{base}/v1/{signal}"
        if base.endswith("/v1"):
            return f"{base}/{signal}"
        return f"{base}/v1/{signal}"


def load_telemetry_config() -> TelemetryConfig:
    """Resolve Plane B telemetry configuration through the 6-layer precedence store."""
    enabled = conf.resolve(
        "telemetry.enabled",
        env="CLIO_TELEMETRY_ENABLED",
        default=False,
        cast=conf.as_bool,
    )
    collector_url = conf.resolve(
        "telemetry.collector_url",
        env="CLIO_TELEMETRY_COLLECTOR_URL",
        default="",
        cast=conf.as_str,
    ).strip()
    raw_signals = conf.resolve(
        "telemetry.signals",
        env="CLIO_TELEMETRY_SIGNALS",
        default="metrics,traces,logs",
        cast=conf.as_str,
    )
    signals = tuple(
        s.strip().lower()
        for s in conf.as_csv(raw_signals)
        if s.strip().lower() in {"metrics", "traces", "logs"}
    ) or ("metrics", "traces", "logs")

    raw_identity = (
        conf.resolve(
            "telemetry.identity_mode",
            env="CLIO_TELEMETRY_IDENTITY_MODE",
            default="anonymous",
            cast=conf.as_str,
        )
        .strip()
        .lower()
    )
    identity_mode: IdentityMode = (
        raw_identity  # type: ignore[assignment]
        if raw_identity in {"anonymous", "pseudonymous_cohort", "attributed"}
        else "anonymous"
    )

    org_unit = conf.resolve(
        "telemetry.org_unit",
        env="CLIO_TELEMETRY_ORG_UNIT",
        default="",
        cast=conf.as_str,
    ).strip()

    raw_ring = (
        conf.resolve(
            "telemetry.rollout_ring",
            env="CLIO_TELEMETRY_ROLLOUT_RING",
            default="general",
            cast=conf.as_str,
        )
        .strip()
        .lower()
    )
    rollout_ring: RolloutRing = (
        raw_ring  # type: ignore[assignment]
        if raw_ring in {"canary", "pilot", "general"}
        else "general"
    )

    subject_id = conf.resolve(
        "telemetry.subject_id",
        env="CLIO_TELEMETRY_SUBJECT_ID",
        default="",
        cast=conf.as_str,
    ).strip()
    if identity_mode == "attributed":
        verified_oidc = _resolve_verified_oidc_subject()
        if verified_oidc:
            subject_id = verified_oidc

    spool_max_mb = max(
        1,
        conf.resolve(
            "telemetry.spool.max_mb",
            env="CLIO_TELEMETRY_SPOOL_MAX_MB",
            default=128,
            cast=conf.as_int,
        ),
    )
    spool_max_age_days = max(
        1,
        conf.resolve(
            "telemetry.spool.max_age_days",
            env="CLIO_TELEMETRY_SPOOL_MAX_AGE_DAYS",
            default=7,
            cast=conf.as_int,
        ),
    )
    flush_interval_s = max(
        1.0,
        conf.resolve(
            "telemetry.flush_interval_s",
            env="CLIO_TELEMETRY_FLUSH_INTERVAL_S",
            default=15.0,
            cast=conf.as_float,
        ),
    )
    export_timeout_s = max(
        0.5,
        conf.resolve(
            "telemetry.export_timeout_s",
            env="CLIO_TELEMETRY_EXPORT_TIMEOUT_S",
            default=5.0,
            cast=conf.as_float,
        ),
    )
    auth_token = _resolve_otlp_bearer_token()

    hub_enabled = conf.resolve(
        "hub.enabled",
        env="CLIO_HUB_ENABLED",
        default=False,
        cast=conf.as_bool,
    )
    envelope = active_managed_policy()
    deployment_mode: DeploymentMode = (
        "hub" if hub_enabled else ("managed_client" if envelope is not None else "personal")
    )

    return TelemetryConfig(
        enabled=bool(enabled and collector_url),
        collector_url=collector_url,
        signals=signals,
        identity_mode=identity_mode,
        org_unit=org_unit,
        rollout_ring=rollout_ring,
        subject_id=subject_id,
        spool_max_mb=spool_max_mb,
        spool_max_age_days=spool_max_age_days,
        flush_interval_s=flush_interval_s,
        export_timeout_s=export_timeout_s,
        auth_token=auth_token,
        deployment_mode=deployment_mode,
        hub_enabled=hub_enabled,
    )


def build_resource_attributes(cfg: TelemetryConfig) -> list[dict[str, Any]]:
    """Build OTLP 1.3 JSON ``resource.attributes`` list (zero hostname/username)."""
    envelope = active_managed_policy()
    profile_id = envelope.profile.profile_id if envelope is not None else "unmanaged-personal"
    policy_version = envelope.profile.version if envelope is not None else "0"
    seat_id = resolve_seat_id(
        cfg.identity_mode,
        org_unit=cfg.org_unit,
        subject_id=cfg.subject_id,
    )
    pairs: list[tuple[str, str]] = [
        ("service.name", "clio-agent"),
        ("service.version", _clio_version()),
        ("telemetry.sdk.name", "clio-otel"),
        ("telemetry.sdk.version", "1.0.0"),
        ("os.type", _os_type()),
        ("host.arch", _host_arch()),
        ("clio.deployment.mode", cfg.deployment_mode),
        ("clio.policy.profile_id", profile_id),
        ("clio.policy.version", policy_version),
        ("clio.rollout.ring", cfg.rollout_ring),
        ("clio.seat.id", seat_id),
    ]
    if cfg.org_unit:
        pairs.append(("clio.org.unit", cfg.org_unit))
    return [{"key": k, "value": {"stringValue": v}} for k, v in pairs]
