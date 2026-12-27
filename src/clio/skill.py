"""``Skill``: a folder with a ``SKILL.md`` that a script gives its agent.

A script imports a skill from where it is, or names its folder::

    import triage_skill                       # ./triage_skill/SKILL.md
    from team.skills import release_notes     # ./team/skills/release_notes/SKILL.md
    from clio import Skill

    style = Skill.dir("~/shared/house-style")

The folder must have a Python name to be imported; :meth:`Skill.dir` takes any. The skill's
own name is the ``name`` in its ``SKILL.md``, which also needs a ``description``: the agent
sees both, and loads the rest when the work calls for it. The whole folder goes with it.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import ModuleType
from typing import Any

from clio._paths import beside_caller
from clio._skill_imports import SKILL_FILE, skill_folder


class Skill:
    """A skill folder. Its files are read when the agent is sent, so an edit reaches the
    next run."""

    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.folder = Path(folder)

    @classmethod
    def dir(cls, path: str | os.PathLike[str]) -> Skill:
        """The skill in the folder ``path``; a relative path starts at the script's folder.

        Raises:
            AgentDefinitionError: There is no such folder, or no ``SKILL.md`` in it.
        """

        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

        folder = beside_caller(path)
        if not (folder / SKILL_FILE).is_file():
            what = f"has no {SKILL_FILE}" if folder.is_dir() else "is not a folder"
            raise AgentDefinitionError(f"Skill.dir({str(path)!r}): {folder} {what}")
        return cls(folder)

    @classmethod
    def of(cls, value: Any) -> Skill | None:
        """``value`` as a skill, or ``None``.

        A skill folder imported before ``clio`` is a plain namespace package, and counts.
        """

        if isinstance(value, Skill):
            return value
        if isinstance(value, ModuleType) and getattr(value, "__file__", None) is None:
            folder = skill_folder(getattr(value, "__path__", ()))
            return cls(folder) if folder else None
        return None

    def read(self) -> tuple[str, str]:
        """The skill's name and description.

        Raises:
            AgentDefinitionError: Its ``SKILL.md`` cannot be used.
        """

        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
        from clio_agent.plugins.frontmatter import (  # noqa: PLC0415 - reads YAML: lazy
            FrontmatterError,
            split_frontmatter,
        )
        from clio_agent.plugins.skill_rules import skill_identity, skill_problem  # noqa: PLC0415

        file = self.folder / SKILL_FILE
        try:
            meta, _body = split_frontmatter(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
            raise AgentDefinitionError(f"{file}: {exc}") from exc
        name, description = skill_identity(meta)
        if problem := skill_problem(name, description):
            raise AgentDefinitionError(
                f"{file}: {problem}. A skill starts with a block between two '---' lines "
                "that gives its name and description."
            )
        return name, description

    def __repr__(self) -> str:
        return f"<Skill {self.folder}>"


__all__ = ["Skill"]
