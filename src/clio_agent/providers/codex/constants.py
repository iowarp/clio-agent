"""Wire constants for the Codex ChatGPT plan usage provider.

All OpenAI OAuth and Responses API endpoints, parameters, retry bounds, and
reason codes live here so values never drift across oauth, login_flow, wire,
model_list, and engine modules.

No accretion: this module is a leaf -- constants only, no logic.
"""

from __future__ import annotations

#: Provider id/label used across the catalog, routes, config, and token vault.
PROVIDER_ID = "codex"
PROVIDER_LABEL = "Codex"

#: Provider identifier used across model strings and catalog capability lookups.
LITELLM_PROVIDER = "codex"

# ---------------------------------------------------------------------------
# OpenAI ChatGPT plan usage OAuth endpoints and parameters
# ---------------------------------------------------------------------------
AUTH_BASE = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"

DYNAMIC_CLIENT_ID = "dynamic_agent_client"
AGENT_NAME_HINT = "CLIO"
OAUTH_RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"

LOOPBACK_HOST = "127.0.0.1"
LOOPBACK_PORT = 1455
LOOPBACK_PATH = "/auth/callback"
REDIRECT_URI = "http://127.0.0.1:1455/auth/callback"

#: JWT claim namespace holding account metadata on the access token.
JWT_AUTH_CLAIM = "https://api.openai.com/auth"

# ---------------------------------------------------------------------------
# OpenAI API endpoints (ChatGPT plan usage over HTTP SSE)
# ---------------------------------------------------------------------------
OPENAI_API_BASE = "https://api.openai.com/v1"
CODEX_HTTP_URL = "https://api.openai.com/v1/responses"
CODEX_MODELS_URL = "https://api.openai.com/v1/models"

# ---------------------------------------------------------------------------
# Credential refresh
# ---------------------------------------------------------------------------
#: Proactive refresh window: refresh when fewer than this many ms remain.
REFRESH_MARGIN_MS = 5 * 60 * 1000

# ---------------------------------------------------------------------------
# Retry / error handling
# ---------------------------------------------------------------------------
RETRY_BASE_DELAY_MS = 1000
RETRY_MAX_DELAY_MS = 60_000
DEFAULT_MAX_RETRIES = 3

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
REASON_PLAN_LIMIT = "codex_plan_limit"
REASON_AUTH_REFRESH_FAILED = "codex_auth_refresh_failed"

__all__ = [
    "AGENT_NAME_HINT",
    "AUTHORIZE_URL",
    "AUTH_BASE",
    "CODEX_HTTP_URL",
    "CODEX_MODELS_URL",
    "DEFAULT_MAX_RETRIES",
    "DYNAMIC_CLIENT_ID",
    "JWT_AUTH_CLAIM",
    "LITELLM_PROVIDER",
    "LOOPBACK_HOST",
    "LOOPBACK_PATH",
    "LOOPBACK_PORT",
    "OAUTH_RESOURCE",
    "OPENAI_API_BASE",
    "PROVIDER_ID",
    "PROVIDER_LABEL",
    "REASON_AUTH_REFRESH_FAILED",
    "REASON_LOOPBACK_BIND_FAILED",
    "REASON_PLAN_LIMIT",
    "REDIRECT_URI",
    "REFRESH_MARGIN_MS",
    "RETRY_BASE_DELAY_MS",
    "RETRY_MAX_DELAY_MS",
    "REVOKE_URL",
    "SCOPE",
    "TOKEN_URL",
    "USAGE_LIMIT_CODES",
]
