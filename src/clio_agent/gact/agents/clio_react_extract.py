"""DSPy's extract for :class:`~clio_agent.gact.agents.clio_react.ClioReAct`, config-driven.

After a loop longer than ``agents.react_extract.after_steps`` model steps (default 3),
the signature outputs the loop did not produce are filled, from the agent's clio-core
context, by literally DSPy's ``ReAct`` extract: ``ChainOfThought`` over the task
inputs, those outputs and the trajectory. A workflow step, or an agent whose
signature declares ``workflow_state`` (a flow child), fills a missing
``workflow_state`` before that floor; other outputs still wait. Two endings
qualify: ``max_iters`` (no answer at all) and a direct answer
on a signature with further outputs (``question -> answer, summary``). The answer the
model already wrote -- and the user already saw -- is never replaced; ``submit`` (the
model's own typed outputs), a yield and a context overflow never extract. Amendment
to ``docs/design/react-loop-completion-2026-09.md``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

import dspy
from dspy.lm15 import Message, TextPart, ThinkingPart, ToolCallPart, ToolResultPart
from dspy.utils.exceptions import AdapterParseError

from clio.hooks.words import Purpose
from clio_agent import conf
from clio_agent.gact.agents.typed_output import requested_by
from clio_agent.lm.model_points import with_points
from clio_agent.providers.stateful_common import outside_stateful_scope

_log = logging.getLogger(__name__)

EXTRACT_REASONS = frozenset({"direct_response", "max_iters"})


def extract_enabled() -> bool:
    """``agents.react_extract.enabled`` / ``CLIO_REACT_EXTRACT_ENABLED`` (default on)."""
    return conf.resolve(
        "agents.react_extract.enabled",
        env="CLIO_REACT_EXTRACT_ENABLED",
        default=True,
        cast=conf.as_bool,
    )


def extract_after_steps() -> int:
    """``agents.react_extract.after_steps`` / ``CLIO_REACT_EXTRACT_AFTER_STEPS`` (default 3)."""
    return conf.resolve(
        "agents.react_extract.after_steps",
        env="CLIO_REACT_EXTRACT_AFTER_STEPS",
        default=3,
        cast=conf.as_int,
    )


def missing_outputs(
    signature: Any,
    outputs: dict[str, Any],
    reason: str,
    steps: int,
    *,
    workflow_step: bool = False,
) -> list[str]:
    """The output fields the extract should fill, empty when it should not run.

    A short turn skips the extract. ``workflow_state`` is the exception: the
    workflow fold or the flow that called the agent reads that field, and a direct
    (or empty) answer does not carry it. It is filled on a short turn for a
    workflow step, and on a direct (or empty) answer from any agent whose signature
    declares it (a flow child with ``structured_outputs={"workflow_state": True}``,
    such as the deep-research critic). Other outputs still wait for the normal
    step floor.
    """

    if reason not in EXTRACT_REASONS or not extract_enabled():
        return []
    missing = [
        name
        for name, field in signature.output_fields.items()
        # A requested output is the agent's own to submit, never another call's to write.
        if outputs.get(name) in (None, "") and requested_by(field.annotation) is None
    ]
    if steps <= extract_after_steps():
        # A flow child that answered directly (or emptily) without its structured fields;
        # running out of steps keeps the step floor (the submit audit already recorded it).
        if reason == "direct_response":
            required = [
                name
                for name in ("workflow_state", "outcome")
                if name in signature.output_fields and name in missing
            ]
            if required:
                return required
        if workflow_step and "workflow_state" in missing:
            return ["workflow_state"]
        return []
    return missing


def extract(
    signature: Any,
    inputs: dict[str, Any],
    steps: Sequence[Message],
    missing: list[str],
    lm: Any,
) -> dict[str, Any]:
    """Run DSPy's extract over the trajectory; return the ``missing`` outputs it produced.

    The extract is not a step of the agent's conversation: it runs outside the forward's
    stateful scope, so it never continues or replaces the agent's kept provider
    conversation (whose next step stays a delta).
    """
    fields = {
        **{name: signature.input_fields[name] for name in inputs},
        **{name: signature.output_fields[name] for name in missing},
    }
    fallback = dspy.Signature(fields, signature.instructions).append(
        "trajectory", dspy.InputField(), type_=str
    )
    trajectory = trajectory_text(steps)
    with outside_stateful_scope(), dspy.context(lm=with_points(lm, Purpose.answer)):
        try:
            pred = dspy.ChainOfThought(fallback)(**inputs, trajectory=trajectory)
        except AdapterParseError as error:
            # One format correction, told what could not be read: a reply under its own
            # Markdown headings (live: "## Reasoning / ## Answer") lost a researcher's
            # whole turn. Nothing is inferred from the unreadable reply itself.
            expected = ["reasoning", *missing]
            _log.warning(
                "React extract reply unreadable reason=react_extract_format_retry fields=%s",
                ",".join(expected),
            )
            corrected = fallback.append(
                "format_problem",
                dspy.InputField(desc="Why your previous reply could not be read"),
                type_=str,
            )
            problem = (
                f"Your previous reply could not be read ({_first_line(error)}). Write every "
                "output field, each under its own [[ ## field ## ]] header and in that "
                "order: " + ", ".join(expected) + ". Do not use Markdown headings for them."
            )
            pred = dspy.ChainOfThought(corrected)(
                **inputs, trajectory=trajectory, format_problem=problem
            )
    return {name: getattr(pred, name) for name in missing}


def _first_line(error: Exception) -> str:
    """The parse error's first line (its message, never the unreadable reply)."""
    text = getattr(error, "message", "") or str(error)
    return text.strip().splitlines()[0][:200] if text.strip() else type(error).__name__


def trajectory_text(steps: Sequence[Message]) -> str:
    """The agent's context -- read from clio-core, exactly what the agent saw, the
    harness's additions included -- as the plain-text trajectory the extract reads."""
    lines: list[str] = []
    step = 0
    for message in steps:
        for part in message.parts:
            if isinstance(part, ThinkingPart):
                continue
            if isinstance(part, TextPart) and part.text:
                label = "thought" if message.role == "assistant" else message.role
                lines.append(f"[{label}_{step}] {part.text}")
            elif isinstance(part, ToolCallPart):
                lines.append(f"[tool_call_{step}] {part.name}({_json(part.input)})")
            elif isinstance(part, ToolResultPart):
                lines.append(f"[observation_{step}] {_result_text(part)}")
        if message.role == "tool":
            step += 1
    return "\n".join(lines)


def _result_text(part: ToolResultPart) -> str:
    return "\n".join(
        c.text if isinstance(c, TextPart) else f"<{type(c).__name__}>" for c in part.content
    )


def _json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)
