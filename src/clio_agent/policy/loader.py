"""The managed policy in force on this computer.

The places a policy can come from, and their order, are :mod:`clio_agent.policy.sources`.

Integrity: when ``sha256`` is supplied in the envelope, it is checked against
the JSON of ``{profile, locked, defaults}`` as deployed, before any retired key
is dropped; an envelope that does not match is not used, and a notice says so. The digest has no key: it finds an accidental change,
and the operating system's permissions on the policy decide who can write it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from clio_agent.policy.sources import (
    VARIABLE,
    PolicyNotice,
    PolicyNoticeReason,
    policy_sources,
    what_is_wrong,
)

if TYPE_CHECKING:
    from clio_schemas.policy_profile import PolicyDeliverySource, PolicyEnvelope, PolicyProfile

logger = logging.getLogger(__name__)

#: The sentences around what is wrong with a policy CLIO may not start under. The app shows
#: them in the person's language and the middle as it is.
POLICY_REFUSED = "CLIO does not run without the managed policy of this computer."
POLICY_REMEDY = "Ask whoever manages this computer to fix the policy or to remove it."
#: The remedy where whoever starts CLIO named the policy.
VARIABLE_REMEDY = f"Correct {VARIABLE}, or start CLIO without it."

_CACHE_LOCK = threading.Lock()
_CACHED: LoadedPolicy | None = None


#: Settings a profile no longer has, by path, with the value each had by default. The digest of
#: ``clio.policy_profile.v1`` covers them: every CLIO that reads this schema fills them in.
_DIGEST_REMOVED: dict[str, Any] = {
    "rollout.ring_required": None,
    "rollout.canary_percent": 5,
    "rollout.pilot_percent": 25,
    "rollout.cohort_overrides": {},
    "workspace.require_data_classification": False,
    "workspace.default_classification": "public",
    "workspace.allowed_classifications": ["public", "restricted_research", "confidential"],
    "academic.disclosure_footer": False,
    "models.by_classification": {},
    "telemetry.max_tier": "metadata",
    "telemetry.product_metrics": True,
    "telemetry.domain_metrics": True,
    "provenance.agentic.allow_dev_factory": False,
    "provenance.agentic.native.path": "",
    "provenance.agentic.flowcept.privacy_tier": "metadata",
    "provenance.agentic.flowcept.settings_path": "",
    "provenance.artifacts.cmf.privacy_tier": "redacted",
    "provenance.artifacts.cmf.server_url": "",
    "provenance.artifacts.cmf.pipeline_name": "clio-agent",
}


def _at(document: Any, path: str, default: Any) -> Any:
    """The value of ``document`` at a dotted ``path``, or ``default``."""
    for key in path.split("."):
        if not isinstance(document, Mapping) or key not in document:
            return default
        document = document[key]
    return document


def _payload_sha256(profile: Any, locked: Any, defaults: Any) -> str:
    """Return the SHA-256 hex digest of the three parts an envelope's ``sha256`` covers."""
    payload = {"profile": profile, "locked": locked, "defaults": defaults}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def canonical_policy_sha256(
    profile: PolicyProfile,
    locked: Mapping[str, Any],
    defaults: Mapping[str, Any],
    *,
    deployed: Mapping[str, Any] | None = None,
) -> str:
    """Compute the canonical SHA-256 hex digest over profile + compiled locks/defaults.

    Args:
        profile: The profile, with every default filled in.
        locked: The compiled locked keys.
        defaults: The compiled default keys.
        deployed: The profile as an earlier CLIO wrote it, for the settings it no longer has.

    Returns:
        The digest, the same in every CLIO that reads ``clio.policy_profile.v1``.
    """
    full = profile.model_dump(mode="json")
    for path, default in _DIGEST_REMOVED.items():
        *above, last = path.split(".")
        inner = full
        for key in above:
            inner = inner.setdefault(key, {})
        inner[last] = _at(deployed, path, default)
    return _payload_sha256(full, dict(locked), dict(defaults))


def _digest_matches(data: Mapping[str, Any], envelope: PolicyEnvelope) -> bool:
    """Whether the envelope's ``sha256`` is that of the document as it was deployed.

    ``data`` is the document before any retired key was dropped. A document that leaves out
    values which are defaults is compared with its canonical form.
    """
    profile = data["profile"]
    deployed = _payload_sha256(profile, data.get("locked") or {}, data.get("defaults") or {})
    canonical = canonical_policy_sha256(
        envelope.profile, envelope.locked, envelope.defaults, deployed=profile
    )
    return envelope.sha256.lower() in (deployed, canonical)


def _strip_deprecated_policy_fields(
    data: Mapping[str, Any],
    *,
    source: PolicyDeliverySource,
) -> dict[str, Any]:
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
    return cleaned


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
    cleaned = _strip_deprecated_policy_fields(data, source=source)
    if "profile" in cleaned and isinstance(cleaned["profile"], Mapping):
        raw = dict(cleaned)
        raw.setdefault("source", source)
        envelope = PolicyEnvelope.model_validate(raw)
        if envelope.sha256 and not _digest_matches(data, envelope):
            raise ValueError(f"its sha256 does not match its content: {envelope.sha256}")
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


@dataclass(frozen=True)
class LoadedPolicy:
    """The managed policy of this computer.

    Attributes:
        envelope: The policy in force, or None.
        source_path: The file it came from, or ``os_mdm``.
        notices: What a person should know: a place that was passed over, could not be
            read, or can be changed by the person running CLIO.
        unusable: Why the policy that should apply cannot be used, in a sentence that names
            its place. CLIO does not start then.
        from_system: The operating system has a policy, also one that cannot be used.
    """

    envelope: PolicyEnvelope | None = None
    source_path: str = ""
    notices: tuple[PolicyNotice, ...] = ()
    unusable: str = ""
    from_system: bool = False


def load_managed_policy() -> LoadedPolicy:
    """Read the managed policy from the first place that holds one (:mod:`.sources`).

    That place decides: when its policy cannot be used, no other one stands in for it.
    """
    found, notices = policy_sources()
    if not found:
        return LoadedPolicy(notices=tuple(notices))
    source, *others = found
    envelope, error = None, source.error
    if source.document is not None:
        try:
            envelope = _parse_policy_document(source.document, source=source.delivery)
            error = "" if envelope is not None else "it names no policy"
        except ImportError:
            raise
        except Exception as exc:  # noqa: BLE001 - any bad policy is reported, never raised
            error = what_is_wrong(exc)
    if envelope is None:
        message = f"The policy in {source.where} cannot be used: {error}."
        notices.append(PolicyNotice(PolicyNoticeReason.policy_not_loaded, message, source.label))
        return LoadedPolicy(notices=tuple(notices), unusable=message, from_system=source.system)
    if source.changeable:
        message = (
            f"The policy in {source.where} can be changed by the person running CLIO, so it "
            "does not hold them to anything. Let only an administrator write the file and "
            "its folder."
        )
        notices.append(PolicyNotice(PolicyNoticeReason.policy_changeable, message, source.label))
    for other in others:
        message = (
            f"The policy in {other.where} was ignored, because the one in {source.where} applies."
        )
        notices.append(PolicyNotice(PolicyNoticeReason.policy_ignored, message, other.label))
    return LoadedPolicy(envelope, source.label, tuple(notices), from_system=source.system)


def _read_again() -> LoadedPolicy:
    """Read the policy into the cache, and log each notice when it is new.

    A policy that can no longer be used (a file somebody is writing, or broke) does not take
    the locks off a server that runs: the one read before it holds on.
    """
    global _CACHED  # noqa: PLW0603
    before = _CACHED
    loaded = load_managed_policy()
    if loaded.unusable and before is not None and before.envelope is not None:
        loaded = replace(loaded, envelope=before.envelope, source_path=before.source_path)
    _CACHED = loaded
    known = before.notices if before is not None else ()
    for notice in loaded.notices:
        if notice not in known:
            logger.warning(
                "managed_policy_notice reason=%s %s", notice.reason.value, notice.message
            )
    return loaded


def start_refusal() -> str:
    """Why CLIO may not start under this computer's managed policy, or ``""``.

    An organization that put a policy in place wants its rules to hold, so a policy that
    cannot be used stops CLIO instead of leaving every rule off.
    """
    policy = active_policy()
    if not policy.unusable:
        return ""
    return f"{POLICY_REFUSED} {policy.unusable} {policy_remedy()}"


def policy_remedy() -> str:
    """What to do about a policy that cannot be used."""
    return POLICY_REMEDY if active_policy().from_system else VARIABLE_REMEDY


def active_policy() -> LoadedPolicy:
    """Return this computer's managed policy, read once until the next reload."""
    with _CACHE_LOCK:
        return _CACHED if _CACHED is not None else _read_again()


def active_managed_policy() -> PolicyEnvelope | None:
    """Return the cached active managed policy envelope (or None)."""
    return active_policy().envelope


def active_managed_policy_source_path() -> str:
    """Return the file/registry source path for the active managed policy."""
    return active_policy().source_path


def managed_policy_notices() -> tuple[PolicyNotice, ...]:
    """Return what a person should know about this computer's managed policy."""
    from clio_agent.policy.administrators_hooks import administrators_hooks  # noqa: PLC0415
    from clio_agent.policy.earlier_sign_ins import earlier_sign_ins_notices  # noqa: PLC0415

    return (*active_policy().notices, *administrators_hooks()[1], *earlier_sign_ins_notices())


def _terms(envelope: PolicyEnvelope | None) -> tuple[Any, ...] | None:
    """What ``envelope`` asks for, without when or how it arrived (None for no policy)."""
    return None if envelope is None else (envelope.profile, envelope.locked, envelope.defaults)


def reload_managed_policy() -> PolicyEnvelope | None:
    """Clear cache and re-read managed policy from the OS and the system files.

    The token vault is opened again only when the policy says something else than before.
    Every read of the settings comes through here, and the open vault holds what no file has:
    the secrets of a server that keeps them in memory, and the key of an unlocked one.
    """
    with _CACHE_LOCK:
        before = _terms(_CACHED.envelope if _CACHED is not None else None)
        env = _read_again().envelope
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
    if env is None and active_policy().unusable:
        # Its rules for secrets are not known, so the strictest hold.
        strictest = SecretStoragePolicy(
            mode="os_required",
            forbid_plaintext_file_fallback=True,
            allow_env_credential_seeding=False,
            allow_remote_grant_forwarding=False,
        )
        return strictest, True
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
    "POLICY_REFUSED",
    "POLICY_REMEDY",
    "VARIABLE_REMEDY",
    "LoadedPolicy",
    "active_managed_policy",
    "active_managed_policy_source_path",
    "active_policy",
    "active_secret_storage_policy",
    "canonical_policy_sha256",
    "is_key_locked",
    "load_managed_policy",
    "lock_reason",
    "locked_keys",
    "managed_defaults",
    "managed_policy_notices",
    "recent_policy_violations",
    "record_policy_violation",
    "policy_remedy",
    "reload_managed_policy",
    "start_refusal",
]
