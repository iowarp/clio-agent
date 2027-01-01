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
from urllib.parse import unquote

from clio_agent import conf, paths
from clio_agent.policy.loader import (
    active_managed_policy,
    recent_policy_violations,
    record_policy_violation,
)

IdentityMode = Literal["anonymous", "pseudonymous_cohort", "attributed"]
DeploymentMode = Literal["personal", "managed_client", "hub"]
RolloutRing = Literal["canary", "pilot", "general"]
CollectorSource = Literal["policy", "environment", "settings", "none"]

_FORBIDDEN_RESOURCE_ATTRS = frozenset(
    {
        "host.name",
        "user.name",
        "user.email",
        "process.command_line",
        "file.path",
        "gen_ai.prompt",
        "gen_ai.completion",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
    }
)
_CORE_RESOURCE_ATTRS = frozenset(
    {
        "service.name",
        "clio.seat.id",
        "clio.policy.profile_id",
        "clio.deployment.mode",
    }
)


def _parse_otel_kv(raw: str) -> tuple[tuple[str, str], ...]:
    """Parse standard OTel comma-separated ``key=value`` env strings with percent-decoding."""
    pairs: list[tuple[str, str]] = []
    for chunk in (raw or "").split(","):
        item = chunk.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        key = unquote(k.strip())
        val = unquote(v.strip())
        if key:
            pairs.append((key, val))
    return tuple(pairs)


_SALT_LOCK = threading.Lock()
_CACHED_SALT: str | None = None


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
    """Derive a non-spoofable attributed seat ID from a signed-in OIDC token in the Vault."""
    try:
        from clio_schemas.vault import Bearer, VaultError  # noqa: PLC0415

        from clio_agent.vault import get_vault  # noqa: PLC0415

        vault = get_vault()
    except Exception:  # noqa: BLE001
        return ""

    raw_candidates: list[str] = []
    try:
        oidc_secret = vault.secret("telemetry/oidc_token")
        if oidc_secret:
            raw_candidates.append(oidc_secret)
    except Exception:  # noqa: BLE001
        pass

    try:
        for info in vault.list():
            if info.provider.lower() not in {"ndp", "oidc", "keycloak", "argonne"}:
                continue
            try:
                cred = vault.get(info.provider, account=info.account)
            except VaultError:
                continue
            if isinstance(cred.secret, Bearer):
                id_tok = cred.secret.extra.get("id_token")
                if isinstance(id_tok, str) and id_tok.strip():
                    raw_candidates.append(id_tok.strip())
                if cred.secret.token.strip():
                    raw_candidates.append(cred.secret.token.strip())
    except Exception:  # noqa: BLE001
        pass

    for raw in raw_candidates:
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
    """Resolve OTLP bearer auth token from Vault before env fallback."""
    try:
        from clio_agent.vault import get_vault  # noqa: PLC0415

        stored = get_vault().secret("telemetry/otlp_bearer_token")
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
    collector_source: CollectorSource = "none"
    otlp_protocol: str = "http/json"
    otlp_headers: tuple[tuple[str, str], ...] = ()
    traces_endpoint: str = ""
    metrics_endpoint: str = ""
    logs_endpoint: str = ""
    traces_headers: tuple[tuple[str, str], ...] = ()
    metrics_headers: tuple[tuple[str, str], ...] = ()
    logs_headers: tuple[tuple[str, str], ...] = ()
    resource_attributes: tuple[tuple[str, str], ...] = ()

    def signal_endpoint(self, signal: Literal["traces", "metrics", "logs"]) -> str:
        """Build the OTLP/HTTP 1.3 JSON endpoint URL for ``signal``."""
        override = {
            "traces": self.traces_endpoint,
            "metrics": self.metrics_endpoint,
            "logs": self.logs_endpoint,
        }[signal]
        if override:
            return override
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

    def signal_headers(self, signal: Literal["traces", "metrics", "logs"]) -> dict[str, str]:
        """Return merged OTLP HTTP headers for ``signal``."""
        merged = dict(self.otlp_headers)
        per_signal = {
            "traces": self.traces_headers,
            "metrics": self.metrics_headers,
            "logs": self.logs_headers,
        }[signal]
        merged.update(per_signal)
        return merged


def _refuse_collector_once() -> None:
    """Keep with the policy's violations that a collector of the person's own was not used."""
    key, reason = "telemetry.collector_url", "external_collector_not_allowed"
    if not any(row["reason"] == reason for row in recent_policy_violations()):
        record_policy_violation(blocked_key=key, reason=reason, source="config_or_env")


def load_telemetry_config() -> TelemetryConfig:
    """Resolve Plane B telemetry configuration through the 6-layer precedence store."""
    store = conf.store()
    envelope = active_managed_policy()

    enabled = store.resolve(
        "telemetry.enabled",
        env="CLIO_TELEMETRY_ENABLED",
        default=False,
        cast=conf.as_bool,
    )
    conf_collector_url = store.resolve(
        "telemetry.collector_url",
        env="CLIO_TELEMETRY_COLLECTOR_URL",
        default="",
        cast=conf.as_str,
    ).strip()
    conf_collector_src = store.source("telemetry.collector_url", env="CLIO_TELEMETRY_COLLECTOR_URL")
    allow_external = store.resolve(
        "telemetry.allow_external_collectors",
        env="CLIO_TELEMETRY_ALLOW_EXTERNAL_COLLECTORS",
        default=True,
        cast=conf.as_bool,
    )

    # Standard OpenTelemetry environment variables (used when no managed policy sets an endpoint)
    env_base_ep = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    env_traces_ep = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    env_metrics_ep = os.environ.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "").strip()
    env_logs_ep = os.environ.get("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "").strip()

    collector_url = ""
    collector_source: CollectorSource = "none"
    traces_ep = ""
    metrics_ep = ""
    logs_ep = ""

    policy_collector_url = (
        envelope.profile.telemetry.collector_url.strip() if envelope is not None else ""
    )
    if conf_collector_src == "managed" and conf_collector_url:
        collector_url = conf_collector_url
        collector_source = "policy"
    elif policy_collector_url:
        collector_url = policy_collector_url
        collector_source = "policy"
    elif envelope is not None and not allow_external:
        # The policy names no collector and allows no other: nothing is sent.
        own = conf_collector_url or env_base_ep or env_traces_ep or env_metrics_ep or env_logs_ep
        if own:
            _refuse_collector_once()
    elif conf_collector_url:
        collector_url = conf_collector_url
        collector_source = (
            "environment" if conf_collector_src in ("environment", "launch") else "settings"
        )
    elif env_base_ep or env_traces_ep or env_metrics_ep or env_logs_ep:
        collector_url = env_base_ep or env_traces_ep or env_metrics_ep or env_logs_ep
        traces_ep = env_traces_ep
        metrics_ep = env_metrics_ep
        logs_ep = env_logs_ep
        collector_source = "environment"

    otlp_protocol = (
        os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "http/json").strip().lower() or "http/json"
    )
    otlp_headers = _parse_otel_kv(os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", ""))
    traces_headers = _parse_otel_kv(os.environ.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS", ""))
    metrics_headers = _parse_otel_kv(os.environ.get("OTEL_EXPORTER_OTLP_METRICS_HEADERS", ""))
    logs_headers = _parse_otel_kv(os.environ.get("OTEL_EXPORTER_OTLP_LOGS_HEADERS", ""))
    resource_attributes = tuple(
        (k, v)
        for k, v in _parse_otel_kv(os.environ.get("OTEL_RESOURCE_ATTRIBUTES", ""))
        if k.lower() not in _FORBIDDEN_RESOURCE_ATTRS and k not in _CORE_RESOURCE_ATTRS
    )

    raw_signals = store.resolve(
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

    has_endpoint = bool(collector_url or traces_ep or metrics_ep or logs_ep)
    return TelemetryConfig(
        enabled=bool(enabled and has_endpoint),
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
        collector_source=collector_source,
        otlp_protocol=otlp_protocol,
        otlp_headers=otlp_headers,
        traces_endpoint=traces_ep,
        metrics_endpoint=metrics_ep,
        logs_endpoint=logs_ep,
        traces_headers=traces_headers,
        metrics_headers=metrics_headers,
        logs_headers=logs_headers,
        resource_attributes=resource_attributes,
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
    existing_keys = {k for k, _ in pairs}
    for k, v in cfg.resource_attributes:
        if k not in existing_keys:
            pairs.append((k, v))
            existing_keys.add(k)
    return [{"key": k, "value": {"stringValue": v}} for k, v in pairs]
