"""Commands that do something: ``/read-log`` runs a function of the plugin.

::

    @command("read-log", title="Show which files were read")
    async def read_log(args: str, host: PluginHost):
        "Lists the files the agent read."
        return command.note(await recent_reads(host))

The function gets what was typed after the name, and a ``PluginHost`` when it asks for one. It
returns a note to show in the conversation, a draft for the message box, a prompt that starts
a turn, or ``None`` for nothing. It runs where the plugin's hooks run. A command that only has
a text for the agent is still a Markdown file.

(The module is ``clio.commands``: ``clio.command`` is the decorator.)
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


@dataclass(frozen=True)
class CommandSpec:
    """A command declared with :func:`command`."""

    #: What is typed after the slash.
    name: str
    function: Callable[..., Any]
    #: What it does, in the list of commands.
    title: str = ""
    #: What may follow the name, as a hint, such as ``[folder]``.
    arguments: str = ""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.function(*args, **kwargs)

    @property
    def description(self) -> str:
        """The first paragraph of the function's docstring."""

        return " ".join((self.function.__doc__ or "").strip().split("\n\n")[0].split())


@dataclass(frozen=True)
class CommandNote:
    """Text shown in the conversation. The agent does not read it."""

    text: str


@dataclass(frozen=True)
class CommandDraft:
    """Text put in the message box. Only the person sends it."""

    text: str


@dataclass(frozen=True)
class CommandPrompt:
    """Text that starts a turn, as if the command were a text for the agent."""

    text: str


type CommandAnswer = CommandNote | CommandDraft | CommandPrompt | None


class _CommandDecorator:
    """``command``: the decorator, and what a command may return."""

    def __call__(
        self, name: str, *, title: str = "", arguments: str = ""
    ) -> Callable[[Callable[..., Any]], CommandSpec]:
        """Declare ``/name``. ``arguments`` hints at what may follow it, such as ``[folder]``."""

        if not _NAME.fullmatch(name):
            raise ValueError(
                f"command: {name!r} is not a name for a command. Use lowercase letters, digits, "
                "- and _, at most 64, such as 'read-log'"
            )

        def wrap(function: Callable[..., Any]) -> CommandSpec:
            return CommandSpec(name=name, function=function, title=title, arguments=arguments)

        return wrap

    @staticmethod
    def note(text: str) -> CommandNote:
        """Show ``text`` in the conversation."""

        return CommandNote(text)

    @staticmethod
    def draft(text: str) -> CommandDraft:
        """Put ``text`` in the message box, for the person to send."""

        return CommandDraft(text)

    @staticmethod
    def prompt(text: str) -> CommandPrompt:
        """Start a turn with ``text``."""

        return CommandPrompt(text)


command = _CommandDecorator()

__all__ = [
    "CommandAnswer",
    "CommandDraft",
    "CommandNote",
    "CommandPrompt",
    "CommandSpec",
    "command",
]
