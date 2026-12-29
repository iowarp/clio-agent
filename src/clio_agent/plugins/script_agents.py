"""Agents defined in a script: the frozen spec of an ``Agent`` class a client sent.

A script defines its agent where it runs it::

    class Triage(Agent):
        id = "triage"
        role = "reproduce a reported bug, find the root cause, and fix it"
        plugins = Agent.plugins + ["workspace", "shell"]

and the client sends ``Triage.spec()``: data, never code. :meth:`Agent.spec` imports
nothing, so the spec names its plugins by id; they resolve against the plugins this
server has installed, exactly as a marketplace agent's do. A flow is named by id.

A class that inherits from an agent a marketplace ships is sent as that agent plus its
changes instead (:class:`ScriptVariation`: ``extends``, ``add``, ``remove``), so it follows
the parent this server has installed, not the copy the script was written against.

Either form may carry ``content``: the instructions, skills, MCP servers and subagents the
class brings itself, which become the agent's script plugin
(:mod:`clio_agent.plugins.script_content`).

Stored as ``<store>/script-agents/<id>.json`` (the body sent, without its content) and
addressed as ``script/<id>``. Sending the same id again replaces it: the script is the
source of truth, and a session pins the resolution it started with.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.agent import CORE_PLUGIN, AgentDefinitionError, AgentSpec
from clio.model import Prefers, Requires
from clio.versions import PluginRef, valid_plugin_id
from clio_agent.platform_paths import atomic_write_text
from clio_agent.plugins import named_gone, script_content
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, Diagnostic, PluginRecord
from clio_agent.plugins.resolve import ResolutionError
from clio_agent.plugins.script_content import ScriptContent

if TYPE_CHECKING:
    from clio_agent.plugins.service import AgentEntry, AgentNotFound, PluginService

_DIRECTORY = "script-agents"

#: The text keys of a :class:`ScriptVariation`; ``role`` is the parent's when absent.
_TEXT_KEYS = ("id", "version", "name", "description", "role", "extends", "source", "checksum")
_LIST_KEYS = ("add", "remove")
_MAPPING_KEYS = ("flow", "requires", "prefers")
#: What a record carries beside the agent's definition.
_CONTENT_KEY = "content"


@dataclass(frozen=True)
class ScriptVariation:
    """A script's agent that inherits from an installed one: the parent plus changes.

    Like a :class:`~clio_agent.plugins.user_agent.UserAgent`, plus what only an agent
    definition may set: ``role``, ``flow``, ``requires`` and ``prefers``. ``body`` is the
    record as sent, so a key the script left out stays the parent's. ``remove`` leaves
    ``core`` out: only a definition may drop it, so :meth:`spec_over` does, not the delta.
    """

    id: str
    extends: str
    add: tuple[str, ...]
    remove: tuple[str, ...]
    body: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """The record as sent, checksum included: what the store keeps."""

        return dict(self.body)

    @classmethod
    def from_dict(cls, body: Mapping[str, Any]) -> "ScriptVariation":
        """Check a record field by field.

        Raises:
            StoreError: ``script_agent_unknown_key`` or ``script_agent_checksum_mismatch``.
            ValueError: A key is missing or its value is not usable.
        """

        from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

        agent_id = str(body.get("id") or "")
        unknown = sorted(set(body) - {*_TEXT_KEYS, *_LIST_KEYS, *_MAPPING_KEYS})
        if unknown:
            raise StoreError(
                "script_agent_unknown_key",
                f"agent {agent_id!r} extends another agent and has key(s) CLIO does not know: "
                f"{', '.join(unknown)}. Send only id, version, name, description, role, extends, "
                "add, remove, flow, requires, prefers, source, content and checksum",
            )
        for keys, kind, wanted in (
            (_TEXT_KEYS, str, "text"),
            (_LIST_KEYS, list, "a list of plugin references"),
            (_MAPPING_KEYS, dict, "an object"),
        ):
            for key in keys:
                if key in body and not isinstance(body[key], kind):
                    raise AgentDefinitionError(f"agent {agent_id!r}: {key} must be {wanted}")
        if _checksum(body) != body.get("checksum"):
            raise _checksum_mismatch(agent_id)
        parent = PluginRef.parse(body["extends"])
        if not parent.marketplace:
            raise AgentDefinitionError(
                f"agent {agent_id!r}: extends must be <marketplace>/<agent id>, "
                f"got {body['extends']!r}"
            )
        refs = {key: tuple(body.get(key, ())) for key in _LIST_KEYS}
        for key, values in refs.items():
            for value in values:
                if not isinstance(value, str):
                    raise AgentDefinitionError(
                        f"agent {agent_id!r}: {key} must be a list of plugin references"
                    )
                PluginRef.parse(value)
        flow = body.get("flow")
        if flow is not None and not (
            set(flow) <= {"id", "options"}
            and isinstance(flow.get("id"), str)
            and flow["id"]
            and isinstance(flow.get("options", {}), dict)
        ):
            raise AgentDefinitionError(
                f"agent {agent_id!r}: flow must be {{'id': <flow id>, 'options': {{...}}}}"
            )
        Requires.from_dict(body.get("requires"))
        Prefers.from_dict(body.get("prefers"))
        removed = tuple(ref for ref in refs["remove"] if PluginRef.parse(ref).id != CORE_PLUGIN)
        return cls(agent_id, body["extends"].strip(), refs["add"], removed, dict(body))

    def spec_over(self, parent: AgentSpec) -> AgentSpec:
        """This agent's spec: ``parent``'s plugins and settings under its own identity.

        The changes to the plugin set (``add``, ``remove``) stay a delta, as a user
        agent's do, so resolution cascades them and records where each plugin came from.
        Dropping ``core`` is not a change a delta may make; it is done here.
        """

        body = self.body
        flow = body.get("flow", parent.flow)
        plugins = parent.plugins
        if CORE_PLUGIN in {PluginRef.parse(ref).id for ref in body.get("remove", ())}:
            plugins = tuple(row for row in plugins if row.ref.id != CORE_PLUGIN)
        return replace(
            parent,
            plugins=plugins,
            id=self.id,
            version=body.get("version") or "0.0.0",
            name=body.get("name") or self.id,
            description=body.get("description", ""),
            role=body.get("role", parent.role),
            flow={"id": flow["id"], "options": dict(flow.get("options") or {})},
            requires=dict(body.get("requires", parent.requires)),
            prefers=dict(body.get("prefers", parent.prefers)),
            source=body.get("source", ""),
        )


ScriptAgent = AgentSpec | ScriptVariation


def _checksum(body: Mapping[str, Any]) -> str:
    unsigned = {key: value for key, value in body.items() if key != "checksum"}
    blob = json.dumps(unsigned, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _checksum_mismatch(agent_id: str) -> Exception:
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    return StoreError(
        "script_agent_checksum_mismatch",
        f"agent {agent_id!r}: the checksum is not the sha256 of the record without it",
    )


def _refs(record: ScriptAgent) -> list[str]:
    """The plugins ``record`` names: all of a whole agent's, or what a variation adds."""

    if isinstance(record, AgentSpec):
        return [str(row.ref) for row in record.plugins]
    return list(record.add)


def _renamed(record: ScriptAgent, names: Mapping[str, str]) -> ScriptAgent:
    """``record`` with each reference in ``names`` written the way given there."""

    if not names:
        return record
    if isinstance(record, AgentSpec):
        plugins = tuple(
            replace(row, ref=PluginRef.parse(names.get(str(row.ref), str(row.ref))))
            for row in record.plugins
        )
        return replace(record, plugins=plugins)
    unsigned = {key: value for key, value in record.body.items() if key != "checksum"}
    unsigned["add"] = [names.get(ref, ref) for ref in record.add]
    return ScriptVariation.from_dict({**unsigned, "checksum": _checksum(unsigned)})


def _split_content(body: dict[str, Any]) -> tuple[dict[str, Any], ScriptContent | None]:
    """``body`` as the definition alone, signed again, and the content it carried.

    Raises:
        StoreError: The checksum does not cover the record, or the content is refused.
    """

    if _CONTENT_KEY not in body:
        return body, None
    agent_id = str(body.get("id") or "")
    if _checksum(body) != body.get("checksum"):
        raise _checksum_mismatch(agent_id)
    content = ScriptContent.parse(agent_id, body[_CONTENT_KEY])
    definition = {
        key: value for key, value in body.items() if key not in (_CONTENT_KEY, "checksum")
    }
    return {**definition, "checksum": _checksum(definition)}, content


def _directory(store_root: Path) -> Path:
    return store_root / _DIRECTORY


def _parse(body: dict[str, Any]) -> ScriptAgent:
    return ScriptVariation.from_dict(body) if "extends" in body else AgentSpec.from_dict(body)


def read_script_agents(store_root: Path) -> dict[str, ScriptAgent]:
    """Every stored script agent, keyed ``script/<id>``; an unreadable file is skipped."""

    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    base = _directory(store_root)
    out: dict[str, ScriptAgent] = {}
    for path in sorted(base.glob("*.json")) if base.is_dir() else []:
        try:
            spec = _parse(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError, StoreError):
            continue
        out[f"{SCRIPT_MARKETPLACE}/{spec.id}"] = spec
    return out


def script_entry(
    service: PluginService, ref: str, record: ScriptAgent, *, seen: frozenset[str] = frozenset()
) -> AgentEntry:
    """The listed entry of a script agent; a variation takes the parent installed now.

    Raises:
        AgentNotFound: The variation's parent is not installed, or not at a version its
            ``extends`` accepts.
    """

    from clio_agent.plugins.service import AgentEntry  # noqa: PLC0415 - import cycle

    agent_id = ref.partition("/")[2]
    brings = script_content.current(service.store.root, agent_id) is not None
    own = script_content.script_ref(agent_id) if brings else ""
    if isinstance(record, AgentSpec):
        return AgentEntry(ref, SCRIPT_MARKETPLACE, record, script_plugin=own)
    parent = service.lookup(record.extends, _seen=seen | {ref})
    spec = record.spec_over(parent.spec)
    return AgentEntry(ref, SCRIPT_MARKETPLACE, spec, script_variation=record, script_plugin=own)


def parse_script_agent(body: dict[str, Any]) -> tuple[ScriptAgent, ScriptContent | None]:
    """What a client sent, checked: a valid id, a matching checksum, plugin refs, and the
    files of the plugin the script brings, if any."""

    if not isinstance(body, dict):
        raise AgentDefinitionError("send the agent's spec: Agent.spec().to_dict()")
    agent_id = str(body.get("id") or "")
    if not valid_plugin_id(agent_id):
        raise AgentDefinitionError(
            f"agent id {agent_id!r} must be lowercase letters, numbers, dots or hyphens"
        )
    if not body.get("checksum"):
        raise AgentDefinitionError("the spec has no checksum: send Agent.spec().to_dict()")
    definition, content = _split_content(body)
    try:
        return _parse(definition), content
    except (KeyError, TypeError, ValueError) as exc:
        raise AgentDefinitionError(f"agent spec {agent_id!r} is not valid: {exc}") from exc


def _parent_unavailable(
    service: PluginService, record: ScriptVariation, exc: AgentNotFound
) -> ResolutionError:
    """Why ``record``'s parent cannot be used here, as the agent's own diagnostics."""

    message = f"agent {record.id!r} extends {record.extends!r}, "
    if exc.reason == "agent_version_mismatch":
        installed = service.lookup(record.extends.partition("@")[0]).spec.version
        message += f"but version {installed} is installed"
    else:
        message += "which is not installed on this server: install or update its marketplace"
    return ResolutionError([Diagnostic("error", exc.reason, message)])


def save_script_agent(
    service: PluginService, body: dict[str, Any]
) -> tuple[AgentEntry, list[dict[str, str]]]:
    """Store a script's agent once it resolves; a spec that does not resolve is not kept.

    Returns:
        The agent, and what it goes without although its class did not say so, as
        ``{"id", "reason", "because"}``: the plugins that require one the class drops
        (``cascade``), and those it was defined with before that have left the server since
        (:mod:`clio_agent.plugins.named_gone`).

    Raises:
        AgentDefinitionError: The spec is malformed.
        ResolutionError: Its parent, plugins or flow do not resolve on this server (the
            previous definition under the same id, if any, stays).
        StoreError: It has a key CLIO does not know, its checksum does not match, it
            would inherit from itself, or what it brings itself is refused.

    A plugin that is installed and not trusted yet does not refuse the definition: the run
    that uses the agent trusts it, or is refused, when its session is made.
    """

    from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    record, content = parse_script_agent(body)
    service.ready()
    ref = f"{SCRIPT_MARKETPLACE}/{record.id}"
    with service.store.lock:
        if isinstance(record, ScriptVariation):
            if record.extends.partition("@")[0] == ref:
                raise StoreError("user_agent_cycle", f"agent {record.id!r} extends itself")
            try:
                service.refuse_cycle(ref, service.lookup(record.extends))
            except AgentNotFound as exc:
                raise _parent_unavailable(service, record, exc) from exc
        stored = read_script_agents(service.store.root).get(ref)
        earlier = _refs(stored) if stored is not None else []
        record = _renamed(record, named_gone.as_saved(_refs(record), earlier, service.catalog()))
        plugin: PluginRecord | None = None
        if content is not None:
            plugin = script_content.install(service.store, record.id, content)
        entry = replace(
            script_entry(service, ref, record),
            script_plugin=script_content.script_ref(record.id) if plugin is not None else "",
        )
        resolution = service.resolve_entry(
            entry,
            pin=False,
            untrusted=[],
            extra=[plugin] if plugin is not None else None,
            new=[name for name in _refs(record) if name not in earlier],
        )
        record = _renamed(record, named_gone.peers_in_full(_refs(record), resolution))
        script_content.save(service.store, record.id, plugin)
        target = _directory(service.store.root) / f"{record.id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, json.dumps(record.to_dict(), indent=2))
        reasons = {"cascade", *named_gone.REASONS}
        return entry, [row for row in resolution.removed if row.get("reason") in reasons]


def delete_script_agent(store: Any, agent_id: str) -> bool:
    """Remove ``script/<agent_id>`` and the plugin it brought; ``False`` when there is
    none. Conversations that run it keep the copy they started with."""

    if not valid_plugin_id(agent_id):
        return False
    with store.lock:
        target = _directory(store.root) / f"{agent_id}.json"
        if not target.is_file():
            return False
        target.unlink()
        script_content.save(store, agent_id, None)
        return True


__all__ = [
    "delete_script_agent",
    "SCRIPT_MARKETPLACE",
    "ScriptVariation",
    "parse_script_agent",
    "read_script_agents",
    "save_script_agent",
    "script_entry",
]
