"""LiteLLM proxy dialect adapter (model-capabilities brief Part 6, LiteLLM proxy section).

A LiteLLM proxy is a GATEWAY: one alias (``model_name``) may fan out to several
real deployments (round-robin, fallback). Two endpoints:

* ``GET /v1/models`` -- the aliases the proxy exposes.
* ``GET /v1/model/info`` -- per-alias detail, INCLUDING every underlying
  deployment sharing that alias (LiteLLM's own ``model_info`` array groups
  them). ``max_input_tokens``/``max_output_tokens`` are [D] (what THIS proxy
  currently serves under the alias); the ``supports_*`` flags are [M] (a fact
  about the weights, echoed by the proxy).

When one alias covers several deployments, brief 6 says to keep only what ALL
of them share and the SMALLEST of their limits -- an alias is only as capable,
and only as roomy, as its worst-case member (clio-coder ``protocol/litellm.ts``
does the equivalent narrowing; no such file exists in this codebase's clio-coder
checkout, so this is a fresh port of the RULE, not existing code).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

DIALECT = "litellm_proxy"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_endpoint_capabilities(provider_id: str, api_base: str, model_id: str) -> Any:
    """Build this endpoint's :class:`EndpointCapabilities` for the proxy itself."""
    from clio_agent.providers.capabilities import endpoint as capability_endpoint  # noqa: PLC0415

    return capability_endpoint.build_endpoint_capabilities(
        provider_id,
        api_base,
        DIALECT,
        model_id,
        custom_llm_provider="openai",
        multi_model=True,
    )


__all__ = [
    "DIALECT",
    "build_endpoint_capabilities",
]
