"""One permission rule at a time: identify, add and remove a row of ``/v1/policies``.

``PUT /v1/policies`` replaces the person's whole list. A script that wants one rule more
uses ``POST /v1/policies`` and ``DELETE /v1/policies/{id}``, whose work is here: the same
validation as the ``PUT``, done under
:data:`~clio_agent.gact.runtime.permission_policies.POLICY_LOCK`, so an answer a person
gives at the same moment is not lost.

A rule's id is computed from what the rule says (:func:`rule_id`) and never stored, so
every row has one, whoever wrote it, and it is the same after a restart.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime.grant_record import GrantRecord
from clio_agent.gact.runtime.grant_resolver import migrate_priorities, next_append_priority
from clio_agent.gact.runtime.newer_rules import not_applied, stored_id
from clio_agent.gact.runtime.permission_policies import (
    POLICY_LOCK,
    _flush_permission_policies,
    _validate_permission_policies,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

_TEXT_FIELDS = (
    "scope",
    "scope_id",
    "action",
    "tool_name_pattern",
    "path_pattern",
    "host_pattern",
    "fingerprint",
)


class InvalidRule(ValueError):
    """A rule the ``PUT`` would refuse; ``errors`` is its list of problems."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("invalid permission rule; nothing was changed")
        self.errors = errors


def rule_id(policy: Mapping[str, Any]) -> str:
    """The id of a rule: its scope, action, patterns and narrowing axes, hashed.

    Its priority and who granted it are left out: two rows that say the same thing are
    one rule, so removing it leaves neither in force.
    """

    said: dict[str, Any] = {key: str(policy.get(key) or "") for key in _TEXT_FIELDS}
    said["kind"] = GrantRecord._kind_for_row(policy)
    for axis in ("modes", "on"):
        said[axis] = sorted(str(value) for value in policy.get(axis) or [])
    return "rule_" + hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()[:20]


def rule_view(policy: Mapping[str, Any]) -> dict[str, Any]:
    """A stored rule as the API shows it: the row and its id."""

    return {**policy, "id": rule_id(policy)}


def add_rule(app: FastAPI, rule: Any) -> tuple[dict[str, Any], bool]:
    """Add one rule; returns it and whether it is new.

    Adding a rule never loosens what is in force: a ``deny`` goes above every other rule,
    and an ``allow`` or ``ask`` below every other one. A rule with a ``priority`` of its
    own keeps it. A rule that is already there is not added twice.

    Raises:
        InvalidRule: The rule is not valid; nothing was changed.
    """

    if isinstance(rule, Mapping):
        rule = {key: value for key, value in rule.items() if key != "id"}
    clean, errors = _validate_permission_policies([rule])
    if errors:
        raise InvalidRule([{k: v for k, v in row.items() if k != "index"} for row in errors])
    added = clean[0]
    identity = rule_id(added)
    with POLICY_LOCK:
        policies = migrate_priorities(app.state.permission_policies)
        same = [row for row in policies if rule_id(row) == identity]
        others = [row for row in policies if rule_id(row) != identity]
        if added.get("priority") is None:
            if added["action"] == "deny":
                added["priority"] = max((int(r["priority"]) for r in others), default=0) + 1
            elif same:
                return dict(same[0]), False
            else:
                added["priority"] = next_append_priority(others)
        app.state.permission_policies = [*others, added]
        _flush_permission_policies(app)
        return dict(added), not same


def remove_rule(app: FastAPI, identity: str) -> list[dict[str, Any]]:
    """Remove the rule with this id; returns the removed rows, none when it is unknown."""

    with POLICY_LOCK:
        policies = app.state.permission_policies
        removed = [row for row in policies if rule_id(row) == identity]
        if removed:
            app.state.permission_policies = [row for row in policies if rule_id(row) != identity]
            _flush_permission_policies(app)
            return [dict(row) for row in removed]
        # One that is not in force here is in the file alone.
        stored = not_applied(getattr(app.state, "permission_policies_path", None))
        removed = [row for row in stored if stored_id(row) == identity]
        if removed:
            _flush_permission_policies(app, without=identity)
        return removed


__all__ = ["InvalidRule", "add_rule", "remove_rule", "rule_id", "rule_view"]
