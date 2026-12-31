"""OS-managed policy loader (MDM, system files, Hub enrollment cache).

Resolves the highest-precedence policy envelope in deterministic order:
1. ``CLIO_MANAGED_POLICY_PATH`` (explicit path for isolated/QA runs)
2. Windows: ``HKLM\\SOFTWARE\\Policies\\IOWarp\\CLIO`` then
   ``%ProgramData%\\IOWarp\\CLIO\\policy.{yaml,yml,json}``
   macOS: ``/Library/Managed Preferences/ai.iowarp.clio.plist`` then
   ``/Library/Application Support/IOWarp/CLIO/policy.{yaml,yml,json}``
   Linux: ``/etc/clio-agent/policy.{yaml,yml,json}`` + ``/etc/clio-agent/policy.d/*.yaml``
3. Hub enrollment cache: ``<data_dir>/policy/enrolled.json``

Integrity: when ``sha256`` is supplied in the envelope, it is checked against
the canonical JSON of ``{profile, locked, defaults}``; tampered envelopes are
rejected with a structured warning instead of silently accepted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import plistlib
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from clio_agent import paths
from clio_agent.runtime.certificates import tls_context

if TYPE_CHECKING:
    from clio_schemas.policy_profile import PolicyDeliverySource, PolicyEnvelope, PolicyProfile

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_CACHED_LOADED = False
_CACHED_ENVELOPE: PolicyEnvelope | None = None
_CACHED_SOURCE_PATH: str = ""


def canonical_policy_sha256(
    profile: PolicyProfile,
    locked: Mapping[str, Any],
    defaults: Mapping[str, Any],
) -> str:
    """Compute canonical SHA-256 hex digest over profile + compiled locks/defaults."""
    payload = {
        "profile": profile.model_dump(mode="json"),
        "locked": dict(sorted(locked.items())),
        "defaults": dict(sorted(defaults.items())),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _strip_deprecated_policy_fields(
    data: Mapping[str, Any],
    *,
    source: PolicyDeliverySource,
) -> tuple[dict[str, Any], bool]:
    """Strip retired policy fields from older managed policy documents before validation."""
    cleaned: dict[str, Any] = dict(data)
    dropped = False

    def _strip_secret_storage(container: Mapping[str, Any]) -> dict[str, Any]:
        nonlocal dropped
        copy = dict(container)
        sec = copy.get("security")
        if isinstance(sec, Mapping):
            sec_copy = dict(sec)
            ss = sec_copy.get("secret_storage")
            if isinstance(ss, Mapping) and "allowed_issuer_locations" in ss:
                ss_copy = dict(ss)
                ss_copy.pop("allowed_issuer_locations", None)
                sec_copy["secret_storage"] = ss_copy
                copy["security"] = sec_copy
                dropped = True
        return copy

    cleaned = _strip_secret_storage(cleaned)
    if isinstance(cleaned.get("profile"), Mapping):
        cleaned["profile"] = _strip_secret_storage(cleaned["profile"])

    for map_key in ("locked", "defaults", "lock_reasons"):
        raw_map = cleaned.get(map_key)
        if isinstance(raw_map, Mapping) and "secrets.allowed_issuer_locations" in raw_map:
            map_copy = dict(raw_map)
            map_copy.pop("secrets.allowed_issuer_locations", None)
            cleaned[map_key] = map_copy
            dropped = True

    if dropped:
        logger.info(
            "managed_policy_deprecated_field_dropped field=allowed_issuer_locations source=%s",
            source,
        )
    return cleaned, dropped


def _parse_policy_document(
    data: Mapping[str, Any],
    *,
    source: PolicyDeliverySource,
) -> PolicyEnvelope | None:
    """Parse either a full ``PolicyEnvelope`` or a raw ``PolicyProfile`` + optional locks."""
    # A broken schema installation must not be logged as a bad policy and ignored.
    try:
        from clio_schemas.policy_profile import PolicyEnvelope, PolicyProfile  # noqa: PLC0415
    except ImportError:
        raise
    except Exception as exc:
        raise ImportError("Could not initialize managed policy schemas") from exc

    if not isinstance(data, Mapping) or not data:
        return None
    cleaned, dropped = _strip_deprecated_policy_fields(data, source=source)
    if "profile" in cleaned and isinstance(cleaned["profile"], Mapping):
        raw = dict(cleaned)
        raw.setdefault("source", source)
        envelope = PolicyEnvelope.model_validate(raw)
        if envelope.sha256:
            expected = canonical_policy_sha256(envelope.profile, envelope.locked, envelope.defaults)
            if envelope.sha256.lower() != expected.lower():
                raw_matches = False
                if dropped:
                    orig_payload = {
                        "profile": dict(data["profile"]),
                        "locked": dict(sorted((data.get("locked") or {}).items()))
                        if isinstance(data.get("locked"), Mapping)
                        else {},
                        "defaults": dict(sorted((data.get("defaults") or {}).items()))
                        if isinstance(data.get("defaults"), Mapping)
                        else {},
                    }
                    orig_sha = hashlib.sha256(
                        json.dumps(orig_payload, sort_keys=True, separators=(",", ":")).encode(
                            "utf-8"
                        )
                    ).hexdigest()
                    raw_matches = envelope.sha256.lower() == orig_sha.lower()
                if not raw_matches:
                    logger.warning(
                        "managed_policy_rejected reason=sha256_mismatch source=%s expected=%s got=%s",
                        source,
                        expected,
                        envelope.sha256,
                    )
                    return None
        return envelope

    # Allow raw PolicyProfile YAML/JSON (compile via PolicyFactory).
    if "profile_id" in cleaned and "name" in cleaned and "version" in cleaned:
        from clio_agent.policy.factory import PolicyFactory  # noqa: PLC0415

        profile = PolicyProfile.model_validate(dict(cleaned))
        return PolicyFactory.compile(profile, source=source)

    # Allow simple flat {locked: {...}, defaults: {...}} system file for quick IT drops.
    if "locked" in cleaned or "defaults" in cleaned:
        locked = (
            dict(cleaned.get("locked") or {}) if isinstance(cleaned.get("locked"), Mapping) else {}
        )
        defaults = (
            dict(cleaned.get("defaults") or {})
            if isinstance(cleaned.get("defaults"), Mapping)
            else {}
        )
        lock_reasons = (
            {str(k): str(v) for k, v in cleaned["lock_reasons"].items()}
            if isinstance(cleaned.get("lock_reasons"), Mapping)
            else {}
        )
        profile = PolicyProfile(
            profile_id=str(cleaned.get("profile_id") or "managed-system-policy"),
            name=str(cleaned.get("name") or "Managed Policy"),
            version=str(cleaned.get("version") or "1"),
            organization=str(cleaned.get("organization") or ""),
            contact_email=str(cleaned.get("contact_email") or ""),
            reason=str(cleaned.get("reason") or "Locked by organizational policy"),
        )
        return PolicyEnvelope(
            profile=profile,
            source=source,
            locked=locked,
            defaults=defaults,
            lock_reasons=lock_reasons,
            sha256=canonical_policy_sha256(profile, locked, defaults),
        )
    return None


def _read_yaml_or_json(path: Path) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            parsed = json.loads(text)
        else:
            parsed = yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        logger.warning("managed_policy_read_failed path=%s error=%r", path, exc)
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _read_windows_registry() -> Mapping[str, Any] | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg  # noqa: PLC0415

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\IOWarp\CLIO") as key:
            locked: dict[str, Any] = {}
            idx = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if name == "PolicyJson" and isinstance(value, str):
                    parsed = json.loads(value)
                    if isinstance(parsed, Mapping):
                        return parsed
                elif name == "PolicyPath" and isinstance(value, str):
                    doc = _read_yaml_or_json(Path(value))
                    if doc is not None:
                        return doc
                else:
                    locked[str(name)] = value
            if locked:
                return {"locked": locked}
    except OSError:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("managed_policy_winreg_failed error=%r", exc)
    return None


def _read_macos_mdm_plist() -> Mapping[str, Any] | None:
    if sys.platform != "darwin":
        return None
    plist_path = Path("/Library/Managed Preferences/ai.iowarp.clio.plist")
    if not plist_path.is_file():
        return None
    try:
        with plist_path.open("rb") as fh:
            parsed = plistlib.load(fh)
        return parsed if isinstance(parsed, Mapping) else None
    except (OSError, ValueError) as exc:
        logger.warning("managed_policy_plist_failed path=%s error=%r", plist_path, exc)
        return None


def _system_file_candidates() -> list[Path]:
    if sys.platform == "win32":
        prog = os.environ.get("ProgramData") or r"C:\ProgramData"
        base = Path(prog) / "IOWarp" / "CLIO"
        return [base / "policy.yaml", base / "policy.yml", base / "policy.json"]
    if sys.platform == "darwin":
        base = Path("/Library/Application Support/IOWarp/CLIO")
        return [base / "policy.yaml", base / "policy.yml", base / "policy.json"]
    base = Path("/etc/clio-agent")
    return [base / "policy.yaml", base / "policy.yml", base / "policy.json"]


def load_managed_policy() -> tuple[PolicyEnvelope | None, str]:
    """Discover and validate the active managed policy envelope and its source path."""
    explicit = (os.environ.get("CLIO_MANAGED_POLICY_PATH") or "").strip()
    if explicit:
        path = Path(explicit)
        doc = _read_yaml_or_json(path)
        if doc is not None:
            try:
                env = _parse_policy_document(doc, source="system_file")
                if env is not None:
                    return env, str(path)
            except ImportError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("managed_policy_invalid path=%s error=%r", path, exc)
        return None, ""

    # OS MDM layer
    mdm_doc = _read_windows_registry() if sys.platform == "win32" else _read_macos_mdm_plist()
    if mdm_doc is not None:
        try:
            env = _parse_policy_document(mdm_doc, source="os_mdm")
            if env is not None:
                return env, "os_mdm"
        except ImportError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("managed_policy_mdm_invalid error=%r", exc)

    # System file layer
    for candidate in _system_file_candidates():
        doc = _read_yaml_or_json(candidate)
        if doc is not None:
            try:
                env = _parse_policy_document(doc, source="system_file")
                if env is not None:
                    return env, str(candidate)
            except ImportError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("managed_policy_invalid path=%s error=%r", candidate, exc)

    # Hub enrollment cache
    try:
        enrolled = paths.user_data_dir() / "policy" / "enrolled.json"
        doc = _read_yaml_or_json(enrolled)
        if doc is not None:
            env = _parse_policy_document(doc, source="hub_enrollment")
            if env is not None:
                return env, str(enrolled)
    except ImportError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("managed_policy_enrolled_skipped error=%r", exc)

    return None, ""


def active_managed_policy() -> PolicyEnvelope | None:
    """Return the cached active managed policy envelope (or None)."""
    global _CACHED_LOADED, _CACHED_ENVELOPE, _CACHED_SOURCE_PATH  # noqa: PLW0603
    with _CACHE_LOCK:
        if not _CACHED_LOADED:
            _CACHED_ENVELOPE, _CACHED_SOURCE_PATH = load_managed_policy()
            _CACHED_LOADED = True
        return _CACHED_ENVELOPE


def active_managed_policy_source_path() -> str:
    """Return the file/registry source path for the active managed policy."""
    active_managed_policy()
    with _CACHE_LOCK:
        return _CACHED_SOURCE_PATH


def _terms(envelope: PolicyEnvelope | None) -> tuple[Any, ...] | None:
    """What ``envelope`` asks for, without when or how it arrived (None for no policy)."""
    return None if envelope is None else (envelope.profile, envelope.locked, envelope.defaults)


def reload_managed_policy() -> PolicyEnvelope | None:
    """Clear cache and re-read managed policy from OS/system/Hub.

    The token vault is opened again only when the policy says something else than before.
    Every read of the settings comes through here, and the open vault holds what no file has:
    the secrets of a server that keeps them in memory, and the key of an unlocked one.
    """
    global _CACHED_LOADED, _CACHED_ENVELOPE, _CACHED_SOURCE_PATH  # noqa: PLW0603
    with _CACHE_LOCK:
        before = _terms(_CACHED_ENVELOPE)
        _CACHED_ENVELOPE, _CACHED_SOURCE_PATH = load_managed_policy()
        _CACHED_LOADED = True
        env = _CACHED_ENVELOPE
    if _terms(env) == before:
        return env
    try:
        from clio_agent.vault import reset_vault  # noqa: PLC0415

        reset_vault()
    except Exception:  # noqa: BLE001
        pass
    return env


def _parse_optional_ttl_s(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 60 else None


def active_secret_storage_policy() -> tuple[Any, bool]:
    """Return ``(SecretStoragePolicy, policy_locked)`` from the active managed policy/config."""
    from clio_schemas.secret_storage import SecretStoragePolicy  # noqa: PLC0415

    env = active_managed_policy()
    if env is not None:
        ss = env.profile.security.secret_storage
        locked = env.locked
        mode = str(locked.get("secrets.mode", ss.mode))
        forbid_plain = bool(
            locked.get("secrets.forbid_plaintext_file_fallback", ss.forbid_plaintext_file_fallback)
        )
        allow_env = bool(
            locked.get("secrets.allow_env_credential_seeding", ss.allow_env_credential_seeding)
        )
        require_revoke = bool(
            locked.get("secrets.require_revoke_on_signout", ss.require_revoke_on_signout)
        )
        allow_remote = bool(
            locked.get(
                "secrets.allow_remote_grant_forwarding",
                ss.allow_remote_grant_forwarding,
            )
        )
        max_remote_ttl = _parse_optional_ttl_s(
            locked.get("secrets.max_remote_grant_ttl_s", ss.max_remote_grant_ttl_s)
        )
        is_locked = any(k.startswith("secrets.") for k in locked)
        return (
            SecretStoragePolicy(
                mode=mode,  # type: ignore[arg-type]
                forbid_plaintext_file_fallback=forbid_plain,
                allow_env_credential_seeding=allow_env,
                require_revoke_on_signout=require_revoke,
                allow_remote_grant_forwarding=allow_remote,
                max_remote_grant_ttl_s=max_remote_ttl,
            ),
            is_locked,
        )

    try:
        from clio_agent import conf  # noqa: PLC0415

        raw_mode = conf.resolve(
            "secrets.mode",
            env="CLIO_SECRETS_MODE",
            default="os_preferred",
            cast=conf.as_str,
        )
        mode = (
            raw_mode
            if raw_mode in {"os_preferred", "os_required", "encrypted_or_os"}
            else "os_preferred"
        )
        forbid_plain = bool(
            conf.resolve(
                "secrets.forbid_plaintext_file_fallback",
                env="CLIO_SECRETS_FORBID_PLAINTEXT_FILE_FALLBACK",
                default=False,
                cast=conf.as_bool,
            )
        )
        allow_env = bool(
            conf.resolve(
                "secrets.allow_env_credential_seeding",
                env="CLIO_SECRETS_ALLOW_ENV_CREDENTIAL_SEEDING",
                default=True,
                cast=conf.as_bool,
            )
        )
        require_revoke = bool(
            conf.resolve(
                "secrets.require_revoke_on_signout",
                env="CLIO_SECRETS_REQUIRE_REVOKE_ON_SIGNOUT",
                default=True,
                cast=conf.as_bool,
            )
        )
        allow_remote = bool(
            conf.resolve(
                "secrets.allow_remote_grant_forwarding",
                env="CLIO_SECRETS_ALLOW_REMOTE_GRANT_FORWARDING",
                default=True,
                cast=conf.as_bool,
            )
        )
        raw_max_ttl = conf.resolve(
            "secrets.max_remote_grant_ttl_s",
            env="CLIO_SECRETS_MAX_REMOTE_GRANT_TTL_S",
            default=None,
        )
        max_remote_ttl = _parse_optional_ttl_s(raw_max_ttl)
        return (
            SecretStoragePolicy(
                mode=mode,  # type: ignore[arg-type]
                forbid_plaintext_file_fallback=forbid_plain,
                allow_env_credential_seeding=allow_env,
                require_revoke_on_signout=require_revoke,
                allow_remote_grant_forwarding=allow_remote,
                max_remote_grant_ttl_s=max_remote_ttl,
            ),
            False,
        )
    except Exception:  # noqa: BLE001
        return SecretStoragePolicy(), False


def resolve_hub_enrollment_token() -> str:
    """Resolve the Hub policy-enrollment bearer token from the Vault or env."""
    try:
        from clio_agent.vault import get_vault  # noqa: PLC0415

        stored = get_vault().secret("hub/enrollment_token")
        if stored and stored.strip():
            return stored.strip()
    except Exception as exc:  # noqa: BLE001
        logger.debug("hub_enrollment_token_vault_unavailable error=%r", exc)
    return (os.environ.get("CLIO_HUB_ENROLLMENT_TOKEN") or "").strip()


def fetch_enrolled_policy(
    hub_url: str,
    *,
    seat_id: str = "",
    timeout_s: float = 5.0,
) -> PolicyEnvelope | None:
    """Poll ``GET <hub_url>/v1/org/policy`` using the SecretStore enrollment token.

    Persists the validated secret-free envelope to ``<data_dir>/policy/enrolled.json``
    and refreshes the in-process policy cache.
    """
    import httpx  # noqa: PLC0415

    base = hub_url.strip().rstrip("/")
    if not base:
        return None
    url = f"{base}/v1/org/policy"
    headers: dict[str, str] = {}
    token = resolve_hub_enrollment_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    params = {"seat_id": seat_id} if seat_id else None
    resp = httpx.get(url, params=params, headers=headers, timeout=timeout_s, verify=tls_context())
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, dict):
        return None
    envelope_doc = payload.get("envelope")
    if not isinstance(envelope_doc, dict):
        return None
    env = _parse_policy_document(envelope_doc, source="hub_enrollment")
    if env is None:
        return None
    enrolled_path = paths.user_data_dir() / "policy" / "enrolled.json"
    enrolled_path.parent.mkdir(parents=True, exist_ok=True)
    # Enrolled policy file is strictly secret-free: only the validated PolicyEnvelope JSON.
    enrolled_path.write_text(
        json.dumps(env.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    reload_managed_policy()
    return env


def locked_keys() -> dict[str, Any]:
    """Return compiled dot-path keys unconditionally locked by the active policy."""
    env = active_managed_policy()
    return dict(env.locked) if env is not None else {}


def managed_defaults() -> dict[str, Any]:
    """Return compiled dot-path keys set as org-recommended defaults."""
    env = active_managed_policy()
    return dict(env.defaults) if env is not None else {}


def is_key_locked(key: str) -> bool:
    """Return True if ``key`` is locked by the active managed policy."""
    env = active_managed_policy()
    if env is None:
        return False
    return key in env.locked


def lock_reason(key: str) -> str:
    """Return the human-readable reason ``key`` is locked (empty if unlocked)."""
    env = active_managed_policy()
    if env is None or key not in env.locked:
        return ""
    specific = env.lock_reasons.get(key)
    if specific:
        return specific
    org = env.profile.organization or env.profile.name
    base = env.profile.reason or f"Locked by {org} policy ({env.profile.profile_id})"
    if env.profile.contact_email:
        return f"{base}. Contact {env.profile.contact_email}."
    return base


_POLICY_VIOLATIONS: list[dict[str, Any]] = []


def record_policy_violation(*, blocked_key: str, reason: str, source: str) -> None:
    """Record a typed ``clio.policy.violation_blocked`` event for audit/telemetry."""
    entry = {
        "event": "clio.policy.violation_blocked",
        "blocked_key": blocked_key,
        "reason": reason,
        "source": source,
    }
    with _CACHE_LOCK:
        _POLICY_VIOLATIONS.append(entry)
        if len(_POLICY_VIOLATIONS) > 256:
            del _POLICY_VIOLATIONS[:-256]
    logger.warning(
        "clio.policy.violation_blocked key=%s reason=%s source=%s",
        blocked_key,
        reason,
        source,
    )


def recent_policy_violations() -> list[dict[str, Any]]:
    """Return recent blocked policy violations."""
    with _CACHE_LOCK:
        return list(_POLICY_VIOLATIONS)


__all__ = [
    "active_managed_policy",
    "active_managed_policy_source_path",
    "active_secret_storage_policy",
    "canonical_policy_sha256",
    "fetch_enrolled_policy",
    "is_key_locked",
    "load_managed_policy",
    "lock_reason",
    "locked_keys",
    "managed_defaults",
    "recent_policy_violations",
    "record_policy_violation",
    "reload_managed_policy",
    "resolve_hub_enrollment_token",
]
