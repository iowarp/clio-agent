"""Which model providers may be used: the one owner of the answer.

Two settings of a managed policy say it (``clio_schemas.policy_profile.ModelGovernancePolicy``):

* ``models.allowed_providers``: the provider ids an organization approved;
* ``models.require_approved_providers``: when true, only those may be used. When it is
  false, or absent, the list is information and refuses nothing.

An operator who writes the locks by hand and locks the list alone means the list to hold,
so a locked list without the other key is enforced. A lock on either key takes both from
the policy: nothing on the computer can then add a provider. An empty list allows none.
Without a policy the same two keys can be set in the server's own ``config.yaml`` or its
environment, and hold the same way.

"Used" is running a model of the provider, and connecting to it: signing in, saving its key
or saving a model server. An entry is a provider id (``anthropic``, ``vllm``) or, where no
provider has that id, a kind (``argonne`` for every ALCF endpoint). A saved model server
(``server-<slug>``) is allowed by its own id or by the provider it is reached through.

:func:`provider_refusal` answers, :func:`require_provider` raises. A turn that began on a
provider finishes on it when the policy changes meanwhile (:func:`turn_on_provider`); the
next turn is refused.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from clio_agent.policy.loader import lock_reason, locked_keys, record_policy_violation

#: The typed reason of every refusal here.
PROVIDER_NOT_ALLOWED = "provider_not_allowed"

ALLOWED_KEY = "models.allowed_providers"
REQUIRE_KEY = "models.require_approved_providers"


@dataclass(frozen=True)
class ProviderRule:
    """The rule in force.

    Attributes:
        required: Only the providers in ``allowed`` may be used.
        allowed: The provider ids on the list, as written.
        managed: An organization's policy sets it, not this server's own configuration.
        reason: The policy's own words for the lock.
    """

    required: bool
    allowed: tuple[str, ...]
    managed: bool
    reason: str = ""


class ProviderNotAllowed(RuntimeError):
    """A provider is not one the policy allows.

    Not a ``ValueError``: code that treats a bad value as "use the default instead" must
    not turn this refusal into a silent change of provider.
    """

    code = PROVIDER_NOT_ALLOWED

    def __init__(self, provider_id: str, rule: ProviderRule) -> None:
        self.provider_id = provider_id
        self.rule = rule
        who = "your organization allows" if rule.managed else "this CLIO server is set to allow"
        allowed = ", ".join(rule.allowed) or "none"
        why = f" ({rule.reason})" if rule.reason else ""
        ask = (
            "ask whoever manages this computer"
            if rule.managed
            else f"change {ALLOWED_KEY} in the server's configuration"
        )
        super().__init__(
            f"{provider_id} is not one of the model providers {who}: {allowed}{why}. "
            f"Choose a model of an allowed provider, or {ask}."
        )

    def details(self) -> dict[str, Any]:
        """The refusal's facts, as every surface reports them."""

        return {
            "reason": self.code,
            "provider_id": self.provider_id,
            "allowed_providers": list(self.rule.allowed),
            "set_by": "organization" if self.rule.managed else "server",
            "policy_key": ALLOWED_KEY,
            "policy_reason": self.rule.reason,
            "recovery_actions": ["choose_allowed_provider"],
        }

    def to_wire(self) -> dict[str, Any]:
        """The ``refused`` field of a provider or a model that is only listed."""

        return {**self.details(), "message": str(self)}


def provider_rule() -> ProviderRule:
    """The rule in force now, from the policy this server holds."""

    from clio_agent import conf  # noqa: PLC0415 - conf reads the policy's locks

    locked = locked_keys()
    if ALLOWED_KEY in locked or REQUIRE_KEY in locked:
        return ProviderRule(
            required=conf.as_bool(locked.get(REQUIRE_KEY, True)),
            allowed=tuple(conf.as_csv(locked.get(ALLOWED_KEY) or [])),
            managed=True,
            reason=lock_reason(ALLOWED_KEY) or lock_reason(REQUIRE_KEY),
        )
    return ProviderRule(
        required=conf.resolve(
            "models.require_approved_providers",
            env="CLIO_MODELS_REQUIRE_APPROVED_PROVIDERS",
            default=False,
            cast=conf.as_bool,
        ),
        allowed=tuple(
            conf.resolve(
                "models.allowed_providers",
                env="CLIO_MODELS_ALLOWED_PROVIDERS",
                default=[],
                cast=conf.as_csv,
            )
        ),
        managed=False,
    )


def _names(account_id: str) -> set[str]:
    """Every name an entry of the list may allow ``account_id`` by."""

    from clio_agent.gact.fleet.entries import account_provider  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider, kind_default  # noqa: PLC0415

    # A saved server's id gives the preset it is reached through; a bare kind its default.
    preset = account_provider(account_id) or kind_default(account_id)
    if preset is None:
        return {account_id}
    names = {account_id, preset.id}
    if get_provider(preset.provider_kind) is None:
        # ``openai`` is a kind and a provider: allowing it does not allow OpenRouter.
        names.add(preset.provider_kind)
    return names


def provider_refusal(provider_id: str, *, server_id: str = "") -> ProviderNotAllowed | None:
    """Why ``provider_id`` may not be used, or ``None`` when it may.

    Args:
        provider_id: A provider's id, a saved model server's, or ``""`` (nothing is named,
            so nothing is refused).
        server_id: The saved model server it is reached at, where ``provider_id`` is the
            provider that server speaks as.
    """

    account = (server_id or provider_id).strip()
    if not account:
        return None
    rule = provider_rule()
    if not rule.required:
        return None
    allowed = {entry.casefold() for entry in rule.allowed}
    if any(name.casefold() in allowed for name in _names(account)):
        return None
    return ProviderNotAllowed(account, rule)


#: The provider the running turn was admitted on.
_TURN_PROVIDER: ContextVar[str] = ContextVar("clio_turn_provider", default="")


def require_provider(provider_id: str, *, server_id: str = "", at: str) -> None:
    """Raise when ``provider_id`` may not be used; ``at`` names the place that asked.

    The provider a running turn was admitted on passes until that turn ends.

    Raises:
        ProviderNotAllowed: It is not on the list. The refusal is kept with the policy's
            violations (``GET /v1/policy/effective``).
    """

    account = (server_id or provider_id).strip()
    if account and account == _TURN_PROVIDER.get():
        return
    refusal = provider_refusal(provider_id, server_id=server_id)
    if refusal is None:
        return
    record_policy_violation(
        blocked_key=ALLOWED_KEY, reason=f"{PROVIDER_NOT_ALLOWED}: {refusal.provider_id}", source=at
    )
    raise refusal


@contextmanager
def turn_on_provider(provider_id: str, *, server_id: str = "") -> Iterator[None]:
    """Run one turn's model work on ``provider_id``, checked once as it starts.

    Raises:
        ProviderNotAllowed: The policy does not allow it now, whatever an outer turn runs on.
    """

    token = _TURN_PROVIDER.set("")
    try:
        require_provider(provider_id, server_id=server_id, at="turn")
        _TURN_PROVIDER.set((server_id or provider_id).strip())
        yield
    finally:
        _TURN_PROVIDER.reset(token)


__all__ = [
    "ALLOWED_KEY",
    "PROVIDER_NOT_ALLOWED",
    "REQUIRE_KEY",
    "ProviderNotAllowed",
    "ProviderRule",
    "provider_refusal",
    "provider_rule",
    "require_provider",
    "turn_on_provider",
]
