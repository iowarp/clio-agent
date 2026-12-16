"""A script's run limits: most model steps and most spend over a session tree.

A session created with ``max_turns`` or ``max_budget_usd`` (``gact/run_request.py``)
stores them as ``run_limits`` in its metadata. Every model step of every session in
its tree (the agent's ReAct steps, and through its children a flow's work) calls
:func:`check_before_step` before it calls the model:

* ``max_turns`` counts model steps across the tree, in this server process;
* ``max_budget_usd`` compares the tree's recorded spend (finished turns,
  :func:`clio_agent.gact.fleet.spend.tree_spend`) plus this turn's calls so far with
  the budget. A step already in flight elsewhere in the tree finishes; the next one
  stops.
* ``max_budget_tokens`` does the same with tokens (input, cached and output), the
  cap that holds on a subscription, whose calls report no cost.

Reaching a limit records ``run_limit_reached`` on the root (once) and fails the step
with the typed error ``run_limit_reached`` naming the limit, so the turn ends failed
and every later step in the tree fails the same way, until :func:`set_budget`
changes the budget.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from clio_agent.errors import ClioError
from clio_agent.gact.unattended import LIMIT_REACHED_KEY, RUN_LIMITS_KEY, run_root

ERROR_TYPE = "run_limit_reached"
_LOCK = threading.Lock()
_NOUNS = {"max_turns": "model steps", "max_budget_tokens": "tokens used"}


class RunLimitReached(ClioError):
    """A run reached one of its limits; ``details.limit`` names it."""

    def __init__(self, limit: str, value: float, observed: float) -> None:
        noun = _NOUNS.get(limit, "USD spent")
        super().__init__(
            f"the run reached its {limit} limit ({value:g}; {observed:g} {noun})",
            error_type=ERROR_TYPE,
            details={"limit": limit, "value": value, "observed": observed},
        )


def _steps(app: Any) -> dict[str, int]:
    state = app.state
    counts = getattr(state, "run_limit_steps", None)
    if counts is None:
        counts = state.run_limit_steps = {}
    return counts


def _turn_spend() -> tuple[float, int]:
    from clio_agent.gact.usage import _usage_from_turn_calls  # noqa: PLC0415

    usage = _usage_from_turn_calls(0)
    tokens = sum(
        int(usage.get(key) or 0) for key in ("input", "output", "cache_read", "cache_write")
    )
    return float(usage.get("cost_usd", 0.0) or 0.0), tokens


def _tree_spend(app: Any, root_id: str) -> tuple[float, int]:
    from clio_agent.gact.fleet.spend import tree_spend  # noqa: PLC0415

    rows = tree_spend(app, root_id).by_model.values()
    return sum(spend.cost_usd for spend in rows), sum(spend.tokens for spend in rows)


def check_before_step(
    app: Any, session_id: str, *, in_flight_usd: float = 0.0, in_flight_tokens: int = 0
) -> None:
    """Raise :class:`RunLimitReached` when the run of ``session_id`` is at a limit.

    ``in_flight_usd`` and ``in_flight_tokens`` are spend of the current turn that its
    caller metered outside this process's turn calls (a Code engine's model proxy).
    """

    root = run_root(app, session_id)
    metadata = (root.metadata or {}) if root is not None else {}
    limits = metadata.get(RUN_LIMITS_KEY) or {}
    if not limits:
        return
    reached = metadata.get(LIMIT_REACHED_KEY)
    if isinstance(reached, dict) and reached.get("limit"):
        raise RunLimitReached(
            str(reached["limit"]), float(reached["value"]), float(reached["observed"])
        )
    found: tuple[str, float, float] | None = None
    if "max_turns" in limits:
        with _LOCK:
            counts = _steps(app)
            counts[root.id] = counts.get(root.id, 0) + 1
            step = counts[root.id]
        if step > int(limits["max_turns"]):
            found = ("max_turns", float(limits["max_turns"]), float(step - 1))
    if found is None and ({"max_budget_usd", "max_budget_tokens"} & limits.keys()):
        tree_usd, tree_tokens = _tree_spend(app, root.id)
        turn_usd, turn_tokens = _turn_spend()
        spent = tree_usd + turn_usd + in_flight_usd
        used = tree_tokens + turn_tokens + in_flight_tokens
        if "max_budget_usd" in limits and spent >= float(limits["max_budget_usd"]):
            found = ("max_budget_usd", float(limits["max_budget_usd"]), round(spent, 6))
        elif "max_budget_tokens" in limits and used >= int(limits["max_budget_tokens"]):
            found = ("max_budget_tokens", float(limits["max_budget_tokens"]), float(used))
    if found is None:
        return
    limit, value, observed = found
    record = {
        "limit": limit,
        "value": value,
        "observed": observed,
        "session_id": session_id,
        "reached_at": datetime.now(timezone.utc).isoformat(),
    }
    app.state.sessions.update(root.id, metadata_patch={LIMIT_REACHED_KEY: record})
    raise RunLimitReached(limit, value, observed)


__all__ = ["ERROR_TYPE", "RunLimitReached", "check_before_step"]


def budget_limits(limits: dict[str, Any], usd: float | None, tokens: int | None) -> dict[str, Any]:
    """``limits`` with its budget caps set: ``None`` keeps a cap, ``0`` removes it."""

    out = dict(limits)
    for key, value in (("max_budget_usd", usd), ("max_budget_tokens", tokens)):
        if value is None:
            continue
        if value:
            out[key] = float(value) if key == "max_budget_usd" else int(value)
        else:
            out.pop(key, None)
    return out


def set_budget(app: Any, session_id: str, usd: float | None, tokens: int | None) -> dict[str, Any]:
    """Change a session's budget caps and clear a limit it reached, so its next step checks again."""

    session = app.state.sessions.get(session_id)
    current = dict(
        ((session.metadata or {}) if session is not None else {}).get(RUN_LIMITS_KEY) or {}
    )
    limits = budget_limits(current, usd, tokens)
    app.state.sessions.update(
        session_id, metadata_patch={RUN_LIMITS_KEY: limits, LIMIT_REACHED_KEY: None}
    )
    return limits
