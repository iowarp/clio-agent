"""What a script brings with its agent, kept as plugins of a marketplace of their own.

The client sends them in the agent's record (:mod:`clio.script_content`)::

    "content": {"files": {"plugin.json": "...", "skills/triage/SKILL.md": "...",
                          "stats/logo.png": {"base64": "..."},
                          "bin/server": {"base64": "...", "executable": true}},
                "plugins": {"lab-safety": {"files": {...}}}}

``files`` are the agent's own parts, as one plugin named after the agent. ``plugins`` are the
``Plugin`` classes it lists. Their marketplace, ``script``, is not in the install state:
nothing that lists, offers or updates installed plugins reads it. Resolution finds one only
through a ``script/<id>`` reference of the agent it came with.

Such a plugin has one of two forms:

* A class from a file of its own is a package with that class (:mod:`.packager`), and is read,
  resolved and run like any plugin a person did not get from CLIO: its code in a process of its
  own, inside the fence. Whether the run trusts it is a question of trust like another
  (:mod:`clio_agent.gact.run_trust`). A part that would run in the server is refused.
* What the script itself defines is data (:mod:`.script_declarations`), and its functions stay
  in the script. It may hold no Python the server would import.

An MCP server or a peer's program it declares starts inside the write fence like any plugin's.
An operator can refuse peers a script defines (:mod:`clio_agent.policy.script_peers`).

Layout under the plugin store::

    script-agents/plugins/<agent>.json            the agent's own: its record, the digest trusted
    script-agents/plugins/<agent>/<plugin>.json   the same of each plugin class it lists
    snapshots/script/<digest>/                    the files, content-addressed like any snapshot
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import datetime as _dt
import hashlib
import json
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._rules import NAMESPACE, SCRIPT_FILE, SCRIPT_MARKETPLACE
from clio.versions import valid_plugin_id
from clio_agent.platform_paths import (
    atomic_write_text,
    remove_tree,
    rename_extended,
    win_extended_path,
)
from clio_agent.plugins.loader import PluginLoadError, load_plugin
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.source import CLASS_FILE, SOURCE_FOLDER
from clio_agent.plugins.upload_files import MAX_BYTES, MAX_FILES, relative_path
from clio_agent.policy import script_peers

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution
    from clio_agent.plugins.store import PluginStore

_DIRECTORY = Path("script-agents") / "plugins"
#: What only a plugin with a class of its own may have: files the loader reads as code, or
#: trusts as facts about a server.
_REFUSED_FILES = frozenset({"hooks/hooks.json", "tools.json", ".mcp.json"})
#: Where that class is.
_CLASS = f"{SOURCE_FOLDER}/{CLASS_FILE}"
#: Findings that leave the plugin whole; any other means a part of it would be missing.
_HARMLESS = frozenset({"skill_description_long", "plugin_untrusted"})


def _refuse(code: str, agent_id: str, message: str) -> Exception:
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    return StoreError(code, f"what agent {agent_id!r} brings itself was refused: {message}")


def script_ref(agent_id: str) -> str:
    """The reference that names what an agent's script brings itself."""

    return f"{SCRIPT_MARKETPLACE}/{agent_id}"


# --------------------------------------------------------------------------- #
# what a client sends
# --------------------------------------------------------------------------- #


@dataclasses.dataclass(frozen=True)
class ScriptContent:
    """The files of one plugin a script brings, checked."""

    #: Its id: the agent's, or that of the plugin class.
    id: str
    files: Mapping[str, bytes]
    executable: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, agent_id: str, data: Any) -> tuple[ScriptContent, ...]:
        """Check the ``content`` of a script agent's record: each plugin class it brings, then
        what is the agent's own.

        Raises:
            StoreError: ``script_content_unknown_key``, ``script_content_invalid``,
                ``script_content_too_large`` or ``script_content_part_unsupported``.
        """

        plugins = data.get("plugins", {}) if isinstance(data, Mapping) else None
        if not isinstance(plugins, Mapping) or not isinstance(data.get("files", {}), Mapping):
            raise _refuse(
                "script_content_invalid", agent_id, "content must be {'files': {path: text}}"
            )
        if unknown := sorted(set(data) - {"files", "plugins"}):
            raise _refuse(
                "script_content_unknown_key",
                agent_id,
                f"content has key(s) CLIO does not know: {', '.join(unknown)}. Send only files "
                "and plugins",
            )
        found = []
        for plugin_id, row in plugins.items():
            if not valid_plugin_id(plugin_id) or plugin_id == agent_id:
                message = f"{plugin_id!r} cannot be the id of a plugin it lists"
                raise _refuse("script_content_invalid", agent_id, message)
            if not isinstance(row, Mapping) or not isinstance(row.get("files"), Mapping):
                message = f"plugin {plugin_id!r} must be {{'files': {{path: text}}}}"
                raise _refuse("script_content_invalid", agent_id, message)
            found.append(cls._parse(plugin_id, row, of_agent=False))
        if "files" in data:
            found.append(cls._parse(agent_id, data, of_agent=True))
        return tuple(found)

    @classmethod
    def _parse(cls, agent_id: str, data: Mapping[str, Any], *, of_agent: bool) -> ScriptContent:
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
        if of_agent or _CLASS not in files:
            for path in files:
                if problem := _unsupported(path):
                    raise _refuse("script_content_part_unsupported", agent_id, problem)
        _check_manifest(agent_id, files)
        return cls(agent_id, files, frozenset(executable))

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
    """Why ``path`` may not be in a plugin whose functions are the script's, or ``""``."""

    top = path.partition("/")[0]
    # Compared without case: some file systems would still open them.
    if path.casefold() in _REFUSED_FILES or top.casefold() == ".claude-plugin":
        return f"{path} is a part of a plugin a script cannot send"
    if top.casefold() != NAMESPACE or path == SCRIPT_FILE:
        return ""
    return (
        f"{path} is not one of the parts a script can send: it declares its own in {SCRIPT_FILE}. "
        "Put it in a plugin of a marketplace folder, and name that with Marketplace.path"
    )


def _check_manifest(agent_id: str, files: Mapping[str, bytes]) -> None:
    try:
        named = json.loads(files["plugin.json"]).get("name")
    except KeyError as exc:
        raise _refuse("script_content_invalid", agent_id, "it has no plugin.json") from exc
    except (ValueError, AttributeError) as exc:
        raise _refuse(
            "script_content_invalid", agent_id, f"plugin.json is not a plugin manifest: {exc}"
        ) from exc
    if named != agent_id:
        raise _refuse(
            "script_content_invalid", agent_id, f"plugin.json names {named!r}, not {agent_id!r}"
        )


# --------------------------------------------------------------------------- #
# the plugin made of it
# --------------------------------------------------------------------------- #


def install(store: PluginStore, content: ScriptContent) -> PluginRecord:
    """Write ``content``'s snapshot and load it. Nothing names it until :func:`save`.

    Raises:
        StoreError: ``script_content_invalid``: a part of it does not load;
            ``script_content_part_unsupported``: a part of it runs in the server.
    """

    agent_id = content.id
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
    if record.id != agent_id:
        problems.append(f"its class is {record.id!r}, not {agent_id!r}")
    if problems:
        raise _refuse("script_content_invalid", agent_id, "; ".join(problems))
    here = [flow.id for flow in record.flows]
    here += [tool.name for tool in record.tools if tool.kind == "native"]
    here += [binding.name for binding in record.kernel_bindings if binding.host]
    if here:
        message = f"{here[0]!r} runs in CLIO's own process: install the plugin instead"
        raise _refuse("script_content_part_unsupported", agent_id, message)
    return record


def runs_in_script(record: PluginRecord) -> bool:
    """Whether the functions of a plugin a script brought stay there, so that it is no plugin
    anybody has to trust: the person running the script wrote it, as they did the script."""

    return not (Path(record.root) / _CLASS).is_file()


def _path(store_root: Path, agent_id: str, plugin_id: str) -> Path:
    folder = store_root / _DIRECTORY
    if plugin_id == agent_id:
        return folder / f"{agent_id}.json"
    return folder / agent_id / f"{plugin_id}.json"


def stored_files(store_root: Path) -> list[Path]:
    """The stored records, which name snapshot paths: for collection and relocation."""

    folder = store_root / _DIRECTORY
    return sorted([*folder.glob("*.json"), *folder.glob("*/*.json")])


def _stored(path: Path) -> dict[str, Any] | None:
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None


def current(store_root: Path, agent_id: str) -> dict[str, PluginRecord]:
    """The plugins the script of ``script/<agent_id>`` brings, by id; the agent's own has the
    agent's."""

    if not valid_plugin_id(agent_id):
        return {}
    own, others = _path(store_root, agent_id, agent_id), store_root / _DIRECTORY / agent_id
    rows = [_stored(path) for path in (*sorted(others.glob("*.json")), own)]
    records = [PluginRecord.from_dict(row["record"]) for row in rows if row is not None]
    return {record.id: record for record in records}


def every(store_root: Path) -> Iterator[tuple[str, PluginRecord]]:
    """Each plugin a script brought, with the id of its agent."""

    for path in stored_files(store_root):
        own = path.parent == store_root / _DIRECTORY
        if (row := _stored(path)) is not None:
            yield path.stem if own else path.parent.name, PluginRecord.from_dict(row["record"])


def save(store: PluginStore, agent_id: str, records: Iterable[PluginRecord]) -> None:
    """Make ``records`` the plugins the agent's script brings. The caller holds the store's
    lock. Trust stays while the executable parts are the ones trusted."""

    kept = set()
    for record in records:
        path = _path(store.root, agent_id, record.id)
        before = _stored(path) or {}
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"record": record.to_dict(), "trusted": before.get("trusted")}
        atomic_write_text(path, json.dumps(row, indent=1))
        kept.add(path)
    others = store.root / _DIRECTORY / agent_id
    for path in (_path(store.root, agent_id, agent_id), *others.glob("*.json")):
        if path not in kept:
            path.unlink(missing_ok=True)


def _rows(store_root: Path, plugin_id: str) -> Iterator[tuple[Path, dict[str, Any]]]:
    folder = store_root / _DIRECTORY
    for path in (folder / f"{plugin_id}.json", *sorted(folder.glob(f"*/{plugin_id}.json"))):
        if (row := _stored(path)) is not None:
            yield path, row


def named(store_root: Path, plugin_id: str) -> list[PluginRecord]:
    """The plugins called ``plugin_id`` that scripts brought, the last one brought first."""

    rows = sorted(_rows(store_root, plugin_id), key=lambda row: -row[0].stat().st_mtime_ns)
    return [PluginRecord.from_dict(row["record"]) for _path, row in rows]


def trusted(store_root: Path, record: PluginRecord) -> bool:
    """Whether the executable parts of a script's plugin have been trusted as they are."""

    return any(
        (row.get("trusted") or {}).get("digest") == record.executable_digest
        for _path, row in _rows(store_root, record.id)
    )


def trust(store: PluginStore, record: PluginRecord, *, reason: str) -> None:
    """Trust the executable parts of a script's plugin as they are in ``record``."""

    with store.lock:
        for path, row in _rows(store.root, record.id):
            if row["record"]["executable_digest"] != record.executable_digest:
                continue
            row["trusted"] = {
                "digest": record.executable_digest,
                "reason": reason,
                "at": _dt.datetime.now(_dt.UTC).isoformat(),
            }
            atomic_write_text(path, json.dumps(row, indent=1))


def of_parent(store_root: Path, parent: Resolution, plugin_id: str) -> PluginRecord | None:
    """A script's plugin for a subagent of ``parent``: the copy the parent runs, else the one
    its script brought for the subagent alone.

    The agent's own is without its instructions, which tell the agent what its work means; a
    subagent has a prompt of its own.
    """

    agent_id = str(parent.agent.get("id") or "")
    root = next(
        (
            str(row.get("root") or "")
            for row in parent.plugins
            if row["id"] == plugin_id and row.get("marketplace") == SCRIPT_MARKETPLACE
        ),
        "",
    )
    record: PluginRecord | None
    if root:
        record = load_plugin(Path(root), marketplace=SCRIPT_MARKETPLACE, trusted=False)
    else:
        record = current(store_root, agent_id).get(plugin_id)
    if record is None or plugin_id != agent_id:
        return record
    return dataclasses.replace(record, fragments=())


__all__ = [
    "ScriptContent",
    "current",
    "every",
    "install",
    "named",
    "of_parent",
    "runs_in_script",
    "save",
    "script_ref",
    "stored_files",
    "trust",
    "trusted",
]
