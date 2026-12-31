"""Wire constants for the Codex ChatGPT plan usage provider.

All OpenAI OAuth and Responses API endpoints, parameters, retry bounds, and
reason codes live here so values never drift across oauth, login_flow, wire,
model_list, and engine modules.

No accretion: this module is a leaf -- constants only, no logic.
"""

from __future__ import annotations

#: Provider id/label used across the catalog, routes, config, and token vault.
PROVIDER_ID = "codex"

#: Provider identifier used across model strings and catalog capability lookups.
LITELLM_PROVIDER = "codex"

# ---------------------------------------------------------------------------
# OpenAI ChatGPT plan usage OAuth endpoints and parameters
# ---------------------------------------------------------------------------
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"

OAUTH_RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"

LOOPBACK_HOST = "127.0.0.1"
LOOPBACK_PORT = 1455
LOOPBACK_PATH = "/auth/callback"
REDIRECT_URI = "http://127.0.0.1:1455/auth/callback"


# ---------------------------------------------------------------------------
# OpenAI API endpoints (ChatGPT plan usage over HTTP SSE)
# ---------------------------------------------------------------------------
OPENAI_API_BASE = "https://api.openai.com/v1"
CODEX_MODELS_URL = "https://api.openai.com/v1/models"

# ---------------------------------------------------------------------------
# Credential refresh
# ---------------------------------------------------------------------------
#: Proactive refresh window: refresh when fewer than this many ms remain.

# ---------------------------------------------------------------------------
# Retry / error handling
# ---------------------------------------------------------------------------

#: Backend error codes (``error.code`` or ``error.type``) that name the account's
#: plan window or quota rather than a transient rate limit: terminal, never retried.
USAGE_LIMIT_CODES = frozenset(
    {
        "usage_limit_reached",
        "insufficient_quota",
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_usage_unavailable",
    }
)

#: Typed diagnostic reasons for structured failure reporting.
REASON_LOOPBACK_BIND_FAILED = "codex_loopback_bind_failed"

__all__ = [
    "CODEX_MODELS_URL",
    "LITELLM_PROVIDER",
    "LOOPBACK_HOST",
    "LOOPBACK_PATH",
    "LOOPBACK_PORT",
    "OAUTH_RESOURCE",
    "OPENAI_API_BASE",
    "PROVIDER_ID",
    "REASON_LOOPBACK_BIND_FAILED",
    "REDIRECT_URI",
    "REVOKE_URL",
    "SCOPE",
    "TOKEN_URL",
    "USAGE_LIMIT_CODES",
]
