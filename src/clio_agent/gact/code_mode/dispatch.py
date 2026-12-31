"""Run a script's tool calls through the same path as the agent's direct calls.

A stub call arrives from the kernel as ``{"type": "call", "id", "tool", "args"}``.
:class:`Dispatcher` runs it on a worker thread, in a copy of the ``run_code`` call's
context, through the agent's instrumented tool, which is what
:meth:`ClioReAct._run_tool` does for a direct call: the observer records it (as a child
of the ``run_code`` call), the permission gate decides it (with the script's grant
bound, :mod:`.grants`), the circuit breaker counts it. It never runs on the
application's event loop, where an MCP call would wait on itself.

The script gets the call's structured value: an MCP call's ``structuredContent`` (else
its text), read from the observer's completed notification
(:data:`clio_agent.tools.tool_observation.RESULT_SINK`), or a native tool's return
value. The model never sees nested results; it sees what the script prints.

No count bounds a script's calls (taskable run_code CT3), and CLIO does not bound or
order the calls to one server; they run on the pool of
:func:`clio_agent.gact.agents.tool_concurrency.call_workers` threads.
"""

from __future__ import annotations

import contextvars
import inspect
import json
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any

from clio.hooks.words import CallOrigin, Power
from clio_agent.gact.agents.tool_concurrency import call_workers
from clio_agent.runtime import trace

__all__ = ["CODE_CALL_UNANSWERED", "CallRecord", "Dispatcher"]

#: Typed trace reason: a nested call failed outside its own error handling (entering its
#: permission gate, say); the script gets the error instead of waiting for a reply.
CODE_CALL_UNANSWERED = "code_call_failed_outside_call"

_SEARCH = "__search__"


@dataclass
class CallRecord:
    """One nested call, for the ``run_code`` result."""

    tool: str
    ok: bool
    duration_ms: int
    error: str = ""


def _mcp_value(result: Any) -> tuple[bool, Any]:
    """``(found, value)`` from an observer result: structured content, else its text."""
    if not isinstance(result, Mapping) or not ({"content", "structuredContent"} & set(result)):
        return False, None
    structured = result.get("structuredContent")
    if structured is not None:
        return True, structured
    if not isinstance(result.get("content") or [], (list, tuple)):
        return False, None  # a CLIO tool's own field of that name, not MCP content blocks
    texts = [
        str(block.get("text") or "")
        for block in result.get("content") or []
        if isinstance(block, Mapping) and block.get("type") == "text"
    ]
    return True, "\n".join(texts)


#: Characters of a failed result's own text the script's ``ToolError`` carries.
_ERROR_DETAIL_CHARS = 2000


def _error_detail(result: Any) -> str:
    """What a failed result says about its failure: its text blocks, else its structured
    content, bounded."""
    if not isinstance(result, Mapping):
        return ""
    texts = [
        str(block.get("text") or "")
        for block in result.get("content") or []
        if isinstance(block, Mapping) and block.get("type") == "text"
    ]
    detail = "\n".join(t for t in texts if t)
    if not detail and result.get("structuredContent") is not None:
        detail = json.dumps(result["structuredContent"], default=str)
    return detail[:_ERROR_DETAIL_CHARS]


def _native_value(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


class Dispatcher:
    """The host side of one script's tool calls."""

    def __init__(
        self,
        tools: Mapping[str, Any],
        context: contextvars.Context,
        search: Callable[[str, int], Any],
        reserved: Mapping[str, Callable[[Mapping[str, Any]], Any]] | None = None,
        *,
        direct_only: frozenset[str] = frozenset(),
        refuse: Callable[[str], str] | None = None,
        collected: list[Any] | None = None,
        origin: CallOrigin = CallOrigin.code,
    ) -> None:
        self.tools = tools
        #: Tools the agent calls directly, never from a script (``callers="direct"``).
        self.direct_only = direct_only
        #: Why the agent may not call a tool at all (a blocked tool's typed refusal).
        self.refuse = refuse
        #: Gets the task outcomes the replies carried; ``None``: nobody asks for them.
        self.collected = collected
        #: Whose calls they are: a script's, or a person's on a plugin's page.
        self.origin = origin
        #: Host calls a binding makes by a reserved name (a background task's ``task``).
        self.reserved = dict(reserved or {})
        self.context = context
        self.search = search
        self.pool = ThreadPoolExecutor(
            max_workers=call_workers(), thread_name_prefix="clio-code-call"
        )
        self.records: list[CallRecord] = []
        self.lock = threading.Lock()
        #: The calls sent and not yet ended, which a finished script's close waits for.
        self.pending: set[Future[Any]] = set()
        #: Set when the script is stopped: its calls in flight end with a cancellation
        #: (an MCP call cancels on the wire), so the script's task settles promptly.
        self.stopped = threading.Event()

    def submit(self, message: Mapping[str, Any], reply: Callable[[dict[str, Any]], None]) -> None:
        """Start one call; ``reply`` gets the kernel's ``result`` message when it ends."""
        call_id = message.get("id")
        tool = str(message.get("tool") or "")
        raw_args = message.get("args")
        args: Mapping[str, Any] = raw_args if isinstance(raw_args, Mapping) else {}
        if tool == _SEARCH:
            reply({"type": "result", "id": call_id, **self._search(args)})
            return
        if tool in self.reserved:
            self._reserved(call_id, self.reserved[tool], dict(args), reply)
            return
        refusal = self._refusal(tool)
        if refusal:
            reply({"type": "result", "id": call_id, "ok": False, "error": refusal})
            return
        future = self.pool.submit(self.context.copy().run, self._run, tool, dict(args))
        future.add_done_callback(lambda f: self._settle(call_id, tool, f, reply))
        self._track(future)  # after the reply: close waits until it is answered

    def _search(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """``tools.search(query, limit)``: the script's limit, within the search bounds
        ``search_tools`` has (``tools.search_limit`` when none, ``tools.search_max`` at most)."""
        from clio_agent.gact.search_tools import search_limit, search_max  # noqa: PLC0415

        try:
            requested = int(args.get("limit") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"limit must be a whole number, not {args['limit']!r}"}
        limit = max(1, min(requested or search_limit(), search_max()))
        try:
            return {"ok": True, "value": self.search(str(args.get("query") or ""), limit)}
        except Exception as exc:  # noqa: BLE001 - forwards: the script, as its ToolError
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _settle(
        self,
        call_id: Any,
        tool: str,
        future: Future[tuple[bool, Any, str]],
        reply: Callable[[dict[str, Any]], None],
    ) -> None:
        """Answer the script when a call's future settles, also when it raised."""
        if future.cancelled():
            return  # dropped by ``close(finished=False)``: the script stopped, none awaits it
        exc = future.exception()
        if exc is None:
            ok, value, error = future.result()
        else:
            ok, value, error = False, None, f"{type(exc).__name__}: {exc}"
            trace.event(
                "CODE", "%s tool=%s error=%s", CODE_CALL_UNANSWERED, tool or "(host)", error[:300]
            )
            if tool:  # a tool call counts among the script's calls; a host call does not
                with self.lock:
                    self.records.append(CallRecord(tool, False, 0, error[:500]))
        try:
            reply({"type": "result", "id": call_id, "ok": ok, "value": value, "error": error})
        except Exception:  # noqa: BLE001 - a stopped script's kernel is gone; none awaits it
            if not self.stopped.is_set():
                raise

    def _reserved(
        self,
        call_id: Any,
        handler: Callable[[Mapping[str, Any]], Any],
        args: dict[str, Any],
        reply: Callable[[dict[str, Any]], None],
    ) -> None:
        def run() -> tuple[bool, Any, str]:
            try:
                return True, handler(args), ""
            except Exception as exc:  # noqa: BLE001 - forwards: the script, as its ToolError
                return False, None, str(exc)

        future = self.pool.submit(self.context.copy().run, run)
        future.add_done_callback(lambda f: self._settle(call_id, "", f, reply))
        self._track(future)

    def _track(self, future: Future[Any]) -> None:
        """Count the call as sent until it ends (a finished script's close waits for it)."""
        with self.lock:
            self.pending.add(future)

        def ended(done: Future[Any]) -> None:
            with self.lock:
                self.pending.discard(done)

        future.add_done_callback(ended)

    def _refusal(self, tool: str) -> str:
        """Why a script may not call ``tool`` (``""`` when it may): direct-only, blocked
        (the typed refusal a direct call gets) or not one of the agent's tools."""
        if tool in self.tools:
            return ""
        if tool in self.direct_only:
            return (
                f"{tool} cannot be called from a script: call {tool} directly. A long text the "
                "script made need not be written again: save it to a file and name the file."
            )
        if self.refuse is not None and (why := self.refuse(tool)):
            return why
        return f"No tool named {tool!r} can be called from a script; see tools.search()."

    def _run(self, tool: str, args: dict[str, Any]) -> tuple[bool, Any, str]:
        from clio_agent.gact.artifacts.observer_bridge import MODEL_CALL_SLOT  # noqa: PLC0415
        from clio_agent.gact.runtime.tool_permission_layers import (  # noqa: PLC0415
            hooked_here,
            native_gate,
        )
        from clio_agent.gact.tool_observation import INLINE_COLLECTION  # noqa: PLC0415
        from clio_agent.runtime.cancellation import bind_scope_stop  # noqa: PLC0415
        from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415
        from clio_agent.tools import tool_hooks  # noqa: PLC0415
        from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415
        from clio_agent.tools.tool_observation import (  # noqa: PLC0415
            RESULT_SINK,
            call_identity_scope,
        )

        bind_scope_stop(self.stopped)  # this call's own context copy (``submit``)
        target = self.tools[tool]
        sink: list[tuple[str | None, Any]] = []
        # This call's own observer id, not the script's; the model call that ran the
        # script still owns what it starts (``gact/spawn_invocation.py``).
        model_call = (MODEL_CALL_SLOT.get() or {}).get("model_call_id")
        MODEL_CALL_SLOT.set({"model_call_id": model_call} if model_call else {})
        INLINE_COLLECTION.set(self.collected)  # the script reads the reply, not the model
        RESULT_SINK.set(sink)
        tool_hooks.CALL_ORIGIN.set(self.origin)
        # What the PostToolUse hooks put in the result's place: the call path of an MCP
        # tool says it here; a built-in's hooks run below.
        rewritten: list[tool_hooks.HookedResult] = []
        own_hooks = hooked_here(target, tool)
        tool_hooks.HOOKED_RESULTS.set(None if own_hooks else rewritten)
        started = time.monotonic()
        with (
            call_identity_scope(),
            native_gate(target, tool, args) as decision,
        ):
            try:
                if decision != "allow":  # a hook, a rule or the tool's default
                    raise PermissionError(decision.message)
                args = dict(decision.arguments if decision.arguments is not None else args)
                if decision.answered:
                    observer = current_tool_runtime().tool_observer
                    tool_hooks.hook_answer(observer, tool, args, decision.result)
                    value = decision.result
                elif inspect.iscoroutinefunction(getattr(target, "func", None)):
                    value = run_in_new_loop(target.acall(**args))
                else:
                    value = target(**args)
                ok, error = True, ""
            except Exception as exc:  # noqa: BLE001 - forwards: to the script as ToolError
                value, ok, error = None, False, f"{type(exc).__name__}: {exc}"
            if own_hooks and decision == "allow" and not self.stopped.is_set():
                came = value if ok else error
                made = tool_hooks.native_observation(
                    tool,
                    args,
                    came,
                    is_error=not ok,
                    synthetic=decision.answered,
                    # A page is told nothing an agent should read.
                    lacks=frozenset({Power.add} if self.origin is CallOrigin.view else ()),
                )
                if made.altered:
                    rewritten.append(made)
        if rewritten:  # the hooks' text, never the value they replaced
            ok, read = not rewritten[-1].failed, rewritten[-1].read()
            value, error = (read, "") if ok else (None, str(read))
        elif ok and sink:
            sink_error, observed = sink[-1]
            found, structured = _mcp_value(observed)
            if sink_error:
                # The code says that it failed; the result's text says why (a validation
                # message, the server's error), which the script needs to correct itself.
                # Its structured content (a relay error's code and phase, say) rides along
                # as ``ToolError.structured``, so a script can act on it.
                # An MCP error's code is often its own text (a relay exec's "[exit 1]" after
                # empty output, say), which the detail already says: say it once.
                detail, code = _error_detail(observed).strip(), str(sink_error).strip()
                ok = False
                error = (
                    detail
                    if detail.startswith(code) or detail.endswith(code)
                    else f"{code}: {detail}"
                    if detail
                    else code
                )
                raw = observed.get("structuredContent") if isinstance(observed, Mapping) else None
                value = raw if isinstance(raw, Mapping | list) else None
            elif found:
                value = structured
        if ok and not sink and not rewritten:
            value = _native_value(value)
        duration = int((time.monotonic() - started) * 1000)
        with self.lock:
            self.records.append(CallRecord(tool, ok, duration, error[:500]))
        return ok, value, error

    def close(
        self,
        *,
        finished: bool = False,
        cancelled: Callable[[], bool] | None = None,
        poll_s: float = 0.1,
    ) -> None:
        """End the script's calls. A script that finished waits for the calls it sent (a
        call is made when the script makes it, awaited or not); a stopped one drops those
        not yet started. A finished script stopped while it waits (``cancelled``) stops
        waiting then and drops the calls not yet started, so its task settles. A stopped
        script's calls already running are cancelled (``stopped``)."""
        if not finished:
            self.stopped.set()
            self.pool.shutdown(wait=False, cancel_futures=True)
            return
        self.pool.shutdown(wait=False)  # no new calls; the ones sent keep running
        while True:
            with self.lock:
                pending = set(self.pending)
            if not pending:
                return
            if cancelled is not None and cancelled():
                self.stopped.set()
                self.pool.shutdown(wait=False, cancel_futures=True)
                return
            wait(pending, timeout=poll_s, return_when=FIRST_COMPLETED)
