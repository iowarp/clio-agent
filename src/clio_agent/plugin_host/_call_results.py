"""One recorded tool call: where it is, what it gave, and a value inside of that.

A call is recorded in the transcript of the conversation that made it (``tool_call`` and
``tool_result`` parts). A result that was too large for the transcript, or that came later from
a task, is read from where CLIO saved it, and only while its bytes still match the digest
recorded with it.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from clio._host_records import CALL_PREFIX, at_path
from clio._host_rules import path_names, step_into
from clio.hooks.words import CallOrigin
from clio.host import (
    ArtifactEdge,
    ArtifactUse,
    CallRecord,
    CallStatus,
    HostError,
    HostReason,
    ViewRows,
)
from clio_agent.plugin_host._scope import HostScope

#: Tools whose own calls are a script's, not a plugin's.
_SCRIPTS = frozenset({"run_python", "run_code"})
#: The largest saved result that is read.
_MAX_FILE_BYTES = 32 * 1024 * 1024
#: A saved result says its digest in its name.
_TASK_FILE = re.compile(
    r"(?:r-([0-9a-f]{16})(?:-v[1-9][0-9]*)?|task-result-.*-([0-9a-f]{12}))\.(?:json|txt)"
)
_NOTHING = object()


# ---- the transcript -------------------------------------------------------------------


def open_parts(app: Any, conversation: str) -> Sequence[Any]:
    """The parts of the turn that runs in ``conversation`` now."""

    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    transcript = _session_turn_transcript(app, conversation)
    return tuple(transcript.snapshot()) if transcript is not None else ()


def _parts(app: Any, conversation: str) -> list[Any]:
    saved = [part for row in app.state.messages.get(conversation, []) for part in row.parts]
    return [*saved, *open_parts(app, conversation)]


class RecordedCalls:
    """The calls in the transcript of one conversation."""

    def __init__(self, app: Any, conversation: str) -> None:
        self.app, self.conversation = app, conversation
        self.calls: dict[str, Any] = {}
        self.results: dict[str, Any] = {}
        self._notes: dict[str, list[Any]] | None = None
        for part in _parts(app, conversation):
            name = str(getattr(part, "call_id", "") or "")
            if name and part.type == "tool_call":
                self.calls.setdefault(name, part)
            elif name and part.type == "tool_result":
                self.results[name] = part

    def record(self, name: str, *, reads_only: Callable[[str, Any], bool]) -> CallRecord:
        """The call with this id, which :attr:`calls` has."""

        call, given = self.calls[name], self.results.get(name)
        tool, told = str(call.tool_name or ""), dict(call.metadata or {})
        about = dict(given.metadata or {}) if given is not None else {}
        structured, ended, handle = self.result(name)
        text = _text(given) if given is not None else ""
        result = structured if structured is not None else (text if given is not None else None)
        running = handle is not None or given is None
        arguments = dict(call.input or {})
        parent = str(told.get("parent_call_id") or "")
        parent_tool = str(getattr(self.calls.get(parent), "tool_name", "") or "")
        transforms = self._transforms(name)
        session = self.app.state.sessions.get(self.conversation)
        return CallRecord(
            ref=f"{CALL_PREFIX}{self.conversation}/{name}",
            tool=tool,
            arguments=arguments,
            original=dict(told.get("original_input") or arguments),
            result=None if running else result,
            status=CallStatus.running if running else _status(given, about, structured),
            truncated=_bounded(structured),
            sha256="" if running else _digest(structured, text),
            read_only=reads_only(tool, arguments),
            bookkeeping=bool(_facts(self.app, tool).get("bookkeeping")),
            task=_task(handle, structured),
            conversation=self.conversation,
            origin=CallOrigin.plugin
            if told.get("calling_plugin")
            else CallOrigin.view
            if told.get("page")
            else CallOrigin.code
            if parent_tool in _SCRIPTS
            else CallOrigin.agent,
            parent=f"{CALL_PREFIX}{self.conversation}/{parent}" if parent else "",
            agent=_agent(session),
            model=_model(session, transforms),
            changed_by=tuple(map(str, told.get("changed_by") or ())),
            started_at=str(told.get("started_at") or ""),
            completed_at="" if running else ended,
            artifacts=tuple(use for found in transforms for use in _artifacts(found)),
            environment=_environment(transforms),
        )

    def _transforms(self, name: str) -> list[Any]:
        """What CLIO recorded that a call read and made, then what plugins said of it."""

        from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
        from clio_agent.plugin_host.artifacts import NOTE  # noqa: PLC0415

        registry = get_registry(self.app)
        if self._notes is None:
            self._notes = {}
            for found in registry.transforms_for_session(self.conversation):
                call, _, note = found.call_id.partition(NOTE)
                if note:
                    self._notes.setdefault(call, []).append(found)
        own = registry.get_transform(name)
        return [*([own] if own is not None else []), *self._notes.get(name, [])]

    def result(self, name: str) -> tuple[Any, str, str | None]:
        """``(structured result, when it came, the task it waits on)`` of a call."""

        from clio_agent.gact.tool_execution_projection import (  # noqa: PLC0415
            resolve_call_structured_result,
        )

        given = self.results.get(name)
        ended = str((given.metadata or {}).get("completed_at") or "") if given is not None else ""
        structured = getattr(given, "structured_content", None)
        tool = str(self.calls[name].tool_name or "")
        return resolve_call_structured_result(
            self.app, self.conversation, name, tool, structured, ended
        )

    def text(self, name: str) -> str:
        """The text of a call's result."""

        return _text(self.results[name]) if name in self.results else ""

    def view_rows(self, view: str) -> tuple[ViewRows, ...]:
        """:meth:`clio.host.Calls.view_rows`."""

        newest: dict[tuple[str, str], ViewRows] = {}
        for name, given in self.results.items():
            about = given.metadata or {}
            event = about.get("ui_event")
            if not isinstance(event, Mapping) or event.get("view") != view:
                continue
            rows = ViewRows(
                view=view,
                rows=tuple(dict(row) for row in event.get("rows") or () if isinstance(row, dict)),
                group=str(event.get("group") or ""),
                key=str(event.get("key") or ""),
                call=f"{CALL_PREFIX}{self.conversation}/{name}",
                at=str(about.get("completed_at") or ""),
            )
            known = newest.get((rows.group, rows.key))
            if known is None or rows.at >= known.at:
                newest[rows.group, rows.key] = rows
        return tuple(sorted(newest.values(), key=lambda rows: rows.at))


def _text(part: Any) -> str:
    blocks = getattr(part, "content", None) or []
    said = [
        str(block.get("text") or "") if isinstance(block, Mapping) else str(block.text or "")
        for block in blocks
    ]
    return "".join(said) or str(getattr(part, "text", "") or "")


def _digest(structured: Any, text: str) -> str:
    if structured is not None:
        text = json.dumps(structured, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _bounded(structured: Any) -> bool:
    from clio_agent.gact.structured_wire_bound import BOUNDED_MARKER  # noqa: PLC0415

    return isinstance(structured, Mapping) and structured.get(BOUNDED_MARKER) is True


def _status(given: Any, about: Mapping[str, Any], structured: Any) -> CallStatus:
    outcome = str(about.get("execution_outcome") or "")
    if outcome == "denied":
        return CallStatus.refused
    said = str(structured.get("status") or "") if isinstance(structured, Mapping) else ""
    if outcome == "cancelled" or said == "cancelled":
        return CallStatus.stopped
    failed = bool(getattr(given, "is_error", False)) or said in ("failed", "error")
    return CallStatus.failed if failed else CallStatus.completed


def _agent(session: Any) -> str:
    from clio_agent.gact.agents.resolution import AGENT_REF_KEY  # noqa: PLC0415

    metadata = getattr(session, "metadata", None) or {}
    return str(metadata.get(AGENT_REF_KEY) or (getattr(session, "agent", None) or {}).get("id", ""))


def _model(session: Any, transforms: Sequence[Any]) -> str:
    own = getattr(session, "model", None) or {}
    named = [str(own.get(key) or "") for key in ("provider_id", "model_id")]
    recorded = [str(getattr(found.environment, "model_id", "") or "") for found in transforms]
    return next(filter(None, recorded), "") or "/".join(filter(None, named))


def _environment(transforms: Sequence[Any]) -> dict[str, str]:
    own = transforms[0].environment if transforms else None
    names = ("tier", "python_version", "clio_version", "image_digest")
    found = {name: getattr(own, name, None) for name in names}
    return {name: str(getattr(value, "value", value)) for name, value in found.items() if value}


def _task(handle: str | None, structured: Any) -> str:
    named = structured.get("handle") if isinstance(structured, Mapping) else None
    return handle or (named if isinstance(named, str) else "")


def _artifacts(transform: Any) -> tuple[ArtifactUse, ...]:
    rows = [
        ArtifactUse(
            edge=edge,
            sha256=str(row.sha256 or ""),
            artifact=str(row.artifact_id or ""),
            version=int(getattr(row, "version", None) or 0),
            path=str(getattr(row, "path", None) or getattr(row, "ref", None) or ""),
        )
        for edge, found in ((ArtifactEdge.used, "used"), (ArtifactEdge.generated, "generated"))
        for row in getattr(transform, found) or ()
    ]
    instrument = transform.instrument
    if script := str(getattr(instrument, "script_hash", "") or ""):
        command = str(getattr(instrument, "cmd", "") or "")
        rows.append(ArtifactUse(edge=ArtifactEdge.script, sha256=script, command=command))
    return tuple(rows)


# ---- what a tool says of itself -------------------------------------------------------


def _facts(app: Any, tool: str) -> Mapping[str, Any]:
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415
    from clio_agent.gact.tool_settings_page import _native_tool_facts  # noqa: PLC0415

    found = per_app_dict("tool_facts", app=app).get(tool) or _native_tool_facts().get(tool)
    return found if isinstance(found, Mapping) else {}


def read_only_calls(app: Any) -> Callable[[str, Any], bool]:
    """Whether a call says it changes nothing, as the permissions see it."""

    from clio_agent.gact.permission_context import (  # noqa: PLC0415
        _external_mcp_permission_context,
    )
    from clio_agent.gact.routes.catalog_runtime_tools import runtime_tool_value  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415
    from clio_agent.gact.tool_settings_page import _mcp_definitions  # noqa: PLC0415
    from clio_agent.tools.catalog import normalize_mcp_annotations  # noqa: PLC0415

    declared: dict[str, Any] = {}
    for key, definition in _mcp_definitions(app).items():
        annotations = normalize_mcp_annotations(definition)
        for name in (str(key), str(runtime_tool_value(definition, "name") or key)):
            declared.setdefault(name, annotations)

    def check(tool: str, arguments: Any) -> bool:
        if _facts(app, tool).get("read_only"):
            return True
        annotations = declared.get(tool)
        context = _external_mcp_permission_context(annotations) if annotations else None
        return bool(is_read_only("tool", tool, arguments, context))

    return check


# ---- which call -----------------------------------------------------------------------


def split_reference(ref: str, conversation: str) -> tuple[str, str]:
    """``(conversation, id)`` of ``call:<conversation>/<id>``, or of the id alone."""

    named, _, call = ref.strip().removeprefix(CALL_PREFIX).rpartition("/")
    return named or conversation, call


def locate(scope: HostScope, ref: str) -> tuple[RecordedCalls, str]:
    """The transcript that has the call ``ref``, and its id in it.

    Raises:
        HostError: ``call_unknown``, or ``call_outside`` for another branch's.
    """

    own = scope.require_conversation()
    named, call = split_reference(ref, own)
    if not call:
        raise HostError(HostReason.call_unknown, f"{ref!r} names no call")
    below = scope.below()
    # An agent may name a call it was told of by its own conversation: its id finds it.
    for conversation in (named, *sorted(below - {named})):
        if conversation in below:
            found = RecordedCalls(scope.app, conversation)
            if call in found.calls:
                return found, call
    if named not in below and scope.in_workspace(named):
        if call in RecordedCalls(scope.app, named).calls:
            raise HostError(
                HostReason.call_outside,
                f"{ref} is a call of another branch: neither this conversation nor its "
                "subagents made it",
            )
    raise HostError(HostReason.call_unknown, f"{ref} is no recorded call")


# ---- a value inside a result ----------------------------------------------------------


def field_of(calls: RecordedCalls, name: str, path: str) -> Any:
    """:meth:`clio.host.Calls.field`."""

    ref = f"{CALL_PREFIX}{calls.conversation}/{name}"
    names = path_names(path)
    structured, _, handle = calls.result(name)
    if handle is not None or name not in calls.results:
        raise HostError(HostReason.call_running, f"{ref} is still running: its result is not in")
    current = structured if structured is not None else calls.text(name)
    for place, key in enumerate(names):
        current = _unwrapped(calls, current, key, ref)
        if isinstance(current, Mapping):
            if key == "result" and current.get(key) is None:
                saved = _saved(calls, current, ref)
                if saved is not _NOTHING:
                    current = saved
                    continue
            if place + 1 < len(names) and (whole := _whole_output(current, key)) is not None:
                current = whole
                continue
            if key not in current and _bounded(current):
                raise HostError(
                    HostReason.field_unknown,
                    f"{ref} gave {current.get('original_bytes', 'more')} bytes, more than CLIO "
                    f"keeps in reach, so {path!r} cannot be read: return a short summary, or "
                    "write the whole to a file",
                )
        current = step_into(current, key, path=path, ref=ref)
    return current


def _unwrapped(calls: RecordedCalls, current: Any, key: str, ref: str) -> Any:
    """``current`` without CLIO's wrapping of a result, when ``key`` is only inside of it."""

    for _ in range(5):
        if not isinstance(current, Mapping) or key in current:
            return current
        inner = _peeled(calls, current, ref)
        if inner is _NOTHING:
            return current
        current = inner
    return current


def _peeled(calls: RecordedCalls, current: Mapping[str, Any], ref: str) -> Any:
    from clio_agent.gact.tool_execution_projection import unwrap_call_tool_result  # noqa: PLC0415
    from clio_agent.tools.task_envelope import settled_tool_result  # noqa: PLC0415

    replies: Iterable[Any] = (
        settled_tool_result({"structuredContent": current}),
        current if "content" in current or "isError" in current else None,
    )
    for reply in replies:
        observed = unwrap_call_tool_result(reply) if reply is not None else None
        inner = observed.get("structuredContent") if observed is not None else None
        if isinstance(inner, Mapping):
            return inner
    result = current.get("result")
    if ("task_id" in current or "taskId" in current) and isinstance(result, Mapping):
        return result
    if str(current.get("handle") or "").startswith("task_") and current.get("pending") is False:
        return result if isinstance(result, Mapping) else _saved(calls, current, ref, wrapped=True)
    return _NOTHING


def _whole_output(current: Mapping[str, Any], key: str) -> str | None:
    """The saved whole of a program's output that the result holds a part of."""

    found, path = at_path(current, f"{key}_spill.path")
    if key not in ("stdout", "stderr") or not found or current.get(f"{key}_truncated") is not True:
        return None
    try:
        file = Path(str(path))
        if file.stat().st_size > _MAX_FILE_BYTES:
            return None
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None  # what the result holds of it is still there


def _saved(
    calls: RecordedCalls, current: Mapping[str, Any], ref: str, *, wrapped: bool = False
) -> Any:
    """The result a task saved to a file, read once and checked against its digest."""

    from clio_agent.gact.session_tool_output import task_result_path  # noqa: PLC0415
    from clio_agent.gact.task_result_spill import TASK_RESULT_SAVED_REASON  # noqa: PLC0415
    from clio_agent.platform_paths import win_extended_path  # noqa: PLC0415
    from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME  # noqa: PLC0415

    saved = current.get("result_file")
    told: Mapping[str, Any] = saved if isinstance(saved, Mapping) else {}
    reason, name = told.get("reason"), told.get("path")
    if reason is not None and reason != TASK_RESULT_SAVED_REASON:
        return _NOTHING
    earlier = current.get("result_path")
    if reason is None and (wrapped or "result" not in current) and isinstance(earlier, str):
        name = earlier
    if not isinstance(name, str) or not name:
        return _NOTHING
    path = Path(win_extended_path(name))
    match = _TASK_FILE.fullmatch(path.name)
    if match is None and reason is not None:
        raise _gone(ref, "has no digest to check it by")
    if match and match[1] and Path(name).parent.parent.name == SPILL_DIRNAME:
        owned = task_result_path(calls.app, Path(name), session_id=calls.conversation)
        if owned is None:
            raise _gone(ref, "is not of its conversation")
        path = owned
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE_BYTES:
            raise _gone(ref, "is too large to read")
        data = path.read_bytes()
    except OSError as exc:
        raise _gone(ref, "could not be read") from exc
    if match and not _matches(data, match[1] or match[2], told.get("bytes")):
        raise _gone(ref, "is not what was recorded any more")
    try:
        return json.loads(data)
    except ValueError:
        return _NOTHING


def _matches(data: bytes, digest: str, size: Any) -> bool:
    if size is not None and size != len(data):
        # Older writers on Windows recorded the text before its line ends were widened.
        narrowed = data.replace(b"\r\n", b"\n")
        if len(narrowed) != size or narrowed.replace(b"\n", b"\r\n") != data:
            return False
        data = narrowed
    return hashlib.sha256(data).hexdigest().startswith(digest)


def _gone(ref: str, why: str) -> HostError:
    return HostError(HostReason.field_unknown, f"the saved result of {ref} {why}")


__all__ = [
    "RecordedCalls",
    "field_of",
    "locate",
    "open_parts",
    "read_only_calls",
    "split_reference",
]
