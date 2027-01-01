"""Read rules CLIO ships, seeded once as ordinary permission policies.

Four ``fs_read`` rules for every workspace (``scope_id "*"``), seeded like the shipped network
rules (:mod:`.default_network_rules`: recorded under ``seeded_default_rules``, never seeded
again once removed or edited, in the bottom priority band) and shown in Settings > Permissions:

* ``read-anywhere`` (Allow ``*``): tools and fenced commands read anywhere on the computer;
* ``read-stored-secrets`` (Block ``:stored_secrets``): sign-in tokens and API keys are never
  read. Block wins over Allow (:mod:`clio_agent.runtime.read_rules`).
* ``read-clio-folders`` (Ask ``:clio_folders``): the person is asked before a tool reads
  CLIO's own settings, conversations or logs;
* ``read-sign-ins`` (Ask ``:sign_ins``): the person is asked before a tool reads a key or sign-in
  of their own (:mod:`clio_agent.runtime.sign_ins`).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from clio_agent.gact.runtime.default_network_rules import SOURCE, read_seeded
from clio_agent.gact.runtime.grant_resolver import ANY_WORKSPACE, KIND_READ, SHIPPED_RULE_PRIORITY
from clio_agent.runtime.read_rules import (
    ACTION_ASK,
    ACTION_BLOCK,
    DEFAULT_READ_RULES,
    POLICIES_ENV,
    ReadRule,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: The fleet-restart reason when the person's read rules change.
REASON_READ_RULES_CHANGED = "read_rules_changed"


def _policy(rule: ReadRule, version: str) -> dict[str, Any]:
    return {
        "kind": KIND_READ,
        "scope": "workspace",
        "scope_id": ANY_WORKSPACE,
        "path_pattern": rule.pattern,
        "action": {ACTION_BLOCK: "deny", ACTION_ASK: "ask"}.get(rule.action, "allow"),
        "priority": SHIPPED_RULE_PRIORITY,
        "metadata": {
            "source": SOURCE,
            "default_id": rule.rule_id,
            "protocol": "file read",
            "reason": rule.reason,
            "since": version,
        },
    }


def seed_default_read_rules(app: FastAPI) -> list[str]:
    """Append each shipped read rule this policy file has never seeded; return the seeded ids.

    Also names the policy file in :data:`~clio_agent.runtime.read_rules.POLICIES_ENV`, so the
    processes this server starts (fleet servers, fenced commands) read the same rules.
    """

    import os  # noqa: PLC0415

    from clio_agent import __version__  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _flush_permission_policies,
    )

    path = getattr(app.state, "permission_policies_path", None)
    if path is None:
        return []
    os.environ[POLICIES_ENV] = str(path)
    seeded = read_seeded(Path(path))
    if seeded is None:
        logger.warning("reason=default_read_rules_unread path=%s", path)
        return []
    added: list[str] = []
    for rule in DEFAULT_READ_RULES:
        if rule.rule_id in seeded:
            continue
        app.state.permission_policies.append(_policy(rule, __version__))
        seeded[rule.rule_id] = __version__
        added.append(rule.rule_id)
    if added:
        app.state.seeded_default_rules = seeded
        _flush_permission_policies(app)
        logger.info("reason=default_read_rules_seeded ids=%s", ",".join(added))
    return added


def _read_rows(policies: Any) -> list[Any]:
    return [p for p in policies or () if isinstance(p, dict) and p.get("kind") == KIND_READ]


def restart_fleets_on_read_change(app: FastAPI, before: Any, after: Any) -> dict[str, str]:
    """Restart every resident fleet when the read rules changed; return each fleet's outcome.

    A fleet server's fence is composed when it spawns, so it keeps the read rules of that
    moment. As with a write-root grant, the reaper restarts an idle fleet now and a busy one
    at its next drain; per-call children compose with the new rules anyway.
    """

    if _read_rows(before) == _read_rows(after):
        return {}
    agent = getattr(app.state, "agent", None)
    reaper = getattr(agent, "_workspace_reaper", None)
    state = getattr(agent, "_workspace_state", None)
    if reaper is None or not callable(state):
        logger.info("reason=read_rules_changed fleets=none_resident (no live agent)")
        return {}
    lock, executors, _leases = cast("tuple[Any, dict[str, Any], Any]", state())
    with lock:
        keys = [str(key) for key in executors]
    outcomes = {key: str(reaper.request_restart(key, REASON_READ_RULES_CHANGED)) for key in keys}
    logger.warning("reason=read_rules_changed fleets=%s", outcomes or "none_resident")
    return outcomes


__all__ = ["REASON_READ_RULES_CHANGED", "restart_fleets_on_read_change", "seed_default_read_rules"]
