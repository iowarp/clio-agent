"""Subagents written as data: ``ai.iowarp.clio/subagents/<id>.json``.

A file holds what :meth:`clio.subagent.Subagent.describe` returns, so a plugin that only
declares subagents needs no Python and the server imports none to read them. This is the
form the Python SDK writes for a script's own subagents.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio.model import Prefers
from clio.subagent import PromptFile, Subagent
from clio_agent.plugins.records import Diagnostic

SUBAGENT_FIELDS = frozenset(Subagent("fields").describe())


def subagent_from(data: Any) -> Subagent:
    """The subagent a file's ``data`` describes.

    Raises:
        ValueError: ``data`` is not what ``Subagent.describe()`` writes.
    """

    if not isinstance(data, Mapping) or not isinstance(data.get("id"), str) or not data["id"]:
        raise ValueError("a subagent file holds an object with an id")
    if unknown := sorted(set(data) - SUBAGENT_FIELDS):
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    fields = dict(data)
    prompt = fields.pop("prompt", None) or {}
    if not isinstance(prompt, Mapping) or set(prompt) - {"text", "file"}:
        raise ValueError("prompt must be {'text': ...} or {'file': ...}")
    for key, kind in (("plugins", list), ("tools", list), ("structured_outputs", dict)):
        if fields.get(key) is not None and not isinstance(fields[key], kind):
            raise ValueError(f"{key} must be a {'list' if kind is list else 'object'}")
    fields["prefers"] = Prefers.from_dict(fields.get("prefers"))
    text = str(prompt.get("text") or "")
    return Subagent(**fields, prompt=PromptFile(str(prompt["file"])) if "file" in prompt else text)


def read_subagents(clio_dir: Path, plugin: str) -> tuple[list[Subagent], list[Diagnostic]]:
    """Every ``subagents/*.json`` of a plugin, and what is wrong with the others."""

    found: list[Subagent] = []
    diagnostics: list[Diagnostic] = []
    folder = clio_dir / "subagents"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            found.append(subagent_from(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError) as exc:
            diagnostics.append(
                Diagnostic("error", "subagent_invalid", f"subagents/{path.name}: {exc}", plugin)
            )
    return found, diagnostics


__all__ = ["read_subagents", "subagent_from"]
