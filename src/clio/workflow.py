"""Workflows as data, run by the ``workflow`` flow from ``core``.

A workflow is a set of steps, each naming a target (a subagent, an installed agent,
a flow or a tool), its input and the steps it waits on. Every step whose
dependencies are met starts as a task, as soon as its own inputs finish::

    workflow = Workflow(steps=[
        Step("survey", "literature-search", input="$task"),
        Step("design", "setup-tosca", input="Design from $survey", after=["survey"]),
        Step("review", "process-reviewer", input="Review $design", after=["design"]),
    ])

Inputs are data: ``"$task"`` is the workflow's task. A value that is only
``"$<step>"`` is that finished step's final answer; inside text ``$<step>`` is its
whole public response and its ``workflow_state``; ``"$<step>.workflow_state"`` is
the typed state. References work in text or inside a mapping or list. ``after``
only orders execution and passes no data: a step receives what its input names. A
step with no input receives the task and its description.

A script's step may target an :class:`~clio.Agent` class it defines;
``ClioClient.run_workflow`` sends that agent to the server and names it there::

    Step("draft", Writer, input="Write the notes from $survey", after=["survey"])
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from clio.agent import Agent

_STEP_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class WorkflowError(ValueError):
    """A workflow that cannot run: duplicate or malformed ids, unknown dependencies, a cycle."""


def _timeout(value: Any, step_id: str) -> float:
    if value in (None, ""):
        return 0.0
    if type(value) is bool or not isinstance(value, (int, float)) or value < 0:
        raise WorkflowError(f"step {step_id!r}: timeout_s must be a number >= 0, got {value!r}")
    return float(value)


@dataclass(frozen=True)
class Step:
    """One step of a workflow."""

    id: str
    #: A subagent, installed agent, flow or tool by name, or a script's ``Agent`` class.
    target: str | type[Agent]
    input: Any = None
    after: tuple[str, ...] = ()
    description: str = ""
    #: Options for a flow target, e.g. an arena's ``contestants`` or a council's ``members``.
    options: dict[str, Any] = field(default_factory=dict, hash=False)
    #: The model the step's child runs on (``account/model`` or a model id); empty
    #: leaves it to the child's preference, then the run's model.
    model: str = ""
    #: Seconds until the child is cancelled. Zero means no deadline.
    timeout_s: float = 0.0

    def __init__(
        self,
        id: str,  # noqa: A002 - the design's public field name
        target: str | type[Agent],
        input: Any = None,  # noqa: A002
        after: list[str] | tuple[str, ...] = (),
        description: str = "",
        options: dict[str, Any] | None = None,
        model: str = "",
        *,
        timeout_s: Any = 0,
    ) -> None:
        if options is not None and not isinstance(options, dict):
            raise WorkflowError(f"step {id!r}: options must be an object, got {options!r}")
        step_id = str(id)
        object.__setattr__(self, "id", step_id)
        object.__setattr__(self, "target", target if isinstance(target, type) else str(target))
        object.__setattr__(self, "input", input)
        object.__setattr__(self, "after", tuple(str(a) for a in after))
        object.__setattr__(self, "description", str(description))
        object.__setattr__(self, "options", dict(options or {}))
        object.__setattr__(self, "model", str(model or "").strip())
        object.__setattr__(self, "timeout_s", _timeout(timeout_s, step_id))

    def to_dict(self) -> dict[str, Any]:
        if isinstance(self.target, type):
            raise WorkflowError(
                f"step {self.id!r} targets the class {self.target.__name__}: run the workflow "
                "with ClioClient.run_workflow, which sends the agent to the server first"
            )
        data: dict[str, Any] = {"id": self.id, "target": self.target, "after": list(self.after)}
        if self.input is not None:
            data["input"] = self.input
        if self.description:
            data["description"] = self.description
        if self.options:
            data["options"] = dict(self.options)
        if self.model:
            data["model"] = self.model
        if self.timeout_s:
            data["timeout_s"] = self.timeout_s
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Step:
        if not isinstance(data, dict):
            raise WorkflowError(f"a workflow step must be an object, got {data!r}")
        return cls(
            id=data.get("id", ""),
            target=data.get("target", ""),
            input=data.get("input"),
            after=data.get("after") or (),
            description=data.get("description", ""),
            options=data.get("options"),
            model=data.get("model") or "",
            timeout_s=data.get("timeout_s", 0),
        )


def _concurrency(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise WorkflowError(f"max_concurrency must be an integer >= 0, got {value!r}")
    return value


@dataclass
class Workflow:
    """An ordered set of steps; validated on construction."""

    steps: list[Step] = field(default_factory=list)
    #: How many of this workflow's steps may be in flight. Zero means no step cap.
    max_concurrency: int = 0

    def __post_init__(self) -> None:
        self.max_concurrency = _concurrency(self.max_concurrency)
        self.steps = [n if isinstance(n, Step) else Step.from_dict(n) for n in self.steps]
        validate_steps(self.steps)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"steps": [step.to_dict() for step in self.steps]}
        if self.max_concurrency:
            data["max_concurrency"] = self.max_concurrency
        return data

    @classmethod
    def from_dict(cls, data: Any) -> Workflow:
        if isinstance(data, Workflow):
            return data
        if isinstance(data, list):
            data = {"steps": data}
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            raise WorkflowError("a workflow is {'steps': [...]}")
        return cls(
            steps=[Step.from_dict(row) for row in data["steps"]],
            max_concurrency=data.get("max_concurrency", 0),
        )


def validate_steps(steps: list[Step]) -> None:
    """Raise :class:`WorkflowError` naming the first problem."""

    seen: set[str] = set()
    for step in steps:
        if not _STEP_ID.match(step.id):
            raise WorkflowError(f"step id {step.id!r} must be lowercase letters, digits, - or _")
        if step.id in seen or step.id == "task":
            raise WorkflowError(f"step id {step.id!r} is used twice or reserved")
        if isinstance(step.target, type):
            if not issubclass(step.target, Agent):
                raise WorkflowError(f"step {step.id!r}: a class target must be an Agent")
        elif not step.target.strip():
            raise WorkflowError(f"step {step.id!r} has no target")
        seen.add(step.id)
    for step in steps:
        for dependency in step.after:
            if dependency not in seen:
                raise WorkflowError(f"step {step.id!r} waits on unknown step {dependency!r}")
    order = {step.id: step.after for step in steps}
    state: dict[str, int] = {}

    def visit(step_id: str, path: tuple[str, ...]) -> None:
        if state.get(step_id) == 2:
            return
        if state.get(step_id) == 1:
            raise WorkflowError("workflow has a dependency cycle: " + " -> ".join((*path, step_id)))
        state[step_id] = 1
        for dependency in order[step_id]:
            visit(dependency, (*path, step_id))
        state[step_id] = 2

    for step in steps:
        visit(step.id, ())


__all__ = ["Step", "Workflow", "WorkflowError", "validate_steps"]
