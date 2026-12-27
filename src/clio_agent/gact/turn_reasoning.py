"""Reasoning effort for one turn: the message's, else the session's.

The composer sends ``behavior.reasoning_effort`` with every message, and
``message_submission`` stores it on the user message, but nothing read it: only
the global ``thinking_level`` ever reached the LM. This module applies it.

The level is overlaid onto the turn's LOCAL agent copy as
``parameters["thinking_level"]`` — the same per-expert override
:func:`clio_agent.providers.lm_spec.build_spec` already honors — so it flows
through the ordinary spec -> resolver -> ``create_lm`` chain and is translated
by :func:`clio_agent.lm.request_builder.build_request_kwargs` (via
:func:`clio_agent.lm.dialect_wire.thinking_wire`, driven by the model's own
``ThinkingSpec``) into the provider-correct kwargs of the LM that runs under
the turn's ``dspy.context``. Nothing global is mutated; the next turn without a
per-message level runs on the session's own effort (``metadata.effort``, when a person
or a client chose one), else on the configured level again.

:func:`turn_reasoning_provenance` records what was requested and what the
provider will actually receive, so the effective level is visible in the
turn's ``agent_runtime`` provenance (the ``llm.request.started`` trace payload).

Spawned children
----------------
A child session's first message carries no level of its own. When the parent's
turn ran on a PER-MESSAGE level or its session's effort, the child inherits that level if -- and only
if -- it resolves to the same provider and model as the parent turn (a level is
a property of one model's effort scale; ``max`` on Fable means nothing on
gpt-oss). Otherwise the child runs on its own/global level and its provenance
records ``inherited: false, reason: "different_model"``. The parent's level is
kept per parent TURN by :func:`record_turn_reasoning` (in memory, bounded, pruned
with its session) and the child finds it through the ``parent_turn_id`` its
assignment captured at spawn -- so a later turn of the parent cannot change what
an already-spawned background child inherits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import AgentDef, Message

#: ``AgentDef.metadata`` key naming the layer that chose this turn's level.
TURN_REASONING_SOURCE_KEY = "turn_reasoning_source"
#: The source of a turn that runs on its session's effort (``metadata.effort``).
TURN_REASONING_SOURCE_SESSION = "session"
#: ``AgentDef.metadata`` key recording a session effort that could not be applied.
TURN_REASONING_SESSION_KEY = "turn_reasoning_session"


def message_reasoning_effort(user_msg: "Message") -> str:
    """Return the per-message reasoning effort stored on ``user_msg``, or ``""``."""

    metadata = user_msg.metadata if isinstance(user_msg.metadata, dict) else {}
    behavior = metadata.get("behavior")
    if not isinstance(behavior, dict):
        return ""
    return str(behavior.get("reasoning_effort") or "").strip().lower()


#: ``AgentDef.metadata`` key recording whether a child inherited its parent's level.
TURN_REASONING_INHERITANCE_KEY = "turn_reasoning_inheritance"

_TURN_REASONING_BY_TURN = "turn_reasoning_by_turn"

#: Parent-turn records kept in memory (oldest dropped first).
TURN_REASONING_CAPACITY = 512


def _turn_model(app: "FastAPI | None", agent_def: "AgentDef") -> tuple[str, str]:
    """The (provider_id, model_id) this turn runs on, resolved like its provenance."""

    active: dict[str, str] = {}
    if app is not None:
        from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

        active = _active_lm_model_ref(app)
    return (
        agent_def.default_provider or active.get("provider_id", ""),
        agent_def.default_model or active.get("model_id", ""),
    )


def _with_level(agent_def: "AgentDef", level: str, **meta: Any) -> "AgentDef":
    parameters = dict(agent_def.parameters or {})
    parameters["thinking_level"] = level
    metadata = {**agent_def.metadata, **meta}
    return agent_def.model_copy(update={"parameters": parameters, "metadata": metadata})


def _registry(app: "FastAPI") -> dict[str, dict[str, str]]:
    registry = getattr(app.state, _TURN_REASONING_BY_TURN, None)
    if not isinstance(registry, dict):
        registry = {}
        setattr(app.state, _TURN_REASONING_BY_TURN, registry)
    return registry


def record_turn_reasoning(
    app: "FastAPI", session_id: str, turn_id: str, runtime: dict[str, Any]
) -> None:
    """Remember the level a turn runs on, for the children it spawns."""

    registry = _registry(app)
    raw_model, raw_reasoning = runtime.get("model"), runtime.get("reasoning")
    model: dict[str, Any] = raw_model if isinstance(raw_model, dict) else {}
    reasoning: dict[str, Any] = raw_reasoning if isinstance(raw_reasoning, dict) else {}
    registry[turn_id] = {
        "session_id": session_id,
        "provider_id": str(model.get("provider_id") or ""),
        "model_id": str(model.get("model_id") or ""),
        "level": str(reasoning.get("requested_level") or ""),
        "source": str(reasoning.get("source") or ""),
    }
    while len(registry) > TURN_REASONING_CAPACITY:
        registry.pop(next(iter(registry)))


def forget_session_reasoning(app: "FastAPI", session_id: str) -> None:
    """Drop the turn records of a deleted session."""

    registry = _registry(app)
    for turn_id in [t for t, row in registry.items() if row.get("session_id") == session_id]:
        registry.pop(turn_id, None)


def _parent_turn_reasoning(app: "FastAPI | None", user_msg: "Message") -> dict[str, str] | None:
    """Read the fixed delegation turn carried by the Core-backed assignment."""
    metadata = user_msg.metadata if isinstance(user_msg.metadata, dict) else {}
    parent_turn_id = str(metadata.get("parent_turn_id") or "")
    if app is None or not parent_turn_id:
        return None
    record = _registry(app).get(parent_turn_id)
    if not isinstance(record, dict) or not record.get("level"):
        return None
    inherited = {"per_message", TURN_REASONING_SOURCE_SESSION, "parent_message"}
    return record if record.get("source") in inherited else None


def _session_level(session: Any) -> tuple[str, dict[str, Any] | None]:
    """``(level, refusal)``: the session's own effort, or why its stored one is not used.

    Session metadata is free-form, so a stored value that is not a level leaves the turn
    on its other levels and is recorded instead of failing the turn.
    """

    from clio_agent.gact.session_defaults import session_effort  # noqa: PLC0415
    from clio_agent.providers.thinking_levels import normalize_level  # noqa: PLC0415

    metadata = getattr(session, "metadata", None)
    stored = session_effort(metadata) if isinstance(metadata, dict) else None
    try:
        return normalize_level(stored) or "", None
    except ValueError:
        return "", {"applied": False, "level": str(stored), "reason": "unknown_level"}


def _preferred_effort(session: Any) -> str:
    """The effort the session's ``model_choice`` took from a ``Prefers``, if any."""

    metadata = getattr(session, "metadata", None)
    choice = metadata.get("model_choice") if isinstance(metadata, dict) else None
    if not isinstance(choice, dict):
        return ""
    return str(choice.get("effort") or "").strip().lower()


def apply_turn_reasoning(
    user_msg: "Message",
    agent_def: "AgentDef",
    *,
    app: "FastAPI | None" = None,
    session: Any = None,
) -> "AgentDef":
    """Overlay this turn's reasoning effort onto a LOCAL copy of ``agent_def``.

    A turn in plan mode runs at the plan-mode level (:mod:`clio_agent.gact.plan_reasoning`),
    which replaces the message's normal level. A turn outside plan mode carries the
    message's plan level for a mid-turn ``plan_enter``. Otherwise the message's own level wins,
    then the session's effort (``metadata.effort``), then the effort a ``Prefers`` chose with the
    child's model (``model_choice.effort``). A spawned child without either inherits its
    parent turn's per-message level when it runs on the same provider+model
    (see the module docstring); otherwise the non-inheritance is recorded.
    Returns ``agent_def`` unchanged when no level applies.
    """

    level, source = message_reasoning_effort(user_msg), "per_message"
    if not level:
        level, refused = _session_level(session)
        source = TURN_REASONING_SOURCE_SESSION
        if refused is not None:
            metadata = {**agent_def.metadata, TURN_REASONING_SESSION_KEY: refused}
            agent_def = agent_def.model_copy(update={"metadata": metadata})
    from clio_agent.gact import plan_reasoning  # noqa: PLC0415

    if plan_reasoning.in_plan_mode(session):
        planned = plan_reasoning.turn_plan_level(app, user_msg, agent_def)
        record = {"applied": bool(planned.level), "replaced_level": level}
        if planned.level:
            return _with_level(
                agent_def,
                planned.level,
                **{
                    TURN_REASONING_SOURCE_KEY: planned.source,
                    plan_reasoning.TURN_REASONING_PLAN_KEY: record,
                },
            )
        record["reason"] = planned.reason
        metadata = {**agent_def.metadata, plan_reasoning.TURN_REASONING_PLAN_KEY: record}
        agent_def = agent_def.model_copy(update={"metadata": metadata})
    elif requested_plan := plan_reasoning.message_plan_effort(user_msg):
        metadata = {**agent_def.metadata, plan_reasoning.TURN_PLAN_EFFORT_KEY: requested_plan}
        agent_def = agent_def.model_copy(update={"metadata": metadata})
    if level:
        return _with_level(agent_def, level, **{TURN_REASONING_SOURCE_KEY: source})
    preferred = _preferred_effort(session)
    if preferred:
        # The effort a Prefers chose with the child's model; a level the model
        # cannot carry shows as "unsupported" in the turn's provenance.
        return _with_level(agent_def, preferred, **{TURN_REASONING_SOURCE_KEY: "prefers"})
    parent = _parent_turn_reasoning(app, user_msg)
    if parent is None:
        return agent_def
    if _turn_model(app, agent_def) == (parent["provider_id"], parent["model_id"]):
        return _with_level(
            agent_def,
            parent["level"],
            **{
                TURN_REASONING_SOURCE_KEY: "parent_message",
                TURN_REASONING_INHERITANCE_KEY: {"inherited": True},
            },
        )
    metadata = {
        **agent_def.metadata,
        TURN_REASONING_INHERITANCE_KEY: {
            "inherited": False,
            "reason": "different_model",
            "parent_level": parent["level"],
        },
    }
    return agent_def.model_copy(update={"metadata": metadata})


def turn_reasoning_provenance(
    app: "FastAPI", agent_def: "AgentDef", provider_id: str, model_id: str = ""
) -> dict[str, Any]:
    """Describe the thinking level this turn's LM runs with (non-secret).

    Mirrors how :func:`~clio_agent.providers.lm_spec.build_spec` resolves the
    level (the agent's ``parameters`` over the active default profile) and
    asks the SAME :func:`~clio_agent.lm.dialect_wire.thinking_wire` the
    request builder uses what the provider actually receives for it -- a
    display derivation off the real effective capabilities
    (model-capabilities brief 5.5), never a second thinking-mapping engine.
    """

    from clio_agent.gact.providers.config import (  # noqa: PLC0415
        _effective_lm_config,
        _provider_runtime_kind,
    )
    from clio_agent.lm import dialect_wire  # noqa: PLC0415
    from clio_agent.lm.request_builder import local_first_effective  # noqa: PLC0415
    from clio_agent.providers.capabilities import endpoint as capability_endpoint  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415
    from clio_agent.providers.thinking_levels import normalize_level  # noqa: PLC0415

    active = _effective_lm_config(app)
    parameters = agent_def.parameters or {}
    requested = str(parameters.get("thinking_level") or "").strip().lower()
    source = str(agent_def.metadata.get(TURN_REASONING_SOURCE_KEY) or "")
    if requested and not source:
        source = "agent_default"
    if not requested:
        requested = str(active.get("thinking_level") or "").strip().lower()
        source = "global" if requested else "provider_default"
    budget = int(parameters.get("thinking_budget") or active.get("thinking_budget") or 0)
    provider_kind = _provider_runtime_kind(provider_id) or str(active.get("provider") or "")
    try:
        level = normalize_level(requested or None)
    except ValueError as exc:
        return {
            "requested_level": requested,
            "source": source,
            "provider": provider_kind,
            "effective_level": "invalid",
            "reason": str(exc),
        }

    preset = get_provider(provider_id)
    litellm_prefix = preset.litellm_prefix if preset is not None else provider_kind
    dialect = capability_endpoint.dialect_for_provider(provider_kind, litellm_prefix, provider_id)
    api_base = str(active.get("api_base") or "")
    effective = local_first_effective(
        provider_id,
        api_base,
        model_id or str(active.get("model") or ""),
        dialect=dialect,
        litellm_prefix=litellm_prefix,
    )
    kwargs = dialect_wire.thinking_wire(
        dialect, effective.thinking, level=level, budget_tokens=budget
    )

    # Unknown is not unsupported: only a KNOWN spec that cannot carry the level
    # is "unsupported". An unknown spec passes the level through (typed reason).
    levels_unknown = not effective.thinking.known and level not in (None, "off")
    effective_level: str
    if level in (None, "off"):
        effective_level = "default" if level is None else "off"
    elif kwargs:
        effective_level = str(level)
    else:
        effective_level = "unknown" if levels_unknown else "unsupported"
    record: dict[str, Any] = {
        "requested_level": requested,
        "source": source,
        "provider": provider_kind,
        "effective_level": effective_level,
        "lm_kwargs": kwargs,
    }
    if levels_unknown:
        record["reason"] = dialect_wire.REASONING_LEVELS_UNKNOWN
    elif effective_level == "unsupported":
        record["reason"] = effective.thinking.reason or "not controllable here"
    inheritance = agent_def.metadata.get(TURN_REASONING_INHERITANCE_KEY)
    if isinstance(inheritance, dict):
        record.update(inheritance)
    session_record = agent_def.metadata.get(TURN_REASONING_SESSION_KEY)
    if isinstance(session_record, dict):
        record["session_effort"] = dict(session_record)
    from clio_agent.gact.plan_reasoning import TURN_REASONING_PLAN_KEY  # noqa: PLC0415

    plan = agent_def.metadata.get(TURN_REASONING_PLAN_KEY)
    if isinstance(plan, dict):
        record["plan_mode"] = dict(plan)
    return record


__all__ = [
    "TURN_REASONING_INHERITANCE_KEY",
    "TURN_REASONING_SESSION_KEY",
    "TURN_REASONING_SOURCE_KEY",
    "TURN_REASONING_SOURCE_SESSION",
    "apply_turn_reasoning",
    "forget_session_reasoning",
    "record_turn_reasoning",
    "message_reasoning_effort",
    "turn_reasoning_provenance",
]
