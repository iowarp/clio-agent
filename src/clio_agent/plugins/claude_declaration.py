"""What a plugin in Claude Code's own layout declares, for its card and its secrets.

It has no manifest or class of ours to read (:mod:`.class_reader`), so the declaration is made
from its stored record (:mod:`.claude_code`), which has every part CLIO takes from it.
"""

from __future__ import annotations

from pathlib import Path

from clio_agent.plugins.declaration import (
    CommandPart,
    McpServerPart,
    PluginDeclaration,
    PluginKind,
    SkillPart,
    SubagentPart,
)
from clio_agent.plugins.package_reader import hook_command
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.server_variables import secrets_of


def claude_declaration(record: PluginRecord) -> PluginDeclaration:
    """The declaration of a ``claude-code`` plugin's record."""

    root = Path(record.root)

    def within(path: str) -> str:
        file = Path(path)
        return file.relative_to(root).as_posix() if file.is_relative_to(root) else file.name

    return PluginDeclaration(
        id=record.id,
        version=record.version,
        kind=PluginKind(record.kind),
        description=record.description,
        keywords=record.keywords,
        category=record.category,
        requires=record.requires,
        members=record.members,
        parts=(
            *(
                McpServerPart(name=name, entry=entry, secrets=secrets_of(entry), file=".mcp.json")
                for name, entry in record.mcp_servers.items()
            ),
            *(hook_command(row, record.id, root) for row in record.hooks),
            *(
                SkillPart(name=row.id, description=row.description, file=within(row.path))
                for row in record.skills
            ),
            *(
                SubagentPart(name=row.id, description=row.description, prompt=row.prompt)
                for row in record.subagents
            ),
            *(
                CommandPart(name=row.id, description=row.description, file=within(row.path))
                for row in record.commands
            ),
        ),
    )


__all__ = ["claude_declaration"]
