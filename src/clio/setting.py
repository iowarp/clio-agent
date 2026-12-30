"""``Setting``: a value the person can set on a plugin's page in Settings.

::

    settings = [Setting("limit", "Most rows", 20)]

    limit = await host.settings.get("limit")
"""

from __future__ import annotations

import math
import re
from dataclasses import KW_ONLY, dataclass

from clio._paths import Place, placed
from clio.errors import PluginDefinitionError

#: The names a role, a setting and a data function can have.
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


@dataclass(frozen=True)
class Setting:
    """A value the person can set, read with ``host.settings.get(name)``.

    Attributes:
        name: What the code reads it by: letters, digits, ``_`` and ``-``.
        title: Its name in Settings, at most 40 characters.
        default: Its value until the person changes it: text, a number, true or false. It
            says which of these the setting takes.
        description: A sentence under the title.
    """

    name: str
    title: str
    default: bool | int | float | str
    _: KW_ONLY
    description: str = ""
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = f"Setting({self.name!r})"
        if not isinstance(self.name, str) or not NAME.fullmatch(self.name):
            raise PluginDefinitionError(
                f"{where}: a name is letters, digits, _ and -, starting with a letter, at most 64"
            )
        if not isinstance(self.title, str) or not 1 <= len(self.title.strip()) <= 40:
            raise PluginDefinitionError(f"{where} needs a title of 1 to 40 characters")
        if not isinstance(self.description, str):
            raise PluginDefinitionError(f"{where}: description must be text")
        if not isinstance(self.default, bool | int | float | str) or (
            isinstance(self.default, float) and not math.isfinite(self.default)
        ):
            raise PluginDefinitionError(
                f"{where}: default is the value it has until the person changes it: text, a "
                f"number, True or False; got {self.default!r}"
            )


__all__ = ["NAME", "Setting"]
