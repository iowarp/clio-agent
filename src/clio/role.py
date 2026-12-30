"""``Role``: a model a plugin's code calls, by what it is for.

::

    roles = {"summary": Role("Writes the summary", prefers=Prefers(role="small"))}

    answer = await host.models.complete("summary", request)

The person picks the model of a role; ``prefers`` is the author's suggestion.
"""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from enum import StrEnum

from clio._paths import Place, placed
from clio.errors import PluginDefinitionError
from clio.model import Prefers
from clio.names import named


class RoleKind(StrEnum):
    """What the model of a role gives back."""

    text = "text"
    #: One label of a fixed set.
    classifier = "classifier"


@dataclass(frozen=True)
class Role:
    """A model the plugin's code calls with ``host.models.complete``.

    Attributes:
        description: What it is for, for the person who picks its model.
        title: Its name in Settings; without one, its name in ``roles``.
        prefers: The model it works well with (:class:`Prefers`).
        kind: ``RoleKind.classifier`` for one that answers with a label.
    """

    description: str
    _: KW_ONLY
    title: str = ""
    prefers: Prefers | None = None
    kind: RoleKind = RoleKind.text
    _place: Place = placed()

    def __post_init__(self) -> None:
        if not isinstance(self.description, str) or not self.description.strip():
            raise PluginDefinitionError(
                'Role needs what it is for, such as Role("Writes the summary")'
            )
        if not isinstance(self.title, str):
            raise PluginDefinitionError("Role: title must be text")
        if self.prefers is not None and not isinstance(self.prefers, Prefers):
            raise PluginDefinitionError(f"Role: prefers takes Prefers(...); got {self.prefers!r}")
        named("Role: kind", self.kind, RoleKind)


__all__ = ["Role", "RoleKind"]
