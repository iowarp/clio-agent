"""Values a flow handles: call results, the workspace, and plain-data helpers."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import dspy
from pydantic import TypeAdapter, ValidationError

from clio.external import ExternalAgent
from clio_agent.flows.outcomes import CallFailed, CallRefused


def _as_prediction(value: Any) -> Any:
    """A flow may return a prediction, a call result, a mapping with ``answer`` or text."""

    if isinstance(value, dspy.Prediction):
        return value
    if isinstance(value, CallResult):
        value = value.to_dict()
    if isinstance(value, Mapping):
        data = dict(value)
        answer = data.pop("answer", None)
        if answer is None:
            answer = json.dumps(data, indent=2, sort_keys=True, default=str)
        return dspy.Prediction(answer=str(answer), **data)
    return dspy.Prediction(answer="" if value is None else str(value))


def render_input(value: Any) -> str:
    """The assignment text a child receives for a call's input."""

    if isinstance(value, str):
        return value
    if isinstance(value, CallResult):
        return value.response_text
    try:
        return "Input:\n```json\n" + json.dumps(value, indent=2, sort_keys=True) + "\n```"
    except (TypeError, ValueError):
        return f"Input:\n{value!r}"


def _plain(value: Any) -> Any:
    """JSON-able form of a call input (call results become their outputs)."""

    if isinstance(value, CallResult):
        return value.to_dict()
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


class CallResult(Mapping[str, Any]):
    """A settled call's result: its outputs, readable as a mapping or by attribute.

    ``result.answer`` is the child's final value. ``result.response_text`` reads
    its complete public response in order, including earlier material followed
    by an addendum. Other attributes read the output of that name, then the
    child's typed ``workflow_state`` section of that name.
    """

    def __init__(
        self,
        value: Any,
        *,
        handle: str = "",
        target: str = "",
        kind: str = "",
        index: int = -1,
        model: str = "",
        forks: list[dict[str, Any]] | None = None,
    ) -> None:
        self._value = value
        self._report: Any = None
        self.handle = handle
        #: The wait's outcome for each fork of this call's task, in fork order
        #: (``handle``, ``status``, ``result``): whoever waits on a task waits on its forks.
        self.forks = list(forks or [])
        #: ``account/model`` the call's child ran on ("" for a tool or an unknown child).
        self.model = model
        self.target = target
        self.kind = kind
        self.index = index

    def load_report(self, peer: type[ExternalAgent]) -> None:
        """Validate the peer's actual evidence without replacing the durable wire value."""

        if self.outputs.get("external_agent_id") != peer.id:
            raise CallFailed(f"Unexpected result for peer {peer.id!r}", handle=self.handle)
        if peer.report_type is None:
            return
        raw = self.outputs.get("report", self.outputs.get("code"))
        try:
            self._report = TypeAdapter(peer.report_type).validate_python(raw)
        except ValidationError as exc:
            raise CallFailed(
                f"Missing or invalid report from {peer.id!r}",
                handle=self.handle,
                reason_code="invalid_peer_report",
            ) from exc

    @property
    def value(self) -> Any:
        return self._value

    @property
    def outputs(self) -> dict[str, Any]:
        return dict(self._value) if isinstance(self._value, Mapping) else {"value": self._value}

    @property
    def answer(self) -> str:
        if isinstance(self._value, Mapping):
            return str(self._value.get("answer", "") or "")
        return "" if self._value is None else str(self._value)

    @property
    def response_text(self) -> str:
        """Authored public text, with superseded revisions excluded.

        Conversation results carry canonical ``response_parts``. Tool values and
        older results without that transcript projection use their final answer.
        This is an ordered response, not a synthesized replacement for ``answer``.
        """

        if not isinstance(self._value, Mapping) or "response_parts" not in self._value:
            return self.answer
        return "\n\n".join(
            part["text"]
            for part in self._value["response_parts"]
            if part.get("type") == "text"
            and part.get("text")
            and not part.get("metadata", {}).get("superseded_by")
        )

    @property
    def workflow_state(self) -> dict[str, Any]:
        state = self.outputs.get("workflow_state")
        return dict(state) if isinstance(state, Mapping) else {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in {"report", "code"} and self._report is not None:
            return self._report
        outputs = self.outputs
        if name in outputs:
            return outputs[name]
        state = self.workflow_state
        if name in state:
            return state[name]
        raise AttributeError(f"call result for {self.target!r} has no {name!r}")

    def __getitem__(self, key: str) -> Any:
        return self.outputs[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.outputs)

    def __len__(self) -> int:
        return len(self.outputs)

    def __str__(self) -> str:
        return self.answer

    def __repr__(self) -> str:
        return f"CallResult(target={self.target!r}, handle={self.handle!r})"

    def to_dict(self) -> dict[str, Any]:
        return {**self.outputs, "handle": self.handle, "target": self.target}


class FlowWorkspace:
    """The session's workspace folder. Writes are side effects: run them through ``ctx.step``.

    A file the flow writes is an output it names, so ``write`` records it as an artifact
    of the flow's session (designation, not discovery: producer ``flow.workspace.write``),
    the way a person's or a tool's write is recorded. ``append`` (a log or ledger the
    flow grows) is not.
    """

    def __init__(self, root: Path | None, *, app: Any = None, session_id: str = "") -> None:
        self.root = root
        self._app = app
        self._session_id = session_id

    def _path(self, relative: str) -> Path:
        if self.root is None:
            raise CallRefused("this session has no workspace folder", reason_code="no_workspace")
        path = (self.root / relative).resolve()
        if self.root.resolve() not in path.parents and path != self.root.resolve():
            raise ValueError(f"{relative!r} is outside the workspace")
        return path

    def read(self, relative: str) -> str:
        return self._path(relative).read_text(encoding="utf-8")

    def write(self, relative: str, text: str) -> str:
        from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
        from clio_agent.tools.file_policy import FilePolicyError  # noqa: PLC0415
        from clio_agent.tools.fs_replace import replace_file  # noqa: PLC0415

        path = self._path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with tool_workspace_context(self.root):
                replace_file(str(path), text.encode("utf-8"))
        except FilePolicyError as exc:
            raise CallRefused(f"{exc.message} {exc.next_action}", reason_code=exc.code) from exc
        self._record(path)
        return str(path)

    def _record(self, path: Path) -> None:
        """Record the written file as an artifact of the flow's session (when it has one)."""

        sessions = getattr(getattr(self._app, "state", None), "sessions", None)
        session = sessions.get(self._session_id) if sessions is not None else None
        if session is None:
            return
        import hashlib  # noqa: PLC0415

        from clio_agent.gact.artifacts.minting import mint_harness_write  # noqa: PLC0415

        data = path.read_bytes()
        written = {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        mint_harness_write(self._app, session, str(path), written, tool="flow.workspace.write")

    def append(self, relative: str, value: Any) -> str:
        path = self._path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line.rstrip("\n") + "\n")
        return str(path)
