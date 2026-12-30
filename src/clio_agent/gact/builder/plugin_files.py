"""``plugin_files``: the text of a plugin the person's builder wrote, for a reviewer.

The capture reviewer reads a plugin cold. It was once handed the builder's retelling of
each file, and then a folder it had no tool to open; this returns the files themselves,
from the person's private marketplace, to an agent with no file tools at all.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: Longest text returned for one file; a longer file is cut and marked.
FILE_CHARS = 60_000
#: Files that are not text a reviewer reads.
SKIPPED = (".pyc", ".png", ".jpg", ".jpeg", ".gif", ".whl", ".zip", ".nrrd")


def read_plugin(folder: Path) -> dict[str, Any]:
    """Every text file under ``folder``, or the one file it is: ``files`` by relative path, and what was left out."""
    files: dict[str, str] = {}
    cut: list[str] = []
    left_out: list[str] = []
    single = folder.is_file()
    for path in [folder] if single else sorted(p for p in folder.rglob("*") if p.is_file()):
        name = "plugin.py" if single else path.relative_to(folder).as_posix()
        if "__pycache__" in name or path.suffix.lower() in SKIPPED:
            left_out.append(name)
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            left_out.append(name)
            continue
        if len(text) > FILE_CHARS:
            cut.append(name)
            text = text[:FILE_CHARS]
        files[name] = text
    return {
        "files": files,
        "cut_at_chars": dict.fromkeys(cut, FILE_CHARS),
        "not_text": left_out,
    }


def plugin_files_of(app: Any, name: str) -> dict[str, Any]:
    """The files of the person's own plugin ``name``; a typed refusal when there is none."""
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.plugins.personal import PersonalPlugins  # noqa: PLC0415

    name = name.strip()
    folder = PersonalPlugins(plugin_service(app).store).find(name) if name else None
    if folder is None:
        return {
            "read": False,
            "reason": "plugin_not_found",
            "error": f"the person's private marketplace has no plugin named {name!r}",
        }
    return {"read": True, "plugin": name, **read_plugin(folder)}


__all__ = ["FILE_CHARS", "plugin_files_of", "read_plugin"]
