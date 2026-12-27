"""Pure spec → :class:`LMProviderConfig` resolution with cached handshake (design §3.3).

This is the owner module for turning a serializable :class:`~clio_agent.providers.
lm_spec.LMSpec` into a concrete, ready-to-run
:class:`~clio_agent.config.LMProviderConfig` **without** touching process-global
state. It closes the ``builders.py`` ``same_provider`` gap: a cross-provider
expert gets its own endpoint, its own handshake-discovered ``context_window`` /
context-aware ``max_tokens`` / reasoning + tool flags, and — at ``forward()`` —
its own freshly resolved credential.

The resolution is deliberately split in two, per Candidate 3's *credential
freshness* refinement (design §3.3):

* :func:`resolve_endpoint_and_handshake` — the **cheap, cache-backed** half:
  fill ``PROVIDER_DEFAULTS`` (endpoint / model / caps) exactly as
  :meth:`LMProviderConfig.__post_init__` does today but **without reading
  ``os.environ`` for the credential**, then fold a per-``(provider, model,
  api_base)`` handshake through the existing TTL cache
  (:func:`clio_agent.providers.handshake.run_handshake_sync`, which routes
  through :func:`handshake.cache.cached_or_run`). Safe to compute once at module
  ``__init__``. Returns a :class:`ResolvedLMSpec` holding a **key-less** config
  skeleton. On a failed / absent / model-unresolved handshake it falls back to
  the static ``PROVIDER_DEFAULTS`` caps **with a structured reason** attached to
  the result (no silent degradation — design's no-silent-fallback ground rule).

* :meth:`ResolvedLMSpec.materialize` — the **per-call** half: resolve the
  ``api_key`` *fresh* through a :class:`~clio_agent.providers.credentials.
  CredentialResolver` (tokens rotate mid-session) and return the fully-populated
  config. This is what the ``dspy.context(lm=create_lm(cfg))`` boundary consumes.

Both halves are pure and idempotent: no ``os.environ`` writes, no
``dspy.configure``, no shared-LM mutation. The only cross-call shared state
touched is the read-mostly, idempotent handshake TTL cache.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio_agent.providers.credentials import CredentialResolver
from clio_agent.providers.handshake import cache as _handshake_cache
from clio_agent.providers.handshake import run_handshake_sync

if TYPE_CHECKING:  # pragma: no cover - typing only
    from clio_agent.config import LMProviderConfig
    from clio_agent.providers.handshake.model import DiscoveredModel, HandshakeReport
    from clio_agent.providers.lm_spec import LMSpec

__all__ = [
    "ResolvedLMSpec",
    "resolve_endpoint_and_handshake",
    "HANDSHAKE_FALLBACK_REASONS",
    "handshake_fallback_payload",
]

# Sentinel written into the skeleton's ``api_key`` at construction time so
# ``LMProviderConfig.__post_init__`` sees a non-empty key and SKIPS its
# credential resolution (which would read ``os.environ`` / mint a token). The
# skeleton is meant to be key-less; :meth:`ResolvedLMSpec.materialize` supplies
# the real credential fresh per call. Non-empty and unmistakable.
_CRED_DEFERRED_SENTINEL = "\x00clio-cred-deferred\x00"


# Audited catalog of reasons an expert's LM config fell back to the static
# ``PROVIDER_DEFAULTS`` caps instead of handshake-discovered ones. Same shape /
# discipline as ``gact.runtime.capabilities._STREAM_FALLBACK_REASON_DEFINITIONS``:
# a typed reason with a category, recovery actions, and a human description, so a
# degradation is queryable structured data rather than an invisible downgrade.
HANDSHAKE_FALLBACK_REASONS: dict[str, dict[str, Any]] = {
    "handshake_unreachable": {
        "category": "provider_handshake_failure",
        "degraded": True,
        "recovery_actions": ["retry", "reconfigure", "continue_with_static_caps"],
        "description": (
            "The provider handshake could not connect or authenticate, so the "
            "expert LM config keeps its configured output-cap policy "
            "(context_window unknown)."
        ),
    },
    "handshake_model_unresolved": {
        "category": "provider_handshake_limitation",
        "degraded": True,
        "recovery_actions": ["reconfigure", "continue_with_static_caps"],
        "description": (
            "The handshake connected but reported no matching model profile for "
            "the requested model, so the expert LM config uses the static "
            "configured output-cap policy without discovered context metadata."
        ),
    },
    "handshake_error": {
        "category": "provider_handshake_error",
        "degraded": True,
        "recovery_actions": ["retry", "reconfigure", "continue_with_static_caps"],
        "description": (
            "The provider handshake raised unexpectedly; the expert LM config "
            "keeps its configured output-cap policy without handshake metadata."
        ),
    },
}


def handshake_fallback_payload(reason: str, message: str = "") -> dict[str, Any]:
    """Build a structured handshake-fallback reason payload (catalog-style).

    Mirrors :func:`clio_agent.gact.streaming._stream_fallback_payload`: looks the
    ``reason`` up in :data:`HANDSHAKE_FALLBACK_REASONS`, copies its audited
    metadata, and appends an optional free-text ``message``. Raises ``ValueError``
    on an unknown reason so a typo cannot silently produce an empty reason.

    Args:
        reason: A key of :data:`HANDSHAKE_FALLBACK_REASONS`.
        message: Optional context (e.g. the provider/model and the handshake error).

    Returns:
        A JSON-serializable reason payload.
    """
    definition = HANDSHAKE_FALLBACK_REASONS.get(reason)
    if definition is None:
        raise ValueError(f"Unknown handshake fallback reason: {reason}")
    payload: dict[str, Any] = {
        "reason": reason,
        **{
            key: list(value) if isinstance(value, list) else value
            for key, value in definition.items()
        },
    }
    if message:
        payload["message"] = message
    return payload


def _matched_profile(report: "HandshakeReport", model: str) -> "DiscoveredModel | None":
    """Return the discovered model a handshake ``report`` would fold for ``model``.

    Delegates to :meth:`HandshakeReport.match_model` (exact id -> vendor-prefix
    basename -> the sole model when only one is served) -- the SAME method
    :meth:`LMProviderConfig.apply_handshake` uses, so the resolver's "did a real
    fold happen" decision can never disagree with what actually got folded.
    """
    return report.match_model(model) if hasattr(report, "match_model") else None


@dataclass(frozen=True)
class ResolvedLMSpec:
    """A spec resolved to an endpoint + handshake-populated, key-less config skeleton.

    Produced by :func:`resolve_endpoint_and_handshake` (the cache-backed half) and
    consumed by :meth:`materialize` (the per-call credential half). Holds no
    secret: ``config_skeleton.api_key`` is empty; the real credential is resolved
    fresh at :meth:`materialize` time so a rotated token is always current.

    Attributes:
        spec: The originating :class:`LMSpec`.
        config_skeleton: A :class:`LMProviderConfig` with endpoint/model/caps
            filled and the handshake folded, but **no** ``api_key`` (empty). Never
            mutate it in place — :meth:`materialize` copies it.
        handshake_fallback: A structured reason payload when the handshake did not
            fold (unreachable / model-unresolved / error), else ``None``. Its
            presence means the skeleton carries static ``PROVIDER_DEFAULTS`` caps.
        placeholder_key: The provider's default ``api_key`` placeholder (e.g.
            ``"lm-studio"`` for a local provider, ``""`` for a cloud provider),
            used by :meth:`materialize` only for the default credential ref so the
            single-default-LM baseline stays byte-identical.
        default_credential: The **boot/default-profile** credential the executing
            agent runs (its ``_provider_config.api_key``), carried onto the
            default-profile path so an undeclared expert authenticates with the
            exact key the main agent uses — even when that key came from the
            generic ``CLIO_LM_API_KEY`` boot var rather than the provider-native
            var (finding #1). Empty for the cross-provider / named-ref / argonne
            (live-token) paths, where the fresh per-call resolution is
            authoritative. Consulted by :meth:`materialize` only for the default
            ref.
    """

    spec: "LMSpec"
    config_skeleton: "LMProviderConfig"
    handshake_fallback: dict[str, Any] | None = None
    placeholder_key: str = ""
    default_credential: str = ""
    _default_ref: bool = field(default=True, repr=False)

    def materialize(self, cred_resolver: CredentialResolver | None = None) -> "LMProviderConfig":
        """Resolve the credential fresh and return the fully-populated config.

        The ``api_key`` is resolved *here* (not at
        :func:`resolve_endpoint_and_handshake` time) because tokens rotate
        mid-session — this is the per-call half of the split. A shallow copy of
        the key-less skeleton is made so the cached skeleton stays clean and two
        concurrent ``materialize`` calls never share the returned object.

        Credential precedence:

        * For the **default** credential ref (empty / ``"<provider>:default"``):
          the carried ``default_credential`` (the boot/default-profile key the
          main agent runs) wins when present, so an undeclared expert
          authenticates with the exact boot identity even if it came from the
          generic ``CLIO_LM_API_KEY`` var and the provider-native var is unset or
          names a different account (finding #1); otherwise the freshly resolved
          key; otherwise ``placeholder_key`` (the local-provider placeholder such
          as ``"lm-studio"`` — a provider default, not a credential). When
          ``default_credential`` is empty (cross-provider / argonne live-token /
          direct resolver use) the fresh resolution is authoritative, so rotated
          tokens stay current.
        * For an **explicit / named** ref, only the freshly resolved key is used;
          an empty resolution stays empty so the downstream LM call surfaces an
          actionable auth error rather than silently falling back to a different
          account's credential.

        Args:
            cred_resolver: The read-only credential resolver. Defaults to a fresh
                :class:`CredentialResolver` (the process-env-backed default).

        Returns:
            A fully-populated :class:`LMProviderConfig` carrying the freshly
            resolved credential; its ``api_key`` lives only for this config's
            lifetime.
        """
        resolver = cred_resolver if cred_resolver is not None else CredentialResolver()
        # A saved model server's key is its own (``server_id`` resolves the server's
        # stored / deployment key); never its preset's.
        key = resolver.resolve(
            self.config_skeleton.server_id or self.spec.provider_id or self.spec.provider,
            self.spec.credential_ref,
        )
        config = copy.copy(self.config_skeleton)
        if self._default_ref:
            config.api_key = self.default_credential or key or self.placeholder_key
        elif key:
            config.api_key = key
        else:
            config.api_key = ""
        return config


def _build_key_less_skeleton(spec: "LMSpec") -> tuple["LMProviderConfig", str]:
    """Construct a ``PROVIDER_DEFAULTS``-filled config with **no** credential.

    Passes the deferred-credential sentinel so ``__post_init__`` skips its
    ``os.environ`` / token read (the credential is resolved fresh in
    :meth:`ResolvedLMSpec.materialize`), then blanks it. Returns the skeleton plus
    the provider's default ``api_key`` placeholder for the default-ref path.
    """
    from clio_agent.config import PROVIDER_DEFAULTS, LMProviderConfig  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    provider = spec.provider
    kwargs: dict[str, Any] = {
        "provider": provider,
        # Leave provider_id EMPTY rather than defaulting it to the kind: an
        # explicit provider_id is an identity claim and gets no kind_default
        # fallback (Part 3), so passing the kind here as a stand-in would
        # reject a legitimate no-id LMSpec (e.g. provider="argonne", which has
        # no preset of that id -- only argonne_sophia/argonne_metis). Leaving
        # it empty lets LMProviderConfig.__post_init__'s own bare-kind
        # convenience resolution apply, exactly as if the caller had passed
        # only ``provider=`` directly.
        "provider_id": spec.provider_id,
        # The saved model server survives the round trip: its address and key, never
        # the preset's defaults (or LM Studio's).
        "server_id": spec.server_id,
        "api_base": spec.api_base,
        "model": spec.model,
        "provider_options": dict(spec.provider_options),
        "api_key": _CRED_DEFERRED_SENTINEL,
        "temperature": spec.temperature,
        "max_tokens": spec.max_tokens or 0,
        "thinking_budget": spec.thinking_budget or 0,
        "thinking_level": spec.thinking_level,
        "top_p": spec.top_p,
        "top_k": spec.top_k,
        "min_p": spec.min_p,
        "presence_penalty": spec.presence_penalty,
        "frequency_penalty": spec.frequency_penalty,
        "repetition_penalty": spec.repetition_penalty,
        "seed": spec.seed,
        "context_length": spec.context_length,
    }
    if provider == "codex" and spec.transport:
        kwargs["codex_transport"] = spec.transport
    if provider == "claude_code" and spec.transport:
        kwargs["claude_code_transport"] = spec.transport
    config = LMProviderConfig(**kwargs)  # type: ignore[arg-type]
    # Drop the sentinel: the skeleton is key-less by construction.
    config.api_key = ""
    # Resolve the default placeholder from the resolved catalog preset so
    # non-kind-default local presets (e.g. llama_cpp -> "llama-cpp") keep the
    # same placeholder LMProviderConfig.__post_init__ uses.
    preset = get_provider(config.provider_id)
    if preset is not None:
        placeholder = preset.api_key_default
    else:
        defaults = PROVIDER_DEFAULTS.get(provider, {})
        placeholder = str(defaults.get("api_key", "") or "")
    return config, placeholder


def _fold_handshake(
    config: "LMProviderConfig",
    spec: "LMSpec",
    *,
    ttl_s: float,
    force: bool,
) -> dict[str, Any] | None:
    """Fold a cached handshake into ``config`` in place; return a fallback reason or None.

    Runs the per-``(provider, model, api_base)`` handshake through the existing
    TTL cache (``run_handshake_sync`` → ``handshake.cache.cached_or_run``) with a
    passive, key-less context (the credential is not yet resolved on this half).
    On a usable report the discovered fields (``context_window``, context-aware
    ``max_tokens``, reasoning + tool flags) are folded via
    :meth:`LMProviderConfig.apply_handshake`; otherwise the static
    ``PROVIDER_DEFAULTS`` caps already on ``config`` are kept and a structured
    reason is returned.
    """
    from clio_agent.providers.handshake import HandshakeContext  # noqa: PLC0415

    detail = (
        f"provider={spec.provider} model={spec.model} api_base={config.api_base or '<default>'}"
    )
    try:
        report = run_handshake_sync(
            HandshakeContext(
                # config.provider_id, not spec.provider_id or spec.provider: the
                # skeleton already carries the RESOLVED identity (Part 3) --
                # e.g. "argonne_sophia", never the bare kind "argonne" a
                # kind-only LMSpec would otherwise leak into the handshake
                # cache key.
                provider_id=config.provider_id,
                provider_kind=spec.provider,
                api_base=config.api_base,
                api_key="",
                target_model=spec.model,
                # Passive + no runtime mutation: this half runs without a
                # credential and must not trigger an interactive flow or an LM
                # Studio reload from a pure resolver.
                auth_mode="passive",
                mutate_runtime=False,
            ),
            ttl_s=ttl_s,
            force=force,
        )
    except Exception as exc:  # run_handshake_sync should never raise, but be safe.  # noqa: BLE001 - surfaced via handshake_fallback_payload(reason=handshake_error)
        return handshake_fallback_payload("handshake_error", f"{detail}: {exc}")

    if report is None or not getattr(report, "ok", False):
        err = getattr(report, "error", None) if report is not None else "no report"
        return handshake_fallback_payload("handshake_unreachable", f"{detail}: {err}")

    if _matched_profile(report, spec.model) is None:
        return handshake_fallback_payload("handshake_model_unresolved", detail)

    config.apply_handshake(report, user_set_max_tokens=(spec.max_tokens or 0) > 0)
    return None


def resolve_endpoint_and_handshake(
    spec: "LMSpec",
    *,
    ttl_s: float = _handshake_cache.DEFAULT_TTL_S,
    force: bool = False,
    default_credential: str = "",
) -> ResolvedLMSpec:
    """Resolve a spec's endpoint + handshake into a key-less config skeleton (design §3.3).

    The cache-backed half of the split. Fills ``PROVIDER_DEFAULTS`` exactly as
    :meth:`LMProviderConfig.__post_init__` does today but without reading
    ``os.environ`` for the credential, then folds a per-``(provider, model,
    api_base)`` handshake via the existing TTL cache. A failed / absent /
    model-unresolved handshake keeps the static caps and attaches a structured
    :data:`HANDSHAKE_FALLBACK_REASONS` payload (no silent degradation).

    Pure and idempotent: no ``os.environ`` writes, no ``dspy`` mutation. The only
    shared state touched is the read-mostly, idempotent handshake TTL cache, so
    two calls with the same spec return equivalent results.

    Args:
        spec: The fully-named :class:`LMSpec` to resolve.
        ttl_s: Handshake cache freshness window (seconds).
        force: Bypass the handshake cache and re-probe.
        default_credential: The boot/default-profile credential to carry onto the
            default-ref path (finding #1) so an undeclared expert authenticates
            with the exact key the main agent runs. Pass ``""`` (the default) for
            the cross-provider / named-ref / live-token paths where the fresh
            per-call resolution is authoritative.

    Returns:
        A :class:`ResolvedLMSpec` holding the key-less, handshake-populated config
        skeleton, plus any structured handshake-fallback reason. Call
        :meth:`ResolvedLMSpec.materialize` to resolve the credential and get the
        runnable config.

    Raises:
        ProviderNotAllowed: The policy does not allow the provider, so it is not contacted.
    """
    from clio_agent.policy.model_providers import require_provider  # noqa: PLC0415
    from clio_agent.providers.credentials import _account_of  # noqa: PLC0415

    skeleton, placeholder = _build_key_less_skeleton(spec)
    require_provider(
        skeleton.provider_id or skeleton.provider, server_id=skeleton.server_id, at="resolve"
    )
    fallback = _fold_handshake(skeleton, spec, ttl_s=ttl_s, force=force)
    default_ref = _account_of(spec.credential_ref) == ""
    return ResolvedLMSpec(
        spec=spec,
        config_skeleton=skeleton,
        handshake_fallback=fallback,
        placeholder_key=placeholder,
        default_credential=default_credential if default_ref else "",
        _default_ref=default_ref,
    )
