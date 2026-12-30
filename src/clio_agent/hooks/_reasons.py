"""Why a hook, or something about one, went another way than asked: a typed reason each.

A failure of a run is in the run's :class:`~clio_agent.hooks._outcome.HookRecord`; it is
listed here too, with what has no run of its own: an entry that was refused when its file was
read, a program that runs without a sandbox, a bound that was reached. The last ones are kept
in memory (:func:`hook_reasons`) and every one goes to the stream audit.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any

from clio_agent.hooks._outcome import HookFailure

logger = logging.getLogger(__name__)

#: Reasons that are not the failure of a run: what each means.
DETAILS: dict[str, str] = {
    "hook_entry_refused": (
        "an entry of a hooks file cannot be used and was left out; the rest of the file loaded"
    ),
    "hook_untrusted_content_changed": (
        "an entry's content changed since it was last trusted, for example by a git pull; it "
        "does not run until it is approved again"
    ),
    "hook_unfenced": (
        "this server has no working sandbox, or it is turned off (sandbox_reason), so the "
        "hook's command runs with the server's own access to files"
    ),
    "hook_own_refusal_skipped": (
        "a SemanticEvent hook was not started for a network refusal while its own command was "
        "running: the refusal may be that command's, and starting it again would loop"
    ),
    "hook_events_dropped": (
        "SemanticEvent hooks were slower than the events came, or the server stopped: runs that "
        "waited were left out"
    ),
    "hook_unparseable_stdout": (
        "the hook exited 0 and printed something that is not its answer in JSON; it counts as "
        "letting it go on"
    ),
    "hook_multiple_stdout_objects": (
        "the hook printed more than one answer; the strictest one counts"
    ),
    "claude_code_continue_unsupported": (
        "a Claude Code hook asked to end the whole run, which a hook of CLIO cannot"
    ),
    "hook_defer_no_session": (
        "a call was held for approval and there is no conversation to ask in; it was refused"
    ),
    "hook_defer_timeout": "nobody answered for a held call within the time limit; it was refused",
    "hook_defer_cancelled": "the turn was stopped while a call was held for approval",
    "hook_defer_denied": "the person refused a call that a hook held for approval",
    "hook_model_denied": "a hook refused a request to a model; it was not sent",
    "hook_patch_params_unmapped": (
        "a hook set parameters that a request to this model does not have; they were left out"
    ),
    "stop_redrive_skipped_turn_failed": (
        "a hook on Stop asked for one more turn, but the turn it judged ended in an error (the "
        "provider refused, a usage limit); no further turn was started"
    ),
    "hook_follow_up_refused": (
        "a plugin asked for one more turn after it had started as many in a row as it may, and "
        "the person did not agree"
    ),
    "subagent_sent_back_cap": (
        "hooks sent a subagent back to work as often as they may; its answer was delivered"
    ),
    "stop_loop_cap": (
        "hooks on Stop sent the turn back as often as they may; it ended without another turn"
    ),
}

_KEPT = 256
_REASONS: deque[dict[str, Any]] = deque(maxlen=_KEPT)
_LOCK = threading.Lock()


def hook_reasons() -> list[dict[str, Any]]:
    """The last reasons recorded, the oldest first."""

    with _LOCK:
        return list(_REASONS)


def record_hook_reason(reason: str, **fields: Any) -> None:
    """Record ``reason`` with what it is about.

    Raises:
        ValueError: It is neither a :class:`HookFailure` nor listed in :data:`DETAILS`.
    """

    detail = DETAILS.get(reason)
    if detail is None and reason not in frozenset(HookFailure):
        raise ValueError(f"unknown reason of a hook: {reason}")
    row = {"reason": str(reason), **({"detail": detail} if detail else {}), **fields}
    with _LOCK:
        _REASONS.append(row)
    logger.warning(
        "[clio-hooks] %s hook_id=%s event=%s", reason, fields.get("hook_id"), fields.get("event")
    )
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415 - app layer

    try:
        stream_audit("hook.fallback", **row)
    except Exception as exc:  # noqa: BLE001 - the list above has it; an audit never stops a turn
        logger.debug("stream audit of %s failed: %r", reason, exc)


__all__ = ["DETAILS", "hook_reasons", "record_hook_reason"]
