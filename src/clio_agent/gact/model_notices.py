"""A visible service notice in the live assistant message, from the model-call path.

Model retries and calls ended by a stall are shown to the person as they happen. A
silence the call keeps waiting through is not a problem and posts no notice
(:func:`clio_agent.providers.stream_stall.stall_waiting`). A notice is never sent to the
model. A notice that repeats as its call is retried (:func:`post_repeated_model_notice`)
stays one row that counts the tries.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any


def post_model_notice(source: str, text: str, **metadata: Any) -> bool:
    """Append a ``notice`` part to the active turn's live assistant message.

    Returns whether a turn was active to show it (off-turn callers have none).
    """
    return post_repeated_model_notice(source, "", lambda _tries: text, **metadata)


def post_repeated_model_notice(
    source: str, key: str, text: Callable[[int], str], **metadata: Any
) -> bool:
    """Show a notice that repeats under ``key`` as one row while nothing else follows it.

    ``text(n)`` is the row for the ``n``-th try in a row; the row's metadata carries
    ``tries``. An empty ``key`` appends a row every time. Returns whether a turn was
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

    def build(tries: int) -> Part:
        return Part(
            id=f"notice_{uuid.uuid4().hex[:12]}",
            type="notice",
            source=source,
            agent_id=agent_id,
            text=text(tries),
            metadata={**stamped, "tries": tries} if repeat_key else dict(stamped),
        )

    # Emissions were scheduled cross-thread. Append after those callbacks, so an
    # earlier streamed passage cannot land after the notice.
    if repeat_key:
        after_live_chunks(lambda: _repeat_live_assistant_part(app, sid, repeat_key, build))
    else:
        part = build(1)
        after_live_chunks(lambda: _append_live_assistant_part(app, sid, part))
    return True


__all__ = ["post_model_notice", "post_repeated_model_notice"]
