"""Provider catalog, site upkeep rules, swarm sharing summaries, and ambient env list."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from clio_schemas.secret_storage import (
    CredentialSwarmInfo,
    SecretStoragePolicy,
    SwarmOffReasonCode,
)
from clio_schemas.vault import AskMode, Credential, Upkeep

__all__ = [
    "Catalog",
    "KindSpec",
    "ProviderOverride",
    "ProviderSpec",
    "VaultSettings",
    "all_ambient_env_names",
    "build_swarm_info",
    "default_catalog",
    "format_utc_iso",
    "site_upkeep",
]

RefreshBehavior = Literal["none", "reusable", "single_use", "unverified"]
RefreshEndsOldSecret = Literal["no", "yes", "unverified"]
SwarmDefault = Literal["on", "off", "never"]


def format_utc_iso(dt: datetime | None) -> str | None:
    """Format a UTC datetime in canonical ISO-8601 ``Z`` notation."""
    if dt is None:
        return None
    utc = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    if utc.microsecond:
        return utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class KindSpec:
    """Behavioral specification for one credential kind of a provider."""

    kind: str
    refresh: RefreshBehavior = "none"
    refresh_ends_old_secret: RefreshEndsOldSecret = "no"
    reauth_every: timedelta | None = None
    sign_in: str = "paste"
    external: str | None = None
    env_names: tuple[str, ...] = ()
    renewer: str | None = None
    minter: str | None = None
    minted_max_life: timedelta | None = None
    revoker: str | None = None
    renew_margin: timedelta = timedelta(minutes=5)
    claim_timeout: timedelta = timedelta(seconds=60)
    default_access_life: timedelta | None = None
    swarm_disallowed: bool = False
    swarm_off_reason_code: SwarmOffReasonCode | None = None
    swarm_off_reason: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    """Catalog definition for one model, data, or tool provider."""

    id: str
    title: str
    category: Literal["model", "data", "tool"] = "model"
    aliases: tuple[str, ...] = ()
    kinds: tuple[KindSpec, ...] = ()
    swarm: SwarmDefault = "on"
    swarm_off_reason_code: SwarmOffReasonCode | None = None
    swarm_off_reason: str = ""
    probe: str = ""
    manage_url: str | None = None

    def kind_spec(self, kind: str | None = None) -> KindSpec:
        """Return the matching :class:`KindSpec` or the first declared kind."""
        if kind:
            for item in self.kinds:
                if item.kind == kind:
                    return item
        if self.kinds:
            return self.kinds[0]
        return KindSpec(kind=kind or "api_key")


@dataclass(frozen=True)
class ProviderOverride:
    """Per-provider user preference overrides."""

    swarm: bool | None = None
    default_account: str | None = None


@dataclass
class VaultSettings:
    """Runtime settings governing vault storage, swarm sharing, and prompts."""

    policy: SecretStoragePolicy = field(default_factory=SecretStoragePolicy)
    policy_locked: bool = False
    ask_mode: AskMode = "once_per_site"
    site_ask_modes: dict[str, AskMode] = field(default_factory=dict)
    approved_site_providers: dict[str, set[str]] = field(default_factory=dict)
    provider_overrides: dict[str, ProviderOverride] = field(default_factory=dict)
    vault_store: Literal["auto", "os", "files"] = "auto"
    keeper_interval_s: float = 300.0

    def ask_mode_for_site(self, site_id: str) -> AskMode:
        return self.site_ask_modes.get(site_id, self.ask_mode)

    def provider_swarm_enabled(self, spec: ProviderSpec) -> bool:
        if not self.policy.allow_remote_grant_forwarding:
            return False
        if spec.swarm == "never":
            return False
        override = self.provider_overrides.get(spec.id)
        if override is not None and override.swarm is not None:
            return override.swarm
        return spec.swarm == "on"

    def default_account_for(self, provider_id: str) -> str | None:
        override = self.provider_overrides.get(provider_id)
        return override.default_account if override is not None else None


def _api_key_provider(
    provider_id: str,
    title: str,
    *,
    env_names: tuple[str, ...] = (),
    manage_url: str | None = None,
    probe: str = "",
    extra_kinds: tuple[KindSpec, ...] = (),
) -> ProviderSpec:
    base_kind = KindSpec(
        kind="api_key",
        refresh="none",
        sign_in="paste",
        external=f"env:{','.join(env_names)}" if env_names else None,
        env_names=env_names,
    )
    return ProviderSpec(
        id=provider_id,
        title=title,
        category="model",
        kinds=(base_kind, *extra_kinds),
        swarm="on",
        probe=probe or provider_id,
        manage_url=manage_url,
    )


def _builtin_providers() -> tuple[ProviderSpec, ...]:
    return (
        _api_key_provider(
            "openai",
            "OpenAI",
            env_names=("OPENAI_API_KEY",),
            manage_url="https://platform.openai.com/api-keys",
            probe="openai",
            extra_kinds=(
                KindSpec(
                    kind="admin_key",
                    refresh="none",
                    sign_in="paste",
                    minter="openai_service_accounts",
                ),
            ),
        ),
        _api_key_provider(
            "openrouter",
            "OpenRouter",
            env_names=("OPENROUTER_API_KEY",),
            manage_url="https://openrouter.ai/settings/keys",
            probe="openrouter",
            extra_kinds=(
                KindSpec(
                    kind="management_key",
                    refresh="none",
                    sign_in="paste",
                    minter="openrouter_keys",
                ),
            ),
        ),
        _api_key_provider(
            "anthropic",
            "Anthropic",
            env_names=("ANTHROPIC_API_KEY",),
            manage_url="https://console.anthropic.com/settings/keys",
            probe="anthropic",
        ),
        _api_key_provider(
            "gemini",
            "Google Gemini",
            env_names=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            manage_url="https://aistudio.google.com/apikey",
        ),
        _api_key_provider(
            "deepseek",
            "DeepSeek",
            env_names=("DEEPSEEK_API_KEY",),
        ),
        _api_key_provider(
            "xai",
            "xAI",
            env_names=("XAI_API_KEY",),
        ),
        _api_key_provider(
            "mistral",
            "Mistral",
            env_names=("MISTRAL_API_KEY",),
        ),
        _api_key_provider(
            "groq",
            "Groq",
            env_names=("GROQ_API_KEY",),
        ),
        _api_key_provider(
            "mercury",
            "Inception Mercury",
            env_names=("INCEPTION_API_KEY", "MERCURY_API_KEY"),
        ),
        _api_key_provider(
            "together",
            "Together AI",
            env_names=("TOGETHER_API_KEY",),
        ),
        _api_key_provider(
            "fireworks",
            "Fireworks AI",
            env_names=("FIREWORKS_API_KEY",),
        ),
        _api_key_provider(
            "perplexity",
            "Perplexity",
            env_names=("PERPLEXITY_API_KEY",),
        ),
        _api_key_provider(
            "cerebras",
            "Cerebras",
            env_names=("CEREBRAS_API_KEY",),
        ),
        _api_key_provider(
            "cohere",
            "Cohere",
            env_names=("COHERE_API_KEY",),
        ),
        _api_key_provider(
            "sambanova",
            "SambaNova",
            env_names=("SAMBANOVA_API_KEY",),
        ),
        _api_key_provider("custom", "Custom OpenAI-Compatible"),
        _api_key_provider("lm_studio", "LM Studio"),
        _api_key_provider("ollama", "Ollama"),
        _api_key_provider("vllm", "vLLM"),
        ProviderSpec(
            id="copilot",
            title="GitHub Copilot",
            category="model",
            kinds=(
                KindSpec(
                    kind="gh_cli",
                    refresh="none",
                    sign_in="external",
                    external="gh_cli",
                    env_names=("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"),
                ),
                KindSpec(
                    kind="pat",
                    refresh="none",
                    sign_in="paste",
                ),
            ),
            swarm="on",
            probe="copilot",
            manage_url="https://github.com/settings/tokens",
        ),
        ProviderSpec(
            id="codex",
            title="ChatGPT / Codex",
            category="model",
            kinds=(
                KindSpec(
                    kind="chatgpt_plan",
                    refresh="single_use",
                    refresh_ends_old_secret="no",
                    sign_in="chatgpt_plan",
                    renewer="codex_oauth",
                    minter="chatgpt_sessions",
                    revoker="codex_oauth",
                    renew_margin=timedelta(minutes=10),
                    claim_timeout=timedelta(seconds=60),
                ),
            ),
            swarm="on",
            probe="codex",
            manage_url="https://chatgpt.com/#settings",
        ),
        ProviderSpec(
            id="claude_code",
            title="Claude Code",
            category="model",
            kinds=(
                KindSpec(
                    kind="setup_token",
                    refresh="none",
                    sign_in="paste",
                    external="env:CLAUDE_CODE_OAUTH_TOKEN,ANTHROPIC_AUTH_TOKEN",
                    env_names=("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"),
                ),
                KindSpec(
                    kind="external_cli",
                    refresh="none",
                    sign_in="none",
                    swarm_disallowed=True,
                    swarm_off_reason_code="external_signin",
                    swarm_off_reason=(
                        "Sign in through CLIO first (setup-token) to use Claude Code in a swarm."
                    ),
                ),
            ),
            swarm="off",
            swarm_off_reason_code="claude_terms",
            swarm_off_reason=(
                "Anthropic's terms do not allow copying this sign-in to other machines. "
                "Turn this on only if your agreement allows it."
            ),
            probe="claude_code",
        ),
        ProviderSpec(
            id="argonne",
            title="Argonne / ALCF",
            category="model",
            aliases=("alcf",),
            kinds=(
                KindSpec(
                    kind="globus_oauth",
                    refresh="reusable",
                    refresh_ends_old_secret="no",
                    reauth_every=timedelta(days=30),
                    sign_in="argonne_globus",
                    renewer="globus_oauth",
                    revoker="globus_oauth",
                    renew_margin=timedelta(hours=2),
                    claim_timeout=timedelta(seconds=60),
                ),
                KindSpec(
                    kind="env_token",
                    refresh="none",
                    sign_in="external",
                    external="env:ALCF_INFERENCE_TOKEN,CLIO_ARGONNE_TOKEN",
                    env_names=("ALCF_INFERENCE_TOKEN", "CLIO_ARGONNE_TOKEN"),
                ),
            ),
            swarm="on",
            probe="argonne",
            manage_url="https://app.globus.org/settings/developers",
        ),
        ProviderSpec(
            id="bedrock",
            title="AWS Bedrock",
            category="model",
            kinds=(KindSpec(kind="host_cloud", refresh="none", sign_in="external"),),
            swarm="never",
            swarm_off_reason_code="host_cloud_signin",
            swarm_off_reason="This uses the cloud sign-in on this computer, which CLIO cannot copy.",
        ),
        ProviderSpec(
            id="vertex",
            title="Google Vertex AI",
            category="model",
            aliases=("vertex_ai",),
            kinds=(KindSpec(kind="host_cloud", refresh="none", sign_in="external"),),
            swarm="never",
            swarm_off_reason_code="host_cloud_signin",
            swarm_off_reason="This uses the cloud sign-in on this computer, which CLIO cannot copy.",
        ),
        # Data and tool providers
        ProviderSpec(
            id="globus",
            title="Globus",
            category="data",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="reusable",
                    refresh_ends_old_secret="no",
                    sign_in="globus_device",
                    renewer="globus_oauth",
                    revoker="globus_oauth",
                    renew_margin=timedelta(minutes=15),
                ),
            ),
            swarm="on",
            probe="globus",
            manage_url="https://app.globus.org/consents",
        ),
        ProviderSpec(
            id="ndp",
            title="National Data Platform",
            category="data",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="unverified",
                    refresh_ends_old_secret="unverified",
                    sign_in="ndp_device",
                    renewer="oauth_refresh",
                    revoker="oauth_revoke",
                    renew_margin=timedelta(minutes=5),
                ),
            ),
            swarm="on",
            probe="ndp",
        ),
        ProviderSpec(
            id="github",
            title="GitHub",
            category="data",
            kinds=(
                KindSpec(
                    kind="gh_cli",
                    refresh="none",
                    sign_in="external",
                    external="gh_cli",
                    env_names=("GH_TOKEN", "GITHUB_TOKEN"),
                ),
                KindSpec(
                    kind="pat",
                    refresh="none",
                    sign_in="paste",
                ),
                KindSpec(
                    kind="github_app",
                    refresh="single_use",
                    refresh_ends_old_secret="yes",
                    sign_in="github_device",
                    renewer="github_app_oauth",
                    renew_margin=timedelta(minutes=15),
                    swarm_disallowed=True,
                    swarm_off_reason_code="github_app_rotation",
                    swarm_off_reason=(
                        "GitHub ends this sign-in everywhere each time it renews. "
                        "Connect GitHub with the GitHub CLI to use it in a swarm."
                    ),
                ),
            ),
            swarm="on",
            probe="github",
            manage_url="https://github.com/settings/connections/applications",
        ),
        ProviderSpec(
            id="s3",
            title="Amazon S3",
            category="data",
            kinds=(
                KindSpec(
                    kind="key_pair",
                    refresh="none",
                    sign_in="paste",
                    minter="aws_federation",
                    minted_max_life=timedelta(hours=36),
                    env_names=("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"),
                ),
            ),
            swarm="on",
            probe="s3",
        ),
        ProviderSpec(
            id="gdrive",
            title="Google Drive",
            category="data",
            aliases=("google_drive",),
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="reusable",
                    refresh_ends_old_secret="no",
                    sign_in="loopback_pkce",
                    renewer="oauth_refresh",
                    revoker="oauth_revoke",
                ),
            ),
            swarm="on",
            probe="gdrive",
            manage_url="https://myaccount.google.com/permissions",
        ),
        ProviderSpec(
            id="dropbox",
            title="Dropbox",
            category="data",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="reusable",
                    refresh_ends_old_secret="no",
                    sign_in="loopback_pkce",
                    renewer="oauth_refresh",
                    revoker="dropbox_revoke",
                ),
            ),
            swarm="on",
            probe="dropbox",
            manage_url="https://www.dropbox.com/account/connected_apps",
        ),
        ProviderSpec(
            id="box",
            title="Box",
            category="data",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="single_use",
                    refresh_ends_old_secret="no",
                    sign_in="loopback_pkce",
                    renewer="oauth_refresh",
                    revoker="box_revoke",
                ),
            ),
            swarm="on",
            probe="box",
        ),
        ProviderSpec(
            id="onedrive",
            title="OneDrive",
            category="data",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="unverified",
                    refresh_ends_old_secret="unverified",
                    sign_in="loopback_pkce",
                    renewer="oauth_refresh",
                ),
            ),
            swarm="on",
        ),
        ProviderSpec(
            id="mcp",
            title="MCP Server",
            category="tool",
            kinds=(
                KindSpec(
                    kind="oauth",
                    refresh="unverified",
                    refresh_ends_old_secret="unverified",
                    sign_in="loopback_pkce",
                    renewer="oauth_refresh",
                ),
            ),
            swarm="on",
        ),
        ProviderSpec(
            id="sftp",
            title="SFTP",
            category="data",
            kinds=(KindSpec(kind="password", refresh="none", sign_in="paste"),),
            swarm="never",
            swarm_off_reason_code="local_only",
            swarm_off_reason="This belongs to one server or app and stays on this computer.",
        ),
        ProviderSpec(
            id="obsidian",
            title="Obsidian",
            category="data",
            kinds=(KindSpec(kind="api_key", refresh="none", sign_in="paste"),),
            swarm="never",
            swarm_off_reason_code="local_only",
            swarm_off_reason="This belongs to one server or app and stays on this computer.",
        ),
    )


class Catalog:
    """Lookup table of supported credential providers, aliases, and behaviors."""

    def __init__(self, providers: tuple[ProviderSpec, ...] | None = None) -> None:
        items = _builtin_providers() if providers is None else providers
        self._providers: dict[str, ProviderSpec] = {}
        self._aliases: dict[str, str] = {}
        for spec in items:
            self.register(spec)

    def register(self, spec: ProviderSpec) -> None:
        """Register or replace a provider spec and its aliases."""
        pid = spec.id.strip().lower()
        self._providers[pid] = spec
        self._aliases[pid] = pid
        for alias in spec.aliases:
            self._aliases[alias.strip().lower()] = pid

    def canonical_id(self, provider: str) -> str:
        """Resolve aliases (such as ``alcf`` -> ``argonne``, ``google_drive`` -> ``gdrive``)."""
        key = provider.strip().lower()
        return self._aliases.get(key, key)

    def get(self, provider: str) -> ProviderSpec | None:
        """Look up a :class:`ProviderSpec` by canonical ID or alias."""
        return self._providers.get(self.canonical_id(provider))

    def require(self, provider: str) -> ProviderSpec:
        """Return the matching :class:`ProviderSpec`, synthesizing a generic fallback if unknown."""
        found = self.get(provider)
        if found is not None:
            return found
        pid = self.canonical_id(provider)
        return ProviderSpec(
            id=pid,
            title=pid.replace("_", " ").title(),
            category="tool",
            kinds=(KindSpec(kind="api_key", refresh="none", sign_in="paste"),),
            swarm="on",
        )

    def all_providers(self) -> list[ProviderSpec]:
        """Return all registered provider specs in deterministic ID order."""
        return [self._providers[k] for k in sorted(self._providers)]

    def to_rows(self) -> list[dict[str, object]]:
        """Serialize catalog entries for CLI/JSON diagnostics, marking unchecked rows clearly."""
        rows: list[dict[str, object]] = []
        for spec in self.all_providers():
            for ks in spec.kinds:
                rows.append(
                    {
                        "provider": spec.id,
                        "title": spec.title,
                        "category": spec.category,
                        "kind": ks.kind,
                        "refresh": "unchecked" if ks.refresh == "unverified" else ks.refresh,
                        "refresh_ends_old_secret": (
                            "unchecked"
                            if ks.refresh_ends_old_secret == "unverified"
                            else ks.refresh_ends_old_secret
                        ),
                        "site_upkeep": str(site_upkeep(spec, ks, minted=bool(ks.minter))),
                        "swarm_default": "never" if ks.swarm_disallowed else spec.swarm,
                        "minter": ks.minter,
                        "renewer": ks.renewer,
                        "external": ks.external,
                        "manage_url": spec.manage_url,
                    }
                )
        return rows


_DEFAULT_CATALOG = Catalog()


def default_catalog() -> Catalog:
    """Return the shared built-in provider catalog."""
    return _DEFAULT_CATALOG


def site_upkeep(
    provider_spec: ProviderSpec,
    kind_spec: KindSpec,
    *,
    minted: bool = False,
    lease_duration: timedelta | None = None,
) -> Upkeep:
    """Determine how a credential stays alive after delegation to a remote site.

    Treats ``unverified`` refresh behavior conservatively as ``single_use``.
    """
    _ = provider_spec
    if minted:
        if kind_spec.minter == "chatgpt_sessions":
            return Upkeep.ITSELF
        return Upkeep.NOTHING

    if kind_spec.refresh == "none":
        return Upkeep.NOTHING
    if kind_spec.refresh == "reusable":
        return Upkeep.ITSELF

    # single_use or unverified (treated conservatively as single_use):
    if (
        lease_duration is not None
        and kind_spec.default_access_life is not None
        and lease_duration <= kind_spec.default_access_life
    ):
        return Upkeep.NOTHING
    return Upkeep.SOURCE


def build_swarm_info(
    provider_spec: ProviderSpec,
    kind_spec: KindSpec,
    credential: Credential | None,
    settings: VaultSettings,
) -> CredentialSwarmInfo:
    """Build the non-secret :class:`CredentialSwarmInfo` summary for one credential."""
    if not settings.policy.allow_remote_grant_forwarding:
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="off",
            enabled=False,
            can_toggle=False,
            reason_code="policy_disabled",
            reason="Your organization's storage policy disables sharing credentials with remote sites.",
        )

    if provider_spec.swarm == "never":
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="off",
            enabled=False,
            can_toggle=False,
            reason_code=provider_spec.swarm_off_reason_code or "local_only",
            reason=provider_spec.swarm_off_reason
            or "This credential stays on this computer and cannot be copied to remote sites.",
        )

    if kind_spec.swarm_disallowed:
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="off",
            enabled=False,
            can_toggle=False,
            reason_code=kind_spec.swarm_off_reason_code or "github_app_rotation",
            reason=kind_spec.swarm_off_reason
            or "This sign-in kind cannot be shared with remote sites.",
        )

    enabled = settings.provider_swarm_enabled(provider_spec)
    if not enabled:
        reason_code: SwarmOffReasonCode = provider_spec.swarm_off_reason_code or "user_disabled"
        reason = provider_spec.swarm_off_reason or "Swarm sharing is turned off for this provider."
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="off",
            enabled=False,
            can_toggle=True,
            reason_code=reason_code,
            reason=reason,
        )

    if kind_spec.minter == "chatgpt_sessions":
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="session_per_machine",
            enabled=True,
            can_toggle=True,
        )

    upkeep = site_upkeep(provider_spec, kind_spec, minted=bool(kind_spec.minter))
    if upkeep == Upkeep.ITSELF:
        until_dt: datetime | None = None
        if credential is not None and credential.renew_until is not None:
            until_dt = credential.renew_until
        elif credential is not None and kind_spec.reauth_every is not None:
            until_dt = credential.updated_at + kind_spec.reauth_every
        if until_dt is not None or kind_spec.reauth_every is not None:
            return CredentialSwarmInfo(
                provider_id=provider_spec.id,
                provider_title=provider_spec.title,
                state="renews_until",
                enabled=True,
                can_toggle=True,
                until=format_utc_iso(until_dt),
            )
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="renews_itself",
            enabled=True,
            can_toggle=True,
        )

    if upkeep == Upkeep.NOTHING:
        exp_dt = credential.expires_at if credential is not None else None
        dur = (
            int(kind_spec.minted_max_life.total_seconds())
            if kind_spec.minted_max_life is not None
            else None
        )
        if exp_dt is not None or dur is not None:
            return CredentialSwarmInfo(
                provider_id=provider_spec.id,
                provider_title=provider_spec.title,
                state="copied_until",
                enabled=True,
                can_toggle=True,
                until=format_utc_iso(exp_dt),
                duration_seconds=dur,
            )
        return CredentialSwarmInfo(
            provider_id=provider_spec.id,
            provider_title=provider_spec.title,
            state="copied_forever",
            enabled=True,
            can_toggle=True,
        )

    dur = (
        int(kind_spec.default_access_life.total_seconds())
        if kind_spec.default_access_life is not None
        else None
    )
    return CredentialSwarmInfo(
        provider_id=provider_spec.id,
        provider_title=provider_spec.title,
        state="needs_home",
        enabled=True,
        can_toggle=True,
        duration_seconds=dur,
    )


_EXTRA_AMBIENT_ENV_NAMES: frozenset[str] = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "XAI_API_KEY",
        "MISTRAL_API_KEY",
        "GROQ_API_KEY",
        "TOGETHER_API_KEY",
        "FIREWORKS_API_KEY",
        "PERPLEXITY_API_KEY",
        "COHERE_API_KEY",
        "CEREBRAS_API_KEY",
        "SAMBANOVA_API_KEY",
        "INCEPTION_API_KEY",
        "MERCURY_API_KEY",
    }
)


def all_ambient_env_names(catalog: Catalog | None = None) -> frozenset[str]:
    """Return all ambient credential environment variable names to strip on remote sites."""
    cat = catalog or _DEFAULT_CATALOG
    names = set(_EXTRA_AMBIENT_ENV_NAMES)
    for spec in cat.all_providers():
        for ks in spec.kinds:
            names.update(ks.env_names)
    return frozenset(names)
