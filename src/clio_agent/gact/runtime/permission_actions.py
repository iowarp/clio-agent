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
import ipaddress
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from publicsuffixlist import PublicSuffixList

__all__ = [
    "ALLOWING",
    "ALLOW_SCRIPT",
    "ANSWERS",
    "POLICY_ACTIONS",
    "POLICY_ALLOWING",
    "STANDARD_ANSWERS",
    "allows",
    "host_pattern_matches",
    "is_over_wide_browser_host_pattern",
    "is_public_suffix",
    "offered",
    "site_domain_for_host",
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


@lru_cache(maxsize=1)
def _psl() -> PublicSuffixList:
    """Bundled offline Public Suffix List (ICANN + private section); never fetches at runtime."""
    return PublicSuffixList(accept_unknown=False)


def is_public_suffix(host: str) -> bool:
    """Whether ``host`` is itself a public or private suffix in the Public Suffix List."""
    clean = host.strip().lower().rstrip(".")
    if not clean or "*" in clean or "?" in clean:
        return False
    return _psl().is_public(clean)


def is_over_wide_browser_host_pattern(pattern: str) -> bool:
    """Whether a ``browser_host`` pattern would grant an entire public or private suffix."""
    hp = pattern.strip().lower().rstrip(".")
    if not hp:
        return False
    if hp.startswith("*."):
        hp = hp[2:]
    return is_public_suffix(hp)


def site_domain_for_host(host: str) -> str:
    """Registrable site domain for ``host`` using the bundled Public Suffix List.

    Includes the PSL private section so multi-tenant hosting suffixes stay bounded to
    their own tenant (``foo.github.io`` -> ``foo.github.io``, ``myblog.blogspot.com`` ->
    ``myblog.blogspot.com``, ``app.azurestaticapps.net`` -> ``app.azurestaticapps.net``).
    Unknown suffixes, IP addresses, ``localhost``, and single-label hosts fall back to the
    exact host, never a wider pattern.
    """
    clean = host.strip().lower().rstrip(".")
    if not clean or clean == "localhost" or "." not in clean:
        return clean
    try:
        ipaddress.ip_address(clean.strip("[]"))
        return clean
    except ValueError:
        pass
    registrable = _psl().privatesuffix(clean)
    return registrable if registrable else clean


def allows(action: object) -> bool:
    """Whether an answer lets the call run."""
    return action in ALLOWING


def host_pattern_matches(
    candidate: str, host_pattern: str, *, include_subdomains: bool = True
) -> bool:
    """Match ``candidate`` against ``host_pattern``, covering subdomains for bare site grants."""
    hp = host_pattern.strip().lower().rstrip(".")
    if not hp or is_over_wide_browser_host_pattern(hp):
        return False
    cand = candidate.strip().lower().rstrip(".")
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
