"""Settle fx's options for a session: the launching client owns the account, model and mode."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from acp.interfaces import Agent

from clio_coder.types import CoderError


def _values(option: Any) -> list[str]:
    """What a select offers, grouped or not."""
    return [
        choice.value
        for row in getattr(option, "options", None) or ()
        for choice in getattr(row, "options", None) or [row]
    ]


def _change(options: Sequence[Any], name: str, want: str) -> tuple[str, str] | None:
    """The option and value to set so that ``name`` is ``want``; ``None`` when it is.

    Options are found by ID: fx's provider and speed options also have category model.
    """
    option = next((row for row in options if row.id == name), None)
    if option is None:
        raise CoderError(f"Engine did not advertise {name} controls", reason=f"{name}_unmapped")
    values = _values(option)
    if name == "model" and want not in values and f"clio_direct/{want}" in values:
        want = f"clio_direct/{want}"
    if option.current_value == want:
        return None
    if want not in values:
        raise CoderError(f"Engine does not offer {name} {want!r}", reason=f"{name}_unmapped")
    return option.id, want


def _provider_chosen(options: Sequence[Any]) -> bool:
    return any(row.id == "provider" and row.current_value == "clio_direct" for row in options)


async def settle(
    engine: Agent, session: str, options: Sequence[Any] | None, model: str
) -> list[Any]:
    """Have the engine ask before it acts, on the launcher's model and nobody else's account.

    Returns:
        The engine's options as they are afterwards.
    """
    current = list(options or ())
    applied: set[str] = set()
    while True:
        if not _provider_chosen(current):
            raise CoderError("Engine did not select clio_direct", reason="provider_unconfirmed")
        change = None
        for name, want in (("mode", "ask"), ("model", model)):
            if want and (change := _change(current, name, want)):
                break
        if change is None:
            return current
        name, value = change
        if name in applied:
            raise CoderError(f"Engine reset the required {name}", reason="setting_unconfirmed")
        applied.add(name)
        reply = await engine.set_config_option(config_id=name, session_id=session, value=value)
        current = list(reply.config_options if reply else ())
        if not any(row.id == name and row.current_value == value for row in current):
            raise CoderError(
                "Engine did not confirm the required setting", reason="setting_unconfirmed"
            )
