"""The script plugin: what a script's agent brings itself, kept as one plugin.

A script's agent may come with instructions, skills, MCP servers and subagents of its own
(``docs/design/sdk/script-sdk-plan.md``, 5.1). The client packs them into one plugin, named
after the agent, and sends it in the agent's record::

    "content": {"files": {"plugin.json": "...", "skills/triage/SKILL.md": "...",
                          "stats/logo.png": {"base64": "..."},
                          "bin/server": {"base64": "...", "executable": true}}}

It is a plugin of a marketplace of its own, ``script``, that is not in the install state:
nothing that lists, offers or updates installed plugins reads it. Resolution finds it only
through a ``script/<id>`` reference, so it reaches the agent it came with and nothing else.

Every file of it is data. Python the server would import (tools, hooks, flows,
``plugin.py``) is refused. Subagents come as JSON (:mod:`.subagent_files`), and so do the
script's own peers, tools and hooks (:mod:`.script_declarations`); the functions of the last
two stay in the script. So the server never runs a script's Python. An MCP server or a peer's
program it declares starts inside the write fence like any plugin's, once an unattended run
has trusted it (:func:`trust`). An operator can refuse peers a script defines
(:mod:`clio_agent.policy.script_peers`).

Layout under the plugin store::

    script-agents/plugins/<id>.json     the plugin's record and the digest trusted
    snapshots/script/<digest>/          its files, content-addressed like any snapshot
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import datetime as _dt
import hashlib
import json
import uuid
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.versions import valid_plugin_id
from clio_agent.platform_paths import (
    atomic_write_text,
    remove_tree,
    rename_extended,
    win_extended_path,
)
from clio_agent.plugins.loader import PluginLoadError, load_plugin
from clio_agent.plugins.manifest import NAMESPACE
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, PluginRecord
from clio_agent.plugins.upload_files import MAX_BYTES, MAX_FILES, relative_path
from clio_agent.policy import script_peers

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution
    from clio_agent.plugins.store import PluginStore

_DIRECTORY = Path("script-agents") / "plugins"
#: The parts of the CLIO extension folder a script may send: text and data.
_EXTENSION_PARTS = {
    "prompt": ".md",
    "subagents": ".json",
    "tools": ".json",
    "hooks": ".json",
    "peers": ".json",
}
#: Files the loader reads as executable declarations or trusts as facts about a server.
_REFUSED_FILES = frozenset({"hooks/hooks.json", "tools.json", ".mcp.json"})
#: The keys a script plugin's CLIO extension may hold.
_EXTENSION_KEYS = frozenset({"servers"})
#: Findings that leave the plugin whole; any other means a part of it would be missing.
_HARMLESS = frozenset({"skill_description_long"})


def _refuse(code: str, agent_id: str, message: str) -> Exception:
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    return StoreError(code, f"what agent {agent_id!r} brings itself was refused: {message}")


def script_ref(agent_id: str) -> str:
    """The reference that names an agent's script plugin."""

    return f"{SCRIPT_MARKETPLACE}/{agent_id}"


# --------------------------------------------------------------------------- #
# what a client sends
# --------------------------------------------------------------------------- #


@dataclasses.dataclass(frozen=True)
class ScriptContent:
    """The files of a script plugin, checked."""

    files: Mapping[str, bytes]
    executable: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, agent_id: str, data: Any) -> ScriptContent:
        """Check the ``content`` of a script agent's record.

        Raises:
            StoreError: ``script_content_unknown_key``, ``script_content_invalid``,
                ``script_content_too_large`` or ``script_content_part_unsupported``.
        """

        if not isinstance(data, Mapping) or not isinstance(data.get("files"), Mapping):
            raise _refuse(
                "script_content_invalid", agent_id, "content must be {'files': {path: text}}"
            )
        if unknown := sorted(set(data) - {"files"}):
            raise _refuse(
                "script_content_unknown_key",
                agent_id,
                f"content has key(s) CLIO does not know: {', '.join(unknown)}. Send only files",
            )
        files: dict[str, bytes] = {}
        executable: set[str] = set()
        for name, value in data["files"].items():
            try:
                path = relative_path(name)
                files[path], runs = _decoded(value)
            except (ValueError, TypeError) as exc:
                raise _refuse("script_content_invalid", agent_id, f"{name!r}: {exc}") from exc
            if runs:
                executable.add(path)
        if len({path.casefold() for path in files}) != len(data["files"]):
            raise _refuse("script_content_invalid", agent_id, "two files have the same path")
        size = sum(len(content) for content in files.values())
        if len(files) > MAX_FILES or size > MAX_BYTES:
            raise _refuse(
                "script_content_too_large",
                agent_id,
                f"it is {len(files)} files and {size} bytes; the most is {MAX_FILES} files "
                f"and {MAX_BYTES} bytes",
            )
        for path in files:
            if problem := _unsupported(path):
                raise _refuse("script_content_part_unsupported", agent_id, problem)
        _check_manifest(agent_id, files)
        return cls(files, frozenset(executable))

    @property
    def digest(self) -> str:
        """An identity of the content: the name of its snapshot."""

        found = hashlib.sha256()
        for path in sorted(self.files):
            mark = b"x" if path in self.executable else b"-"
            found.update(path.encode("utf-8") + b"\0" + mark)
            found.update(hashlib.sha256(self.files[path]).digest())
        return found.hexdigest()[:16]


def _decoded(value: Any) -> tuple[bytes, bool]:
    if isinstance(value, str):
        return value.encode("utf-8"), False
    if (
        isinstance(value, Mapping)
        and isinstance(value.get("base64"), str)
        and not set(value) - {"base64", "executable"}
        and isinstance(value.get("executable", False), bool)
    ):
        try:
            return base64.b64decode(value["base64"], validate=True), value.get("executable", False)
        except binascii.Error as exc:
            raise ValueError(f"not base64: {exc}") from exc
    raise ValueError("a file is text, or {'base64': ..., 'executable': true or false}")


def _unsupported(path: str) -> str:
    """Why ``path`` may not be in a script plugin, or ``""``."""

    top, _, rest = path.partition("/")
    # Compared without case: some file systems would still open them.
    if path.casefold() in _REFUSED_FILES or top.casefold() == ".claude-plugin":
        return f"{path} is a part of a plugin a script cannot send"
    if top.casefold() != NAMESPACE:
        return ""
    folder, _, name = rest.partition("/")
    if name and path.endswith(_EXTENSION_PARTS.get(folder, "\0")):
        return ""
    return (
        f"{path} is not one of the parts a script can send ({NAMESPACE}/prompt/*.md, "
        f"{NAMESPACE}/subagents/*.json, tools/*.json, hooks/*.json, peers/*.json). Put it in a "
        "plugin of a marketplace folder, and name that with Marketplace.path"
    )


def _check_manifest(agent_id: str, files: Mapping[str, bytes]) -> None:
    try:
        manifest = json.loads(files["plugin.json"])
        extensions = manifest.get("extensions") or {}
        own = extensions.get(NAMESPACE) or {}
        named, keys = manifest.get("name"), {*own}
    except KeyError as exc:
        raise _refuse("script_content_invalid", agent_id, "it has no plugin.json") from exc
    except (ValueError, AttributeError, TypeError) as exc:
        raise _refuse(
            "script_content_invalid", agent_id, f"plugin.json is not a plugin manifest: {exc}"
        ) from exc
    if named != agent_id:
        raise _refuse(
            "script_content_invalid", agent_id, f"plugin.json names {named!r}, not the agent"
        )
    if extra := sorted(({*extensions} - {NAMESPACE}) | (keys - _EXTENSION_KEYS)):
        raise _refuse(
            "script_content_part_unsupported",
            agent_id,
            f"plugin.json declares {', '.join(extra)}, which a script cannot send",
        )


# --------------------------------------------------------------------------- #
# the plugin made of it
# --------------------------------------------------------------------------- #


def install(store: PluginStore, agent_id: str, content: ScriptContent) -> PluginRecord:
    """Write ``content``'s snapshot and load it. Nothing names it until :func:`save`.

    Raises:
        StoreError: ``script_content_invalid``: a part of it does not load.
    """

    root = store.root / "snapshots" / SCRIPT_MARKETPLACE / content.digest
    ext_root = Path(win_extended_path(root.absolute()))
    if not ext_root.is_dir():
        Path(win_extended_path(root.parent.absolute())).mkdir(parents=True, exist_ok=True)
        staging = root.with_name(f"{root.name}.partial-{uuid.uuid4().hex[:12]}")
        try:
            for path, data in content.files.items():
                target = Path(win_extended_path((staging / path).absolute()))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if path in content.executable:
                    target.chmod(target.stat().st_mode | 0o111)
            rename_extended(staging, root)
        except OSError:
            with suppress(OSError):
                remove_tree(staging)
            if not ext_root.is_dir():  # else another request wrote the same content first
                raise
    try:
        record = load_plugin(root, marketplace=SCRIPT_MARKETPLACE, trusted=False)
    except PluginLoadError as exc:
        raise _refuse("script_content_invalid", agent_id, str(exc)) from exc
    if record.peers and (refused := script_peers.refusal(at="script_agent")):
        from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

        raise StoreError(refused.code, str(refused), details=refused.details())
    problems = [row.message for row in record.diagnostics if row.code not in _HARMLESS]
    if problems:
        raise _refuse("script_content_invalid", agent_id, "; ".join(problems))
    return record


def _path(store_root: Path, agent_id: str) -> Path:
    return store_root / _DIRECTORY / f"{agent_id}.json"


def stored_files(store_root: Path) -> list[Path]:
    """The stored records, which name snapshot paths: for collection and relocation."""

    return sorted((store_root / _DIRECTORY).glob("*.json"))


def _stored(store_root: Path, agent_id: str) -> dict[str, Any] | None:
    path = _path(store_root, agent_id)
    if not valid_plugin_id(agent_id) or not path.is_file():
        return None
    return dict(json.loads(path.read_text(encoding="utf-8")))


def current(store_root: Path, agent_id: str) -> PluginRecord | None:
    """The script plugin of ``script/<agent_id>``; ``None`` when it brings nothing."""

    row = _stored(store_root, agent_id)
    return PluginRecord.from_dict(row["record"]) if row is not None else None


def save(store: PluginStore, agent_id: str, record: PluginRecord | None) -> None:
    """Make ``record`` the agent's script plugin (``None``: it has none). The caller holds
    the store's lock. Trust stays while the executable parts are the ones trusted."""

    path = _path(store.root, agent_id)
    if record is None:
        path.unlink(missing_ok=True)
        return
    before = _stored(store.root, agent_id) or {}
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"record": record.to_dict(), "trusted": before.get("trusted")}
    atomic_write_text(path, json.dumps(row, indent=1))


def trusted(store_root: Path, record: PluginRecord) -> bool:
    """Whether the executable parts of a script plugin have been trusted as they are."""

    row = (_stored(store_root, record.id) or {}).get("trusted") or {}
    return bool(row) and row.get("digest") == record.executable_digest


def trust(store: PluginStore, agent_id: str, *, reason: str) -> None:
    """Trust the script plugin's executable parts as they are now, for ``reason``."""

    with store.lock:
        row = _stored(store.root, agent_id)
        if row is None:
            return
        row["trusted"] = {
            "digest": row["record"]["executable_digest"],
            "reason": reason,
            "at": _dt.datetime.now(_dt.UTC).isoformat(),
        }
        atomic_write_text(_path(store.root, agent_id), json.dumps(row, indent=1))


def of_parent(store_root: Path, parent: Resolution, agent_id: str) -> PluginRecord | None:
    """The script plugin for a subagent of ``parent``: the copy the parent runs.

    Without its instructions, which tell the agent what its work means; a subagent has a
    prompt of its own.
    """

    root = next(
        (
            str(row.get("root") or "")
            for row in parent.plugins
            if row["id"] == agent_id and row.get("marketplace") == SCRIPT_MARKETPLACE
        ),
        "",
    )
    if root:
        record: PluginRecord | None = load_plugin(
            Path(root), marketplace=SCRIPT_MARKETPLACE, trusted=False
        )
    else:
        record = current(store_root, agent_id)
    return dataclasses.replace(record, fragments=()) if record is not None else None


__all__ = [
    "ScriptContent",
    "current",
    "install",
    "of_parent",
    "save",
    "script_ref",
    "stored_files",
    "trust",
    "trusted",
]
