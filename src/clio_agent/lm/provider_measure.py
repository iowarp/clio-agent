"""The provider's own measure of a prompt, carried on a response's ``provider_data``.

Some providers enforce their prompt limit on their own count of what they hold, not
on the tokens they bill. The Copilot runtime counts about 1.4x its billed input on
long tool histories and cuts its history when its count passes its limit, so a
threshold on the billed count never fires before the cut. An engine that knows the
provider's count puts it on the end event's ``provider_data`` under these keys; the
harness sizes the context from it (:func:`clio_agent.gact.runtime.context_tokens.
_last_prompt_tokens`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["CONTEXT_LIMIT_KEY", "CONTEXT_TOKENS_KEY", "provider_prompt_reading"]

#: The provider's own count of the prompt it held for the call.
CONTEXT_TOKENS_KEY = "context_tokens"
#: The prompt limit the provider enforces against that count.
CONTEXT_LIMIT_KEY = "context_limit"


def provider_prompt_reading(response: Any) -> tuple[int, int] | None:
    """``(tokens, limit)`` the provider reported for ``response``'s prompt, or None."""
    data = getattr(response, "provider_data", None)
    if not isinstance(data, Mapping):
        return None
    tokens, limit = data.get(CONTEXT_TOKENS_KEY), data.get(CONTEXT_LIMIT_KEY)
    if isinstance(tokens, int) and isinstance(limit, int) and tokens > 0 and limit > 0:
        return tokens, limit
    return None
