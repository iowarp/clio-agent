"""The fields a permission rule may have, and what is said about any other.

A rule with a misspelled field looks saved and does nothing: a ``deny`` for a site written
with ``pattern`` instead of ``host_pattern`` never matches, so nothing is blocked. A rule
that arrives (``PUT`` and ``POST /v1/policies``) with a field no rule has is refused.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.runtime.grant_resolver import (
    _VALID_KINDS as VALID_KINDS,
)
from clio_agent.gact.runtime.grant_resolver import (
    HOST_KINDS,
    KIND_READ,
    KIND_ROOT,
)

#: Every field of a stored rule, and ``id``, which the list serves and nothing stores.
RULE_FIELDS: tuple[str, ...] = (
    *("scope", "scope_id", "action", "kind", "priority"),
    *("tool_name_pattern", "path_pattern", "host_pattern", "fingerprint"),
    *("modes", "on", "grantor", "source", "created_from_permission_id", "metadata", "id"),
)


def unknown_fields(policy: Mapping[str, Any]) -> list[str]:
    """The fields of ``policy`` that no rule has."""

    return sorted(str(field) for field in policy if field not in RULE_FIELDS)


def unknown_field_message(policy: Mapping[str, Any], field: str) -> str:
    """Why ``field`` is refused, with the field that was probably meant."""

    kind = str(policy.get("kind") or "").strip()
    subject = "tool_name_pattern"
    if kind in HOST_KINDS:
        subject = "host_pattern"
    elif kind in (KIND_ROOT, KIND_READ):
        subject = "path_pattern"
    about = f"a {kind} rule" if kind in VALID_KINDS else "a rule"
    near = difflib.get_close_matches(field, RULE_FIELDS, n=1, cutoff=0.75)
    if near:
        return f"{about} has no field {field!r}; did you mean {near[0]!r}?"
    fields = ", ".join(name for name in RULE_FIELDS if name != "id")
    return (
        f"{about} has no field {field!r}; what it is about goes in {subject!r}. "
        f"The fields of a rule: {fields}"
    )


__all__ = ["RULE_FIELDS", "unknown_field_message", "unknown_fields"]
