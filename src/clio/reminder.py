"""``Reminder``: text CLIO gives the agent when something happens.

::

    reminders = [
        Reminder("units", On.turn_start, "Every length in this project is in millimetres."),
        Reminder("after-export", On.tool_result,
                 "{% if tool == 'cad_export' %}Check the export before you go on.{% endif %}"),
    ]

The text is a template: it can read what the moment says (``tool``) and the state of the
conversation (``plan``, ``todos``, ``session``, ``context``). One that comes out empty is not
sent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from clio._paths import Place, placed
from clio.errors import PluginDefinitionError
from clio.hooks.points import On
from clio.names import named

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
#: The moments of the agent's loop a reminder can be for. Every other one is a reminder of
#: CLIO's own, named by its text.
MOMENTS = (On.turn_start, On.tool_result)


@dataclass(frozen=True)
class Reminder:
    """Text the agent is given at a moment of its work.

    Attributes:
        name: Its name in the plugin: lowercase letters, digits, ``-`` and ``_``.
        event: When: ``On.turn_start``, before the first request of a turn, or
            ``On.tool_result``, with every tool's result. The name of a reminder CLIO
            itself gives, such as ``"plan_stale"``, sends the text along with that one.
        text: What the agent reads, as a template.
    """

    name: str
    event: On | str
    text: str
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = f"Reminder({self.name!r})"
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name):
            raise PluginDefinitionError(
                f"{where}: a name is lowercase letters, digits, - and _, at most 64"
            )
        if isinstance(self.event, On) or self.event in MOMENTS:
            if named(f"{where}: event", self.event, On) not in MOMENTS:
                raise PluginDefinitionError(
                    f"{where}: a reminder is for On.turn_start or On.tool_result, not "
                    f"On.{self.event}. Use a hook for that moment."
                )
        elif not isinstance(self.event, str) or not _NAME.fullmatch(self.event):
            raise PluginDefinitionError(f"{where}: {self.event!r} is not a moment")
        if not isinstance(self.text, str) or not self.text.strip():
            raise PluginDefinitionError(f"{where} needs a text for the agent")


__all__ = ["MOMENTS", "Reminder"]
