"""Rewrites some messages, and answers others without a model.

A port of pi's ``input-transform``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/input-transform.ts
"""

from datetime import datetime

from clio import On, Plugin, Power, hook
from clio.hooks import PromptSource


@hook(On.prompt_submit, title="Shortcuts in a message", may=[Power.change, Power.answer])
def shortcuts(ev):
    """Turns ?quick into a wish for a brief answer, and answers ping and time by itself."""
    if ev.source is PromptSource.plugin:
        return None
    if ev.text.startswith("?quick"):
        question = ev.text.removeprefix("?quick").strip()
        if not question:
            return hook.answer("Write a question after it: ?quick What is TypeScript?")
        return hook.change(text=f"Respond briefly in 1-2 sentences: {question}")
    if ev.text.lower() == "ping":
        return hook.answer("pong")
    if ev.text.lower() == "time":
        return hook.answer(datetime.now().astimezone().strftime("%c"))
    return None


class InputTransform(Plugin):
    """Adds ?quick for a brief answer, and answers ping and time without a model."""

    hooks = [shortcuts]
