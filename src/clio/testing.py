"""Trying a plugin's code with no server: ``run_hook`` and ``FakeHost``."""

from __future__ import annotations

from typing import Any

from clio.hooks import HookEvent, HookSpec
from clio.hooks.actions import Action
from clio.host import PluginHost

_WAITS = "clio.testing is not built yet"


async def run_hook(
    hook: HookSpec, event: HookEvent, *, host: PluginHost | None = None
) -> tuple[HookEvent, tuple[Action, ...]]:
    """Run ``hook`` on ``event`` with the server's own rules: the event after it, its actions."""

    raise NotImplementedError(_WAITS)


class FakeHost:
    """A ``PluginHost`` in memory that behaves as the real one does."""

    def __init__(self, *, plugin: str = "test", **given: Any) -> None:
        """Start with ``given`` as what the conversation holds, by capability."""

        raise NotImplementedError(_WAITS)


__all__ = ["FakeHost", "run_hook"]
