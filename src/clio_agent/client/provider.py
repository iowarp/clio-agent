"""The model a script's runs use: :class:`Provider`.

A script that names its provider runs the same on a laptop, a fresh machine and a CI
runner, without a person first choosing a model in CLIO::

    from clio import Anthropic, ClioOptions

    options = ClioOptions(
        agent="standard",
        provider=Anthropic(model="claude-sonnet-5-5"),  # key: ANTHROPIC_API_KEY
    )

Each provider in the catalog has its class (:mod:`clio_agent.client.providers`, generated
from it); :class:`Provider` is their base and the type ``ClioOptions.provider`` takes.

Two things follow from it, and nothing is written to the person's CLIO settings:

- **Every session the script creates runs on it** (the session's own model,
  ``{provider_id, model_id}``), on a server the client started or one it attached to.
  The desktop app's default stays what its owner chose.
- **A server this client starts** gets it in its environment only: ``CLIO_LM_PROVIDER``,
  ``CLIO_LM_MODEL``, ``CLIO_LM_API_BASE`` and the provider's key variable. On a fresh
  machine or a CI runner that is the server's default; a model the person saved in
  CLIO stays the default for their own sessions.

A server the client attaches to must already be able to reach the provider: signed in, or
its key in that server's environment. A run of an ``Agent`` class sends the key the script
names with its session, and the server holds it in memory for that conversation alone
(:mod:`clio.run_inputs`).
"""

from __future__ import annotations

import argparse
import inspect
from dataclasses import dataclass, field
from typing import Any

from clio_agent.client.secret import Secret, reveal

#: The key variable for a provider that declares none of its own.
GENERIC_KEY_ENV = "CLIO_LM_API_KEY"


def _catalog_entry(provider_id: str) -> Any:
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415 - lazy

    return get_provider(provider_id)


def known_provider_ids() -> list[str]:
    """Every provider id a :class:`Provider` may name."""

    from clio_agent.providers.catalog import iter_providers  # noqa: PLC0415 - lazy

    return sorted(p.id for p in iter_providers())


class ProviderParseError(ValueError, argparse.ArgumentTypeError):
    """``Provider.parse`` could not read its text. ``argparse`` shows this message."""


@dataclass(frozen=True)
class Provider:
    """The model provider and model a started server runs on.

    Attributes:
        id: CLIO provider id: ``claude_code`` (the signed-in Claude CLI), ``anthropic``,
            ``openai``, ``openrouter``, ``lm_studio``, ``ollama``, ... as CLIO's provider
            picker lists them.
        model: The provider's model id, e.g. ``claude-sonnet-5-5``.
        api_key: The key, as text or a ``Secret``. Default: the provider's own variable (``ANTHROPIC_API_KEY``,
            ``OPENAI_API_KEY``, ...) already in the environment. Never printed.
        api_base: Endpoint override, for a self-hosted or proxied endpoint.
    """

    id: str
    model: str
    api_key: str | Secret | None = field(default=None, repr=False)
    api_base: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("Provider id must not be empty")
        if not self.model.strip():
            raise ValueError(f"Provider {self.id!r} needs a model, e.g. model='claude-sonnet-5-5'")
        if _catalog_entry(self.id) is None:
            raise ValueError(
                f"Unknown provider {self.id!r}; choose one of: {', '.join(known_provider_ids())}"
            )

    @property
    def key_env(self) -> str:
        """The variable the server reads this provider's key from."""

        return str(getattr(_catalog_entry(self.id), "api_key_env", "") or GENERIC_KEY_ENV)

    def server_env(self) -> dict[str, str]:
        """The environment a started server runs with to use this provider."""

        env = {"CLIO_LM_PROVIDER": self.id, "CLIO_LM_MODEL": self.model}
        if self.api_base:
            env["CLIO_LM_API_BASE"] = self.api_base
        # A secret that cannot be read is named by the check before the run.
        unread = isinstance(self.api_key, Secret) and not self.api_key.available
        if not unread and (key := reveal(self.api_key)):
            env[self.key_env] = key
        return env

    @staticmethod
    def parse(
        text: str, *, api_key: str | Secret | None = None, api_base: str | None = None
    ) -> Provider:
        """The provider class for ``"<provider id>/<model>"``, as a command line gives it.

        ``Provider.parse("claude_code/claude-sonnet-5-5")`` is
        ``ClaudeCode(model="claude-sonnet-5-5")``; the first ``/`` separates the id, so
        ``"openrouter/anthropic/claude-sonnet-5-5"`` keeps the model's own slash.

        Raises:
            ProviderParseError: A ``ValueError``: no ``/``, an unknown provider id, or a
                key or endpoint the provider does not take (``claude_code`` signs in; it
                takes no key). As ``argparse``'s ``type=``, its message is the error shown.
        """

        from clio_agent.client.providers import PROVIDER_CLASSES  # noqa: PLC0415

        provider_id, _, model = text.strip().partition("/")
        if not model:
            raise ProviderParseError(
                f"name a provider and its model as <provider>/<model>, e.g. "
                f"claude_code/claude-sonnet-5-5; got {text!r}"
            )
        cls = PROVIDER_CLASSES.get(provider_id)
        if cls is None:
            known = ", ".join(sorted(PROVIDER_CLASSES))
            raise ProviderParseError(f"Unknown provider {provider_id!r}; choose one of: {known}")
        extra: dict[str, Any] = {"api_key": api_key, "api_base": api_base}
        given = {name: value for name, value in extra.items() if value is not None}
        taken = set(inspect.signature(cls).parameters)
        refused = sorted(set(given) - taken)
        if refused:
            raise ProviderParseError(f"{provider_id} takes no {' or '.join(refused)}")
        return cls(model, **given)

    def __str__(self) -> str:
        return f"{self.id} ({self.model})"


__all__ = ["GENERIC_KEY_ENV", "Provider", "ProviderParseError", "known_provider_ids"]
