"""Whether a script may bring peers of its own: the one owner of the answer.

A peer a script defines (:func:`clio.external.defined_by_script`) starts a program on the
machine CLIO runs on, or sends text to an address the script chose. ``peers`` in the
operator's own configuration and the peers of trusted plugins are not affected.

``external_agents.allow_script_defined`` says it: true unless somebody turned it off. An
organization locks it to false in a managed policy; without one the server's own
``config.yaml`` or environment hold the same way. A workspace's file may not set it.
"""

from __future__ import annotations

from typing import Any

from clio_agent.policy.loader import lock_reason, locked_keys, record_policy_violation

ALLOW_KEY = "external_agents.allow_script_defined"
#: The typed reason of every refusal here.
SCRIPT_PEERS_NOT_ALLOWED = "script_peers_not_allowed"


class ScriptPeersNotAllowed(RuntimeError):
    """This server takes no peer that a script defines."""

    code = SCRIPT_PEERS_NOT_ALLOWED

    def __init__(self, *, managed: bool, reason: str = "") -> None:
        self.managed = managed
        self.reason = reason
        who = "Your organization does" if managed else "This CLIO server is set to"
        verb = "not allow" if managed else "refuse"
        why = f" ({reason})" if reason else ""
        ask = (
            "ask whoever manages this computer"
            if managed
            else f"set {ALLOW_KEY} to true in the server's configuration"
        )
        super().__init__(
            f"{who} {verb} external agents that a script defines itself{why}. Use one that is "
            f"installed or was added on the server, or {ask}."
        )

    def details(self) -> dict[str, Any]:
        """The refusal's facts, as every surface reports them."""

        return {
            "policy_key": ALLOW_KEY,
            "set_by": "organization" if self.managed else "server",
            "policy_reason": self.reason,
        }


def allowed() -> bool:
    """Whether a script may bring peers of its own now."""

    from clio_agent import conf  # noqa: PLC0415 - conf reads the policy's locks

    return conf.resolve(
        "external_agents.allow_script_defined",
        env="CLIO_EXTERNAL_AGENTS_ALLOW_SCRIPT_DEFINED",
        default=True,
        cast=conf.as_bool,
    )


def refusal(*, at: str = "") -> ScriptPeersNotAllowed | None:
    """Why a script's own peer may not be used, or ``None`` when it may.

    ``at`` names the place that tried to use one, and keeps the refusal with the policy's
    violations (``GET /v1/policy/effective``). A listing, which uses none, leaves it out.
    """

    if allowed():
        return None
    if at:
        record_policy_violation(blocked_key=ALLOW_KEY, reason=SCRIPT_PEERS_NOT_ALLOWED, source=at)
    return ScriptPeersNotAllowed(
        managed=ALLOW_KEY in locked_keys(), reason=lock_reason(ALLOW_KEY) or ""
    )


__all__ = [
    "ALLOW_KEY",
    "SCRIPT_PEERS_NOT_ALLOWED",
    "ScriptPeersNotAllowed",
    "allowed",
    "refusal",
]
