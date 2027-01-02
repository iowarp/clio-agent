"""The runtime context a flow's ``forward(task, ctx)`` receives.

Every primitive is built on something the task layer already provides
(``docs/design/sdk/orchestration-semantics.md``):

=====================  ==================================================
``ctx.call``           ``Conversations.spawn`` for subagents, agents and flows;
                       the agent's own tool for a tool target
``ctx.start``          the same, returning the handle at acceptance
``ctx.gather``         concurrent calls, bounded, waited with ``TaskOperations.wait``
``ctx.as_completed``   each result as it settles, with no barrier
``ctx.ask``            a Question task
``ctx.step``           any other side effect, recorded in the run's checkpoint
``ctx.workspace``      the session's workspace folder
``ctx.depth``          how many flows this run is nested in
``ctx.react``          the agent's own ReAct program inside this assignment
=====================  ==================================================

Each primitive gets an invocation id derived from the run, the call site, a
digest of target and input, and an occurrence index, computed when the call is
made (in program order), so the task handle is deterministic and a replay after
a restart re-attaches instead of submitting twice.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from clio.external import ExternalAgent
from clio.flow import Flow
from clio.hooks.words import CallOrigin
from clio.peer import plugins_of
from clio_agent.flows.budget import FlowBudget
from clio_agent.flows.call_metadata import FlowCall, child_model
from clio_agent.flows.call_wait import CallWaiter, join_retirement
from clio_agent.flows.journal import FlowJournal, digest
from clio_agent.flows.outcomes import (
    STATUS_OUTCOMES,
    CallFailed,
    CallRefused,
    FlowCheckpointLimit,
    FlowLimitExceeded,
    FlowOutcome,
    FlowTargetUnknown,
    GatherFailed,
    TaskStateUncertain,
    run_ending,
)
from clio_agent.flows.stop import raise_if_stopped, stop_requested, stopped_ending
from clio_agent.flows.values import CallResult, FlowWorkspace, _as_prediction, _plain, render_input
from clio_agent.plugins.resolve import peer_targets, peers_of_several

_FLOWS_PACKAGE = str(Path(__file__).resolve().parent)


class FlowContext:
    """``ctx`` for one flow run inside an agent's assignment."""

    def __init__(
        self,
        *,
        app: Any,
        session_id: str,
        module: Any,
        flow: Flow,
        root_handle: str,
        run_invocation: str,
        task: Any,
        depth: int = 0,
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.app = app
        self.session_id = session_id
        self._caller: Any = None
        self.module = module
        self.flow = flow
        self.task = task
        self.kwargs = dict(kwargs or {})
        self.root_handle = root_handle
        self.run_invocation = run_invocation
        self._depth = depth
        #: The flow's own default model for its calls (``Flow.model``); empty: none.
        self.default_model = str(getattr(flow, "model", "") or "")
        self.limits = flow.limits()
        resolution = getattr(module, "resolution", None)
        self.resolution = resolution
        self.journal = FlowJournal(
            app,
            session_id=session_id,
            root_handle=root_handle,
            run_invocation=run_invocation,
            flow_id=flow.reference()["id"] or "react",
            declaration=self._declaration(),
            request=_plain(task),
            depth=depth,
            max_concurrency=self.limits["max_concurrency"],
        )
        self._opened = False
        self._open_lock = asyncio.Lock()
        self._occurrences: dict[str, int] = {}
        self._model_calls = 0
        self._budget = FlowBudget(app, self.journal, self.limits["budget_tokens"])
        concurrency = self.limits["max_concurrency"]
        self._slots = asyncio.Semaphore(concurrency if concurrency > 0 else 1_000_000)
        self.workflow_state: dict[str, Any] = {}
        self._state_sources: dict[str, str] = {}
        self._state_names: dict[str, str] = {}
        self.conflicts: list[dict[str, Any]] = []
        self.editor_tools: dict[str, Any] = {}

    # ------------------------------------------------------------ identity
    @property
    def caller(self) -> Any:
        """This assignment's task caller, made on first use (a plain ``react`` turn needs none)."""

        if self._caller is None and self.app is not None:
            self._caller = self.app.state.conversations.caller(self.session_id)
        return self._caller

    def _declaration(self) -> str:
        reference = self.flow.reference()
        resolution = self.resolution
        digest_of_code = getattr(resolution, "digest", "") if resolution is not None else ""
        return digest({"flow": reference, "resolution": digest_of_code})[:32]

    @property
    def depth(self) -> int:
        """How many flows this run is nested in (0 at the top)."""

        return self._depth

    @property
    def run_id(self) -> str:
        return self.journal.run_id

    @property
    def workspace(self) -> FlowWorkspace:
        root = None
        if self.app is not None:
            from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
                _runtime_workspace_catalog_cwd,
            )

            root = _runtime_workspace_catalog_cwd(self.app, session_id=self.session_id)
        return FlowWorkspace(root, app=self.app, session_id=self.session_id)

    def _site(self) -> str:
        frame = inspect.currentframe()
        try:
            while frame is not None:
                filename = frame.f_code.co_filename
                if not filename.startswith(_FLOWS_PACKAGE):
                    return f"{Path(filename).name}:{frame.f_lineno}"
                frame = frame.f_back
        finally:
            del frame
        return "unknown"

    def _invocation(self, kind: str, name: str, payload: Any, *, site: str = "") -> str:
        call_site = site or self._site()
        content = digest({"kind": kind, "target": name, "input": _plain(payload)})[:16]
        key = f"{call_site}|{content}"
        occurrence = self._occurrences.get(key, 0)
        self._occurrences[key] = occurrence + 1
        return f"{self.journal.run_id}:{kind}:{call_site}:{content}:{occurrence}"

    async def _ensure_open(self) -> None:
        if self._opened:
            return
        async with self._open_lock:
            if not self._opened:
                await self.journal.open()
                self._opened = True

    # ------------------------------------------------------------- targets
    def _resolve_target(self, target: Any) -> tuple[str, str, Any]:
        """``(kind, name, spec)`` for a call target; raises :class:`FlowTargetUnknown`."""

        if isinstance(target, Flow) or (isinstance(target, type) and issubclass(target, Flow)):
            flow = target if isinstance(target, Flow) else target()
            reference = flow.reference()
            if not reference["id"]:
                raise FlowTargetUnknown("a flow target needs an id")
            return "flow", reference["id"], reference
        peer_class = isinstance(target, type) and issubclass(target, ExternalAgent)
        name = target.subagent if peer_class else str(target or "").strip()
        if not name:
            raise FlowTargetUnknown("ctx.call needs a target")
        if name == "self" and not peer_class:
            return "agent", "self", None
        resolution = self.resolution
        if resolution is not None:
            peers = peer_targets(resolution)
            if peer_class:
                peers = [row for row in peers if row["peer_id"] == target.id]
                if len(peers) > 1:  # of two plugins: the class is of one of them
                    brings = plugins_of(target)
                    peers = [row for row in peers if row["plugin"] in brings]
                if len(peers) == 1:
                    return "subagent", peers[0]["id"], peers[0]
            elif peer := next((row for row in peers if row["id"] == name), None):
                return "subagent", name, peer
            elif several := peers_of_several(resolution, name):
                raise FlowTargetUnknown(several, target=name)
        if peer_class:
            raise FlowTargetUnknown(
                f"peer {target.id!r} is not a subagent of this agent's plugins", target=name
            )
        if resolution is not None:
            if any(row["id"] == name for row in resolution.subagents):
                return "subagent", name, None
            if any(row["id"] == name for row in resolution.flows):
                return "flow", name, {"id": name, "options": {}}
        tool = self._tool(name)
        if tool is not None:
            return "tool", tool.name, tool
        if "/" in name and self.app is not None:
            from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
            from clio_agent.plugins.service import AgentNotFound  # noqa: PLC0415

            try:
                plugin_service(self.app).lookup(name)
            except AgentNotFound as exc:
                raise FlowTargetUnknown(f"agent {name!r} is not installed", target=name) from exc
            return "agent", name, None
        if self.app is not None:
            from clio_agent.gact.plugin_authoring import refuse_untrusted_flow  # noqa: PLC0415

            refuse_untrusted_flow(self.app, name)  # an installed, untrusted flow: typed refusal
        raise FlowTargetUnknown(
            f"{name!r} is not a subagent, flow, tool or installed agent this agent can reach",
            target=name,
        )

    def _tool(self, name: str) -> Any:
        tools = getattr(self.module, "tools", None) or []
        if isinstance(tools, Mapping):
            tools = list(tools.values())
        wanted = {name, name.replace(".", "_")}
        if name in self.editor_tools:
            return self.editor_tools[name]
        return next((tool for tool in tools if getattr(tool, "name", "") in wanted), None)

    # ------------------------------------------------------------ primitives
    def call(
        self,
        target: Any,
        input: Any = None,  # noqa: A002 - the design's public parameter name
        *,
        evidence: list[str] | None = None,
        key: str = "",
        model: str = "",
        label: str = "",
        title: str = "",
        report_outcome: bool = False,
    ) -> FlowCall:
        """Run a subagent, agent, flow or tool and return its result (awaitable).

        ``evidence`` pins earlier task handles as the child's input evidence
        (``input_task_refs``); nothing else from this flow is passed implicitly.
        ``model`` names the model the child runs on (``account/model`` or a model
        id); empty uses the flow's own ``model`` default, then the child's
        preference, then this run's model. A model that cannot run the child is
        refused with ``model_requirement_unmet`` and the alternatives.
        ``key`` replaces the call site in the invocation id when the caller
        starts calls in an order replay may not repeat (the workflow flow keys each
        node's call by node id); keys must be unique within the run.
        ``label`` names the child in its conversation, permissions and work views;
        it does not replace the target or the durable invocation identity.
        """

        kind, name, spec = self._resolve_target(target)
        payload = self.task if input is None and kind != "tool" else input
        if kind == "subagent" and spec is not None:
            if isinstance(target, type) and issubclass(target, ExternalAgent):
                text, data = target.task_input(payload)
                payload = data if data is not None else text
            elif not isinstance(payload, str) and not (
                isinstance(payload, dict) and isinstance(payload.get("task"), str)
            ):
                raise CallRefused("A peer task needs text or a structured task", target=name)
        if kind in {"agent", "subagent", "flow"}:
            self._admit_model_call(kind, name)
        invocation = self._invocation(kind, name, payload, site=f"key={key}" if key else "")
        call = FlowCall(
            self,
            spec if kind == "tool" else target,
            kind,
            name,
            payload,
            invocation,
            evidence,
            model or self.default_model,
            label,
            title=title,
            report_outcome=report_outcome,
        )
        if kind == "flow":
            call.target = spec
        elif kind == "subagent" and spec is not None:
            call.peer_id = spec["peer_id"]
        return call

    def follow_up(
        self,
        handle: str,
        input: Any,  # noqa: A002 - matches ctx.call's public parameter name
        *,
        evidence: list[str] | None = None,
        key: str = "",
    ) -> FlowCall:
        """Send a follow-up turn to an existing child task by its handle (awaitable).

        Continues the same child task handle, conversation and model instead of
        spawning a new child, and returns a :class:`CallResult` like :meth:`call`.
        ``evidence`` optionally pins additional finished task handles for this turn.
        ``key`` replaces the call site in the durable invocation id, matching
        :meth:`call`. Raises a typed :class:`FlowOutcome` (such as
        :class:`CallCancelled` or :class:`CallRefused`) when the child cannot take
        another turn, never silently starting a new child.
        """

        target_handle = str(handle or "").strip()
        if not target_handle:
            raise CallRefused(
                "ctx.follow_up requires a child task handle",
                reason_code="invalid_handle",
            )
        self._admit_model_call("follow_up", target_handle)
        invocation = self._invocation(
            "follow_up", target_handle, input, site=f"key={key}" if key else ""
        )
        return FlowCall(
            self,
            target_handle,
            "follow_up",
            target_handle,
            input,
            invocation,
            evidence,
            follow_up_handle=target_handle,
        )

    async def start(
        self,
        target: Any,
        input: Any = None,  # noqa: A002 - the design's public parameter name
        *,
        evidence: list[str] | None = None,
        key: str = "",
        model: str = "",
        label: str = "",
        title: str = "",
        report_outcome: bool = False,
    ) -> str:
        """Like :meth:`call`, but return the task handle once it is accepted."""

        call = self.call(
            target,
            input,
            evidence=evidence,
            key=key,
            model=model,
            label=label,
            title=title,
            report_outcome=report_outcome,
        )
        if call.kind == "tool":
            raise CallRefused(
                "ctx.start needs a subagent, agent or flow, not a tool", target=call.name
            )
        await self._ensure_open()
        return await self._accept(call)

    async def gather(
        self,
        calls: Iterable[FlowCall | Any],
        *,
        limit: int | None = None,
        return_when: str = "all",
        return_exceptions: bool = False,
        merge_state: bool = True,
    ) -> list[Any]:
        """Run calls concurrently (at most ``limit`` at once) and return their results.

        ``return_when="all"`` waits for every call; ``"any"`` returns as soon as
        one settles, with ``None`` for the rest (which keep running). A failed
        member never cancels the others: with ``return_exceptions`` the typed
        outcome takes its place, otherwise :class:`GatherFailed` carries every
        member's outcome once all have settled. Successful results' typed
        ``workflow_state`` merges into ``ctx.workflow_state`` in call order, and a
        key two members set differently is recorded in ``ctx.conflicts``.
        ``merge_state=False`` skips that merge, for a flow that reads each
        member's ``workflow_state`` from its own result: members that each
        return the same key (one researcher's ``packet`` per call) are separate
        answers, not conflicting writes.
        """

        if return_when not in {"all", "any"}:
            raise ValueError("return_when must be all or any")
        items = [self._as_call(item) for item in calls]
        for index, item in enumerate(items):
            item.index, item.together = index, items[0].invocation
            item.gather_limit = max(limit or 0, 0)
        gate = asyncio.Semaphore(limit if limit and limit > 0 else max(1, len(items)))

        async def bounded(item: FlowCall) -> Any:
            async with gate:
                try:
                    return await item
                except FlowCheckpointLimit:
                    raise  # The run cannot record more work: it ends (D3).
                except FlowOutcome as outcome:
                    return outcome

        tasks = [asyncio.create_task(bounded(item)) for item in items]
        if return_when == "any" and tasks:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return [task.result() if task in done else None for task in tasks]
        tools = [task for item, task in zip(items, tasks, strict=True) if item.kind == "tool"]
        group = CallWaiter(asyncio.gather(*tasks), members=tasks, tools=tools)
        try:
            results = list(await group.wait())
        except asyncio.CancelledError:
            # Inspect cleanup errors here, not in the dispatch-failure handler:
            # a paused peer must stay open for resume. bounded returns typed
            # failures as values, which a cancelled gather otherwise discards.
            for member in group.retiring:
                if not member.cancelled() and isinstance(failure := member.result(), CallFailed):
                    raise failure from failure.__cause__
            raise
        except Exception:
            # A raw infrastructure exception can escape before ``gather`` has
            # received the accepted handles. Retire only this gather's calls.
            from clio_agent.flows.gather_cleanup import quiesce_gather  # noqa: PLC0415

            cleanup = asyncio.create_task(quiesce_gather(self, items, tasks))
            await join_retirement(cleanup)
            cleanup.result()
            raise
        if merge_state:
            await self.merge_results(results)
        if not return_exceptions and any(isinstance(r, FlowOutcome) for r in results):
            raise GatherFailed(
                f"{sum(isinstance(r, FlowOutcome) for r in results)} of {len(results)} gathered "
                "calls did not succeed",
                results,
            )
        return results

    async def as_completed(
        self, calls: Iterable[FlowCall | Any], *, limit: int | None = None
    ) -> AsyncIterator[Any]:
        """Yield each call's result (or its typed outcome) as it settles, with no barrier.

        Each yielded value has ``index`` set to the call's position.
        """

        items = [self._as_call(item) for item in calls]
        for item in items:
            item.together, item.gather_limit = items[0].invocation, max(limit or 0, 0)
        gate = asyncio.Semaphore(limit if limit and limit > 0 else max(1, len(items)))

        async def bounded(position: int, item: FlowCall) -> Any:
            async with gate:
                try:
                    value = await item
                except FlowCheckpointLimit:
                    raise
                except FlowOutcome as outcome:
                    outcome.details["index"] = position
                    return outcome
                value.index = position
                return value

        pending = [asyncio.ensure_future(bounded(i, item)) for i, item in enumerate(items)]
        for finished in asyncio.as_completed(pending):
            yield await finished

    async def ask(
        self,
        question: str,
        schema: Any = str,
        *,
        options: list[str] | None = None,
        reason: str = "",
        key: str = "",
    ) -> Any:
        """Ask the human through a Question task and resume on the answer.

        ``schema=bool`` asks a yes/no choice and returns a bool; ``options``
        asks a choice and returns the chosen option; otherwise the free-text
        answer is returned.
        """

        await self._ensure_open()
        choices = ["Yes", "No"] if schema is bool else list(options or [])
        invocation = self._invocation(
            "ask",
            question,
            {"choices": choices, "schema": str(schema)},
            site=f"key={key}" if key else "",
        )
        row = self.journal.call(invocation)
        if row is None:
            handle = await self.app.state.task_history.io.run(
                self._post_question, invocation, question, choices, reason
            )
            await self.journal.record_call(
                invocation,
                {"kind": "ask", "target": question, "handle": handle, "status": "accepted"},
            )
        else:
            handle = row["handle"]
        value = await self._wait(handle, invocation, kind="ask", name=question)
        reply = value.outputs
        selected = list(reply.get("selected_options") or [])
        answer = str(reply.get("answer") or (selected[0] if selected else ""))
        if schema is bool:
            return answer.strip().lower() in {"yes", "true", "approve", "approved", "y"}
        return answer

    def _post_question(
        self, invocation: str, question: str, choices: list[str], reason: str
    ) -> str:
        import hashlib  # noqa: PLC0415

        from clio_agent.arc.task_types import QuestionDefinition, TaskOwner  # noqa: PLC0415

        history = self.app.state.task_history
        caller = self.caller
        handle = (
            "task_"
            + hashlib.sha256((caller.session_id + "\0question\0" + invocation).encode()).hexdigest()
        )
        with history.serialized():
            if history.task_snapshot(handle) is not None:
                return handle
            owner = history.task_snapshot(self.root_handle)
            if owner is None:
                raise CallRefused("the flow's owning assignment is unavailable")
            self.app.state.conversations.require_admission(owner)
            definition = QuestionDefinition.model_validate(
                {
                    "prompt": question,
                    "kind": "choice" if choices else "freeform",
                    "options": [{"label": c, "value": c.lower()} for c in choices],
                    "allow_freeform": not choices,
                    "source": "flow",
                    "metadata": {
                        "flow_run": self.journal.run_id,
                        **({"reason": reason} if reason else {}),
                    },
                }
            )
            current = self.app.state.questions.create(
                TaskOwner(
                    human_id=caller.human_id,
                    session_id=caller.session_id,
                    assignment_id=owner.handle,
                    parent_handle=owner.handle,
                ),
                definition,
                invocation_id=invocation,
                handle=handle,
            )
            return current.handle

    async def step(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a side effect once and record its result; a replay returns the record."""

        from clio_agent.flows.call_metadata import run_tracked_step  # noqa: PLC0415

        await self._ensure_open()
        name = str(getattr(fn, "__qualname__", None) or getattr(fn, "__name__", repr(fn)))
        invocation = self._invocation(
            "step", name, {"args": _plain(args), "kwargs": _plain(kwargs)}
        )
        row = self.journal.step(invocation)
        if row is not None:
            return row.get("result")
        await raise_if_stopped(self.app, self.root_handle, name)
        result, started_at, completed_at, usage = await run_tracked_step(fn, args, kwargs)
        step_row: dict[str, Any] = {
            "name": name,
            "result": _plain(result),
            "started_at": started_at,
            "completed_at": completed_at,
        }
        if (
            isinstance(getattr(fn, "__self__", None), FlowWorkspace)
            and args
            and isinstance(args[0], str)
        ):
            step_row["relative_path"] = args[0]
        if usage:
            step_row["usage"] = usage
        await self.journal.record_step(invocation, step_row)
        return result

    async def stop_requested(self) -> bool:
        """Whether this run was asked to stop (``flows/stop.py``)."""
        return await stop_requested(self.app, self.root_handle)

    async def permission_receipts(self, *, refresh: bool = False) -> dict[str, Any]:
        """Snapshot attributable tool-permission history for this run and its children.

        Each call is checkpointed: replay sees the same evidence for that point
        in the flow, while a later call may observe new decisions. The receipts
        omit request arguments and describe history, never current authority.
        Legacy events without confirmed assignment attribution are excluded.
        ``refresh=True`` explicitly observes current durable history and pins a
        content-versioned snapshot. Use that at a new review boundary after
        reattaching earlier calls, not to change an accepted call's original input.
        """
        from clio_agent.flows.permission_evidence import permission_receipts  # noqa: PLC0415

        return await permission_receipts(self, refresh=refresh)

    async def tool_results(self, handle: str) -> list[dict[str, Any]]:
        """Read pinned terminal tool results from this flow's confirmed child subtree."""
        from clio_agent.flows.tool_evidence import tool_results  # noqa: PLC0415

        return await tool_results(self, handle)

    async def react(self, task: Any) -> Any:
        """Run the agent's own ReAct program on ``task`` inside this assignment."""

        self._admit_model_call("react", "react")
        kwargs = dict(self.kwargs)
        kwargs["question"] = render_input(task)
        program = self.module.program
        context = contextvars.copy_context()
        return await asyncio.to_thread(context.run, lambda: program(**kwargs))

    async def publish(self, view: dict[str, Any]) -> None:
        """Replace the run's live view, which the flow run view draws (the workflow's steps).

        The view lives in the run's checkpoint and is overwritten on each publish,
        so it never counts toward the checkpoint limit and replays converge on it.
        """

        await self._ensure_open()
        await self.journal.publish(_plain(view))

    async def record_event(self, event: dict[str, Any]) -> None:
        """Record a run event (a workflow edit, a stall) in the checkpoint, once.

        Events are keyed like calls, so a replay that re-runs ``forward`` does
        not record them twice.
        """

        await self._ensure_open()
        key = self._invocation("event", str(event.get("event", "")), event, site="events")
        await self.journal.record_event(key, _plain(event))

    def _as_call(self, item: Any) -> FlowCall:
        if isinstance(item, FlowCall):
            return item
        if inspect.isawaitable(item):
            raise TypeError("ctx.gather takes ctx.call(...) objects, not other awaitables")
        raise TypeError(f"ctx.gather cannot run {item!r}")

    def _admit_model_call(self, kind: str, name: str) -> None:
        limit = self.limits["max_model_calls"]
        self._model_calls += 1
        if limit and self._model_calls > limit:
            raise FlowLimitExceeded(
                f"flow {self.journal.flow_id} reached its limit of {limit} model calls",
                limit="max_model_calls",
                target=name,
            )
        if kind == "flow":
            max_depth = self.limits["max_depth"]
            if max_depth and self._depth + 1 > max_depth:
                raise FlowLimitExceeded(
                    f"flow {name} would run at depth {self._depth + 1}, above {max_depth}",
                    limit="max_depth",
                    target=name,
                )

    async def _execute(self, call: FlowCall) -> CallResult:
        await self._ensure_open()
        async with self._slots:
            if call.kind == "tool":
                return await self._run_tool(call)
            if call.kind == "follow_up":
                from clio_agent.flows.follow_up import accept_follow_up  # noqa: PLC0415

                handle, turn, target_name, child_kind = await accept_follow_up(self, call)
                return await self._wait(
                    handle,
                    call.invocation,
                    kind=child_kind,
                    name=target_name,
                    turn=turn,
                    follow_up=True,
                )
            handle = await self._accept(call)
            result = await self._wait(
                handle, call.invocation, kind=call.kind, name=call.name, turn=1, follow_up=False
            )
            if (
                call.peer_id
                and isinstance(call.target, type)
                and issubclass(call.target, ExternalAgent)
            ):
                result.load_report(call.target)
            return result

    async def _accept(self, call: FlowCall) -> str:
        from clio_agent.flows.dispatch import accept_call  # noqa: PLC0415

        return await accept_call(self, call)

    def _collect(self, handle: str) -> None:
        """Retire the collected result and any waits superseded by task completion.

        The result reaches the model only through the flow's own return, so the
        notice must not also wake this session (``session.mail.withdrawn`` records
        it, as for an unsubscribed result). A notice already committed to a model
        iteration stays as it is. A flow can also collect a yield or replay an
        earlier turn of a reopened child, so only a terminal task ends its waits.
        """

        from clio_agent.gact.child_wait_notice import is_waiting_notice  # noqa: PLC0415

        history = self.app.state.task_history
        with history.serialized():
            task = history.task_snapshot(handle)
            terminal = task is not None and task.terminal_at is not None
            for item in history.pending_mail(self.session_id):
                if item.handle != handle:
                    continue
                if item.kind in {"task_result", "question_answer"} or (
                    terminal and is_waiting_notice(item.kind, item.episode)
                ):
                    try:
                        history.withdraw_mail(self.session_id, item.id)
                    except (KeyError, ValueError):
                        continue

    async def _wait(
        self,
        handle: str,
        invocation: str,
        *,
        kind: str,
        name: str,
        turn: int = 1,
        follow_up: bool = False,
    ) -> CallResult:
        from clio_agent.flows.follow_up import read_settled_turn  # noqa: PLC0415

        settled = await self.app.state.task_history.io.run(read_settled_turn, self, handle, turn)
        forks: list[Any] = []
        completed_at = ""
        if settled is not None:
            outcome = settled
            completed_at = str(settled.get("completed_at") or "")
            if settled.get("status") != "task_state_uncertain":
                await self.app.state.task_history.io.run(self._collect, handle)
        else:
            waited = await self.app.state.task_operations.wait(
                self.caller, handle, "all", settle_awaiting_input=True
            )
            if not waited.get("unfinished"):
                await self.app.state.task_history.io.run(self._collect, handle)
            outcome = (waited.get("outcomes") or [{}])[0]
            if waited.get("unfinished") and waited.get("interrupted") == "stopped":
                # This run's own turn is being retired (server shutdown, a pause), not
                # cancelled: the member keeps running and nothing is known about it. The call
                # stays open in the journal, so the resumed run waits on the same handle.
                raise asyncio.CancelledError(f"the run stopped waiting for {kind} {name!r}")
            if waited.get("unfinished"):
                await self._settle(
                    invocation,
                    "task_state_uncertain",
                    handle=handle,
                    turn=turn,
                    follow_up=follow_up,
                )
                raise TaskStateUncertain(
                    f"the state of {kind} {name!r} cannot be confirmed", handle=handle
                )
            forks = [row for row in (waited.get("outcomes") or [])[1:] if row.get("fork_of")]
        status = str(outcome.get("status") or "")
        if outcome.get("error"):
            await self._settle(
                invocation,
                "task_unavailable",
                handle=handle,
                turn=turn,
                follow_up=follow_up,
            )
            raise CallFailed(
                f"{kind} {name!r}: {outcome['error']}", handle=handle, error=outcome["error"]
            )
        if status != "completed":
            await self._settle(
                invocation,
                status or "unknown",
                outcome="failed" if status == "failed" else "",
                reason=str(outcome.get("reason") or ""),
                handle=handle,
                turn=turn,
                follow_up=follow_up,
                completed_at=completed_at,
            )
            exception = STATUS_OUTCOMES.get(status, CallFailed)
            raise exception(
                f"{kind} {name!r} ended {status or 'without a status'}"
                + (f": {outcome.get('reason')}" if outcome.get("reason") else ""),
                handle=handle,
                status=status,
                result=outcome.get("result"),
            )
        value = outcome.get("result")
        if outcome.get("next_cursor") or outcome.get("result_file"):
            value = await self.app.state.task_history.io.run(self._full_result, handle, turn)
        member_outcome = (
            str(value.get("outcome") or "").strip()
            if isinstance(value, Mapping)
            and str(value.get("outcome") or "").strip() in {"done", "blocked", "partial", "failed"}
            else ""
        )
        await self._settle(
            invocation,
            "completed",
            outcome=member_outcome,
            handle=handle,
            turn=turn,
            follow_up=follow_up,
            completed_at=completed_at,
        )
        model = await self.app.state.task_history.io.run(child_model, self.app, handle)
        return CallResult(value, handle=handle, target=name, kind=kind, model=model, forks=forks)

    def _full_result(self, handle: str, turn: int = 1) -> Any:
        """A paged or file-saved result's whole content (the wait authorized reading it)."""

        from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

        history = self.app.state.task_history
        with history.serialized():
            task = history.task_snapshot(handle)
            if task is None:
                return None
            if task.kind in {"Session", "Subagent"} and task.details is not None:
                details = AssignmentDetails.model_validate(history.read_content(task.details))
                for entry in details.turns:
                    if entry.turn == turn and entry.result is not None:
                        return history.read_content(entry.result)
            return history.read_content(task.result) if task.result else None

    async def _settle(
        self,
        invocation: str,
        status: str,
        *,
        outcome: str = "",
        reason: str = "",
        handle: str = "",
        turn: int = 1,
        follow_up: bool = False,
        completed_at: str = "",
    ) -> None:
        if follow_up:
            from clio_agent.gact.native_work import now  # noqa: PLC0415

            row = self.journal.call(invocation)
            if row is not None and (
                row.get("status") == status
                and (not outcome or row.get("outcome") == outcome)
                and (not reason or row.get("reason") == reason)
            ):
                return
            await self.journal.record_follow_up(
                handle or str((row or {}).get("handle") or ""),
                invocation,
                turn=turn,
                status=status,
                outcome=outcome,
                reason=reason,
                completed_at=completed_at or now(),
            )
            return
        row = self.journal.call(invocation)
        if row is None:
            return
        if row.get("turns"):
            # Later follow-up turns already own the row's latest status; only sync turn 1.
            turns = row["turns"]
            if (
                isinstance(turns, list)
                and turns
                and isinstance(turns[0], dict)
                and turns[0].get("invocation") == invocation
                and (
                    turns[0].get("status") != status
                    or (outcome and turns[0].get("outcome") != outcome)
                    or (reason and turns[0].get("reason") != reason)
                )
            ):
                first = {**turns[0], "status": status}
                if outcome:
                    first["outcome"] = outcome
                if reason:
                    first["reason"] = reason
                await self.journal.record_call(invocation, {**row, "turns": [first, *turns[1:]]})
            return
        if (
            row.get("status") != status
            or (outcome and row.get("outcome") != outcome)
            or (reason and row.get("reason") != reason)
        ):
            updated = {**row, "status": status}
            if outcome:
                updated["outcome"] = outcome
            if reason:
                updated["reason"] = reason
            await self.journal.record_call(invocation, updated)

    async def _run_tool(self, call: FlowCall) -> CallResult:
        recorded = self.journal.step(call.invocation)
        if recorded is not None:
            return CallResult(recorded.get("result"), target=call.name, kind="tool")
        tool = call.target
        arguments = call.input if isinstance(call.input, Mapping) else {}
        if call.input is not None and not isinstance(call.input, Mapping):
            raise CallRefused(f"tool {call.name!r} takes a mapping of arguments", target=call.name)
        from clio_agent.gact.runtime.gated_tool import call_gated  # noqa: PLC0415
        from clio_agent.gact.tool_observer import _OBSERVER_CALL_IDS  # noqa: PLC0415
        from clio_agent.tools.result_errors import (  # noqa: PLC0415
            declared_failure,
            observed_value,
        )
        from clio_agent.tools.tool_hooks import CALL_ORIGIN  # noqa: PLC0415

        context = contextvars.copy_context()
        context.run(_OBSERVER_CALL_IDS.set, call.invocation)
        context.run(CALL_ORIGIN.set, CallOrigin.flow)
        try:
            # On a thread: a hook or a permission may ask the person.
            result = await asyncio.to_thread(
                context.run,
                lambda: call_gated(tool, call.name, arguments, passes=(FlowOutcome,)),
            )
        except FlowOutcome:
            raise
        except Exception as exc:  # noqa: BLE001 - a tool error is the flow's typed outcome
            raise CallFailed(f"tool {call.name!r} failed: {exc}", error=type(exc).__name__) from exc
        # The call's own verdict, as the react loop reads it: a native ToolFailure or an
        # MCP isError fails the call, and the flow sees the tool's own text.
        failure = type(result).__name__ if declared_failure(result) else ""
        result = observed_value(result)
        if failure:
            text = result if isinstance(result, str) else json.dumps(result, default=str)
            raise CallFailed(
                f"tool {call.name!r} failed: {text}",
                error=failure,
                result=_plain(result),
            )
        if isinstance(result, Mapping) and result.get("accepted") and result.get("handle"):
            return await self._wait(
                str(result["handle"]), call.invocation, kind="tool", name=call.name
            )
        await self.journal.record_step(
            call.invocation, {"name": call.name, "result": _plain(result)}
        )
        return CallResult(result, target=call.name, kind="tool")

    async def merge_results(self, results: list[Any]) -> None:
        """Merge successful members' ``workflow_state`` in call order; record replacements."""

        for position, value in enumerate(results):
            if not isinstance(value, CallResult):
                continue
            step_name = str(value.target or "")
            for key, section in value.workflow_state.items():
                if key in self.workflow_state and self.workflow_state[key] != section:
                    earlier_step = self._state_names.get(key, "")
                    conflict: dict[str, Any] = {
                        "key": key,
                        "earlier": self._state_sources.get(key, ""),
                        "later": value.handle,
                        "index": position,
                        "earlier_value": self.workflow_state[key],
                        "later_value": section,
                    }
                    if earlier_step:
                        conflict["earlier_step"] = earlier_step
                    if step_name:
                        conflict["later_step"] = step_name
                    self.conflicts.append(conflict)
                    await self.record_event({"event": "workflow_state_conflict", **conflict})
                self.workflow_state[key] = section
                self._state_sources[key] = value.handle
                self._state_names[key] = step_name

    # ------------------------------------------------------------------ run
    async def _finish_failure(self, error: Exception) -> None:
        """Record the original failure or the stop that caused it."""
        ending = await stopped_ending(self.app, self.root_handle, run_ending(error))
        await self.journal.finish(*ending)

    async def run(self) -> Any:
        """Run the flow's ``forward`` and record how the run ended."""

        try:
            value = await self.flow.forward(self.task, self)
        except Exception as error:
            if self._opened:
                # A concurrent Stop must not leave the last durable checkpoint running.
                recording = asyncio.create_task(self._finish_failure(error))
                await join_retirement(recording)
                try:
                    recording.result()
                except Exception as persistence_error:
                    raise ExceptionGroup(
                        "Flow failed and its terminal checkpoint could not be confirmed",
                        [error, persistence_error],
                    ) from None
            raise
        if self._opened:
            await self.journal.finish("completed", _plain(value))
        return _as_prediction(value)


__all__ = [
    "CallResult",
    "FlowCall",
    "FlowContext",
    "FlowWorkspace",
    "render_input",
]
