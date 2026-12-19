"""The Codex provider: ChatGPT plan usage via ``https://api.openai.com/v1/responses``.

Sends validated OpenAI Responses API payloads over HTTP SSE using vault-managed
OAuth bearer tokens (``clio_agent.vault``).

Submodules:
    constants: OAuth and OpenAI API endpoints, parameters, retry bounds, and reasons.
    oauth: ChatGPT plan usage PKCE/loopback/paste helpers and ``direct_signed_in``.
    login_flow: Stateful sign-in orchestrator backed by ``clio_agent.vault``.
    sse_wire: ``AsyncOpenAILM`` SSE wire enforcing the Responses wire contract.
    wire_validation: Preflight payload validator for ``/v1/responses``.
    direct_engine: Single-transport SSE engine backed by ``clio_agent.vault``.
    audit: Stream-audit instrumentation for Codex SSE calls.
    model_list: Account model listing from ``GET https://api.openai.com/v1/models``.
    errors: Typed errors and plan-limit / OAuth error classification.
"""

from __future__ import annotations

from clio_agent.providers.codex.constants import LITELLM_PROVIDER, PROVIDER_ID, PROVIDER_LABEL
from clio_agent.providers.codex.oauth import direct_signed_in

__all__ = ["LITELLM_PROVIDER", "PROVIDER_ID", "PROVIDER_LABEL", "direct_signed_in"]
