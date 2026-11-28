"""Skills the agent read in this conversation that have changed since.

A skill's text reaches the agent once, as the observation of its ``load_skill`` call,
and stays in the conversation. When the skill changes afterwards (a plugin update the
conversation followed, a project or user skill edited in place, a CLIO upgraded under
a running conversation), that observation is out of date and nothing in it says so.

Each whole-skill read keeps the SKILL.md checksum it read in its structured result;
an older read without one is judged by the file it read, when that file is still
there. At turn start each skill whose latest read differs from what ``load_skill``
would load now is named in the reminder ``clio.reminder.skills_changed``. The agent
reads it again; that read matches, and the skill leaves the reminder.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = ["SKILLS_CHANGED_SOURCE", "skills_changed_injection"]

SKILLS_CHANGED_SOURCE = "skills_changed"


def _file_checksum(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else ""
    except OSError:
        return ""


def skills_read(messages: Iterable[Any]) -> dict[str, str]:
    """Per skill id, the checksum of the SKILL.md its latest whole-skill read returned."""

    latest: dict[str, tuple[str, str]] = {}
    for message in messages:
        for part in getattr(message, "parts", None) or ():
            if getattr(part, "type", "") != "tool_result" or getattr(part, "is_error", False):
                continue
            if getattr(part, "tool_name", "") != "load_skill":
                continue
            row = getattr(part, "structured_content", None)
            if not isinstance(row, Mapping) or row.get("file") or row.get("files"):
                continue
            skill_id = str(row.get("skill_id") or "")
            if skill_id:
                latest[skill_id] = (str(row.get("checksum") or ""), str(row.get("path") or ""))
    return {
        skill_id: checksum or _file_checksum(path)
        for skill_id, (checksum, path) in latest.items()
        if checksum or path
    }


def skills_changed_injection(app: Any, session_id: str) -> str:
    """The reminder naming the skills read here that have changed since ("" if none)."""

    state = getattr(app, "state", None)
    messages = getattr(state, "messages", None)
    if messages is None or not session_id:
        return ""
    read = {k: v for k, v in skills_read(messages.get(session_id, [])).items() if v}
    if not read:
        return ""
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_agent_def,
    )
    from clio_agent.gact.agents.skill_runtime import skill_runtime_for_agent  # noqa: PLC0415

    try:
        runtime = skill_runtime_for_agent(
            app, session_agent_def(app, session_id), session_id=session_id, cache=False
        )
    except SessionAgentUnavailable:
        return ""
    changed = [
        skill_id
        for skill_id, checksum in sorted(read.items())
        if (resolution := runtime.resolved.get(skill_id)) is not None
        and resolution.skill is not None
        and resolution.skill.checksum
        and resolution.skill.checksum != checksum
    ]
    if not changed:
        return ""
    from clio_agent import injections  # noqa: PLC0415

    return (
        injections.render(
            SKILLS_CHANGED_SOURCE, {"skills": changed}, app=app, session_id=session_id
        )
        or ""
    )
