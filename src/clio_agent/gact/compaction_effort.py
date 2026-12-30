"""The reasoning effort a compaction summary runs at: its own, not the loop's.

A summary inherited the loop's model at the loop's effort. In plan mode that is the
model's highest (``plan_highest``), and on ``sess_0c5abb1fa9c2`` (GitHub Copilot,
gpt-6.2-sol at ``max``) one 30k-token part of a staged fold sent nothing for 178 s and
took 344 s; the 160k-token part before it took 365 s, and a whole compaction blocked
the turn for 7.5 min. The same part at ``low`` streamed its first text at 2.4 s and
finished in 118 s. Writing a checkpoint is reading and condensing, not search, so it
runs at ``compaction.summary_thinking_level`` (default :data:`DEFAULT_LEVEL`).

:func:`summary_model` leases the loop's model at that level through the session's
model-client owner (:func:`clio_agent.lm.session_clients.session_model`, its own
``compaction_summary`` scope, so the loop's client is untouched). It only ever lowers
the effort, never raises it, and leaves the model as it is, with a typed reason, when
the setting is ``inherit``, the model is not a CLIO-configured one, or the model does
not offer the level. Every decision is recorded (``compaction.summary_effort``).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

__all__ = [
    "DEFAULT_LEVEL",
    "INHERIT",
    "SUMMARY_EFFORT",
    "SUMMARY_SCOPE",
    "kept_effort",
    "summary_level",
    "summary_model",
]

#: The effort a summary runs at unless configured otherwise.
DEFAULT_LEVEL = "low"
#: The setting's value that keeps the loop's own effort.
INHERIT = "inherit"
#: Traced for every summary: the level it runs at, and why.
SUMMARY_EFFORT = "compaction.summary_effort"
#: The session model-client scope the summary's lease lives in.
SUMMARY_SCOPE = "compaction_summary"


def summary_level() -> str:
    """``compaction.summary_thinking_level`` / ``CLIO_COMPACTION_SUMMARY_THINKING_LEVEL``."""
    from clio_agent import conf  # noqa: PLC0415

    value = conf.resolve(
        "compaction.summary_thinking_level",
        env="CLIO_COMPACTION_SUMMARY_THINKING_LEVEL",
        default=DEFAULT_LEVEL,
        cast=conf.as_str,
    )
    return str(value or "").strip().lower() or INHERIT


def _record(lm: Any, *, applied: bool, level: str, replaced: str, reason: str = "") -> None:
    model = str(getattr(lm, "model", "") or "")
    fields = {"applied": applied, "level": level, "replaced_level": replaced, "model": model}
    if reason:
        fields["reason"] = reason
    from clio_agent.gact.compaction_progress import progress  # noqa: PLC0415

    trace.event("COMPACT", "%s %s", SUMMARY_EFFORT, " ".join(f"{k}={v}" for k, v in fields.items()))
    stream_audit(SUMMARY_EFFORT, **fields)
    progress(SUMMARY_EFFORT, **fields)


def kept_effort(config: Any, wanted: str) -> str:
    """Why a request of its own keeps the effort of ``config``, or ``""`` to run at the lower
    ``wanted``."""
    from clio_agent.gact.plan_reasoning import offered_levels  # noqa: PLC0415
    from clio_agent.providers.thinking_levels import LEVEL_ORDER  # noqa: PLC0415

    if wanted not in LEVEL_ORDER:
        return "setting_not_a_level"
    current = str(getattr(config, "thinking_level", "") or "")
    if current == wanted:
        return "already_at_summary_level"
    if current in LEVEL_ORDER and LEVEL_ORDER.index(current) < LEVEL_ORDER.index(wanted):
        return "loop_effort_lower"
    levels, reason = offered_levels(
        str(config.provider_id or config.provider),
        str(config.provider),
        str(config.api_base or ""),
        str(config.model),
    )
    if wanted not in levels:
        return f"level_not_offered:{reason}" if reason else "level_not_offered"
    return ""


@contextmanager
def summary_model(lm: Any, sid: str = "") -> Iterator[tuple[Any, bool]]:
    """``(model, switched)``: ``lm`` at the summary level, or ``lm`` itself.

    The lease belongs to session ``sid`` (default the active one).
    ``switched`` is True when the yielded model is a separate lease; the caller then
    sends outside the loop's provider conversation (its effort differs).
    """
    from clio_agent.config import LMProviderConfig  # noqa: PLC0415

    wanted = summary_level()
    config = getattr(lm, "_clio_provider_config", None)
    current = str(getattr(config, "thinking_level", "") or "")
    if wanted == INHERIT:
        reason = "setting_inherit"
    elif not isinstance(config, LMProviderConfig):
        reason = "model_not_clio_configured"
    else:
        reason = kept_effort(config, wanted)
    if reason or not isinstance(config, LMProviderConfig):
        _record(lm, applied=False, level=current or "default", replaced=current, reason=reason)
        yield lm, False
        return
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.lm.session_clients import session_model  # noqa: PLC0415

    replaced = dataclasses.replace(config, thinking_level=wanted)
    owner = sid or context.active_session_id() or ""
    with session_model(replaced, SUMMARY_SCOPE, owner) as switched:
        _record(lm, applied=True, level=wanted, replaced=current or "default")
        yield switched, True
