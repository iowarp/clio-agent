"""``Skill``: a folder with a ``SKILL.md`` that a script or a plugin brings its agent.

A script imports a skill from where it is, or names its folder::

    import triage_skill                       # ./triage_skill/SKILL.md
    from team.skills import release_notes     # ./team/skills/release_notes/SKILL.md
    from clio import Skill

    style = Skill.dir("~/shared/house-style")

A plugin names a folder of its own, or keeps a short one in its file::

    skills = [
        Skill.dir("skills/report"),
        Skill.text("units", "How this lab writes units", "Lengths are in millimetres. ..."),
    ]

The folder must have a Python name to be imported; :meth:`Skill.dir` takes any. The skill's
own name is the ``name`` in its ``SKILL.md``, which also needs a ``description``: the agent
sees both, and loads the rest when the work calls for it. The whole folder goes with it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import ModuleType
from typing import Any

from clio._paths import Place, beside_caller, place
from clio._rules import path_problem, skill_identity, skill_problem, within
from clio._skill_imports import SKILL_FILE, skill_folder
from clio.errors import AgentDefinitionError, PluginDefinitionError, PluginProblem


class Skill:
    """A skill folder, or a skill written in place. A folder is read when it is used, so an
    edit reaches the next run."""

    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self._written = Path(folder)
        self._folder = Path(folder)
        self._inline: tuple[str, str, str] | None = None
        self._place = Place()

    @classmethod
    def dir(cls, path: str | os.PathLike[str]) -> Skill:
        """The skill in the folder ``path``. A relative path starts at the folder of the file it
        is written in, or, on a ``Plugin`` class, at the folder of the plugin.

        It is looked up when the skill is used.
        """

        skill = cls(path)
        skill._folder = beside_caller(path)
        skill._place = place()
        return skill

    @classmethod
    def text(cls, name: str, description: str, text: str) -> Skill:
        """A skill with no folder: ``text`` is what the agent reads when it loads it.

        Args:
            name: Lowercase letters, digits and single hyphens.
            description: When to use it, which the agent always sees.
            text: The skill itself, as Markdown.

        Raises:
            PluginDefinitionError: The agent could not use it.
        """

        if not all(isinstance(value, str) for value in (name, description, text)):
            raise PluginDefinitionError("Skill.text takes a name, a description and a text")
        if problem := skill_problem(name, description) if name else "it needs a name":
            raise PluginDefinitionError(
                f"Skill.text({name!r}): {problem.replace(f'{SKILL_FILE} has', 'it has')}"
            )
        if not text.strip():
            raise PluginDefinitionError(f"Skill.text({name!r}) has no text")
        skill = cls(name)
        skill._inline = (name, " ".join(description.split()), text)
        skill._place = place()
        return skill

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

    @property
    def folder(self) -> Path:
        """Its folder, for a script. A skill made with :meth:`text` has none."""

        if self._inline is not None:
            raise AttributeError(f"{self!r} has no folder: its text is in the file")
        return self._folder

    @property
    def body(self) -> str:
        """The text of a skill made with :meth:`text`; empty for a folder."""

        return self._inline[2] if self._inline is not None else ""

    def file(self) -> str:
        """The ``SKILL.md`` of a skill made with :meth:`text`."""

        assert self._inline is not None
        name, description, text = self._inline
        # JSON text is YAML text too, whatever is in it.
        said = json.dumps(description, ensure_ascii=False)
        return f"---\nname: {name}\ndescription: {said}\n---\n{text}\n"

    def path_in(self, root: Path) -> str:
        """Its folder from ``root``, the folder of the plugin that lists it.

        Raises:
            PluginDefinitionError: It is not in there.
        """

        written = self._written
        inside = written.as_posix()
        if written.is_absolute():  # imported from beside the plugin
            if within(root, written):
                return written.resolve().relative_to(root.resolve()).as_posix()
            problem = "leaves the plugin's folder"
        else:
            problem = path_problem(inside)
            if not problem and not within(root, root / written):
                problem = "leaves the plugin's folder"
        if problem:
            raise PluginDefinitionError(
                f"{self!r}: {inside!r} {problem}.",
                problem=PluginProblem.plugin_path_outside,
                fix="Put the skill in the plugin's folder, such as skills/report.",
            )
        return inside

    def read(self, root: Path | None = None) -> tuple[str, str]:
        """The skill's name and description.

        Args:
            root: The folder of the plugin that lists it; none for a script's own.

        Raises:
            AgentDefinitionError: Its ``SKILL.md`` cannot be used.
            PluginDefinitionError: The same, for a plugin's.
        """

        if self._inline is not None:
            return self._inline[0], self._inline[1]
        if root is None:
            if not (self._folder / SKILL_FILE).is_file():
                what = f"has no {SKILL_FILE}" if self._folder.is_dir() else "is not a folder"
                raise AgentDefinitionError(f"{self!r}: {self._folder} {what}")
            try:
                return _read(self._folder / SKILL_FILE)
            except ValueError as exc:
                raise AgentDefinitionError(f"{self._folder / SKILL_FILE}: {exc}") from exc
        shown = f"{self.path_in(root)}/{SKILL_FILE}"
        if not (root / shown).is_file():
            raise PluginDefinitionError(
                f"There is no {shown}, which the plugin names as a skill.",
                problem=PluginProblem.plugin_part_missing,
                fix="Write it, or name the folder that has one.",
            )
        try:
            return _read(root / shown)
        except ValueError as exc:
            raise PluginDefinitionError(
                f"{shown}: {exc}", problem=PluginProblem.plugin_part_missing
            ) from exc

    def __repr__(self) -> str:
        if self._inline is not None:
            return f"Skill.text({self._inline[0]!r})"
        return f"Skill.dir({self._written.as_posix()!r})"


def _read(file: Path) -> tuple[str, str]:
    """The name and description in a ``SKILL.md``; ``ValueError`` says why it has none."""

    from clio_agent.plugins.frontmatter import (  # noqa: PLC0415 - reads YAML: lazy
        FrontmatterError,
        split_frontmatter,
    )

    try:
        meta, _body = split_frontmatter(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        raise ValueError(str(exc)) from exc
    name, description = skill_identity(meta)
    if problem := skill_problem(name, description):
        raise ValueError(
            f"{problem}. A skill starts with a block between two '---' lines "
            "that gives its name and description."
        )
    return name, description


__all__ = ["Skill"]
