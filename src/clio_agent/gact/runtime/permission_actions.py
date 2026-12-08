"""The answers a permission question can get and the actions a policy can carry, defined once.

A person answers a question with one of :data:`ANSWERS`. :data:`STANDARD_ANSWERS` are
offered on every question; a question may offer more in its row's ``actions`` (a
``run_code`` script's question adds ``allow_script``, "Allow for the rest of this
script"), and an answer outside the standard set is valid only when its row offers it.
A stored policy carries one of :data:`POLICY_ACTIONS`; ``allow_script`` is never a
policy, since it lasts for one script.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from typing import Any

__all__ = [
    "ALLOWING",
    "ALLOW_SCRIPT",
    "ANSWERS",
    "POLICY_ACTIONS",
    "POLICY_ALLOWING",
    "STANDARD_ANSWERS",
    "allows",
    "host_pattern_matches",
    "offered",
]

ALLOW_SCRIPT = "allow_script"
#: Offered on every question, in this order.
STANDARD_ANSWERS: tuple[str, ...] = ("allow", "deny", "allow_session", "allow_workspace")
#: Stored policy actions that let a call run.
POLICY_ALLOWING = frozenset({"allow", "allow_session", "allow_workspace"})
#: Every action a stored policy may carry.
POLICY_ACTIONS = POLICY_ALLOWING | {"deny", "ask"}
#: Answers that let the call run.
ALLOWING = POLICY_ALLOWING | {ALLOW_SCRIPT}
#: Every answer a question can get.
ANSWERS = ALLOWING | {"deny"}


def allows(action: object) -> bool:
    """Whether an answer lets the call run."""
    return action in ALLOWING


def host_pattern_matches(
    candidate: str, host_pattern: str, *, include_subdomains: bool = True
) -> bool:
    """Match ``candidate`` against ``host_pattern``, covering subdomains for bare site grants."""
    hp = host_pattern.strip().lower()
    if not hp:
        return False
    cand = candidate.strip().lower()
    if fnmatch.fnmatchcase(cand, hp):
        return True
    return include_subdomains and "*" not in hp and "?" not in hp and cand.endswith(f".{hp}")


def offered(row: Mapping[str, Any], action: str) -> bool:
    """Whether ``action`` is a valid answer to the question in ``row``."""
    if action not in ANSWERS:
        return False
    extra = row.get("actions")
    if extra:  # a question that names its answers takes only those
        return action in extra
    return action in STANDARD_ANSWERS and row.get("kind") != "folder_access"
