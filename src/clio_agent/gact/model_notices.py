"""A visible service notice in the live assistant message, from the model-call path.

Model retries and calls ended by a stall are shown to the person as they happen. A
silence the call keeps waiting through is not a problem and posts no notice
(:func:`clio_agent.providers.stream_stall.stall_waiting`). A notice is never sent to the
model. A notice that repeats as its call is retried (:func:`post_repeated_model_notice`)
stays one row that counts the tries, and says it in the past tense once the episode is
over (:func:`settle_model_notices`, or the turn's end).
"""

from __future__ import annotations

import functools
import threading
import uuid
from collections.abc import Callable
from typing import Any


def post_model_notice(source: str, text: str, **metadata: Any) -> bool:
    """Append a ``notice`` part to the active turn's live assistant message.

    Returns whether a turn was active to show it (off-turn callers have none).
    """
    return post_repeated_model_notice(source, "", lambda _tries: text, **metadata)


def post_repeated_model_notice(
    source: str,
    key: str,
    text: Callable[[int], str],
    *,
    settled_text: Callable[[int, str], str | None] | None = None,
    **metadata: Any,
) -> bool:
    """Show a notice that repeats under ``key`` as one row that counts the tries.

    ``text(n)`` is the row for the ``n``-th try; the row's metadata carries ``tries``.
    An empty ``key`` appends a row every time. Without ``settled_text`` the row counts
    only while nothing else follows it. With ``settled_text`` it counts until the
    episode is over, so a try that streamed thinking before failing the same way stays
    on the row: it is rewritten once a try answers (:func:`settle_model_notices`) or the
    turn ends, and ``settled_text(n, outcome)`` is its past-tense text (``None``: the row
    is already final, and the next failure starts a new row). Its metadata then carries
    ``settled`` (``"answered"`` adds ``answered_try``). Returns whether a turn was
    active to show it.
    """
    from clio_agent.gact import context as ctx  # noqa: PLC0415
    from clio_agent.gact.parts import Part  # noqa: PLC0415
    from clio_agent.gact.tool_observer import (  # noqa: PLC0415
        _append_live_assistant_part,
        _repeat_live_assistant_part,
    )
    from clio_agent.runtime.lm_activity import after_live_chunks  # noqa: PLC0415

    app, sid = ctx.active_app(), ctx.active_session_id()
    if app is None or not sid:
        return False
    # Read the caller's context here: the part is built on the live-chunk loop.
    agent_id = ctx.active_react_scope() or ""
    stamped = ctx.stamp_active_try({"actor": "algorithm", **metadata})
    repeat_key = f"model_notice:{source}:{agent_id}:{key}" if key else ""

    def build(tries: int, past: str | None = None, **extra: Any) -> Part:
        return Part(
            id=f"notice_{uuid.uuid4().hex[:12]}",
            type="notice",
            source=source,
            agent_id=agent_id,
            text=past if past is not None else text(tries),
            metadata={**stamped, "tries": tries, **extra} if repeat_key else dict(stamped),
        )

    def settle(tries: int, outcome: str) -> Part | None:
        past = settled_text(tries, outcome) if settled_text is not None else None
        if past is None:
            return None
        extra: dict[str, Any] = {"settled": outcome}
        if outcome == "answered":
            extra["answered_try"] = tries + 1
        return build(tries, past, **extra)

    # Emissions were scheduled cross-thread. Append after those callbacks, so an
    # earlier streamed passage cannot land after the notice.
    if repeat_key:
        if settled_text is not None:
            with _OPEN_LOCK:
                _OPEN.setdefault((sid, agent_id, source), set()).add(key)
        after_live_chunks(
            lambda: _repeat_live_assistant_part(
                app, sid, repeat_key, build, settle if settled_text else None
            )
        )
    else:
        part = build(1)
        after_live_chunks(lambda: _append_live_assistant_part(app, sid, part))
    return True


#: Repeated notices that can still be settled, by (session, agent scope, source).
_OPEN: dict[tuple[str, str, str], set[str]] = {}
_OPEN_LOCK = threading.Lock()


def settle_model_notices(
    source: str, match: Callable[[str], bool], outcome: str = "answered"
) -> int:
    """Settle this scope's open repeated notices whose ``key`` ``match``es, in place.

    For a call that succeeded after notices about its earlier tries. Cheap when no such
    notice was posted, so a provider calls it after every successful call. Returns how
    many rows were scheduled to settle.
    """
    from clio_agent.gact import context as ctx  # noqa: PLC0415

    sid = ctx.active_session_id()
    if not sid:
        return 0
    agent_id = ctx.active_react_scope() or ""
    with _OPEN_LOCK:
        keys = _OPEN.get((sid, agent_id, source))
        if not keys:
            return 0
        matched = {key for key in keys if match(key)}
        keys -= matched
        if not keys:
            _OPEN.pop((sid, agent_id, source), None)
    app = ctx.active_app()
    if app is None or not matched:
        return 0
    from clio_agent.gact.tool_observer import _settle_live_assistant_repeat  # noqa: PLC0415
    from clio_agent.runtime.lm_activity import after_live_chunks  # noqa: PLC0415

    for key in matched:
        full_key = f"model_notice:{source}:{agent_id}:{key}"
        after_live_chunks(
            functools.partial(_settle_live_assistant_repeat, app, sid, full_key, outcome)
        )
    return len(matched)


__all__ = ["post_model_notice", "post_repeated_model_notice", "settle_model_notices"]
