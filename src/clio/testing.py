"""Trying a plugin's code with no server: ``run_hook`` and ``FakeHost``."""

from __future__ import annotations

from typing import Any

from clio.hooks import HookEvent, HookSpec
from clio.hooks.actions import Action
from clio.host import PluginHost

_WAITS = "clio.testing is not built yet"


class HookDidNotCount(Exception):
    """:func:`run_hook`: CLIO would not have taken what the hook did, and says why.

    ``reason`` is what the hook's record would have (``hook_power_not_declared``, ...). On the
    server a hook that does not fail closed is then left out, and the work goes on.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason


async def run_hook(
    hook: HookSpec, event: HookEvent, *, host: PluginHost | None = None
) -> tuple[HookEvent, tuple[Action, ...]]:
    """Run ``hook`` on ``event`` with the server's own rules: the event after it, its actions.

    ::

        after, actions = await run_hook(hide_ids, PromptSubmitEvent(prompt="Ask about P123456"))
        assert after.text == "Ask about [id]"

    The actions are those that count. A change is in the event already, and is among them too.
    A hook that does not run for the event (its ``tools`` or ``purposes`` leave it out) gives the
    event back and no actions. The function runs on the event loop of the test.

    Args:
        hook: What ``@hook`` made of the function.
        event: An event of its point, such as ``ToolCallEvent(tool_name=..., tool_input=...)``.
        host: What a parameter annotated ``PluginHost`` gets.

    Raises:
        HookDidNotCount: It failed, or returned something CLIO would not take, and it does not
            fail closed. One that does gives the refusal CLIO makes of it.
        ValueError: The event is not one of the hook's point.
    """

    import asyncio  # noqa: PLC0415 - loaded with the first test
    import inspect  # noqa: PLC0415

    from clio_agent.hooks import HookFailure  # noqa: PLC0415
    from clio_agent.hooks._actions import read_returned  # noqa: PLC0415
    from clio_agent.hooks._call import with_host  # noqa: PLC0415
    from clio_agent.hooks._chain import HookFailed, run_chain  # noqa: PLC0415
    from clio_agent.hooks._hook import Hook  # noqa: PLC0415

    made = Hook.of(hook)
    if not made.runs_on(event.event):
        raise ValueError(f"{hook.id!r} is a {hook.event} hook, and this is a {event.event} event")
    if not made.runs_for(event):
        return event, ()
    loop = asyncio.get_running_loop()
    returned: list[Any] = []

    async def call(given: HookEvent) -> Any:
        value = with_host(hook.function, host)(given)
        return await value if inspect.isawaitable(value) else value

    def run(_hook: Hook, given: HookEvent, _cancel: Any) -> Any:
        running = asyncio.run_coroutine_threadsafe(call(given), loop)
        try:
            value = running.result(hook.timeout)
        except TimeoutError:
            if running.done():  # its own
                raise
            running.cancel()
            message = f"it took longer than its {hook.timeout:g} seconds"
            raise HookFailed(HookFailure.hook_timed_out, message) from None
        returned.append(read_returned(given, value))
        return value

    outcome = await asyncio.to_thread(run_chain, [made], event, run)
    (record,) = outcome.records
    if record.failure is not None and not made.fail_closed:
        raise HookDidNotCount(record.failure, record.message)
    if record.failure is None and returned:
        return outcome.event, returned[0]
    return outcome.event, (outcome.ended.action,) if outcome.ended is not None else ()


class FakeHost:
    """A ``PluginHost`` in memory that behaves as the real one does."""

    def __init__(self, *, plugin: str = "test", **given: Any) -> None:
        """Start with ``given`` as what the conversation holds, by capability."""

        raise NotImplementedError(_WAITS)


__all__ = ["FakeHost", "HookDidNotCount", "run_hook"]
