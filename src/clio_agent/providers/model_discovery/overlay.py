"""The refresh overlay: read, dual-key lookup, atomic merge-write with delta
reporting (iowarp/clio-agent#1211).

Persisted to the user data dir (a JSON file sibling to the handshake's
``model_limits.json`` — see :mod:`clio_agent.providers.handshake.sources.db`),
read overlay-first / static-fallback by ``GET /v1/providers/{id}/models`` for
the CLI provider kinds ONLY (HTTP-backed providers always keep their live
handshake path — #1211 review D5) and consulted — never live-reprobed — by the
passive handshake seam (:mod:`clio_agent.providers.handshake.cli_catalog`).

No-silent-fallback (CLAUDE.md cleanup-program ground rule): a probe failure for
one provider NEVER clears that provider's existing overlay entry — the previous
good list plus a typed ``failed_reason`` are both recorded, and a malformed
on-disk overlay raises :class:`OverlayMalformedError` rather than silently
degrading to ``{}`` (the #1202 ``_read_mcp_yaml`` lesson). :func:`record_refresh`
also refuses to write a claimed-success-but-empty result (#1211 review R1) — a
bug upstream must not silently narrow the overlay to nothing.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_agent.platform_paths import atomic_replace
from clio_agent.providers.catalog import get_provider

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()

#: The Codex Direct transport's live backend model list (``providers.codex.model_list``).
CODEX_SOURCE = "codex_direct_model_list"
CLAUDE_CODE_SOURCE = "claude_code_catalog"
COPILOT_SOURCE = "copilot_list_models"
HTTP_SOURCE = "live_handshake"

#: Typed staleness reasons, in the ``stream_fallback`` reason-catalog style: the
#: code is the queryable fact, the sentence is what a human reads. The overlay is
#: a CACHE of discovery evidence and caches are accelerators, never truth — an
#: entry served past its freshness window, or one whose last refresh failed, is
#: still served (the documented no-silent-fallback contract keeps the prior good
#: list) but is never presented as fresh.
OVERLAY_STALENESS_REASONS: dict[str, str] = {
    "overlay_age_exceeded_ttl": (
        "this catalog was discovered longer ago than providers.model_catalog_ttl_s; it is "
        "still served, but an account's served models may have changed since. Run an "
        "explicit model refresh to re-evidence it"
    ),
    "overlay_refresh_failed": (
        "the most recent refresh for this provider failed, so the PREVIOUS discovered list "
        "is being served rather than cleared; it is prior evidence, not current evidence"
    ),
    "overlay_generated_at_unreadable": (
        "this catalog carries no readable discovery timestamp, so its age cannot be "
        "checked; it is treated as unverified rather than assumed fresh"
    ),
    "overlay_account_changed": (
        "the account this catalog was read under has signed out or changed since; it "
        "describes the previous account until a refresh re-reads it under the new one"
    ),
}


def overlay_staleness_ttl_s() -> float:
    """Seconds a discovered model catalog is considered fresh (``0`` disables the check)."""

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    return conf.resolve(
        "providers.model_catalog_ttl_s",
        env="CLIO_MODEL_CATALOG_TTL_S",
        default=86400.0,
        cast=conf.as_float,
    )


def _staleness_reason(code: str, **fields: Any) -> dict[str, Any]:
    """Build one typed staleness marker, rejecting an uncatalogued code."""

    if code not in OVERLAY_STALENESS_REASONS:
        raise ValueError(f"Unknown overlay staleness reason: {code}")
    return {"reason": code, "description": OVERLAY_STALENESS_REASONS[code], **fields}


def entry_staleness(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return a typed staleness marker for one overlay entry, or ``None`` when fresh.

    Consulted at READ time rather than only at write time: an entry that was
    fresh when it was written goes stale by the passage of time, and nothing
    re-examines it until something asks. A failed refresh outranks age, because
    "the last attempt to re-evidence this failed" is the more actionable fact.
    """

    failed = str(entry.get("failed_reason") or "")
    if failed:
        return _staleness_reason(
            "overlay_refresh_failed",
            failed_reason=failed,
            last_attempt_at=str(entry.get("last_attempt_at") or ""),
            generated_at=str(entry.get("generated_at") or ""),
        )
    account_changed_at = str(entry.get("account_changed_at") or "")
    if account_changed_at:
        return _staleness_reason(
            "overlay_account_changed",
            account_changed_at=account_changed_at,
            generated_at=str(entry.get("generated_at") or ""),
        )
    ttl = overlay_staleness_ttl_s()
    if ttl <= 0:
        return None
    generated_at = str(entry.get("generated_at") or "")
    try:
        produced = datetime.fromisoformat(generated_at)
    except ValueError:
        return _staleness_reason("overlay_generated_at_unreadable", generated_at=generated_at)
    if produced.tzinfo is None:
        produced = produced.replace(tzinfo=timezone.utc)
    age_s = (datetime.now(timezone.utc) - produced).total_seconds()
    if age_s <= ttl:
        return None
    return _staleness_reason(
        "overlay_age_exceeded_ttl",
        generated_at=generated_at,
        age_s=round(age_s, 3),
        ttl_s=ttl,
    )


class OverlayMalformedError(RuntimeError):
    """The on-disk model-catalog overlay exists but is not a valid JSON object.

    Raised instead of silently degrading to ``{}`` (the #1202 ``_read_mcp_yaml``
    lesson). The diagnostic ``GET``/``POST`` routes let this surface as a typed
    HTTP error; the passive/ambient handshake read path
    (:mod:`clio_agent.providers.handshake.cli_catalog`) catches it and falls back
    to the static registry catalog, documenting that decision explicitly.
    """


class OverlayUnreadableError(OverlayMalformedError):
    """The on-disk overlay file exists but could not even be READ (I/O error).

    Distinct from a malformed-CONTENT overlay (#1211 review N1): a permission
    error, a locked file, or a transient disk fault is an ENVIRONMENTAL failure,
    not evidence the JSON itself is corrupt. Subclasses :class:`OverlayMalformedError`
    so every existing ``except OverlayMalformedError`` catch site keeps working
    unchanged; callers that need to tell the two apart can ``isinstance`` check.
    """


@dataclass
class ProviderDiscoveryResult:
    """One provider's discovery outcome — the ``POST .../refresh`` per-row shape.

    ``discovered`` and ``default_model`` are only meaningful when
    ``failed_reason`` is unset; a failed probe carries an empty ``discovered``
    list and :func:`record_refresh` keeps whatever the overlay already held.
    """

    provider: str
    discovered: list[dict[str, Any]]
    source: str
    default_model: str = ""
    #: Explanation when the CLI's own default could not be matched to a
    #: validated model. No candidate is promoted to default in that case.
    default_model_reason: str = ""
    failed_reason: str | None = None
    #: Individually-rejected candidates on an otherwise-successful discovery run
    #: — informational, never silently dropped. Claude Code uses documented
    #: minimum client versions from its maintained catalog, without model probes.
    rejected: list[dict[str, str]] = field(default_factory=list)
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def overlay_path() -> Path:
    """The writable overlay file: ``CLIO_MODEL_CATALOG`` env override, else the
    user data dir — a sibling of the handshake's ``model_limits.json``
    (:func:`clio_agent.providers.handshake.sources.db.db_path`)."""
    from clio_agent import (
        conf,  # noqa: PLC0415 - avoid import cycle at module load
        paths,  # noqa: PLC0415 - avoid import cycle at module load
    )

    override = conf.resolve(
        "paths.model_catalog", env="CLIO_MODEL_CATALOG", default="", cast=conf.as_str
    ).strip()
    if override:
        return Path(override).expanduser()
    return paths.user_data_dir() / "model_catalog.json"


def read_overlay() -> dict[str, dict[str, Any]]:
    """Return the raw overlay dict (``{}`` when the file is absent).

    Raises :class:`OverlayUnreadableError` when the file exists but a plain read
    fails (I/O error — #1211 N1), or :class:`OverlayMalformedError` when it reads
    fine but is not valid JSON / not a JSON object. Never silently swallowed to
    ``{}`` in either case.
    """
    path = overlay_path()
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OverlayUnreadableError(f"model catalog overlay unreadable at {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise OverlayMalformedError(
            f"model catalog overlay at {path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise OverlayMalformedError(
            f"model catalog overlay at {path} must be a JSON object keyed by provider id"
        )
    return data


def overlay_models_wire(provider_id: str, provider_kind: str) -> dict[str, Any] | None:
    """Return the overlay-first ``{"models", "source", ...}`` wire dict, or ``None``.

    Looks up by preset id first, then bare provider_kind.
    ``None`` means "no usable overlay entry" (absent, or present with an empty
    ``models`` list because this provider has never successfully discovered) —
    callers fall back to the static catalog. Propagates
    :class:`OverlayMalformedError` for a corrupt on-disk file (never silently {}).

    A served-but-stale entry carries a typed ``staleness`` marker
    (:func:`entry_staleness`) so a cached catalog is never handed to a caller as
    if it were current. It is still SERVED — the documented contract keeps the
    prior good list rather than clearing it — but the caller can see, and say,
    that it is prior evidence.
    """
    db = read_overlay()
    entry = db.get(provider_id) or db.get(provider_kind)
    if not isinstance(entry, dict):
        return None
    models = entry.get("models")
    if not isinstance(models, list) or not models:
        return None
    wire: dict[str, Any] = {
        "models": models,
        "source": str(entry.get("source") or "overlay"),
        # Migrate overlays written by the retired Claude cost-policy layer:
        # ``cli_default`` contains the actual account-discovered default.
        "default_model": str(entry.get("cli_default") or entry.get("default_model") or ""),
        "generated_at": str(entry.get("generated_at") or ""),
    }
    staleness = entry_staleness(entry)
    if staleness is not None:
        wire["staleness"] = staleness
    if entry.get("rejected"):
        wire["rejected"] = entry["rejected"]
    return wire


def overlay_default_model(provider_id: str, provider_kind: str) -> str:
    """Return the overlay's discovered ``default_model`` for a provider, or ``""``.

    Consulted by surfaces that pick a model with no explicit request — the
    provider-list ``default_model`` row and an omitted-model bind (#1211 review
    D2) — so they follow the CLI's OWN live default (once a refresh has run)
    instead of the frozen static ``suggested_model``. A malformed overlay
    degrades to ``""`` here (never crashes a listing/bind path); the failure is
    logged, never silent.
    """
    try:
        db = read_overlay()
    except OverlayMalformedError as exc:
        logger.warning("model catalog overlay malformed reading default_model: %s", exc)
        return ""
    entry = db.get(provider_id) or db.get(provider_kind)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("cli_default") or entry.get("default_model") or "")


def stored_vault_api_key(provider_id: str) -> str:
    """Return a saved API key for ``provider_id`` from the Vault (never reads env)."""
    from clio_schemas.vault import ApiKey, Bearer, VaultError  # noqa: PLC0415

    from clio_agent.vault import get_vault  # noqa: PLC0415

    vault = get_vault()
    if vault.catalog.get(provider_id) is not None:
        try:
            cred = vault.get(provider_id, account="default")
            if isinstance(cred.secret, ApiKey) and cred.secret.key.strip():
                return cred.secret.key.strip()
            if isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                return cred.secret.token.strip()
        except VaultError:
            pass
    try:
        stored = vault.secret(f"provider-key/{provider_id}")
        if stored and stored.strip():
            return stored.strip()
    except VaultError:
        pass
    return ""


def resolve_cloud_api_key(provider_id: str) -> str:
    """Resolve a cloud provider's API key: saved Vault key, then dedicated env var / ``CLIO_LM_API_KEY``.

    Keyed by ``provider_id``, never by ``provider_kind``: nine catalog
    providers share the kind ``"openai"`` (llama.cpp, vLLM, OpenRouter, Azure
    OpenAI, ...), and resolving by kind previously gave openrouter and
    nvidia_nim the literal OpenAI provider's ``OPENAI_API_KEY`` instead of
    their own ``OPENROUTER_API_KEY`` / ``NVIDIA_NIM_API_KEY`` (model-
    capabilities brief Part 3). An unrecognized ``provider_id`` has no
    dedicated env var and falls through to the generic ``CLIO_LM_API_KEY``,
    same as a recognized provider with none declared.
    """
    from clio_agent.vault import get_vault  # noqa: PLC0415

    saved = stored_vault_api_key(provider_id)
    if saved:
        return saved
    vault = get_vault()
    if vault.identity.role == "site" or not vault.settings.policy.allow_env_credential_seeding:
        return ""
    provider = get_provider(provider_id)
    env_name = (provider.api_key_env or "") if provider is not None else ""
    key = os.environ.get(env_name, "").strip() if env_name else ""
    return key or os.environ.get("CLIO_LM_API_KEY", "").strip()


def attach_context_limits(
    discovered: list[dict[str, Any]], provider_kind: str
) -> list[dict[str, Any]]:
    """Resolve + attach each discovered model's context/output limits (#1211 D4).

    Calls the SAME cascade the handshake's ``enrich_capabilities`` step would
    (models.dev -> litellm catalog -> local DB) but does it ONCE, here, at
    explicit refresh time, and persists the result (a hit OR a definitive miss)
    onto the overlay row. :class:`~clio_agent.providers.handshake.cli_catalog.
    CliCatalogHandshake` then reads it back pre-filled and skips the cascade
    entirely on every later passive/ambient handshake call (connect, doctor, a
    bind) — closing the REAL cost D4 identifies: the cascade attempting a
    models.dev fetch (network-timeout-bounded, not instant) on every one of
    those calls when its on-disk cache happens to be stale, regardless of which
    model id is being resolved.
    """
    from clio_agent.providers.handshake.sources import (  # noqa: PLC0415
        resolve_context,
        resolve_output_limit,
    )

    enriched: list[dict[str, Any]] = []
    for m in discovered:
        row: dict[str, Any] = dict(m)
        model_id = str(row.get("id") or "")
        window, source = resolve_context(model_id, provider_kind)
        row["context_window"] = window
        row["context_source"] = source
        row["output_limit"] = resolve_output_limit(model_id, provider_kind)
        enriched.append(row)
    return enriched


def record_refresh(result: ProviderDiscoveryResult) -> dict[str, Any]:
    """Merge one provider's discovery result into the overlay; return its wire row.

    A probe failure (``result.failed_reason`` set, ``discovered`` empty) NEVER
    clears an existing ``models`` entry — the prior good list is kept verbatim
    and the failure is recorded alongside it (no-silent-fallback). A successful
    discovery overwrites ``models``/``source``/``default_model``/``generated_at``
    and clears any stale ``failed_reason``. ``added``/``removed``/``unchanged``
    are the model-id delta against whatever the entry held before this call —
    empty added/removed on a failed probe, since the served list didn't change.

    Refuses (raises :class:`ValueError`) a result that claims success (no
    ``failed_reason``) but carries an empty ``discovered`` list — a write-boundary
    guard (#1211 review R1): a caller bug upstream must not silently narrow the
    overlay to nothing. Propagates :class:`OverlayMalformedError` — a refresh
    cannot safely read-modify-write onto a corrupt file; it must surface, never
    silently discard whatever other providers' good data the file held.
    """
    if not result.failed_reason and not result.discovered:
        raise ValueError(
            f"record_refresh: provider={result.provider!r} claims success (no "
            "failed_reason) but discovered=[] -- refusing to write an empty "
            "models list (write-boundary guard, #1211 R1)"
        )
    path = overlay_path()
    with _LOCK:
        db = read_overlay()
        previous = db.get(result.provider)
        previous_models = previous.get("models") if isinstance(previous, dict) else None
        previous_ids = {
            str(m["id"]) for m in (previous_models or []) if isinstance(m, dict) and m.get("id")
        }
        entry: dict[str, Any] = dict(previous) if isinstance(previous, dict) else {}
        if result.failed_reason:
            entry["failed_reason"] = result.failed_reason
            entry["last_attempt_at"] = result.generated_at
            new_ids = previous_ids  # nothing served changes on a failed probe
        else:
            entry["models"] = result.discovered
            entry["source"] = result.source
            entry["default_model"] = result.default_model
            entry["generated_at"] = result.generated_at
            entry.pop("failed_reason", None)
            entry.pop("account_changed_at", None)
            if result.default_model_reason:
                entry["default_model_reason"] = result.default_model_reason
            else:
                entry.pop("default_model_reason", None)
            if result.rejected:
                entry["rejected"] = result.rejected  # #1211 N3: persisted, not just in the wire row
            else:
                entry.pop("rejected", None)
            # A live provider check owns the default. Compiled-in aliases are
            # candidates only and must never silently replace the account's
            # discovered choice.
            entry.pop("cli_default", None)
            new_ids = {str(m["id"]) for m in result.discovered if m.get("id")}
        db[result.provider] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        # #1211 review R7: a uuid-suffixed temp name so two concurrent refreshes
        # (or a refresh racing a stray writer) never collide on the same tmp file.
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(db, indent=1, sort_keys=True), encoding="utf-8")
        # #1... (W... follow-up): a plain ``tmp.replace(path)`` intermittently raised
        # PermissionError on Windows (WinError 5/32 -- a transient sharing race with
        # a concurrent reader/AV scan), never on POSIX. atomic_replace retries only
        # that specific transient race; a durable permission failure still raises.
        atomic_replace(tmp, path)

    wire: dict[str, Any] = {
        "provider": result.provider,
        "discovered": entry.get("models", []),
        "source": entry.get("source", result.source),
        "default_model": entry.get("default_model", ""),
        "generated_at": result.generated_at,
        "added": sorted(new_ids - previous_ids),
        "removed": sorted(previous_ids - new_ids),
        "unchanged": sorted(new_ids & previous_ids),
    }
    if result.failed_reason:
        wire["failed_reason"] = result.failed_reason
    # A FAILED refresh keeps the prior list per the documented contract -- but the
    # row it returns must say so. Serving a retained list with no marker is how a
    # stale catalog passes for a fresh one.
    staleness = entry_staleness(entry)
    if staleness is not None:
        wire["staleness"] = staleness
    if entry.get("default_model_reason"):
        wire["default_model_reason"] = entry["default_model_reason"]
    if entry.get("rejected"):
        wire["rejected"] = entry["rejected"]
    return wire


def update_entry_fields(provider: str, fields: Mapping[str, Any]) -> None:
    """Merge ``fields`` into one provider's existing overlay entry (atomic write).

    For small per-entry facts that are not a discovery result (e.g. a last-good
    list's ``confirmed_at``). A missing entry is left alone; a malformed overlay
    propagates :class:`OverlayMalformedError`, never silently rewritten.
    """
    path = overlay_path()
    with _LOCK:
        db = read_overlay()
        entry = db.get(provider)
        if not isinstance(entry, dict):
            return
        db[provider] = {**entry, **fields}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(db, indent=1, sort_keys=True), encoding="utf-8")
        atomic_replace(tmp, path)


__all__ = [
    "CODEX_SOURCE",
    "CLAUDE_CODE_SOURCE",
    "COPILOT_SOURCE",
    "HTTP_SOURCE",
    "OVERLAY_STALENESS_REASONS",
    "OverlayMalformedError",
    "OverlayUnreadableError",
    "ProviderDiscoveryResult",
    "attach_context_limits",
    "entry_staleness",
    "overlay_staleness_ttl_s",
    "overlay_default_model",
    "overlay_models_wire",
    "overlay_path",
    "read_overlay",
    "record_refresh",
    "resolve_cloud_api_key",
    "update_entry_fields",
]
