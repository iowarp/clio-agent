"""``import triage_skill``: a folder with a ``SKILL.md`` imports as a :class:`clio.skill.Skill`.

A folder without an ``__init__.py`` already imports, as a namespace package. The finder
installed here stands directly before Python's path finder, asks that finder itself, and
changes one answer only: a namespace package whose folder holds a ``SKILL.md`` becomes a
skill. Every other module, package and missing name gets the path finder's own answer, so
nothing else imports differently and no import looks at the disk twice.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec, PathFinder
from types import ModuleType
from typing import Any, cast

SKILL_FILE = "SKILL.md"


class _SkillLoader(Loader):
    """Makes the skill object of one folder."""

    def __init__(self, folder: str) -> None:
        self.folder = folder

    def create_module(self, spec: ModuleSpec) -> ModuleType:
        from clio.skill import Skill  # noqa: PLC0415 - it imports what installs this

        return cast(ModuleType, Skill(self.folder))

    def exec_module(self, module: ModuleType) -> None:
        """Nothing to run: a skill is text."""


class SkillFinder(MetaPathFinder):
    """The path finder's answer, with a skill folder's namespace package made a skill."""

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        found = PathFinder.find_spec(fullname, path, target)
        if found is None or found.origin is not None or not found.submodule_search_locations:
            return found
        folder = skill_folder(found.submodule_search_locations)
        if not folder:
            return found
        spec = ModuleSpec(fullname, _SkillLoader(folder), origin=os.path.join(folder, SKILL_FILE))
        # Python files in the folder stay importable, as they were without this finder.
        spec.submodule_search_locations = list(found.submodule_search_locations)
        return spec


def skill_folder(locations: Any) -> str:
    """The first of a namespace package's folders that holds a ``SKILL.md``, or ``""``."""

    return next(
        (str(entry) for entry in locations if os.path.isfile(os.path.join(entry, SKILL_FILE))), ""
    )


def install() -> None:
    """Put the finder before Python's path finder, once per process."""

    if any(isinstance(finder, SkillFinder) for finder in sys.meta_path):
        return
    at = next((i for i, finder in enumerate(sys.meta_path) if finder is PathFinder), None)
    sys.meta_path.insert(len(sys.meta_path) if at is None else at, SkillFinder())


__all__ = ["SkillFinder", "install", "skill_folder"]
