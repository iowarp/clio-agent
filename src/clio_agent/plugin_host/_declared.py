"""What a conversation's plugin declares, read from its installed files without running them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from clio_agent.plugin_host._scope import first
from clio_agent.plugins.declaration import PluginDeclaration


@dataclass(frozen=True)
class Installed:
    """A plugin a conversation has."""

    declaration: PluginDeclaration
    marketplace: str
    root: Path


def installed(app: Any, session_id: str, plugin: str) -> Installed | None:
    """The plugin as the conversation is pinned to it; ``None`` when it does not have it."""

    from clio_agent.gact.runtime.tool_permission_layers import _pinned  # noqa: PLC0415

    resolution = _pinned(app, session_id)
    rows = getattr(resolution, "plugins", None) or ()
    row = first((row for row in rows if str(row.get("id")) == plugin), None)
    if row is None or not row.get("root"):
        return None
    return Installed(declared_by(row), str(row.get("marketplace") or ""), Path(str(row["root"])))


def declared_by(row: Mapping[str, Any]) -> PluginDeclaration:
    """What the copy named by ``row``, a plugin of a resolution, declares."""

    return _read(str(row["root"]), f"{row.get('executable_digest')}{row.get('text_digest')}")


def declaration_of(record: Any) -> PluginDeclaration:
    """What the installed plugin of ``record`` declares. One without files, as a peer the person
    added, has its name alone: no part, no sign-in."""

    if not record.root:
        title = str(record.host.get("title") or "")
        return PluginDeclaration(id=record.id, title=title, description=record.description)
    if record.format == "claude-code":
        from clio_agent.plugins.claude_declaration import claude_declaration  # noqa: PLC0415

        return claude_declaration(record)
    return _read(str(record.root), f"{record.executable_digest}{record.text_digest}")


@lru_cache(maxsize=256)
def _read(root: str, digest: str) -> PluginDeclaration:
    """The declaration of the files at ``root``, once for each content they have had."""

    from clio_agent.plugins.class_reader import PluginClassReader  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource  # noqa: PLC0415

    del digest
    return PluginClassReader().read(PluginSource.at(root))


__all__ = ["Installed", "declaration_of", "declared_by", "installed"]
