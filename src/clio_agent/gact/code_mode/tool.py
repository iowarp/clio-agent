"""The ``run_code`` tool: run a Python script that calls the agent's tools.

The script runs in the scope's kernel (:mod:`.kernels`) with ``tools`` bound to stubs
of the agent's tools (:mod:`.stubs`); its tool calls go through :mod:`.dispatch`. The
model sees only what the script prints, its error, and the value of a final
expression, bounded like every result (the room one result has in the model's context
window, :mod:`clio_agent.tools.result_room`; the rest is saved to a file), plus how many
tool calls it made.

Running a script is one non-read call, approved before it runs with the code shown
(``run_code`` asks the permission gate itself, as native tools that act do). Its nested
calls are decided by the gate under the script's grant (:mod:`.grants`). In plan mode
and Deep research mode it runs only where the sandbox enforces the write fence, in a kernel
that may write only the session's scratch folder and temp (its nested calls still meet the
mode's ACL), else it refuses with ``code_plan_mode_unconfined``.

Nothing bounds a script's time or its number of calls: it ends when it finishes or when
the agent or the person cancels it (taskable run_code CT3; CLIO is a human-observed
agent, so stopping work is the person's decision). A cancelled script stops its kernel,
and the next script starts a fresh one.
"""

from __future__ import annotations

import contextvars
import functools
import os
import queue
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio_agent import conf
from clio_agent.runtime import net_refusals, trace
from clio_agent.runtime.commitment_activity import note_progress
from clio_agent.tools.tool_observation import RefusedCallError

__all__ = [
    "CODE_PLAN_MODE_UNCONFINED",
    "CODE_SCRIPT_DENIED",
    "CODE_SCRIPT_NOT_ALLOWED",
    "build_run_code_tool",
    "finalize_run_code",
    "poll_s",
    "run_code_unavailable",
    "run_script",
]

#: Typed refusal: plan or Deep research mode, and the sandbox does not enforce the write fence.
CODE_PLAN_MODE_UNCONFINED = "code_plan_mode_unconfined"
#: The session modes whose scripts run read-only (``architect`` is the person's Deep research).
_READ_ONLY_SCRIPT_MODES = {"plan": "Plan", "architect": "Deep research"}
#: Typed refusal: the gate denied the script with its own reason (a deny policy, the plan
#: ACL, a read-only session), which the model is given.
CODE_SCRIPT_DENIED = "code_script_denied"
#: Typed refusal: the gate did not allow the script and gave no reason (the person
#: declined it, or a rule denies run_code).
CODE_SCRIPT_NOT_ALLOWED = "code_script_not_allowed"
_DESCRIPTION = (
    "Run Python in a persistent kernel that can call your tools: `await "
    "tools.<group>.<tool>(arg=...)` returns the tool's structured result (a dict, list or "
    "text), and `asyncio.gather` runs calls at once. Use it when a task needs many calls "
    "whose results you filter, join or count (paging through a listing, reading many "
    "files, querying several servers) and print only what matters: you see the printed "
    "output, the value of a final expression and the call count, not the tools' results. "
    "The kernel is ordinary Python that can read your workspace, so a script can also open "
    "and parse many files itself (pathlib, ast, json, csv) in one process. "
    "One call or a short dependent chain is cheaper as direct calls. Its imports, functions "
    "and variables persist into the next script, so define a helper once and send only what "
    "is new; tasks it started stop when it ends. `tools.search('words')` "
    "finds tools; `help(tools.<group>.<tool>)` shows arguments; a failed call raises "
    "ToolError; call a tool it finds with `await tools.call(name, arg=...)`. The script is "
    "approved before it runs."
)


def poll_s() -> float:
    """Seconds between checks for cancellation while a script runs.

    Raises:
        ValueError: The configured interval is not positive.
    """
    value = conf.resolve("code.poll_s", env="CLIO_CODE_POLL_S", default=0.25, cast=conf.as_float)
    if not value > 0:
        raise ValueError(f"code.poll_s must be positive, not {value}")
    return value


class CodeError(RuntimeError):
    """``run_code`` could not run the script; ``reason`` is typed."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def _approve(app: Any, code: str) -> str:
    """Ask for the script; return the person's comment on their Allow (``""`` without one)."""
    from clio_agent.gact.permission_gate import _invoke_permission_gate  # noqa: PLC0415

    gate = getattr(app.state, "pending_permission_gate", None) or app.state.make_permission_gate()
    first = next((line.strip() for line in code.splitlines() if line.strip()), "")
    count = len(code.splitlines())
    summary = f"Run a Python script ({count} line{'' if count == 1 else 's'}): {first}"[:500]
    context = {"kind": "native", "summary": summary}
    # A hook on ``run_python`` changed the script before this call began, if it does: the
    # question here is about exactly this one.
    decision = _invoke_permission_gate(
        gate, "run_python", {"code": code}, context, changeable=False
    )
    if decision == "allow":
        return decision.note
    if decision.outcome == "cancelled":
        # Stopped while the approval waited: nobody refused the script.
        from clio_agent.tools.foreground_cancellation import (  # noqa: PLC0415
            _tool_cancellation_error,
        )

        raise _tool_cancellation_error(
            "run_python",
            "permission_wait",
            before_approval="the script did not run",
        )
    # The gate's own reason when it gave one (a deny policy, the plan ACL, a read-only
    # session's ACL), as the execution boundary gives it for any other tool.
    deny_message = decision.message
    reason = CODE_SCRIPT_DENIED if deny_message else CODE_SCRIPT_NOT_ALLOWED
    trace.event("CODE", "run_python refused reason=%s", reason)
    # Refused, not failed: recorded as denied like any tool the gate refuses.
    raise RefusedCallError(
        f"{deny_message} The script did not run ({reason})."
        if deny_message
        else "The script did not run: it was not approved, or a permission rule denies "
        f"run_python ({reason})."
    )


def run_code_unavailable(app: Any, session_id: str) -> str:
    """Why ``run_code`` cannot run a script in this session now (``""`` when it can):
    :data:`CODE_PLAN_MODE_UNCONFINED` in plan or Deep research mode on a host whose sandbox
    does not enforce the write fence. The tool settings then offer ``code`` tools directly."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(session_id) if sessions is not None and session_id else None
    if _session_mode(session) not in _READ_ONLY_SCRIPT_MODES or sandbox.fence_enforced():
        return ""
    return CODE_PLAN_MODE_UNCONFINED


def _session_mode(session: Any) -> str:
    return str(getattr(session, "mode", "") or "")


def _plan_mode_refusal(app: Any, session_id: str) -> bool:
    """Whether the session is in a read-only mode (the script then runs read-only); refuses
    when that mode has no enforced fence."""
    session = app.state.sessions.get(session_id)
    if run_code_unavailable(app, session_id):
        raise CodeError(
            f"run_code is not available in {_READ_ONLY_SCRIPT_MODES[_session_mode(session)]} "
            "mode here: this host's sandbox does not enforce the write fence, so nothing would "
            "keep a script read-only. Call the read tools directly; tools offered only to "
            "scripts can be called directly too.",
            CODE_PLAN_MODE_UNCONFINED,
        )
    return _session_mode(session) in _READ_ONLY_SCRIPT_MODES


def _workspace() -> Path:
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415
    from clio_agent.tools.write_scope import active_tool_write_root  # noqa: PLC0415

    root = str(active_tool_write_root() or get_active_tool_workspace_root() or "")
    if not root:
        raise CodeError("run_code needs the conversation's workspace.", "code_no_workspace")
    return Path(root).resolve()


def _search(tools: Mapping[str, Any]) -> Any:
    """``tools.search`` in a script: the tools a script can call, deferred and code-only
    ones included."""
    from clio_agent.gact.agents.deferred_tools import _schema  # noqa: PLC0415
    from clio_agent.gact.tool_catalog import CatalogEntry, ToolCatalog  # noqa: PLC0415

    def search(query: str, limit: int) -> list[dict[str, str]]:
        source = ToolCatalog(CatalogEntry(n, "", *_schema(t)) for n, t in tools.items())
        found, _ = source.search(query, limit)
        return [{"name": e.name, "owner": e.owner, "description": e.description} for e in found]

    return search


def _callers(agent: Any) -> tuple[frozenset[str], frozenset[str]]:
    """``(direct_only, code_only)`` from the agent's tool settings."""
    return (
        frozenset(getattr(agent, "_clio_direct_only", frozenset()) or ()),
        frozenset(getattr(agent, "_clio_code_only", frozenset()) or ()),
    )


@dataclass(frozen=True)
class PreparedScript:
    """A script ready to run: its code, its tools and the context its nested calls use
    (the ``run_code`` call's grant and parent call id are bound in it)."""

    agent: Any
    code: str
    context: contextvars.Context
    servers: tuple[str, ...]
    direct_only: frozenset[str]
    code_only: frozenset[str]


def _script_session(prepared: Any) -> str:
    """The session whose turn runs ``prepared`` ("" off-turn)."""
    from clio_agent.gact.context import active_session_id  # noqa: PLC0415

    return str(prepared.context.run(active_session_id) or "")


def _session_approval_mode() -> str:
    """The approval mode of the session approving the script now ("" without one)."""
    from clio_agent.gact import context as gact_context  # noqa: PLC0415

    app, sid = gact_context.active_app(), gact_context.active_session_id()
    session = app.state.sessions.get(sid) if app is not None and sid else None
    return str(getattr(session, "approval_mode", "") or "")


def new_grant(code: str) -> Any:
    """The calling ``run_code`` call's grant for ``code``, before it is approved."""
    from clio_agent.gact.artifacts.observer_bridge import current_call_id  # noqa: PLC0415
    from clio_agent.gact.code_mode.grants import ScriptGrant  # noqa: PLC0415

    return ScriptGrant(current_call_id(), code, approval_mode=_session_approval_mode())


def prepare_script(agent: Any, code: str, grant: Any = None) -> PreparedScript:
    """Capture the calling ``run_code`` call's grant (``grant``, the one its approval
    answered, else a new one) and context for ``code``'s nested calls."""
    from clio_agent.gact.code_mode.grants import (  # noqa: PLC0415
        bind_grant,
        binding_tools,
        reset_grant,
    )
    from clio_agent.gact.model_media import CALL_MEDIA, DETACHED, SCRIPT_MEDIA  # noqa: PLC0415
    from clio_agent.gact.tool_call_nesting import PARENT_CALL_ID  # noqa: PLC0415

    grant = grant if grant is not None else new_grant(code)
    grant_token, parent_token = bind_grant(grant), PARENT_CALL_ID.set(grant.call_id)
    # The script's views ride the calling run_code call's result (model_media).
    call_media = CALL_MEDIA.get()
    media_token = SCRIPT_MEDIA.set(call_media if call_media is not None else DETACHED)
    try:
        context = contextvars.copy_context()
    finally:
        SCRIPT_MEDIA.reset(media_token)
        PARENT_CALL_ID.reset(parent_token)
        reset_grant(grant_token)
    direct_only, code_only = _callers(agent)
    servers = tuple(getattr(agent, "_clio_tool_servers", ()) or ())
    grant.servers = servers
    grant.bound_tools = binding_tools(
        code, getattr(agent, "_clio_kernel_bindings", None) or {}, getattr(agent, "tools", {}) or {}
    )
    return PreparedScript(agent, code, context, servers, direct_only, code_only)


def execute_script(
    prepared: PreparedScript,
    kernel: Any,
    cancelled: Callable[[], bool],
    live: dict[str, Any] | None = None,
    *,
    bindings: Mapping[str, dict[str, str]] | None = None,
    reserved: Mapping[str, Callable[[Mapping[str, Any]], Any]] | None = None,
    output_path: str = "",
) -> dict[str, Any]:
    """Run a prepared script in ``kernel`` until it finishes or ``cancelled()`` turns true;
    a cancelled or exited kernel is discarded. The outcome, never raising for a cancel."""
    from clio_agent.gact.agents.tool_settings import call_refusal  # noqa: PLC0415
    from clio_agent.gact.code_mode import kernels  # noqa: PLC0415
    from clio_agent.gact.code_mode.dispatch import Dispatcher  # noqa: PLC0415
    from clio_agent.gact.code_mode.grants import grant_in, uses_binding  # noqa: PLC0415
    from clio_agent.gact.code_mode.stubs import stub_table  # noqa: PLC0415

    agent, code = prepared.agent, prepared.code
    callable_tools = {n: t for n, t in agent.tools.items() if n not in prepared.direct_only}
    # A plugin binding's host calls (``_clio_host_calls``) answer beside the task's own.
    host_calls = {**dict(getattr(agent, "_clio_host_calls", None) or {}), **(reserved or {})}
    dispatcher = Dispatcher(
        callable_tools,
        prepared.context,
        _search(callable_tools),
        host_calls,
        direct_only=prepared.direct_only,
        refuse=lambda name: call_refusal(agent, name),
    )
    if live is not None:
        live["dispatcher"] = dispatcher  # a background task's status reads its call count
    outcome: dict[str, Any] = {
        "status": "failed",
        "output": "",
        "value": None,
        "value_repr": None,
        "error": "",
    }
    threads: int | None = None  # the threads earlier scripts left, as the kernel counts them
    processes: int | None = None
    session = _script_session(prepared)
    finished = False
    started = time.monotonic()
    poll = poll_s()
    all_bindings = {**dict(getattr(agent, "_clio_kernel_bindings", None) or {}), **(bindings or {})}
    try:
        # The kernel is this script's alone while it holds the lock, unless an earlier
        # script left a thread or process running in it: what the chokepoint refused on
        # its channel then is this script's egress only when nothing was left.
        with (
            kernel.lock,
            net_refusals.own_channel(
                net_refusals.channel_of(getattr(kernel, "confinement", None)),
                label="the Python kernel",
            ) as egress,
        ):
            leftover = getattr(kernel, "leftover_processes", None)
            processes = leftover() if leftover is not None else None
            kernel.bind(
                stub_table(
                    agent.tools,
                    prepared.servers,
                    direct_only=prepared.direct_only,
                    code_only=prepared.code_only,
                ),
                all_bindings,
            )
            from clio_agent.runtime.fence_loopback_resolve import (  # noqa: PLC0415
                published_ports,
                shell_identity,
            )

            workspace = getattr(kernel, "workspace", None)

            def _current_loopback() -> dict[str, int]:
                if not workspace:
                    return {}
                return {str(k): v for k, v in published_ports(shell_identity(workspace)).items()}

            def _send_result(reply: dict[str, Any]) -> None:
                if workspace and reply.get("type") == "result":
                    reply = {**reply, "loopback": _current_loopback()}
                kernel.send(reply)

            kernel.send(
                {"type": "exec", "id": 1, "code": code, "loopback": _current_loopback()}
                | ({"output_path": output_path} if output_path else {})
            )
            while True:
                if cancelled():
                    kernels.discard(kernel, "cancelled")
                    outcome.update(status="cancelled", error="The script was stopped.")
                    break
                try:
                    message = kernel.receive(poll)
                except queue.Empty:
                    continue
                if message is None:
                    kernels.discard(kernel, "exited")
                    outcome.update(error=f"The Python kernel exited: {kernel.diagnostics()}")
                    break
                if message.get("type") == "call":
                    note_progress(session)  # a working script is not a silent turn
                    if binding := str(message.get("binding") or ""):
                        uses_binding(grant_in(prepared.context), binding, all_bindings, agent.tools)
                    dispatcher.submit(message, _send_result)
                elif message.get("type") == "started":
                    threads = int(message.get("threads") or 0)
                elif message.get("type") == "done":
                    finished = True
                    outcome.update(
                        status="completed" if message.get("ok") else "failed",
                        output=str(message.get("output") or ""),
                        value=message.get("value"),
                        value_repr=message.get("value_repr"),
                        error=str(message.get("error") or ""),
                    )
                    break
    finally:
        dispatcher.close(finished=finished, cancelled=cancelled)  # a Cancel ends its wait
        kernel.last_used = time.monotonic()
    calls = list(dispatcher.records)
    outcome.update(
        code=code,
        calls=len(calls),
        failed_calls=sum(1 for c in calls if not c.ok),
        call_tools=sorted({c.tool for c in calls}),
        duration_ms=int((time.monotonic() - started) * 1000),
        python=kernel.python,
    )
    if outcome["status"] == "failed" and (boundary := _boundary(kernel, outcome)):
        outcome["boundary"] = boundary  # the fence refused a write: which folder, and how
    # The egress refused on the kernel's channel while this script ran, which its output
    # shows only as a reset or a 403 (a background script's result is recorded after its
    # call returned, so it names them itself).
    outcome |= egress(_alongside(threads, processes))
    if kernel.replaced:  # the scope's earlier kernel, and its variables, are gone
        outcome["new_kernel"], kernel.replaced = kernel.replaced, ""
    if kernel.read_only:  # plan mode: a write elsewhere is refused by the fence
        from clio_agent.runtime.session_scratch import session_publish_dir  # noqa: PLC0415

        outcome["write_roots"] = [str(root) for root in kernel.write_roots]
        if publish := session_publish_dir(session, create=False):
            outcome["publish_dir"] = str(publish)
    trace.event(
        "CODE",
        "run_code status=%s calls=%d failed=%d ms=%d",
        outcome["status"],
        outcome["calls"],
        outcome["failed_calls"],
        outcome["duration_ms"],
    )
    return outcome


def _alongside(threads: int | None, processes: int | None) -> str:
    """What an earlier script left running in the kernel when this one started, as the
    agent reads it (``""`` when nothing was: the kernel's egress was this script's)."""

    if threads is None or processes is None:
        return "CLIO could not tell whether an earlier script was still running in it"
    left = [
        f"{count} {noun}{'s' if count != 1 else ''}"
        for count, noun in ((threads, "thread"), (processes, "process"))
        if count
    ]
    if not left:
        return ""
    were = "were" if threads + processes != 1 else "was"
    return f"{' and '.join(left)} that earlier scripts started {were} still running in it"


def _boundary(kernel: Any, outcome: Mapping[str, Any]) -> dict[str, Any] | None:
    """A failed script's sandbox-boundary diagnosis (#1905), against the roots its kernel's
    fence was given; a plan-mode kernel's territory is narrowed, so no grant is offered."""
    from clio_agent.runtime.sandbox_diagnosis import diagnose_confined  # noqa: PLC0415

    return diagnose_confined(
        getattr(kernel, "confinement", None),
        exit_code=None,
        stderr=str(outcome.get("error") or ""),
        command=str(outcome.get("code") or ""),
        cwd=getattr(kernel, "workspace", None),
        seam="script",
        narrowed=bool(getattr(kernel, "read_only", False)),
    )


def _first_line(code: str) -> str:
    return next((ln.strip() for ln in code.splitlines() if ln.strip()), "")[:80]


def run_script(
    agent: Any,
    code: str,
    *,
    session_id: str,
    scope: str,
    read_only: bool = False,
    grant: Any = None,
    app: Any = None,
    label: str = "",
) -> dict[str, Any]:
    """Run ``code`` in the scope's kernel (a read-only one in plan mode); the outcome.

    The script runs on its own thread; past ``code.foreground_background_after_s``, or
    when the person asks, it moves, still running, to a background task and the outcome
    is that task's receipt (:mod:`clio_agent.gact.code_mode.foreground`)."""
    from clio_agent.agent import cancellation_requested  # noqa: PLC0415
    from clio_agent.gact.code_mode import (
        foreground,  # noqa: PLC0415
        kernels,  # noqa: PLC0415
    )

    prepared = prepare_script(agent, code, grant)
    kernel = kernels.kernel_for(session_id, scope, _workspace(), read_only=read_only)
    run = foreground.ForegroundRun(session_id, label or _first_line(code))
    run.live["kernel"] = kernel  # a task that takes the script over stops it at the end
    log = foreground.output_log(session_id)  # what it prints, readable if it moves
    run.live["output_path"] = str(log or "")
    run.start(functools.partial(execute_script, output_path=str(log or "")), prepared, kernel)
    state = run.wait(cancellation_requested, poll_s(), foreground.background_after_s())
    if state == "move":
        kernels.detach(kernel, "replaced_backgrounded")
        receipt = launch_background(
            app, agent, code, label, session_id=session_id, read_only=read_only,
            prepared=prepared, adopted=run,
        )  # fmt: skip
        return foreground.moved_outcome(run, receipt, code)
    outcome = run.outcome()
    if log is not None:
        from clio_agent.platform_paths import win_extended_path  # noqa: PLC0415

        try:
            os.unlink(
                win_extended_path(log.absolute())
            )  # it ended here: its output is in the outcome
        except FileNotFoundError:
            pass
    if state == "cancelled" or outcome["status"] == "cancelled":
        from clio_agent.gact.agents.clio_react import _turn_cancelled  # noqa: PLC0415

        raise _turn_cancelled()
    return outcome


def launch_background(
    app: Any,
    agent: Any,
    code: str,
    label: str,
    *,
    session_id: str,
    read_only: bool,
    grant: Any = None,
    prepared: Any = None,
    adopted: Any = None,
) -> dict[str, Any]:
    """Hand an approved script to the code root; the task's acceptance receipt (CT2).

    ``adopted`` is a running foreground script (:class:`.foreground.ForegroundRun`) that
    the task takes over as it is, with ``prepared`` its prepared script."""
    import asyncio  # noqa: PLC0415

    from clio_agent.gact.model_media import DETACHED, SCRIPT_MEDIA  # noqa: PLC0415
    from clio_agent.gact.native_code import CodeLaunch, stage_launch, take_launch  # noqa: PLC0415

    prepared = prepared or prepare_script(agent, code, grant)
    # It outlives this model step: an image it views has no result to ride (model_media).
    prepared.context.run(SCRIPT_MEDIA.set, DETACHED)
    key = stage_launch(CodeLaunch(prepared, session_id, _workspace(), read_only, adopted))
    name = label.strip() or _first_line(code)
    arguments = {
        "code": code,
        "launch": key,
        "label": name[:80],  # the task row's title and the name its notifies carry
        "_clio_task_description": f"Background script: {name}"[:200],
    }
    boundary = app.state.builtin_boundary
    coroutine = boundary.native_call("run_python", arguments, contextvars.copy_context())
    try:
        receipt = asyncio.run_coroutine_threadsafe(coroutine, boundary._loop).result()
    except BaseException:
        take_launch(key)  # never accepted: the staged script must not linger
        raise
    return dict(receipt) if isinstance(receipt, Mapping) else {"receipt": receipt}


def background_text(receipt: Mapping[str, Any], label: str) -> str:
    """What the model reads when a background script is accepted."""
    handle = str(receipt.get("handle") or "")
    named = f" ({label})" if label else ""
    return (
        f"Started in the background as task {handle}{named}. It runs in its own kernel until "
        "it finishes or is cancelled; wait_tasks, observe_tasks, get_task_result and "
        "cancel_tasks take its handle, and its result arrives when it settles."
    )


#: Why a script ran in a new kernel, in words (:attr:`.kernels.Kernel.replaced`).
_NEW_KERNEL_WORDS = {
    "replaced_dead": "the previous one had stopped",
    "replaced_mode_changed": "Plan mode began or ended",
    "replaced_workspace_changed": "the workspace changed",
    "replaced_backgrounded": "the previous one went with a script moved to the background",
}


def _attached_row(descriptor: Mapping[str, Any]) -> dict[str, Any]:
    """One image/PDF a script attached to its result, as the transcript row shows it."""
    keys = ("path", "media_type", "sha256", "pages", "page_count", "artifact_id")
    return {k: descriptor[k] for k in keys if descriptor.get(k) not in (None, "")}


def model_text(outcome: Mapping[str, Any]) -> str:
    """What the model reads: output, error (and why the sandbox refused it), final value,
    then the call count; first that a new kernel replaced the earlier one, and in plan mode
    where the script may write."""
    parts = []
    if outcome.get("output"):
        parts.append(str(outcome["output"]).rstrip())
    if outcome.get("error"):
        parts.append(f"Error:\n{str(outcome['error']).rstrip()}")
    if isinstance(boundary := outcome.get("boundary"), Mapping) and boundary.get("message"):
        parts.append(str(boundary["message"]))  # why the sandbox refused, and the next step
    if outcome.get("network_refused"):
        parts.append(str(outcome["network_refused"]))  # the egress CLIO refused, and why
    if outcome.get("value_repr") is not None:
        parts.append(f"Value: {outcome['value_repr']}")
    elif outcome.get("value") is not None:
        parts.append(f"Value: {repr(outcome['value'])}")
    calls, failed = int(outcome.get("calls") or 0), int(outcome.get("failed_calls") or 0)
    status = {"completed": "Script finished", "failed": "Script failed"}.get(
        str(outcome.get("status")), "Script stopped"
    )
    count = f"{calls} tool call{'s' if calls != 1 else ''}" + (
        f", {failed} failed" if failed else ""
    )
    parts.append(f"({status}; {count}.)")
    if "write_roots" in outcome:
        roots = " and ".join(f"`{root}`" for root in outcome["write_roots"]) or "nowhere"
        publish_note = (
            f" Write files meant for views (`create_a2ui_surface`) in `{outcome['publish_dir']}`."
            if outcome.get("publish_dir")
            else ""
        )
        parts.append(f"(Plan mode: this script may write only in {roots}.{publish_note})")
    if attached := outcome.get("attached_media"):
        shown = len(attached)
        what = "1 image/PDF" if shown == 1 else f"{shown} images/PDFs"
        parts.append(
            f"(Attached below: the {what} this script viewed. Look at "
            f"{'it' if shown == 1 else 'them'} before describing what "
            f"{'it shows' if shown == 1 else 'they show'}.)"
        )
    if not outcome.get("output") and outcome.get("value") is None and not outcome.get("error"):
        parts.insert(0, "The script printed nothing.")
    if new := str(outcome.get("new_kernel") or ""):
        words = _NEW_KERNEL_WORDS.get(new, new)
        parts.insert(0, f"(New kernel: {words}; earlier variables are gone.)")
    return "\n\n".join(parts)


def build_run_code_tool() -> Any:
    """The ``run_code`` native tool (its description gains the tool index per agent)."""
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
        native_tool,
    )
    from clio_agent.gact.code_mode.grants import approving  # noqa: PLC0415
    from clio_agent.gact.code_mode.presentation import present, starting  # noqa: PLC0415
    from clio_agent.gact.model_media import CALL_MEDIA  # noqa: PLC0415
    from clio_agent.tools.tool_settings import self_gated  # noqa: PLC0415

    def run_python(code: str, background: bool = False, label: str = "") -> str:
        """Run a Python script that can call this agent's tools."""
        app, session_id = _ctx.active_app(), _ctx.active_session_id() or ""
        loop = active_loop()
        if app is None or loop is None or not session_id:
            raise CodeError("run_python runs inside an agent step.", "code_no_agent")
        if not str(code or "").strip():
            raise CodeError("code is empty.", "code_empty")
        read_only = _plan_mode_refusal(app, session_id)
        scope = _ctx.run_keyed_scope(_ctx.active_react_scope() or "")
        prewarmed = None
        if not background:
            from clio_agent.gact.approval_wait_timing import active_call_ids  # noqa: PLC0415
            from clio_agent.gact.code_mode import kernels  # noqa: PLC0415

            prewarmed = kernels.prewarm_kernel(
                session_id,
                scope,
                _workspace(),
                read_only=read_only,
                call_ids=active_call_ids(),
            )
        grant = new_grant(code)
        try:
            with approving(grant):  # its question offers "Allow for the rest of this script"
                note = _approve(app, code)
        except BaseException:
            if prewarmed is not None:
                from clio_agent.gact.code_mode import kernels as _kernels  # noqa: PLC0415

                _kernels.cancel_prewarm(prewarmed)
            raise

        def said(text: str) -> str:  # the person's comment on their Allow comes first
            return f"{note}\n\n{text}" if note else text

        if background:
            receipt = launch_background(
                app,
                loop.agent,
                code,
                label,
                session_id=session_id,
                read_only=read_only,
                grant=grant,
            )
            declare_structured_content(receipt)
            return said(background_text(receipt, label))
        outcome = run_script(
            loop.agent,
            code,
            session_id=session_id,
            scope=scope,
            read_only=read_only,
            grant=grant,
            app=app,
            label=label,
        )
        if outcome["status"] == "backgrounded":
            declare_structured_content(outcome)
            return said(outcome["text"])
        if viewed := CALL_MEDIA.get():
            outcome["attached_media"] = [_attached_row(item) for item in viewed]
        declare_structured_content(outcome)
        return said(model_text(outcome))

    return self_gated(
        native_tool(
            run_python,
            name="run_python",
            callers="direct",
            presentation=present,
            presentation_start=starting,
            domain="workflows",
            title="Run Python",
            desc=_DESCRIPTION,
            args={
                "code": {"type": "string", "description": "Python source; top-level await works."},
                "background": {
                    "type": "boolean",
                    "description": (
                        "Run it as a background task for work that outlives this turn "
                        "(watching a job, a device or a running computation): returns a "
                        "task handle at once, and the script runs in its own kernel until "
                        "it finishes or is cancelled."
                    ),
                },
                "label": {
                    "type": "string",
                    "description": "A short name for the background task; default its first line.",
                },
            },
        )
    )


def finalize_run_code(
    program: Any, servers: frozenset[str], *, noted: frozenset[str] = frozenset()
) -> None:
    """Add the agent's tool index to ``run_code``'s description, once its tools are final.

    ``noted`` tools came with a plugin change applied as a note: scripts can call them, but
    the description is part of the cached tool list, so the note introduces them.
    """
    from clio_agent.gact.code_mode.stubs import index_text, stub_table  # noqa: PLC0415

    tools: Mapping[str, Any] = getattr(program, "tools", {}) or {}
    tool = tools.get("run_python") or tools.get("run_code")
    if tool is None:
        return
    object.__setattr__(program, "_clio_tool_servers", servers)
    direct_only, code_only = _callers(program)
    indexed = {name: tool for name, tool in tools.items() if name not in noted}
    index = index_text(stub_table(indexed, servers, direct_only=direct_only, code_only=code_only))
    if index and "\nTools in scripts:" not in str(tool.desc):
        tool.desc = f"{_DESCRIPTION}\n\nTools in scripts:\n{index}"
