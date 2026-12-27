"""The session metadata a flow call's child starts with."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from clio_agent.flows.call_wait import CallWaiter

OUTCOME_FIELD_SPEC: tuple[str, str, Any] = (
    "outcome",
    (
        "Structured completion outcome: 'done' if you fully answered, "
        "'partial' if partially answered or with gaps, 'blocked' if blocked "
        "by missing access or info, 'failed' if unable to complete."
    ),
    Literal["done", "blocked", "partial", "failed"],
)


def _merge_usage_data(outer_tracker: Any, usage_data: Mapping[str, list[dict[str, Any]]]) -> None:
    """Forward a step's captured LM usage into any enclosing ``dspy.track_usage`` tracker."""

    if outer_tracker is None or not usage_data:
        return
    add = getattr(outer_tracker, "add_usage", None)
    if callable(add):
        for model_name, entries in usage_data.items():
            for entry in entries:
                add(model_name, entry)


def _step_usage(tracker: Any) -> dict[str, Any]:
    """Token totals recorded by ``dspy.track_usage()`` during one in-process step."""

    by_model = tracker.get_total_tokens() or {}
    if not by_model:
        return {}
    tokens_in = tokens_out = tokens_cached = total = 0
    models: list[str] = []
    for model_name, counts in by_model.items():
        if model_name:
            models.append(str(model_name))
        if not isinstance(counts, Mapping):
            continue
        tokens_in += int(counts.get("prompt_tokens") or 0)
        tokens_out += int(counts.get("completion_tokens") or 0)
        total += int(counts.get("total_tokens") or 0)
        details = counts.get("prompt_tokens_details")
        if isinstance(details, Mapping):
            tokens_cached += int(details.get("cached_tokens") or 0)
    if not (tokens_in or tokens_out or total):
        return {}
    return {
        "model": models[0] if len(models) == 1 else ", ".join(models),
        "tokens_input": tokens_in,
        "tokens_output": tokens_out,
        "tokens_cached": tokens_cached,
        "total_tokens": total or (tokens_in + tokens_out),
    }


async def run_tracked_step(
    fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[Any, str, str, dict[str, Any]]:
    """Run ``fn(*args, **kwargs)`` once, returning ``(result, started_at, completed_at, usage)``."""

    import asyncio  # noqa: PLC0415
    import contextvars  # noqa: PLC0415

    import dspy  # noqa: PLC0415

    from clio_agent.gact.native_work import now  # noqa: PLC0415

    started_at = now()
    outer_tracker = getattr(dspy.settings, "usage_tracker", None)
    if inspect.iscoroutinefunction(fn):
        with dspy.track_usage() as tracker:
            result = await fn(*args, **kwargs)
        if outer_tracker is not tracker:
            _merge_usage_data(outer_tracker, getattr(tracker, "usage_data", {}) or {})
        usage = _step_usage(tracker)
    else:

        def _run_sync() -> tuple[Any, dict[str, Any], dict[str, list[dict[str, Any]]]]:
            with dspy.track_usage() as tracker:
                value = fn(*args, **kwargs)
                return value, _step_usage(tracker), dict(tracker.usage_data)

        context = contextvars.copy_context()
        result, usage, raw_usage = await asyncio.to_thread(context.run, _run_sync)
        _merge_usage_data(outer_tracker, raw_usage)
    return result, started_at, now(), usage


class FlowCall:
    """One ``ctx.call``: awaitable, runs at most once, identity fixed at creation."""

    def __init__(
        self,
        ctx: Any,
        target: Any,
        kind: str,
        name: str,
        payload: Any,
        invocation: str,
        evidence: list[str] | None,
        model: str = "",
        label: str = "",
        title: str = "",
        report_outcome: bool = False,
        follow_up_handle: str = "",
    ) -> None:
        self.ctx = ctx
        self.model = model
        self.label = label.strip()
        self.title = title.strip()
        self.report_outcome = bool(report_outcome)
        self.follow_up_handle = follow_up_handle.strip()
        self.target = target
        self.peer_id = ""
        self.kind = kind
        self.name = name
        self.input = payload
        self.invocation = invocation
        self.evidence = list(evidence or [])
        self.index = -1
        self.together = ""
        self.gather_limit = 0
        self.editor: dict[str, Any] | None = None
        self.workflow_step: dict[str, Any] | None = None
        self.execution_deadline: str | None = None
        self._task: Any = None
        self._waiter: CallWaiter[Any] | None = None

    def _future(self) -> Any:
        import asyncio  # noqa: PLC0415

        if self._task is None:
            self._task = asyncio.ensure_future(self.ctx._execute(self))
        return self._task

    def __await__(self) -> Any:
        if self.kind == "tool" and inspect.iscoroutinefunction(getattr(self.target, "func", None)):
            from clio_agent.flows.call_wait import CallWaiter  # noqa: PLC0415

            if self._waiter is None:
                self._waiter = CallWaiter(self._future())
            return self._waiter.wait().__await__()
        return self._future().__await__()

    def __repr__(self) -> str:
        return f"FlowCall({self.kind}:{self.name}, {self.invocation})"

    def group(self) -> dict[str, Any]:
        """The gather this call ran in, as its journal row records it; empty alone."""

        if not self.together:
            return {}
        return {
            "together": self.together,
            **({"gather_limit": self.gather_limit} if self.gather_limit else {}),
        }


def child_session_metadata(call: FlowCall, depth: int, run_id: str) -> dict[str, Any] | None:
    """What the child of ``call`` is told about the flow it runs in, if anything.

    A flow call runs this agent (``self``) on the named flow; an editor's call gets
    the workflow editor tools; ``self`` alone is this agent as a worker on its
    ``react`` flow, not its selected flow, so a flow's helpers never re-enter it (a
    flow recurses via ``ctx.call(<flow>)``).
    """

    # flows.values imports dspy; gact.app reaches this module and must not load it.
    from clio_agent.flows.values import _plain  # noqa: PLC0415

    metadata: dict[str, Any] | None = None
    if call.kind == "flow":
        reference = call.target if isinstance(call.target, Mapping) else {"id": call.name}
        metadata = {
            "agent_flow": {
                "id": reference["id"],
                "options": _plain(reference.get("options") or {}),
                "input": _plain(call.input),
                "depth": depth,
                "parent_run": run_id,
            }
        }
    if call.editor is not None:
        metadata = {**(metadata or {}), "workflow_editor": dict(call.editor)}
    elif call.name == "self":
        metadata = {
            "agent_flow": {"id": "react", "options": {}, "depth": depth, "parent_run": run_id}
        }
    if call.workflow_step is not None:
        # An isolated run names the step's folder (``gact/node_folders.py``).
        step = dict(call.workflow_step)
        folder = str(step.pop("folder", "") or "")
        metadata = {**(metadata or {}), "workflow_step_of": step}
        if folder:
            metadata["node_folder"] = folder
    if call.label:
        metadata = {**(metadata or {}), "subagent_name": call.label}
    if getattr(call, "report_outcome", False):
        metadata = {**(metadata or {}), "report_outcome": True}
    return metadata


def active_report_outcome() -> bool:
    """Whether the active session's caller asked for a structured ``outcome`` field."""

    from clio_agent.gact import context as gact_context  # noqa: PLC0415

    app = gact_context.active_app()
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return False
    session = sessions.get(gact_context.active_session_id())
    return bool((getattr(session, "metadata", None) or {}).get("report_outcome"))


def active_workflow_step() -> dict[str, Any] | None:
    """The workflow step the active session was spawned as, if this turn is one.

    The flow records that on the child as ``workflow_step_of``. A repair call is
    not a step, so it does not carry the marker.
    """

    from clio_agent.gact import context as gact_context  # noqa: PLC0415

    app = gact_context.active_app()
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return None
    session = sessions.get(gact_context.active_session_id())
    step = (getattr(session, "metadata", None) or {}).get("workflow_step_of")
    return dict(step) if isinstance(step, dict) else None


def child_model(app: Any, handle: str) -> str:
    """``account/model`` the child of task ``handle`` runs on, or ``""`` when unknown."""

    snapshot = app.state.task_history.task_snapshot(handle)
    session = app.state.sessions.get(snapshot.owner.session_id) if snapshot is not None else None
    model = dict(getattr(session, "model", None) or {})
    if model.get("provider_id") and model.get("model_id"):
        return f"{model['provider_id']}/{model['model_id']}"
    return ""


def maybe_append_outcome_field(outputs: list[tuple[str, str, Any]], declared: set[str]) -> None:
    """Append the structured ``outcome`` output field when the caller requested it."""

    if active_report_outcome() and "outcome" not in declared:
        outputs.append(OUTCOME_FIELD_SPEC)


__all__ = [
    "FlowCall",
    "OUTCOME_FIELD_SPEC",
    "active_report_outcome",
    "active_workflow_step",
    "child_model",
    "child_session_metadata",
    "maybe_append_outcome_field",
    "run_tracked_step",
]
