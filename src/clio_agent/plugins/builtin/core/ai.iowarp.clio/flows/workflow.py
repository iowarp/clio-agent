"""The ``workflow`` flow: run a workflow's steps as tasks, as soon as each step's inputs finish.

Input (from ``run_workflow`` or ``ctx.call("workflow", {...})``)::

    {"workflow": {"steps": [...]}, "task": "...", "editors": ["critic"],
     "max_added_steps": 4, "allowed_targets": [...], "approve_edits": true}

A step whose target is a named editor runs with ``workflow_add_step`` and
``workflow_cancel_step``; its proposals are read from its own settled result, so a
replay applies exactly the same edits. An editor sees the graph and each step's
status, not the other steps' assignments. A repair also sees the failed step's own
assignment, which is the work it is being asked to repair. A later step that names
the failed step reads the repair's result. Growth is open unless the caller sets
``max_added_steps`` or ``max_edit_rounds``, or the person's settings cap them (the
tighter wins; the bounds in force are recorded when the run starts); ``allowed_targets``
limits what may be added. With ``approve_edits`` each proposal waits on a Question; a
proposed step is recorded as pending until then. A failed step is first offered to the
editors as a typed stall (they may add a repair step within the same bounds); if nobody
edits, the stall returns to the caller.

A running step may ``fork`` itself (``gact/agent_fork.py``): the fork runs beside it as
``<step>~<n>``, counts as an added step, and the step's wait covers it, so its
dependents wait on both and ``$<step>`` reads the whole family, labelled. A
failed fork is offered to the editors like a failed step.

``after`` only decides when a step may start; it passes no data. A step receives another
step's result only where its ``input`` names it. A whole-string ``$<step>`` is the final
answer, a value. Inside text it is the step's whole public response and its
``workflow_state``. ``$<step>.workflow_state`` is the typed state. A step with no
``input`` receives the task and its ``description``. So a read that waits on a write
gets nothing from the write.

With ``isolate`` the run gets ``<workspace>/runs/<run-id>/`` and each step its own
folder in it, which is the only place that step's session may write
(``gact/node_folders.py``); a fork starts with a copy of its step's folder. A run
whose OS fence cannot narrow writes stalls at start (``isolation_unconfined``).
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from clio_agent.flows import limits
from clio_agent.flows.outcomes import (
    CallCancelled,
    CallFailed,
    FlowCheckpointLimit,
    FlowOutcome,
    FlowStall,
    FlowTargetUnknown,
)
from clio_agent.flows.values import CallResult
from clio_agent.flows.workflow_fold import (
    STALL_STEP_TIMEOUT,
    STALL_STEP_UNREACHABLE,
    STALL_TIMEOUT_REQUIRES_TASK,
    deadline_cancelled,
    fold_workflow_state,
)
from clio_agent.sdk import Flow, Step, Workflow, WorkflowError

_EDIT_TOOLS = ("workflow_add_step", "workflow_cancel_step")


#: ``$task`` or ``$<step id>``; step ids are lowercase letters, digits, ``-`` and ``_``,
#: so a full stop ends the reference ("Check: $draft." refers to ``draft``) unless it
#: begins ``.workflow_state``.
_REFERENCE = re.compile(r"\$([A-Za-z0-9_][A-Za-z0-9_-]*)(\.workflow_state\b)?")


def _state(result: Any) -> dict[str, Any]:
    state = getattr(result, "workflow_state", None)
    return state if isinstance(state, dict) else {}


def _read(result: Any) -> str:
    """A finished step as a reader gets it inside text: its whole public response
    (the answer may be only a late addendum) and its ``workflow_state``."""

    text = _text(getattr(result, "response_text", None) or getattr(result, "answer", result))
    state = _state(result)
    if not state:
        return text
    return (
        f"{text}\n\nworkflow_state: {_text(state)}" if text else f"workflow_state: {_text(state)}"
    )


def _substitute(value: Any, task: Any, results: dict[str, Any]) -> Any:
    """Replace ``$task`` and ``$<step>`` references.

    A whole-string ``$<step>`` is that step's final answer, a value a tool argument or a
    parser can use. Inside text it is what a reader needs (:func:`_read`).
    ``$<step>.workflow_state`` is the typed state, itself when whole and its JSON in text.
    Waiting on a step does not insert it into an input that does not name it.
    """

    if isinstance(value, str):

        def family(name: str) -> list[str]:
            return [name, *_fork_labels(name, results)]

        def resolve(name: str, *, field: bool, inline: bool) -> Any:
            if name == "task":
                return task
            labels = family(name)
            if field:
                states = {label: _state(results[label]) for label in labels}
                return states[name] if len(labels) == 1 else states
            if len(labels) == 1:
                result = results[name]
                return _read(result) if inline else getattr(result, "answer", result)
            # A forked step's reference reads the whole family, each one labelled.
            return "\n\n".join(
                f"[{label}]\n"
                + (
                    _read(results[label])
                    if inline
                    else _text(getattr(results[label], "answer", results[label]))
                )
                for label in labels
            )

        def known(name: str) -> bool:
            return name == "task" or name in results

        def named(raw: str) -> str:
            # A trailing "-" is text after the reference unless a step is named with it.
            name = raw
            while name.endswith("-") and not known(name):
                name = name[:-1]
            return name

        def replace(match: re.Match[str]) -> str:
            name = named(match.group(1))
            if not known(name):
                return match.group(0)
            rest = match.group(1)[len(name) :]
            field = bool(match.group(2)) and name != "task" and not rest
            text = _text(resolve(name, field=field, inline=True))
            return text + rest + ("" if field else match.group(2) or "")

        whole = _REFERENCE.fullmatch(value)
        if whole and known(whole.group(1)):
            field = bool(whole.group(2)) and whole.group(1) != "task"
            if field or not whole.group(2):
                return resolve(whole.group(1), field=field, inline=False)
        return _REFERENCE.sub(replace, value)
    if isinstance(value, dict):
        return {k: _substitute(v, task, results) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, task, results) for v in value]
    return value


def _fork_labels(step_id: str, labelled: Any) -> list[str]:
    """``<step>~1``, ``<step>~2`` ... among ``labelled``'s keys, in fork order."""

    prefix = step_id + "~"
    found = [k for k in labelled if k.startswith(prefix) and k[len(prefix) :].isdigit()]
    return sorted(found, key=lambda k: int(k[len(prefix) :]))


def _isolate(workspace_root: str, run_id: str) -> dict[str, Any]:
    from clio_agent.gact.node_folders import isolation_refusal, run_folder  # noqa: PLC0415

    if not workspace_root:
        return {"accepted": False, "reason": "no_workspace", "error": "no workspace folder"}
    return isolation_refusal() or {"folder": str(run_folder(workspace_root, run_id))}


def _bounds(asked_added: int | None, asked_rounds: int | None) -> dict[str, int | None]:
    """The growth bounds in force: the caller's, capped by the person's settings."""

    return {
        "max_added_steps": limits.effective(asked_added, limits.max_added_steps()),
        "max_edit_rounds": limits.effective(asked_rounds, limits.max_edit_rounds()),
    }


def _bound(value: Any) -> int | None:
    return None if value is None else int(value)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)


class WorkflowFlow(Flow):
    """Run a workflow; editors may grow it within bounds, with optional approval."""

    id = "workflow"

    async def forward(self, task: Any, ctx: Any) -> Any:
        spec = task if isinstance(task, dict) else {"workflow": task}
        try:
            workflow = Workflow.from_dict(spec.get("workflow"))
        except WorkflowError as exc:
            raise FlowStall("workflow_invalid", str(exc), observed=spec.get("workflow")) from exc
        run = _WorkflowRun(ctx, workflow, spec)
        return await run.execute()


class _WorkflowRun:
    def __init__(self, ctx: Any, workflow: Workflow, spec: dict[str, Any]) -> None:
        self.ctx = ctx
        self.task = spec.get("task", "")
        self.max_concurrency = workflow.max_concurrency
        self.steps: dict[str, Step] = {step.id: step for step in workflow.steps}
        self.editors = {str(e) for e in spec.get("editors") or ()}
        self.asked = (_bound(spec.get("max_added_steps")), _bound(spec.get("max_edit_rounds")))
        self.max_added_steps: int | None = None
        self.max_edit_rounds: int | None = None
        allowed = spec.get("allowed_targets")
        self.allowed = {str(t) for t in allowed} if allowed is not None else None
        self.approve = bool(spec.get("approve_edits", False))
        self.isolate = bool(spec.get("isolate", False))
        #: The run's folder when isolated: ``<workspace>/runs/<run-id>/``.
        self.folder = ""
        self.status: dict[str, str] = dict.fromkeys(self.steps, "pending")
        self.results: dict[str, Any] = {}
        self.errors: dict[str, dict[str, Any]] = {}
        self.cancelled: list[CallCancelled] = []
        self.added = 0
        self.rounds = 0
        self.handles: dict[str, str] = {}
        self.invocations: dict[str, str] = {}
        self.awaiting: dict[str, dict[str, Any]] = {}
        #: A repaired step's repair, which its dependents wait on instead.
        self.stand_ins: dict[str, str] = {}
        #: Inverse of ``stand_ins``: the failed step a repair step replaces.
        self.repaired_from: dict[str, str] = {}
        #: A step's forks by label (``<step>~<n>``): the step it forked, handle, status.
        self.forks: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------ helpers
    def _ready(self) -> list[Step]:
        return [
            step
            for step_id, step in self.steps.items()
            if self.status[step_id] == "pending"
            and all(self.status.get(dep) == "completed" for dep in step.after)
        ]

    async def _fold_state(self, *, record: bool) -> None:
        """Replace the run's merged state from completed steps, in definition order."""

        ordered: list[Any] = []
        indexes: list[int] = []
        for index, step_id in enumerate(self.steps):
            if self.status.get(step_id) == "completed" and step_id in self.results:
                ordered.append(self.results[step_id])
                indexes.append(index)
        state, _, conflicts = fold_workflow_state(ordered, indexes)
        self.ctx.workflow_state = state
        self.ctx.conflicts = conflicts
        if record:
            for conflict in conflicts:
                await self.ctx.record_event({"event": "workflow_state_conflict", **conflict})

    def _stand_in(self, step_id: str) -> str:
        while step_id in self.stand_ins:
            step_id = self.stand_ins[step_id]
        return step_id

    def _blocked(self) -> list[str]:
        """Pending steps that can never run: a dependency failed or was cancelled."""

        return [
            step_id
            for step_id, step in self.steps.items()
            if self.status[step_id] == "pending"
            and any(self.status.get(dep) in {"failed", "cancelled"} for dep in step.after)
        ]

    def _results_for_input(self) -> dict[str, Any]:
        """Results a later step can name. A repaired step's name reads its repair.

        Dependents are moved onto the repair for scheduling. Their inputs still say
        ``$<failed>``, which is the work they were written against. That name reads
        the repair's result, or the reference would survive into the report.
        """

        visible = dict(self.results)
        for failed in self.stand_ins:
            repair = self._stand_in(failed)
            if repair in self.results:
                visible[failed] = self.results[repair]
        return visible

    def _input(self, step: Step) -> Any:
        """A step's input: its own with references filled in, or the task and its instructions.

        ``after`` adds nothing here: a step receives another step's record only where
        its input names ``$<step>``.
        """

        if step.input is not None:
            return _substitute(step.input, self.task, self._results_for_input())
        if not step.description:
            return self.task
        return {"task": self.task, "instructions": step.description}

    def summary(self) -> dict[str, Any]:
        step_errors = {
            step_id: str(err.get("message") or err.get("error") or err.get("stall") or "").strip()
            for step_id, err in self.errors.items()
            if isinstance(err, dict)
        }
        step_errors = {k: v for k, v in step_errors.items() if v}
        return {
            "steps": [
                {
                    **step.to_dict(),
                    "status": self.status[step.id],
                    "handle": self.handles.get(step.id, ""),
                }
                for step in self.steps.values()
            ],
            "forks": [{"id": label, **row} for label, row in self.forks.items()],
            "added": self.added,
            "rounds": self.rounds,
            **({"stand_ins": dict(self.stand_ins)} if self.stand_ins else {}),
            **({"step_errors": step_errors} if step_errors else {}),
        }

    def _for_editor(self) -> dict[str, Any]:
        """The graph an editor may act on.

        A step's ``input`` and ``description`` are that step's assignment. The live
        view keeps them. An editor call does not: a repair that could read another
        editor's assignment followed that assignment instead of repairing (3 of 6
        runs). The failed step's own assignment is on the stall, not in this graph.
        """

        view = self.summary()
        for row in view["steps"]:
            row.pop("input", None)
            row.pop("description", None)
        return view

    def _failed_assignment(self, step_id: str) -> Step | None:
        step = self.steps.get(step_id)
        if step is not None:
            return step
        parent = next(
            (row.get("fork_of") for label, row in self.forks.items() if label == step_id),
            None,
        )
        return self.steps.get(str(parent)) if parent else None

    def _rounds_spent(self) -> bool:
        return self.max_edit_rounds is not None and self.rounds >= self.max_edit_rounds

    async def _publish(self) -> None:
        """Publish the live workflow: steps with status, and proposals awaiting approval."""

        summary = self.summary()
        for row in summary["steps"]:
            row["invocation"] = self.invocations.get(row["id"], "")
        await self.ctx.publish(
            {
                "kind": "workflow",
                **summary,
                "awaiting_approval": list(self.awaiting.values()),
                "editors": sorted(self.editors),
                "max_added_steps": self.max_added_steps,
                "max_edit_rounds": self.max_edit_rounds,
                "approve_edits": self.approve,
                **({"folder": self.folder} if self.folder else {}),
            }
        )

    # -------------------------------------------------------------- run
    async def execute(self) -> dict[str, Any]:
        running: dict[asyncio.Future[Any], str] = {}
        bounds = await self.ctx.step(_bounds, *self.asked)
        self.max_added_steps, self.max_edit_rounds = (
            bounds["max_added_steps"],
            bounds["max_edit_rounds"],
        )
        if self.isolate:
            root = self.ctx.workspace.root
            isolated = await self.ctx.step(_isolate, str(root or ""), self.ctx.run_id)
            if "folder" not in isolated:
                raise FlowStall(isolated["reason"], isolated["error"], observed=isolated)
            self.folder = isolated["folder"]
        await self._publish()
        while True:
            while blocked := self._blocked():
                # A skipped step blocks its own dependents in turn.
                for step_id in blocked:
                    self.status[step_id] = "cancelled"
                    await self.ctx.record_event({"event": "step_skipped", "step": step_id})
            cap = self.max_concurrency
            for step in self._ready():
                if cap and len(running) >= cap:
                    break
                self.status[step.id] = "running"
                running[asyncio.ensure_future(self._run_step(step))] = step.id
            if not running:
                break
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for future in sorted(done, key=lambda f: list(self.steps).index(running[f])):
                step_id = running.pop(future)
                await self._settle(step_id, future)
        await self._fold_state(record=True)
        failed = [n for n, s in self.status.items() if s == "failed"]
        await self._publish()
        if self.cancelled and not failed:
            raise self.cancelled[0]
        if failed:
            step_id = failed[0]
            recorded = self.errors.get(step_id, {})
            stall = recorded.get("stall") or "step_failed"
            if stall == STALL_STEP_TIMEOUT:
                message = f"workflow step {step_id!r} reached its deadline"
            elif stall == "step_failed":
                message = f"workflow step {step_id!r} failed and no editor repaired it"
            else:
                message = str(recorded.get("message") or f"workflow step {step_id!r} stalled")
            raise FlowStall(
                stall,
                message,
                step=step_id,
                observed={"error": self.errors.get(step_id), "workflow": self.summary()},
                handle=self.handles.get(step_id, ""),
            )
        if stranded := [n for n, s in self.status.items() if s == "pending"]:
            raise FlowStall(
                STALL_STEP_UNREACHABLE,
                f"workflow step {stranded[0]!r} waits on steps that cannot complete",
                step=stranded[0],
                observed={"pending": stranded, "workflow": self.summary()},
            )
        sinks = [
            step_id
            for step_id in self.steps
            if self.status[step_id] == "completed"
            and not any(step_id in other.after for other in self.steps.values())
        ]

        # The caller reads the answer: the final steps first, then every earlier step's
        # answer, each under its step id, so nothing the workflow found is left out.
        def section(step_id: str) -> str:
            result = self.results[step_id]
            model = str(getattr(result, "model", "") or "")
            label = f"{step_id}, on {model}" if model else step_id
            return f"[{label}]\n{str(getattr(result, 'response_text', '')).strip()}"

        earlier = [n for n in self.steps if n in self.results and n not in sinks]
        earlier += [label for label in self.forks if label in self.results]
        answer = "\n\n".join(section(n) for n in sinks)
        if earlier:
            answer += "\n\nEarlier steps:\n\n" + "\n\n".join(section(n) for n in earlier)
        return {
            "answer": answer,
            "status": "completed",
            "results": {
                step_id: getattr(result, "answer", result)
                for step_id, result in self.results.items()
            },
            "workflow": self.summary(),
            **(
                {"workflow_state": dict(self.ctx.workflow_state)} if self.ctx.workflow_state else {}
            ),
            **({"conflicts": list(self.ctx.conflicts)} if self.ctx.conflicts else {}),
        }

    async def _run_step(self, step: Step) -> Any:
        payload = self._input(step)
        if step.target in self.editors:
            payload = {
                "assignment": payload,
                "workflow": self._for_editor(),
                "editing": (
                    "You are an editor of this running workflow. Only a workflow_add_step or "
                    "workflow_cancel_step call changes it; a step you describe in your answer "
                    "is not added. A step you add receives another step's results only where "
                    "its input names $<step>."
                    + (
                        f" At most {self.max_added_steps - self.added} more steps may be added."
                        if self.max_added_steps is not None
                        else ""
                    )
                ),
            }
        # A flow step's options select its configuration (an arena's contestants, ...).
        flows = {row["id"] for row in getattr(self.ctx.resolution, "flows", None) or ()}
        if step.options and step.target not in flows:
            raise FlowTargetUnknown(
                f"step {step.id!r}: options apply to a flow target, not {step.target!r}",
                target=step.target,
            )
        target = Flow(step.target, **step.options) if step.options else step.target
        failed_id = self.repaired_from.get(step.id, "")
        repairs_ref = (
            self.invocations.get(failed_id, "") or self.handles.get(failed_id, "")
            if failed_id
            else ""
        )
        call = self.ctx.call(
            target, payload, key=f"step:{step.id}", model=step.model, repairs=repairs_ref
        )
        if step.timeout_s > 0:
            # A tool call never becomes an assignment, so a deadline on it would
            # not cancel anything. Say so instead of storing a deadline nobody reads.
            if getattr(call, "kind", "") == "tool":
                raise FlowStall(
                    STALL_TIMEOUT_REQUIRES_TASK,
                    f"workflow step {step.id!r} sets timeout_s on tool {step.target!r}, "
                    "which has no assignment to cancel",
                    step=step.id,
                    observed={"target": step.target},
                )
            # The first acceptance stores this on the child. Replay reattaches that
            # child and does not write a new deadline over it.
            call.execution_deadline = (
                datetime.now(timezone.utc) + timedelta(seconds=step.timeout_s)
            ).isoformat()
        call.label = step.id
        call.workflow_step = {"run": self.ctx.run_id, "step": step.id}
        if self.folder:
            from clio_agent.gact.node_folders import step_folder  # noqa: PLC0415

            call.workflow_step["folder"] = step_folder(self.folder, step.id)
        if step.target in self.editors:
            call.editor = {"run": self.ctx.run_id, "step": step.id}
        self.invocations[step.id] = call.invocation
        await self._publish()
        return await call

    async def _settle(self, step_id: str, future: asyncio.Future[Any]) -> None:
        step = self.steps[step_id]
        try:
            result = future.result()
        except FlowCheckpointLimit:
            raise  # The run cannot record more work: it ends, it does not fail a step.
        except CallCancelled as outcome:
            # A deadline is the step's own limit, so the editors may repair it. A
            # cancellation that arrives sooner ends the run cancelled.
            if outcome.handle and await self.ctx.app.state.task_history.io.run(
                deadline_cancelled, self.ctx.app.state.task_history, outcome.handle
            ):
                self.status[step_id] = "failed"
                self.handles[step_id] = outcome.handle
                self.errors[step_id] = {**outcome.to_dict(), "stall": STALL_STEP_TIMEOUT}
                await self.ctx.record_event(
                    {
                        "event": "step_failed",
                        "step": step_id,
                        "stall": STALL_STEP_TIMEOUT,
                        "handle": outcome.handle,
                    }
                )
                await self._publish()
                await self._offer_stall(step_id, outcome)
                return
            # A cancelled task is not a failure an editor could repair: the step is
            # cancelled, its dependents are skipped, and the run ends cancelled.
            self.status[step_id] = "cancelled"
            self.handles[step_id] = outcome.handle
            self.cancelled.append(outcome)
            await self.ctx.record_event(
                {"event": "step_cancelled", "step": step_id, "handle": outcome.handle}
            )
            await self._publish()
            return
        except FlowOutcome as outcome:
            self.status[step_id] = "failed"
            self.handles[step_id] = outcome.handle
            self.errors[step_id] = outcome.to_dict()
            await self.ctx.record_event(
                {"event": "step_failed", "step": step_id, **outcome.to_dict()}
            )
            await self._publish()
            await self._offer_stall(step_id, outcome)
            return
        self.status[step_id] = "completed"
        self.results[step_id] = result
        self.handles[step_id] = getattr(result, "handle", "")
        await self._fold_state(record=False)
        await self.ctx.record_event(
            {"event": "step_completed", "step": step_id, "handle": self.handles[step_id]}
        )
        await self._settle_forks(step_id, result)
        if step.target in self.editors:
            await self._apply_edits(step_id, result)
        await self._publish()

    async def _settle_forks(self, step_id: str, result: Any) -> None:
        """Record the step's forks, which its wait covered; offer a failed one to the editors."""

        for number, row in enumerate(getattr(result, "forks", None) or [], 1):
            label = f"{step_id}~{number}"
            status = str(row.get("status") or ("failed" if row.get("error") else ""))
            self.forks[label] = {
                "fork_of": step_id,
                "handle": row.get("handle", ""),
                "status": status,
            }
            if status == "completed":
                self.results[label] = CallResult(
                    row.get("result"), handle=row.get("handle", ""), target=label, kind="agent"
                )
                await self.ctx.record_event(
                    {"event": "fork_completed", "step": label, "fork_of": step_id}
                )
                continue
            failure = CallFailed(
                f"fork {label!r} ended {status or 'without a result'}",
                handle=row.get("handle", ""),
                status=status,
                error=str(row.get("error") or ""),
            )
            self.errors[label] = failure.to_dict()
            await self.ctx.record_event(
                {"event": "fork_failed", "step": label, "fork_of": step_id, **failure.to_dict()}
            )
            await self._offer_stall(label, failure, target=self.steps[step_id].target)

    async def _offer_stall(self, step_id: str, outcome: FlowOutcome, *, target: str = "") -> None:
        """Offer a failed step (or fork) to the editors, who may add a repair step."""

        if not self.editors or self._rounds_spent():
            return
        for editor in sorted(self.editors):
            if self._rounds_spent():
                return
            failed = self._failed_assignment(step_id)
            stall = {
                "stall": self.errors.get(step_id, {}).get("stall") or "step_failed",
                "step": step_id,
                "target": target or (failed.target if failed is not None else ""),
                "error": outcome.to_dict(),
            }
            if failed is not None and failed.input is not None:
                stall["input"] = failed.input
            if failed is not None and failed.description:
                stall["description"] = failed.description
            payload = {
                "stall": stall,
                "workflow": self._for_editor(),
                "editing": "Propose a repair step with workflow_add_step, or none if it cannot be repaired.",
            }
            call = self.ctx.call(editor, payload, key=f"repair:{step_id}:{editor}")
            call.editor = {"run": self.ctx.run_id, "step": f"repair:{step_id}"}
            try:
                result = await call
            except FlowOutcome as failure:
                await self.ctx.record_event(
                    {
                        "event": "repair_failed",
                        "step": step_id,
                        "editor": editor,
                        **failure.to_dict(),
                    }
                )
                continue
            if await self._apply_edits(f"repair:{step_id}", result, repairing=step_id):
                return

    async def _apply_edits(self, origin: str, result: Any, *, repairing: str = "") -> bool:
        """Apply an editor's proposals within bounds; returns whether any applied."""

        proposals = [
            row
            for row in (result.outputs.get("tools_called") or [])
            if isinstance(row, dict) and str(row.get("tool") or row.get("name")) in _EDIT_TOOLS
        ]
        if not proposals:
            return False
        self.rounds += 1
        applied = False
        for index, row in enumerate(proposals):
            name = str(row.get("tool") or row.get("name"))
            args = row.get("args") or row.get("arguments") or {}
            if not isinstance(args, dict):
                continue
            if name == "workflow_cancel_step":
                applied |= await self._cancel(str(args.get("step_id", "")), origin)
                continue
            applied |= await self._add(args, origin, index, repairing=repairing)
        return applied

    async def _add(self, args: dict[str, Any], origin: str, index: int, *, repairing: str) -> bool:
        step_id = str(args.get("step_id") or args.get("id") or "")
        target = str(args.get("target") or "")
        # A repaired step never completes, so waiting on it means waiting on its repair.
        after = list(dict.fromkeys(self._stand_in(str(a)) for a in args.get("after") or ()))
        base = origin.removeprefix("repair:")
        # A step an editor adds exists only once that step has finished, so it follows
        # that step. A repair stands in for the failed step instead.
        if not repairing and base in self.steps and base not in after:
            after.append(base)
        elif not after and base in self.steps:
            after = [base]
        if repairing and repairing in after:
            after = [a for a in after if a != repairing]
        options = args.get("options") or None
        reason = ""
        # A fork counts as an added step against the same bound.
        if (
            self.max_added_steps is not None
            and self.added + len(self.forks) >= self.max_added_steps
        ):
            reason = "max_added_reached"
        elif self.allowed is not None and target not in self.allowed:
            reason = "target_not_allowed"
        elif step_id in self.steps:
            reason = "step_exists"
        else:
            try:
                proposed = Step(step_id, target, args.get("input"), after, options=options)
                Workflow(steps=[*self.steps.values(), proposed])
            except WorkflowError as exc:
                reason = f"invalid: {exc}"
        event = {
            "event": "step_proposed",
            "step": step_id,
            "target": target,
            "after": after,
            "by": origin,
        }
        if reason:
            await self.ctx.record_event({**event, "event": "step_rejected", "reason": reason})
            return False
        await self.ctx.record_event(event)
        if self.approve:
            self.awaiting[step_id] = {
                "id": step_id,
                "target": target,
                "after": after,
                "by": origin,
                "reason": str(args.get("reason") or ""),
            }
            await self._publish()
            approved = await self.ctx.ask(
                f"Add workflow step {step_id!r} ({target}) after {', '.join(after) or 'the start'}, "
                f"proposed by {origin}?",
                schema=bool,
                reason=str(args.get("reason") or ""),
                key=f"approve:{origin}:{index}:{step_id}",
            )
            self.awaiting.pop(step_id, None)
            if not approved:
                await self.ctx.record_event(
                    {**event, "event": "step_rejected", "reason": "not_approved"}
                )
                return False
        self.steps[step_id] = Step(
            step_id, target, args.get("input"), after, str(args.get("reason") or ""), options
        )
        self.status[step_id] = "pending"
        self.added += 1
        if repairing:
            # The repair stands in for the failed step: its dependents wait on the repair.
            for other_id, other in list(self.steps.items()):
                if repairing in other.after and self.status[other_id] == "pending":
                    self.steps[other_id] = Step(
                        other.id,
                        other.target,
                        other.input,
                        [step_id if a == repairing else a for a in other.after],
                        other.description,
                        other.options,
                        timeout_s=other.timeout_s,
                    )
            self.status[repairing] = "repaired"
            self.stand_ins[repairing] = step_id
            self.repaired_from[step_id] = repairing
        # `approved` records that the person was asked and said yes, so a client can show it.
        await self.ctx.record_event({**event, "event": "step_added", "approved": self.approve})
        return True

    async def _cancel(self, step_id: str, origin: str) -> bool:
        if self.status.get(step_id) != "pending":
            await self.ctx.record_event(
                {"event": "cancel_rejected", "step": step_id, "by": origin, "reason": "not_pending"}
            )
            return False
        self.status[step_id] = "cancelled"
        await self.ctx.record_event({"event": "step_cancelled", "step": step_id, "by": origin})
        await self._publish()
        return True
