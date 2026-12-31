"""The check of a plugin the agent wrote, as the model reads it. Nothing of the plugin runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from clio_agent.plugins import authored
from clio_agent.plugins.check import check
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import CLASS_FILE

__all__ = ["finding", "no_mistake"]


def finding(row: Diagnostic) -> dict[str, Any]:
    """A mistake as the model reads it: where, what, and what to write instead."""

    shown = {"file": row.file, "line": row.line, "problem": row.message, "fix": row.fix}
    return {key: value for key, value in shown.items() if value} | {"code": row.code}


def no_mistake(folder: Path, name: str, service: PluginService, then: str) -> list[dict[str, Any]]:
    """Check the plugin in ``folder``. It is read, and nothing of it runs.

    Args:
        folder: The plugin's files.
        name: The id it is to have; empty for any.
        service: The plugin service.
        then: What the model is told to do about a mistake.

    Returns:
        What deserves a look and stops nothing.

    Raises:
        authored.AuthoredError: ``check_failed``, with every mistake in ``findings``.
    """

    report = check(folder, service=service)
    rows = [*report.diagnostics, *(row for target in report.targets for row in target.diagnostics)]
    mistakes = [finding(row) for row in rows if row.severity == "error"]
    ids = [target.id.partition("@")[0] for target in report.targets]
    if name and ids and ids != [name]:
        mistakes.append(
            {
                "file": CLASS_FILE,
                "problem": f"The plugin's id is {ids[0]!r}, and name is {name!r}.",
                "fix": f"Give {ids[0]!r} as the plugin's name, or rename the class: the id is the "
                f"class name in lowercase with hyphens, unless the class states id = {name!r}.",
                "code": "plugin_name_differs",
            }
        )
    if mistakes:
        raise authored.AuthoredError("check_failed", then, findings=mistakes)
    return [finding(row) for row in rows if row.severity == "warning"]
