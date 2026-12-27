"""An Observation's sources: the recorded calls it cites, and what the record says they did.

The model cites calls (``call:<session>/<call_id>``, the reference every tool result
carries); the log copies the facts from the records that already exist and never
from the model's prose:

* the call's transcript rows (``tool_call`` / ``tool_result`` parts, keyed by the tool
  observer's ``call_id``): tool, arguments, start and end time, and a digest of the
  result, plus the authoring session's agent and model;
* the artifact registry's ``TransformRecord`` for the same ``call_id``: the artifact
  versions the call used and generated, each with its SHA-256.

A cited call must be in the author's own transcript (which holds a fork's copied
history) or in the transcript of a session the author delegated to; otherwise the
entry is rejected (``lineage_call_unknown``, ``lineage_call_outside_branch``). A
measurement may name a field of a cited call's structured result instead of a value,
and the log copies the value (``measurement_field_unknown`` when the result has no
such field or its saved bytes no longer match the recorded digest).

An observation that resolves a check names the verdict the same way
(``outcome: {call, field}``): the log reads the value at that field of the cited call's
result and stores it as ``pass``, ``fail`` or ``inconclusive``. It compares nothing
and computes nothing: the engine that ran returned the verdict.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.science_log.entries import EntryRejected
from clio_agent.gact.session_tool_output import task_result_path
from clio_agent.gact.task_result_spill import TASK_RESULT_SAVED_REASON
from clio_agent.gact.tool_execution_projection import (
    resolve_call_structured_result,
    unwrap_call_tool_result,
)
from clio_agent.platform_paths import win_extended_path
from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME
from clio_agent.tools.task_envelope import settled_tool_result

CALL_PREFIX = "call:"
_MAX_FILE_BYTES = 32 * 1024 * 1024
_TASK_FILE = re.compile(
    r"(?:r-([0-9a-f]{16})(?:-v[1-9][0-9]*)?|task-result-.*-([0-9a-f]{12}))\.(?:json|txt)"
)
_UNLOADED = object()


class FieldLookupError(KeyError):
    """A field path could not be read from a cited call's result."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason

    def __str__(self) -> str:
        return self.reason


def call_reference(session_id: str, call_id: str) -> str:
    """The reference a tool result carries and an Observation cites."""

    return f"{CALL_PREFIX}{session_id}/{call_id}"


def parse_reference(reference: str, default_session: str) -> tuple[str, str]:
    """``(session, call_id)`` from ``call:<session>/<call_id>``, ``call:<id>`` or ``<id>``."""

    text = str(reference or "").strip().removeprefix(CALL_PREFIX)
    session, _, call_id = text.rpartition("/")
    return (session or default_session), call_id


def _parts(app: Any, session_id: str) -> list[Any]:
    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    parts = [part for message in app.state.messages.get(session_id, []) for part in message.parts]
    transcript = _session_turn_transcript(app, session_id)
    if transcript is not None:
        parts += list(transcript.snapshot())
    return parts


def find_call(app: Any, session_id: str, call_id: str) -> dict[str, Any] | None:
    """What ``session_id``'s transcript records of ``call_id``, or ``None``."""

    call: dict[str, Any] | None = None
    for part in _parts(app, session_id):
        if getattr(part, "call_id", "") != call_id:
            continue
        if part.type == "tool_call" and call is None:
            call = {
                "call_id": call_id,
                "tool": part.tool_name,
                "args": dict(getattr(part, "input", None) or {}),
                "started_at": str((part.metadata or {}).get("started_at") or ""),
            }
        elif part.type == "tool_result" and call is not None:
            text = "".join(
                str(
                    getattr(block, "text", "")
                    or (block.get("text", "") if isinstance(block, dict) else "")
                )
                for block in (getattr(part, "content", None) or [])
            ) or str(getattr(part, "text", "") or "")
            completed_at = str((part.metadata or {}).get("completed_at") or "")
            # The structured result is the same in the live turn and the stored
            # transcript (its text preview is not), so it is what is read and hashed.
            structured = getattr(part, "structured_content", None)
            structured, completed_at, running_handle = resolve_call_structured_result(
                app, session_id, call_id, str(call["tool"]), structured, completed_at
            )
            if structured is not None and running_handle is None:
                text = json.dumps(structured, sort_keys=True, separators=(",", ":"), default=str)
            call.update(
                completed_at=completed_at,
                structured=structured,
                result_text=text,
                result_sha256=hashlib.sha256(text.encode()).hexdigest(),
                running_handle=running_handle,
            )
    if call is not None and "result_sha256" not in call:
        _, _, running_handle = resolve_call_structured_result(
            app, session_id, call_id, str(call["tool"]), None, ""
        )
        call["running_handle"] = running_handle or call_id
    return call


def _subtree_sessions(app: Any, session_id: str) -> set[str]:
    """The author and every session it delegated to, at any depth."""

    history = app.state.task_history
    sessions = {session_id}
    assignment = history.latest_assignment(session_id)
    if assignment is not None:
        for handle in history.descendant_handles(assignment.handle):
            task = history.task_snapshot(handle)
            if task is not None and task.kind in {"Session", "Subagent"}:
                sessions.add(task.owner.session_id)
    return sessions


def locate_call(
    app: Any, author: str, reference: str, allowed: set[str] | None = None
) -> tuple[str, str, dict[str, Any]]:
    """``(session, call_id, recorded call)`` for a call the author or its delegates made."""

    allowed = allowed if allowed is not None else _subtree_sessions(app, author)
    named, call_id = parse_reference(reference, author)
    if not call_id:
        raise EntryRejected("lineage_call_unknown", f"{reference!r} names no call")
    for holder in (named, *sorted(allowed - {named})):
        if holder in allowed and (found := find_call(app, holder, call_id)) is not None:
            return holder, call_id, found
    other = find_call(app, named, call_id) if named not in allowed else None
    raise EntryRejected(
        "lineage_call_outside_branch" if other is not None else "lineage_call_unknown",
        f"{reference!r} is "
        + (
            "a call of another branch: cite calls you or your delegates made"
            if other is not None
            else "not a recorded call"
        ),
    )


def run_claim(app: Any, author: str, reference: str) -> tuple[str, dict[str, Any]]:
    """The call a ``ran`` link names, and what is known of it as a run when linked.

    A run may be linked while it is still going: ``handle`` is then the task that runs
    it, which the experiment's status follows from then on. ``settled`` says whether
    its result was in when it was linked.
    """

    named, call_id, found = locate_call(app, author, reference)
    running = str(found.get("running_handle") or "")
    settled = not running and "result_sha256" in found
    return call_reference(named, call_id), {
        "tool": str(found.get("tool") or ""),
        "started_at": str(found.get("started_at") or ""),
        "handle": "" if running == call_id else running,
        "settled": settled,
    }


def _transform(app: Any, call_id: str) -> Any:
    try:
        from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

        return get_registry(app).get_transform(call_id)
    except (AttributeError, RuntimeError):
        return None


def _artifacts(app: Any, call_id: str) -> list[dict[str, Any]]:
    record = _transform(app, call_id)
    if record is None:
        return []
    rows = []
    for direction in ("used", "generated"):
        for edge in getattr(record, direction, None) or []:
            row = edge.model_dump() if hasattr(edge, "model_dump") else dict(edge)
            rows.append({"direction": direction, **row})
    instrument = getattr(record, "instrument", None)
    script_hash = getattr(instrument, "script_hash", None)
    if script_hash:
        rows.append(
            {"direction": "script", "sha256": script_hash, "cmd": getattr(instrument, "cmd", "")}
        )
    return rows


def _read_text_file(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _saved_result(
    app: Any, session_id: str, current: Mapping[str, Any], call_ref: str, *, implicit: bool = False
) -> Any:
    """Read the recorded spill once; a later task read may point to a different copy."""
    saved = current.get("result_file")
    reason = saved.get("reason") if isinstance(saved, Mapping) else None
    if reason is not None and reason != TASK_RESULT_SAVED_REASON:
        return _UNLOADED
    name = saved.get("path") if isinstance(saved, Mapping) else None
    legacy = current.get("result_path")
    if reason is None and (implicit or "result" not in current) and isinstance(legacy, str):
        name = legacy
    if not isinstance(name, str) or not name:
        return _UNLOADED
    path = Path(win_extended_path(name))
    match = _TASK_FILE.fullmatch(path.name)
    if not match and reason == TASK_RESULT_SAVED_REASON:
        raise FieldLookupError(f"{call_ref} has no verifiable saved task result digest")
    try:
        if match and match[1] and Path(name).parent.parent.name == SPILL_DIRNAME:
            owned = task_result_path(app, Path(name), session_id=session_id)
            if owned is None:
                raise FieldLookupError(f"The saved result for {call_ref} is outside its session")
            path = owned
        info = path.stat()
        size = info.st_size
        if not stat.S_ISREG(info.st_mode) or size > _MAX_FILE_BYTES:
            raise FieldLookupError(
                f"The saved result for {call_ref} is not a file within the size limit"
            )
        with path.open("rb") as stream:
            data = stream.read(size + 1)
        if len(data) != size:
            raise FieldLookupError(f"The saved result for {call_ref} changed while being read")
    except OSError as exc:
        raise FieldLookupError(f"The saved result for {call_ref} could not be read") from exc
    if match:
        digest = match[1] or match[2]
        recorded_size = saved.get("bytes") if isinstance(saved, Mapping) else None
        if recorded_size is not None and recorded_size != size:
            # Older Windows writers hashed UTF-8 before text mode expanded LF to CRLF.
            original = data.replace(b"\r\n", b"\n")
            if len(original) == recorded_size and original.replace(b"\n", b"\r\n") == data:
                data = original
        matches_size = recorded_size is None or len(data) == recorded_size
        if not matches_size or not hashlib.sha256(data).hexdigest().startswith(digest):
            raise FieldLookupError(
                f"The saved task result for {call_ref} no longer matches its recorded size or digest"
            )
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        return _UNLOADED


def _missing_field_error(
    current: Mapping[str, Any], path: str, walked: list[str], call_ref: str
) -> FieldLookupError:
    available = (
        ", ".join(sorted(k for k in map(str, current.keys()) if not k.startswith("_"))[:24])
        or "none"
    )
    where = ".".join(walked) or "root"
    hint = ""
    first_key = next(
        (k for k in path.replace("[", ".").replace("]", "").replace("/", ".").split(".") if k), ""
    )
    if not walked and first_key:
        val = current.get("value")
        if isinstance(val, Mapping) and first_key in val:
            hint = f"; nested field {'value.' + path!r} exists"
    return FieldLookupError(
        f"{call_ref or 'cited call'} has no field {path!r} (at {where}, available keys: {available}{hint})"
    )


def _peel_mapping_envelope(
    app: Any, session_id: str, current: Mapping[str, Any], call_ref: str
) -> Any:
    """Step once inside a settled CLIO/MCP task envelope when looking for an inner field."""

    reply = settled_tool_result({"structuredContent": current})
    if reply is not None:
        observed = unwrap_call_tool_result(reply)
        if observed is not None and isinstance(observed.get("structuredContent"), Mapping):
            return observed["structuredContent"]
    observed = unwrap_call_tool_result(current)
    if (
        observed is not None
        and ("content" in current or "isError" in current)
        and isinstance(observed.get("structuredContent"), Mapping)
    ):
        return observed["structuredContent"]
    if ("task_id" in current or "taskId" in current) and isinstance(current.get("result"), Mapping):
        return current["result"]
    if str(current.get("handle") or "").startswith("task_") and current.get("pending") is False:
        if isinstance(current.get("result"), Mapping):
            return current["result"]
        return _saved_result(app, session_id, current, call_ref, implicit=True)
    return _UNLOADED


def _field(app: Any, call: Mapping[str, Any], path: str, *, call_ref: str) -> Any:
    """``a.b.0.c`` (or a JSON pointer ``/a/b/0/c``) inside a parsed result."""

    # ``a.b.0.c``, ``/a/b/0/c`` and ``a.b[0].c`` all name the same field.
    keys = [k for k in path.replace("[", ".").replace("]", "").replace("/", ".").split(".") if k]
    if not keys:
        raise FieldLookupError("field path is empty")
    current = _payload(call, call_ref=call_ref)
    session_id = call["session"]
    walked: list[str] = []
    for idx, key in enumerate(keys):
        has_more = idx + 1 < len(keys)
        if isinstance(current, Mapping):
            if key == "result" and current.get("result") is None:
                loaded = _saved_result(app, session_id, current, call_ref)
                if loaded is not _UNLOADED:
                    current = loaded
                    walked.append(key)
                    continue
            for _ in range(5):
                if not isinstance(current, Mapping) or key in current:
                    break
                peeled = _peel_mapping_envelope(app, session_id, current, call_ref)
                if peeled is _UNLOADED:
                    break
                current = peeled
            if isinstance(current, Mapping):
                if (
                    has_more
                    and key in {"stdout", "stderr"}
                    and current.get(f"{key}_truncated") is True
                ):
                    spill = current.get(f"{key}_spill")
                    if isinstance(spill, Mapping) and isinstance(spill.get("path"), str):
                        spilled_text = _read_text_file(Path(spill["path"]))
                        if spilled_text is not None:
                            current = spilled_text
                            walked.append(key)
                            continue
                if key not in current:
                    if current.get("clio_structured_content_bounded") is True:
                        limit_b = current.get("limit_bytes", 32_768)
                        orig_b = current.get("original_bytes", "unknown")
                        raise FieldLookupError(
                            f"{call_ref or 'cited call'} exceeded the {limit_b}-byte structured "
                            f"result cap ({orig_b} bytes), so {path!r} cannot be read from the "
                            "bounded preview; return a compact summary dict or write the full "
                            "payload to a file"
                        )
                    raise _missing_field_error(current, path, walked, call_ref)
                current = current[key]
                walked.append(key)
                continue
        if isinstance(current, str):
            try:
                parsed = json.loads(current.strip())
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, Mapping | list):
                current = parsed
            else:
                where = ".".join(walked) or "result"
                raise FieldLookupError(
                    f"{where!r} in {call_ref or 'cited call'} is plain text, not a JSON "
                    f"object or list, so {path!r} cannot be read"
                )
        if isinstance(current, Mapping):
            if key not in current:
                raise _missing_field_error(current, path, walked, call_ref)
            current = current[key]
            walked.append(key)
            continue
        if isinstance(current, list):
            try:
                index = int(key)
            except ValueError:
                index = -1
            if index < 0 or index >= len(current):
                where = ".".join(walked) or "root"
                raise FieldLookupError(
                    f"{where!r} in {call_ref or 'cited call'} has {len(current)} item(s); "
                    f"cannot read index {key!r} for {path!r}"
                )
            current = current[index]
            walked.append(key)
            continue
        where = ".".join(walked) or "root"
        raise FieldLookupError(
            f"{where!r} in {call_ref or 'cited call'} is {type(current).__name__}, "
            f"so {path!r} cannot be read"
        )
    return current


def _payload(found: Mapping[str, Any], *, call_ref: str = "") -> Any:
    """The cited call's structured payload, or its parsed JSON ``result_text``."""

    structured = found.get("structured")
    if structured is not None:
        return structured
    text = str(found.get("result_text") or "")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise FieldLookupError(
            f"{call_ref or 'cited call'} did not return structured JSON, so its fields cannot be read"
        ) from exc


def outcome_value(value: Any, field: str) -> str | None:
    """A result's value as a check outcome, or ``None`` when it is not a verdict.

    ``true`` and the text ``pass`` are a pass, ``false`` and the text ``fail`` a
    failure, the text ``inconclusive`` is itself, and a process's ``exit_code`` passes
    at 0 and fails at any other integer.
    """

    if isinstance(value, bool):
        return "pass" if value else "fail"
    if isinstance(value, str) and value.strip().lower() in {"pass", "fail", "inconclusive"}:
        return value.strip().lower()
    parts = [k for k in field.replace("[", ".").replace("]", "").replace("/", ".").split(".") if k]
    leaf = parts[-1] if parts else ""
    if leaf == "exit_code" and isinstance(value, int) and not isinstance(value, bool):
        return "pass" if value == 0 else "fail"
    return None


def _outcome(
    app: Any, fields: dict[str, Any], author: str, calls: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The observation's outcome with its value copied from the cited call's result."""

    named = fields.get("outcome")
    if not named:
        return None
    _, call_id = parse_reference(named["call"], author)
    call = calls.get(call_id)
    if call is None:
        raise EntryRejected(
            "outcome_call_uncited",
            f"the outcome names {named['call']!r}, a call the observation does not cite "
            "in from_calls",
        )
    try:
        raw = _field(app, call, named["field"], call_ref=named["call"])
    except FieldLookupError as exc:
        raise EntryRejected("measurement_field_unknown", exc.reason) from exc
    except (KeyError, ValueError) as exc:
        raise EntryRejected(
            "measurement_field_unknown",
            f"{named['call']} returned no field {named['field']!r}",
        ) from exc
    value = outcome_value(raw, named["field"])
    if value is None:
        shown = json.dumps(raw, default=str)
        raise EntryRejected(
            "outcome_value_invalid",
            f"{named['field']!r} of {named['call']} holds "
            f"{shown if len(shown) <= 80 else shown[:79] + '…'}, which is not a verdict: an "
            "outcome is true or false, the text pass, fail or inconclusive, or a "
            "process's exit_code",
        )
    return {"call": call["reference"], "field": named["field"], "value": value, "raw": raw}


def observation_sources(app: Any, author: str, fields: dict[str, Any]) -> dict[str, Any]:
    """``fields`` with ``lineage`` and ``artifacts`` filled from the cited calls, each
    sourced measurement's value copied from its call's result, and the outcome's value
    copied the same way."""

    if not fields.get("from_calls"):
        raise EntryRejected(
            "lineage_missing", "an observation cites the recorded calls behind it in from_calls"
        )
    allowed = _subtree_sessions(app, author)
    session = app.state.sessions.get(author)
    agent = str((getattr(session, "agent", None) or {}).get("id") or "")
    model = getattr(session, "model", None) or {}
    calls: dict[str, dict[str, Any]] = {}
    for reference in fields["from_calls"]:
        named, call_id, found = locate_call(app, author, reference, allowed)
        ref = call_reference(named, call_id)
        if found.get("running_handle") or "result_sha256" not in found:
            raise EntryRejected(
                "call_still_running",
                f"{ref} is still running; its result is not in yet",
            )
        owner = app.state.sessions.get(named)
        record = _transform(app, call_id)
        recorded = getattr(getattr(record, "environment", None), "model_id", "") or ""
        calls[call_id] = {
            **found,
            "reference": ref,
            "session": named,
            "agent": str((getattr(owner, "agent", None) or {}).get("id") or agent),
            # The model that ran the call, as recorded with it; else the session's pin.
            "model": str(recorded)
            or "/".join(
                str((getattr(owner, "model", None) or model).get(key) or "")
                for key in ("provider_id", "model_id")
            ).strip("/"),
        }
    measurements = []
    for row in fields.get("measurements") or []:
        source = row.get("source")
        if source:
            _, call_id = parse_reference(source["call"], author)
            call = calls.get(call_id)
            if call is None:
                raise EntryRejected(
                    "measurement_call_uncited",
                    f"measurement {row['metric']!r} names a call the observation does not cite",
                )
            try:
                row = {**row, "value": _field(app, call, source["field"], call_ref=source["call"])}
            except FieldLookupError as exc:
                raise EntryRejected("measurement_field_unknown", exc.reason) from exc
            except (KeyError, ValueError) as exc:
                raise EntryRejected(
                    "measurement_field_unknown",
                    f"{source['call']} returned no field {source['field']!r}",
                ) from exc
        measurements.append(row)
    lineage = [
        {
            key: value
            for key, value in call.items()
            if key not in {"result_text", "structured", "running_handle"}
        }
        for call in calls.values()
    ]
    artifacts = [
        {"call_id": call_id, **artifact}
        for call_id in calls
        for artifact in _artifacts(app, call_id)
    ]
    outcome = _outcome(app, fields, author, calls)
    return {
        **fields,
        "measurements": measurements,
        "lineage": lineage,
        "artifacts": artifacts,
        **({"outcome": outcome} if outcome is not None else {}),
    }


__all__ = [
    "CALL_PREFIX",
    "FieldLookupError",
    "call_reference",
    "find_call",
    "observation_sources",
    "outcome_value",
    "parse_reference",
]
