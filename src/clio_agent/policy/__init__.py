"""Managed policy profile loader, compiler, and Organization template for CLIO Agent."""

from typing import TYPE_CHECKING, Any

from clio_agent.policy.loader import (
    active_managed_policy,
    active_managed_policy_source_path,
    is_key_locked,
    load_managed_policy,
    lock_reason,
    locked_keys,
    managed_defaults,
    managed_policy_notices,
    reload_managed_policy,
)

if TYPE_CHECKING:
    from clio_agent.policy.factory import (
        PolicyCompilationError,
        PolicyFactory,
        organization_policy_template,
    )


def __getattr__(name: str) -> Any:
    """Keep config discovery independent of the schema-heavy policy compiler."""
    if name in {"PolicyCompilationError", "PolicyFactory", "organization_policy_template"}:
        from clio_agent.policy import factory  # noqa: PLC0415

        return getattr(factory, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "PolicyCompilationError",
    "PolicyFactory",
    "active_managed_policy",
    "active_managed_policy_source_path",
    "is_key_locked",
    "load_managed_policy",
    "lock_reason",
    "locked_keys",
    "managed_defaults",
    "managed_policy_notices",
    "organization_policy_template",
    "reload_managed_policy",
]
