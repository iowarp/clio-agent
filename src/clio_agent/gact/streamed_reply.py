"""One request to a model, its reply handed over as it arrives.

The turn's own requests stream through the agent loop. This is for the others: a compaction's
summary (:mod:`clio_agent.gact.compaction_progress`) and a plugin's review
(:mod:`clio_agent.gact.plugin_review`).
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # the model stack loads with a turn, not with the app (lazy imports)
    from dspy.lm15 import Request, Response

    from clio_agent.gact.reasoning_extract import Piece


async def stream_reply(
    lm: Any, request: Request, heard: Callable[[list[Piece]], Awaitable[None]]
) -> Response:
    """Send ``request`` on the LM loop and give ``heard`` each piece of the reply.

    Args:
        lm: The model.
        request: What it is sent.
        heard: Called for every chunk with the thinking and answer it brought, which may be
            none, and once more at the end when some was held back.

    Returns:
        The whole reply.

    Raises:
        Exception: The request's own error, unchanged.
    """

    import anyio  # noqa: PLC0415
    import dspy  # noqa: PLC0415

    from clio_agent.gact.reasoning_extract import StreamRouter  # noqa: PLC0415

    send, receive = anyio.create_memory_object_stream[Any](math.inf)
    router = StreamRouter()
    response: Response | None = None
    failure: Exception | None = None

    async def consume() -> None:
        async with receive:
            async for chunk in receive:
                await heard(router.feed(chunk))
        if held := router.finish():
            await heard(held)

    async with anyio.create_task_group() as group:
        group.start_soon(consume)
        try:
            with dspy.context(send_stream=send):
                response = await lm.acall(request)
        except Exception as exc:  # noqa: BLE001 - forwards: re-raised below, after the consumer
            failure = exc
        finally:
            await send.aclose()
    if failure is not None:
        raise failure
    assert response is not None
    return response


__all__ = ["stream_reply"]
