"""Reasoning effort for plan-mode turns.

Planning has its own effort setting beside the composer's per-message
``behavior.reasoning_effort`` (as Codex has ``plan_mode_reasoning_effort``). A
turn that runs while its session is in plan mode uses, in order:

1. the message's ``behavior.plan_reasoning_effort`` (source ``plan_message``);
2. the configured ``lm.plan_thinking_level`` (env ``CLIO_LM_PLAN_THINKING_LEVEL``,
   source ``plan_setting``);
3. the highest level the turn's model offers (source ``plan_highest``), read from
   the same effective ``ThinkingSpec`` the model picker's reasoning control shows.

The plan level replaces the message's normal level for that turn, and the turn's
reasoning provenance records the level it replaced (``plan_mode``). When no level
applies (a model whose thinking is not controllable, or with no thinking record
yet) the turn keeps its normal level and the provenance says why
(``plan_mode.applied: false``).

A turn that enters plan mode with ``plan_enter`` keeps planning in the same model
loop. :class:`PlanEffortSwitch` re-leases that loop's model at the plan level
before its next step, through the session model-client owner every provider uses,
and records the switch as an ``agent.reasoning.switched`` event.
"""

from __future__ import annotations

import contextlib
import dataclasses
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import Message

#: ``AgentDef.metadata`` key holding the plan-mode record a turn's provenance shows.
TURN_REASONING_PLAN_KEY = "turn_reasoning_plan"
#: ``AgentDef.metadata`` key carrying the message's plan effort to a turn that
#: starts outside plan mode, for :class:`PlanEffortSwitch` if it enters mid-turn.
TURN_PLAN_EFFORT_KEY = "turn_plan_reasoning_effort"
#: Highest level chosen automatically by ``plan_highest``. Levels above ``high``
#: (``xhigh``/``max``/``ultra``) allow unbounded thinking that stalls multi-step
#: plan turns for tens of minutes per step (verified live on ``claude-opus-5-5``
#: at ``--effort=max``: >150 s with zero text on a two-sentence plan prompt vs
#: 28 s total at ``high``). Explicit ``behavior.plan_reasoning_effort`` or
#: ``lm.plan_thinking_level`` overrides remain uncapped.
AUTO_PLAN_MAX_LEVEL = "high"


@dataclasses.dataclass(frozen=True)
class PlanLevel:
    """The level a plan-mode turn runs at, or why it has none."""

    level: str = ""
    source: str = ""
    reason: str = ""


def in_plan_mode(session: Any) -> bool:
    """Whether ``session`` is in plan mode."""

    return str(getattr(session, "mode", "") or "") == "plan"


def message_plan_effort(user_msg: "Message") -> str:
    """The message's ``behavior.plan_reasoning_effort``, or ``""``."""

    metadata = user_msg.metadata if isinstance(user_msg.metadata, dict) else {}
    behavior = metadata.get("behavior")
    if not isinstance(behavior, dict):
        return ""
    return str(behavior.get("plan_reasoning_effort") or "").strip().lower()


def configured_plan_level() -> str:
    """The person's configured plan-mode level, or ``""`` for the model's highest."""

    from clio_agent import conf  # noqa: PLC0415

    value = conf.resolve(
        "lm.plan_thinking_level", env="CLIO_LM_PLAN_THINKING_LEVEL", default="", cast=conf.as_str
    )
    return str(value or "").strip().lower()


def offered_levels(
    provider_id: str, provider_kind: str, api_base: str, model_id: str
) -> tuple[list[str], str]:
    """``(levels, reason)``: the levels this model offers, off its effective
    ``ThinkingSpec``, weakest first; no levels and the reason when none are offered."""

    from clio_agent.gact.provider_catalog import offered_reasoning_levels  # noqa: PLC0415
    from clio_agent.lm.request_builder import local_first_effective  # noqa: PLC0415
    from clio_agent.providers.capabilities import endpoint as capability_endpoint  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
    from clio_agent.providers.thinking_levels import LEVEL_ORDER  # noqa: PLC0415

    preset = get_provider(provider_id)
    litellm_prefix = preset.litellm_prefix if preset is not None else provider_kind
    dialect = capability_endpoint.dialect_for_provider(provider_kind, litellm_prefix, provider_id)
    effective = local_first_effective(
        provider_id, api_base, model_id, dialect=dialect, litellm_prefix=litellm_prefix
    )
    if not effective.thinking.known:
        return [], "model_thinking_unknown"
    levels = [x for x in offered_reasoning_levels(effective.thinking.spec) if x in LEVEL_ORDER]
    if not levels:
        return [], effective.thinking.reason or "thinking_not_controllable"
    return sorted(levels, key=LEVEL_ORDER.index), ""


def highest_offered_level(
    provider_id: str, provider_kind: str, api_base: str, model_id: str
) -> PlanLevel:
    """The strongest bounded level this model offers, off its effective ``ThinkingSpec``.

    Capped at :data:`AUTO_PLAN_MAX_LEVEL` so automatic plan mode never silently
    escalates into unbounded ``xhigh``/``max``/``ultra`` thinking loops.
    """

    from clio_agent.providers.thinking_levels import LEVEL_ORDER  # noqa: PLC0415

    levels, reason = offered_levels(provider_id, provider_kind, api_base, model_id)
    if not levels:
        return PlanLevel(reason=reason)
    cap_idx = LEVEL_ORDER.index(AUTO_PLAN_MAX_LEVEL)
    bounded = [lvl for lvl in levels if LEVEL_ORDER.index(lvl) <= cap_idx]
    chosen = bounded[-1] if bounded else levels[0]
    return PlanLevel(chosen, "plan_highest")


def plan_level(
    provider_id: str,
    provider_kind: str,
    api_base: str,
    model_id: str,
    *,
    requested: str = "",
) -> PlanLevel:
    """The plan-mode level: the message's, then the setting, then the model's highest."""

    if requested:
        return PlanLevel(requested, "plan_message")
    configured = configured_plan_level()
    if configured:
        return PlanLevel(configured, "plan_setting")
    return highest_offered_level(provider_id, provider_kind, api_base, model_id)


def turn_plan_level(app: "FastAPI | None", user_msg: "Message", agent_def: Any) -> PlanLevel:
    """The plan-mode level for a turn that starts in plan mode."""

    requested = message_plan_effort(user_msg)
    if requested or app is None:
        return plan_level("", "", "", "", requested=requested)
    from clio_agent.gact.providers.config import (  # noqa: PLC0415
        _active_lm_model_ref,
        _effective_lm_config,
        _provider_runtime_kind,
    )

    active = _active_lm_model_ref(app)
    config = _effective_lm_config(app)
    provider_id = agent_def.default_provider or active.get("provider_id", "")
    model_id = agent_def.default_model or active.get("model_id", "")
    kind = _provider_runtime_kind(provider_id) or str(config.get("provider") or "")
    return plan_level(provider_id, kind, str(config.get("api_base") or ""), model_id)


class PlanEffortSwitch:
    """Move a running model loop to the plan level once its session enters plan mode.

    A loop that starts in plan mode already runs at the plan level (the turn's
    overlay), so only a loop that starts outside it is switched, once.
    ``requested`` is the turn message's ``behavior.plan_reasoning_effort``.
    """

    def __init__(self, sid: str, requested: str = "") -> None:
        self._sid = sid
        self._requested = requested
        self._stack = contextlib.ExitStack()
        self._settled = in_plan_mode(self._session())

    def _session(self) -> Any:
        from clio_agent.gact import context  # noqa: PLC0415

        app = context.active_app()
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        return sessions.get(self._sid) if sessions is not None and self._sid else None

    def switch(self, lm: Any) -> Any:
        """Return the model the loop's next step runs on: ``lm``, or a plan-level lease."""

        if self._settled or not in_plan_mode(self._session()):
            return lm
        self._settled = True
        from clio_agent.config import LMProviderConfig  # noqa: PLC0415

        config = getattr(lm, "_clio_provider_config", None)
        if not isinstance(config, LMProviderConfig):
            self._record(lm, None, PlanLevel(reason="model_not_clio_configured"))
            return lm
        planned = plan_level(
            str(config.provider_id or config.provider),
            str(config.provider),
            str(config.api_base or ""),
            str(config.model),
            requested=self._requested,
        )
        if not planned.level or planned.level == config.thinking_level:
            self._record(lm, config, planned, applied=False)
            return lm
        from clio_agent.gact import context  # noqa: PLC0415
        from clio_agent.lm.session_clients import session_model  # noqa: PLC0415

        scope = context.active_react_scope()
        replaced = dataclasses.replace(config, thinking_level=planned.level)
        switched = self._stack.enter_context(session_model(replaced, scope, self._sid))
        self._record(lm, config, planned, applied=True)
        return switched

    def _record(self, lm: Any, config: Any, planned: PlanLevel, *, applied: bool = False) -> None:
        from clio_agent.gact import context  # noqa: PLC0415
        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        app = context.active_app()
        if app is None:
            return
        payload = {
            "plan_mode": {
                "applied": applied,
                "level": planned.level,
                "source": planned.source,
                "replaced_level": str(getattr(config, "thinking_level", "") or ""),
                **({"reason": planned.reason or "already_at_plan_level"} if not applied else {}),
            },
            "model": str(getattr(lm, "model", "") or ""),
        }
        level = planned.level or "unchanged"
        _emit_semantic_event(
            app,
            self._sid,
            "agent.reasoning.switched",
            turn_id=context.current_turn().turn_id,
            status="completed",
            summary=f"Plan mode entered mid-turn; reasoning effort {level}.",
            payload=payload,
        )

    def close(self) -> None:
        """Release the plan-level lease, if any."""

        self._stack.close()


__all__ = [
    "AUTO_PLAN_MAX_LEVEL",
    "TURN_PLAN_EFFORT_KEY",
    "TURN_REASONING_PLAN_KEY",
    "PlanEffortSwitch",
    "PlanLevel",
    "configured_plan_level",
    "highest_offered_level",
    "in_plan_mode",
    "message_plan_effort",
    "offered_levels",
    "plan_level",
    "turn_plan_level",
]
