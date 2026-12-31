"""Read a text file the agent wrote, named by a tool's ``*_path`` argument.

A tool that takes a long text also takes the path of a file that holds it, so a text that
is already on disk is not written out again as an argument. The file must be in the
session's workspace or in its publishable output folder.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["SessionFileError", "one_text", "read_session_text"]


class SessionFileError(ValueError):
    """The path names no file this session may read as text; the message says why."""


def read_session_text(app: Any, session_id: str, path: str, *, argument: str) -> str:
    """The UTF-8 text of ``path`` (relative to the workspace, or absolute inside it).

    Args:
        app: The GACT application.
        session_id: The session whose workspace and output folder may be read.
        path: The path the model gave.
        argument: The argument's name, for the message.

    Raises:
        SessionFileError: The file is outside, missing or not readable as text.
    """

    from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
        _contained,
        _session_workspace_id,
        _workspace_root,
    )
    from clio_agent.runtime.session_scratch import (  # noqa: PLC0415
        resolve_session_publish_file,
        session_publish_dir,
    )

    root = _workspace_root(app, _session_workspace_id(app, session_id))
    if root is None:
        raise SessionFileError(
            f"this session's workspace root is unresolvable; cannot read {argument}"
        )
    candidate = Path(path).expanduser()
    in_workspace = candidate if candidate.is_absolute() else root / candidate
    resolved: Path | None = None
    if _contained(in_workspace, root):
        resolved = in_workspace.resolve(strict=False)
    elif candidate.is_absolute():
        resolved = resolve_session_publish_file(session_id, candidate)
    if resolved is None:
        output = session_publish_dir(session_id, create=False)
        note = f" or its publishable output folder ({output})" if output else ""
        raise SessionFileError(f"{path!r} is outside this session's workspace ({root}){note}")
    if not resolved.is_file():
        raise SessionFileError(f"{argument} names no file in this session's workspace: {path!r}")
    try:
        with resolved.open(encoding="utf-8", newline="") as reader:
            return reader.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise SessionFileError(f"{argument} could not be read: {exc}") from exc


def one_text(app: Any, session_id: str, content: str | None, content_path: str) -> str:
    """The text given as ``content``, or held by the file ``content_path`` names.

    Raises:
        SessionFileError: Both or neither were given, or the file cannot be read.
    """

    if (content is None) == (not content_path.strip()):
        raise SessionFileError("pass exactly one of content or content_path")
    if content is not None:
        return content
    return read_session_text(app, session_id, content_path, argument="content_path")
