"""Typed provider-catalog records independent of catalog data and views."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ProviderKind = Literal[
    "lm_studio",
    "ollama",
    "openai",
    "anthropic",
    "argonne",
    "codex",
    "claude_code",
    "copilot",
]
AuthMethod = Literal["none", "api_key", "oauth", "subscription"]
#: How an account pays for calls: a plan with usage windows, prepaid credit,
#: per-token metering, or nothing (local and site endpoints).
Billing = Literal["subscription", "credit", "metered", "free"]


@dataclass(frozen=True)
class ProviderConfigurationField:
    """One non-secret provider option rendered by provider clients."""

    id: str
    label: str
    description: str = ""
    placeholder: str = ""
    required: bool = False
    #: The closed set of values the field accepts (a client renders a select).
    #: Empty: free text.
    options: tuple[str, ...] = ()
    #: Whether changing the option changes what the provider check verifies
    #: (endpoint, region, API version). ``False`` marks a per-request choice that a
    #: save applies to the bound model without re-running the check.
    affects_connection: bool = True


@dataclass(frozen=True)
class Provider:
    """One LM provider preset.

    Carries both the catalog metadata that gact's provider modal renders
    and the wire defaults that ``LMProviderConfig`` falls back to when
    the user leaves api_base / model blank.
    """

    id: str
    label: str
    description: str
    provider_kind: ProviderKind
    litellm_prefix: str
    api_base: str
    suggested_model: str
    api_key_default: str = ""
    requires_api_key: bool = True
    auth_method: AuthMethod = "api_key"
    #: Product name of the sign-in service (e.g. "Globus Auth"). It belongs in
    #: the sign-in detail, never in ``label``, which is the provider's one
    #: canonical display name.
    auth_label: str = ""
    api_key_env: str | None = None
    #: The host credential chain a provider signs with instead of an API key
    #: (``providers.host_credentials``): ``"google_cloud"`` (Application Default
    #: Credentials) or ``"aws"`` (the AWS credential chain). Empty for the rest.
    host_credentials: Literal["", "google_cloud", "aws"] = ""
    #: A path under ``api_base`` that answers only with a valid key, for a
    #: provider whose model listing is public (OpenRouter's ``/models`` lists
    #: every model to anyone, so listing it proves nothing about the key).
    #: ``None``: the authenticated ``/models`` call is itself the key check.
    key_check_path: str | None = None
    supports_live_catalog: bool = True
    strip_openai_prefix: bool = True
    parse_retry_capability: Literal["bounded", "single_attempt"] = "bounded"
    #: The model family this provider offers for fast, cheap work (Claude Code runs its
    #: Explore agent on Haiku). ``list_models`` marks this family's models ``fast``, and
    #: a helper role the person left unset runs on it when ``fleet.fast`` is unset
    #: (:mod:`clio_agent.gact.fleet.fast_model`). ``""``: none declared.
    fast_model_family: str = ""
    configuration_fields: tuple[ProviderConfigurationField, ...] = ()
    supports_runtime_sizing: bool = False
    managed_service_id: str = ""
    is_kind_default: bool = False
    #: Who drives the tool/reasoning loop for this provider. ``"clio"`` (the
    #: default, and true for every direct provider): CLIO's own DSPy ReAct
    #: loop owns iteration end-to-end. A provider whose own SDK/CLI could run
    #: an agentic loop of its own (e.g. claude_code, if its built-in tools were
    #: ever enabled) would report something else here — checked instead of
    #: assumed, so the rest of CLIO never silently assumes context-policy
    #: parity (rewind/compaction/etc.) it does not actually have.
    inner_loop_owner: str = "clio"
    #: How calls are paid for (the fleet's billing kind; see docs/design/sdk/model-fleet.md).
    billing: Billing = "metered"
    #: Whether the provider's tool API takes a tool whose input schema has ``oneOf`` /
    #: ``anyOf`` / ``allOf`` at its top level. ``"refused"`` (the default: a plain object
    #: schema is accepted everywhere, so an undeclared provider gets one) shows the model
    #: the merged object from :mod:`clio_agent.lm.tool_schema_view`. A provider is
    #: ``"accepted"`` only on its own documentation; none is, today:
    #: - anthropic (and claude_code, whose text protocol reads typed parameters from the
    #:   top-level ``properties``): the Messages API answers 400 "input_schema does not
    #:   support oneOf, allOf, or anyOf at the top level" (reported in
    #:   github.com/anthropics/claude-code/issues/27337; not in Anthropic's own docs).
    #: - openai, azure_openai, codex, copilot (OpenAI-shaped tool parameters): strict
    #:   function schemas must have an object root, "Root objects must not be anyOf and
    #:   must be an object" (developers.openai.com/api/docs/guides/structured-outputs).
    #:   Non-strict acceptance is undocumented.
    #: - every other provider: unverified; the merged object is accepted by all.
    top_level_combinator: Literal["accepted", "refused"] = "refused"
